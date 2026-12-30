/**
 * 全站术语帮助文案（供 HelpTip 使用）。
 * 原则：面向技术与非技术的数据分析师，用专业、克制的语言解释概念。
 */
export interface TermHelp {
  title: string
  desc: string
}

export const TERM_HELP: Record<string, TermHelp> = {
  metric: {
    title: '口径',
    desc:
      '指标的唯一定义：业务定义、主表、时间字段、聚合公式、固定过滤、可用维度与版本快照。问数只允许引用状态为 active 的口径，答案会附口径卡片作为依据。',
  },
  metric_center: {
    title: '口径中心',
    desc:
      '集中管理指标口径：新建 / SQL 导入草案 / 人工确认入库 / 启停 / 版本与回滚。每次修改生成新版本并保留快照，AI 不直接改权威口径。',
  },
  context_metric: {
    title: '背景口径',
    desc:
      '问数答案附带的背景口径（口径卡片）：本次查询命中口径的当前快照，包含定义、别名、可用维度、固定过滤、时间字段、聚合公式、版本与负责人，用于说明这个数字是按什么口径算出来的。',
  },
  alias: {
    title: '别名 / 同义词',
    desc:
      '用户提问中可能使用的同义说法（如“业务办理量”对应“办件量”），用于规则意图解析时的口径匹配；保存后生成新的口径版本。',
  },
  dimension: {
    title: '维度',
    desc:
      '分组或筛选所依据的业务字段（如区县、部门、事项类型、申请渠道）。维度编码出现在查询计划与筛选条件中，可通过标签字段映射为展示名称；维表关联统一用 LEFT JOIN。',
  },
  filter: {
    title: '过滤',
    desc:
      '限定统计范围的查询条件。口径内的固定过滤（如排除已撤销办件）每次编译 SQL 时都会强制注入；用户筛选只对本次提问生效。',
  },
  fixed_filter: {
    title: '固定过滤',
    desc:
      '口径自带的 WHERE 条件，是口径语义的一部分。问数编译器会强制注入并在校验结果中核对“固定过滤注入：是”。',
  },
  time_field: {
    title: '时间字段',
    desc:
      '口径统计归属的时间列（如受理时间 accept_time、办结时间 finish_time、评价时间 eval_time）。它决定“上个月 / 今年”等相对时间落在哪些数据上，是口径陷阱的高发区。',
  },
  formula: {
    title: '聚合公式',
    desc:
      '在分组内计算的 SQL 聚合表达式（如 COUNT(*)、AVG(cases.actual_days)、占比 CASE WHEN）。由确定性 SQL 编译器按口径结构组装，LLM 不参与写 SQL 或计算数字。',
  },
  version: {
    title: '版本',
    desc:
      '每次修改口径都会生成新版本并写入完整快照，可查看字段差异或回滚到历史版本；回滚同样生成新版本，不删除历史。启用 / 停用不递增版本。',
  },
  evidence: {
    title: '证据',
    desc:
      '体检规则命中时返回的结构化证据（evidence_json）：实测计数、阈值、违规样本行或键等，用于定位数据问题并复核是否误报。',
  },
  rule_type: {
    title: '规则类型',
    desc:
      '体检规则分 8 类：空值率、唯一性、枚举值域、数值范围/异常、时间新鲜度、行数波动、跨表一致性、对拍差异；触发条件统一为“实测值 > 阈值”。',
  },
  diff: {
    title: '对拍',
    desc:
      '把两份结果集按对齐键逐行、逐字段、按聚合值比对并给出 PASS / FAIL：先检查键唯一性，再做键差集、同键字段差异与按维度聚合对拍，可导出 HTML / JSON 报告。',
  },
  baseline: {
    title: '基线',
    desc:
      '用于对照的基准：对拍中可以是历史问数答案、SQL 查询结果或上传的基线 CSV；评测中是“裸 LLM 直接写 SQL”的对比数字（未配置模型时如实标记 skipped，不编造数字）。',
  },
  eval_set: {
    title: '回归评测集',
    desc:
      '固定的问句与期望语义 / 期望结果集合（41 条种子用例：问数 27 / 歧义反问 4 / 概念解释 10），以及从点踩反馈沉淀的回归用例（ID 形如 fb_<反馈ID>），用于回归验证修改没有破坏既有能力。',
  },
  regression: {
    title: '回归评测',
    desc:
      '修改口径或解析逻辑后重新运行评测集或单个反馈用例，确认修复生效且未引入退化；结果给出准确率、分行为通过率与逐条 checks。',
  },
  credential: {
    title: '口径依据（凭据）',
    desc:
      '问数答案必须附带的依据：口径卡片（定义、别名、维度、固定过滤、版本、负责人）、确定性生成的 SQL 与校验结果，用于复核每个数字的来源。',
  },
  validation: {
    title: '校验结果',
    desc:
      '执行后对答案做的确定性检查：结果非空、返回行数、固定过滤是否已注入、执行耗时，以及是否触发 max_rows 或 limit 截断。',
  },
  ambiguity: {
    title: '歧义反问',
    desc:
      '当问题同时命中多个口径、概念过宽或超出演示库范围时，系统先反问候选口径，不执行 SQL、不做猜测；点击候选即可按该口径重新提问。',
  },
  parser: {
    title: '解析方式',
    desc:
      '规则：确定性规则解析，provider=none 时也可用；LLM：配置模型后由模型只产出查询计划语义字段（不允许输出 SQL），仍经同一套校验、编译器与只读护栏执行。',
  },
  guardrail: {
    title: '查询护栏',
    desc:
      '所有只读 SQL 共用：仅允许单条 SELECT / WITH，禁止注释绕过与 DDL/DML；受 query_timeout_s 超时与 max_rows 最大行数限制，并在只读 DuckDB 连接上执行。',
  },
  freshness: {
    title: '时间新鲜度',
    desc:
      '列最大时间与运行基准日（reference_date，默认当天）相差的天数，超过阈值说明数据可能停更。',
  },
  enum_domain: {
    title: '枚举值域',
    desc:
      '登记允许的枚举值集合，统计不在登记列表中的非法值行数（NULL 不视为未登记值），用于发现枚举漂移。',
  },
  value_range: {
    title: '数值范围 / 异常',
    desc:
      '按阈值或列间约束检查异常值：如最小 / 最大值越界、办结时间早于受理时间、实际时长超过承诺时限倍数等。',
  },
  cross_table: {
    title: '跨表一致性',
    desc:
      '检查孤儿外键行（子表引用了父表中不存在的键）或主子表按月汇总数量不一致（summary 模式）。',
  },
  row_volume: {
    title: '行数波动',
    desc:
      '按月统计行数并与之前月份基线比较相对偏差，用于发现停更、漏数导致的行数骤降（最新月份可能不完整，会被排除）。',
  },
  poll: {
    title: '概念解释',
    desc:
      '基于术语表与口径卡片检索回答“A 和 B 有什么区别”“什么是网办率”等问题，引用术语与口径定义及版本号，不执行 SQL、不返回数字结果。',
  },
  datasource: {
    title: '数据源与表画像',
    desc:
      '内置演示库为只读 DuckDB 政务合成数据；可上传 CSV 在 DuckDB 中建表。表画像实时计算空值率、去重数、最小/最大值、Top 值与样例，并缓存写回元数据。',
  },
  datasource_demo: {
    title: '内置演示库',
    desc:
      '由 scripts/gen_demo_data.py 确定性生成的政务合成数据（虚构区县 / 部门 / 事项 / 办件 / 评价），不连接真实数据库、不含任何真实单位与个人信息。',
  },
  sufficiency: {
    title: '边界',
    desc:
      '系统只做演示库范围内的取数与解释；答案里的数字只来自只读 SQL 执行结果，没有记录时页面显示“—”，不会编造数字。',
  },
  llm: {
    title: 'LLM 配置',
    desc:
      '默认 provider=none 不接模型，全部功能由确定性规则兜底。LLM 仅用于意图解析为 QueryPlan、SQL 草案命名/定义润色与摘要措辞改写；禁止 LLM 写/执行 SQL、计算或改写数字、直接改口径。',
  },
}

export const CLARIFY_REASON_LABELS: Record<string, string> = {
  multiple_metrics: '同时命中多个候选口径',
  time_field_ambiguous: '时间字段不明确',
  missing_time_range: '缺少时间范围',
  concept_too_broad: '复合概念，不对应单一口径',
  unsupported: '超出演示库范围或暂无法理解',
}

export function clarifyReasonLabel(reason: string | null | undefined): string {
  if (!reason) return '需要澄清'
  return CLARIFY_REASON_LABELS[reason] || reason
}
