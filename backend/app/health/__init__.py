"""数据体检模块（B1 实现）。

职责：
- 从 data/seed_health_rules.json 种子化默认 25 条规则（health_rules，is_default=1）
- 8 类确定性规则引擎：null_rate / uniqueness / enum_domain / value_range /
  freshness / row_volume / cross_table_consistency / diff_consistency
- 规则 CRUD、执行体检、报告持久化（health_runs / health_issues）、HTML/JSON 导出

阈值语义、证据结构 evidence_json 见 docs/CONTRACT.md §6，务必与 scripts/gen_demo_data.py
中的自检实现保持一致（同一份数据应得到相同的触发规则与计数）。
"""
