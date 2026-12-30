#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NLQ 评测脚本（CONTRACT §10.2 / §10.3）。

用法：
    python scripts/eval_nlq.py [--mode rule|auto|llm] [--baseline] [--out data/reports/eval_result.json]

说明：
- 复用后端评测引擎 app.feedback.evaluator.run_evaluation（与 POST /api/eval/run 同一套判定逻辑与用例集：
  data/eval_set.json 的 41 条 + eval_cases 表中 source=feedback 的回归用例）；
- 语义层规则模式（--mode rule）无需任何模型即可运行并输出分数；
- --baseline 同时运行「裸 LLM 直接写 SQL」对比基线：未配置模型（provider=none）时明确标记
  baseline_status="skipped" 且基线数字为 null（不编造）；
- 输出与 EvalRun 同构的 JSON 文件（默认 data/reports/eval_result.json，生成物不入库）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

DEFAULT_OUT = PROJECT_ROOT / "data" / "reports" / "eval_result.json"

BEHAVIOR_LABELS = {"ask": "问数", "clarify": "歧义反问", "explain": "概念解释"}


def _resolve_out(raw: str | None) -> Path:
    if not raw:
        return DEFAULT_OUT
    p = Path(raw)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="NLQ 评测脚本（语义层评测 + 裸 LLM 基线对比）")
    parser.add_argument("--mode", choices=["rule", "auto", "llm"], default="rule", help="语义层解析模式")
    parser.add_argument("--baseline", action="store_true", help="同时运行裸 LLM 直接写 SQL 基线（需配置模型）")
    parser.add_argument("--out", default=None, help="评测结果输出 JSON 路径（默认 data/reports/eval_result.json）")
    args = parser.parse_args(argv)

    from app import storage
    from app.api.errors import ApiError
    from app.feedback import evaluator

    try:
        storage.init_meta_db()
        result = evaluator.run_evaluation({"mode": args.mode, "baseline": bool(args.baseline)})
    except ApiError as exc:
        print(f"评测失败（{exc.code}）：{exc.message}", file=sys.stderr)
        return 2
    except Exception as exc:  # noqa: BLE001
        print(f"评测执行异常：{exc}", file=sys.stderr)
        return 1

    out_path = _resolve_out(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    total = result.get("total_cases", 0)
    passed = result.get("passed_cases", 0)
    accuracy = result.get("accuracy", 0)
    print("NLQ 评测结果（与 EvalRun 同构）")
    print(f"  运行编号：#{result.get('id')}  模式：{result.get('mode')}  模型：{result.get('model') or '无（规则模式）'}")
    print(f"  用例总数：{total}  通过：{passed}  准确率：{accuracy:.4f}（{accuracy * 100:.2f}%）")
    by_behavior = result.get("by_behavior") or {}
    parts = []
    for key in ("ask", "clarify", "explain"):
        item = by_behavior.get(key) or {"total": 0, "passed": 0}
        parts.append(f"{BEHAVIOR_LABELS.get(key, key)} {item.get('passed', 0)}/{item.get('total', 0)}")
    print("  分行为通过率：" + "；".join(parts))
    b_status = result.get("baseline_status")
    if b_status == "completed":
        print(
            f"  裸 LLM 基线：completed，{result.get('baseline_passed')}/{result.get('baseline_total')}，"
            f"准确率 {result.get('baseline_accuracy')}"
        )
    else:
        print(f"  裸 LLM 基线：{b_status}（{result.get('baseline_note') or ''}）")
        if args.baseline and b_status == "skipped":
            print("  说明：未配置 LLM（provider=none），裸 LLM 基线已跳过，基线数字为 null（不编造）。")
    failed = [r for r in (result.get("case_results") or []) if not r.get("passed")]
    if failed:
        print(f"  失败用例（{len(failed)} 条）：")
        for r in failed:
            print(f"    - {r.get('case_id')}：{r.get('failure_reason')}")
    else:
        print("  失败用例：无")
    print(f"  结果文件：{out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
