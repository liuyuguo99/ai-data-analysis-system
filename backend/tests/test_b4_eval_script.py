"""B4 评测引擎与 scripts/eval_nlq.py 测试（CONTRACT §10.2 / §10.3）。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from app import config, storage
from app.feedback import evaluator

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = PROJECT_ROOT / "scripts" / "eval_nlq.py"


@pytest.fixture()
def isolated_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "META_DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "UPLOAD_DIR", tmp_path / "uploads")
    storage.init_meta_db()
    return tmp_path


def _load_script_module():
    spec = importlib.util.spec_from_file_location("b4_eval_nlq_script", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_engine_rule_mode_runs_full_eval_set(isolated_env):
    run = evaluator.run_evaluation({"mode": "rule", "baseline": False})
    assert run["mode"] == "rule"
    assert run["model"] is None
    assert run["total_cases"] == 41
    assert run["passed_cases"] >= int(0.85 * 41)
    assert run["accuracy"] == round(run["passed_cases"] / 41, 4)
    assert run["accuracy"] >= 0.85
    by_id = {r["case_id"]: r for r in run["case_results"]}
    assert len(by_id) == 41
    # 每条用例 checks 逐项记录；通过用例无 failure_reason
    for r in run["case_results"]:
        assert r["checks"], r["case_id"]
        for c in r["checks"]:
            assert set(c.keys()) == {"name", "ok", "message"}
        if r["passed"]:
            assert r["failure_reason"] is None
        else:
            assert r["failure_reason"]
    # 问数答案 100% 带口径卡片 + 生成 SQL + 校验结果（B3 硬指标）
    for r in run["case_results"]:
        if r["expected_behavior"] == "ask" and r["passed"]:
            assert r["qa_id"] is not None
            assert r["actual_answer"]["answer_type"] == "answer"
            assert r["actual_answer"]["row_count"] > 0
    # 分布
    assert run["by_behavior"] == {
        "ask": {"total": 27, "passed": 27},
        "clarify": {"total": 4, "passed": 4},
        "explain": {"total": 10, "passed": 10},
    }
    assert run["passed_cases"] == 41 and run["accuracy"] == 1.0


def test_eval_script_rule_mode_and_baseline_skipped(isolated_env, tmp_path, capsys):
    mod = _load_script_module()
    out1 = tmp_path / "out_rule.json"
    rc = mod.main(["--mode", "rule", "--out", str(out1)])
    assert rc == 0
    capsys.readouterr()  # 清理输出
    assert out1.exists()
    result = json.loads(out1.read_text(encoding="utf-8"))
    # 与 EvalRun 同构
    for key in (
        "id",
        "mode",
        "model",
        "total_cases",
        "passed_cases",
        "accuracy",
        "baseline_status",
        "baseline_total",
        "baseline_passed",
        "baseline_accuracy",
        "baseline_note",
        "baseline_results",
        "by_behavior",
        "case_results",
        "created_at",
    ):
        assert key in result, key
    assert result["mode"] == "rule"
    assert result["total_cases"] == 41
    assert result["accuracy"] >= 0.85
    assert result["baseline_status"] == "skipped"
    assert result["baseline_note"] == "本次未请求基线对比"
    assert result["baseline_total"] is None and result["baseline_passed"] is None
    assert result["baseline_accuracy"] is None and result["baseline_results"] is None
    # 结果文件可由 /api/eval/runs/{id} 同构读取
    loaded = evaluator.get_eval_run(result["id"])
    assert loaded["total_cases"] == result["total_cases"]
    assert loaded["accuracy"] == result["accuracy"]

    # --baseline 无模型 → 明确 skipped + note，数字为 null
    out2 = tmp_path / "out_baseline.json"
    rc2 = mod.main(["--mode", "rule", "--baseline", "--out", str(out2)])
    assert rc2 == 0
    printed = capsys.readouterr()
    assert "准确率" in printed.out
    assert "41" in printed.out
    assert "skipped" in printed.out
    assert "跳过" in printed.out
    result2 = json.loads(out2.read_text(encoding="utf-8"))
    assert result2["baseline_status"] == "skipped"
    assert "未配置 LLM（provider=none）" in result2["baseline_note"]
    assert result2["baseline_total"] is None
    assert result2["baseline_passed"] is None
    assert result2["baseline_accuracy"] is None
    assert result2["baseline_results"] is None

    # --mode llm 未配置模型 → INVALID_EVAL_MODE，非零退出
    out3 = tmp_path / "out_llm.json"
    rc3 = mod.main(["--mode", "llm", "--out", str(out3)])
    assert rc3 == 2
    err = capsys.readouterr()
    assert "INVALID_EVAL_MODE" in err.err
    assert "llm" in err.err
    assert not out3.exists()


def test_eval_script_default_out_and_local_usage(isolated_env, tmp_path, capsys):
    """通过脚本自身入口（子进程等价）确认默认输出路径解析逻辑与命令行参数。"""
    mod = _load_script_module()
    assert mod.DEFAULT_OUT == PROJECT_ROOT / "data" / "reports" / "eval_result.json"
    assert mod._resolve_out(None) == mod.DEFAULT_OUT
    assert mod._resolve_out("data/reports/x.json") == PROJECT_ROOT / "data" / "reports" / "x.json"
    out = tmp_path / "rel.json"
    assert mod._resolve_out(str(out)) == out
    capsys.readouterr()
