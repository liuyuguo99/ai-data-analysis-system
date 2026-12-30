<script setup lang="ts">
import { computed, nextTick, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { buildQuery, errorMessage, getJson, postJson, putJson } from '../lib/api'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import HelpTip from '../components/HelpTip.vue'
import EmptyState from '../components/EmptyState.vue'

/* ---------------- 类型（对应 docs/CONTRACT.md §5.7） ---------------- */
type TagType = 'success' | 'warning' | 'info' | 'danger' | 'primary' | ''

interface FeedbackItem {
  id: number
  qa_id: number
  question: string
  rating: string
  error_type: string | null
  note: string | null
  correct_value: string | null
  status: string
  resolution_note: string | null
  regression_case_id: string | null
  created_at: string
  updated_at: string
}

interface EvalCaseItem {
  id: string
  question: string
  expected_behavior: string
  expected_intent: string | null
  expected_metric_id: string | null
  expected_candidates: unknown[]
  expected_terms: unknown[]
  expected_dimensions: string[]
  expected_filters: unknown[]
  expected_time_range: Record<string, unknown> | null
  expected_granularity: string | null
  expected_limit: number | null
  expected_sort: string | null
  expected_note: string | null
  expected_answer: unknown
  expected_sql: string | null
  source: string
  active: boolean
  feedback_id: number | null
  created_at: string
  updated_at: string
}

interface EvalCheck {
  name: string
  ok: boolean
  message: string
}

interface CaseResult {
  case_id: string
  question: string
  expected_behavior: string
  actual_behavior: string
  expected_metric_id: string | null
  actual_metric_id: string | null
  passed: boolean
  checks: EvalCheck[]
  failure_reason: string | null
  qa_id: number | null
  actual_answer: { answer_type: string | null; metric_id: string | null; row_count: number | null }
  latency_ms: number
  generated_sql?: string | null
}

interface BehaviorStat {
  total: number
  passed: number
}

interface EvalRunSummary {
  id: number
  mode: string
  model: string | null
  total_cases: number
  passed_cases: number
  accuracy: number
  baseline_status: string
  baseline_accuracy: number | null
  baseline_note: string | null
  created_at: string
}

interface EvalRun {
  id: number
  mode: string
  model: string | null
  total_cases: number
  passed_cases: number
  accuracy: number
  baseline_status: string
  baseline_total: number | null
  baseline_passed: number | null
  baseline_accuracy: number | null
  baseline_note: string | null
  baseline_results: CaseResult[] | null
  by_behavior: Record<string, BehaviorStat>
  case_results: CaseResult[]
  created_at: string
}

/* ---------------- 常量与工具 ---------------- */
const ERROR_TYPE_LABELS: Record<string, string> = {
  number_wrong: '数字不对',
  metric_wrong: '口径不对',
  misunderstood: '理解错问题',
  irrelevant: '答非所问',
  other: '其他',
}
const STATUS_LABELS: Record<string, string> = {
  open: '待修复',
  fixing: '修复中',
  fixed: '已修复',
  rejected: '不处理',
}
const SOURCE_LABELS: Record<string, string> = { seed: '评测集种子', feedback: '反馈沉淀' }
const BEHAVIOR_LABELS: Record<string, string> = {
  ask: '问数',
  clarify: '歧义反问',
  explain: '概念解释',
}
const BEHAVIOR_KEYS = ['ask', 'clarify', 'explain']

const activeTab = ref<'feedback' | 'cases' | 'history'>('feedback')

function statusTagClass(status: string): string {
  if (status === 'open') return 'red'
  if (status === 'fixing') return 'yellow'
  if (status === 'fixed') return 'green'
  return ''
}

function statusTagType(status: string): TagType {
  if (status === 'open') return 'danger'
  if (status === 'fixing') return 'warning'
  if (status === 'fixed') return 'success'
  if (status === 'rejected') return 'info'
  return ''
}

function baselineTagType(status: string): TagType {
  if (status === 'completed') return 'success'
  if (status === 'failed') return 'danger'
  return 'info'
}

function baselineStatusLabel(status: string): string {
  if (status === 'completed') return '已完成'
  if (status === 'failed') return '调用失败'
  return 'skipped（已跳过）'
}

function rateText(v: number | null): string {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—'
  return `${(v * 100).toFixed(2)}%`
}

function expectedSummary(row: EvalCaseItem): string {
  if (row.expected_behavior === 'explain') {
    const terms = (row.expected_terms || []).map((t) => String(t))
    return `术语：${terms.join('、') || '—'}`
  }
  if (row.expected_behavior === 'clarify') {
    const cands = (row.expected_candidates || []).map((t) => String(t))
    return `候选：${cands.join('、') || '—'}`
  }
  const parts: string[] = []
  if (row.expected_metric_id) parts.push(row.expected_metric_id)
  if (row.expected_dimensions?.length) parts.push(`维度：${row.expected_dimensions.join(',')}`)
  if (row.expected_time_range) parts.push(`时间：${JSON.stringify(row.expected_time_range)}`)
  if (row.expected_limit) parts.push(`limit=${row.expected_limit}`)
  if (row.expected_sort) parts.push(row.expected_sort)
  if (row.expected_answer) parts.push('已回填期望答案')
  if (row.expected_sql) parts.push('含参考 SQL')
  return parts.join('；') || '—'
}

/* ---------------- 反馈列表 ---------------- */
const router = useRouter()
const feedbackFilters = reactive({ rating: '', status: '' })
const feedbackList = ref<FeedbackItem[]>([])
const feedbackTotal = ref(0)
const loadingFeedback = ref(false)
const regressionLoadingId = ref<number | null>(null)

async function loadFeedback() {
  loadingFeedback.value = true
  try {
    const resp = await getJson<{ items: FeedbackItem[]; total: number }>(
      `/api/feedback${buildQuery({
        rating: feedbackFilters.rating || undefined,
        status: feedbackFilters.status || undefined,
        limit: 100,
        offset: 0,
      })}`,
    )
    feedbackList.value = resp.items || []
    feedbackTotal.value = resp.total || 0
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingFeedback.value = false
  }
}

async function startFixing(row: FeedbackItem) {
  try {
    const updated = await putJson<FeedbackItem>(`/api/feedback/${row.id}`, { status: 'fixing' })
    Object.assign(row, updated)
    ElMessage.success(`反馈 #${row.id} 已进入「修复中」`)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

async function reopenFeedback(row: FeedbackItem) {
  try {
    const updated = await putJson<FeedbackItem>(`/api/feedback/${row.id}`, { status: 'open' })
    Object.assign(row, updated)
    ElMessage.success(`反馈 #${row.id} 已重新打开`)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

const resolutionDialog = reactive({
  visible: false,
  id: 0,
  targetStatus: 'fixed' as 'fixed' | 'rejected',
  existingNote: null as string | null,
  note: '',
})
const resolving = ref(false)

function openResolutionDialog(row: FeedbackItem, target: 'fixed' | 'rejected') {
  resolutionDialog.id = row.id
  resolutionDialog.targetStatus = target
  resolutionDialog.existingNote = row.resolution_note
  resolutionDialog.note = row.resolution_note || ''
  resolutionDialog.visible = true
}

async function confirmResolution() {
  const note = resolutionDialog.note.trim()
  const existing = (resolutionDialog.existingNote || '').trim()
  if (!note && !existing) {
    ElMessage.warning('标记已修复/驳回时必须填写处理说明（resolution_note）')
    return
  }
  resolving.value = true
  try {
    const payload: Record<string, unknown> = { status: resolutionDialog.targetStatus }
    if (note) payload.resolution_note = note
    const updated = await putJson<FeedbackItem>(
      `/api/feedback/${resolutionDialog.id}`,
      payload,
    )
    const target = feedbackList.value.find((f) => f.id === updated.id)
    if (target) Object.assign(target, updated)
    ElMessage.success(
      `反馈 #${updated.id} 已置为「${STATUS_LABELS[updated.status] || updated.status}」`,
    )
    resolutionDialog.visible = false
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    resolving.value = false
  }
}

/* ---------------- 沉淀为回归用例（可修正期望口径） ---------------- */
const regressionDialog = reactive({
  visible: false,
  id: 0,
  question: '',
  metricId: '',
  dimensionsText: '',
  timeRangeText: '',
  granularity: '',
  limitText: '',
  sort: '',
  saving: false,
})
const rerunLoadingId = ref<number | null>(null)

async function openRegressionDialog(row: FeedbackItem) {
  let plan: Record<string, any> = {}
  try {
    const ans = await getJson<{ plan_used?: Record<string, any> }>(`/api/nlq/${row.qa_id}`)
    plan = ans?.plan_used || {}
  } catch {
    plan = {}
  }
  regressionDialog.id = row.id
  regressionDialog.question = row.question || ''
  regressionDialog.metricId = plan.metric_id || ''
  regressionDialog.dimensionsText = Array.isArray(plan.dimensions) ? plan.dimensions.join(',') : ''
  regressionDialog.timeRangeText = plan.time_range ? JSON.stringify(plan.time_range) : ''
  regressionDialog.granularity = plan.granularity || ''
  regressionDialog.limitText = plan.limit !== null && plan.limit !== undefined ? String(plan.limit) : ''
  const dir = plan.sort && typeof plan.sort === 'object' ? plan.sort.direction : null
  regressionDialog.sort = dir === 'asc' || dir === 'desc' ? `value_${dir}` : ''
  regressionDialog.saving = false
  regressionDialog.visible = true
}

async function confirmRegression() {
  const timeText = regressionDialog.timeRangeText.trim()
  let timeRange: Record<string, unknown> | null = null
  if (timeText) {
    try {
      const parsed: unknown = JSON.parse(timeText)
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        throw new Error('必须是 JSON 对象，如 {"type":"last_month"}')
      }
      timeRange = parsed as Record<string, unknown>
    } catch (e) {
      ElMessage.warning(`期望时间范围解析失败：${errorMessage(e)}`)
      return
    }
  }
  const limitText = regressionDialog.limitText.trim()
  let limitVal: number | null = null
  if (limitText) {
    const n = Number(limitText)
    if (!Number.isInteger(n) || n < 1) {
      ElMessage.warning('期望 limit 必须是正整数（或留空）')
      return
    }
    limitVal = n
  }
  const dimensions = regressionDialog.dimensionsText
    .split(/[,，\s]+/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0)
  const override: Record<string, unknown> = {
    expected_behavior: 'ask',
    expected_intent: 'ask_metric',
    expected_metric_id: regressionDialog.metricId.trim() || null,
    expected_dimensions: dimensions,
    expected_time_range: timeRange,
    expected_granularity: regressionDialog.granularity.trim() || null,
    expected_limit: limitVal,
    expected_sort: regressionDialog.sort.trim() || null,
  }
  regressionDialog.saving = true
  try {
    const updated = await putJson<FeedbackItem>(`/api/feedback/${regressionDialog.id}`, {
      create_eval_case: true,
      expected_override: override,
    })
    const target = feedbackList.value.find((f) => f.id === updated.id)
    if (target) Object.assign(target, updated)
    ElMessage.success(`已沉淀回归评测用例：${updated.regression_case_id}`)
    regressionDialog.visible = false
    await loadEvalCases()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    regressionDialog.saving = false
  }
}

async function rerunRegression(row: FeedbackItem) {
  if (!row.regression_case_id) return
  rerunLoadingId.value = row.id
  try {
    const resp = await postJson<EvalRun>('/api/eval/run', {
      mode: 'rule',
      baseline: false,
      case_ids: [row.regression_case_id],
    })
    currentRun.value = resp
    selectedRunId.value = resp.id
    await loadRuns()
    const failed = resp.case_results.find((r) => !r.passed)
    if (resp.total_cases > 0 && resp.passed_cases === resp.total_cases) {
      ElMessage.success(
        `回归用例 ${row.regression_case_id} 通过（${resp.passed_cases}/${resp.total_cases}）`,
      )
    } else {
      ElMessage.warning(
        `回归用例 ${row.regression_case_id} 未通过：${failed?.failure_reason || '结果不符合期望'}`,
      )
    }
    await nextTick()
    document.getElementById('eval-run-result')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    rerunLoadingId.value = null
  }
}

function goMetrics() {
  ElMessage.info('请先在「口径中心」修订口径（定义/别名/SQL，保存后自动生成新版本），再回来沉淀并运行回归评测。')
  router.push('/metrics')
}

/* ---------------- 评测用例 ---------------- */
const evalCaseFilters = reactive({ source: '', active: '' })
const evalCases = ref<EvalCaseItem[]>([])
const evalCasesTotal = ref(0)
const loadingCases = ref(false)

async function loadEvalCases() {
  loadingCases.value = true
  try {
    const resp = await getJson<{ items: EvalCaseItem[]; total: number }>(
      `/api/eval/cases${buildQuery({
        source: evalCaseFilters.source || undefined,
        active: evalCaseFilters.active || undefined,
        limit: 100,
        offset: 0,
      })}`,
    )
    evalCases.value = resp.items || []
    evalCasesTotal.value = resp.total || 0
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingCases.value = false
  }
}

async function toggleCaseActive(row: EvalCaseItem) {
  try {
    const updated = await putJson<EvalCaseItem>(
      `/api/eval/cases/${encodeURIComponent(row.id)}`,
      { active: row.active },
    )
    Object.assign(row, updated)
    ElMessage.success(`评测用例 ${row.id} 已${updated.active ? '启用' : '停用'}`)
  } catch (e) {
    row.active = !row.active
    ElMessage.error(errorMessage(e))
  }
}

/* ---------------- 评测运行 ---------------- */
const llmProvider = ref('none')
const llmConfigured = computed(() => llmProvider.value !== 'none')

async function loadSettings() {
  try {
    const resp = await getJson<{ llm: { provider: string } }>('/api/settings')
    llmProvider.value = resp?.llm?.provider || 'none'
  } catch {
    /* 设置读取失败不影响评测（默认按未配置模型提示） */
  }
}

const runForm = reactive({ mode: 'rule', baseline: false })
const runningEval = ref(false)
const runs = ref<EvalRunSummary[]>([])
const runsTotal = ref(0)
const loadingRuns = ref(false)
const currentRun = ref<EvalRun | null>(null)
const selectedRunId = ref<number | null>(null)
const onlyFailed = ref(false)

const failedCount = computed(() => {
  if (!currentRun.value) return 0
  return currentRun.value.case_results.filter((r) => !r.passed).length
})

const shownCaseResults = computed(() => {
  if (!currentRun.value) return []
  if (!onlyFailed.value) return currentRun.value.case_results
  return currentRun.value.case_results.filter((r) => !r.passed)
})

const byBehaviorRows = computed(() => {
  const run = currentRun.value
  if (!run) return []
  return BEHAVIOR_KEYS.map((key) => {
    const item = run.by_behavior?.[key] || { total: 0, passed: 0 }
    return { key, label: BEHAVIOR_LABELS[key] || key, total: item.total, passed: item.passed }
  })
})

async function loadRuns() {
  loadingRuns.value = true
  try {
    const resp = await getJson<{ items: EvalRunSummary[]; total: number }>(
      '/api/eval/runs?limit=20&offset=0',
    )
    runs.value = resp.items || []
    runsTotal.value = resp.total || 0
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingRuns.value = false
  }
}

async function loadRunDetail(runId: number) {
  try {
    currentRun.value = await getJson<EvalRun>(`/api/eval/runs/${runId}`)
    selectedRunId.value = runId
    await nextTick()
    document.getElementById('eval-run-result')?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

async function runEval() {
  if (runForm.mode === 'llm' && !llmConfigured.value) {
    ElMessage.warning('当前未配置模型（provider=none），mode=llm 不可用；请改用 rule/auto 或在「设置」页配置模型。')
    return
  }
  runningEval.value = true
  try {
    const resp = await postJson<EvalRun>('/api/eval/run', {
      mode: runForm.mode,
      baseline: runForm.baseline,
    })
    currentRun.value = resp
    selectedRunId.value = resp.id
    ElMessage[resp.accuracy >= 0.85 ? 'success' : 'warning'](
      `评测完成：${resp.passed_cases}/${resp.total_cases} 通过，准确率 ${rateText(resp.accuracy)}`,
    )
    await loadRuns()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    runningEval.value = false
  }
}

function baselineSkippedTitle(run: EvalRun): string {
  const note = run.baseline_note || ''
  if (note.includes('未配置 LLM') || note.includes('provider=none')) {
    return '未配置模型，基线跳过'
  }
  return '本次未运行裸 LLM 基线'
}

onMounted(async () => {
  await Promise.all([loadFeedback(), loadEvalCases(), loadRuns(), loadSettings()])
})
</script>

<template>
  <div class="feedback-page">
    <PageHeader
      title="反馈与评测"
      desc="反馈闭环：点踩 → 待修复 → 沉淀回归用例 → 修订口径 → 重跑回归 → 标记已修复；评测集内置 41 条用例（问数 27 / 歧义反问 4 / 概念解释 10）。"
    >
      <template #title-extra>
        <HelpTip term="eval_set" />
      </template>
    </PageHeader>

    <!-- 回归评测 -->
    <section class="panel eval-panel">
      <div class="panel-head">
        <div class="panel-title">
          回归评测
          <HelpTip term="regression" />
        </div>
        <div class="eval-controls">
          <el-select v-model="runForm.mode" size="small" style="width: 158px">
            <el-option label="rule（规则模式）" value="rule" />
            <el-option label="auto（有模型优先 LLM）" value="auto" />
            <el-option label="llm（强制 LLM）" value="llm" />
          </el-select>
          <span class="inline-flex">
            <el-checkbox v-model="runForm.baseline">同时运行裸 LLM 基线</el-checkbox>
            <HelpTip term="baseline" />
          </span>
          <el-button type="primary" :loading="runningEval" @click="runEval">
            <AppIcon name="play" :size="14" style="margin-right: 6px" />一键运行评测
          </el-button>
        </div>
      </div>
      <div class="panel-body">
        <div v-if="!llmConfigured" class="callout provider-note" style="margin-bottom: 14px">
          <span class="callout-icon"><AppIcon name="info" :size="15" /></span>
          <div class="callout-body">
            <div class="callout-title">未配置模型（provider=none）</div>
            <div class="callout-desc">
              规则模式可直接运行；勾选「裸 LLM 基线」时基线将标记为 skipped（未配置模型，基线跳过），基线数字为 null，不会编造数字。
            </div>
          </div>
        </div>
        <div v-else class="callout green" style="margin-bottom: 14px">
          <span class="callout-icon"><AppIcon name="check" :size="15" /></span>
          <div class="callout-body">
            当前已配置模型（provider={{ llmProvider }}）：勾选基线后将运行「裸 LLM 直接写 SQL」对比基线。
          </div>
        </div>

        <!-- 当前评测结果 -->
        <div v-if="currentRun" id="eval-run-result" class="eval-result">
          <div class="eval-hero">
            <div class="accuracy-block">
              <div class="accuracy-label">准确率</div>
              <div class="accuracy-value tabular" :class="currentRun.accuracy >= 0.85 ? 'good' : 'warn'">
                {{ rateText(currentRun.accuracy) }}
              </div>
              <div class="accuracy-sub tabular">
                <strong>{{ currentRun.passed_cases }} / {{ currentRun.total_cases }}</strong> 通过
                <span v-if="failedCount > 0" class="soft-tag red" style="margin-left: 6px">{{ failedCount }} 条失败</span>
              </div>
            </div>
            <div class="behavior-grid">
              <div v-for="b in byBehaviorRows" :key="b.key" class="behavior-card">
                <div class="behavior-top">
                  <span class="behavior-label">{{ b.label }}</span>
                  <span class="behavior-count tabular">{{ b.passed }} / {{ b.total }}</span>
                </div>
                <div class="behavior-track">
                  <div
                    class="behavior-bar"
                    :class="{ full: b.total > 0 && b.passed === b.total }"
                    :style="{ width: `${b.total ? (b.passed / b.total) * 100 : 0}%` }"
                  />
                </div>
                <div class="behavior-pct tabular">
                  {{ b.total ? `${((b.passed / b.total) * 100).toFixed(1)}%` : '—' }}
                </div>
              </div>
            </div>
          </div>

          <div class="eval-meta">
            <span>运行编号 <b>#{{ currentRun.id }}</b></span>
            <span class="sep">·</span>
            <span>模式 / 模型：{{ currentRun.mode }} / {{ currentRun.model || '无（规则模式）' }}</span>
            <span class="sep">·</span>
            <span>执行时间：{{ currentRun.created_at }}</span>
          </div>

          <!-- 基线状态 -->
          <div v-if="currentRun.baseline_status === 'skipped'" class="callout baseline-note" style="margin-bottom: 12px">
            <span class="callout-icon"><AppIcon name="info" :size="15" /></span>
            <div class="callout-body">
              <div class="callout-title">{{ baselineSkippedTitle(currentRun) }}</div>
              <div class="callout-desc">{{ currentRun.baseline_note || '—' }}</div>
            </div>
          </div>
          <div v-else-if="currentRun.baseline_status === 'failed'" class="callout yellow" style="margin-bottom: 12px">
            <span class="callout-icon"><AppIcon name="alert" :size="15" /></span>
            <div class="callout-body">
              <div class="callout-title">裸 LLM 基线调用失败</div>
              <div class="callout-desc">{{ currentRun.baseline_note || '—' }}</div>
            </div>
          </div>
          <div v-else class="baseline-grid">
            <div class="baseline-cell">
              <span class="baseline-k">裸 LLM 基线</span>
              <span class="baseline-v"><span class="soft-tag green">{{ baselineStatusLabel(currentRun.baseline_status) }}</span></span>
            </div>
            <div class="baseline-cell">
              <span class="baseline-k">基线通过 / 总数</span>
              <span class="baseline-v tabular">{{ currentRun.baseline_passed }} / {{ currentRun.baseline_total }}</span>
            </div>
            <div class="baseline-cell">
              <span class="baseline-k">基线准确率</span>
              <span class="baseline-v tabular">{{ rateText(currentRun.baseline_accuracy) }}</span>
            </div>
            <div class="baseline-cell">
              <span class="baseline-k">说明</span>
              <span class="baseline-v small">{{ currentRun.baseline_note || '—' }}</span>
            </div>
          </div>

          <div class="result-toolbar">
            <div class="section-label">
              逐条结果（显示 {{ shownCaseResults.length }} / {{ currentRun.case_results.length }} 条，失败 {{ failedCount }} 条）
            </div>
            <el-checkbox v-model="onlyFailed">只看失败用例</el-checkbox>
          </div>
          <el-table
            :data="shownCaseResults"
            size="small"
            row-key="case_id"
            max-height="480"
            empty-text="无结果"
          >
            <el-table-column type="expand">
              <template #default="{ row }">
                <div class="expand-box">
                  <div class="expand-title">检查项（checks）</div>
                  <table class="data-table mini-table">
                    <thead><tr><th style="width: 170px">检查项</th><th style="width: 74px">结果</th><th>说明</th></tr></thead>
                    <tbody>
                      <tr v-for="c in row.checks" :key="c.name">
                        <td class="mono">{{ c.name }}</td>
                        <td>
                          <span class="soft-tag" :class="c.ok ? 'green' : 'red'">{{ c.ok ? '通过' : '失败' }}</span>
                        </td>
                        <td>{{ c.message || '—' }}</td>
                      </tr>
                    </tbody>
                  </table>
                  <div class="expand-title" style="margin-top: 10px">实际答案摘要</div>
                  <pre class="code-block mono-block">{{ JSON.stringify(row.actual_answer, null, 2) }}</pre>
                  <template v-if="row.generated_sql">
                    <div class="expand-title" style="margin-top: 10px">生成 SQL（裸 LLM 基线）</div>
                    <pre class="code-block mono-block">{{ row.generated_sql }}</pre>
                  </template>
                </div>
              </template>
            </el-table-column>
            <el-table-column prop="case_id" label="用例 ID" width="112" />
            <el-table-column prop="question" label="问题" min-width="200" show-overflow-tooltip />
            <el-table-column label="期望 / 实际行为" width="132">
              <template #default="{ row }">
                {{ BEHAVIOR_LABELS[row.expected_behavior] || row.expected_behavior }} /
                {{ BEHAVIOR_LABELS[row.actual_behavior] || row.actual_behavior }}
              </template>
            </el-table-column>
            <el-table-column label="结果" width="76">
              <template #default="{ row }">
                <el-tag size="small" :type="row.passed ? 'success' : 'danger'">
                  {{ row.passed ? '通过' : '失败' }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="失败原因" min-width="240">
              <template #default="{ row }">
                <span v-if="row.failure_reason" class="bad">{{ row.failure_reason }}</span>
                <span v-else class="muted">—</span>
              </template>
            </el-table-column>
            <el-table-column label="耗时" width="76">
              <template #default="{ row }">{{ row.latency_ms }} ms</template>
            </el-table-column>
          </el-table>

          <!-- 基线逐条结果 -->
          <template v-if="currentRun.baseline_status === 'completed' && currentRun.baseline_results?.length">
            <div class="result-toolbar" style="margin-top: 18px">
              <div class="section-label">裸 LLM 基线逐条结果</div>
            </div>
            <el-table :data="currentRun.baseline_results" size="small" max-height="360">
              <el-table-column prop="case_id" label="用例 ID" width="104" />
              <el-table-column prop="question" label="问题" min-width="200" show-overflow-tooltip />
              <el-table-column label="结果" width="76">
                <template #default="{ row }">
                  <el-tag size="small" :type="row.passed ? 'success' : 'danger'">
                    {{ row.passed ? '通过' : '失败' }}
                  </el-tag>
                </template>
              </el-table-column>
              <el-table-column label="失败原因" min-width="240">
                <template #default="{ row }">
                  <span v-if="row.failure_reason" class="bad">{{ row.failure_reason }}</span>
                  <span v-else class="muted">—</span>
                </template>
              </el-table-column>
              <el-table-column label="模型生成 SQL" min-width="220" show-overflow-tooltip>
                <template #default="{ row }">{{ row.generated_sql || '—' }}</template>
              </el-table-column>
            </el-table>
          </template>
        </div>
        <div v-else class="result-empty">
          <AppIcon name="chart" :size="16" />
          <span>尚未运行评测：点击右上角「一键运行评测」运行全部 41 条用例；或在下方「待修复」卡片上点「重跑回归」只跑单个回归用例。</span>
        </div>
      </div>
    </section>

    <!-- 分段控件 -->
    <div class="tabs" role="tablist" aria-label="反馈与评测">
      <button
        type="button"
        role="tab"
        class="tab-btn"
        :class="{ 'is-active': activeTab === 'feedback' }"
        :aria-selected="activeTab === 'feedback'"
        @click="activeTab = 'feedback'"
      >
        待修复
        <span class="tab-count">{{ feedbackTotal }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="tab-btn"
        :class="{ 'is-active': activeTab === 'cases' }"
        :aria-selected="activeTab === 'cases'"
        @click="activeTab = 'cases'"
      >
        评测用例
        <span class="tab-count">{{ evalCasesTotal }}</span>
      </button>
      <button
        type="button"
        role="tab"
        class="tab-btn"
        :class="{ 'is-active': activeTab === 'history' }"
        :aria-selected="activeTab === 'history'"
        @click="activeTab = 'history'"
      >
        评测历史
        <span class="tab-count">{{ runsTotal }}</span>
      </button>
    </div>

    <!-- Tab 1：待修复（反馈列表） -->
    <section v-show="activeTab === 'feedback'" class="panel tab-panel">
      <div class="panel-head">
        <div class="panel-title">
          反馈与待修复
          <span class="panel-sub">共 {{ feedbackTotal }} 条 · 点踩进入待修复，修复口径后回归通过再标记已修复</span>
        </div>
        <div class="filters">
          <el-select v-model="feedbackFilters.rating" placeholder="评分" clearable style="width: 108px" @change="loadFeedback">
            <el-option label="👍 点赞 (up)" value="up" />
            <el-option label="👎 点踩 (down)" value="down" />
          </el-select>
          <el-select v-model="feedbackFilters.status" placeholder="状态" clearable style="width: 126px" @change="loadFeedback">
            <el-option label="待修复 (open)" value="open" />
            <el-option label="修复中 (fixing)" value="fixing" />
            <el-option label="已修复 (fixed)" value="fixed" />
            <el-option label="不处理 (rejected)" value="rejected" />
          </el-select>
          <el-button size="small" :loading="loadingFeedback" @click="loadFeedback">
            <AppIcon name="refresh" :size="14" style="margin-right: 5px" />刷新
          </el-button>
        </div>
      </div>
      <div class="panel-body">
        <div class="callout" style="margin-bottom: 14px">
          <span class="callout-icon"><AppIcon name="info" :size="15" /></span>
          <div class="callout-body">
            处理流程：点踩反馈 → 沉淀为回归用例（可修正期望口径）→ 前往「口径中心」修订口径（定义 / 别名 / SQL）→ 点「重跑回归」验证修正前后结果 → 标记已修复 / 驳回（需填写处理说明）。
          </div>
        </div>

        <div v-if="feedbackList.length" class="fb-list">
          <article
            v-for="row in feedbackList"
            :key="row.id"
            class="fb-card"
            :class="{ 'is-closed': row.status === 'fixed' || row.status === 'rejected' }"
          >
            <div class="fb-head">
              <div class="fb-head-left">
                <span class="fb-rating" :class="row.rating === 'up' ? 'is-up' : 'is-down'">
                  <AppIcon :name="row.rating === 'up' ? 'thumbsUp' : 'thumbsDown'" :size="14" />
                </span>
                <span class="fb-id">#{{ row.id }}</span>
                <span class="fb-qa muted">问答 #{{ row.qa_id }}</span>
                <span class="soft-tag" :class="statusTagClass(row.status)">{{ STATUS_LABELS[row.status] || row.status }}</span>
                <span v-if="row.error_type" class="soft-tag">{{ ERROR_TYPE_LABELS[row.error_type] || row.error_type }}</span>
                <span v-if="row.regression_case_id" class="soft-tag blue">{{ row.regression_case_id }}</span>
              </div>
              <span class="tertiary tabular">{{ row.created_at }}</span>
            </div>

            <div class="fb-question">{{ row.question }}</div>

            <div v-if="row.note || row.correct_value || row.resolution_note" class="fb-fields">
              <div v-if="row.note" class="fb-field">
                <span class="fb-k">说明 note</span>
                <span class="fb-v">{{ row.note }}</span>
              </div>
              <div v-if="row.correct_value" class="fb-field">
                <span class="fb-k">正确值 / 期望口径 correct_value</span>
                <span class="fb-v">{{ row.correct_value }}</span>
              </div>
              <div v-if="row.resolution_note" class="fb-field">
                <span class="fb-k">处理说明 resolution_note</span>
                <span class="fb-v">{{ row.resolution_note }}</span>
              </div>
            </div>

            <div class="fb-actions">
              <el-button v-if="row.status === 'open'" link type="primary" size="small" @click="startFixing(row)">
                开始修复
              </el-button>
              <el-button
                v-if="row.status === 'open' || row.status === 'fixing'"
                link
                type="success"
                size="small"
                @click="openResolutionDialog(row, 'fixed')"
              >
                标记已修复
              </el-button>
              <el-button
                v-if="row.status === 'open' || row.status === 'fixing'"
                link
                type="info"
                size="small"
                @click="openResolutionDialog(row, 'rejected')"
              >
                驳回
              </el-button>
              <el-button
                v-if="row.status === 'fixed' || row.status === 'rejected'"
                link
                size="small"
                @click="reopenFeedback(row)"
              >
                重新打开
              </el-button>
              <span class="fb-divider" />
              <template v-if="row.regression_case_id">
                <el-button
                  link
                  type="primary"
                  size="small"
                  :loading="rerunLoadingId === row.id"
                  @click="rerunRegression(row)"
                >
                  重跑回归
                </el-button>
              </template>
              <template v-else>
                <el-button
                  link
                  type="primary"
                  size="small"
                  :loading="regressionLoadingId === row.id"
                  @click="openRegressionDialog(row)"
                >
                  沉淀为回归用例
                </el-button>
              </template>
              <el-button link type="warning" size="small" @click="goMetrics">去改口径</el-button>
            </div>
          </article>
        </div>
        <EmptyState
          v-else
          icon="message"
          title="暂无反馈"
          desc="在「AI 问数」页对答案点赞 / 点踩后，点踩记录会进入待修复列表，可沉淀为回归用例并跟踪到已修复。"
        >
          <el-button type="primary" size="small" @click="router.push('/nlq')">去 AI 问数 →</el-button>
        </EmptyState>
      </div>
    </section>

    <!-- Tab 2：评测用例 -->
    <section v-show="activeTab === 'cases'" class="panel tab-panel">
      <div class="panel-head">
        <div class="panel-title">
          评测用例
          <span class="panel-sub">共 {{ evalCasesTotal }} 条，显示 {{ evalCases.length }} 条</span>
        </div>
        <div class="filters">
          <el-select v-model="evalCaseFilters.source" placeholder="来源" clearable style="width: 138px" @change="loadEvalCases">
            <el-option label="评测集种子 (seed)" value="seed" />
            <el-option label="反馈沉淀 (feedback)" value="feedback" />
          </el-select>
          <el-select v-model="evalCaseFilters.active" placeholder="启用状态" clearable style="width: 122px" @change="loadEvalCases">
            <el-option label="启用 (active)" value="true" />
            <el-option label="停用" value="false" />
          </el-select>
          <el-button size="small" :loading="loadingCases" @click="loadEvalCases">
            <AppIcon name="refresh" :size="14" style="margin-right: 5px" />刷新
          </el-button>
        </div>
      </div>
      <div class="panel-body">
        <div class="hint" style="margin-bottom: 10px">
          评测集 data/eval_set.json 的 41 条（问数 27 / 歧义反问 4 / 概念解释 10）首次访问时自动同步入库，source=seed；
          反馈沉淀的回归用例 source=feedback（ID 形如 fb_&lt;反馈ID&gt;），可在「待修复」卡片上修正期望口径。
        </div>
        <el-table
          :data="evalCases"
          v-loading="loadingCases"
          size="small"
          max-height="460"
          empty-text="暂无评测用例"
        >
          <el-table-column prop="id" label="用例 ID" width="132" />
          <el-table-column prop="question" label="问题" min-width="240" show-overflow-tooltip />
          <el-table-column label="期望行为" width="92">
            <template #default="{ row }">
              <span class="soft-tag" :class="row.expected_behavior === 'ask' ? 'blue' : row.expected_behavior === 'clarify' ? 'yellow' : 'purple'">
                {{ BEHAVIOR_LABELS[row.expected_behavior] || row.expected_behavior }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="期望摘要" min-width="240" show-overflow-tooltip>
            <template #default="{ row }">{{ expectedSummary(row) }}</template>
          </el-table-column>
          <el-table-column label="来源" width="120">
            <template #default="{ row }">
              <span class="soft-tag" :class="row.source === 'feedback' ? 'blue' : ''">
                {{ SOURCE_LABELS[row.source] || row.source }}
              </span>
            </template>
          </el-table-column>
          <el-table-column label="启用" width="74">
            <template #default="{ row }">
              <el-switch v-model="row.active" size="small" @change="toggleCaseActive(row)" />
            </template>
          </el-table-column>
        </el-table>
      </div>
    </section>

    <!-- Tab 3：评测历史 -->
    <section v-show="activeTab === 'history'" class="panel tab-panel">
      <div class="panel-head">
        <div class="panel-title">
          评测历史
          <span class="panel-sub">共 {{ runsTotal }} 次，显示最近 {{ runs.length }} 次</span>
        </div>
        <el-button size="small" :loading="loadingRuns" @click="loadRuns">
          <AppIcon name="refresh" :size="14" style="margin-right: 5px" />刷新
        </el-button>
      </div>
      <div class="panel-body">
        <el-table :data="runs" v-loading="loadingRuns" size="small" empty-text="暂无评测记录，点击上方「一键运行评测」生成第一次评测结果">
          <el-table-column prop="id" label="ID" width="64" />
          <el-table-column prop="mode" label="模式" width="72" />
          <el-table-column label="模型" width="170" show-overflow-tooltip>
            <template #default="{ row }">{{ row.model || '—' }}</template>
          </el-table-column>
          <el-table-column label="通过 / 总数" width="104">
            <template #default="{ row }">{{ row.passed_cases }} / {{ row.total_cases }}</template>
          </el-table-column>
          <el-table-column label="准确率" width="92">
            <template #default="{ row }">
              <span class="tabular" :class="row.accuracy >= 0.85 ? 'ok' : 'bad'">{{ rateText(row.accuracy) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="基线状态" width="136">
            <template #default="{ row }">
              <el-tag size="small" :type="baselineTagType(row.baseline_status)" effect="plain">
                {{ baselineStatusLabel(row.baseline_status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="基线准确率" width="92">
            <template #default="{ row }">{{ rateText(row.baseline_accuracy) }}</template>
          </el-table-column>
          <el-table-column label="基线说明" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ row.baseline_note || '—' }}</template>
          </el-table-column>
          <el-table-column prop="created_at" label="执行时间" width="168" />
          <el-table-column label="操作" width="96">
            <template #default="{ row }">
              <el-button
                link
                type="primary"
                size="small"
                :disabled="selectedRunId === row.id"
                @click="loadRunDetail(row.id)"
              >
                查看详情
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </section>

    <!-- 沉淀回归用例（可修正期望口径）对话框 -->
    <el-dialog v-model="regressionDialog.visible" title="沉淀为回归用例（可修正期望口径）" width="640px">
      <div class="callout blue" style="margin-bottom: 12px">
        <span class="callout-icon"><AppIcon name="info" :size="15" /></span>
        <div class="callout-body">
          默认复制原点踩问答的查询计划作为期望；若原问答是反问 / 未识别 / 答错，请填写修复后应命中的口径、维度与时间范围，回归才能验证修复是否生效。
        </div>
      </div>
      <el-form label-width="120px" size="small">
        <el-form-item label="问题">
          <el-input :model-value="regressionDialog.question" disabled />
        </el-form-item>
        <el-form-item label="期望口径 ID">
          <el-input v-model="regressionDialog.metricId" placeholder="例如 m_case_volume" />
        </el-form-item>
        <el-form-item label="期望维度">
          <el-input
            v-model="regressionDialog.dimensionsText"
            placeholder="维度编码，逗号分隔，例如 region 或 region,dept；留空=不分组"
          />
        </el-form-item>
        <el-form-item label="期望时间范围">
          <el-input
            v-model="regressionDialog.timeRangeText"
            placeholder='JSON，例如 {"type":"last_month"}；留空=不限时间'
          />
        </el-form-item>
        <el-form-item label="期望粒度">
          <el-select v-model="regressionDialog.granularity" clearable placeholder="无" style="width: 180px">
            <el-option label="day（按天）" value="day" />
            <el-option label="month（按月）" value="month" />
            <el-option label="quarter（按季度）" value="quarter" />
            <el-option label="year（按年）" value="year" />
          </el-select>
        </el-form-item>
        <el-form-item label="期望 limit">
          <el-input v-model="regressionDialog.limitText" placeholder="留空=不限制；例如 5" />
        </el-form-item>
        <el-form-item label="期望排序">
          <el-select v-model="regressionDialog.sort" clearable placeholder="无" style="width: 220px">
            <el-option label="value_desc（按指标值降序）" value="value_desc" />
            <el-option label="value_asc（按指标值升序）" value="value_asc" />
          </el-select>
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="regressionDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="regressionDialog.saving" @click="confirmRegression">确认沉淀</el-button>
      </template>
    </el-dialog>

    <!-- 处理说明对话框 -->
    <el-dialog
      v-model="resolutionDialog.visible"
      :title="resolutionDialog.targetStatus === 'fixed' ? '标记已修复' : '驳回反馈'"
      width="520px"
    >
      <div class="muted" style="margin-bottom: 8px; line-height: 1.65">
        {{
          resolutionDialog.targetStatus === 'fixed'
            ? '请填写处理说明（已修订的口径 / 别名 / SQL 或回归结论）。'
            : '驳回（不是口径问题 / 不处理）必须填写处理说明。'
        }}
      </div>
      <el-input
        v-model="resolutionDialog.note"
        type="textarea"
        :rows="4"
        placeholder="处理说明 resolution_note"
      />
      <template #footer>
        <el-button @click="resolutionDialog.visible = false">取消</el-button>
        <el-button type="primary" :loading="resolving" @click="confirmResolution">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.eval-controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.provider-note {
  margin-bottom: 14px;
}

.result-empty {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 14px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius);
  color: var(--text-secondary);
  font-size: 13px;
  line-height: 1.6;
}

.result-empty .app-icon {
  flex: 0 0 auto;
  opacity: 0.7;
}

.eval-hero {
  display: flex;
  gap: 16px;
  align-items: stretch;
  flex-wrap: wrap;
  padding: 14px 16px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-subtle);
  margin-bottom: 12px;
}

.accuracy-block {
  flex: 0 0 auto;
  min-width: 180px;
  padding-right: 18px;
  border-right: 1px solid var(--border);
  display: flex;
  flex-direction: column;
  justify-content: center;
}

.accuracy-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary);
}

.accuracy-value {
  font-size: 40px;
  font-weight: 600;
  line-height: 1.15;
  letter-spacing: -0.02em;
  margin: 2px 0 4px;
}

.accuracy-value.good {
  color: var(--tag-green-fg);
}

.accuracy-value.warn {
  color: var(--tag-yellow-fg);
}

.accuracy-sub {
  font-size: 12.5px;
  color: var(--text-secondary);
}

.accuracy-sub strong {
  color: var(--text-primary);
  font-weight: 600;
}

.behavior-grid {
  flex: 1 1 300px;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 10px;
  min-width: 0;
}

.behavior-card {
  background: #fff;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 9px 11px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}

.behavior-top {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 6px;
}

.behavior-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary);
}

.behavior-count {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.behavior-track {
  height: 4px;
  border-radius: 99px;
  background: var(--bg-hover);
  overflow: hidden;
}

.behavior-bar {
  height: 100%;
  border-radius: 99px;
  background: #cb912f;
}

.behavior-bar.full {
  background: #448361;
}

.behavior-pct {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.eval-meta {
  display: flex;
  align-items: center;
  gap: 4px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--text-secondary);
  margin-bottom: 12px;
}

.eval-meta b {
  color: var(--text-primary);
  font-weight: 600;
}

.eval-meta .sep {
  opacity: 0.5;
  margin: 0 3px;
}

.baseline-note {
  margin-bottom: 12px;
}

.baseline-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 8px;
  margin-bottom: 12px;
}

.baseline-cell {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}

.baseline-k {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.baseline-v {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
}

.baseline-v.small {
  font-weight: 400;
  font-size: 12px;
  color: var(--text-secondary);
}

.result-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
  margin: 14px 0 8px;
}

.expand-box {
  padding: 2px 2px 4px;
}

.expand-title {
  font-weight: 600;
  margin-bottom: 6px;
  font-size: 12px;
  color: var(--text-secondary);
}

.mono-block {
  font-size: 12px;
  max-height: 180px;
  overflow: auto;
}

.mini-table {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  background: #fff;
}

.mini-table th {
  background: #fff;
  padding: 6px 10px;
}

.mini-table td {
  padding: 6px 10px;
  font-size: 12.5px;
}

/* ---------- Tabs ---------- */
.tabs {
  display: flex;
  align-items: center;
  gap: 4px;
  margin: 20px 0 12px;
  padding: 3px;
  border-radius: var(--radius);
  background: var(--bg-subtle);
  border: 1px solid var(--border);
  width: fit-content;
}

.tab-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 12px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 13px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease;
  line-height: 1.4;
}

.tab-btn:hover {
  color: var(--text-primary);
}

.tab-btn.is-active {
  background: #fff;
  color: var(--text-primary);
  font-weight: 600;
  box-shadow: var(--shadow-sm);
}

.tab-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  border-radius: 99px;
  background: var(--bg-hover);
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
}

.tab-btn.is-active .tab-count {
  background: var(--accent-soft);
  color: var(--tag-blue-fg);
}

.filters {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

/* ---------- 反馈卡片 ---------- */
.fb-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.fb-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px;
  background: #fff;
  transition: border-color 0.12s ease;
}

.fb-card:hover {
  border-color: #d8d7d4;
}

.fb-card.is-closed {
  background: #fcfcfb;
}

.fb-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.fb-head-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.fb-rating {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border-radius: 6px;
}

.fb-rating.is-down {
  background: var(--tag-red-bg);
  color: var(--tag-red-fg);
}

.fb-rating.is-up {
  background: var(--tag-green-bg);
  color: var(--tag-green-fg);
}

.fb-id {
  font-weight: 600;
  font-size: 13px;
  color: var(--text-primary);
}

.fb-qa {
  font-size: 12px;
}

.fb-question {
  margin: 8px 0 6px;
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.5;
}

.fb-fields {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 9px 11px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  border: 1px solid var(--border);
}

.fb-field {
  display: flex;
  gap: 10px;
  font-size: 13px;
  line-height: 1.65;
}

.fb-k {
  flex: 0 0 190px;
  font-size: 12px;
  color: var(--text-tertiary);
}

.fb-v {
  flex: 1 1 auto;
  min-width: 0;
  color: var(--text-primary);
  word-break: break-word;
}

.fb-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-wrap: wrap;
  margin-top: 10px;
  padding-top: 8px;
  border-top: 1px dashed var(--divider);
}

.fb-divider {
  width: 1px;
  height: 12px;
  background: var(--border);
  margin: 0 6px;
}

.ok {
  color: var(--tag-green-fg);
  font-weight: 600;
}

.bad {
  color: var(--tag-red-fg);
  font-weight: 600;
}

@media (max-width: 900px) {
  .baseline-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .accuracy-block {
    border-right: none;
    border-bottom: 1px solid var(--border);
    padding: 0 0 10px;
    width: 100%;
  }

  .fb-k {
    flex-basis: 120px;
  }
}
</style>
