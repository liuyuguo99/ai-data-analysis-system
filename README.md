# AI 数据分析系统

> 工作名「AI 数据分析系统」（暂定英文名：**AI Data Analysis System**） · 当前版本 **v0.1.1**（视觉翻新 + 概览引导 + 问数页重构）
> 一句话定位：**会体检、问数带口径凭据、说错能改的本地开源数据分析系统** —— 用一套内置政务合成演示数据，把「数据体检 → 口径中心 → AI 问数 / 概念解释 → 反馈修复 → 对拍验收 → 可视化」这条用数闭环在一个本地应用里跑通，30 秒可演示。

- 默认**不接模型**（`provider=none`）：体检、口径中心、SQL 导入草案、规则问数、概念解释、对拍、反馈-回归评测、可视化全部由确定性代码完成，不依赖任何 LLM 即可跑通演示与评测；
- 可选接入 **OpenAI 兼容 API** 或 **本地 Ollama**：只用于意图解析为查询计划（QueryPlan）、SQL 草案命名/定义润色、摘要措辞改写；**LLM 不写 SQL、不算数、不改口径**；
- 演示数据全部为**政务政务服务合成数据**（虚构区县/部门/事项/办件/评价），不含任何真实单位名称、个人信息或真实业务数据；不连接真实数据库、不访问外网即可运行。

> **数据声明**：仓库与演示库中所有区县、部门、事项、办件、环节、评价记录均由 `scripts/gen_demo_data.py` 确定性程序生成（`seed=42`），不对应任何真实单位、个人或业务数据。项目红线：只用合成数据、对外数字只用实测值。
>
> **License**：[MIT License](LICENSE)（详见文末）。

---

## 目录

- [30 秒演示](#30-秒演示)
- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [架构与目录](#架构与目录)
- [实测验收数字](#实测验收数字)
- [配置说明](#配置说明)
- [数据声明与安全护栏](#数据声明与安全护栏)
- [迭代路线](#迭代路线)
- [文档索引](#文档索引)
- [English Abstract](#english-abstract)
- [License](#license)

---

## 30 秒演示

双击 `start.bat` → 浏览器自动打开 `http://127.0.0.1:8790`，先进入「概览」首页（5 步「开始体验」引导），再按下面 7 步走完用数闭环（详细脚本与预期数字见 [`docs/DEMO.md`](docs/DEMO.md)）。界面为浅色现代设计（左侧浅灰侧栏 + 白底主内容区，规范见 [`docs/DESIGN.md`](docs/DESIGN.md)）。以下截图均由真实 E2E（Playwright + 系统 Edge headless + 真实后端）在 `scripts/e2e.mjs` 中自动截取，保存在 `docs/screenshots/`。

![30 秒演示 GIF](docs/v0.1demo.gif)

> 30 秒演示 GIF（[`docs/v0.1demo.gif`](docs/v0.1demo.gif)，约 0.8 MB）：概览引导 → 数据体检 → 口径导入 → AI 问数 → 概念解释 → 反馈回归 → 对拍。下面是逐步截图与预期结果。

![概览首页](docs/screenshots/00_home.jpg)

| 步骤 | 操作 | 预期结果 | 截图 |
|---|---|---|---|
| 0 | 打开首页「概览」 | 6 张数据概况统计卡（无记录显示 `—`）、5 步「开始体验」引导（已完成 ✓ / 未完成「去体验 →」）、进度 `x / 5`、3 个示例问题按钮（点击跳转 AI 问数自动提问） | ![概览](docs/screenshots/00_home.jpg) |
| 1 | 点侧栏「数据源」 | 内置演示库（政务合成数据）+ 6 张业务表，行数正确（`cases` 80,002 / `case_steps` 161,561 / `case_evals` 30,018 / `dim_item` 72 / `dim_region` 8 / `dim_department` 10）；CSV 上传的「表名 / 编码 / 数据源名称」收在「高级选项」里 | ![数据源](docs/screenshots/01_datasource.jpg) |
| 2 | 打开「数据体检」→ 点右上「开始体检」 | 25 条默认规则执行，**7 条通过、18 个问题**（高 13 / 中 4 / 低 1），KPI 概览 + 按类型/严重级别分布图 + 问题卡片（严重级别/类型/状态 tag，证据与修复建议默认折叠、点「查看证据」展开）；HTML/JSON 导出可用；耗时约 0.3 秒 | ![数据体检](docs/screenshots/02_health_report.jpg) |
| 3 | 打开「口径中心」→「SQL 导入」→ 粘贴 SQL →「解析生成草案」→「编辑草案并确认入库」 | 3 步引导（① 粘贴/选择 SQL → ② 编辑草案（显示 warnings）→ ③ 确认入库）；确定性 SQL 解析抽出指标名/主表/时间字段/公式/固定过滤，草案可人工编辑后确认入库，口径列表出现新口径（v1、active） | ![SQL 导入口径](docs/screenshots/03_metrics_import.jpg) |
| 4 | 打开「AI 问数」（设置页保持 `provider=none`）→ 问「上个月各区县的办件量是多少？」 | 安静阅读流：一句话结论 + 主视觉（1 维默认柱状图，可切折线/饼/表格；时间趋势默认折线；单值大数字指标卡；2+ 维仅表格）+ 数据表始终可见；「依据」区默认全部收起（▸ 口径依据、▸ 生成 SQL、▸ 校验结果，展开可复核全部凭据）；底部「这个回答有帮助吗？👍 有帮助 / 👎 有问题」 | ![AI 问数](docs/screenshots/04_nlq_answer.jpg) |
| 5 | 问「办件质效和绩效考核有什么区别？」 | 阅读型概念解释：标题 + 解释正文 + 术语定义卡片 + 底部「引用来源」chips（术语 / 口径），**无 SQL、无表格、无图表、不执行查询** | ![概念解释](docs/screenshots/05_nlq_explain.jpg) |
| 6 | 对答不上来的问数点 👎「有问题」（选「口径不对」写说明）→ 在「反馈与评测」的「待修复」Tab 将反馈沉淀为回归用例 → 给口径加同义词保存新版本 → 重跑回归通过 → 反馈置「已修复」+ 说明 | 待修复列表出现反馈卡片；回归用例 `fb_1` 修正前 FAIL、加同义词后 v2 重跑 PASS；反馈状态 `open → fixed`；反馈与评测页用分段 Tab 组织「待修复 / 评测用例 / 评测历史」，评测结果大数字准确率 + 分行为通过率 + 基线 skipped 说明 + 逐条可展开；全流程在界面上完成 | ![反馈闭环](docs/screenshots/06_feedback_regression.jpg) |
| 7 | 打开「对拍」→ 用 QA 历史 vs 内联 CSV、SQL vs 内联 CSV 各跑一次对拍 | 顶部 PASS（绿）/ FAIL（红）结论条 + 摘要；分区展示行数对比、键唯一性、键差集、字段差异（按列 + 样本）、聚合对拍；HTML/JSON 导出可用；历史可回看 | ![对拍](docs/screenshots/07_diff_result.jpg) |

评测页（「回归评测」面板）还可一键运行 41 条回归评测集：规则模式 **41/41、accuracy = 1.0**，未配置模型时裸 LLM 基线明确展示 `skipped`（不编造基线数字）：

![评测 41 条](docs/screenshots/08_eval_41.jpg)

---

## 功能特性

### ① 数据体检（确定性规则引擎，库内聚合）

- **8 类规则**：空值率 `null_rate`、唯一性 `uniqueness`、枚举值域 `enum_domain`、数值范围/异常 `value_range`、时间新鲜度 `freshness`、行数波动 `row_volume`、跨表一致性 `cross_table_consistency`（孤儿行 / 主子表汇总）、对拍差异 `diff_consistency`（复用对拍引擎）。
- 内置 **25 条默认规则模板**（`data/seed_health_rules.json`），规则可增删改、设阈值、启停；检查全部下推 SQL 在 DuckDB 内聚合，不拉全量数据。
- 演示库预埋 **18 个**已知数据质量问题（重复主键、空值率超标、枚举漂移、负值/越界、办结早于受理、表停更、行数突降、外键孤儿、主子表汇总不一致），验收核对使用 `data/demo_faults.json`。
- 报告：概览统计 + 按类型/严重级别分布图（ECharts）+ 问题清单（证据 JSON、样本、修复建议）+ 问题状态标记（待处理/忽略/已处理）+ **HTML/JSON 导出**。

### ② 口径中心（口径即代码，技术当 Owner）

- 口径实体：名称、同义词别名、业务定义、主表/强制关联、维度、固定过滤、时间字段、聚合公式、参考 SQL、单位、负责人、状态（draft / active / disabled）、版本号与版本说明。
- **版本与回滚**：每次更新生成新版本快照并保留完整历史；可查看版本字段差异；回滚生成新版本（不删除历史）；启停不递增版本。
- **SQL 脚本导入**：粘贴/上传 SQL（支持多语句）→ sqlglot（DuckDB 方言）确定性解析出主表、聚合公式、时间字段、固定过滤、已知维度 → 草案**不直接入库**，人工在编辑页修改名称/定义/别名/单位后确认入库；无法解析的语句明确提示、不瞎猜；配置 LLM 后仅润色名称/别名/定义，不改公式/SQL/过滤。
- 内置 **13 条种子口径**（`data/seed_metrics.json`）+ **12 条术语表**，含口径陷阱（时间字段归属、排除已撤销、评价口径强制关联等）。

### ③ AI 问数（规则模式无模型可用，可选 LLM 增强）

- 链路：`自然语言 → 查询计划 QueryPlan（规则或 LLM）→ 计划校验 → 歧义检测/反问 → 确定性 SQL 编译器 → 只读护栏执行 → 校验 → 答案组装`。
- **答案必须带凭据（100%）**：数字摘要（数字只来自执行结果）+ 结果表格 + 建议图表 + **口径卡片**（定义/版本/负责人/固定过滤/维度）+ **生成 SQL** + **校验结果**（非空、行数、固定过滤已注入、耗时、是否截断）。
- **歧义反问不猜**：同时命中多个口径（如「上个月办了多少件」）、复合概念取数（「今年办件质效怎么样」）或超出演示库范围时返回澄清追问与候选口径，不执行 SQL。
- **LLM 只输出 QueryPlan 语义字段**（意图、口径、维度、筛选、时间范围），不允许输出 SQL；LLM 失败或输出不合法自动回退规则模式。
- 历史问答可回看完整答案与反馈状态。

### ④ 概念解释

- 基于术语表 + 口径卡片检索回答「A 和 B 有什么区别」「什么是网办率」等问题，引用术语与口径定义及版本号，**不执行 SQL、不返回数字结果**。

### ⑤ 对拍（校验层）

- 两侧来源 5 种：`sql`（只读查询）、`table`（演示库/上传表）、`qa`（历史问数答案，可做基线对拍）、`dataset`（上传 CSV/XLSX）、`inline`（粘贴 CSV）。
- 判定：对齐键唯一性检查（重复键直接 FAIL 并跳过字段/聚合对拍）、行数差、键差集（A\B 与 B\A）、同键逐字段差异（数值容差、NULL 相等、按列统计与样本）、按维度聚合对拍（sum/avg/min/max/count）。
- 输出 PASS/FAIL 结论、中文摘要、**HTML/JSON 报告导出**、历史任务回看。

### ⑥ 反馈与回归评测闭环

- 每个问数答案可 👍 / 👎，点踩需选错误类型（数字不对/口径不对/理解错问题/答非所问/其他）并可填写说明与正确值 → 进入「待修复」。
- 反馈可**沉淀为回归评测用例**（`fb_<反馈ID>`，界面可修正期望口径/维度/时间范围等，确保回归用例描述的是修正后的正确期望）。
- 修复口径（改别名/定义/过滤/SQL，自动生成新版本）后可在反馈行一键**重跑回归**，修正前后结果对比清晰；处理完成可标记「已修复」并填写处理说明，或「驳回」并说明理由。
- 内置 **41 条评测集**（`data/eval_set.json`：问数 27 / 歧义反问 4 / 概念解释 10），`POST /api/eval/run` 或页面「一键运行评测」输出准确率、分行为通过率、逐条 checks 与失败原因。
- **裸 LLM 写 SQL 基线**：仅配置了模型且勾选基线时运行（同一用例集、模型直接写 SQL 经只读护栏执行）；`provider=none` 时 `baseline_status="skipped"`、基线数字为 `null`，并明确说明「未配置 LLM（provider=none），裸 LLM 基线跳过」。
- 命令行评测脚本 `scripts/eval_nlq.py`（`--mode rule|auto|llm`、`--baseline`、`--out`）。

### ⑦ 可视化

- 问数结果自动选图：0 维 1 指标 → **指标卡**（大数字 + 单位/口径名）；1 维 1 指标 → **柱状 / 折线 / 饼图** 可切换；时间粒度 → 默认**折线**；2+ 维 → **表格**；
- **结果表格始终可见**；ECharts 复用同一实例刷新（不反复销毁重建，避免闪烁/白屏），窗口 resize 自适应；
- 体检报告概览图（按规则类型分布柱图 + 严重级别分布环形图）。
- 明确**不做**：拖拽式看板、自定义仪表盘、复杂交互式可视化。

### ⑧ 界面与体验

- **浅色现代设计系统**：浅灰侧栏（线性图标导航 + 选中态浅灰圆角）、白底主内容区居中、克制边框与留白、柔和标签色、Element Plus 统一变量覆盖；规范见 [`docs/DESIGN.md`](docs/DESIGN.md)。
- **概览首页与 5 步「开始体验」**：统计条（表/行数/体检问题/生效口径/累计问答/最近评测准确率/对拍任务，全部来自真实 API，无记录显示 `—`）+ 步骤清单（已完成 ✓ / 未完成「去体验 →」，示例问题一键跳转问数）+ 可关闭首次使用 callout。
- **体验引导与术语提示**：每页统一「页面标题 + 一句话专业说明」、空状态给出下一步按钮；`?` 轻提示解释口径 / 背景口径 / 维度 / 过滤 / 证据 / 对拍 / 基线 / 回归评测集 / 口径依据等术语（保持专业术语，用清晰克制的语言解释概念）。
- **AI 问数页安静阅读流**：窄阅读列 `max-width: 900px`，历史记录收进右侧抽屉；顶部大输入框 + 示例问题 chips；答案先给一句话结论与主视觉，再给始终可见的数据表；「依据」区（口径依据 / 生成 SQL / 校验结果）默认全部收起、按需展开；底部低调反馈行。
- 其余 6 页（数据源 / 数据体检 / 口径中心 / 对拍 / 反馈与评测 / 设置）在保留全部功能、字段与接口调用的前提下完成视觉与版式翻新。

---

## 快速开始

### 环境要求

- Windows 10/11（`start.bat` / `stop.bat` 面向 Windows，默认使用 PowerShell 与系统 Edge；其他系统请用「手动启动」）；已在 Windows 11 + Python 3.12 + Node.js v22 / npm 10 验证；
- Python 3.12（虚拟环境位于项目根 `.venv/`）；
- Node.js 18+（构建前端需要；仅运行已构建产物不需要 Node）。

### 首次准备（在项目根目录执行）

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd frontend && npm install && cd ..
```

> 若 `data/demo.duckdb` 不存在（生成物不入库），执行 `.venv\Scripts\python.exe scripts\gen_demo_data.py` 重新生成演示库与故障清单（`start.bat` 也会自动检测并生成）。
> 前端构建产物 `frontend/dist` 不入库：`start.bat` 在发现 `dist` 缺失或源码更新时会自动执行 `npm run build`。

### 一键启动（Windows）

双击项目根目录的 **`start.bat`**（或命令行运行 `start.bat`）：

1. 检测端口 8790：若服务已在运行则直接打开浏览器（避免双开）；若被其他程序占用则中文提示退出；
2. 检查 `.venv`、依赖、演示库，缺失时自动生成演示库；
3. 检查 `frontend/dist`，缺失或前端源码比构建产物新时自动 `npm run build`；
4. 后台启动 uvicorn（`127.0.0.1:8790`，`--app-dir backend`），等待 `/api/healthz` 就绪；
5. 写入 PID 文件 `data/app.pid`，输出访问地址并自动打开浏览器 `http://127.0.0.1:8790`。

停止服务：双击 **`stop.bat`**（按 `data/app.pid` + 端口 8790 查找占用进程，仅结束命令行匹配 `uvicorn` / `app.main` 的本系统进程，等待端口释放；无进程时友好提示）。日志位于 `data/reports/server.*.log`。

> 自动化/无桌面环境可在 `start.bat` 后加 `--no-browser`（或设置环境变量 `AI_NO_BROWSER=1`）跳过自动打开浏览器。

### 手动启动

```bash
# 1) 生成演示库（首次，可重复执行，幂等覆盖）
.venv/Scripts/python.exe scripts/gen_demo_data.py

# 2) 构建前端（可选；dist 存在时由后端单进程托管）
cd frontend && npm run build && cd ..

# 3) 启动后端（默认 http://127.0.0.1:8790）
.venv/Scripts/python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8790 --app-dir backend
```

前端开发模式（可选）：`cd frontend && npm run dev`（`http://127.0.0.1:5173`，`/api` 代理到 8790）。

### 测试与校验

```bash
# 后端全量 pytest（使用 tmp_path 隔离元数据库，不写 data/app.db）
cd backend && ../.venv/Scripts/python.exe -m pytest -o addopts=""

# 前端类型检查与构建
cd frontend && npx vue-tsc --noEmit && npm run build

# 真实后端 E2E（Playwright + 系统 Edge headless，自动起停服务）
node scripts/e2e.mjs

# 若默认端口 8790 已被占用，可指定其他端口（如 8791）
E2E_PORT=8791 node scripts/e2e.mjs
```

- E2E 使用系统临时目录中的全新 SQLite 元数据库（`AI_META_DB`）+ 现有 `data/demo.duckdb`（只读），不污染 `data/app.db`、不修改演示库；运行前请确认目标端口未被占用；结束后自动停止服务并校验端口释放。
- 关键步骤截图覆盖保存到 `docs/screenshots/*.jpg`（`00_home.jpg` + `01~08`）；失败时退出码非 0 并保存失败截图到 `data/reports/e2e_fail_*.png`（gitignore）。
- 详细说明见 [`docs/E2E.md`](docs/E2E.md)。

### 命令行评测脚本

```bash
.venv/Scripts/python.exe scripts/eval_nlq.py --mode rule --baseline --out data/reports/eval_result.json
```

---

## 架构与目录

```mermaid
flowchart LR
  subgraph UI["前端 Vue3 + TS + Element Plus + ECharts（hash 路由 8 页，浅色现代设计）"]
    V0["概览 / 开始体验"] --> V1["数据源"] --> V2["数据体检"] --> V3["口径中心"] --> V4["AI 问数"] --> V6["反馈与评测"] --> V5["对拍"]
    V7["设置"]
  end

  subgraph API["FastAPI /api（127.0.0.1:8790）"]
    R1["datasource/health"] --> E1["体检规则引擎<br/>8 类规则 · 库内聚合"]
    R2["metrics"] --> M1["口径 CRUD/版本/回滚<br/>sqlglot SQL 导入草案"]
    R3["nlq"] --> P1["意图解析 QueryPlan<br/>规则模式 / 可选 LLM"] --> P2["计划校验 · 歧义反问"] --> C1["确定性 SQL 编译器"] --> X1["只读护栏执行器<br/>单条 SELECT · 超时 · 限行"]
    R4["diff"] --> D1["对拍引擎<br/>5 类来源 · 7 类判定"]
    R5["feedback/eval"] --> F1["反馈待修复 → 回归用例"] --> EV["评测引擎<br/>41 条种子 + 反馈沉淀"]
    EV --> P1
    R6["settings"] --> LLM["LLM Provider<br/>none / openai_compatible / ollama"]
  end

  UI -->|JSON /api| API
  C1 --> X1
  E1 --> DB[("DuckDB 演示库<br/>data/demo.duckdb · 只读")]
  X1 --> DB
  D1 --> DB
  M1 --> META[("SQLite 元数据<br/>data/app.db")]
  F1 --> META
  EV --> META
  E1 --> META
```

```text
├── start.bat / stop.bat          # Windows 一键启停（端口 8790 硬约定）
├── backend/
│   ├── app/
│   │   ├── main.py config.py storage.py
│   │   ├── api/                  # 路由：system/datasource/health/metrics/nlq/diff/feedback/settings
│   │   ├── datasource/           # CSV 上传、字段画像、表清单
│   │   ├── health/               # 8 类体检规则引擎、报告与导出
│   │   ├── metrics/              # 口径 CRUD/版本/回滚、SQL 导入解析与 LLM 润色
│   │   ├── nlq/                  # 规则/LLM 意图解析、计划校验、编译器、只读护栏、概念解释
│   │   ├── diff/                 # 对拍引擎（5 来源/7 判定）与数据集/导出
│   │   ├── feedback/             # 反馈闭环、回归用例、评测引擎与裸 LLM 基线
│   │   └── llm/                  # Provider 抽象（OpenAI 兼容 / Ollama）与 prompts
│   └── tests/                    # pytest 全量 135 项
├── frontend/
│   └── src/
│       ├── views/                # 8 个页面：Home(概览)/Datasource/Health/Metrics/Nlq/Diff/Feedback/Settings
│       ├── components/           # AppIcon / HelpTip / PageHeader / EmptyState / Disclosure
│       ├── styles/main.css       # 设计 tokens、全局样式与 Element Plus 覆盖
│       ├── lib/                  # api.ts（统一请求/错误）、echarts.ts、glossary.ts（术语帮助）
│       └── router/               # hash 路由（/ → /home，问数页窄阅读列）
├── scripts/
│   ├── gen_demo_data.py          # 确定性政务合成演示库生成器 + 规则自检
│   ├── eval_nlq.py               # 命令行评测脚本（rule/auto/llm + baseline）
│   └── e2e.mjs                   # 真实后端 E2E（Playwright + 系统 Edge headless，19 项断言）
├── data/
│   ├── demo_dictionary.md        # 数据字典与统计口径
│   ├── demo_faults.json          # 18 个预埋问题验收清单（不在界面展示）
│   ├── seed_metrics.json         # 13 条种子口径 + 12 条术语
│   ├── seed_health_rules.json    # 25 条默认体检规则
│   ├── eval_set.json             # 41 条评测集（含实测回填期望答案/参考 SQL）
│   └── demo.duckdb app.db uploads/ reports/  # 生成物（gitignore）
├── docs/
│   ├── CONTRACT.md               # 前后端接口与数据契约（v1.1）
│   ├── DESIGN.md                 # 设计系统规范（tokens / 布局 / 组件 / 页面结构）
│   ├── DEMO.md / E2E.md          # 30 秒演示脚本 & GIF 录制建议 / E2E 说明
│   └── screenshots/              # E2E 自动截图（README / DEMO 引用）
└── README.md
```

---

## 实测验收数字

以下数字全部来自本项目真实运行结果（`pytest`、`scripts/e2e.mjs`、`scripts/eval_nlq.py`），测试日期 2026-12-30，演示库 `as_of_date=2026-12-30`、`seed=42`。

| 验收项（MVP §8） | 标准 | 实测值 | 证据 / 命令 |
|---|---|---|---|
| 主链路 | 30 秒演示 7 步全部可复现，本地一键启动 | **通过**：`start.bat` 自动构建→后台启动→`/api/healthz` ok→页面 200→`stop.bat` 端口释放；概览首页（`#/home`）5 步「开始体验」引导 + 7 步演示均可复现；E2E 19 项断言覆盖验收项 | `docs/E2E.md`、`docs/screenshots/` |
| 数据体检 | 植入 15~20 个问题：检出率 ≥90%、误报 ≤5%；8 类可用；带证据；总耗时 <30s | **18/18 检出（100%）**；7 条通过规则 **0 误报（0%）**；8 类规则全部实现（默认 25 条规则覆盖 7 类，`diff_consistency` 复用对拍引擎并由测试验收）；**耗时 284~298 ms**（E2E 多次实测，< 30s）；触发规则集合与 `demo_faults.json` 完全一致 | E2E 步骤 2；`backend/tests/test_b1_*.py` |
| 问数准确率 | 30~50 条评测集，语义层 ≥85%；记录基线对比数字 | **41/41 = 100%**（ask 27/27、clarify 4/4、explain 10/10）；`provider=none` 时裸 LLM 基线 **skipped**（`baseline_note="未配置 LLM（provider=none），裸 LLM 基线跳过"`，基线数字为 `null`，不编造）；配置模型后同一用例集运行裸 LLM 写 SQL 基线（Mock Provider 单测覆盖） | E2E 步骤 6a；`POST /api/eval/run`；`scripts/eval_nlq.py --mode rule --baseline` |
| 概念解释 | 10 条概念题答对 ≥8，且引用口径定义 | **10/10**（评测 `explain` 行为 10/10，引用术语与口径）；E2E 实测「办件质效和绩效考核有什么区别？」无 SQL/无表格并引用定义 | 评测 41 条分行为；E2E 步骤 5 |
| 凭据 | 每条问数答案 100% 带口径卡片 + 生成 SQL + 校验结果 | **100%**：27 条 ask 评测全部通过凭据/结果核对；问数页「依据」区默认收起，展开后口径卡片（定义/版本/固定过滤/维度/负责人）、生成 SQL 与校验结果齐全，E2E 逐项断言 | `backend/app/nlq/`、E2E 步骤 4 |
| 对拍 | 合成用例中行数差/键差集/字段差异/聚合差 100% 与预期一致 | **7 类合成验收用例全部通过**（一致 PASS / 行数差 / 键差集 A\B·B\A / 字段差异含容差与 NULL / 聚合差 / 重复键 FAIL / HTML·JSON 导出）；E2E 实测 QA 历史 vs CSV PASS、SQL vs CSV FAIL（9 vs 3，A\B 7、B\A 1、字段差 2、聚合差 1） | `backend/tests/test_b4_diff.py`（13 项）；E2E 步骤 7 |
| 反馈闭环 | 点踩→待修复→口径修订→回归通过 全流程可演示、可复现 | **通过**：E2E 实测「业务办理量」答不上来 → 👎口径不对 → 待修复 → 沉淀 `fb_1` → 修正前重跑 **FAIL** → 给办件量加同义词生成 **v2** → 重跑 **PASS（1/1）** → 反馈置「已修复」+ 说明 | E2E 步骤 6b；`docs/screenshots/06_feedback_regression.jpg` |
| 安全护栏 | 非 SELECT / 多语句 / DDL 100% 拦截；超时 / 行数上限生效 | **是**：E2E 实测 5 类非法 SQL（DROP / 多语句 / CREATE / INSERT / 注释）全部 `400 SQL_NOT_ALLOWED`；`query_timeout_s=1` 时超时查询约 **1.04 s** 中止返回 `400 SQL_TIMEOUT`；`max_rows=5` 时结果截断为 5 行并标记 `truncated` / `max_rows_applied`；pytest 覆盖护栏与行数上限 | E2E 步骤 8；`backend/tests/test_b3_nlq.py`、`test_b4_diff.py` |
| 质量 | 后端 pytest 全绿；前端 build 通过；真实后端 E2E 通过 | **pytest 135 passed**（1 条 Starlette/httpx 弃用 warning）；`vue-tsc --noEmit` 0 报错、`npm run build` 成功；**E2E 19/19 通过，连续两次干净运行均通过**（真实 FastAPI + DuckDB + 系统 Edge headless，无 mock；`E2E_PORT=8791` 实测，未触碰 8790） | `cd backend && ../.venv/Scripts/python.exe -m pytest -o addopts=""`；`E2E_PORT=8791 node scripts/e2e.mjs` |
| 文档 | 中文 README + 英文摘要、GIF 演示脚本可执行、演示数据与评测集入库 | 中文 README + English Abstract；`docs/DEMO.md`；`docs/DESIGN.md`（设计 tokens 与页面规范）；`docs/screenshots/` 9 张实测截图（`00_home.jpg` + `01~08_*.jpg`）；`data/eval_set.json` 等种子数据入库 | 本文件、`docs/DEMO.md`、`docs/DESIGN.md` |

> 说明：E2E 中体检耗时（284~298 ms）等数值为真实服务多次运行观测区间；未配置 LLM 时未运行、也未编造任何裸 LLM 基线数字。

---

## 配置说明

配置通过「设置」页（`GET/PUT /api/settings`）写入本地 SQLite `app_settings`，也可用环境变量调整运行目录/端口：

### LLM 配置

| 字段 | 取值 | 说明 |
|---|---|---|
| `provider` | `none`（默认）\| `openai_compatible` \| `ollama` | `none` 时所有功能由确定性规则兜底，不调用任何模型 |
| `base_url` | 字符串 | OpenAI 兼容：API 根地址（如 `https://api.example.com/v1`）；Ollama：默认 `http://127.0.0.1:11434`（留空保存时自动填充） |
| `api_key` | 字符串（只写） | 仅 `openai_compatible` 使用；响应只返回 `api_key_set` 与掩码，**明文永不出现在接口响应**；留空保持，填写覆盖，`""` 清空 |
| `model` | 字符串 | 模型名（如 `demo-model` / `qwen2.5:7b`） |
| `timeout_s` | 1~300，默认 30 | 单次 LLM 请求超时秒数 |

- `openai_compatible` 需同时填写 `base_url` 与 `model`；`ollama` 需填写 `model`；不满足返回 `422 INVALID_SETTINGS`。
- **允许**的 LLM 用途：NLQ 意图解析为 QueryPlan（不得含 SQL）、SQL 导入草案命名/别名/定义润色、问数摘要措辞改写（数字必须与执行结果一致）；**禁止** LLM 写/执行 SQL、计算或改写数字、直接改口径或自动入库、发送全量业务数据。云端调用只发送问题、口径/术语表、表结构摘要与受限样本。

### 查询护栏

| 字段 | 默认 | 说明 |
|---|---|---|
| `guardrails.query_timeout_s` | 15（1~120） | 只读 SQL 执行超时秒数；超时返回 `400 SQL_TIMEOUT`，问数路径记录校验失败 |
| `guardrails.max_rows` | 1000（1~100000） | 问数结果最大返回行数；超出截断并标记 `truncated` / `max_rows_applied` 与 warning |

只读 SQL 护栏对所有查询生效：仅允许单条 `SELECT` / `WITH ... SELECT`；禁止多语句、注释绕过与 DDL/DML/管理语句；DuckDB 只读连接执行；对拍 SQL 单侧最多 200,000 行。

### 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `AI_PORT` | `8790` | 后端端口（端口 8790 为硬约定） |
| `AI_HOST` | `127.0.0.1` | 监听地址 |
| `AI_DATA_DIR` | `data/` | 数据目录（种子/评测集/上传/报告） |
| `AI_META_DB` | `data/app.db` | SQLite 元数据库路径（E2E / 测试用临时库） |
| `AI_DEMO_DB` | `data/demo.duckdb` | 演示库 DuckDB 路径（只读） |

---

## 数据声明与安全护栏

- **演示数据全部为政务政务服务合成数据**：区县（云川市 6 区 2 县）、部门（10 个虚构科室）、事项（72 项）、办件（80,002 行）、办理环节（161,561 行）、评价（30,018 行）均为程序确定性虚构生成，不含任何真实单位名称、个人姓名、证件号、手机号或真实业务数据；演示库只落本地 DuckDB，不连接真实数据库，不访问外网即可运行。
- 数据字典与枚举口径见 [`data/demo_dictionary.md`](data/demo_dictionary.md)；预埋问题清单见 `data/demo_faults.json`（仅验收核对，不在演示界面展示）。
- 只读执行：问数 / 对拍 / 体检 SQL 均经 sqlglot AST 只读校验（单条 SELECT/WITH、禁注释、禁 DDL/DML）、超时与行数上限；维度关联 LEFT JOIN、口径强制关联 INNER JOIN。
- 不自动修改业务数据、不自动改口径、不自动把草案入库；口径发布需人工确认；每次修改留版本快照。

---

## 迭代路线

| 阶段 | 目标 |
|---|---|
| **v0.1.1（当前）** | 浅色设计系统与页面翻新；新增「概览」首页（数据概况 + 5 步「开始体验」引导 + 示例问题直达）；术语「?」轻提示（保持专业术语）；AI 问数页安静阅读流重构（结论 → 主视觉 → 数据表 → 默认折叠的依据 → 反馈行）；接口 / 数据契约与后端语义不变 |
| v0.1 MVP | 内置政务合成演示库 → 体检 8 类规则 → 口径中心（手动 + SQL 导入草案 + 人工确认 + 版本/回滚）→ AI 问数规则模式 + 可选 LLM + 概念解释 → 对拍 → 反馈-回归闭环 → 表格/图表可视化 → 一键启停 + E2E + 文档 |
| **v0.2** | MySQL 只读连接；AI 体检规则候选生成（人工确认后执行）+ 时序基线/分布偏移 + 排查 Agent（限步数只读探针）；多轮问答；Excel 导入；反馈工作流完善；导出增强 |
| **v0.3** | 更多数据源；MCP / Claude 技能入口；英文 README；界面美化；社区发布 |
| 持续迭代 | 按真实使用与反馈滚动迭代 |

---

## 文档索引

| 文档 | 内容 |
|---|---|
| [`docs/DESIGN.md`](docs/DESIGN.md) | 设计系统规范：设计 tokens、字体/布局、基础组件、Element Plus 覆盖、8 个页面结构规范与文案原则 |
| [`docs/DEMO.md`](docs/DEMO.md) | 30 秒演示脚本逐步骤（含概览首页引导、预期结果 + 截图位置）与 GIF 录制建议 |
| [`docs/E2E.md`](docs/E2E.md) | 真实 E2E 运行方法（含 `E2E_PORT`）、环境要求、19 项覆盖范围与故障排查 |
| [`docs/CONTRACT.md`](docs/CONTRACT.md) | 前后端接口与数据契约 v1.1（唯一契约，含变更记录） |
| [`data/demo_dictionary.md`](data/demo_dictionary.md) | 演示库表结构与统计口径说明 |

---

## English Abstract

**AI Data Analysis System** (working title) is a local-first, open-source data analysis workbench for Windows that closes the loop from **data quality checks → governed metric definitions → natural-language querying → feedback-driven regression → reconciliation → visualization**, demonstrated end-to-end with deterministic synthetic government-service data.

**Highlights**

- **Works without an LLM**: `provider=none` runs everything deterministically — 8 rule types over DuckDB (25 default rules, 18/18 planted issues detected, 0 false positives, ~0.3 s), SQL-to-metric draft extraction via sqlglot, rule-based query planning, deterministic SQL compilation, concept explanation and a 41-case evaluation suite (41/41 = 100% in rule mode; the raw-LLM baseline is explicitly `skipped` when no model is configured).
- **Credentials on every answer**: table + suggested chart + metric card (definition/version/owner) + generated SQL + validation result; ambiguous questions trigger clarification instead of guessing.
- **LLM never writes SQL or computes numbers**: when configured (OpenAI-compatible API or local Ollama), the model only maps intent to a validated QueryPlan or polishes wording; failures fall back to rules.
- **Feedback loop you can demo in 30 seconds**: thumbs-down → to-fix list → regression case (expected semantics editable) → edit metric (new version) → one-click regression rerun → mark fixed with resolution note.
- **Reconciliation (diff) engine**: 5 source types (SQL/table/QA history/dataset upload/inline CSV), key uniqueness check, key set diff, field diff with tolerance, aggregation diff, PASS/FAIL HTML/JSON reports.
- **Read-only guardrails**: single SELECT/WITH only, no comments/DDL/DML, configurable timeout and row limits — verified in pytest and real E2E.
- **Modern light UI**: light sidebar shell, overview home with a 5-step onboarding guide driven by real API state, quiet reading flow for NLQ (conclusion → visual → always-visible table → collapsed evidence → feedback row), professional term tooltips, and a consistent design token system documented in `docs/DESIGN.md`.
- **Verified quality**: 135 backend tests passing, frontend type-check/build passing, 19/19 Playwright E2E checks passing twice consecutively against a real FastAPI + DuckDB backend with system Edge (headless).
- **Synthetic data only**: all demo regions, departments, items, cases, steps and evaluations are procedurally generated; no real organizational or personal data is included.

**Quick Start (Windows)**

```bat
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r backend\requirements.txt
cd frontend && npm install && cd ..
start.bat
```

`start.bat` builds `frontend/dist` when missing/stale, starts the FastAPI backend on `127.0.0.1:8790`, waits for `/api/healthz`, stores `data/app.pid`, and opens the browser. Double-click `stop.bat` to stop the service and free port 8790. See [`docs/DEMO.md`](docs/DEMO.md) for the 30-second walkthrough and [`docs/E2E.md`](docs/E2E.md) for the E2E test.

---

## License

本项目采用 **MIT License** 开源，全文见 [`LICENSE`](LICENSE)。

- 可自由使用、复制、修改、合并、发布、分发、再许可和/或销售本软件的副本（包括商业用途）；
- 唯一条件是保留版权声明与许可声明；
- 软件按「现状」提供，不附带任何明示或暗示的担保。
