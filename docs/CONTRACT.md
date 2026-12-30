# AI 数据分析系统 · 前后端接口与数据契约（v1.1）

- 版本：**v1.1（B5 集成收尾同步，2026-12-30）**；v1.0（B0 定稿，2026-12-30）
- 状态：**唯一契约，后续批次必须遵守**。任何字段/接口变更都必须先改本文件并递增版本号、在 §12 记录变更。
- 配套文件：
  - 演示库与数据字典：`data/demo.duckdb`（生成物）、`data/demo_dictionary.md`
  - 种子口径与术语表：`data/seed_metrics.json`
  - 默认体检规则模板：`data/seed_health_rules.json`（25 条）
  - 已知问题故障清单：`data/demo_faults.json`（18 个）
  - 评测集初稿：`data/eval_set.json`（41 条）
  - 后端骨架：`backend/app/`（SQLite 元数据 DDL 已落在 `backend/app/storage.py`）

> **数据声明**：演示库全部为程序合成的政务政务服务数据（虚构区县/部门/事项/办件/评价），不含任何真实单位名称、个人姓名、证件号、手机号或真实业务数据。演示数据只落 DuckDB（`data/demo.duckdb`），不接真实数据库。

---

## 目录

1. [总则与全局约定](#1-总则与全局约定)
2. [端口、前端路由与页面清单](#2-端口前端路由与页面清单)
3. [SQLite 元数据表结构](#3-sqlite-元数据表结构)
4. [REST API 清单](#4-rest-api-清单)
5. [共享数据结构与字段定义](#5-共享数据结构与字段定义)
6. [体检规则类型、阈值语义与证据结构](#6-体检规则类型阈值语义与证据结构)
7. [NLQ 语义层约定（确定性规则）](#7-nlq-语义层约定确定性规则)
8. [演示库 DuckDB Schema 与数据文件约定](#8-演示库-duckdb-schema-与数据文件约定)
9. [对拍引擎约定](#9-对拍引擎约定)
10. [反馈与评测约定](#10-反馈与评测约定)
11. [LLM Provider 接口契约](#11-llm-provider-接口契约)
12. [批次边界、实现顺序与变更记录](#12-批次边界实现顺序与变更记录)

---

## 1. 总则与全局约定

### 1.1 技术栈与形态

| 项 | 约定 |
|---|---|
| 后端 | Python 3.12 + FastAPI + Uvicorn + Pydantic v2 + DuckDB + SQLite（元数据）+ httpx（LLM） |
| 前端 | Vue 3 + TypeScript + Vite + Element Plus + ECharts + vue-router（hash 模式） |
| 形态 | 本地单用户，无登录/无权限体系；生产单进程 FastAPI 同时托管前端 `frontend/dist` |
| 演示数据 | 仅政务政务服务合成数据；不接 MySQL（放 v0.2）；不访问外网 GitHub |
| 模型 | 第一步默认不接模型（`provider="none"`）；支持 `openai_compatible`（云端 OpenAI 兼容 API）与 `ollama`（本地）；**所有功能必须有确定性规则兜底** |

### 1.2 编码、路径、时间

- 请求/响应均为 UTF-8 JSON（文件上传/下载除外）；字段名统一 `snake_case`。
- API 前缀：**`/api`**；端口默认 **`8790`**（后端），前端开发端口 `5173`，Vite 代理 `/api` → `http://127.0.0.1:8790`。
- 时间统一 **ISO 8601 字符串**，项目内为本地时间、无时区后缀：
  - 日期时间：`YYYY-MM-DDTHH:MM:SS`（例：`2026-11-30T23:59:59`）
  - 日期：`YYYY-MM-DD`（例：`2026-12-30`）
- DuckDB 中表不建 schema 前缀（`main`）；SQL 中表名/字段名均为英文 `snake_case`。
- 中文错误信息。

### 1.3 统一错误响应格式（写死）

**所有非 2xx 响应**统一返回且仅返回两个字段：

```json
{ "code": "METRIC_NOT_FOUND", "message": "口径不存在：m_not_exist" }
```

- `code`：大写 `UPPER_SNAKE_CASE` 错误码（见 §5.10 错误码目录）。
- `message`：中文说明，可直接展示给用户。
- 不允许出现 FastAPI 默认的 `{"detail": ...}` 结构；后端 `main.py` 已注册统一异常处理（`ApiError`、`RequestValidationError`、`HTTPException`、未知异常）。
- 成功响应不加外层 envelope：单个资源直接返回对象，列表统一返回 `{"items": [...], "total": <int>}`。

### 1.4 HTTP 状态码与通用约定

| 状态码 | 用途 |
|---|---|
| 200 | 查询成功、更新成功、动作执行成功（run/enable/disable/rollback 等） |
| 201 | 创建资源成功（上传、新建规则/口径/反馈/评测用例/评测运行、确认入库） |
| 400 | 业务校验失败（如 `INVALID_FORMULA`、`KEY_COLUMN_MISSING`、`LLM_NOT_CONFIGURED`） |
| 404 | 资源不存在（`METRIC_NOT_FOUND`、`TABLE_NOT_FOUND`、`RUN_NOT_FOUND` 等） |
| 409 | 唯一性冲突（`METRIC_NAME_EXISTS`、`METRIC_ID_EXISTS`、`TABLE_EXISTS`、`EVAL_CASE_EXISTS`） |
| 413 | 上传文件过大（> 20MB） |
| 422 | 请求体参数校验失败（`VALIDATION_ERROR`）或设置校验失败（`INVALID_SETTINGS`） |
| 500 | `INTERNAL_ERROR`、`DEMO_DB_NOT_FOUND` |
| 501 | `NOT_IMPLEMENTED`（B0 骨架占位接口） |
| 502 | `LLM_CALL_FAILED`（显式 `mode="llm"` 调用模型失败） |

- 所有接口默认同步执行（演示库规模下体检 < 30s、规则模式评测 < 10s、对拍 < 5s）。
- 资源 ID 类型：
  - **字符串 ID**：口径 `metrics.id`（如 `m_case_volume`）、体检规则 `health_rules.id`（如 `hr_cases_region_code_null_rate`）、评测用例 `eval_cases.id`（如 `q01`、`fb_1`）、对拍数据集 `diff_datasets.id`（`ds_<8hex>`）、故障 `F01`~`F18`。
  - **整数自增 ID**：数据源、体检运行、体检问题、反馈、问答历史、对拍任务、评测运行。
- 分页参数统一 `limit`（默认 20，最大 100）与 `offset`（默认 0）；列表默认按 `id` 降序（除特别注明）。
- 本契约中所有 JSON 示例均为示意，数字以实际运行结果为准。

### 1.5 数据目录约定

| 路径 | 类型 | 说明 | 是否入库 |
|---|---|---|---|
| `data/demo.duckdb` | 生成物 | 演示库 DuckDB（schema `main`） | 否（.gitignore） |
| `data/app.db` | 生成物 | 应用 SQLite 元数据库 | 否 |
| `data/uploads/` | 生成物 | CSV 上传文件、对拍上传数据集 | 否 |
| `data/reports/` | 生成物 | 导出报告可落盘备份（下载响应不依赖它）；`start.bat` 后台日志 `server.*.log` 亦在此 | 否 |
| `data/app.pid` | 运行时 | `start.bat` 写入的 8790 监听进程 PID，`stop.bat` 读取并清理 | 否 |
| `data/csv/` | 生成物 | `gen_demo_data.py --csv` 导出的各表 CSV | 否 |
| `data/eval_set.json` | 种子数据 | 评测集初稿（41 条） | **是** |
| `data/seed_metrics.json` | 种子数据 | 13 条种子口径 + 12 条术语表（glossary 在本文件内，不另建 `glossary.json`） | **是** |
| `data/seed_health_rules.json` | 种子数据 | 25 条默认体检规则模板（生成器产出，B1 用于种子化 `health_rules`） | **是** |
| `data/demo_faults.json` | 验收数据 | 18 个预埋数据质量问题清单（含实测证据，**不在演示界面展示**） | **是** |
| `data/demo_dictionary.md` | 文档 | 数据字典与统计口径说明 | **是** |
| `scripts/gen_demo_data.py` | 脚本 | 确定性演示库生成器 + 规则自检 | **是** |
| `scripts/eval_nlq.py` | 脚本 | 评测脚本（B4 实现执行逻辑，B0 为占位） | **是** |

---

## 2. 端口、前端路由与页面清单

- 后端端口：`8790`（可用环境变量 `AI_PORT` 覆盖；默认 `127.0.0.1`）。启动命令：
  ```bash
  .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8790 --app-dir backend
  ```
- 前端开发：`cd frontend && npm run dev`（`http://127.0.0.1:5173`，`/api` 代理到 `http://127.0.0.1:8790`）。
- 生产形态：`frontend/dist` 存在时，FastAPI 在 `/` 托管静态文件（hash 路由，无 SPA fallback 需求）。
- `start.bat` / `stop.bat`：已实现一键启停（B5 完善：检测端口/已运行避免双开、检查 `.venv` 与演示库、前端 `dist` 缺失或源码更新时自动 `npm run build`、后台启动 uvicorn 并等待 `/api/healthz` 就绪、PID 文件 `data/app.pid`、自动打开浏览器；`stop.bat` 按 PID 文件 + 端口 8790 查找占用进程并仅结束命令行匹配 `uvicorn`/`app.main` 的进程；端口 8790 为硬约定）。

前端路由（hash 模式，8 个页面：概览 + 7 个业务页面）：

| 路由 | 页面 | 主要接口 | 负责批次 |
|---|---|---|---|
| `#/home` | 概览（首页 / 开始体验引导） | `/api/tables`、`/api/health/runs`、`/api/metrics`、`/api/nlq/history`、`/api/diff`、`/api/eval/runs`（均只读既有接口，前端聚合） | B6 |
| `#/datasources` | 数据源 | `/api/datasources*`、`/api/tables*` | B1 |
| `#/health` | 数据体检 | `/api/health/*` | B1 |
| `#/metrics` | 口径中心 | `/api/metrics*` | B2 |
| `#/nlq` | AI 问数 | `/api/nlq*`、`/api/metrics/{id}`（卡片） | B3（B6 重构阅读流） |
| `#/diff` | 对拍 | `/api/diff*` | B4 |
| `#/feedback` | 反馈与评测 | `/api/feedback*`、`/api/eval*` | B4 |
| `#/settings` | 设置 | `/api/settings` | B3 表单 / B5 完善 |

`/` 与未知路由重定向到 `#/home`（B6 起；此前为 `#/datasources`）。问数页 `#/nlq` 使用更窄的阅读列宽度（前端布局，不影响接口）。

---

## 3. SQLite 元数据表结构

- 文件：`data/app.db`；连接：`backend/app/storage.py` 的 `get_meta_conn()` / `meta_conn()`；初始化：`init_meta_db()`（应用启动时自动执行，幂等建表 + 种子化内置数据源与默认设置）。
- 所有时间字段存 ISO 8601 字符串（见 §1.2）；JSON 字段以 `_json` 结尾，存 UTF-8 JSON 文本。
- 外键启用 `PRAGMA foreign_keys = ON`。
- **字段名映射**：SQLite 为避免关键字使用 `table_name` / `column_name`，API JSON 中统一为 `table` / `column`。

### 3.1 DDL（与 `backend/app/storage.py:META_SCHEMA_SQL` 完全一致）

```sql
CREATE TABLE IF NOT EXISTS datasources (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    type         TEXT NOT NULL CHECK (type IN ('duckdb_demo', 'csv_upload')),
    name         TEXT NOT NULL,
    path         TEXT,
    table_name   TEXT,
    status       TEXT NOT NULL DEFAULT 'connected',
    config_json  TEXT NOT NULL DEFAULT '{}',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tables (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    datasource_id       INTEGER NOT NULL REFERENCES datasources(id) ON DELETE CASCADE,
    table_name          TEXT NOT NULL,
    row_count           INTEGER NOT NULL DEFAULT 0,
    column_count        INTEGER NOT NULL DEFAULT 0,
    description         TEXT,
    profile_updated_at  TEXT,
    created_at          TEXT NOT NULL,
    UNIQUE (datasource_id, table_name)
);

CREATE TABLE IF NOT EXISTS columns (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    table_id      INTEGER NOT NULL REFERENCES tables(id) ON DELETE CASCADE,
    column_name   TEXT NOT NULL,
    ordinal       INTEGER NOT NULL,
    data_type     TEXT NOT NULL,
    nullable      INTEGER NOT NULL DEFAULT 1,
    profile_json  TEXT,
    updated_at    TEXT NOT NULL,
    UNIQUE (table_id, column_name)
);

CREATE TABLE IF NOT EXISTS health_rules (
    id           TEXT PRIMARY KEY,
    name         TEXT NOT NULL,
    table_name   TEXT NOT NULL,
    column_name  TEXT,
    rule_type    TEXT NOT NULL CHECK (rule_type IN (
                     'null_rate', 'uniqueness', 'enum_domain', 'value_range',
                     'freshness', 'row_volume', 'cross_table_consistency', 'diff_consistency')),
    threshold    REAL,
    params_json  TEXT NOT NULL DEFAULT '{}',
    severity     TEXT NOT NULL DEFAULT 'medium' CHECK (severity IN ('high', 'medium', 'low')),
    enabled      INTEGER NOT NULL DEFAULT 1,
    is_default   INTEGER NOT NULL DEFAULT 0,
    description  TEXT,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS health_runs (
    id                       INTEGER PRIMARY KEY AUTOINCREMENT,
    status                   TEXT NOT NULL DEFAULT 'completed',
    rules_total              INTEGER NOT NULL DEFAULT 0,
    rules_passed             INTEGER NOT NULL DEFAULT 0,
    issues_total             INTEGER NOT NULL DEFAULT 0,
    issues_by_severity_json  TEXT NOT NULL DEFAULT '{}',
    issues_by_rule_type_json TEXT NOT NULL DEFAULT '{}',
    duration_ms              INTEGER,
    error_message            TEXT,
    started_at               TEXT NOT NULL,
    finished_at              TEXT
);

CREATE TABLE IF NOT EXISTS health_issues (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id         INTEGER NOT NULL REFERENCES health_runs(id) ON DELETE CASCADE,
    rule_id        TEXT,
    rule_type      TEXT NOT NULL,
    table_name     TEXT NOT NULL,
    column_name    TEXT,
    severity       TEXT NOT NULL CHECK (severity IN ('high', 'medium', 'low')),
    title          TEXT NOT NULL,
    description    TEXT,
    evidence_json  TEXT NOT NULL DEFAULT '{}',
    suggestion     TEXT,
    status         TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'ignored', 'resolved')),
    created_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_health_issues_run ON health_issues(run_id);

CREATE TABLE IF NOT EXISTS metrics (
    id                  TEXT PRIMARY KEY,
    name                TEXT NOT NULL UNIQUE,
    aliases_json        TEXT NOT NULL DEFAULT '[]',
    definition          TEXT NOT NULL DEFAULT '',
    base_table          TEXT,
    base_joins_json     TEXT NOT NULL DEFAULT '[]',
    dimensions_json     TEXT NOT NULL DEFAULT '[]',
    filters_json        TEXT NOT NULL DEFAULT '[]',
    time_field          TEXT,
    formula             TEXT,
    source_sql          TEXT,
    source_tables_json  TEXT NOT NULL DEFAULT '[]',
    owner               TEXT NOT NULL DEFAULT 'owner',
    status              TEXT NOT NULL DEFAULT 'draft' CHECK (status IN ('draft', 'active', 'disabled')),
    unit                TEXT,
    is_additive         INTEGER,
    precision           INTEGER,
    current_version     INTEGER NOT NULL DEFAULT 1,
    change_note         TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metric_versions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    metric_id      TEXT NOT NULL REFERENCES metrics(id) ON DELETE CASCADE,
    version        INTEGER NOT NULL,
    snapshot_json  TEXT NOT NULL,
    change_note    TEXT,
    created_by     TEXT NOT NULL DEFAULT 'local_user',
    created_at     TEXT NOT NULL,
    UNIQUE (metric_id, version)
);
CREATE INDEX IF NOT EXISTS idx_metric_versions_metric ON metric_versions(metric_id);

CREATE TABLE IF NOT EXISTS sql_imports (
    id                        INTEGER PRIMARY KEY AUTOINCREMENT,
    filename                  TEXT,
    raw_sql                   TEXT NOT NULL,
    draft_json                TEXT NOT NULL DEFAULT '{}',
    parse_status              TEXT NOT NULL DEFAULT 'ok' CHECK (parse_status IN ('ok', 'partial', 'failed')),
    parser                    TEXT,
    warnings_json             TEXT NOT NULL DEFAULT '[]',
    confirmed_metric_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at                TEXT NOT NULL,
    confirmed_at              TEXT
);

CREATE TABLE IF NOT EXISTS qa_history (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    question         TEXT NOT NULL,
    mode             TEXT,
    answer_type      TEXT NOT NULL CHECK (answer_type IN ('answer', 'clarification')),
    intent           TEXT,
    plan_json        TEXT,
    sql              TEXT,
    answer_json      TEXT NOT NULL,
    metric_ids_json  TEXT NOT NULL DEFAULT '[]',
    validation_json  TEXT,
    parser           TEXT,
    latency_ms       INTEGER,
    feedback_status  TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qa_history_created ON qa_history(created_at);

CREATE TABLE IF NOT EXISTS feedback (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    qa_id               INTEGER NOT NULL REFERENCES qa_history(id) ON DELETE CASCADE,
    rating              TEXT NOT NULL CHECK (rating IN ('up', 'down')),
    error_type          TEXT,
    note                TEXT,
    correct_value       TEXT,
    status              TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'fixing', 'fixed', 'rejected')),
    resolution_note     TEXT,
    regression_case_id  TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_feedback_qa ON feedback(qa_id);

CREATE TABLE IF NOT EXISTS eval_cases (
    id                        TEXT PRIMARY KEY,
    question                  TEXT NOT NULL,
    expected_behavior         TEXT,
    expected_intent           TEXT,
    expected_metric_id        TEXT,
    expected_candidates_json  TEXT NOT NULL DEFAULT '[]',
    expected_terms_json       TEXT NOT NULL DEFAULT '[]',
    expected_dimensions_json  TEXT NOT NULL DEFAULT '[]',
    expected_filters_json     TEXT NOT NULL DEFAULT '[]',
    expected_time_range_json  TEXT,
    expected_granularity      TEXT,
    expected_limit            INTEGER,
    expected_sort             TEXT,
    expected_note             TEXT,
    expected_answer_json      TEXT,
    expected_sql              TEXT,
    source                    TEXT NOT NULL DEFAULT 'seed' CHECK (source IN ('seed', 'feedback')),
    active                    INTEGER NOT NULL DEFAULT 1,
    feedback_id               INTEGER,
    created_at                TEXT NOT NULL,
    updated_at                TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS eval_runs (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    mode                   TEXT NOT NULL DEFAULT 'rule',
    model                  TEXT,
    total_cases            INTEGER NOT NULL DEFAULT 0,
    passed_cases           INTEGER NOT NULL DEFAULT 0,
    accuracy               REAL NOT NULL DEFAULT 0,
    baseline_status        TEXT NOT NULL DEFAULT 'skipped',
    baseline_total         INTEGER,
    baseline_passed        INTEGER,
    baseline_accuracy      REAL,
    baseline_note          TEXT,
    baseline_results_json  TEXT,
    case_results_json      TEXT NOT NULL DEFAULT '[]',
    created_at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS diff_datasets (
    id            TEXT PRIMARY KEY,
    filename      TEXT,
    name          TEXT,
    table_name    TEXT,
    columns_json  TEXT NOT NULL DEFAULT '[]',
    row_count     INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS diff_tasks (
    id                   INTEGER PRIMARY KEY AUTOINCREMENT,
    name                 TEXT,
    side_a_ref_json      TEXT NOT NULL,
    side_b_ref_json      TEXT NOT NULL,
    keys_json            TEXT NOT NULL DEFAULT '[]',
    compare_columns_json TEXT,
    tolerance_json       TEXT NOT NULL DEFAULT '{}',
    agg_json             TEXT NOT NULL DEFAULT '[]',
    status               TEXT NOT NULL,
    result_json          TEXT NOT NULL DEFAULT '{}',
    duration_ms          INTEGER,
    created_at           TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key         TEXT PRIMARY KEY,
    value_json  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
```

### 3.2 关键约束与版本号规则（写死）

1. **口径版本（`metrics.current_version` / `metric_versions`）**
   - 新建口径（`POST /api/metrics` 或 `import-sql/confirm`）：`current_version = 1`，写入 `metric_versions(metric_id, version=1, snapshot_json, change_note, created_by="local_user", created_at)`。
   - 每次 `PUT /api/metrics/{id}` 成功：`current_version = current_version + 1`，把更新后的完整 Metric 快照写入 `metric_versions`（同一事务）。
   - `POST /api/metrics/{id}/rollback`：不删除历史；读取目标版本快照，把其内容作为**新版本**（`current_version + 1`）写入 `metrics` 与 `metric_versions`，`change_note` 默认 `回滚至 v{version}`。
   - `enable` / `disable`：只改 `metrics.status`，**不递增版本、不写快照**。
   - `DELETE /api/metrics/{id}`：级联删除 `metric_versions`（不可恢复）。
   - `snapshot_json` 存完整 Metric 对象（含 `version` 字段等于该版本号，驱动层内部字段不含 DB 时间戳可省略；B2 统一写入含 `id,name,aliases,definition,base_table,base_joins,dimensions,filters,time_field,formula,source_sql,source_tables,owner,status,unit,is_additive,precision,version,change_note`）。
   - 种子口径：B2 首次启动（`metrics` 表为空）时读取 `data/seed_metrics.json` 的 `metrics` 导入为 `status="active"`、`version=1`，`created_by="seed"`、`change_note="种子口径"`；术语表 `glossary` 不落 SQLite，由概念解释模块直接读取该文件（如后续落库需更新本契约）。
2. **体检规则**：B1 首次启动（`health_rules` 表为空）时读取 `data/seed_health_rules.json` 导入全部 25 条（保留 `id`，`is_default=1`）。默认规则可修改阈值/启停，也可删除；`POST /api/health/rules` 新建规则 `is_default=0`。
3. **设置**：`app_settings` 存两行：`key="llm_config"`（value_json 含 `provider,base_url,api_key,model,timeout_s`，默认 `provider="none"`）与 `key="guardrails"`（`query_timeout_s=15,max_rows=1000`）。`init_meta_db()` 已种子化。
4. **问答历史**：每次 `POST /api/nlq/ask` 无论返回 answer 还是 clarification 都写入 `qa_history`（`answer_json` 存完整 NLQAnswer；`metric_ids_json` 存引用口径 ID 数组；`plan_json` 存 QueryPlan；`sql` 存生成 SQL；`validation_json` 存 validation）。
5. **反馈**：`POST /api/feedback` 每次创建新行并更新对应 `qa_history.feedback_status = rating`（以最新一条反馈为准）；`feedback.regression_case_id` 指向沉淀出的 `eval_cases.id`。
6. **删除语义**：`DELETE` 为硬删除；不存在返回 404；成功返回 `{"deleted": true, "id": <id>}`。

---

## 4. REST API 清单

> 所有路径前缀 `/api`。下表「B0」表示 B0 已实现可用，其余为接口契约（B0 返回 501 `NOT_IMPLEMENTED`，由对应批次实现）。

### 4.1 系统与数据源（B0 已实现 healthz / datasources / tables；B1 实现 upload / profile）

#### GET `/api/healthz`（B0 已实现）

健康检查，HTTP 恒为 200。

```json
{
  "status": "ok",
  "app": "AI 数据分析系统",
  "version": "0.1.0",
  "time": "2026-12-30T10:30:00",
  "port": 8790,
  "checks": {
    "demo_db": { "ok": true, "path": "data/demo.duckdb", "tables": ["case_evals","case_steps","cases","demo_meta","dim_department","dim_item","dim_region"], "error": null },
    "meta_db": { "ok": true, "path": "data/app.db" }
  }
}
```

`status`: `ok`（两个库均正常）| `degraded`（任一异常，`checks.*.ok=false`）。

#### GET `/api/datasources`（B0 已实现）

```json
{
  "items": [
    {
      "id": 1,
      "type": "duckdb_demo",
      "name": "内置演示库（政务合成数据）",
      "path": "data/demo.duckdb",
      "table_name": null,
      "status": "connected",
      "config": { "disclaimer": "全部为合成数据" },
      "created_at": "2026-12-30T10:00:00"
    }
  ],
  "total": 1
}
```

`type`：`duckdb_demo`（内置演示库，始终 1 条）| `csv_upload`（CSV 上传数据源，每个上传表 1 条）。

#### POST `/api/datasources/upload`（B1）

`multipart/form-data`：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `file` | File | 是 | CSV 文件，≤ 20MB |
| `table_name` | string | 否 | 目标表名；缺省由文件名清洗（小写字母数字下划线，数字开头加前缀 `upload_`，再加 `upload_` 前缀若未以 `upload_` 开头？规则：清洗后若不以 `upload_` 开头则加 `upload_` 前缀）；正则 `^[a-z_][a-z0-9_]{1,63}$` |
| `encoding` | string | 否 | `auto`（默认）\| `utf-8` \| `gbk`；`auto` 先试 `utf-8-sig` 再试 `gbk` |
| `datasource_name` | string | 否 | 数据源显示名，默认原文件名 |

成功 `201`：

```json
{
  "id": 2,
  "type": "csv_upload",
  "name": "示例数据.csv",
  "path": "data/uploads/20261230_a1b2c3_示例数据.csv",
  "table_name": "upload_demo_sales",
  "status": "connected",
  "columns": [ { "name": "id", "type": "BIGINT" }, { "name": "region", "type": "VARCHAR" } ],
  "row_count": 120,
  "created_at": "2026-12-30T10:30:00"
}
```

- 文件落盘 `data/uploads/`；在 DuckDB `main` 中创建真实表（DuckDB `read_csv_auto` 推断列类型，表名必须唯一）；同时写 `datasources`、`tables`、`columns` 元数据。
- 错误：`400 EMPTY_FILE`、`400 INVALID_FILE`（非 CSV/无法解析/编码失败/表名非法）、`409 TABLE_EXISTS`、`413 FILE_TOO_LARGE`。

#### GET `/api/tables`（B0 已实现）

列出演示库 6 张业务表 + 已上传表（排除 `demo_meta`）。

```json
{
  "items": [
    { "table": "cases", "row_count": 80002, "column_count": 14, "source": "demo", "description": "办件主表（受理、办结、状态、时限等）" },
    { "table": "dim_department", "row_count": 10, "column_count": 3, "source": "demo", "description": "部门维度表（虚构科室，10 行）" }
  ],
  "total": 6
}
```

`source`: `demo` | `upload`。

#### GET `/api/tables/{table}/profile`（B1）

按表实时计算并缓存字段画像（写回 `tables`/`columns` 元数据；画像展示空值率、唯一性、枚举分布等，为体检做铺垫）。

```json
{
  "table": "cases",
  "row_count": 80002,
  "column_count": 14,
  "source": "demo",
  "profiled_at": "2026-12-30T10:31:00",
  "as_of_date": "2026-12-30",
  "columns": [
    {
      "name": "region_code",
      "type": "VARCHAR",
      "ordinal": 4,
      "nullable": true,
      "null_count": 6400,
      "null_rate": 0.079998,
      "distinct_count": 8,
      "min": "QC01",
      "max": "XQ02",
      "top_values": [ { "value": "QC01", "count": 12345 } ],
      "sample_values": ["QC01", "QC02"]
    }
  ]
}
```

- `columns` 顺序按 `ordinal`（DDL 列顺序）升序；`top_values` 最多 5 项（按 count 降序，NULL 不列入）；`sample_values` 最多 5 个非空去重值；数值/时间列给出 `min`/`max`（JSON 数字或 ISO 字符串；无可比较值时为 `null`），字符串列给出字典序 min/max；`distinct_count` 精确去重计数（NULL 不计入）。
- 错误：`404 TABLE_NOT_FOUND`。

---

### 4.2 数据体检（B1 实现）

#### GET `/api/health/rules`

Query：`table`（可选）、`rule_type`（可选，8 类枚举）、`enabled`（可选 `true|false`）。按 `id` 升序。

```json
{
  "items": [
    {
      "id": "hr_uniq_cases_case_id",
      "name": "cases.case_id 唯一性",
      "table": "cases",
      "column": "case_id",
      "rule_type": "uniqueness",
      "threshold": 0,
      "params": { "key_columns": ["case_id"] },
      "severity": "high",
      "enabled": true,
      "is_default": true,
      "description": "办件编号 case_id 应唯一，重复多余行数不得超过 0",
      "created_at": "2026-12-30T10:00:00",
      "updated_at": "2026-12-30T10:00:00"
    }
  ],
  "total": 25
}
```

#### POST `/api/health/rules` → `201`

请求体 `HealthRuleCreate`：

| 字段 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `id` | 否 | 服务端生成 `hr_<8hex>` | 正则 `^[a-z][a-z0-9_]{2,63}$`；冲突 `409 RULE_ID_EXISTS` |
| `name` | 是 | — | 规则名称 |
| `table` | 是 | — | 必须是演示库/已上传存在的表，否则 `400 INVALID_RULE_CONFIG` |
| `column` | 否 | `null` | 组合键唯一性/汇总类规则可为 `null` |
| `rule_type` | 是 | — | §6 八类枚举之一 |
| `threshold` | 否 | 按规则类型默认（§6.1） | 实时 `REAL`，语义随类型 |
| `params` | 否 | `{}` | 规则参数（§6.2） |
| `severity` | 否 | `"medium"` | `high|medium|low` |
| `enabled` | 否 | `true` | — |
| `description` | 否 | `""` | 说明 |

返回 `201` HealthRule（`is_default=false`）。参数校验失败 `400 INVALID_RULE_CONFIG`。

#### PUT `/api/health/rules/{rule_id}`

请求体为部分更新：`{name?, column?, threshold?, params?, severity?, enabled?, description?}`（`table`/`rule_type` 不可改）。返回 `200` HealthRule。`404 RULE_NOT_FOUND`；配置非法 `400 INVALID_RULE_CONFIG`。

#### DELETE `/api/health/rules/{rule_id}`

`200 {"deleted": true, "id": "hr_..."}`；`404 RULE_NOT_FOUND`。

#### POST `/api/health/run`

请求体（可空 `{}`）：

```json
{ "rule_ids": ["hr_null_cases_region_code"], "tables": ["cases"] }
```

- 不传 `rule_ids` 时执行全部 `enabled=true` 的规则；传了则只执行给定 ID（即使 disabled，显式指定即执行）。`tables` 可选，按规则 `table` 过滤。
- 同步执行并落库 `health_runs` + `health_issues`；返回 `200` **HealthReport**（完整报告，含 `issues`）。
- 错误：`400 NO_RULES_MATCH`（筛选后无规则）。
- 要求：检查必须下推 SQL 在 DuckDB 内聚合，不拉全量数据；演示库全部 25 条规则总耗时 < 30s（参考实现见 `scripts/gen_demo_data.py:eval_rule`，同一语义）。

#### GET `/api/health/runs`

Query：`limit`（默认 20，最大 100）、`offset`（默认 0）。按 `id` 降序。

```json
{
  "items": [
    {
      "id": 1,
      "status": "completed",
      "started_at": "2026-12-30T10:35:00",
      "finished_at": "2026-12-30T10:35:02",
      "duration_ms": 1850,
      "rules_total": 25,
      "rules_passed": 7,
      "issues_total": 18,
      "issues_by_severity": { "high": 12, "medium": 5, "low": 1 },
      "issues_by_rule_type": { "null_rate": 3, "uniqueness": 2, "enum_domain": 3, "value_range": 5, "freshness": 1, "row_volume": 1, "cross_table_consistency": 3 }
    }
  ],
  "total": 1
}
```

#### GET `/api/health/runs/{run_id}`

返回完整 HealthReport（见 §5.5.3）；`404 RUN_NOT_FOUND`。

#### GET `/api/health/runs/{run_id}/export?format=html|json`

- `format` 默认 `html`；非法值 `400 INVALID_FORMAT`；`404 RUN_NOT_FOUND`。
- 响应为文件下载：`Content-Disposition: attachment; filename="health_report_{run_id}.html"`（或 `.json`）；`html` 为自包含中文报告（概览 + 问题清单表格 + 证据 + 建议），`json` 为 HealthReport JSON。非 2xx 仍为统一 JSON 错误。

#### PUT `/api/health/issues/{issue_id}`（扩展，UI 标记问题状态）

请求体 `{ "status": "open" | "ignored" | "resolved" }`；返回 `200` HealthIssue；`404 ISSUE_NOT_FOUND`。

---

### 4.3 口径中心（B2 实现）

#### GET `/api/metrics`

Query：`status`（`draft|active|disabled`，可选）、`q`（按 name / aliases / definition 包含匹配，不区分大小写，可选）、`limit`（默认 100，最大 200）、`offset`（默认 0）。按 `id` 升序。返回 `{"items": [Metric...], "total": n}`。

#### GET `/api/metrics/{metric_id}`

返回 `200` Metric（含当前 `version`）；`404 METRIC_NOT_FOUND`。

#### POST `/api/metrics` → `201`

请求体 `MetricCreate`：

| 字段 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `id` | 否 | `m_<8hex>` | 正则 `^[a-z][a-z0-9_]{1,63}$`；冲突 `409 METRIC_ID_EXISTS` |
| `name` | 是 | — | 非空 ≤ 100 字符；全局唯一（不区分大小写比较）→ `409 METRIC_NAME_EXISTS` |
| `aliases` | 否 | `[]` | 同义词/别名数组（去重、去空白） |
| `definition` | 是 | — | 业务定义与口径说明（建议包含时间口径/固定过滤/口径陷阱） |
| `base_table` | 是 | — | 主表名（须存在于演示库/导入表） |
| `base_joins` | 否 | `[]` | 强制内连接 `[{table, on}]`（如评价口径固定 `case_evals JOIN cases`） |
| `dimensions` | 否 | `[]` | Dimension 对象数组（§5.1.2），`code` 不可重复 |
| `filters` | 否 | `[]` | 固定过滤 FilterCondition 数组（§5.1.3） |
| `time_field` | 是 | — | `表.字段`（须属于 `base_table` 或 `base_joins` 中表） |
| `formula` | 是 | — | 聚合表达式（如 `COUNT(*)`、`AVG(cases.actual_days)`、带 `CASE WHEN` 的占比式）；禁止子查询/多语句/分号/注释 |
| `source_sql` | 否 | `""` | 参考/审计 SQL（DuckDB 方言，单条只读 SELECT） |
| `source_tables` | 否 | `[base_table]` | 涉及的表名数组 |
| `owner` | 否 | `"owner"` | 负责人 |
| `status` | 否 | `"draft"` | `draft|active`；传 `active` 必须同时 `confirmed=true`，否则 `400 CONFIRM_REQUIRED` |
| `unit` | 否 | `""` | 单位（件/%/天/分/元…） |
| `is_additive` | 否 | `true` | 是否可加总 |
| `precision` | 否 | `0` | 小数位 0~6 |
| `change_note` | 否 | `"新建口径"` | 版本说明 |
| `confirmed` | 否 | `false` | 人工确认标志（仅创建 active 时必需） |

- 校验：`formula` 用 sqlglot（DuckDB 方言）解析为表达式且禁止 DML/子查询 → 否则 `400 INVALID_FORMULA`；`time_field` 格式/表归属非法 → `400 INVALID_TIME_FIELD`；`base_table` 不存在 → `400 TABLE_NOT_FOUND`；dimension/filter 结构非法 → `400 INVALID_METRIC`。
- 成功创建 `version=1` 并写 `metric_versions` 快照。

#### PUT `/api/metrics/{metric_id}`

请求体 `MetricUpdate`：可含 `name, aliases, definition, base_table, base_joins, dimensions, filters, time_field, formula, source_sql, source_tables, owner, unit, is_additive, precision, change_note`（均为可选；未传字段保持原值；`status` 不可通过 PUT 修改，传了忽略）。校验同 POST。**每次成功 PUT 即 `version+1` 并写快照**，`change_note` 缺省 `"更新口径"`。返回 `200` Metric。错误：`404 METRIC_NOT_FOUND`、`409 METRIC_NAME_EXISTS`、`400 INVALID_FORMULA` 等。

#### DELETE `/api/metrics/{metric_id}`

`200 {"deleted": true, "id": "m_..."}`；`404 METRIC_NOT_FOUND`。

#### GET `/api/metrics/{metric_id}/versions`

按 `version` 降序：

```json
{
  "items": [
    {
      "metric_id": "m_case_volume",
      "version": 2,
      "snapshot": { "...": "完整 Metric 快照（version=2）" },
      "change_note": "调整定义措辞",
      "created_by": "local_user",
      "created_at": "2026-12-30T11:00:00"
    }
  ],
  "total": 1
}
```

`404 METRIC_NOT_FOUND`。

#### POST `/api/metrics/{metric_id}/rollback`

请求体 `{ "version": 1, "change_note": "可选，默认 回滚至 v1" }`。目标版本不存在 `404 VERSION_NOT_FOUND`；口径不存在 `404 METRIC_NOT_FOUND`。返回回滚后新版本 Metric（`version = 旧 current_version + 1`）。（v1.1 澄清：按 §3.2 字面，快照含 `status`，回滚会一并恢复目标版本快照中的 `status`；`enable`/`disable` 不写快照，故回滚后的状态以目标版本快照为准。）

#### POST `/api/metrics/{metric_id}/enable` / POST `/api/metrics/{metric_id}/disable`

启用（`draft|disabled → active`）/ 停用（`→ disabled`）；幂等（已处于目标状态返回当前 Metric）；不递增版本。返回 `200` Metric；`404 METRIC_NOT_FOUND`。

#### POST `/api/metrics/import-sql`

请求体：

```json
{ "sql": "SELECT date_trunc('month', accept_time) AS month, COUNT(*) AS cnt FROM cases WHERE case_status <> '已撤销' GROUP BY 1", "filename": "办件量.sql" }
```

成功 `200`（只解析出草案，**不落 metrics**；记录 `sql_imports` 行）：

```json
{
  "import_id": 1,
  "parse_status": "ok",
  "parser": "rule",
  "statements_total": 1,
  "drafts": [
    {
      "draft_id": "draft_1",
      "name": "办件量",
      "aliases": ["办件量"],
      "definition": "由 SQL 导入自动生成的草案，请人工确认业务含义。",
      "base_table": "cases",
      "base_joins": [],
      "dimensions": [],
      "filters": [
        { "field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件" }
      ],
      "time_field": "cases.accept_time",
      "formula": "COUNT(*)",
      "source_sql": "SELECT date_trunc('month', accept_time) AS month, COUNT(*) AS cnt FROM cases WHERE case_status <> '已撤销' GROUP BY 1",
      "source_tables": ["cases"],
      "owner": "owner",
      "status": "draft",
      "unit": null,
      "is_additive": null,
      "precision": null,
      "confidence": 0.85,
      "warnings": ["未识别到明确维度字段，可在确认前手动补充"],
      "parser": "rule",
      "raw_sql": "SELECT date_trunc('month', accept_time) AS month, COUNT(*) AS cnt FROM cases WHERE case_status <> '已撤销' GROUP BY 1"
    }
  ],
  "warnings": []
}
```

解析规则（确定性，sqlglot DuckDB 方言）：
- 支持分号分隔的多条语句；逐条解析。非 SELECT 语句或解析失败 → 跳过该条并写入 `warnings`（含语句序号与原因），不瞎猜。
- `base_table` = FROM 的首表；`source_tables` = 全部 FROM/JOIN 表。
- `formula` = SELECT 中聚合表达式（COUNT/SUM/AVG/MIN/MAX 或占比表达式）；能识别别名则尽量生成指标名。复杂表达式无法拆分时保留表达式并给 warning、降低 `confidence`。
- `time_field`：优先识别 `date_trunc/window` 与 WHERE 时间比较里的时间列（如 `accept_time`/`finish_time`/`eval_time`），找不到时置 `null` 并 warning。
- `filters`：WHERE 中非时间范围的等值/不等/IN 等谓词抽取为固定过滤（`field` 用 `表.列` 全限定）；时间范围条件不计入固定过滤。
- `dimensions`：GROUP BY 列若属于已知维度列（`region_code→region`、`dept_code→dept`、`item_code→item`、`item_type→item_type`、`apply_channel→channel`、`applicant_type→applicant_type`、`eval_channel→eval_channel`）则映射为 Dimension；未知列给 warning。
- 配置了 LLM 时：`parser="rule+llm"`，仅用 LLM 润色 name/aliases/definition（不修改 formula/source_sql/filters/time_field）；LLM 失败回退 `rule` 并 warning。
- `parse_status`：`ok`（所有语句产出完整草案且无 warning）；`partial`（有草案但有 skipped 语句/warning/字段缺失）；`failed`（所有语句都无法解析，`drafts=[]`，`warnings` 说明原因）。`failed`/`partial` 仍返回 `200`，由前端明确提示。（v1.1 澄清：以规则文字为准，任意 warning 即 `partial`；不对「纯时间维度/无维度」的常见指标 SQL 追加「未识别到明确维度字段」warning，仅对未知/无法归属的 GROUP BY 列、OR/LIKE、缺失聚合/时间字段等真实不确定项给出 warning；因此上方示例 SQL 的实际结果为 `parse_status="ok"`、`warnings=[]`。）
- 错误：`400 EMPTY_SQL`。

#### POST `/api/metrics/import-sql/confirm` → `201`

请求体（人工在草案编辑页修改后提交，可一次确认多条）：

```json
{
  "import_id": 1,
  "metrics": [
    {
      "draft_id": "draft_1",
      "name": "办件量",
      "aliases": ["办件量", "受理量"],
      "definition": "按受理时间统计受理办件数，排除已撤销",
      "base_table": "cases",
      "base_joins": [],
      "dimensions": [],
      "filters": [ { "field": "cases.case_status", "op": "ne", "value": "已撤销" } ],
      "time_field": "cases.accept_time",
      "formula": "COUNT(*)",
      "source_sql": "SELECT ...",
      "source_tables": ["cases"],
      "owner": "owner",
      "status": "active",
      "unit": "件",
      "is_additive": true,
      "precision": 0,
      "change_note": "SQL 导入确认入库"
    }
  ]
}
```

- `metrics` 每项按 `MetricCreate` 校验，`status` 默认 `"active"`（人工确认即生效，无需再传 `confirmed`）。
- 原子事务：任一条校验失败/重名冲突则整批不落库（`409 METRIC_NAME_EXISTS` / `400 INVALID_FORMULA` 等）。
- 成功：创建口径（各 `version=1`，写快照），更新 `sql_imports.confirmed_metric_ids_json` 与 `confirmed_at`；返回 `201 {"import_id": 1, "created": [Metric...]}`。
- 错误：`404 IMPORT_NOT_FOUND`、`400 EMPTY_CONFIRM`（metrics 为空）。

---

### 4.4 AI 问数（B3 实现）

#### POST `/api/nlq/ask`

请求体：

```json
{ "question": "上个月各区县的办件量是多少？", "mode": "auto" }
```

| 字段 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `question` | 是 | — | 中文自然问句，去空白后非空、≤ 500 字符 |
| `mode` | 否 | `"auto"` | `auto`：配置了 LLM 则优先 LLM 解析、失败回退规则；`rule`：强制规则模式；`llm`：强制 LLM 解析（未配置 → `400 LLM_NOT_CONFIGURED`；调用失败 → `502 LLM_CALL_FAILED`） |

成功 `200` 返回 **NLQAnswer**（§5.4）；每次调用都写入 `qa_history` 并返回 `id`。
错误：`400 EMPTY_QUESTION`、`400 LLM_NOT_CONFIGURED`、`502 LLM_CALL_FAILED`。

#### GET `/api/nlq/history`

Query：`limit`（默认 20，最大 100）、`offset`（默认 0）、`answer_type`（`answer|clarification` 可选）、`feedback_status`（`up|down` 可选）。按 `id` 降序：

```json
{
  "items": [
    {
      "id": 12,
      "question": "上个月各区县的办件量是多少？",
      "answer_type": "answer",
      "intent": "ask_metric",
      "parser": "rule",
      "metric_ids": ["m_case_volume"],
      "summary": "上个月（2026-11）各区县办件量如下……",
      "latency_ms": 45,
      "feedback_status": null,
      "created_at": "2026-12-30T11:10:00"
    }
  ],
  "total": 1
}
```

#### GET `/api/nlq/{qa_id}`

返回完整 NLQAnswer（含 `feedback_status` 与全部凭据）；`404 QA_NOT_FOUND`。

---

### 4.5 对拍（B4 实现）

#### POST `/api/diff/datasets`（扩展，文件上传数据集）→ `201`

`multipart/form-data`：`file`（CSV/XLSX，≤ 20MB，必填）、`name`（可选显示名，落库 `diff_datasets.name` 并在响应中返回）。解析表头与类型、行数，文件落盘 `data/uploads/diff_<dataset_id>_<filename>`，记录 `diff_datasets`。

```json
{
  "dataset_id": "ds_a1b2c3d4",
  "filename": "baseline.csv",
  "name": "基线 CSV",
  "columns": [ { "name": "region_code", "type": "string" }, { "name": "cnt", "type": "number" } ],
  "row_count": 8,
  "created_at": "2026-12-30T11:20:00"
}
```

错误：`400 EMPTY_FILE` / `400 INVALID_FILE`、`413 FILE_TOO_LARGE`。

#### POST `/api/diff/run`

请求体 **DiffRequest**（§5.6.1）；同步执行、持久化 `diff_tasks`，返回 `200` **DiffResult**（§5.6.2）。
错误：`400 INVALID_DIFF_REQUEST` / `400 SQL_NOT_ALLOWED` / `400 KEY_COLUMN_MISSING` / `400 COLUMN_NOT_FOUND` / `400 TABLE_NOT_FOUND`（请求体 `table` 来源引用的表不存在或引用 `demo_meta`）/ `400 SQL_TIMEOUT` / `400 SQL_EXECUTION_ERROR`（SQL 语法/列错误）/ `404 QA_NOT_FOUND` / `404 DATASET_NOT_FOUND`。

#### GET `/api/diff`

Query `limit`（默认 20）、`offset`。按 `id` 降序返回对拍历史摘要：

```json
{
  "items": [
    { "id": 1, "name": "月度办件量对拍", "status": "PASS", "row_count_a": 8, "row_count_b": 8, "only_in_a": 0, "only_in_b": 0, "field_diff_rows": 0, "duration_ms": 120, "created_at": "2026-12-30T11:21:00" }
  ],
  "total": 1
}
```

#### GET `/api/diff/{diff_id}`

返回完整 DiffResult；`404 DIFF_NOT_FOUND`。

#### GET `/api/diff/{diff_id}/export?format=html|json`

默认 `html`；文件下载（`diff_report_{id}.html` / `.json`）；`400 INVALID_FORMAT`、`404 DIFF_NOT_FOUND`。

---

### 4.6 反馈与评测（B4 实现）

#### POST `/api/feedback` → `201`

请求体：

```json
{
  "qa_id": 12,
  "rating": "down",
  "error_type": "metric_wrong",
  "note": "办件量口径不对，应该排除已退回",
  "correct_value": "应为……"
}
```

- `qa_id` 必须存在（`404 QA_NOT_FOUND`）。
- `rating`: `up|down`。
- `error_type`: `number_wrong`（数字不对）| `metric_wrong`（口径不对）| `misunderstood`（理解错问题）| `irrelevant`（答非所问）| `other`。`rating="down"` 时必填，否则 `400 ERROR_TYPE_REQUIRED`；`rating="up"` 时可空。
- `note`、`correct_value` 可选字符串。
- 新反馈 `status`：`rating="down"` → `"open"`；`rating="up"` → `"fixed"`（好评无需处理）。同时把 `qa_history.feedback_status` 更新为本次 `rating`。
- 返回 Feedback（§5.7.1，含关联 `question`）。

#### GET `/api/feedback`

Query：`rating`、`status`（`open|fixing|fixed|rejected`）、`qa_id`、`limit`（默认 20，最大 100）、`offset`（默认 0）。按 `id` 降序，返回 `{"items":[Feedback...], "total": n}`。

#### PUT `/api/feedback/{feedback_id}`

请求体（均可选）：

```json
{
  "status": "rejected",
  "resolution_note": "不是口径问题，属于用户理解偏差",
  "error_type": "misunderstood",
  "note": "...",
  "correct_value": "...",
  "create_eval_case": true
}
```

- `status` 枚举 `open|fixing|fixed|rejected`（任意状态间允许流转，B4 至少支持 `open→fixing→fixed|rejected`）。
- 置为 `fixed` 或 `rejected` 时，`resolution_note`（新值或已有值）必须非空，否则 `400 RESOLUTION_NOTE_REQUIRED`。
- `create_eval_case=true`：基于该反馈对应问答沉淀一条回归评测用例（`eval_cases.source="feedback"`）：
  - `id` 默认 `fb_{feedback_id}`（可用 `eval_case_id` 指定，冲突 `409 EVAL_CASE_EXISTS`）；
  - `question` = 反馈关联的 `qa_history.question`；
  - `expected_behavior="ask"`，`expected_intent`/`expected_metric_id`/`expected_dimensions`/`expected_filters`/`expected_time_range`/`expected_granularity`/`expected_limit`/`expected_sort` 从该问答的 `plan_used`（及引用口径）复制；
  - `expected_note` 记录 `correct_value` 与 `note`；`feedback_id` 指向本反馈；`active=true`；
  - 写回 `feedback.regression_case_id`；若该反馈已有 `regression_case_id` 再次传 `create_eval_case=true` → `409 EVAL_CASE_EXISTS`。
  - 可选 `expected_override` 对象可覆盖上述 expected_* 字段（原样写入）。
- 返回 `200` Feedback；`404 FEEDBACK_NOT_FOUND`。

#### GET `/api/eval/cases`

Query：`active`（`true|false`）、`source`（`seed|feedback`）、`limit`（默认 **100**，最大 100）、`offset`（默认 0）。按 `id` 升序返回 `{"items":[EvalCase...], "total": n}`。包含 `data/eval_set.json` 中已入库的评测用例（B4 首次启动或调用时把 `eval_set.json` 同步入 `eval_cases`，`source="seed"`，保留 id）以及反馈沉淀用例（`source="feedback"`）。（v1.1 明确默认 `limit=100`，便于首次访问完整返回 41 条种子用例。）

#### POST `/api/eval/cases` → `201`（可选辅助接口）

请求体：`question`（必填）、`expected_behavior`（必填，`ask|explain|clarify`）、`id`（可选，缺省 `custom_<8hex>`，冲突 `409 EVAL_CASE_EXISTS`）、`expected_intent`、`expected_metric_id`、`expected_candidates[]`、`expected_terms[]`、`expected_dimensions[]`、`expected_filters[]`、`expected_time_range`、`expected_granularity`、`expected_limit`、`expected_sort`、`expected_note`、`expected_answer`、`expected_sql`、`active`（默认 true）。`source` 固定为 `"seed"`（手工维护用例归入 seed 类）。返回 `201` EvalCase。

#### PUT `/api/eval/cases/{case_id}`

部分更新上述字段（`id` 不可改）；返回 `200` EvalCase；`404 EVAL_CASE_NOT_FOUND`。

#### POST `/api/eval/run` → `201`

请求体（可空 `{}`）：

```json
{
  "mode": "rule",
  "baseline": true,
  "case_ids": null,
  "include_seed": true,
  "include_feedback": true
}
```

- 用例集合 = `eval_cases` 表中 `active=true` 且（`source="seed"` / `source="feedback"` 按开关）的用例；若 `eval_cases` 为空，先同步 `data/eval_set.json`。`case_ids` 非空时只跑指定用例。
- **语义层评测**：对每条 `ask` 用例调用与 `/api/nlq/ask` 相同的问数管线（`mode` 传入，默认 `rule`，无模型可跑）；`clarify`/`explain` 用例检查 `answer_type`/`intent` 与候选/术语；判定规则见 §10.2。
- **裸 LLM 基线**（`baseline=true` 时）：
  - 若当前 `llm.provider == "none"`（未配置模型）：**跳过**，`baseline_status="skipped"`，`baseline_total/passed/accuracy` 为 `null`，`baseline_note` 写明「未配置 LLM（provider=none），裸 LLM 基线跳过」；**不得编造基线数字**。
  - 若已配置模型：B4 实现「让模型直接写 SQL 并执行」的对比基线（系统提示词只给库表结构摘要与问题，不给口径定义；模型输出 SQL 经只读护栏执行，结果与期望对比），`baseline_status="completed"`，记录 `baseline_total/baseline_passed/baseline_accuracy/baseline_results`；调用失败 `baseline_status="failed"` 并写 `baseline_note`。
  - `baseline=false`：同样 `skipped`，`baseline_note="本次未请求基线对比"`。
- 同步执行并持久化 `eval_runs`，返回 `201` **EvalRun**（§5.7.3，完整 `case_results`）。
- 错误：`400 INVALID_EVAL_MODE`（mode 非 rule/auto/llm 或 llm 未配置）。

#### GET `/api/eval/runs`

Query `limit`（默认 20）、`offset`。按 `id` 降序返回摘要（不含 `case_results`）：`{id, mode, model, total_cases, passed_cases, accuracy, baseline_status, baseline_accuracy, baseline_note, created_at}`，外层 `{items, total}`。

#### GET `/api/eval/runs/{run_id}`

返回完整 EvalRun；`404 EVAL_RUN_NOT_FOUND`。

---

### 4.7 设置（B0 已实现）

#### GET `/api/settings`

```json
{
  "llm": {
    "provider": "none",
    "base_url": "",
    "api_key_set": false,
    "api_key_masked": "",
    "model": "",
    "timeout_s": 30
  },
  "guardrails": {
    "query_timeout_s": 15,
    "max_rows": 1000
  }
}
```

- `api_key` 明文**永不出现在响应中**；仅返回 `api_key_set` 与 `api_key_masked`（长度 ≤4 全 `*`，否则保留前 2 后 2 位，中间 `*`）。

#### PUT `/api/settings`

部分更新（嵌套对象内未传字段保持原值）：

```json
{
  "llm": {
    "provider": "openai_compatible",
    "base_url": "https://api.example.com/v1",
    "api_key": "sk-xxxx",
    "model": "demo-model",
    "timeout_s": 30
  },
  "guardrails": { "query_timeout_s": 15, "max_rows": 1000 }
}
```

- `llm.provider`：`none | openai_compatible | ollama`（默认 `none`）。
- `llm.base_url`：OpenAI 兼容 API 根地址（如 `https://host/v1`）或 Ollama 地址（默认 `http://127.0.0.1:11434`）。
- `llm.api_key`：**只写**：不传或 `null` → 保持原值；`""` → 清空；非空 → 覆盖。
- `llm.model`：模型名。`llm.timeout_s`：1~300，默认 30。
- `guardrails.query_timeout_s`：1~120，默认 15；`guardrails.max_rows`：1~100000，默认 1000。
- 校验：`provider="openai_compatible"` 必须有 `base_url` 与 `model`；`provider="ollama"` 必须有 `model`（`base_url` 为空时自动填 `http://127.0.0.1:11434`）；不满足返回 `422 INVALID_SETTINGS`。字段类型不合法由 Pydantic 返回 `422 VALIDATION_ERROR`。
- 返回与 GET 相同结构。

---

## 5. 共享数据结构与字段定义

### 5.1 Metric 相关

#### 5.1.1 Metric

```json
{
  "id": "m_case_volume",
  "name": "办件量",
  "aliases": ["受理量", "办件数", "收件量", "受理件数"],
  "definition": "统计周期内受理的政务服务办件数量。时间口径：按受理时间 cases.accept_time 归属……",
  "base_table": "cases",
  "base_joins": [],
  "dimensions": [ { "code": "region", "name": "区县", "field": "dim_region.region_code", "label_field": "dim_region.region_name", "joins": [ { "table": "dim_region", "on": "cases.region_code = dim_region.region_code" } ] } ],
  "filters": [ { "field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "固定过滤：排除已撤销办件" } ],
  "time_field": "cases.accept_time",
  "formula": "COUNT(*)",
  "source_sql": "SELECT date_trunc('month', c.accept_time) AS month, COUNT(*) AS value FROM cases c WHERE c.case_status <> '已撤销' GROUP BY 1 ORDER BY 1",
  "source_tables": ["cases"],
  "owner": "system",
  "status": "active",
  "unit": "件",
  "is_additive": true,
  "precision": 0,
  "version": 1,
  "change_note": "种子口径",
  "created_at": "2026-12-30T10:00:00",
  "updated_at": "2026-12-30T10:00:00"
}
```

- `status`: `draft`（草案，不可用于问数）| `active`（生效，问数只允许引用 active）| `disabled`（停用）。
- `version` = 当前版本号（对应 DB `current_version`）；`change_note` = 当前版本说明。
- `source_sql` 为参考/审计 SQL（DuckDB 方言），**问数执行以确定性编译器按 `base_table + base_joins + dimensions + filters + time_field + formula` 生成 SQL 为准**；B4 可用 `source_sql` 交叉核对口径语义。

#### 5.1.2 Dimension

```json
{
  "code": "region",
  "name": "区县",
  "field": "dim_region.region_code",
  "label_field": "dim_region.region_name",
  "joins": [ { "table": "dim_region", "on": "cases.region_code = dim_region.region_code" } ]
}
```

- `code`：维度编码（问数 QueryPlan 的 `dimensions` 与用户 `filters[].field` 使用该编码）；正则 `^[a-z][a-z0-9_]{1,31}$`。
- `field`：分组/过滤用物理字段（`表.列` 全限定）。
- `label_field`：展示标签字段（可 `null`；为 `null` 时输出列即 `field` 的值）。
- `joins`：使用该维度时需追加的关联（`LEFT JOIN <table> ON <on>`）。**维表关联统一使用 LEFT JOIN**；`Metric.base_joins` 为强制内连接（先于维度 JOIN，仅关联一次，按表名去重）。
- 种子口径内置维度编码：`region`（区县）、`dept`（部门）、`item`（事项）、`item_type`（事项类型）、`channel`（申请渠道）、`applicant_type`（申请人类型）、`eval_channel`（评价渠道，仅评价口径）。

#### 5.1.3 FilterCondition

```json
{ "field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "固定过滤：排除已撤销" }
```

- `op` 枚举：`eq`、`ne`、`in`、`not_in`、`gt`、`gte`、`lt`、`lte`、`between`、`is_null`、`not_null`。
- `value`：`eq/ne/gt/gte/lt/lte` 为标量；`in/not_in` 为数组；`between` 为 `[low, high]`（闭区间）；`is_null/not_null` 为 `null`。
- `semantic`：可选，面向展示的过滤说明（如「固定过滤：排除已撤销」）。
- 口径 `filters` 中的 `field` 使用物理全限定列名（如 `cases.case_status`）；QueryPlan 用户 `filters` 规则见 §7.1。

#### 5.1.4 MetricDraft

```json
{
  "draft_id": "draft_1",
  "name": "办件量",
  "aliases": ["办件量"],
  "definition": "由 SQL 导入自动生成的草案，请人工确认业务含义。",
  "base_table": "cases",
  "base_joins": [],
  "dimensions": [],
  "filters": [ { "field": "cases.case_status", "op": "ne", "value": "已撤销", "semantic": "来自 WHERE 条件" } ],
  "time_field": "cases.accept_time",
  "formula": "COUNT(*)",
  "source_sql": "SELECT ...",
  "source_tables": ["cases"],
  "owner": "owner",
  "status": "draft",
  "unit": null,
  "is_additive": null,
  "precision": null,
  "confidence": 0.85,
  "warnings": [],
  "parser": "rule",
  "raw_sql": "SELECT ..."
}
```

- `confidence`：0~1，确定性评分（可解析字段齐全度）；`parser`: `rule|llm|rule+llm`；`warnings`: 中文提示。
- 草案**不落 metrics**，仅在 `sql_imports.draft_json` 留档；人工确认走 `import-sql/confirm`。

### 5.2 QueryPlan（NLQ 查询计划）

```json
{
  "intent": "ask_metric",
  "metric_id": "m_case_volume",
  "metric_name": "办件量",
  "dimensions": ["region"],
  "filters": [ { "field": "region", "op": "eq", "value": "云河区" } ],
  "time_range": { "type": "last_month" },
  "granularity": null,
  "limit": null,
  "sort": null,
  "ambiguity": { "detected": false, "question": null, "candidates": [] },
  "parser": "rule"
}
```

| 字段 | 类型 | 说明 |
|---|---|---|
| `intent` | `ask_metric` \| `explain_concept` \| `other` | 问数 / 概念解释 / 其他 |
| `metric_id` | string \| null | 命中口径 ID（必须是 active；clarify/explain 时可为 null） |
| `metric_name` | string \| null | 命中口径名称 |
| `dimensions` | string[] | 维度编码数组（必须属于该口径 `dimensions[].code`；不重复） |
| `filters` | `[{field, op, value}]` | 用户附加筛选；`field` 为维度编码（在口径 `dimensions` 中存在）。`op` 同 §5.1.3（`is_null`/`not_null` 时 `value: null`） |
| `time_range` | object \| null | 时间范围；规范形态 `{"type":"last_month"}`、`{"type":"this_month"}`、`{"type":"this_year"}`、`{"type":"last_n_months","n":3}`（n 为 1~24 整数）、`{"type":"custom","start":"YYYY-MM-DD","end":"YYYY-MM-DD"}`；亦接受省略 type 的 `{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}`（等价 custom）；`null` 表示不限时间（全量） |
| `granularity` | `day`\|`month`\|`quarter`\|`year`\|null | 时间粒度（按口径 `time_field` 分组）；仅当 `time_range` 非空且不是单月单值时使用 |
| `limit` | int \| null | 返回行数上限（1~1000；编译时还会受 `guardrails.max_rows` 约束） |
| `sort` | `{"field":"value","direction":"desc"\|"asc"}` \| null | 仅支持按指标值 `value` 排序（排名/TopN 问法）；默认按时间周期/维度升序 |
| `ambiguity` | `{detected: bool, question: string\|null, candidates: [{metric_id, name, reason}]}` | 歧义检测结果；`detected=true` 时 `answer_type="clarification"` |
| `parser` | `"rule"` \| `"llm"` | 实际产出该计划的解析方式（LLM 结果也必须落到同一 QueryPlan 并经同一校验） |

- LLM 只允许输出 QueryPlan 的语义字段（意图、候选口径/维度/筛选/时间范围），**不允许输出 SQL**；后端严格 JSON 解析、schema 校验、以及与规则模式相同的计划校验。

### 5.3 通用小结构

- **NLQTable**：
  ```json
  {
    "columns": [
      { "name": "region", "label": "区县", "type": "string", "unit": null },
      { "name": "region_name", "label": "区县名称", "type": "string", "unit": null },
      { "name": "value", "label": "办件量", "type": "number", "unit": "件" }
    ],
    "rows": [ { "region": "QC01", "region_name": "云河区", "value": 1234 } ],
    "row_count": 9,
    "truncated": false
  }
  ```
  - `type`: `string | number | integer | date | datetime`；`rows` 为对象数组（键=列 `name`）。
  - 列命名规则见 §7.3.3。
- **NLQChart**：`{ "type": "metric"|"bar"|"line"|"pie"|"table"|"none", "x": string|null, "y": string|null, "title": string|null }`；建议规则见 §7.5。
- **MetricCard**：直接复用完整 Metric 对象（§5.1.1），即「口径卡片」；问数答案的 `metric_cards` 为本次引用口径的当前快照（`version`/`definition`/`owner`/`source_sql` 等齐全）。
- **Validation**：
  ```json
  {
    "non_empty": true,
    "row_count": 9,
    "filter_satisfied": true,
    "ok": true,
    "checks": [
      { "name": "non_empty", "ok": true, "message": "返回 9 行结果" },
      { "name": "filter_satisfied", "ok": true, "message": "口径固定过滤（排除已撤销）已注入生成 SQL" }
    ],
    "elapsed_ms": 12,
    "max_rows_applied": false
  }
  ```
  - `non_empty` = 结果行数 > 0；`row_count` = 返回行数（截断后）；`filter_satisfied` = 口径全部固定过滤条件已注入编译 SQL（编译期保证）且执行未报错；`ok = non_empty && filter_satisfied`；`max_rows_applied` = 是否触发 `max_rows` 截断。
- **Clarification**：
  ```json
  {
    "question": "您是想看按受理时间统计的办件量，还是按办结时间统计的办结量？",
    "reason": "multiple_metrics",
    "candidates": [
      { "metric_id": "m_case_volume", "name": "办件量", "time_field": "cases.accept_time", "definition_summary": "按受理时间统计，排除已撤销", "reason": "按受理时间（accept_time）统计受理件数" },
      { "metric_id": "m_completed_volume", "name": "办结量", "time_field": "cases.finish_time", "definition_summary": "按办结时间统计已办结件数", "reason": "按办结时间（finish_time）统计已办结件数" }
    ]
  }
  ```
  `reason` 枚举：`multiple_metrics`（命中多个候选口径）、`time_field_ambiguous`（时间字段不明确，如「上个月」按受理日还是办结日）、`missing_time_range`（需要时间范围但未给出且无法默认）、`concept_too_broad`（复合概念如「办件质效」需拆成具体口径）、`unsupported`（无法理解或超出演示库范围）。
- **Explanation**：
  ```json
  {
    "terms": [
      { "term": "办件质效", "definition": "……", "related_metric_ids": ["m_on_time_rate"], "compare_with": ["部门绩效考核"] },
      { "term": "部门绩效考核", "definition": "……", "related_metric_ids": ["m_case_volume"], "compare_with": ["办件质效"] }
    ],
    "cited_metric_ids": ["m_on_time_rate", "m_avg_duration", "m_overdue_rate", "m_avg_satisfaction"],
    "text": "两者的区别在于……",
    "citations": [
      { "source": "glossary", "ref": "办件质效" },
      { "source": "glossary", "ref": "部门绩效考核" },
      { "source": "metric", "ref": "m_on_time_rate" }
    ]
  }
  ```
  `citations[].source`：`glossary`（术语表 `term`）| `metric`（口径 `id`）。

### 5.4 NLQAnswer

```json
{
  "id": 12,
  "question": "上个月各区县的办件量是多少？",
  "mode": "auto",
  "answer_type": "answer",
  "intent": "ask_metric",
  "parser": "rule",
  "plan_used": { "...": "QueryPlan" },
  "metric_cards": [ { "...": "Metric（m_case_volume 当前版本）" } ],
  "summary": "上个月（2026-11-01 至 2026-11-30）各区县办件量：云河区 1234 件、……（共 9 组）。",
  "table": { "...": "NLQTable | null" },
  "chart": { "type": "bar", "x": "region_name", "y": "value", "title": "上个月各区县办件量" },
  "generated_sql": "SELECT dim_region.region_code AS region, dim_region.region_name AS region_name, COUNT(*) AS value FROM cases LEFT JOIN dim_region ON cases.region_code = dim_region.region_code WHERE (cases.case_status <> '已撤销') AND cases.accept_time >= TIMESTAMP '2026-11-01 00:00:00' AND cases.accept_time < TIMESTAMP '2026-12-01 00:00:00' GROUP BY 1, 2 ORDER BY 2 LIMIT 1000",
  "validation": { "...": "Validation | null" },
  "clarification": null,
  "explanation": null,
  "latency_ms": 45,
  "feedback_status": null,
  "warnings": [],
  "created_at": "2026-12-30T11:10:00"
}
```

按 `answer_type` / `intent` 的字段约定（**写死**）：

| 场景 | answer_type | intent | table | chart | generated_sql | validation | metric_cards | clarification | explanation |
|---|---|---|---|---|---|---|---|---|---|
| 问数成功 | `answer` | `ask_metric` | NLQTable | NLQChart | 必有 | 必有 | 非空（命中的口径，≥1 张） | `null` | `null` |
| 问数反问 | `clarification` | `ask_metric` | `null` | `null` | `null` | `null` | `[]` | 必有 | `null` |
| 概念解释 | `answer` | `explain_concept` | `null` | `null` | `null` | `null` | 引用的口径卡片（可空数组） | `null` | 必有 |
| 其他无法理解 | `clarification` | `other` | `null` | `null` | `null` | `null` | `[]` | 必有（reason=`unsupported` 或 `concept_too_broad`） | `null` |

- `summary`：中文文字摘要。**数字只能来自执行结果**（规则模式模板化生成；LLM 仅允许改写措辞，不得重算或编造数字；改写后须校验数字一致）。
- （v1.1 补充）`NLQAnswer` 顶层与 `plan_used` 附加 `as_of_date`（演示库 `demo_meta.as_of_date`，相对时间基准日）；clarify 时 `plan_used.ambiguity` 额外带 `reason` 原因码，且 `dimensions=[]`、`filters=[]`、`time_range=null`。
- `warnings`：字符串数组，如 `LLM 调用失败，已回退规则模式`、`结果已按 max_rows=1000 截断`。
- 问数答案 100% 携带凭据：`summary + table + metric_cards + generated_sql + validation`（规格硬指标）。

### 5.5 体检结构

#### 5.5.1 HealthRule

见 §4.2 GET 示例。API 字段：`id, name, table, column, rule_type, threshold, params, severity, enabled, is_default, description, created_at, updated_at`。DB `table_name/column_name/params_json` ↔ API `table/column/params`。

#### 5.5.2 HealthIssue

```json
{
  "id": 101,
  "run_id": 1,
  "rule_id": "hr_uniq_cases_case_id",
  "rule_type": "uniqueness",
  "table": "cases",
  "column": "case_id",
  "severity": "high",
  "title": "cases.case_id 唯一性",
  "description": "cases.case_id 存在 12 组重复键（多出 12 行）",
  "evidence_json": {
    "key_columns": ["case_id"],
    "duplicate_key_groups": 12,
    "duplicate_extra_rows": 12,
    "threshold": 0,
    "sample_keys": [["BJ202611001707"]]
  },
  "suggestion": "核查重复记录来源（重复同步/补录），按业务规则去重；高频重复键建议加固唯一约束。",
  "status": "open",
  "created_at": "2026-12-30T10:35:01"
}
```

- `status`: `open` | `ignored`（忽略）| `resolved`（已处理）；新建默认 `open`。
- `evidence_json` 为 JSON **对象**（DB 内文本存储），结构随 `rule_type` 见 §6.2；`suggestion` 为中文修复建议（B1 可按规则类型模板生成）。
- API 中 `column` 可为 `null`（组合键/汇总类规则）。

#### 5.5.3 HealthReport

```json
{
  "id": 1,
  "run_id": 1,
  "status": "completed",
  "started_at": "2026-12-30T10:35:00",
  "finished_at": "2026-12-30T10:35:02",
  "duration_ms": 1850,
  "rules_total": 25,
  "rules_passed": 7,
  "issues_total": 18,
  "issues_by_severity": { "high": 12, "medium": 5, "low": 1 },
  "issues_by_rule_type": { "null_rate": 3, "uniqueness": 2, "enum_domain": 3, "value_range": 5, "freshness": 1, "row_volume": 1, "cross_table_consistency": 3 },
  "issues": [ { "...": "HealthIssue" } ]
}
```

- `rules_total` = 本次执行的规则数；`rules_passed` = 未产生 issue 的规则数（即 `rules_total - len(issues)`，一条规则最多产生 1 条 issue）；`id` 与 `run_id` 相同。
- （v1.1 补充）单条规则执行失败不中断整次体检：存在失败规则时报告（及 `GET /api/health/runs/{id}` / 导出）附加可选字段 `rule_errors: [{rule_id, rule_type, table, message}]`，此时 `rules_passed = rules_total - len(issues) - len(rule_errors)`；无失败时该字段不出现。`issues_by_severity` / `issues_by_rule_type` 仅输出计数 > 0 的键（按枚举顺序）。`freshness` 默认以服务器当天为基准，另支持可选 `params.reference_date`（`YYYY-MM-DD`）用于测试固定基准日。
- 验收口径：在演示库（as_of=生成当天，seed=42）上运行 25 条默认规则，应 **issues_total=18、rules_passed=7，且触发规则集合与 `data/demo_faults.json` 的 `summary.triggered_rule_ids` 完全一致、无额外告警**；每条 issue 的 `evidence_json` 核心计数应与 `demo_faults.json` 对应 fault 的 `expected_evidence` 相等（样本字段可因排序策略不同，但计数必须一致）。

### 5.6 对拍结构

#### 5.6.1 DiffRequest

```json
{
  "name": "月度办件量对拍",
  "side_a": {
    "type": "sql",
    "sql": "SELECT region_code, COUNT(*) AS cnt FROM cases WHERE case_status <> '已撤销' GROUP BY 1",
    "label": "A侧：演示库直接统计"
  },
  "side_b": {
    "type": "inline",
    "columns": ["region_code", "cnt"],
    "rows": [["QC01", 1234], ["QC02", 1100]],
    "label": "B侧：基线 CSV"
  },
  "keys": ["region_code"],
  "compare_columns": ["cnt"],
  "aggregations": [
    { "name": "总计", "dimensions": [], "measure": "cnt", "agg": "sum" }
  ],
  "tolerance": { "abs": 0.0001, "rel": 0.0 },
  "sample_limit": 50
}
```

**DatasetRef（两侧来源，5 种）**：

| type | 字段 | 说明 |
|---|---|---|
| `sql` | `sql`（必填，只读单条 SELECT/WITH）、`label`（可选） | 在演示库 DuckDB 上只读执行；须通过 §7.6 只读 SQL 护栏；最多取 200,000 行，超出 `400 SQL_NOT_ALLOWED`（message 说明限制） |
| `table` | `table`（必填）、`label`（可选） | 演示库/上传表全表（同样 200,000 行上限） |
| `qa` | `qa_id`（必填 int）、`label`（可选） | 取历史问数答案的 `table`（必须 `answer_type="answer"` 且有 `table`，否则 `400 INVALID_DIFF_REQUEST`） |
| `dataset` | `dataset_id`（必填）、`label`（可选） | 通过 `POST /api/diff/datasets` 上传的 CSV/XLSX 数据集 |
| `inline` | `columns`（string[]，必填）、`rows`（二维数组，必填）、`label`（可选） | 内联数据（行数组按 columns 对齐；用于测试与 CSV 前端解析） |

- `keys`：必填、非空字符串数组；两侧都必须包含这些列，否则 `400 KEY_COLUMN_MISSING`。
- `compare_columns`：可选；`null` 或缺省 = 两侧除 `keys` 外的共有列（交集）；指定时每列必须在两侧都存在，否则 `400 COLUMN_NOT_FOUND`。
- `aggregations`：可选数组，每项 `{name: string, dimensions: string[], measure: string, agg: "sum"|"count"|"avg"|"min"|"max"}`；`dimensions` 列须两侧存在，`measure` 列须两侧存在（`agg="count"` 时 `measure` 可为 `"*"` 表示计数行数）；可选。
- `tolerance`：可选，默认 `{"abs": 0, "rel": 0}`；数值比较 `|a-b| <= abs + rel*|b|` 视为相等。
- `sample_limit`：可选，默认 50，范围 1~500；控制各差异样本列表长度；超长时 `samples_truncated=true`。

#### 5.6.2 DiffResult

```json
{
  "id": 1,
  "name": "月度办件量对拍",
  "status": "PASS",
  "created_at": "2026-12-30T11:21:00",
  "duration_ms": 120,
  "keys": ["region_code"],
  "compare_columns": ["cnt"],
  "tolerance": { "abs": 0.0001, "rel": 0.0 },
  "side_a": { "ref": { "type": "sql", "sql": "SELECT ...", "label": "A侧：演示库直接统计" }, "label": "A侧：演示库直接统计", "row_count": 9, "column_names": ["region_code", "cnt"] },
  "side_b": { "ref": { "type": "inline", "columns": ["region_code", "cnt"], "rows": [["QC01", 1234]], "label": "B侧：基线 CSV" }, "label": "B侧：基线 CSV", "row_count": 2, "column_names": ["region_code", "cnt"] },
  "key_check": { "ok": true, "duplicate_keys_a": 0, "duplicate_keys_b": 0, "samples_a": [], "samples_b": [] },
  "row_count": { "a": 9, "b": 2, "diff": 7 },
  "key_diff": {
    "only_in_a_count": 7,
    "only_in_b_count": 0,
    "common_count": 2,
    "only_in_a": [ { "region_code": "QC02" } ],
    "only_in_b": []
  },
  "field_diff": {
    "common_rows": 2,
    "diff_rows": 1,
    "diff_rate": 0.5,
    "by_column": [ { "column": "cnt", "diff_count": 1, "samples": [ { "region_code": "QC01", "a": 1234, "b": 1200, "diff": 34 } ] } ],
    "samples": [ { "key": { "region_code": "QC01" }, "column": "cnt", "a": 1234, "b": 1200, "diff": 34 } ]
  },
  "aggregation_diff": [
    {
      "name": "总计",
      "dimensions": [],
      "measure": "cnt",
      "agg": "sum",
      "rows": [ { "key": {}, "a": 2334, "b": 1200, "diff": 1134, "equal": false } ],
      "diff_count": 1,
      "all_equal": false
    }
  ],
  "summary": "行数 9 vs 2（差 +7）；键差集 A\\B 7、B\\A 0；字段差异 1 行；聚合对拍不一致 1 项；结论 FAIL",
  "samples_truncated": false
}
```

判定规则（写死）：
- `status = "PASS"` 当且仅当：`key_check.ok=true` 且 `row_count.diff==0` 且 `key_diff.only_in_a_count==0` 且 `key_diff.only_in_b_count==0` 且 `field_diff.diff_rows==0` 且 `aggregation_diff` 每项 `all_equal=true`（无聚合项时视为满足）；否则 `"FAIL"`。
- 键唯一性：`duplicate_keys_a` / `duplicate_keys_b` = 重复键的多余行数（`sum(count-1)`，与体检 uniqueness 语义一致）；`samples_a/b` 为重复键对象数组（最多 `sample_limit`）。**若任一侧存在重复键**：`key_check.ok=false`，`status="FAIL"`，不做字段/聚合对拍（`key_diff` 计数置 0、`common_count=0`、`only_in_*` 为空数组；`field_diff.common_rows=0,diff_rows=0,by_column=[],samples=[]`；`aggregation_diff=[]`），`summary` 说明重复键问题。`row_count` 仍如实记录。
- 键对齐：全外连接；`only_in_a` / `only_in_b` 为键对象（`{列名: 值}`）数组，按 `sample_limit` 截断，计数为全量。
- 字段差异：同键逐字段比较；`NULL` 与 `NULL` 相等；数值型按 `tolerance` 比较（整数/浮点/Decimal 统一按数值）；其余类型按值相等（字符串/日期时间按规范值/字符串比较）；缺失键的行不做字段比较。`diff = a - b`（仅当两侧均为数值时给数值差，否则 `null`）。`diff_rate = diff_rows / common_rows`（common_rows=0 时为 0）。`by_column` 按 `compare_columns` 顺序给出每列差异计数与样本；`samples` 为跨列汇总样本（最多 `sample_limit`）。
- 聚合对拍：每项按 `dimensions` 分组（空数组=全局一组），`agg`：`sum`/`avg`/`min`/`max`（忽略 NULL，也忽略非数值）或 `count`（行数，`measure="*"`；**`measure` 为列名时按该列非 NULL 计数，符合 SQL 常规 `COUNT(col)` 语义**；`measure="*"` 配非 count 聚合 → `400 INVALID_DIFF_REQUEST`）；两侧按分组键全外对齐，缺失侧值记 `null`、`equal=false`（两侧均存在且均为 `null` → `equal=true`）；数值相等按 `tolerance` 判定；`rows` 按分组键升序；`diff_count` = `equal=false` 的行数；`all_equal = diff_count==0`。

### 5.7 反馈与评测结构

#### 5.7.1 Feedback

```json
{
  "id": 1,
  "qa_id": 12,
  "question": "上个月各区县的办件量是多少？",
  "rating": "down",
  "error_type": "metric_wrong",
  "note": "办件量口径不对，应该排除已退回",
  "correct_value": "排除已退回后重新统计",
  "status": "open",
  "resolution_note": null,
  "regression_case_id": null,
  "created_at": "2026-12-30T11:30:00",
  "updated_at": "2026-12-30T11:30:00"
}
```

- `error_type` 枚举：`number_wrong`（数字不对）| `metric_wrong`（口径不对）| `misunderstood`（理解错问题）| `irrelevant`（答非所问）| `other`（其他）。
- `status` 枚举：`open`（待修复）| `fixing`（修复中）| `fixed`（已修复）| `rejected`（不是口径问题/不处理）。

#### 5.7.2 EvalCase

```json
{
  "id": "q01",
  "question": "上个月各区县的办件量是多少？",
  "expected_behavior": "ask",
  "expected_intent": "ask_metric",
  "expected_metric_id": "m_case_volume",
  "expected_candidates": [],
  "expected_terms": [],
  "expected_dimensions": ["region"],
  "expected_filters": [],
  "expected_time_range": { "type": "last_month" },
  "expected_granularity": null,
  "expected_limit": null,
  "expected_sort": null,
  "expected_note": "……",
  "expected_answer": null,
  "expected_sql": null,
  "source": "seed",
  "active": true,
  "feedback_id": null,
  "created_at": "2026-12-30T10:00:00",
  "updated_at": "2026-12-30T10:00:00"
}
```

- `expected_behavior`: `ask`（问数）| `explain`（概念解释）| `clarify`（歧义反问）。
- 扩展字段（相对 MVP 原始列举，均为可选/判定辅助）：`expected_candidates[]`（clarify 期望候选口径 ID）、`expected_terms[]`（explain 期望命中的术语）、`expected_limit`、`expected_sort`（`value_desc|value_asc|null`）。
- `expected_filters` 项为 `{field, op, value}`，其中 `field` 为维度编码（对应口径 `dimensions[].code`）。
- `expected_answer`/`expected_sql`：评测集初稿为 `null`；B4 用确定性编译器与参考 SQL **实测回填**（不得编造数字）。
- `source`: `seed`（评测集/手工维护）| `feedback`（反馈沉淀回归用例）。

#### 5.7.3 EvalRun / EvaluationResult

```json
{
  "id": 1,
  "mode": "rule",
  "model": null,
  "total_cases": 41,
  "passed_cases": 38,
  "accuracy": 0.9268,
  "baseline_status": "skipped",
  "baseline_total": null,
  "baseline_passed": null,
  "baseline_accuracy": null,
  "baseline_note": "未配置 LLM（provider=none），裸 LLM 基线跳过",
  "baseline_results": null,
  "by_behavior": {
    "ask": { "total": 27, "passed": 25 },
    "clarify": { "total": 4, "passed": 4 },
    "explain": { "total": 10, "passed": 9 }
  },
  "case_results": [
    {
      "case_id": "q01",
      "question": "上个月各区县的办件量是多少？",
      "expected_behavior": "ask",
      "actual_behavior": "ask",
      "expected_metric_id": "m_case_volume",
      "actual_metric_id": "m_case_volume",
      "passed": true,
      "checks": [
        { "name": "behavior", "ok": true, "message": "" },
        { "name": "metric_id", "ok": true, "message": "" },
        { "name": "dimensions", "ok": true, "message": "" },
        { "name": "filters", "ok": true, "message": "" },
        { "name": "time_range", "ok": true, "message": "" },
        { "name": "result", "ok": true, "message": "结果与参考值一致（9 行）" }
      ],
      "failure_reason": null,
      "qa_id": 12,
      "actual_answer": { "answer_type": "answer", "metric_id": "m_case_volume", "row_count": 9 },
      "latency_ms": 45
    }
  ],
  "created_at": "2026-12-30T11:40:00"
}
```

- `accuracy = passed_cases / total_cases`（保留 4 位小数；`total_cases=0` 时为 0）。
- `baseline_status`: `skipped` | `completed` | `failed`；未配置模型时必须为 `skipped` 且基线数字为 `null`。
- `baseline_results`：仅 `completed` 时提供（与 `case_results` 同结构的 EvaluationResult 数组），否则 `null`。
- `model`：语义层 `mode="rule"` 时为 `null`；使用 LLM 时为 `"<provider>:<model>"`。

### 5.8 Settings（见 §4.7）

### 5.9 错误码目录（统一）

| code | HTTP | 含义 |
|---|---|---|
| `NOT_IMPLEMENTED` | 501 | B0 骨架占位接口 |
| `VALIDATION_ERROR` | 422 | 请求参数校验失败 |
| `NOT_FOUND` | 404 | 接口/资源不存在（通用路由） |
| `METHOD_NOT_ALLOWED` | 405 | 方法不允许 |
| `INTERNAL_ERROR` | 500 | 服务器内部错误 |
| `DEMO_DB_NOT_FOUND` | 500 | 演示库文件缺失（请先运行生成器） |
| `TABLE_NOT_FOUND` | 404/400 | 表不存在（路径 404，请求体引用 400） |
| `TABLE_EXISTS` | 409 | 上传目标表名已存在 |
| `EMPTY_FILE` / `INVALID_FILE` / `FILE_TOO_LARGE` | 400/400/413 | 文件上传校验 |
| `INVALID_RULE_CONFIG` | 400 | 体检规则配置非法（表不存在/参数缺失/阈值非法） |
| `RULE_NOT_FOUND` / `RULE_ID_EXISTS` | 404/409 | 体检规则不存在/ID 冲突 |
| `NO_RULES_MATCH` | 400 | 体检运行筛选后无规则 |
| `RUN_NOT_FOUND` / `ISSUE_NOT_FOUND` | 404 | 体检运行/问题不存在 |
| `INVALID_FORMAT` | 400 | 导出 format 非 html/json |
| `METRIC_NOT_FOUND` / `METRIC_ID_EXISTS` / `METRIC_NAME_EXISTS` | 404/409/409 | 口径不存在/ID 冲突/名称冲突 |
| `INVALID_METRIC` / `INVALID_FORMULA` / `INVALID_TIME_FIELD` / `CONFIRM_REQUIRED` | 400 | 口径字段非法/公式非法/时间字段非法/发布未确认 |
| `VERSION_NOT_FOUND` | 404 | 口径目标版本不存在 |
| `EMPTY_SQL` / `EMPTY_CONFIRM` / `IMPORT_NOT_FOUND` | 400/400/404 | SQL 导入/确认校验 |
| `EMPTY_QUESTION` / `QA_NOT_FOUND` / `METRIC_DISABLED` | 400/404/400 | 问句为空/问答历史不存在/口径非 active |
| `SQL_TIMEOUT` | 400 | 只读 SQL 执行超时（`query_timeout_s`） |
| `LLM_NOT_CONFIGURED` / `LLM_CALL_FAILED` | 400/502 | 未配置模型/模型调用失败 |
| `SQL_NOT_ALLOWED` | 400 | 只读 SQL 护栏拦截（非 SELECT/多语句/DDL/DML/超限） |
| `INVALID_DIFF_REQUEST` / `KEY_COLUMN_MISSING` / `COLUMN_NOT_FOUND` | 400 | 对拍请求非法/对齐键缺失/列不存在 |
| `DATASET_NOT_FOUND` / `DIFF_NOT_FOUND` | 404 | 对拍数据集/任务不存在 |
| `ERROR_TYPE_REQUIRED` / `FEEDBACK_NOT_FOUND` | 400/404 | 点踩缺少错误类型/反馈不存在 |
| `RESOLUTION_NOTE_REQUIRED` | 400 | fixed/rejected 缺少处理说明 |
| `EVAL_CASE_EXISTS` / `EVAL_CASE_NOT_FOUND` | 409/404 | 评测用例冲突/不存在 |
| `EVAL_RUN_NOT_FOUND` / `INVALID_EVAL_MODE` | 404/400 | 评测运行不存在/模式非法 |
| `INVALID_SETTINGS` | 422 | 设置校验失败（provider 缺 base_url/model 等） |
| `HTTP_ERROR` | 4xx/5xx | 其他 HTTP 错误兜底 |

---

## 6. 体检规则类型、阈值语义与证据结构

### 6.1 八类规则与默认阈值

`threshold` 为 `REAL`，语义**随 rule_type 不同**；触发条件统一为「实测值 > threshold」（严格大于）。未传 threshold 时使用下表默认值。

| rule_type | 中文 | threshold 语义 | 默认 threshold | 必需 params | 触发条件 |
|---|---|---|---|---|---|
| `null_rate` | 空值率 | 允许的最大空值率（0~1） | `0.05` | 无 | `null_rows / total_rows > threshold`（NULL 计入空值，空字符串不计入） |
| `uniqueness` | 唯一性 | 允许的重复多余行数 | `0` | `key_columns`（数组；缺省 `[column]`） | `sum(count-1 over groups having count>1) > threshold` |
| `enum_domain` | 枚举值域 | 允许的未登记值行数 | `0` | `allowed_values`（非空数组） | `invalid_rows > threshold`（NULL 不视为未登记值） |
| `value_range` | 数值范围/异常 | 允许的违规行数 | `0` | `min` / `max` / `gte_column` / `lte_column` / `max_ratio_column`+`max_ratio` 至少一个 | 命中任一违规条件的行数 `> threshold`（NULL 忽略） |
| `freshness` | 时间新鲜度 | 允许的最大停滞天数 | `7` | 无 | `stale_days = (reference_date - max(column) 的日期).days > threshold`；`reference_date` 默认运行当天（`CURRENT_DATE`），列全 NULL 视为极大停滞 |
| `row_volume` | 行数波动 | 允许的最大月度相对偏差（0~1） | `0.40` | 可选 `baseline_months`（默认 3） | 任一完整自然月 `|count - baseline| / baseline > threshold` |
| `cross_table_consistency` | 跨表一致性 | 允许的孤儿行数 / 汇总差值绝对值上限 | `0` | `mode="orphan"` 或 `mode="summary"`（见 6.2） | 孤儿行数 `> threshold` 或任一月份 `|left-right| > threshold` |
| `diff_consistency` | 对拍差异 | 允许的差异总量上限（键差 + 字段差异行数 + 聚合差异项） | `0` | `side_a`、`side_b`、`keys`（同 DiffRequest，可含 `compare_columns`/`tolerance`/`aggregations`） | 差异总量 `> threshold`；由对拍引擎执行，`DiffResult.status="FAIL"` 且差异数量超阈值时产生 issue |

补充语义（写死，`scripts/gen_demo_data.py` 的 `eval_rule` 是同语义参考实现）：

- **null_rate**：`total_rows = COUNT(*)`，`null_rows = COUNT(*) FILTER (WHERE col IS NULL)`；空表 `null_rate=0`。
- **uniqueness**：`duplicate_key_groups` = 重复键组数；`duplicate_extra_rows = Σ(count-1)`；`sample_keys` 最多 10 组（每组键值数组），按重复次数降序。
- **enum_domain**：`invalid_rows` = 列非 NULL 且不在 `allowed_values` 的行数；`invalid_values` 按 count 降序。
- **value_range** 参数语义（可组合，条件间为 OR，任一命中即违规行，同一行只计一次）：
  - `min` / `max`：`col < min` 或 `col > max`（数值/时间；NULL 忽略）；
  - `gte_column`：同表另一列名，违规 = `col < gte_column`（两列均非 NULL 时比较，时间/数值通用；例：`finish_time` 的 `gte_column="accept_time"` 捕获「办结早于受理」）；
  - `lte_column`：`col > lte_column`；
  - `max_ratio_column` + `max_ratio`（默认 1）：`col > max_ratio * max_ratio_column`（例：`actual_days` 的 `max_ratio_column="promise_days", max_ratio=3`）。
- **freshness**：`max_time` 为列最大值（ISO 字符串）；`stale_days = (reference_date - date(max_time)).days`；B1 运行时 `reference_date` 取服务器本地当天（除非后续扩展 `params.reference_date`，默认不设）。
- **row_volume**：按时间列 `strftime(col, '%Y-%m')` 月聚合；**排除数据中最新月份**（`latest_month_excluded`，可能是未完整当月）；首月无基线跳过；其余月份 `baseline` = 前最多 `baseline_months` 个**已有月份**行数的均值；`deviation = (count - baseline) / baseline`；`|deviation| > threshold` 记 anomaly。
- **cross_table_consistency**：
  - `orphan`：`params = {mode:"orphan", parent_table, parent_column}`；规则 `table` 为子表，`column` 为外键列；违规行 = 子表 `column` 非 NULL 且父表不存在匹配 `parent_table.parent_column` 的行。
  - `summary`：`params = {mode:"summary", child_table, parent_filter, child_filter, join_key, time_column, granularity:"month"}`；规则 `table` 为父表（如 `cases`）；`parent_filter`/`child_filter` 为 SQL 布尔表达式（作用于各自表，空则 TRUE）；`time_column` 为父表时间列；按月：`left = COUNT(DISTINCT parent.join_key)`（满足 parent_filter）、`right = COUNT(DISTINCT parent.join_key)`（父表 JOIN 子表 ON `child.join_key = parent.join_key` 且满足 child_filter）；`diff = left - right`；`|diff| > threshold` 记入 `mismatched_periods`；`total_abs_diff = Σ|diff|`。
- **diff_consistency**：`params` 内含 `side_a/side_b/keys/compare_columns?/tolerance?/aggregations?`；调用对拍引擎（B4 提供），差异总量 = `only_in_a_count + only_in_b_count + field_diff.diff_rows + Σ(aggregation_diff[*].diff_count)`；`> threshold` 触发。演示库不预埋该类型故障，由 B4 用合成对拍用例验收；默认规则模板中不含此类型。（v1.1 明确：触发条件按字面为 `DiffResult.status == "FAIL"` 且差异总量 > threshold；**仅因重复键导致的 FAIL 按 §5.6.2 各差异计数清零、total_diff=0，不触发 diff_consistency issue**。）

### 6.2 各规则类型 `evidence_json` 结构（字段名写死）

| rule_type | evidence_json 字段 |
|---|---|
| `null_rate` | `{ "total_rows": int, "null_rows": int, "null_rate": float, "threshold": float, "sample_rows": [object ≤5] }`（`sample_rows` 为违规行整行对象） |
| `uniqueness` | `{ "key_columns": [str], "duplicate_key_groups": int, "duplicate_extra_rows": int, "threshold": float, "sample_keys": [[值...] ≤10] }` |
| `enum_domain` | `{ "allowed_values": [str], "total_rows": int, "invalid_rows": int, "invalid_rate": float, "threshold": float, "invalid_values": [{"value": str, "count": int}], "sample_rows": [object ≤5] }` |
| `value_range` | `{ "conditions": object(即 params), "total_rows": int, "violating_rows": int, "violating_rate": float, "threshold": float, "column_min": any, "column_max": any, "sample_rows": [object ≤5] }` |
| `freshness` | `{ "column": "table.column", "max_time": "ISO|null", "reference_date": "YYYY-MM-DD", "stale_days": int, "threshold_days": float }` |
| `row_volume` | `{ "time_column": "table.column", "granularity": "month", "baseline_months": int, "threshold": float, "latest_month_excluded": "YYYY-MM", "months": [{"month","count","baseline","deviation","anomaly","excluded"}], "anomalies": [{"month","count","baseline","deviation"}] }` |
| `cross_table_consistency` (orphan) | `{ "mode": "orphan", "child_table": str, "child_column": str, "parent_table": str, "parent_column": str, "total_rows": int, "orphan_rows": int, "orphan_rate": float, "threshold": float, "sample_values": [any ≤10] }` |
| `cross_table_consistency` (summary) | `{ "mode": "summary", "parent_table": str, "child_table": str, "parent_filter": str, "child_filter": str, "join_key": str, "time_column": str, "granularity": "month", "threshold": float, "mismatched_periods": [{"period":"YYYY-MM","left_count":int,"right_count":int,"diff":int,"sample_keys":[any ≤10]}], "total_abs_diff": int }` |
| `diff_consistency` | `{ "diff_task_id": int|null, "status": "PASS|FAIL", "only_in_a_count": int, "only_in_b_count": int, "field_diff_rows": int, "aggregation_diff_count": int, "total_diff": int, "summary": str }` |

`sample_rows` 取值时按主表排序（`ORDER BY 1 LIMIT 5`）即可；计数类字段必须精确。

### 6.3 默认 25 条规则（种子）一览

机器可读版本在 `data/seed_health_rules.json`（含完整 `name`/`description`/`params`），B1 种子化时必须保留 ID。

| # | 规则 ID | 表.列 | 类型 | 阈值 | 级别 | 演示库结果 |
|---|---|---|---|---|---|---|
| 1 | `hr_null_cases_region_code` | cases.region_code | null_rate | 0.05 | high | 命中 F03（8.00%） |
| 2 | `hr_null_case_steps_operator_id` | case_steps.operator_id | null_rate | 0.05 | medium | 命中 F04（9.00%） |
| 3 | `hr_null_case_evals_comment_tag` | case_evals.comment_tag | null_rate | 0.05 | low | 命中 F05（6.50%） |
| 4 | `hr_null_cases_dept_code` | cases.dept_code | null_rate | 0.05 | high | 通过 |
| 5 | `hr_uniq_cases_case_id` | cases.case_id | uniqueness | 0 | high | 命中 F01（12） |
| 6 | `hr_uniq_case_steps_case_step` | case_steps (case_id, step_no) | uniqueness | 0 | high | 命中 F02（8） |
| 7 | `hr_uniq_case_evals_eval_id` | case_evals.eval_id | uniqueness | 0 | high | 通过 |
| 8 | `hr_uniq_case_evals_case_id` | case_evals.case_id | uniqueness | 0 | medium | 通过 |
| 9 | `hr_enum_cases_apply_channel` | cases.apply_channel | enum_domain | 0 | high | 命中 F06（35） |
| 10 | `hr_enum_cases_case_status` | cases.case_status | enum_domain | 0 | high | 命中 F07（14） |
| 11 | `hr_enum_case_evals_comment_tag` | case_evals.comment_tag | enum_domain | 0 | medium | 命中 F08（18） |
| 12 | `hr_enum_cases_applicant_type` | cases.applicant_type | enum_domain | 0 | medium | 通过 |
| 13 | `hr_enum_case_evals_eval_channel` | case_evals.eval_channel | enum_domain | 0 | low | 通过 |
| 14 | `hr_range_cases_fee_amount_min` | cases.fee_amount | value_range (min=0) | 0 | high | 命中 F09（7） |
| 15 | `hr_range_cases_actual_days` | cases.actual_days | value_range (min=0, max_ratio=3×promise_days) | 0 | high | 命中 F10（10） |
| 16 | `hr_range_case_evals_score` | case_evals.satisfaction_score | value_range (1~5) | 0 | medium | 命中 F11（5） |
| 17 | `hr_range_cases_promise_days` | cases.promise_days | value_range (1~60) | 0 | high | 命中 F12（4） |
| 18 | `hr_range_cases_time_order` | cases.finish_time | value_range (gte_column=accept_time) | 0 | high | 命中 F13（6） |
| 19 | `hr_fresh_case_evals_eval_time` | case_evals.eval_time | freshness | 7 | high | 命中 F14（stale 45 天） |
| 20 | `hr_fresh_cases_accept_time` | cases.accept_time | freshness | 7 | high | 通过（1 天） |
| 21 | `hr_fresh_case_steps_step_start_time` | case_steps.step_start_time | freshness | 7 | medium | 通过（1 天） |
| 22 | `hr_volume_cases_accept_time` | cases.accept_time | row_volume | 0.40 | high | 命中 F15（当月为 as-of 前第 3 月，-56.1%） |
| 23 | `hr_cross_case_steps_orphan` | case_steps.case_id | cross_table_consistency (orphan) | 0 | high | 命中 F16（25） |
| 24 | `hr_cross_case_evals_orphan` | case_evals.case_id | cross_table_consistency (orphan) | 0 | medium | 命中 F17（18） |
| 25 | `hr_cross_cases_steps_completed` | cases.case_status | cross_table_consistency (summary) | 0 | high | 命中 F18（差 10，故障月） |

- 预埋 18 个故障与上述 18 条命中规则**一一对应**；7 条通过规则在正常数据上零误报（自检在生成器内完成，阈值留足余量）。
- 行数波动规则说明：故障月 = as-of 前第 3 个自然月（as-of=2026-12-30 时 2026-09），实际 -56.1%（< -40%）；其余月份最大偏差约 +24.4%，不触发。
- 新鲜度规则说明：以运行当天为基准；演示库默认 `--as-of 当天` 生成，正常数据最新业务时间为 as-of 前一天（停滞 1 天）；若隔日未重新生成，`cases`/`case_steps` 新鲜度停滞天数会随时间增长（属预期语义）。

---

## 7. NLQ 语义层约定（确定性规则）

### 7.1 QueryPlan 解析与校验

1. **规则解析（B3，`parser="rule"`，无模型可用）**：
   - 意图识别：命中术语/口径同义词（`seed_metrics.json` 的 glossary + metrics.aliases/name）→ `explain_concept`（含「区别/不同/是什么/什么是/算不算/包含哪些/怎么算/是不是/一回事/吗」等概念问法且未要求具体时间段取数）；命中指标关键词 → `ask_metric`；否则 `other`。
   - 口径匹配：对 active 口径按 `name`/`aliases` 最长关键词匹配计分；同义词优先级：完全命中别名 > 名称 > 定义关键词。**只允许匹配 `status="active"` 的口径**。
   - 维度识别：问句中出现维度别名/维表登记值（如「各区县/按区县/分区县」→ `region`；「各部门/按部门」→ `dept`；「各事项类型/按事项类型」→ `item_type`；「各事项/按事项」→ `item`；「各渠道/按渠道/按申请渠道」→ `channel`；「按申请人类型」→ `applicant_type`；「按评价渠道」→ `eval_channel`）；必须属于该口径 `dimensions[]`，否则该维度丢弃并 warning 或反问。
   - 筛选识别：`<区县名>`（如 云河区/青岚县）→ `{field:"region",op:"eq",value:"<名称>"}`；`<部门名>`（如 市场准入科）→ `{field:"dept",op:"eq",value:"<名称>"}`；`<渠道名>` → `{field:"channel",op:"eq",value:"<值>"}`；`<事项类型>` → `{field:"item_type",op:"eq",value:"<值>"}`；`法人/自然人` 若不命中独立口径可作为 `applicant_type` 过滤。
   - 时间范围解析（中文）：`上个月` → `{"type":"last_month"}`；`本月/这个月/当月/本月至今` → `{"type":"this_month"}`；`今年/本年` → `{"type":"this_year"}`；`最近N个月/近N个月` → `{"type":"last_n_months","n":N}`（N=1~24）；`今年第X季度/YYYY年QN/YYYY年X月到Y月` → `{"type":"custom","start":...,"end":...}`；无时间词 → `null`（全量，不反问）。
   - 粒度：`按月/每个月/每月/每月趋势/趋势` → `granularity="month"`；`按天/每日` → `"day"`；`按季度` → `"quarter"`；`按年` → `"year"`。
   - 排序/limit：`最高的N个/前N名/TopN` → `sort={"field":"value","direction":"desc"}, limit=N`；`最低的N个/后N名` → `direction="asc", limit=N`；`排名` → `sort={"field":"value","direction":"desc"}`（无 limit）；未指定 limit 时 `null`。
2. **LLM 解析（`parser="llm"`，B3 在配置 provider 后启用）**：输出严格 JSON（QueryPlan 语义字段），不得包含 SQL；后端仍执行同一套校验与歧义检测。LLM 只负责语义映射，不参与计算。
3. **计划校验**（规则与 LLM 共用，失败不执行 SQL）：
   - `metric_id` 必须存在且 `status="active"` → 否则 400 `METRIC_NOT_FOUND` / `METRIC_DISABLED`（clarify 计划除外，由 `ambiguity.detected=true` 标记）；
   - `dimensions` 每项必须在该口径 `dimensions[].code` 中；
   - `filters[].field` 必须是该口径维度编码，`op`/值合法；
   - `time_range` 结构合法（`type` 与参数、`start<=end`）；
   - `granularity` 在枚举中；`limit` 1~1000；`sort.field` 只能 `"value"`。

### 7.2 时间范围语义（`resolve_time_range`，以运行当天 `today` 为准）

| type | start（含） | end（含） |
|---|---|---|
| `last_month` | 上一个自然月 1 日 | 上一个自然月最后一天 |
| `this_month` | 当月 1 日 | 运行当天 `today` |
| `this_year` | 当年 1 月 1 日 | 运行当天 `today` |
| `last_n_months`（n=1..24） | `add_months(当月1日, -(n-1))` | 运行当天 `today` |
| `custom` / `{start,end}` | `start` | `end`（须 `start <= end`） |

SQL 谓词统一为半开区间（含 start 当天 00:00:00，不含 end 次日 00:00:00）：
`{time_field} >= TIMESTAMP '{start} 00:00:00' AND {time_field} < TIMESTAMP '{end + 1 天} 00:00:00'`。

> 演示库默认 as-of=生成当天，数据截止 as-of 前一天；`this_month` / `last_n_months` 的 end=today 可覆盖全部已有数据。若运行日与演示库 as_of 相差较远，请重新生成演示库（`python scripts/gen_demo_data.py`）。

### 7.3 确定性 SQL 编译（写死）

#### 7.3.1 编译模板

```sql
SELECT
  /* granularity 非空时： */ <period_expr> AS period,
  /* 每个维度： */ <dim.field> AS <dim.code> [, <dim.label_field> AS <dim.code>_name],
  <metric.formula> AS value
FROM <metric.base_table>
/* metric.base_joins：逐个 INNER JOIN <table> ON <on> */
/* metric.dimensions 中本次用到的维度（含 filters 用到的维度）：逐个 LEFT JOIN <join.table> ON <join.on>，按表名去重 */
WHERE
  /* 1) 口径固定过滤：metric.filters 全部 AND 注入 */
  /* 2) 用户筛选：plan.filters 全部 AND 注入 */
  /* 3) 时间范围：plan.time_range 非空时按 §7.2 生成谓词（作用于 metric.time_field） */
GROUP BY /* period? + 各维度 field（无分组列时省略 GROUP BY） */
ORDER BY /* 见 7.3.4 */
LIMIT <min(plan.limit or guardrail.max_rows, guardrail.max_rows) + 1>   -- 执行侧取 max_rows+1 判断截断，最终最多返回 max_rows 行
```

- 标识符按白名单校验（存在性：base_table/dim join 表/列必须来自已注册口径定义，不拼接用户自由文本到 SQL 结构；`formula` 已在口径保存时校验）。
- `period_expr` 按 `granularity`（作用于 `metric.time_field`，表名取 `metric.time_field` 的前缀）：
  - `day`: `strftime(<tf>, '%Y-%m-%d')`
  - `month`: `strftime(<tf>, '%Y-%m')`
  - `quarter`: `strftime(<tf>, '%Y') || '-Q' || CAST(quarter(<tf>) AS VARCHAR)`
  - `year`: `strftime(<tf>, '%Y')`
- 用户筛选值绑定（防注入）：字符串值以参数/转义字面量绑定；`op` 编译：
  - 维度有 `label_field` 时，`eq/in` 匹配 `(label_field = v OR field = v)`（如 `region` 值可为 `云河区` 或 `QC01`）；其余 op 作用于 `field`（编码/列值）；
  - 维度无 `label_field` 时直接作用于 `field`；
  - `in/not_in` 用 `IN (...)`/`NOT IN (...)`；`between` 用 `BETWEEN a AND b`；`is_null` → `IS NULL`；`not_null` → `IS NOT NULL`；`ne` 注意 NULL 语义（`<>`）。
- 分组输出：**维表/维度 `LEFT JOIN`**，未匹配/NULL 作为一组（值为 NULL）；`metric.base_joins` 为 `INNER JOIN`（评价口径因此只统计能关联办件的评价）。
- 聚合无维度无粒度时：`SELECT <formula> AS value FROM ... WHERE ...` 返回 1 行（`COUNT` 为 0、`SUM/AVG` 为 NULL 时 validation.non_empty 仍为 true? 定义：无分组单行结果 `row_count=1`；`validation.non_empty = row_count > 0 && 结果至少一行有非 NULL 的 value`？为简单起见：`non_empty = row_count > 0`；单行全 NULL 值情况由 `ok` 另判？统一写死：`non_empty = row_count > 0`。空过滤单行 COUNT=0 仍 non_empty=true。B4 评测以结果值核对期望。）。

#### 7.3.2 执行护栏（所有只读 SQL 共用：NLQ 编译 SQL、对拍 SQL、体检下推）

- 仅允许**单条** `SELECT` / `WITH ... SELECT` 语句；禁止多语句（`;` 仅允许结尾可选分号）、注释绕过、DDL/DML（`INSERT/UPDATE/DELETE/DROP/ALTER/CREATE/TRUNCATE/REPLACE/MERGE/ATTACH/DETACH/COPY/PRAGMA/CALL/EXPORT/IMPORT/INSTALL/LOAD/GRANT/REVOKE/VACUUM`）。
- 实现建议：sqlglot（DuckDB 方言）解析为单条 AST，根节点必须为 `Select`/`Union`（且不含写操作节点）；再在 `read_only=True` 的 DuckDB 连接上执行。
- 超时：`guardrails.query_timeout_s`（默认 15s），用 DuckDB `interrupt()` 或等效机制定时中止，超时返回 `400 SQL_TIMEOUT`（对拍）/ 问数 `validation.ok=false` 或 `500`？统一：超时返回 `400 SQL_NOT_ALLOWED`？——写死：超时错误码 `SQL_TIMEOUT`（HTTP 400），并在 NLQ 中记为失败但保留凭据（`validation.ok=false`，message 说明超时）。
- 行数：`guardrails.max_rows`（默认 1000）；NLQ 编译 SQL 取 `max_rows+1` 行判断截断并最多返回 `max_rows` 行；对拍 SQL 侧上限 200,000 行（超出报 `400 SQL_NOT_ALLOWED`）。
- 被拦截：返回 `400 SQL_NOT_ALLOWED`（中文说明原因）。

#### 7.3.3 结果表列命名（NLQTable）

按以下顺序输出列：

1. `granularity` 非空时：`period`（`label`: `日期|月份|季度|年份`，`type`: `string`）；
2. 每个请求维度：`<code>`（`label`: 维度 `name`；`type`: `string`；值为 `dim.field` 编码/列值）与（若 `label_field` 非空）`<code>_name`（`label`: `<name>名称`；`type`: `string`；值为标签）；
3. 指标值：`value`（`label`: 口径 `name`；`type`: `number`；`unit`: 口径 `unit`）。

`chart` 的 `x`/`y` 指向上述列名（多维度时 `x` 为第一个维度列，`y` 为 `value`）。

#### 7.3.4 排序与截断

- 有 `granularity` 且无 `sort`：`ORDER BY period ASC`（同 period 内按维度列升序，NULL 最后）。
- 有 `sort`：`ORDER BY value <direction>`（同值按维度/period 升序）。
- 无上述：按维度列升序（NULL 最后）。
- `limit`：`min(plan.limit, guardrails.max_rows)`；无 `limit` 时最多 `max_rows` 行；若实际结果超过该上限则截断、`table.truncated=true`、`validation.max_rows_applied=true`、`warnings` 追加截断提示。（v1.1 明确：仅当截断由 `guardrails.max_rows` 触发时 `max_rows_applied=true` 且 warning 为 `结果已按 max_rows=N 截断`；由 `plan.limit` 触发时 `truncated=true`、`max_rows_applied=false`、warning 为 `结果已按 limit=N 截断`。）

### 7.4 歧义反问触发条件（`answer_type="clarification"`）

满足任一条即反问，**不猜、不执行 SQL**；`plan_used.ambiguity.detected=true`，`plan_used.ambiguity.question` 与 `clarification.question` 一致，`candidates` 列出可选项：

1. **`multiple_metrics`**：问句同时显著命中 ≥2 个 active 口径且无法由更具体的别名/筛选消歧（典型：泛化量词「办了多少件」「多少件」「情况怎么样」同时匹配“办件量/办结量”或“超期办件数/超期率”或“满意度平均分/满意率”）。
2. **`time_field_ambiguous`**：同一业务对象的统计可能按不同时间字段归属（如「上个月办了多少件」按 accept_time 还是 finish_time），且问句未指明「受理/办结/评价」等限定词。
3. **`concept_too_broad`**：问句要求“取数”式询问复合概念（如「今年办件质效怎么样？」「各区满意度情况怎么样？」命中术语表中复合概念/多义概念且未指明具体口径），候选 = 术语 `related_metric_ids` 或同名多口径。
4. **`missing_time_range`**：保留原因码；默认规则解析**不启用**（未写时间默认全量数据期间，`time_range=null`）。仅当 LLM 或特定配置判定必须时间范围但缺失时使用。
5. **`unsupported`**：无法映射到任何口径/术语（`intent="other"`），如超出演示库范围的业务（12345 热线工单取数、真实地区数据等）；`candidates=[]`，反问请用户补充口径或换个说法；`plan_used.ambiguity.detected=true`。

反问示例（写死格式）：
- “上个月办了多少件？”→ `multiple_metrics`，候选 `m_case_volume`、`m_completed_volume`；
- “超期情况怎么样？”→ `multiple_metrics`，候选 `m_overdue_count`、`m_overdue_rate`；
- “各区的满意度怎么样？”→ `multiple_metrics`，候选 `m_avg_satisfaction`、`m_good_rate`；
- “今年办件质效怎么样？”→ `concept_too_broad`，候选 `m_on_time_rate`、`m_avg_duration`、`m_overdue_rate`、`m_avg_satisfaction`。

### 7.5 答案组装与图表建议

- **summary（规则模板，无模型）**：由「时间范围描述 + 分组描述 + 口径名称 + 结果摘要」拼装，例如：
  - 单值：`上个月（2026-11-01 至 2026-11-30）办件量为 3,355 件。`
  - 分组：`上个月（2026-11-01 至 2026-11-30）各区县办件量如下：云河区 612 件、青禾区 548 件、……（共 9 组，含区县为空的 1 组）。`
  - 数字格式化保留口径 `precision` 位（默认 0 位，千分位可选）；数字只能来自查询结果。LLM 仅可改写措辞，改写后须与结果数字一致。
- **chart 自动建议规则**：
  - 结果为空或仅表格 → `type="table"`（`x=null,y=null`）；
  - 无维度、无粒度、1 行 1 值 → `type="metric"`；
  - 有 `granularity` 且 1 个指标列 → `type="line"`（`x=period`，`y="value"`）；
  - 1 个维度、1 个指标列、无粒度 → `type="bar"`（`x` 为维度标签列：有 `<code>_name` 用 `<code>_name`，否则 `<code>`；`y="value"`）；前端可切换 pie/table；
  - 2 个及以上维度 → `type="table"`。
- **凭据**：问数成功必须同时返回 `table`、`chart`、`summary`、`metric_cards`（≥1）、`generated_sql`、`validation`；缺一视为不满足契约。

### 7.6 概念解释（`explain_concept`）

- 数据来源：`data/seed_metrics.json` 的 `glossary`（12 条术语）+ `metrics` 口径卡片（active）。
- 规则模式：按问题中的术语/别名/口径名匹配；比较类问法（「区别」「不同」「是不是」「一回事」「算不算」「和…比」）同时命中两个术语时，分别给出定义并说明对比关系；未直接命中术语时按关键词（如「质效」「绩效」「时限」「网办」「热线」「工单」「超期」「满意度」）匹配 `term`/`aliases`/`compare_with`。
- 输出：`answer_type="answer"`、`intent="explain_concept"`、`table=null`、`generated_sql=null`、`validation=null`、`summary` 为中文解释文本、`explanation` 填 `terms`/`cited_metric_ids`/`citations`/`text`、`metric_cards` 为 `cited_metric_ids` 对应的当前口径卡片（仅 active；找不到则空数组）。
- 不执行 SQL、不产出数字结果；引用口径必须来自口径卡片/术语表定义（可展示口径版本号）。
- LLM 模式：可润色 `text`/`summary` 措辞，但定义要点与引用关系必须来自检索结果，不得编造术语或口径。

---

## 8. 演示库 DuckDB Schema 与数据文件约定

### 8.1 DuckDB 表结构（schema `main`）

字段名英文 `snake_case`，业务含义详见 `data/demo_dictionary.md`。

```sql
-- 区县维度（8 行，全部虚构：云川市 + 6 区 2 县）
dim_region(region_code VARCHAR PK, region_name VARCHAR, city_name VARCHAR, region_type VARCHAR)

-- 部门维度（10 行，虚构科室）
dim_department(dept_code VARCHAR PK, dept_name VARCHAR, dept_group VARCHAR)

-- 政务服务事项维度（72 行）
dim_item(item_code VARCHAR PK, item_name VARCHAR, item_type VARCHAR, dept_code VARCHAR,
         legal_days INTEGER, promised_days INTEGER, fee_standard DECIMAL(10,2))

-- 办件主表（约 8 万行；逻辑主键 case_id，因预埋重复键故障故意不建主键约束）
cases(case_id VARCHAR, item_code VARCHAR, dept_code VARCHAR, region_code VARCHAR,
      apply_channel VARCHAR, applicant_type VARCHAR, accept_time TIMESTAMP, finish_time TIMESTAMP,
      case_status VARCHAR, actual_days INTEGER, promise_days INTEGER, is_overdue VARCHAR,
      fee_amount DECIMAL(10,2), handler_id VARCHAR)

-- 办理环节表（约 16 万行；主键 step_id，逻辑组合键 (case_id, step_no) 不建约束）
case_steps(step_id VARCHAR PK, case_id VARCHAR, step_no INTEGER, step_name VARCHAR,
           step_start_time TIMESTAMP, step_end_time TIMESTAMP, operator_id VARCHAR)

-- 办件评价表（约 3 万行；主键 eval_id）
case_evals(eval_id VARCHAR PK, case_id VARCHAR, eval_time TIMESTAMP,
           satisfaction_score INTEGER, eval_channel VARCHAR, comment_tag VARCHAR)

-- 生成元数据（key/value）
demo_meta(key VARCHAR PK, value VARCHAR)   -- as_of_date, seed, generated_at, data_start_date, data_end_date, schema_version, generator_version, disclaimer
```

登记枚举值域：

| 表.字段 | 登记值域 |
|---|---|
| `dim_region.region_type` | 市辖区、县 |
| `dim_item.item_type` | 行政许可、公共服务、行政确认、其他行政权力 |
| `cases.apply_channel` | 窗口、网上大厅、APP、自助终端 |
| `cases.applicant_type` | 自然人、法人 |
| `cases.case_status` | 已办结、办理中、已退回、已撤销 |
| `cases.is_overdue` | 是、否（仅已办结非空） |
| `case_steps.step_name` | 受理、审核、审批、办结、发证 |
| `case_evals.eval_channel` | 短信、APP、窗口评价器、网上大厅 |
| `case_evals.comment_tag` | 非常满意、满意、基本满意、不满意 |
| `case_evals.satisfaction_score` | 整数 1~5 |

时间口径：
- `cases.accept_time` 受理时间（办件量/受理类口径归属字段）；
- `cases.finish_time` 办结时间（办结量/按期/超期/平均时长归属字段，仅已办结非空）；
- `case_evals.eval_time` 评价时间（满意度/满意率归属字段；演示库停更在 as-of 前 45 天）；
- `case_steps.step_start_time` / `step_end_time`（流程环节；办结环节结束时间 = `cases.finish_time`）。
- 生成范围：as-of 所在月往前 24 个完整自然月 + 当月 1 日至 as-of 前一天；时间均为本地 naive `TIMESTAMP`。

### 8.2 数据文件格式

#### `data/seed_metrics.json`

```json
{
  "schema_version": "1.0",
  "description": "…",
  "disclaimer": "…",
  "metrics": [ /* 13 个 Metric（§5.1.1；种子文件不含 created_at/updated_at） */ ],
  "glossary": [
    {
      "term": "办件质效",
      "aliases": ["政务服务质效", "办件质量效率", "质效"],
      "definition": "……",
      "related_metric_ids": ["m_on_time_rate", "m_avg_duration"],
      "compare_with": ["部门绩效考核"]
    }
  ]
}
```

- 必含口径（13 条，ID 写死，供评测与演示引用）：`m_case_volume`（办件量）、`m_completed_volume`（办结量）、`m_on_time_rate`（按期办结率）、`m_overdue_count`（超期办件数）、`m_overdue_rate`（超期率）、`m_avg_duration`（平均办结时长）、`m_avg_satisfaction`（满意度平均分）、`m_good_rate`（满意率）、`m_online_rate`（网办率）、`m_fee_total`（收费总额）、`m_offline_window_volume`（线下窗口办件量）、`m_legal_person_volume`（法人办件量）、`m_pending_count`（在办件数）。
- 术语表 12 条：办件质效、部门绩效考核、受理量、办结量、按期办结率、超期率、法定时限、承诺时限、办结时长、网办率、12345 热线工单、超期办件；含两两对比（`compare_with`）：办件质效↔部门绩效考核、受理量↔办结量、按期办结率↔超期率、法定时限↔承诺时限、办结时长↔承诺时限、网办率↔窗口办件量、12345 热线工单↔办件量等。
- `glossary` 与 `metrics` 同文件（**不另建 `data/glossary.json`**）。

#### `data/eval_set.json`

```json
{
  "schema_version": "1.0",
  "description": "…",
  "as_of_reference": "2026-12-30",
  "anchoring_note": "…",
  "total": 41,
  "distribution": { "ask": 27, "clarify": 4, "explain": 10 },
  "cases": [ /* EvalCase（§5.7.2）；expected_answer/expected_sql 初稿为 null，由 B4 实测回填 */ ]
}
```

- 每条用例字段：`id, question, expected_behavior, expected_intent, expected_metric_id, expected_candidates[], expected_terms[], expected_dimensions[], expected_filters[], expected_time_range, expected_granularity, expected_limit, expected_sort, expected_note, expected_answer, expected_sql`。
- 分布：ask 27 / clarify 4 / explain 10；只写问句与期望结构，不写死数字；B4 同步入库 `eval_cases`（`source="seed"`）并回填 `expected_answer` / `expected_sql`（基于确定性编译器与参考 SQL 实测）。

#### `data/demo_faults.json`

```json
{
  "schema_version": "1.0",
  "generated_at": "…",
  "as_of_date": "2026-12-30",
  "seed": 42,
  "disclaimer": "…",
  "summary": {
    "fault_count": 18,
    "by_rule_type": { "uniqueness": 2, "null_rate": 3, "enum_domain": 3, "value_range": 5, "freshness": 1, "row_volume": 1, "cross_table_consistency": 3 },
    "default_rules_total": 25,
    "triggered_issue_count": 18,
    "triggered_rule_ids": ["..."],
    "passed_rule_ids": ["..."],
    "false_positive_rule_ids": [],
    "note": "…"
  },
  "faults": [
    {
      "id": "F01",
      "rule_type": "uniqueness",
      "table": "cases",
      "column": "case_id",
      "key_columns": ["case_id"],
      "severity": "high",
      "description": "…",
      "expected_rule_id": "hr_uniq_cases_case_id",
      "default_threshold": 0,
      "threshold_semantics": "…",
      "expected_evidence": { /* 与 §6.2 evidence_json 同构，生成后实测值 */ },
      "triggered_by_default_rules": true
    }
  ]
}
```

- 18 个故障：F01~F18，覆盖规则类型 1~7（不包含 `diff_consistency`；由 B4 合成对拍用例验收）；`expected_evidence` 由生成器对 DuckDB 实测执行规则后写入。
- `data/demo_faults.json` 仅用于验收核对，**不在演示界面展示**。

#### `data/seed_health_rules.json`

```json
{
  "schema_version": "1.0",
  "generated_at": "…",
  "as_of_date": "2026-12-30",
  "note": "…",
  "rule_type_threshold_semantics": { "null_rate": "…", "...": "…" },
  "rules": [ /* 25 个 HealthRule（含 id,name,table,column,rule_type,threshold,params,severity,enabled,is_default,description） */ ]
}
```

#### `data/demo_dictionary.md`

每张表字段业务含义、登记枚举值域、时间口径说明、统计口径注意事项、合成数据声明、如何重新生成（详见文件）。

#### `scripts/gen_demo_data.py` CLI

- 参数：`--as-of YYYY-MM-DD`（默认当天）、`--seed N`（默认 42）、`--out PATH`（默认 `data/demo.duckdb`）、`--csv`（额外导出各表 CSV 到 `data/csv/`）、`--faults-out PATH`（默认 `data/demo_faults.json`）、`--rules-out PATH`（默认 `data/seed_health_rules.json`）、`--skip-verify`。
- 行为：确定性生成 6 张业务表 + `demo_meta`（写入 `as_of_date`/`seed`/`generated_at` 等）；重复运行幂等覆盖输出文件；生成后自动执行 25 条默认规则自检（18 条命中故障、7 条通过、无漏报无误报），失败则非零退出并报错。

---

## 9. 对拍引擎约定

- 输入输出结构见 §5.6；`POST /api/diff/run` 同步执行并持久化到 `diff_tasks`（`result_json` 存完整 DiffResult；`side_a_ref_json`/`side_b_ref_json` 存请求侧 ref 原文；`keys_json`、`compare_columns_json`、`tolerance_json`、`agg_json`、`status`、`duration_ms`）。
- 与体检的复用：`diff_consistency` 规则调用同一对拍引擎（`side_a`/`side_b`/`keys` 来自规则 `params`），返回 `DiffResult` 后按 §6 生成 issue。
- 与问数答案的「基线对拍」：`side_a` 可为 `{"type":"qa","qa_id":<id>}`，`side_b` 可为 `{"type":"dataset","dataset_id":"ds_..."}`（上传基线 CSV）或另一 `qa`/`sql`；无额外专用接口。
- 只读护栏：SQL 类来源必须通过 §7.3.2 护栏；单次对拍两侧各最多 200,000 行（超限 `400 SQL_NOT_ALLOWED`）；执行超时按 `guardrails.query_timeout_s`。
- 合成验收用例（B4 自备，需 100% 符合预期，写入 `backend/tests/`）：至少覆盖 ① 两侧一致 → PASS；② 行数差；③ 键差集 A 有 B 无 / B 有 A 无；④ 同键字段差异（含数值容差、NULL 相等）；⑤ 按维度聚合差；⑥ 重复键 → FAIL 且 `key_check.ok=false`；⑦ 导出 HTML/JSON。
- 导出 HTML 需包含：结论 PASS/FAIL、两侧来源与行数、键唯一性检查、键差集计数与样本、字段差异按列汇总与样本、聚合对拍表。

---

## 10. 反馈与评测约定

### 10.1 反馈闭环

1. 问数答案返回 `id`；用户点赞/点踩调用 `POST /api/feedback`（点踩必填 `error_type`，可填 `note`/`correct_value`）。
2. 点踩进入「待修复」（`status="open"`）；Owner 可将状态改为 `fixing` → `fixed`（修订口径/别名/SQL 后）或 `rejected`（不是口径问题，需 `resolution_note` 说明理由）。
3. 口径修订走 `PUT /api/metrics/{id}`（自动 version+1 + 快照），或 `enable/disable`。
4. 反馈可沉淀为回归评测用例（`PUT /api/feedback/{id}` `create_eval_case=true` → `eval_cases.source="feedback"`）；口径修改后调用 `POST /api/eval/run`（可传 `case_ids` 只跑回归用例）一键回归，比较修正前后结果。
5. 演示验收链路：点踩 → 待修复 → 改口径（加同义词/改定义/改 SQL）→ 回归通过 → 反馈置 `fixed`。全流程可复现。

### 10.2 评测判定规则（`POST /api/eval/run` 与 `scripts/eval_nlq.py` 共用）

对每条用例产出 `EvaluationResult`（§5.7.3）：

- **ask**：通过需同时满足：
  1. `actual_behavior == "ask"`（`answer_type="answer"`、`intent="ask_metric"`）；
  2. `plan_used.metric_id == expected_metric_id`；
  3. 维度集合相等：`set(plan.dimensions) == set(expected_dimensions)`；
  4. 用户筛选一致：`plan.filters` 与 `expected_filters` 语义等价（field/op/value 集合相等，值大小写去空白比较）；
  5. 时间范围等价：按 §7.2 解析后的 `(start,end)` 相等（expected 为 null 时 plan 也须为 null；`custom` 与 `{start,end}` 等价）；
  6. `plan.granularity == expected_granularity`；`plan.limit == expected_limit`；`expected_sort` 非空时 `plan.sort.direction == expected_sort`；
  7. 结果核对：若用例 `expected_answer` 已回填，将 `table.rows`（按维度/period 对齐，数值容差 `abs=0.01` 或相对 1e-4）与期望比对，行数/分组键/指标值须一致；`expected_sql` 存在时可选核对生成 SQL 与参考 SQL 结果一致（语义等价即可，不要求文本相同）。
  - 任一项失败 → `passed=false`，`failure_reason` 写明第一处失败原因，`checks` 逐项记录。
- **clarify**：通过需 `answer_type=="clarification"`、`intent=="ask_metric"`（或 other）、`plan_used.ambiguity.detected==true`、`clarification.question` 非空、且 `clarification.candidates` 的 `metric_id` 集合包含 `expected_candidates`（允许额外合理候选，至少覆盖期望集合）。
- **explain**：通过需 `answer_type=="answer"`、`intent=="explain_concept"`、`table==null`、`generated_sql==null`；`explanation.terms` 或 `citations` 覆盖 `expected_terms` 全部术语；`summary` 非空且包含被引用术语的关键定义要点；若术语有 `related_metric_ids`，`metric_cards` 或 `explanation.cited_metric_ids` 至少引用 1 个相关口径（引用需可追溯）。
- **汇总**：`accuracy = passed_cases / total_cases`（4 位小数）；`by_behavior` 分 `ask/clarify/explain` 统计 `total/passed`。
- **基线对比**：见 §4.6 `POST /api/eval/run`；未配置模型必须 `baseline_status="skipped"` 且数字为 `null`；配置模型后基线为「裸 LLM 直接写 SQL 执行」模式（不给口径语义层），与语义层在同一用例集上对比；报告中必须同时给出 `semantic` 与 `baseline` 两项实测数字及模型名，**不得编造、不得用不同用例集对比**。（v1.1 明确：`baseline=false` 时 `skipped` 且 note 为 `本次未请求基线对比`；`baseline=true` 且 `provider=none` 时 note 为 `未配置 LLM（provider=none），裸 LLM 基线跳过`；基线用例集与语义层完全相同，clarify/explain 用例在裸 LLM 基线中计失败，ask 用例取模型 SQL 结果最后一列与 `expected_answer.value` 多重集按容差比对。）
- （v1.1 明确）`explain` 的「关键定义要点」判定采用确定性启发式：`summary` 包含术语名，且该术语定义原文整体出现，或至少 30% 的定义子句（按标点切分、长度 ≥4 的子句）出现；实现位于 `backend/app/feedback/evaluator.py:_definition_key_points_ok`。
- （v1.1 明确）`expected_answer` 统一格式 `{"columns":[names], "rows":[{col:val}], "row_count":n}`（`value` 为指标列）；引擎兼容数组 rows / 对象 columns，数值容差 `abs<=0.01 || rel<=1e-4`；`expected_sql` 作为回填参考 SQL 留存，评测时不重复执行（回填即用同一编译器实测生成）。反馈沉淀用例默认 `expected_answer=null`（判定校验问数凭据齐备），可通过 `expected_override` 指定期望。
- **脚本**：`scripts/eval_nlq.py`（B4 实现）支持 `--mode rule|auto|llm`、`--baseline`、`--out <json>`，输出与 `EvalRun` 同构的结果文件（默认 `data/reports/eval_result.json`，生成物不入库）。无模型环境下运行 `python scripts/eval_nlq.py --mode rule` 必须能完成并输出语义层分数；`--baseline` 在无模型时应明确输出 skipped 说明。

### 10.3 评测集验收目标（来自 MVP §8）

- 评测集 41 条（30~50 范围），语义层规则模式准确率目标 **≥ 85%**（实测数字记录在 B4 报告/README，不预填）。
- 概念解释 10 条答对 ≥ 8 且引用口径定义；每条问数答案 100% 带口径卡片 + 生成 SQL + 校验结果。

---

## 11. LLM Provider 接口契约

### 11.1 配置（SQLite `app_settings.llm_config`，经 `/api/settings` 读写）

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `provider` | `"none" \| "openai_compatible" \| "ollama"` | `"none"` | 模型提供方 |
| `base_url` | string | `""` | OpenAI 兼容：API 根地址（如 `https://api.example.com/v1`）；Ollama：默认 `http://127.0.0.1:11434` |
| `api_key` | string | `""` | 仅 `openai_compatible` 使用；仅写，GET 不回传明文 |
| `model` | string | `""` | 模型名 |
| `timeout_s` | int | `30` | 单次请求超时秒数（1~300） |

### 11.2 Provider 接口（`backend/app/llm/__init__.py` 已定义 Protocol）

```python
class LLMProvider(Protocol):
    name: str                                              # "openai_compatible" | "ollama"
    def is_configured(self) -> bool: ...
    def chat_text(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> str: ...
    def chat_json(self, system_prompt: str, user_prompt: str, *, temperature: float = 0.0) -> dict: ...
```

- `openai_compatible`：`POST {base_url.rstrip('/')}/chat/completions`，请求体 `{"model": model, "messages": [{"role":"system","content":...},{"role":"user","content":...}], "temperature": temperature, "response_format": {"type":"json_object"}（chat_json 时）}`；Header `Authorization: Bearer {api_key}`；解析 `choices[0].message.content`。
- `ollama`：`POST {base_url.rstrip('/')}/api/chat`，请求体 `{"model": model, "messages": [...], "stream": false, "format": "json"（chat_json 时）, "options": {"temperature": temperature}}`；解析 `message.content`。
- `chat_json` 严格要求：去除 Markdown 代码围栏（```json ... ```）后 `json.loads`，非 dict 或解析失败抛 `LLMResponseFormatError`；解析结果再经业务 schema 校验，不合格由调用方回退/报错。
- 统一异常：`LLMCallError`（网络/超时/HTTP 非 2xx）、`LLMResponseFormatError`（JSON 解析/schema 失败）。

### 11.3 允许与禁止（硬规则）

- **允许**的 LLM 用途：①NLQ 意图解析为 QueryPlan（不得输出 SQL）；②SQL 导入草案的命名/别名/定义润色（不得改 formula/source_sql/filters/time_field）；③概念解释文字润色；④问数答案 summary 措辞改写（数字必须与执行结果一致）；⑤可选的体检规则候选建议（人工确认后生效）。
- **禁止**：LLM 直接写/执行 SQL、LLM 计算或改写数字、LLM 直接修改口径或自动入库、发送全量业务数据。
- 云端调用只发送必要摘要：用户问题、口径定义/术语表、表结构摘要、至多 5 行受限样本；不发送全量数据。prompts 统一放 `backend/app/llm/prompts/`。
- `provider="none"` 时所有接口必须正常工作：意图解析（规则）、SQL 草案抽取（sqlglot 规则）、概念解释（glossary 检索）、评测（规则模式）、体检/对拍全部确定性可跑；评测基线为 `skipped`。

---

## 12. 批次边界、实现顺序与变更记录

### 12.1 批次边界

| 批次 | 范围 | 主要文件 |
|---|---|---|
| **B0（本批）** | 骨架 + 契约 + 演示库生成器/故障清单 + 种子口径 + 评测集 + SQLite DDL + settings 读写 + healthz/datasources/tables 可用 | `docs/CONTRACT.md`、`data/*`、`scripts/*`、`backend/`、`frontend/` |
| B1 | CSV 导入/画像；体检 8 类规则引擎（含 `diff_consistency` 对接接口预留）、规则 CRUD、运行报告与导出、默认规则种子化 | `backend/app/datasource/`、`backend/app/health/`、`backend/app/api/datasource.py`、`health.py`、`frontend/src/views/DatasourceView.vue`、`HealthView.vue` |
| B2 | 口径 CRUD/版本/回滚/启停、SQL 导入解析与 LLM 润色草案、确认入库、种子口径导入 | `backend/app/metrics/`、`backend/app/api/metrics.py`、`MetricsView.vue` |
| B3 | LLM Provider、NLQ 规则/LLM 解析、计划校验、歧义反问、确定性编译器、只读护栏执行、答案组装、概念解释、历史 | `backend/app/nlq/`、`backend/app/llm/`、`backend/app/api/nlq.py`、`NlqView.vue`、`SettingsView.vue` 表单 |
| B4 | 对拍引擎/页、反馈与待修复、回归评测集、评测跑分脚本、`diff_consistency` 规则执行 | `backend/app/diff/`、`backend/app/feedback/`、`scripts/eval_nlq.py`、`DiffView.vue`、`FeedbackView.vue` |
| B5 | 问数自动出图完善、体检概览图、E2E（Playwright + Edge headless）、`start.bat`/`stop.bat`、README、GIF 脚本、演示脚本 | `frontend/`、`start.bat`、`stop.bat`、`docs/DEMO.md`、README |

实现顺序依赖：B1/B2 可并行（均只依赖 B0 契约）；B3 依赖 B2（口径读取）与 B0 种子口径；B4 依赖 B3（评测调用 NLQ）与 B1 体检引擎（`diff_consistency` 复用对拍引擎，反向由 B1 预留调用或 B4 追加规则执行器）；B5 最后集成。

### 12.2 后续开发注意事项（契约级）

1. 不得修改 `data/demo_faults.json`、`data/demo_dictionary.md` 的口径含义；如需调整演示库须先改契约并同步重生成、重跑自检。
2. 新增 SQLite 字段/表必须先更新本文件 §3 并同步 `storage.py:META_SCHEMA_SQL`（幂等迁移）。
3. 所有错误响应保持 `{"code","message"}` 两字段；成功列表保持 `{"items","total"}`。
4. 默认体检规则的触发语义必须与 `scripts/gen_demo_data.py:eval_rule` 一致，验收可直接拿 `data/demo_faults.json` 对拍。
5. NLQ 编译 SQL 的维度关联用 `LEFT JOIN`、`base_joins` 用 `INNER JOIN`，结果列命名与排序遵循 §7.3，保证 B4 评测可自动核对。
6. 问数答案（`answer_type="answer"` 且 `intent="ask_metric"`）必须齐备凭据 `metric_cards + generated_sql + validation + table + summary`；概念解释不执行 SQL。
7. 未配置模型时任何功能不得因缺少 LLM 报错；评测基线必须 `skipped`。
8. git 仅本地 commit，不 push、不建远端、不访问 GitHub。
9. 测试/临时文件自行清理，不提交 `data/demo.duckdb`、`data/app.db`、`.venv`、`node_modules`、`frontend/dist`。

### 12.3 变更记录

- 2026-12-30 v1.1（前端体验改版同步，**不改变任何 API、数据结构或后端语义**）：前端新增 `#/home` 概览页（只读聚合既有接口，不新增后端接口）并作为 `/` 与未知路由的默认落点；7 个业务路由不变；问数页为更窄阅读列（前端布局）。设计规范见 `docs/DESIGN.md`。
- 2026-12-30 v1.1（B5 集成收尾同步）：根据 B1~B4 交付报告与 B5 联调结果补齐契约文字并同步 DDL（**不改变既有接口语义**）：
  1. **DDL 同步**（`storage.py:META_SCHEMA_SQL` 与 §3.1 完全一致）：`metrics` 增补 `base_table`、`base_joins_json`；`eval_cases` 增补 `expected_candidates_json`、`expected_terms_json`、`expected_limit`、`expected_sort`；`eval_runs` 增补 `baseline_note`、`baseline_results_json`；`diff_datasets` 增补 `name`（`POST /api/diff/datasets` 的 `name` 落库并在响应中返回）。保留 B2 `ensure_metric_schema` 与 B4 `ensure_schema` 的幂等 `ALTER TABLE` 迁移以兼容旧库；B5 新增 `_ensure_meta_tables` 为旧库补 `diff_datasets.name`。
  2. **体检**（B1/B5）：`HealthReport` 可选字段 `rule_errors`（单条规则失败不中断整次体检，`rules_passed = rules_total - len(issues) - len(rule_errors)`）；`issues_by_severity` / `issues_by_rule_type` 仅输出非零键；`freshness` 支持可选 `params.reference_date`；`value_range` 的 `min/max` 额外接受 ISO 日期时间字符串；上传显式 `table_name` 按正则原样校验（`upload_` 前缀仅用于缺省文件名清洗）；GBK 上传统一转 UTF-8 落盘；`format` 大小写不敏感。
  3. **口径中心**（B2）：`parse_status` 以规则文字为准（有 warning 即 `partial`），示例已同步为 `ok/[]`；`rollback` 按快照恢复 `status`；`source_sql` 非只读/多语句返回 `400 INVALID_METRIC`；重复 `confirm` 同一 `import_id` 允许追加；SQL 导入多语句重名自动加 `_2/_3` 后缀；`/api/metrics` 缺必填字段由 Pydantic 返回 `422 VALIDATION_ERROR`。B2 SQL 润色 prompt 保留在 `backend/app/metrics/prompts/`（未迁移）。
  4. **问数/LLM**（B3）：`NLQAnswer` / `plan_used` 附加 `as_of_date`；只读 SQL 超时统一 `400 SQL_TIMEOUT`，问数路径记录 `validation.ok=false` 并保留凭据、HTTP 200；`max_rows_applied` 仅标识 `max_rows` 截断（`plan.limit` 截断只置 `truncated=true`）；`mode="llm"` 非法输出统一 `502 LLM_CALL_FAILED`，`auto` 回退规则并写入 warning；规则解析默认不启用 `time_field_ambiguous` 单独原因码（泛化量词归 `multiple_metrics`）。
  5. **对拍**（B4/B5）：`table` 来源表不存在返回 `400 TABLE_NOT_FOUND`，SQL 语法/列错误 `400 SQL_EXECUTION_ERROR`；聚合 `count` 语义：`measure="*"` 计行数、`measure=列名` 计该列非 NULL 数，`measure="*"` 配非 count → `400 INVALID_DIFF_REQUEST`；`sum/avg/min/max` 忽略 NULL/非数值，两侧均 null 视为相等；`diff_tasks.compare_columns_json` 存请求原文（`DiffResult.compare_columns` 为解析后的共有列交集）；仅重复键导致的 FAIL 不触发 `diff_consistency` issue（按其差异总量公式为 0）。
  6. **反馈与评测**（B4/B5）：`GET /api/eval/cases` 默认 `limit=100`（最大 100）；`expected_answer` 统一格式与容差写明；`explain` 定义要点采用确定性启发式；`eval_set.json` 同步策略（幂等、不覆盖用户修改、仅补齐空 expected_answer/expected_sql）与裸 LLM 基线判定细节写明；反馈沉淀用例可带 `expected_override`，B5 前端新增「沉淀为回归用例（可修正期望口径）」弹窗与反馈行「重跑回归」（`POST /api/eval/run` 传 `case_ids`）按钮。
  7. **前端/启停**（B5）：`start.bat` / `stop.bat` 完成一键启停；`NlqView` 按 §7.5 实现自动选图、表格常显与 ECharts 实例复用平滑刷新；`data/app.pid` 为运行时文件（不入库）。
- 2026-12-30 v1.0（B0）：初稿并定稿。确定统一错误格式 `{code,message}`、SQLite 元数据表结构与 DDL、全部 REST API、共享结构（Metric/QueryPlan/NLQAnswer/HealthRule/HealthIssue/HealthReport/DiffRequest/DiffResult/Feedback/EvalCase/EvalRun/EvaluationResult）、8 类体检规则阈值语义与证据结构（25 条默认规则）、NLQ 确定性编译/时间范围/歧义反问/概念解释/只读护栏、演示库 Schema、数据文件格式、LLM Provider 接口与 B1~B5 边界。
