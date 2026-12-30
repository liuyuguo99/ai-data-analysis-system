"""数据源模块（B1 实现）。

职责：
- CSV 上传导入（UTF-8 / GBK 自动识别）到 data/demo.duckdb 作为 upload_ 前缀表
- 表元数据与字段画像（写入 SQLite tables / columns，profile_json）
- 数据源记录维护（datasources）
接口契约见 docs/CONTRACT.md §4.1。
"""
