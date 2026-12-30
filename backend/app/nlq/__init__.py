"""AI 问数模块（B3 实现）。

职责：
- 意图解析：规则模式（无模型即可用）为主，LLM provider 增强（mode=auto|rule|llm）
- QueryPlan 校验、歧义检测与反问（clarification）
- 确定性 SQL 编译器：口径固定过滤 + 用户筛选 + 维度分组 + 聚合，强制只读/超时/LIMIT
- 只读执行与结果校验（non_empty / row_count / filter_satisfied / ok）
- 答案组装：表格 + 图表建议 + 数字摘要 + 口径卡片 + SQL + 校验结果
- 概念解释 explain_concept：基于 seed_metrics.json 的 glossary + 口径卡片检索作答，不执行 SQL
- 问答历史 qa_history

硬规则：LLM 不写 SQL、不算数（数字只来自确定性执行结果）；口径必须 active。
契约见 docs/CONTRACT.md §4.4、§7。
"""
