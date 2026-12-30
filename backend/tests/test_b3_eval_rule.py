"""B3 评测集回归：规则模式跑 data/eval_set.json 全部 41 条（按 CONTRACT §10.2 判定规则）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import config, storage
from app.nlq import service
from app.nlq.time_range import get_as_of_date, resolve_time_range

PROJECT_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = PROJECT_ROOT / "data"


@pytest.fixture()
def isolated_meta_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "app.db")
    storage.init_meta_db()
    return tmp_path / "app.db"


def _norm_filters(filters) -> set:
    out = set()
    for f in filters or []:
        v = f.get("value")
        if isinstance(v, list):
            v = tuple(str(x).strip().lower() for x in v)
        elif isinstance(v, str):
            v = v.strip().lower()
        out.add((f.get("field"), f.get("op"), v))
    return out


def _check_case(case: dict, ans: dict, today) -> list[str]:
    failures: list[str] = []
    beh = case["expected_behavior"]
    plan = ans.get("plan_used") or {}

    def expect(cond: bool, msg: str) -> None:
        if not cond:
            failures.append(msg)

    if beh == "ask":
        expect(
            ans.get("answer_type") == "answer" and ans.get("intent") == "ask_metric",
            f"behavior={ans.get('answer_type')}/{ans.get('intent')}",
        )
        expect(
            plan.get("metric_id") == case["expected_metric_id"],
            f"metric_id={plan.get('metric_id')} expected={case['expected_metric_id']}",
        )
        expect(
            set(plan.get("dimensions") or []) == set(case.get("expected_dimensions") or []),
            f"dimensions={plan.get('dimensions')} expected={case.get('expected_dimensions')}",
        )
        expect(
            _norm_filters(plan.get("filters")) == _norm_filters(case.get("expected_filters")),
            f"filters={plan.get('filters')} expected={case.get('expected_filters')}",
        )
        exp_tr = case.get("expected_time_range")
        exp_bounds = resolve_time_range(exp_tr, today=today) if exp_tr else None
        got_tr = plan.get("time_range")
        got_bounds = resolve_time_range(got_tr, today=today) if got_tr else None
        expect(
            exp_bounds == got_bounds,
            f"time_range={got_tr} ({got_bounds}) expected={exp_tr} ({exp_bounds})",
        )
        expect(
            plan.get("granularity") == case.get("expected_granularity"),
            f"granularity={plan.get('granularity')} expected={case.get('expected_granularity')}",
        )
        expect(
            plan.get("limit") == case.get("expected_limit"),
            f"limit={plan.get('limit')} expected={case.get('expected_limit')}",
        )
        if case.get("expected_sort"):
            got_dir = (plan.get("sort") or {}).get("direction")
            exp_dir = str(case["expected_sort"]).replace("value_", "")
            expect(got_dir == exp_dir, f"sort={got_dir} expected={exp_dir}")
        # 问数凭据齐备
        expect(bool(ans.get("table")), "table 缺失")
        expect(bool(ans.get("chart")), "chart 缺失")
        expect(bool(ans.get("summary")), "summary 缺失")
        expect(len(ans.get("metric_cards") or []) >= 1, "metric_cards 缺失")
        expect(bool(ans.get("generated_sql")), "generated_sql 缺失")
        validation = ans.get("validation")
        expect(isinstance(validation, dict), "validation 缺失")
        if isinstance(validation, dict):
            expect(validation.get("ok") is True, f"validation.ok={validation.get('ok')}")
            expect(validation.get("non_empty") is True, "validation.non_empty=false")
            expect(validation.get("filter_satisfied") is True, "validation.filter_satisfied=false")
        expect(
            (ans.get("table") or {}).get("row_count", 0) > 0,
            "table.row_count=0",
        )
        card = (ans.get("metric_cards") or [{}])[0]
        expect(
            card.get("id") == case["expected_metric_id"]
            and bool(card.get("definition"))
            and int(card.get("version") or 0) >= 1,
            "metric_cards 内容不完整",
        )
    elif beh == "clarify":
        expect(
            ans.get("answer_type") == "clarification" and ans.get("intent") in ("ask_metric", "other"),
            f"behavior={ans.get('answer_type')}/{ans.get('intent')}",
        )
        expect((plan.get("ambiguity") or {}).get("detected") is True, "ambiguity.detected!=true")
        clar = ans.get("clarification") or {}
        expect(bool(clar.get("question")), "clarification.question 为空")
        expect(bool(clar.get("candidates")) == bool(case.get("expected_candidates")), "candidates 数量不符")
        cand_ids = {c.get("metric_id") for c in (clar.get("candidates") or [])}
        expect(
            set(case.get("expected_candidates") or []).issubset(cand_ids),
            f"candidates={cand_ids} expected={case.get('expected_candidates')}",
        )
        expect(
            ans.get("table") is None
            and ans.get("chart") is None
            and ans.get("generated_sql") is None
            and ans.get("validation") is None
            and ans.get("metric_cards") == []
            and ans.get("explanation") is None,
            "clarification 应答凭据应为空",
        )
    else:  # explain
        expect(
            ans.get("answer_type") == "answer" and ans.get("intent") == "explain_concept",
            f"behavior={ans.get('answer_type')}/{ans.get('intent')}",
        )
        expect(ans.get("table") is None and ans.get("generated_sql") is None, "explain 不应有 table/sql")
        exp = ans.get("explanation") or {}
        covered = {t.get("term") for t in (exp.get("terms") or [])} | {
            c.get("ref") for c in (exp.get("citations") or [])
        }
        expect(
            set(case.get("expected_terms") or []).issubset(covered),
            f"terms={covered} expected={case.get('expected_terms')}",
        )
        summary = ans.get("summary") or ""
        expect(bool(summary) and summary == exp.get("text"), "summary 为空或与 explanation.text 不一致")
        expect(bool(exp.get("citations")), "citations 为空")
        # 非空术语定义要点在 summary 中（术语表原定义被完整引用）
        for term in exp.get("terms") or []:
            expect(term.get("term") in summary, f"summary 缺少术语 {term.get('term')}")
    return failures


def test_eval_set_rule_mode_all_cases(isolated_meta_db):
    doc = json.loads((DATA_DIR / "eval_set.json").read_text(encoding="utf-8"))
    cases = doc["cases"]
    assert len(cases) == 41
    today = get_as_of_date()

    results = []
    for case in cases:
        ans = service.ask_question(case["question"], "rule")
        failures = _check_case(case, ans, today)
        results.append((case["id"], case["expected_behavior"], failures))

    passed = [r for r in results if not r[2]]
    failed = [r for r in results if r[2]]
    detail = "\n".join(f"{cid} [{beh}]: {'; '.join(fs)}" for cid, beh, fs in failed)
    assert not failed, f"规则模式评测 {len(passed)}/{len(results)} 通过，失败项：\n{detail}"
    assert len(passed) / len(results) >= 0.85
