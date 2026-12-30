# 政务政务服务合成演示库 · 数据字典（v1.0）

> **合成数据声明**：本演示库 `data/demo.duckdb` 的**全部数据均为程序合成的虚构数据**。区县（云川市及下辖区县）、部门、事项、办件编号、工号、办件与评价记录均由 `scripts/gen_demo_data.py` 随机生成，**不包含任何真实单位名称、真实部门全称、个人姓名、身份证号、手机号、地址或真实业务数据**。数据质量问题的**类型**参考了真实数据库常见问题（重复键、空值、枚举漂移、越界、停更、行数波动、跨表不一致等），但具体记录全部虚构，仅用于本地演示与验收。
>
> 机器可读结构以 `docs/CONTRACT.md` 为准；本文档解释业务含义与统计口径注意事项。重新生成见文末。

---

## 1. 生成规则概览

| 项 | 说明 |
|---|---|
| 生成脚本 | `scripts/gen_demo_data.py`（确定性，固定随机种子，重复运行幂等覆盖 `data/demo.duckdb`） |
| 默认参数 | `--as-of` 默认当天（本次交付以 `2026-12-30` 生成）、`--seed 42`、`--out data/demo.duckdb` |
| 时间范围 | as-of 所在月往前 24 个**完整自然月** + 当月 1 日至 as-of **前一天**。例：as-of=2026-12-30 → `2024-12-01 00:00:00` ~ `2026-12-29 23:59:59` |
| 元数据表 | `demo_meta(key, value)` 记录 `as_of_date`、`seed`、`generated_at`、`data_start_date`、`data_end_date`、`schema_version`、`generator_version`、`disclaimer` |
| 存储 | DuckDB 单文件 `data/demo.duckdb`（schema `main`）；不接真实数据库，不连本机 MySQL 3306 |
| 行数（as-of=2026-12-30, seed=42 实测） | `dim_region` 8 / `dim_department` 10 / `dim_item` 72 / `cases` 80,002 / `case_steps` 161,561 / `case_evals` 30,018（合计约 27.2 万行） |
| 已知问题 | 预埋 18 个已知数据质量问题，清单见 `data/demo_faults.json`（不在演示界面展示），覆盖体检规则类型 1~7（对拍差异类型由 B4 用合成用例验收） |

**为什么 `cases.case_id` 和 `case_steps(case_id, step_no)` 没有数据库主键约束？**
为了能植入重复键故障，演示库对这两处只定义**逻辑主键**、不建 DuckDB 主键约束；`step_id`、`eval_id` 及三张维表主键正常唯一。业务取数时请先体检，或在明确口径下使用（口径 SQL 按行计数，与体检结果一致）。

---

## 2. 表结构

### 2.1 `dim_region` — 区县维度（8 行）

| 字段 | 类型 | 业务含义 | 说明 |
|---|---|---|---|
| `region_code` | VARCHAR | 区县代码（逻辑主键） | 6 个市辖区 `QC01`~`QC06` + 2 个县 `XQ01`~`XQ02`，均为虚构 |
| `region_name` | VARCHAR | 区县名称 | 虚构：云河区、青禾区、星澜区、栖溪区、望川区、松泉区、青岚县、云岭县 |
| `city_name` | VARCHAR | 所属市名称 | 统一虚构为「云川市」 |
| `region_type` | VARCHAR | 区县类型 | 登记值域：`市辖区`、`县` |

### 2.2 `dim_department` — 部门维度（10 行）

| 字段 | 类型 | 业务含义 | 说明 |
|---|---|---|---|
| `dept_code` | VARCHAR | 部门代码（主键） | `BM01`~`BM10` |
| `dept_name` | VARCHAR | 部门（科室）名称 | 虚构的通用科室名：市场准入科、项目服务科、社会事务科、规划建设科、交通城管科、农林水利科、文教卫生科、公共资源交易科、应急管理科、综合审批科 |
| `dept_group` | VARCHAR | 部门分组 | 审批服务一组 / 审批服务二组 / 交易服务组 / 综合服务组 |

### 2.3 `dim_item` — 政务服务事项维度（72 行）

| 字段 | 类型 | 业务含义 | 说明 |
|---|---|---|---|
| `item_code` | VARCHAR | 事项编码（主键） | `SX0001`~`SX0072` |
| `item_name` | VARCHAR | 事项名称 | 通用政务服务事项名（如「个体工商户设立登记」），不指向任何真实地区或单位 |
| `item_type` | VARCHAR | 事项类型 | 登记值域：`行政许可`、`公共服务`、`行政确认`、`其他行政权力` |
| `dept_code` | VARCHAR | 承办部门代码 | 关联 `dim_department.dept_code` |
| `legal_days` | INTEGER | 法定时限（天） | 5~60 天；≥ `promised_days` |
| `promised_days` | INTEGER | 承诺时限（天） | 1~15 天，部门对外承诺的办结时限 |
| `fee_standard` | DECIMAL(10,2) | 收费标准（元） | 多数事项为 0（免费），少数事项 10~100 元 |

### 2.4 `cases` — 办件主表（80,002 行，逻辑主键 `case_id`，未建约束）

| 字段 | 类型 | 业务含义 | 说明 / 登记值域 |
|---|---|---|---|
| `case_id` | VARCHAR | 办件编号 | 合成编号：`BJ` + 受理年月 `YYYYMM` + 当月 6 位流水，如 `BJ202512000001`；**预埋 12 条重复键故障** |
| `item_code` | VARCHAR | 事项编码 | 关联 `dim_item.item_code`（少数高频事项占比明显更高） |
| `dept_code` | VARCHAR | 承办部门代码 | 由事项决定，关联 `dim_department.dept_code` |
| `region_code` | VARCHAR | 所属区县代码 | 关联 `dim_region.region_code`；**预埋约 8% 空值故障（NULL）** |
| `apply_channel` | VARCHAR | 申请渠道 | 登记值域：`窗口`、`网上大厅`、`APP`、`自助终端`；**预埋未登记值「网上」20 行、「APP端」15 行** |
| `applicant_type` | VARCHAR | 申请人类型 | 登记值域：`自然人`、`法人` |
| `accept_time` | TIMESTAMP | 受理时间 | 业务时间起点，`YYYY-MM-DD HH:MM:SS`（本地时间，无时区）；**「办件量/受理量」按此字段归属统计周期** |
| `finish_time` | TIMESTAMP | 办结时间 | 仅 `case_status='已办结'` 时非空，等于受理时间 + `actual_days` 天；**「办结量」按此字段归属统计周期**；**预埋 6 行早于 `accept_time` 的时间逻辑异常** |
| `case_status` | VARCHAR | 办件状态 | 登记值域：`已办结`、`办理中`、`已退回`、`已撤销`；**预埋未登记值「已完成」14 行** |
| `actual_days` | INTEGER | 实际办结天数 | 仅已办结非空；正常取值范围 1~30；**预埋 10 行异常大值（5 行 999、5 行 `promise_days*4+1`）** |
| `promise_days` | INTEGER | 承诺办结天数 | 生成时复制自 `dim_item.promised_days`；**预埋 4 行 0/负值（选在办理中办件）** |
| `is_overdue` | VARCHAR | 是否超期 | 仅已办结非空：`是` = `actual_days > promise_days`，`否` = 按期办结；未办结为 NULL |
| `fee_amount` | DECIMAL(10,2) | 收费金额（元） | 多数为 0；**预埋 7 行负值** |
| `handler_id` | VARCHAR | 经办人工号 | 合成工号 `GW0001`~`GW0120`，不指向真实人员 |

### 2.5 `case_steps` — 办理环节表（161,561 行，主键 `step_id`，逻辑组合键 `(case_id, step_no)` 未建约束）

| 字段 | 类型 | 业务含义 | 说明 / 登记值域 |
|---|---|---|---|
| `step_id` | VARCHAR | 环节流水号（主键） | `BZ` + 7 位流水 |
| `case_id` | VARCHAR | 所属办件编号 | 关联 `cases.case_id`；**预埋 25 行孤儿记录（`ORPHAN-STEP-0001`~`0025` 不在 cases 中）** |
| `step_no` | INTEGER | 环节序号 | 同一办件内从 1 递增；**预埋 8 组 `(case_id, step_no)` 组合键重复（复制受理/审核环节行，新 `step_id`）** |
| `step_name` | VARCHAR | 环节名称 | 登记值域：`受理`、`审核`、`审批`、`办结`、`发证`。所有办件都有「受理」；已办结办件正常应有「办结」（预埋 10 条已办结件缺失「办结」环节，位于故障月份）；约 8% 办件有「审核」、其中 25% 有「审批」、约 5% 已办结件有「发证」 |
| `step_start_time` | TIMESTAMP | 环节开始时间 | 位于受理与办结之间（未办结件不超过数据截止时刻） |
| `step_end_time` | TIMESTAMP | 环节结束时间 | 「办结」环节的结束时间等于 `cases.finish_time` |
| `operator_id` | VARCHAR | 经办人工号 | 合成工号 `GW0001`~`GW0120`；**预埋约 9% 空值故障（NULL）** |

### 2.6 `case_evals` — 办件评价表（30,018 行，主键 `eval_id`）

| 字段 | 类型 | 业务含义 | 说明 / 登记值域 |
|---|---|---|---|
| `eval_id` | VARCHAR | 评价编号（主键） | `EV` + 6 位流水 |
| `case_id` | VARCHAR | 被评价办件编号 | 关联 `cases.case_id`；**预埋 18 行孤儿记录（`ORPHAN-EVAL-0001`~`0018`）** |
| `eval_time` | TIMESTAMP | 评价时间 | 办结后 0~10 天内；**表停更故障：全表最新评价时间为 as-of 前 45 天（as-of=2026-12-30 时为 `2026-11-15 16:00:00`），之后无评价数据** |
| `satisfaction_score` | INTEGER | 满意度评分 | 登记值域 1~5（5 非常满意为主）；**预埋 5 行越界值（2 行 0、3 行 6）** |
| `eval_channel` | VARCHAR | 评价渠道 | 登记值域：`短信`、`APP`、`窗口评价器`、`网上大厅`（与办件申请渠道相关） |
| `comment_tag` | VARCHAR | 评价标签 | 登记值域：`非常满意`（5 分）、`满意`（4 分）、`基本满意`（3 分）、`不满意`（1~2 分）；**预埋约 6.5% 空值 + 18 行未登记值「较满意」** |

### 2.7 `demo_meta` — 生成元数据（key/value，不对业务展示）

| key | 示例值（as-of=2026-12-30, seed=42） |
|---|---|
| `as_of_date` | `2026-12-30` |
| `seed` | `42` |
| `generated_at` | 生成时刻 ISO 8601 |
| `data_start_date` / `data_end_date` | `2024-12-01` / `2026-12-29` |
| `schema_version` / `generator_version` | `1.0` / `0.1.0` |
| `disclaimer` | 合成数据声明 |

---

## 3. 枚举登记值域汇总

| 表.字段 | 登记值域 |
|---|---|
| `dim_region.region_type` | 市辖区、县 |
| `dim_item.item_type` | 行政许可、公共服务、行政确认、其他行政权力 |
| `cases.apply_channel` | 窗口、网上大厅、APP、自助终端 |
| `cases.applicant_type` | 自然人、法人 |
| `cases.case_status` | 已办结、办理中、已退回、已撤销 |
| `cases.is_overdue` | 是、否（仅已办结非空） |
| `case_steps.step_name` | 受理、审核、审批、办结、发证 |
| `case_evals.satisfaction_score` | 1、2、3、4、5（整数） |
| `case_evals.eval_channel` | 短信、APP、窗口评价器、网上大厅 |
| `case_evals.comment_tag` | 非常满意、满意、基本满意、不满意 |

> 除 `cases.is_overdue`（已办结外为 NULL）、`finish_time`/`actual_days`（非已办结为 NULL）和预埋空值故障外，正常记录不含空值。

---

## 4. 时间口径说明

所有时间均为**本地时间、无时区**的 `TIMESTAMP`，API 与导出统一 ISO 8601 字符串（`YYYY-MM-DDTHH:MM:SS`）。

| 业务时间 | 字段 | 作用 |
|---|---|---|
| 受理时间 | `cases.accept_time` | 「办件量（受理量）」「网办率」「收费总额」「线下窗口办件量」「法人办件量」「在办件数」的统计周期归属字段；也是跨表汇总检查（按受理月份）的时间轴 |
| 办结时间 | `cases.finish_time` | 「办结量」「按期办结率」「超期率」「超期办件数」「平均办结时长」的统计周期归属字段 |
| 评价时间 | `case_evals.eval_time` | 「满意度平均分」「满意率」的统计周期归属字段 |
| 环节时间 | `case_steps.step_start_time` / `step_end_time` | 流程耗时分析；「办结」环节结束时间 = `cases.finish_time`；用于环节表新鲜度检查 |

**相对时间语义**（评测与问数统一，详见 `docs/CONTRACT.md` §7.2）：
- `last_month`：上一个完整自然月；`this_month`：本月 1 日至当日；`this_year`：当年 1 月 1 日至当日；`last_n_months`：含当月在内的最近 n 个自然月；`custom`：`[start 00:00:00, end 23:59:59]`。
- 因演示库按 `as_of` 生成，且默认 `as_of=生成当天`，所有相对时间问法（上个月/本月/今年/最近 3 个月）都落在数据范围内；当数据截止日为 as-of 前一天时，本月/最近 n 个月的最后一天无数据属正常现象。
- **跨月办件**：受理在 A 月、办结在 B 月的办件，计入 A 月办件量（按 `accept_time`），计入 B 月办结量（按 `finish_time`）。
- **数据新鲜度**：`freshness` 规则以运行当天为基准计算停滞天数；若用历史日期 `--as-of` 生成后隔很久再运行体检，多数时间列会因「距运行当天过久」触发新鲜度告警（属预期语义），演示/验收请用默认当天重新生成。

---

## 5. 统计口径注意事项

1. **办件量（受理量）**：按 `cases.accept_time` 归属，**固定过滤排除 `case_status='已撤销'`**；`办理中`、`已退回`、以及脏数据中的未登记状态（如「已完成」）行仍会被计入。
2. **办结量**：按 `cases.finish_time` 归属，**只计 `case_status='已办结'`**；与办件量的时间字段和过滤条件都不同。
3. **按期办结 / 超期**：仅对已办结办件判定，以 `is_overdue` 字段为准（`否` = 按期，`是` = 超期）；`按期办结率 + 超期率 ≈ 100%`。未办结件 `is_overdue` 为 NULL，不参与。
4. **平均办结时长**：已办结办件 `actual_days` 的均值；`actual_days` 是落库字段，演示库含 10 条异常大值会抬高均值（真实使用应先体检修复）。
5. **满意度平均分 / 满意率**：`case_evals` 表**没有区域、部门、事项字段**，按区县/部门/事项类型分析时必须 `case_evals JOIN cases ON case_id`，再关联 `dim_region` / `dim_department` / `dim_item`；孤儿评价（`case_id` 不在 `cases`）在内连接中被排除。`eval_time` 停在 as-of 前 45 天，**最近约 1.5 个月没有评价数据**（问「上个月/本月满意度」可能为空，属停更故障）。
6. **维度关联建议使用 LEFT JOIN**：`cases.region_code` 有约 8% 为空值故障，若按区县分组用 `LEFT JOIN dim_region` 会保留一个区县为 NULL 的分组（共 9 组）；用 `INNER JOIN` 会静默丢掉这 8% 的办件。口径中心编译 SQL 统一约定维表 `LEFT JOIN`（见 CONTRACT §7.3）。
7. **网办率**：线上渠道固定为 `网上大厅`、`APP`、`自助终端` 三类，分母是全部受理办件（排除已撤销）；未登记渠道脏值（「网上」「APP端」）不计入线上分子但计入分母。
8. **收费总额**：`SUM(fee_amount)`，排除已撤销；负值脏数据会原样计入。
9. **在办件数**：`case_status='办理中'`，按 `accept_time` 归属，是办件量的子集。
10. **脏数据不自动清洗**：口径 SQL 不对脏数据做隐式修正或去重（重复 `case_id` 行仍参与计数），数据质量问题由「数据体检」发现、由人决定处理方式——这是本系统的设计原则（体检 → 口径 → 问数 → 反馈闭环）。

---

## 6. 预埋质量问题（摘要）

完整机器可读清单（含每条故障的默认阈值、预期触发规则、实测证据）见 **`data/demo_faults.json`**；默认规则模板见 **`data/seed_health_rules.json`**（25 条，其中 18 条命中故障、7 条在正常数据上通过，无漏报无误报）。

| 类别 | 故障数量 | 举例 |
|---|---|---|
| 唯一性 `uniqueness` | 2 | `cases.case_id` 重复 12 行；`case_steps(case_id, step_no)` 重复 8 组 |
| 空值率 `null_rate` | 3 | `cases.region_code` ~8%；`case_steps.operator_id` ~9%；`case_evals.comment_tag` ~6.5% |
| 枚举值域 `enum_domain` | 3 | `apply_channel` 出现「网上」「APP端」；`case_status` 出现「已完成」；`comment_tag` 出现「较满意」 |
| 数值范围/异常 `value_range` | 5 | 收费负值 7 行；`actual_days` 异常大值 10 行；评分 0/6 共 5 行；`promise_days` 0/负值 4 行；办结早于受理 6 行 |
| 时间新鲜度 `freshness` | 1 | `case_evals.eval_time` 停在 as-of 前 45 天 |
| 行数波动 `row_volume` | 1 | `cases` 在 as-of 前第 3 个自然月受理量较前 3 月均值降约 55% |
| 跨表一致性 `cross_table_consistency` | 3 | `case_steps` 孤儿 25 行；`case_evals` 孤儿 18 行；某月已办结件数与含「办结」环节办件数差 10 |
| 对拍差异 `diff_consistency` | 0（不埋库） | 由 B4 用合成对拍用例验收（与对拍引擎共用能力） |

---

## 7. 如何重新生成

```bash
# 在项目根目录，先激活虚拟环境（Windows）
.venv\Scripts\activate

# 默认：as-of=当天、seed=42、覆盖 data/demo.duckdb，并同步刷新故障清单与默认规则模板
python scripts/gen_demo_data.py

# 指定基准日期 / 输出 / 同时导出 CSV 到 data/csv/
python scripts/gen_demo_data.py --as-of 2026-12-30 --seed 42 --out data/demo.duckdb --csv

# 参数说明
#   --as-of YYYY-MM-DD   基准日期（默认当天）；数据默认生成到 as-of 前一天
#   --seed N             随机种子（默认 42）；相同参数输出完全一致
#   --out PATH           输出 DuckDB 路径（默认 data/demo.duckdb，幂等覆盖）
#   --csv                额外导出各表 CSV 到 data/csv/（已在 .gitignore 中排除）
#   --faults-out PATH    故障清单输出（默认 data/demo_faults.json）
#   --rules-out PATH     默认体检规则模板输出（默认 data/seed_health_rules.json）
```

- 生成结束会自动执行 25 条默认规则自检：校验 18 个故障全部被对应默认规则命中、正常数据零误报；自检失败会报错退出（`--skip-verify` 可跳过，不推荐）。
- 生成物 `data/demo.duckdb`、`data/csv/` 不入库（`.gitignore`）；`data/demo_faults.json`、`data/seed_health_rules.json`、`data/seed_metrics.json`、`data/eval_set.json`、`data/demo_dictionary.md` 入库。
- 口径种子（`data/seed_metrics.json`）中的参考 SQL 基于 DuckDB 方言、使用 `cases`/`case_evals`/维表真实表名与字段，重新生成后可直接执行；`data/eval_set.json` 的相对时间以运行日（演示库 as-of）为基准，季度用例 `q14` 锚定 2026 年。
