# 真实后端 E2E 测试说明

本项目的 E2E 使用 **Playwright（`playwright-core` + 系统 Microsoft Edge headless）** 驱动真实 Chromium 浏览器，连接**真实 FastAPI + DuckDB + SQLite 后端**（无 mock、无前端接口拦截），端到端验证「概览首页引导 + 30 秒演示 7 步」与 MVP 验收硬指标。

脚本位置：`scripts/e2e.mjs`（唯一入口）；自动截图输出：`docs/screenshots/*.jpg`（`00_home.jpg` + `01~08_*.jpg`，共 9 张）。

## 1. 环境要求

| 项 | 说明 |
|---|---|
| 操作系统 | Windows 11（已验证）；理论上跨平台，但脚本按 Windows 路径/进程管理编写 |
| Python | 项目根 `.venv/Scripts/python.exe`（依赖见 `backend/requirements.txt`，需已安装） |
| Node.js | 18+（已验证 v22 / npm 10） |
| 浏览器 | 系统 **Microsoft Edge**（默认路径 `C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe` 或 `C:/Program Files/...`；可用环境变量 `MSEDGE_PATH` 覆盖），不下载浏览器、不抢焦点 |
| 前端依赖 | `frontend/node_modules` 已安装（含 devDependency `playwright-core`；如缺失执行 `cd frontend && npm i -D playwright-core --registry=https://registry.npmmirror.com`） |
| 前端构建 | `frontend/dist` 存在（缺失时脚本会自动执行 `npm run build`；`E2E_NO_BUILD=1` 可禁止自动构建） |
| 演示库 | `data/demo.duckdb`（不存在时先执行 `.venv\Scripts\python.exe scripts\gen_demo_data.py`） |
| 端口 | 默认 **8790**（运行前必须空闲；若被占用脚本会报错退出，请先执行 `stop.bat` 或关闭占用程序）；可用 `E2E_PORT` 指定其他端口 |

## 2. 运行方法

```bash
# 在项目根目录执行（默认 8790）
node scripts/e2e.mjs

# 若本机 8790 已被正在运行的服务占用（例如用户正在使用旧版服务），改用一个空闲端口：
E2E_PORT=8791 node scripts/e2e.mjs
```

脚本行为：

1. 检查 `E2E_PORT`（默认 8790）未被占用；必要时自动构建前端；记录 `data/demo.duckdb` SHA-256；
2. 在系统临时目录（`%TEMP%/ai_e2e_*`）创建全新 SQLite 元数据库，设置 `AI_META_DB` 后启动：

   ```text
   .venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port <E2E_PORT> --app-dir backend
   ```

   演示库只读复用 `data/demo.duckdb`（**不写 `data/app.db`、不修改 `data/demo.duckdb`**），不访问外网；
3. 轮询 `/api/healthz` 就绪并校验 `meta_db` 指向临时库；
4. 启动系统 Edge（headless），按步骤执行断言、输出 `[PASS]/[FAIL]` 日志并保存关键截图；
5. 无论成功失败都关闭浏览器、结束自己启动的服务进程树、校验目标端口无残留监听、清理临时元数据库目录（`E2E_KEEP_DATA=1` 可保留以便排查）；
6. 打印通过/失败汇总；退出码 **0 = 全部通过，1 = 存在失败**。失败时输出失败步骤、断言原因、页面截图到 `data/reports/e2e_fail_<timestamp>.png`（gitignore）。

### 可选环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `E2E_PORT` | `8790` | 服务端口（端口 8790 为项目硬约定；8790 已被占用时可用 `E2E_PORT=8791`，脚本内全部请求/等待均跟随该变量） |
| `E2E_KEEP_DATA` | 未设置 | `1` 时保留临时元数据库目录及日志（`server.out.log` / `server.err.log`） |
| `E2E_SKIP_SCREENSHOTS` | 未设置 | `1` 时不写 `docs/screenshots/*.jpg` |
| `E2E_NO_BUILD` | 未设置 | `1` 时缺少 `frontend/dist` 直接报错，不自动构建 |
| `MSEDGE_PATH` | 自动探测 | 指定 Edge 可执行文件路径 |

## 3. 覆盖范围（19 项检查）

| # | 步骤 | 验证内容 |
|---|---|---|
| 1 | 概览首页 | `/` 重定向 `#/home`；标题「概览」；可关闭 callout（localStorage 记住关闭）；6 张数据概况卡（业务表 6 张 / 271,671 行、生效口径 13 条，无记录项显示 `—` 不编造）；5 步「开始体验」引导（初始进度 `2 / 5`、已完成 ✓、未完成「去体验 →」、3 个示例问题按钮） |
| 2 | 数据源页 | 侧栏导航进入；内置演示库（政务合成数据）+ 已连接 + 6 张表且行数正确（`cases` 80,002 / `case_steps` 161,561 / `case_evals` 30,018 / `dim_item` 72 等）；侧栏保留政务合成数据声明；`GET /api/tables` total=6 |
| 3 | 数据体检 | 首次进入空状态「还没有体检记录」→ 点「开始体检」→ 25 规则、7 通过、18 问题、耗时 <30s；触发规则集合与 `data/demo_faults.json` 完全一致；严重级别 13/4/1；问题清单 18 条；证据默认折叠、点「查看证据」展开含 evidence_json 与修复建议；2 个 ECharts 概览图真实绘制；HTML/JSON 导出 200 且内容正确 |
| 4 | 口径中心 SQL 导入 | 「SQL 导入」弹窗 3 步引导；粘贴 SQL → `POST /api/metrics/import-sql` 生成草案（名称/主表/时间字段/公式/固定过滤正确）→ 编辑业务定义与单位 → 确认入库（`created` v1/active）→ 列表出现新口径 |
| 5 | AI 问数（`provider=none`） | 问「上个月各区县的办件量是多少？」→ 9 行数据表 + 柱状图；「依据」区默认全部收起，逐条展开「口径依据（口径卡片：办件量/m_case_volume/v1/生效中/别名/主表/时间字段/聚合公式/可用维度/固定过滤/负责人）」「生成 SQL」「校验结果（通过/非空：是/结果行数：9/固定过滤注入：是/filter_satisfied）」；柱/折/饼/表格切换时 **ECharts 实例 ID 不变**（平滑刷新复用实例）且结果表格始终可见；`GET /api/nlq/1` 可回看 |
| 6 | 问数图表规则 | 时间趋势问法默认折线图（12 行表格仍可见）；单值默认大数字指标卡（534 件，仅指标卡/仅表格）；双维度仅表格（90 行、提示「多个分组维度」、无图表切换、画布隐藏） |
| 7 | 概念解释 | 「办件质效和绩效考核有什么区别？」→ 阅读型解释文本、术语定义卡片、引用来源（术语 + 口径），无表格、无生成 SQL 折叠项、无校验结果折叠项、无 SQL 代码块、无图表 |
| 8 | 评测 41 条 | 反馈与评测页提示未配置模型（`provider=none`）；勾选「同时运行裸 LLM 基线」→ 一键运行评测：`total_cases=41`、`passed_cases=41`、`accuracy=1.0`、`by_behavior` ask 27/27 / clarify 4/4 / explain 10/10、`baseline_status="skipped"`、基线数字为 `null`、页面展示「未配置模型，基线跳过」与「未配置 LLM（provider=none），裸 LLM 基线跳过」、逐条 41 行全部通过 |
| 9 | 反馈闭环（点踩） | 「上个月各区县的业务办理量是多少？」初始为歧义反问 → 点「👎 有问题」选「口径不对」+ 说明 + 正确值 → `POST /api/feedback` 201（`open`） |
| 10 | 反馈闭环（沉淀 + 修正前 FAIL） | 「待修复」Tab 出现该反馈卡片 → 点「沉淀为回归用例」→ 弹窗修正期望（`m_case_volume` / `region` / `{"type":"last_month"}`）→ 生成 `fb_1` → 点「重跑回归」→ 修正前 **FAIL**（failure_reason 明确） |
| 11 | 口径修订 | 口径中心「办件量」行 → 编辑 → 别名增加「业务办理量」→ 保存生成 **v2**，列表显示 v2 |
| 12 | 回归通过 + 已修复 | 回到反馈与评测 → 该卡片「重跑回归」→ **PASS 1/1**（behavior/metric_id/dimensions/time_range/result 全通过）→ 标记已修复 + 说明 → 状态 `fixed`、`regression_case_id=fb_1`，卡片显示已修复/fb_1/处理说明 |
| 13 | 对拍 | ① QA 历史 `#1` vs 内联 CSV（9 行）→ **PASS**（结论条 PASS 通过 + 结论 PASS、行数差 0、键唯一、键差集 0、字段差 0、聚合一致），HTML/JSON 导出可用；② SQL vs 内联 CSV（9 vs 3）→ **FAIL**（行数差 +6、A\B 7、B\A 1、字段差 2 行 `cnt`、聚合「总计」不一致），HTML/JSON 导出可用；历史表点「查看结果」回看 PASS 任务 |
| 14 | 对拍页护栏 | 对拍页输入 `DROP TABLE cases` → 中文提示「只读 SQL 护栏…」且 `400 SQL_NOT_ALLOWED` |
| 15 | API 护栏 | 多语句、`CREATE TABLE`、`INSERT`、`--` 注释、`/* */` 注释全部 `400 SQL_NOT_ALLOWED`；`query_timeout_s=1` 时大查询约 1.04s 中止并返回 `400 SQL_TIMEOUT`；`max_rows=5` 时问数截断为 5 行并标记 `truncated`/`max_rows_applied` 与 warning；最后还原 15s / 1000 行 |
| 16 | 设置页往返 | 3 张 provider 卡片；默认 `provider=none`；点「本地 Ollama」卡片填 `qwen2.5:7b` 保存 → `base_url` 自动补全 `http://127.0.0.1:11434`、响应不含 `api_key` 明文；再点「不接模型」保存恢复 `none` |
| 17 | 口径版本 / 回滚 | 导入口径「专项超期办件月报」编辑生成 v2；详情抽屉版本历史 2 条；点 v1「回滚」→ 生成 v3（`change_note=回滚至 v1`），版本历史保留 3 条 |
| 18 | 概览示例问题 | 概览页「到 AI 问数问一个问题」的示例按钮点击 → 跳转 `#/nlq` 并自动带入提问（问句一致、返回 9 行答案、输入框带入示例问题）；完成后回概览，步骤 4 打勾、进度 `5 / 5` |
| 19 | 收尾检查 | 无未捕获 JS 异常、无非预期控制台错误、无意外 4xx/5xx API 响应；`data/demo.duckdb` 哈希前后一致；结束后目标端口无残留监听 |

> 说明：步骤 8 的 41 条评测会在 `qa_history` 写入 41 条评测问答记录，因此随后步骤 9 中「业务办理量」问句的 `qa_id` 为 47（首条演示问句仍为 `#1`，对拍步骤使用 `#1`），这是正常现象。

## 4. 截图与产物

- `docs/screenshots/00_home.jpg`（概览引导）与 `01_datasource.jpg` ~ `08_eval_41.jpg`：每次运行覆盖生成（JPEG，单张 <300 KB，1440×900 视口）；已入库供 README / DEMO 引用；
- `data/reports/e2e_fail_*.png`：仅失败时生成（gitignore，不入库）；
- 临时元数据库/服务日志：位于系统临时目录 `%TEMP%/ai_e2e_*`，运行结束自动删除；
- E2E 不写 `data/app.db`、`data/uploads/`、不改 `data/demo.duckdb`（脚本内校验 SHA-256）。

## 5. 实测记录（2026-12-30，B6 体验改版后）

从干净状态（`frontend/dist` 已重新构建、临时 `AI_META_DB`、`E2E_PORT=8791`，本机 8790 上的用户旧服务未触碰）连续运行两次，均通过：

```text
E2E 结果：19 项通过，0 项失败
端口 8791：已释放、无残留监听
```

两次运行摘要：

- 概览：6 张统计卡、5 步引导（初始 2 / 5，走完全部流程后 5 / 5）、3 个示例问题、callout 可关闭（localStorage）；
- 体检：25 规则 / 7 通过 / 18 问题（高 13 / 中 4 / 低 1），耗时 335 ms（第 1 次）/ 338 ms（第 2 次）；
- 评测：41 条 · 41/41 · accuracy=1.0 · baseline=skipped（`未配置 LLM（provider=none），裸 LLM 基线跳过`）；
- 反馈闭环：`open → fb_1（修正前 FAIL：期望问数答案 answer/ask_metric，实际 clarification/other）→ 口径 v2 → fb_1 PASS（1/1）→ fixed`；
- 对拍：`#1 PASS（9 vs 9）`、`#2 FAIL（9 vs 3，A\B 7、B\A 1，字段差 2 行，聚合差 1 项）`；
- 护栏：5 类非法 SQL 全部拦截；超时 1040 ms（第 1 次）/ 1037 ms（第 2 次）中止；`max_rows=5` 截断生效；
- 设置页：provider 卡片 `none → ollama（base_url 自动补全）→ none` 往返成功；
- 口径版本：v1 → v2 → 回滚 v3（保留 3 个版本）；
- 概览示例问题：点击后跳转 `#/nlq` 自动提问成功，回概览后 5 步全部完成；
- `data/demo.duckdb` 哈希前后一致（`b18e64b5…`）、`data/app.db` 未被写入、8791 已释放、8790 上的用户旧服务（PID 1956）未受影响。

截图体积（第 2 次运行）：`00_home.jpg` 92 KB、`01_datasource.jpg` 91 KB、`02_health_report.jpg` 95 KB、`03_metrics_import.jpg` 97 KB、`04_nlq_answer.jpg` 70 KB、`05_nlq_explain.jpg` 145 KB、`06_feedback_regression.jpg` 105 KB、`07_diff_result.jpg` 83 KB、`08_eval_41.jpg` 98 KB（均 <300 KB）。

## 6. 故障排查

| 现象 | 处理 |
|---|---|
| `端口 8790 已被占用` | 先运行 `stop.bat`；或改用 `E2E_PORT=8791 node scripts/e2e.mjs`（不要杀掉不相关的服务）；或 `netstat -ano \| findstr :8790` 查看占用进程 |
| `未找到 playwright-core` | `cd frontend && npm i -D playwright-core --registry=https://registry.npmmirror.com` |
| 找不到 Edge | 安装 Microsoft Edge，或设置 `MSEDGE_PATH` 指向 `msedge.exe` |
| `缺少 data/demo.duckdb` | 运行 `.venv\Scripts\python.exe scripts\gen_demo_data.py` |
| 缺少 `frontend/dist/index.html` | 在 `frontend` 目录运行 `npm run build`（或去掉 `E2E_NO_BUILD` 让脚本自动构建） |
| 某步失败 | 查看控制台 `[FAIL]` 的断言信息与 `data/reports/e2e_fail_*.png`；可用 `E2E_KEEP_DATA=1` 保留临时库和 uvicorn 日志排查 |
| 日期变化导致相对时间/新鲜度差异 | 重新生成演示库（`gen_demo_data.py --as-of YYYY-MM-DD`）并重新回填评测集期望值 |
