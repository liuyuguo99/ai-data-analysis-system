<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import HelpTip from '../components/HelpTip.vue'
import Disclosure from '../components/Disclosure.vue'
import { clarifyReasonLabel } from '../lib/glossary'
import { errorMessage, getJson, postJson } from '../lib/api'
import { initChart, type EChartsOption } from '../lib/echarts'

/* ---------------- 类型（对应 docs/CONTRACT.md §5.2~§5.4） ---------------- */
interface NLQColumn {
  name: string
  label: string
  type?: string
  unit?: string | null
}
interface NLQTable {
  columns: NLQColumn[]
  rows: Record<string, any>[]
  row_count: number
  truncated: boolean
}
interface NLQChart {
  type: string
  x: string | null
  y: string | null
  title: string | null
}
interface NLQValidationCheck {
  name: string
  ok: boolean
  message: string
}
interface NLQValidation {
  non_empty: boolean
  row_count: number
  filter_satisfied: boolean
  ok: boolean
  checks: NLQValidationCheck[]
  elapsed_ms: number
  max_rows_applied: boolean
}
interface MetricDimension {
  code: string
  name: string
  field?: string
  label_field?: string | null
}
interface MetricFilter {
  field: string
  op: string
  value: any
  semantic?: string
}
interface MetricCard {
  id: string
  name: string
  aliases?: string[]
  definition?: string
  base_table?: string
  base_joins?: { table: string; on: string }[]
  dimensions?: MetricDimension[]
  filters?: MetricFilter[]
  time_field?: string | null
  formula?: string
  source_sql?: string
  source_tables?: string[]
  owner?: string
  status?: string
  unit?: string | null
  precision?: number | null
  version?: number
  change_note?: string | null
  updated_at?: string
}
interface ClarifyCandidate {
  metric_id: string
  name: string
  time_field?: string | null
  definition_summary?: string
  reason?: string
}
interface ExplanationTerm {
  term: string
  definition: string
  related_metric_ids?: string[]
  compare_with?: string[]
}
interface Explanation {
  terms: ExplanationTerm[]
  cited_metric_ids: string[]
  text: string
  citations: { source: string; ref: string }[]
}
interface NLQAnswer {
  id: number
  question: string
  mode?: string
  answer_type: 'answer' | 'clarification'
  intent: string
  parser: string
  plan_used?: any
  metric_cards: MetricCard[]
  summary: string
  table: NLQTable | null
  chart: NLQChart | null
  generated_sql: string | null
  validation: NLQValidation | null
  clarification: { question: string; reason: string; candidates: ClarifyCandidate[] } | null
  explanation: Explanation | null
  latency_ms: number
  feedback_status: string | null
  warnings: string[]
  created_at: string
  as_of_date?: string
}
interface HistoryItem {
  id: number
  question: string
  answer_type: string
  intent: string | null
  parser: string | null
  metric_ids: string[]
  summary: string
  latency_ms: number | null
  feedback_status: string | null
  created_at: string
}

/* ---------------- 状态 ---------------- */
type Mode = 'auto' | 'rule' | 'llm'
type ChartType = 'metric' | 'bar' | 'line' | 'pie' | 'table'

const route = useRoute()
const router = useRouter()

const question = ref('')
const mode = ref<Mode>('auto')
const asking = ref(false)
const askError = ref('')
const lastAsked = ref('')
const current = ref<NLQAnswer | null>(null)
const answerTop = ref<HTMLElement | null>(null)

const history = ref<HistoryItem[]>([])
const historyTotal = ref(0)
const historyLoading = ref(false)
const activeHistoryId = ref<number | null>(null)
const historyOpen = ref(false)

const chartType = ref<ChartType>('bar')
const chartEl = ref<HTMLDivElement | null>(null)
let chart: ReturnType<typeof initChart> | null = null

const openKeys = reactive({
  metric: false,
  sql: false,
  validation: false,
})

const fbLoading = ref(false)
const showDown = ref(false)
const errorType = ref('')
const note = ref('')
const correctValue = ref('')

const examples = [
  '上个月各区县的办件量是多少？',
  '今年按月办结量趋势',
  '上个月云河区的办件量是多少？',
  '上个月办了多少件？',
  '办件质效和绩效考核有什么区别？',
]

const errorTypeOptions = [
  { value: 'number_wrong', label: '数字不对' },
  { value: 'metric_wrong', label: '口径不对' },
  { value: 'misunderstood', label: '理解错问题' },
  { value: 'irrelevant', label: '答非所问' },
  { value: 'other', label: '其他' },
]

const intentLabel = computed(() => {
  const it = current.value?.intent
  if (it === 'ask_metric') return '问数'
  if (it === 'explain_concept') return '概念解释'
  if (it === 'other') return '其他'
  return it || ''
})

const parserLabel = computed(() => (current.value?.parser === 'llm' ? 'LLM' : '规则'))

const answerTypeLabel = computed(() => {
  if (!current.value) return ''
  if (current.value.answer_type === 'clarification') return '歧义反问'
  return current.value.explanation ? '概念解释' : '问数答案'
})

const valueColumn = computed<NLQColumn | null>(() => {
  const cols = current.value?.table?.columns || []
  return cols.find((c) => c.name === 'value') || null
})

/** 分组列数（按 plan 的维度数 + 是否有时间粒度；缺 plan 时按结果列兜底） */
const groupCount = computed(() => {
  const plan = current.value?.plan_used
  if (plan) {
    const dims = Array.isArray(plan.dimensions) ? plan.dimensions.length : 0
    return dims + (plan.granularity ? 1 : 0)
  }
  const cols = current.value?.table?.columns || []
  return cols.filter((c) => c.name !== 'value').length
})

/** 0 维 1 指标（单行单值）→ 指标卡 */
const isSingleValue = computed(() => {
  const tbl = current.value?.table
  if (!tbl || tbl.rows.length !== 1 || groupCount.value !== 0) return false
  return !tbl.columns.some((c) => c.name !== 'value')
})

/** 2+ 维 → 表格（不提供图形切换） */
const isMultiGroup = computed(() => groupCount.value >= 2)

const showCanvas = computed(
  () =>
    !!current.value?.table &&
    current.value.table.rows.length > 0 &&
    !isMultiGroup.value &&
    ['bar', 'line', 'pie'].includes(chartType.value),
)

const metricRawValue = computed(() => {
  const tbl = current.value?.table
  if (!tbl || tbl.rows.length !== 1) return null
  const v = tbl.rows[0]?.value
  return v === null || v === undefined ? null : v
})

const metricNumberText = computed(() => {
  const tbl = current.value?.table
  if (!tbl || tbl.rows.length !== 1) return ''
  if (metricRawValue.value === null) return '无有效数据'
  return String(metricRawValue.value)
})

const metricUnitText = computed(() => {
  if (metricRawValue.value === null) return ''
  return valueColumn.value?.unit || ''
})

const answerHeading = computed(() => {
  const c = current.value
  if (!c) return ''
  if (c.answer_type === 'clarification') return '需要先确认一下口径'
  if (c.explanation) {
    const terms = (c.explanation.terms || []).map((t) => t.term).filter(Boolean)
    if (terms.length >= 2) return `${terms.slice(0, 2).join(' · ')}`
    if (terms.length === 1) return terms[0]
    return c.question
  }
  return c.chart?.title || c.question
})

const showSummary = computed(() => {
  const c = current.value
  if (!c) return false
  if (c.answer_type === 'clarification') {
    return !!c.summary && c.summary !== c.clarification?.question
  }
  return !!c.summary
})

const metricTitleLine = computed(() => {
  const cards = current.value?.metric_cards || []
  if (!cards.length) return '无口径卡片'
  return cards.map((m) => `${m.name} · v${m.version ?? 1}`).join(' / ')
})

const filterText = (f: MetricFilter): string => {
  const v = Array.isArray(f.value) ? f.value.join('、') : f.value === null || f.value === undefined ? 'NULL' : String(f.value)
  return f.semantic || `${f.field} ${f.op} ${v}`
}

const formatCell = (val: any): string => {
  if (val === null || val === undefined) return '（空）'
  if (typeof val === 'number') return String(val)
  return String(val)
}

/* ---------------- 图表 ---------------- */
const CHART_PALETTE = ['#2383E2', '#0B6E99', '#448361', '#CB912F', '#D44C47', '#9065B0', '#7C8594', '#9F6B53']

function disposeChart() {
  if (chart) {
    try {
      chart.dispose()
    } catch {
      /* ignore */
    }
    chart = null
  }
}

function renderChart() {
  const ans = current.value
  const dom = chartEl.value
  // 图表块被 v-if 移除（如切换到概念解释/反问/加载中）时释放实例；仅 v-show 隐藏时保留实例
  if (chart && (!dom || chart.getDom() !== dom)) disposeChart()
  if (!showCanvas.value || !ans?.table || !dom) return
  const tbl = ans.table
  const colNames = tbl.columns.map((c) => c.name)
  const suggestedX = ans.chart?.x
  const xName =
    suggestedX && colNames.includes(suggestedX) && suggestedX !== 'value'
      ? suggestedX
      : colNames.find((n) => n !== 'value') || colNames[0]
  const yName = ans.chart?.y && colNames.includes(ans.chart.y) ? ans.chart.y : 'value'
  const categories = tbl.rows.map((r) => {
    const v = r[xName]
    return v === null || v === undefined || v === '' ? '（空）' : String(v)
  })
  const values = tbl.rows.map((r) => {
    const v = r[yName]
    const n = typeof v === 'number' ? v : Number(v)
    return Number.isFinite(n) ? n : null
  })
  const yCol = tbl.columns.find((c) => c.name === yName)
  const seriesName = (yCol?.label || '指标值') + (yCol?.unit ? `（${yCol.unit}）` : '')

  // 复用同一个 ECharts 实例平滑刷新（不反复 dispose/init，避免整块重建导致闪烁/白屏）
  if (!chart) chart = initChart(dom)
  const tooltipBase = {
    borderColor: '#E9E9E7',
    backgroundColor: '#ffffff',
    textStyle: { color: '#37352F', fontSize: 12 },
    extraCssText: 'box-shadow: 0 6px 20px rgba(15,15,15,.1); border-radius: 8px;',
  }
  let option: EChartsOption
  if (chartType.value === 'pie') {
    option = {
      tooltip: { trigger: 'item', formatter: '{b}: {c}（{d}%）', ...tooltipBase },
      legend: {
        type: 'scroll',
        bottom: 0,
        icon: 'circle',
        itemWidth: 8,
        itemHeight: 8,
        textStyle: { fontSize: 11.5, color: '#787774' },
      },
      color: CHART_PALETTE,
      series: [
        {
          name: seriesName,
          type: 'pie',
          radius: ['36%', '64%'],
          center: ['50%', '44%'],
          avoidLabelOverlap: true,
          itemStyle: { borderColor: '#ffffff', borderWidth: 2 },
          label: { formatter: '{b}  {c}', color: '#37352F', fontSize: 12 },
          labelLine: { lineStyle: { color: '#D6D5D2' } },
          data: categories.map((name, i) => ({ name, value: values[i] ?? 0 })),
        },
      ],
    }
  } else {
    const isLine = chartType.value === 'line'
    const isTimeAxis = colNames.includes('period') && xName === 'period'
    option = {
      tooltip: { trigger: 'axis', axisPointer: { type: isLine ? 'line' : 'shadow' }, ...tooltipBase },
      grid: { left: 58, right: 22, top: 44, bottom: isTimeAxis ? 34 : 58 },
      xAxis: {
        type: 'category',
        boundaryGap: !isLine,
        data: categories,
        axisTick: { show: false },
        axisLine: { lineStyle: { color: '#E9E9E7' } },
        axisLabel: {
          rotate: categories.length > 6 && !isTimeAxis ? 28 : 0,
          fontSize: 11,
          color: '#787774',
          hideOverlap: true,
        },
      },
      yAxis: {
        type: 'value',
        name: seriesName,
        nameTextStyle: { fontSize: 11, color: '#9B9A97', padding: [0, 0, 4, 0] },
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: '#9B9A97', fontSize: 11 },
        splitLine: { lineStyle: { color: '#F1F1EF' } },
      },
      color: CHART_PALETTE,
      series: [
        {
          name: seriesName,
          type: isLine ? 'line' : 'bar',
          smooth: isLine,
          symbol: isLine ? 'circle' : 'none',
          symbolSize: 6,
          lineStyle: isLine ? { width: 2.5 } : undefined,
          areaStyle: isLine ? { color: 'rgba(35,131,226,0.06)' } : undefined,
          barMaxWidth: 40,
          itemStyle: isLine
            ? { color: '#2383E2', borderColor: '#fff', borderWidth: 1.5 }
            : { color: '#2383E2', borderRadius: [5, 5, 0, 0] },
          data: values,
          label: categories.length <= 12 ? { show: true, position: 'top', fontSize: 10.5, color: '#787878' } : undefined,
        },
      ],
    }
  }
  chart.resize()
  chart.setOption(option, true)
}

function resizeChart() {
  chart?.resize()
}

/* ---------------- 交互 ---------------- */
function resetAnswerUi() {
  showDown.value = false
  errorType.value = ''
  note.value = ''
  correctValue.value = ''
  openKeys.metric = false
  openKeys.sql = false
  openKeys.validation = false
}

async function loadHistory() {
  historyLoading.value = true
  try {
    const res = await getJson<{ items: HistoryItem[]; total: number }>('/api/nlq/history?limit=30')
    history.value = res.items || []
    historyTotal.value = res.total ?? history.value.length
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    historyLoading.value = false
  }
}

async function ask(preset?: string) {
  if (asking.value) return
  if (preset !== undefined) question.value = preset
  const text = question.value.trim()
  if (!text) {
    ElMessage.warning('请输入问题')
    return
  }
  lastAsked.value = text
  askError.value = ''
  asking.value = true
  try {
    const ans = await postJson<NLQAnswer>('/api/nlq/ask', { question: text, mode: mode.value })
    current.value = ans
    activeHistoryId.value = ans.id
    resetAnswerUi()
    asking.value = false
    await loadHistory()
    await nextTick()
    renderChart()
    answerTop.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (e) {
    askError.value = errorMessage(e)
  } finally {
    asking.value = false
  }
}

function retryAsk() {
  if (!lastAsked.value) return
  question.value = lastAsked.value
  void ask()
}

function onComposerKeydown(e: KeyboardEvent) {
  if (e.key !== 'Enter') return
  if (e.isComposing || e.keyCode === 229) return
  if (e.shiftKey && !e.ctrlKey && !e.metaKey) return
  e.preventDefault()
  void ask()
}

async function askCandidate(c: ClarifyCandidate) {
  const base = (current.value?.question || '').trim()
  const q = base ? `按「${c.name}」口径：${base}` : `按「${c.name}」口径统计`
  await ask(q)
}

async function openHistory(item: HistoryItem) {
  try {
    const ans = await getJson<NLQAnswer>(`/api/nlq/${item.id}`)
    current.value = ans
    activeHistoryId.value = ans.id
    resetAnswerUi()
    question.value = ans.question
    historyOpen.value = false
    await nextTick()
    renderChart()
    answerTop.value?.scrollIntoView({ behavior: 'smooth', block: 'start' })
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

async function submitFeedback(rating: 'up' | 'down') {
  if (!current.value) return
  if (rating === 'down' && !errorType.value) {
    ElMessage.warning('点踩请先选择错误类型')
    return
  }
  fbLoading.value = true
  try {
    const payload: Record<string, any> = {
      qa_id: current.value.id,
      rating,
    }
    if (rating === 'down') {
      payload.error_type = errorType.value
      if (note.value.trim()) payload.note = note.value.trim()
      if (correctValue.value.trim()) payload.correct_value = correctValue.value.trim()
    }
    await postJson('/api/feedback', payload)
    if (current.value) current.value.feedback_status = rating
    ElMessage.success(rating === 'up' ? '感谢点赞反馈' : '已提交点踩反馈，等待处理')
    showDown.value = false
    errorType.value = ''
    note.value = ''
    correctValue.value = ''
    await loadHistory()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    fbLoading.value = false
  }
}

function startDown() {
  if (!current.value) return
  showDown.value = !showDown.value
}

watch(
  current,
  (ans) => {
    let suggested = ans?.chart?.type || 'bar'
    if (!['metric', 'bar', 'line', 'pie', 'table'].includes(suggested)) suggested = 'bar'
    if (isMultiGroup.value) suggested = 'table'
    if (isSingleValue.value && suggested !== 'table') suggested = 'metric'
    chartType.value = suggested as ChartType
  },
  { immediate: true },
)

watch(
  [current, chartType, asking],
  async () => {
    await nextTick()
    renderChart()
  },
  { deep: false },
)

// 从概览页示例问题跳转：/nlq?q=... 自动带入提问
watch(
  () => route.query.q,
  (q) => {
    if (typeof q === 'string' && q.trim()) {
      const text = q.trim()
      void router.replace({ path: '/nlq' })
      question.value = text
      void ask(text)
    }
  },
  { immediate: true },
)

onMounted(() => {
  window.addEventListener('resize', resizeChart)
  void loadHistory()
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', resizeChart)
  disposeChart()
})
</script>

<template>
  <div class="nlq-page">
    <PageHeader
      title="AI 问数"
      desc="用自然语言提问：答案先给结论，再给依据（口径卡片、生成 SQL、校验结果）；依据默认收起，需要时再展开复核。"
    >
      <template #title-extra>
        <HelpTip term="parser" />
      </template>
      <template #actions>
        <el-button @click="historyOpen = true">
          <AppIcon name="history" :size="15" style="margin-right: 6px" />历史记录
          <span v-if="historyTotal > 0" class="btn-count tabular">{{ historyTotal }}</span>
        </el-button>
      </template>
    </PageHeader>

    <!-- 提问区 -->
    <section class="composer">
      <textarea
        v-model="question"
        class="composer-input"
        rows="3"
        maxlength="500"
        placeholder="请输入中文问题，例如：上个月各区县的办件量是多少？"
        @keydown="onComposerKeydown"
      />
      <div class="composer-bar">
        <div class="composer-opts">
          <span class="composer-label">解析方式</span>
          <el-radio-group v-model="mode" size="small">
            <el-radio-button value="auto" title="自动：有模型优先 LLM，否则规则">自动</el-radio-button>
            <el-radio-button value="rule" title="规则模式：确定性规则解析，无模型可用">规则</el-radio-button>
            <el-radio-button value="llm" title="LLM 模式：需先在「设置」页配置模型">LLM</el-radio-button>
          </el-radio-group>
          <span class="tertiary composer-kbd">Enter 发送 · Shift+Enter 换行</span>
        </div>
        <button
          type="button"
          class="send-btn"
          :disabled="asking || !question.trim()"
          aria-label="提问"
          @click="ask()"
        >
          <span>{{ asking ? '分析中…' : '提问' }}</span>
          <AppIcon name="arrowUp" :size="15" :stroke-width="2" />
        </button>
      </div>
    </section>

    <div class="examples-row">
      <span class="examples-label">试试这样问</span>
      <button
        v-for="ex in examples"
        :key="ex"
        type="button"
        class="example-chip"
        :disabled="asking"
        @click="ask(ex)"
      >
        {{ ex }}
      </button>
    </div>

    <div v-if="askError" class="callout red ask-error">
      <span class="callout-icon"><AppIcon name="alert" :size="15" /></span>
      <div class="callout-body">
        <div class="callout-title">提问失败</div>
        <div class="callout-desc">{{ askError }}</div>
      </div>
      <el-button size="small" type="primary" plain @click="retryAsk">重试</el-button>
    </div>

    <!-- 加载中 -->
    <div v-if="asking" class="nlq-loading" role="status" aria-live="polite">
      <div class="loading-line">
        <span class="pulse-dot" />
        <span>正在分析问题…</span>
      </div>
      <div class="sk-line w-70" />
      <div class="sk-line w-95" />
      <div class="sk-block" />
    </div>

    <!-- 空状态引导 -->
    <div v-else-if="!current" class="nlq-guide">
      <div class="guide-item">
        <span class="guide-ic blue"><AppIcon name="chart" :size="16" /></span>
        <div>
          <div class="guide-t">问数</div>
          <div class="guide-d">用自然语言取数；答案附口径依据、生成 SQL 与校验结果。</div>
        </div>
      </div>
      <div class="guide-item">
        <span class="guide-ic purple"><AppIcon name="book" :size="16" /></span>
        <div>
          <div class="guide-t">概念解释</div>
          <div class="guide-d">问「A 和 B 有什么区别」「什么是网办率？」，不执行 SQL。</div>
        </div>
      </div>
      <div class="guide-item">
        <span class="guide-ic yellow"><AppIcon name="help" :size="16" /></span>
        <div>
          <div class="guide-t">歧义反问</div>
          <div class="guide-d">命中多个口径时先反问候选口径，不猜测、不执行 SQL。</div>
        </div>
      </div>
    </div>

    <!-- 当前答案 -->
    <article
      v-else
      ref="answerTop"
      class="answer-article"
      :class="{ 'is-explain': !!current.explanation, 'is-clarify': !!current.clarification }"
    >
      <div class="answer-eyebrow">
        <div class="answer-question">{{ current.question }}</div>
        <div class="answer-tags">
          <el-tag size="small" :type="current.parser === 'llm' ? 'success' : 'info'" effect="plain">
            {{ parserLabel }}解析
          </el-tag>
          <el-tag size="small" :type="current.answer_type === 'clarification' ? 'warning' : 'success'" effect="plain">
            {{ answerTypeLabel }}
          </el-tag>
          <el-tag v-if="intentLabel && intentLabel !== answerTypeLabel" size="small" type="info" effect="plain">
            {{ intentLabel }}
          </el-tag>
        </div>
      </div>

      <h2 class="answer-heading">{{ answerHeading }}</h2>
      <div v-if="showSummary" class="summary-block answer-summary">{{ current.summary }}</div>
      <div class="answer-meta">
        #{{ current.id }} · {{ current.created_at }} · {{ current.latency_ms }} ms
        <span v-if="current.as_of_date"> · 基准日 {{ current.as_of_date }}</span>
      </div>

      <div
        v-for="(w, i) in current.warnings || []"
        :key="i"
        class="warning-line"
        style="margin-bottom: 8px"
      >
        <AppIcon name="alert" :size="13" />
        <span>{{ w }}</span>
      </div>

      <!-- 歧义反问 -->
      <div v-if="current.clarification" class="clarification-card">
        <div class="clarify-eyebrow">
          <AppIcon name="help" :size="14" />
          歧义反问 · {{ clarifyReasonLabel(current.clarification.reason) }}
        </div>
        <div class="clarify-question">{{ current.clarification.question }}</div>
        <div class="clarify-note">
          未执行 SQL，不做猜测。请选择一个候选口径继续提问，或在上方输入更明确的问法（例如指明「受理时间 / 办结时间」或具体口径名称）。
        </div>
        <div v-if="current.clarification.candidates.length" class="candidate-grid">
          <button
            v-for="c in current.clarification.candidates"
            :key="c.metric_id"
            type="button"
            class="candidate-option"
            :disabled="asking"
            :title="`按「${c.name}」口径重新提问`"
            @click="askCandidate(c)"
          >
            <span class="candidate-main">
              <span class="candidate-name">
                {{ c.name }}
                <span class="soft-tag">{{ c.metric_id }}</span>
                <span v-if="c.time_field" class="soft-tag">{{ c.time_field }}</span>
              </span>
              <span v-if="c.reason" class="candidate-reason">{{ c.reason }}</span>
              <span v-if="c.definition_summary" class="candidate-def">{{ c.definition_summary }}</span>
            </span>
            <span class="candidate-go">按此口径提问 <AppIcon name="arrowRight" :size="13" /></span>
          </button>
        </div>
        <div v-else class="tertiary" style="margin-top: 8px">
          没有可选的候选口径：可换个说法，或补充想查询的口径（如 办件量、办结量、超期率、按期办结率 等）。
        </div>
      </div>

      <!-- 概念解释 -->
      <div v-if="current.explanation" class="explain-terms">
        <div v-for="t in current.explanation.terms" :key="t.term" class="term-card">
          <div class="term-head">
            <span class="term-name">{{ t.term }}</span>
            <span v-if="t.compare_with && t.compare_with.length" class="tertiary">
              对比：{{ t.compare_with.join('、') }}
            </span>
          </div>
          <div class="term-def">{{ t.definition }}</div>
        </div>
        <div class="citations">
          <span class="section-label">引用来源</span>
          <el-tag
            v-for="(c, i) in current.explanation.citations"
            :key="i"
            size="small"
            :type="c.source === 'glossary' ? 'info' : 'success'"
            effect="plain"
          >
            {{ c.source === 'glossary' ? '术语' : '口径' }} · {{ c.ref }}
          </el-tag>
        </div>
      </div>

      <!-- 主视觉（图表 / 指标卡 / 2+ 维提示） -->
      <div v-if="current.table" class="chart-wrap visual-block">
        <div class="visual-head">
          <div class="section-label">
            {{ isSingleValue ? '指标卡' : isMultiGroup ? '结果视图' : '图表' }}
            <span v-if="current.chart?.title" class="visual-title">· {{ current.chart.title }}</span>
          </div>
          <el-radio-group v-if="!isMultiGroup" v-model="chartType" size="small">
            <template v-if="isSingleValue">
              <el-radio-button value="metric">指标卡</el-radio-button>
              <el-radio-button value="table">仅表格</el-radio-button>
            </template>
            <template v-else>
              <el-radio-button value="bar">柱状图</el-radio-button>
              <el-radio-button value="line">折线图</el-radio-button>
              <el-radio-button value="pie">饼图</el-radio-button>
              <el-radio-button value="table">仅表格</el-radio-button>
            </template>
          </el-radio-group>
        </div>

        <div v-if="isMultiGroup" class="table-hint">
          结果包含多个分组维度（{{ groupCount }} 个），按规范以表格展示，完整结果见下方表格。
        </div>
        <div v-else-if="chartType === 'metric'" class="metric-tile">
          <div class="metric-label">
            {{ valueColumn?.label || '指标值' }}
            <span v-if="current.chart?.title"> · {{ current.chart.title }}</span>
          </div>
          <div class="metric-number tabular">
            {{ metricNumberText }}
            <span v-if="metricUnitText" class="metric-unit">{{ metricUnitText }}</span>
          </div>
          <div class="metric-caption">
            {{ current.plan_used?.metric_name || valueColumn?.label || '' }}
            <span v-if="current.chart?.title"> · {{ current.chart.title }}</span>
          </div>
        </div>
        <div v-else-if="chartType === 'table'" class="table-hint">当前以表格查看，完整结果见下方表格。</div>
        <div v-else-if="current.table.rows.length === 0" class="table-hint">查询结果为空，暂无可视化数据。</div>
        <div v-show="showCanvas" ref="chartEl" class="chart-canvas"></div>
      </div>

      <!-- 数据表（始终可见） -->
      <div v-if="current.table" class="result-block">
        <div class="result-head-row">
          <div class="section-label">
            查询结果 · {{ current.table.row_count }} 行
            <el-tag v-if="current.table.truncated" size="small" type="warning" effect="plain">已截断</el-tag>
          </div>
          <span class="tertiary">{{ isMultiGroup ? '多个分组维度，以表格为主体' : '结果表格始终可见' }}</span>
        </div>
        <div class="result-table-wrap">
          <table class="result-table">
            <thead>
              <tr>
                <th
                  v-for="col in current.table.columns"
                  :key="col.name"
                  :class="{ num: col.type === 'number' || col.type === 'integer' }"
                >
                  {{ col.unit ? `${col.label}（${col.unit}）` : col.label }}
                </th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, ri) in current.table.rows" :key="ri">
                <td
                  v-for="col in current.table.columns"
                  :key="col.name"
                  :class="{ num: col.type === 'number' || col.type === 'integer', tabular: true }"
                >
                  {{ formatCell(row[col.name]) }}
                </td>
              </tr>
              <tr v-if="current.table.rows.length === 0">
                <td :colspan="current.table.columns.length" class="empty-cell">查询结果为空</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <!-- 依据区（默认全部收起） -->
      <div
        v-if="(current.metric_cards || []).length || current.generated_sql || current.validation"
        class="evidence-block"
      >
        <div class="evidence-head">
          <span class="section-label">依据 <HelpTip term="credential" /></span>
          <span class="tertiary">默认收起 · 展开可复核口径卡片、生成 SQL 与校验结果</span>
        </div>

        <Disclosure v-if="(current.metric_cards || []).length" v-model:open="openKeys.metric">
          <template #title>口径依据（{{ metricTitleLine }}）</template>
          <template #meta>{{ (current.metric_cards || []).length }} 张口径卡片</template>
          <div class="metric-cards">
            <div v-for="m in current.metric_cards" :key="m.id" class="metric-card">
              <div class="metric-card-eyebrow">
                口径卡片（背景口径）<HelpTip term="context_metric" />
              </div>
              <div class="metric-head">
                <div class="metric-head-left">
                  <span class="metric-name">{{ m.name }}</span>
                  <el-tag size="small" effect="plain">{{ m.id }}</el-tag>
                  <el-tag size="small" type="success" effect="plain">v{{ m.version ?? 1 }}</el-tag>
                  <el-tag v-if="m.status === 'active'" size="small" effect="plain">生效中</el-tag>
                </div>
                <div class="tertiary">
                  负责人：{{ m.owner || '-' }}
                  <span v-if="m.unit"> · 单位：{{ m.unit }}</span>
                  <span v-if="m.precision !== null && m.precision !== undefined"> · 精度：{{ m.precision }}</span>
                </div>
              </div>
              <div class="metric-def">{{ m.definition }}</div>
              <div v-if="m.aliases && m.aliases.length" class="metric-line">
                <span class="metric-k">别名</span>
                <span class="metric-tags">
                  <el-tag v-for="a in m.aliases" :key="a" size="small" type="info" effect="plain">{{ a }}</el-tag>
                </span>
              </div>
              <div class="metric-grid">
                <div><span class="metric-k">主表</span><code>{{ m.base_table || '-' }}</code></div>
                <div><span class="metric-k">时间字段</span><code>{{ m.time_field || '-' }}</code></div>
                <div><span class="metric-k">聚合公式</span><code>{{ m.formula || '-' }}</code></div>
                <div v-if="m.change_note"><span class="metric-k">版本说明</span>{{ m.change_note }}</div>
              </div>
              <div v-if="m.source_tables && m.source_tables.length" class="metric-line">
                <span class="metric-k">来源表</span>
                <span class="metric-tags">
                  <el-tag v-for="t in m.source_tables" :key="t" size="small" type="info" effect="plain">{{ t }}</el-tag>
                </span>
              </div>
              <div v-if="(m.dimensions || []).length" class="metric-line">
                <span class="metric-k">可用维度</span>
                <span class="metric-tags">
                  <el-tag v-for="d in m.dimensions" :key="d.code" size="small" effect="plain">
                    {{ d.code }}（{{ d.name }}）
                  </el-tag>
                </span>
              </div>
              <div v-if="(m.filters || []).length" class="metric-line">
                <span class="metric-k">固定过滤</span>
                <span class="metric-tags">
                  <el-tag v-for="(f, i) in m.filters" :key="i" size="small" type="warning" effect="plain">
                    {{ filterText(f) }}
                  </el-tag>
                </span>
              </div>
              <div v-if="m.source_sql" class="metric-sql">
                <div class="metric-k" style="margin-bottom: 4px">参考 SQL source_sql（仅供审计）</div>
                <pre class="code-block">{{ m.source_sql }}</pre>
              </div>
            </div>
          </div>
        </Disclosure>

        <Disclosure v-if="current.generated_sql" v-model:open="openKeys.sql">
          <template #title>生成 SQL</template>
          <template #meta>确定性编译器 · 只读 SELECT</template>
          <pre class="code-block sql-block">{{ current.generated_sql }}</pre>
          <div class="hint" style="margin-top: 8px">
            由确定性编译器按口径结构组装（固定过滤强制注入、维度 LEFT JOIN），经只读护栏执行；LLM 不写 SQL、不算数。
          </div>
        </Disclosure>

        <Disclosure v-if="current.validation" v-model:open="openKeys.validation">
          <template #title>校验结果（{{ current.validation.ok ? '通过' : '未通过' }}）</template>
          <template #meta>耗时 {{ current.validation.elapsed_ms }} ms · 结果 {{ current.validation.row_count }} 行</template>
          <div class="validation-summary">
            <span class="v-chip" :class="current.validation.non_empty ? 'ok' : 'bad'">
              非空：{{ current.validation.non_empty ? '是' : '否' }}
            </span>
            <span class="v-chip">结果行数：{{ current.validation.row_count }}</span>
            <span class="v-chip" :class="current.validation.filter_satisfied ? 'ok' : 'bad'">
              固定过滤注入：{{ current.validation.filter_satisfied ? '是' : '否' }}
            </span>
            <span class="v-chip">耗时：{{ current.validation.elapsed_ms }} ms</span>
            <span v-if="current.validation.max_rows_applied" class="v-chip warn">已按 max_rows 截断</span>
          </div>
          <div class="check-list">
            <div v-for="c in current.validation.checks" :key="c.name" class="check-row">
              <span class="check-mark" :class="c.ok ? 'ok' : 'bad'">
                <AppIcon :name="c.ok ? 'check' : 'close'" :size="12" :stroke-width="2.2" />
              </span>
              <code class="check-name">{{ c.name }}</code>
              <span class="check-msg">{{ c.message }}</span>
            </div>
          </div>
        </Disclosure>
      </div>

      <!-- 反馈行 -->
      <div class="answer-feedback">
        <div class="fb-row">
          <span class="fb-q">这个回答有帮助吗？</span>
          <button
            type="button"
            class="fb-btn"
            :class="{ 'is-up': current.feedback_status === 'up' }"
            :disabled="fbLoading"
            @click="submitFeedback('up')"
          >
            <AppIcon name="thumbsUp" :size="14" /> 有帮助
          </button>
          <button
            type="button"
            class="fb-btn"
            :class="{ 'is-down': current.feedback_status === 'down' || showDown }"
            :disabled="fbLoading"
            @click="startDown"
          >
            <AppIcon name="thumbsDown" :size="14" /> 有问题
          </button>
          <span v-if="current.feedback_status" class="fb-status">
            已反馈：{{ current.feedback_status === 'up' ? '👍 有帮助' : '👎 有问题' }} · 可在「反馈与评测」跟踪处理进度
          </span>
        </div>

        <div v-if="showDown" class="down-form">
          <div class="down-title">告诉我们哪里不对（点踩会进入「反馈与评测」待修复列表）</div>
          <el-select v-model="errorType" placeholder="请选择错误类型（必填）" size="small" style="width: 240px">
            <el-option v-for="opt in errorTypeOptions" :key="opt.value" :label="opt.label" :value="opt.value" />
          </el-select>
          <el-input
            v-model="note"
            type="textarea"
            :rows="2"
            size="small"
            placeholder="问题说明（可选）：例如办件量口径不对，应排除已退回"
            style="margin-top: 8px"
          />
          <el-input
            v-model="correctValue"
            size="small"
            placeholder="正确值 / 期望口径（可选）"
            style="margin-top: 8px"
          />
          <div style="margin-top: 10px; display: flex; gap: 8px; align-items: center">
            <el-button type="primary" size="small" :loading="fbLoading" @click="submitFeedback('down')">
              提交点踩反馈
            </el-button>
            <el-button size="small" @click="showDown = false">取消</el-button>
            <span class="tertiary">错误类型必填；说明与正确值可选</span>
          </div>
        </div>
      </div>
    </article>

    <!-- 历史记录抽屉 -->
    <el-drawer v-model="historyOpen" title="历史记录" size="420px" destroy-on-close>
      <div class="history-drawer">
        <div class="history-drawer-head">
          <span class="muted">共 {{ historyTotal }} 条 · 点击任意记录回看完整答案（含口径卡片、SQL 与校验结果）</span>
          <el-button size="small" :loading="historyLoading" @click="loadHistory">
            <AppIcon name="refresh" :size="14" style="margin-right: 4px" />刷新
          </el-button>
        </div>
        <div v-if="history.length" class="history-list">
          <button
            v-for="item in history"
            :key="item.id"
            type="button"
            class="history-item"
            :class="{ 'is-active': activeHistoryId === item.id }"
            @click="openHistory(item)"
          >
            <div class="history-item-top">
              <span
                class="soft-tag"
                :class="item.answer_type === 'clarification' ? 'yellow' : item.intent === 'explain_concept' ? 'purple' : 'blue'"
              >
                {{ item.answer_type === 'clarification' ? '反问' : item.intent === 'explain_concept' ? '解释' : '问数' }}
              </span>
              <span class="soft-tag">{{ item.parser === 'llm' ? 'LLM' : '规则' }}</span>
              <span v-if="item.feedback_status === 'up'" title="已点赞">👍</span>
              <span v-else-if="item.feedback_status === 'down'" title="已点踩">👎</span>
              <span class="tertiary tabular" style="margin-left: auto">#{{ item.id }} · {{ item.created_at }}</span>
            </div>
            <div class="history-q">{{ item.question }}</div>
            <div class="history-summary">{{ item.summary }}</div>
            <div v-if="item.metric_ids && item.metric_ids.length" class="history-metrics mono">
              {{ item.metric_ids.join('、') }}
            </div>
          </button>
        </div>
        <div v-else class="history-empty muted">
          {{ historyLoading ? '加载中…' : '暂无历史问答：在上方输入问题或点示例问题开始第一次提问。' }}
        </div>
      </div>
    </el-drawer>
  </div>
</template>

<style scoped>
.nlq-page {
  padding-bottom: 24px;
}

.btn-count {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 18px;
  height: 18px;
  padding: 0 5px;
  margin-left: 6px;
  border-radius: 99px;
  background: var(--bg-hover);
  color: var(--text-secondary);
  font-size: 11px;
  font-weight: 600;
}

/* ---------- 提问区 ---------- */
.composer {
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-xl);
  background: #fff;
  box-shadow: var(--shadow-sm);
  padding: 12px 14px 10px;
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}

.composer:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px var(--accent-ring);
}

.composer-input {
  display: block;
  width: 100%;
  min-height: 76px;
  resize: vertical;
  border: none;
  outline: none;
  background: transparent;
  color: var(--text-primary);
  font-family: var(--font-sans);
  font-size: 15.5px;
  line-height: 1.7;
  padding: 2px 2px 6px;
}

.composer-input::placeholder {
  color: var(--text-tertiary);
}

.composer-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding-top: 8px;
  border-top: 1px solid var(--divider);
}

.composer-opts {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.composer-label {
  font-size: 12px;
  color: var(--text-tertiary);
}

.composer-kbd {
  font-size: 11.5px;
}

.send-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 32px;
  padding: 0 12px 0 14px;
  border: none;
  border-radius: var(--radius-sm);
  background: var(--accent);
  color: #fff;
  font-family: inherit;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.12s ease, opacity 0.12s ease;
  box-shadow: 0 1px 2px rgba(35, 131, 226, 0.2);
}

.send-btn:hover {
  background: var(--accent-hover);
}

.send-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.examples-row {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 10px;
}

.examples-label {
  font-size: 12px;
  color: var(--text-tertiary);
  margin-right: 2px;
}

.example-chip {
  border: 1px solid var(--border);
  border-radius: 99px;
  background: #fff;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 12.5px;
  line-height: 1.5;
  padding: 4px 10px;
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease, border-color 0.12s ease;
}

.example-chip:hover:not(:disabled) {
  background: var(--bg-subtle);
  color: var(--text-primary);
  border-color: var(--border-strong);
}

.example-chip:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}

.ask-error {
  margin-top: 14px;
  align-items: center;
}

/* ---------- 加载中 ---------- */
.nlq-loading {
  margin-top: 26px;
  padding: 4px 2px;
}

.loading-line {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  font-size: 13.5px;
  color: var(--text-secondary);
  margin-bottom: 14px;
}

.pulse-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: var(--accent);
  animation: pulse 1.1s ease-in-out infinite;
}

@keyframes pulse {
  0%,
  100% {
    opacity: 0.35;
    transform: scale(0.85);
  }
  50% {
    opacity: 1;
    transform: scale(1);
  }
}

.sk-line {
  height: 12px;
  border-radius: 6px;
  background: linear-gradient(90deg, #f1f1ef 25%, #f7f6f3 50%, #f1f1ef 75%);
  background-size: 200% 100%;
  animation: shimmer 1.4s ease infinite;
  margin-bottom: 10px;
}

.sk-line.w-70 {
  width: 66%;
}

.sk-line.w-95 {
  width: 92%;
}

.sk-block {
  height: 150px;
  border-radius: var(--radius);
  background: linear-gradient(90deg, #f1f1ef 25%, #f7f6f3 50%, #f1f1ef 75%);
  background-size: 200% 100%;
  animation: shimmer 1.4s ease infinite;
  margin-top: 16px;
}

@keyframes shimmer {
  0% {
    background-position: 200% 0;
  }
  100% {
    background-position: -200% 0;
  }
}

/* ---------- 空状态引导 ---------- */
.nlq-guide {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin-top: 26px;
}

.guide-item {
  display: flex;
  align-items: flex-start;
  gap: 10px;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #fcfcfb;
}

.guide-ic {
  width: 28px;
  height: 28px;
  border-radius: 7px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  background: var(--bg-subtle);
  color: var(--text-secondary);
}

.guide-ic.blue {
  background: var(--tag-blue-bg);
  color: var(--tag-blue-fg);
}

.guide-ic.purple {
  background: var(--tag-purple-bg);
  color: var(--tag-purple-fg);
}

.guide-ic.yellow {
  background: var(--tag-yellow-bg);
  color: var(--tag-yellow-fg);
}

.guide-t {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.5;
}

.guide-d {
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
}

/* ---------- 答案主体 ---------- */
.answer-article {
  margin-top: 26px;
  scroll-margin-top: 20px;
}

.answer-eyebrow {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.answer-question {
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.6;
  padding-top: 3px;
}

.answer-tags {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.answer-heading {
  margin: 8px 0 10px;
  font-size: 22px;
  font-weight: 600;
  letter-spacing: -0.012em;
  line-height: 1.4;
  color: var(--text-primary);
}

.answer-summary {
  font-size: 15.5px;
  line-height: 1.72;
  color: var(--text-primary);
  white-space: pre-wrap;
  word-break: break-word;
}

.answer-article.is-explain .answer-summary {
  font-size: 15.5px;
  line-height: 1.8;
}

.answer-meta {
  margin-top: 8px;
  font-size: 12px;
  color: var(--text-tertiary);
  font-variant-numeric: tabular-nums;
}

/* ---------- 歧义反问 ---------- */
.clarification-card {
  margin-top: 18px;
  padding: 16px 18px;
  border: 1px solid #efe2ba;
  border-radius: var(--radius);
  background: #fdfaf1;
}

.clarify-eyebrow {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  font-weight: 600;
  color: var(--tag-yellow-fg);
}

.clarify-question {
  margin-top: 6px;
  font-size: 17px;
  font-weight: 600;
  line-height: 1.55;
  color: var(--text-primary);
}

.clarify-note {
  margin-top: 6px;
  font-size: 13px;
  line-height: 1.7;
  color: #7c543f;
}

.candidate-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: 10px;
  margin-top: 12px;
}

.candidate-option {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  justify-content: space-between;
  gap: 10px;
  text-align: left;
  padding: 12px 13px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #fff;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 0.12s ease, box-shadow 0.12s ease;
}

.candidate-option:hover:not(:disabled) {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-ring);
}

.candidate-option:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.candidate-main {
  display: flex;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.candidate-name {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.candidate-reason {
  font-size: 12.5px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.candidate-def {
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-tertiary);
}

.candidate-go {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 12px;
  font-weight: 600;
  color: var(--accent);
}

/* ---------- 概念解释 ---------- */
.explain-terms {
  margin-top: 18px;
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.term-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px;
  background: #fcfcfb;
}

.term-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 4px;
}

.term-name {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.term-def {
  font-size: 13.5px;
  line-height: 1.75;
  color: var(--text-primary);
}

.citations {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  padding-top: 4px;
}

/* ---------- 主视觉 ---------- */
.visual-block {
  margin-top: 20px;
}

.visual-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.visual-title {
  font-weight: 400;
  color: var(--text-tertiary);
}

.chart-canvas {
  width: 100%;
  height: 340px;
  margin-top: 4px;
}

.table-hint {
  padding: 14px 16px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius);
  background: #fcfcfb;
  font-size: 13px;
  color: var(--text-secondary);
  line-height: 1.65;
}

.metric-tile {
  padding: 26px 24px 22px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #fcfcfb;
}

.metric-label {
  font-size: 13px;
  color: var(--text-secondary);
}

.metric-number {
  font-size: 44px;
  font-weight: 600;
  line-height: 1.15;
  letter-spacing: -0.02em;
  color: var(--text-primary);
  margin: 6px 0 8px;
  word-break: break-all;
}

.metric-unit {
  font-size: 16px;
  font-weight: 500;
  color: var(--text-secondary);
  margin-left: 6px;
  letter-spacing: 0;
}

.metric-caption {
  font-size: 12.5px;
  color: var(--text-tertiary);
}

/* ---------- 数据表 ---------- */
.result-block {
  margin-top: 20px;
}

.result-head-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.result-table-wrap {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: auto;
  max-height: 360px;
  background: #fff;
}

.result-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}

.result-table th {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--bg-subtle);
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
  text-align: left;
  padding: 8px 12px;
  border-bottom: 1px solid var(--border);
  white-space: nowrap;
}

.result-table td {
  padding: 8px 12px;
  border-bottom: 1px solid var(--divider);
  color: var(--text-primary);
  line-height: 1.5;
}

.result-table tbody tr:last-child td {
  border-bottom: none;
}

.result-table tbody tr:hover td {
  background: #f7f7f5;
}

.result-table .num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

.result-table .empty-cell {
  text-align: center;
  color: var(--text-tertiary);
  padding: 18px;
}

/* ---------- 依据区 ---------- */
.evidence-block {
  margin-top: 24px;
  padding-top: 16px;
  border-top: 1px solid var(--divider);
}

.evidence-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.metric-cards {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-top: 10px;
}

.metric-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px;
  background: #fcfcfb;
}

.metric-card-eyebrow {
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-tertiary);
  letter-spacing: 0.03em;
  margin-bottom: 4px;
}

.metric-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.metric-head-left {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.metric-name {
  font-size: 15px;
  font-weight: 600;
  color: var(--text-primary);
}

.metric-def {
  margin-top: 8px;
  line-height: 1.75;
  font-size: 13.5px;
  color: var(--text-primary);
  white-space: pre-wrap;
  word-break: break-word;
}

.metric-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 6px 16px;
  margin-top: 10px;
  font-size: 12.5px;
}

.metric-grid > div {
  display: flex;
  align-items: baseline;
  gap: 6px;
  flex-wrap: wrap;
  min-width: 0;
}

.metric-grid code,
.metric-line code {
  background: #fff;
  border: 1px solid var(--border);
  padding: 0 4px;
  border-radius: 3px;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-primary);
}

.metric-line {
  display: flex;
  align-items: baseline;
  gap: 6px;
  flex-wrap: wrap;
  margin-top: 8px;
  font-size: 12.5px;
}

.metric-k {
  flex: 0 0 auto;
  font-size: 11.5px;
  font-weight: 600;
  color: var(--text-tertiary);
  margin-right: 2px;
}

.metric-tags {
  display: inline-flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.metric-sql {
  margin-top: 10px;
}

.metric-sql .code-block {
  font-size: 12px;
  max-height: 200px;
  overflow: auto;
  background: #fff;
}

.sql-block {
  font-size: 13px;
  line-height: 1.7;
  max-height: 320px;
  overflow: auto;
  background: #fbfbfa;
}

.validation-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  padding: 10px 0 8px;
}

.v-chip {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 8px;
  border-radius: 5px;
  background: var(--bg-subtle);
  border: 1px solid var(--border);
  color: var(--text-secondary);
  font-size: 12px;
  font-weight: 500;
}

.v-chip.ok {
  background: var(--tag-green-bg);
  border-color: transparent;
  color: var(--tag-green-fg);
}

.v-chip.bad {
  background: var(--tag-red-bg);
  border-color: transparent;
  color: var(--tag-red-fg);
}

.v-chip.warn {
  background: var(--tag-yellow-bg);
  border-color: transparent;
  color: var(--tag-yellow-fg);
}

.check-list {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  background: #fff;
}

.check-row {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 8px 11px;
  border-bottom: 1px solid var(--divider);
  font-size: 12.5px;
  line-height: 1.6;
}

.check-row:last-child {
  border-bottom: none;
}

.check-mark {
  flex: 0 0 auto;
  width: 17px;
  height: 17px;
  margin-top: 1px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}

.check-mark.ok {
  background: var(--tag-green-bg);
  color: var(--tag-green-fg);
}

.check-mark.bad {
  background: var(--tag-red-bg);
  color: var(--tag-red-fg);
}

.check-name {
  flex: 0 0 auto;
  font-family: var(--font-mono);
  font-size: 12px;
  color: var(--text-primary);
  background: var(--bg-subtle);
  padding: 0 5px;
  border-radius: 3px;
  line-height: 1.7;
}

.check-msg {
  color: var(--text-secondary);
  min-width: 0;
  word-break: break-word;
}

/* ---------- 反馈行 ---------- */
.answer-feedback {
  margin-top: 26px;
  padding-top: 16px;
  border-top: 1px solid var(--divider);
}

.fb-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.fb-q {
  font-size: 13px;
  color: var(--text-secondary);
  margin-right: 2px;
}

.fb-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 30px;
  padding: 0 10px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: #fff;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 12.5px;
  font-weight: 500;
  cursor: pointer;
  transition: background 0.12s ease, border-color 0.12s ease, color 0.12s ease;
}

.fb-btn:hover:not(:disabled) {
  background: var(--bg-subtle);
  color: var(--text-primary);
}

.fb-btn.is-up {
  background: var(--tag-green-bg);
  border-color: transparent;
  color: var(--tag-green-fg);
}

.fb-btn.is-down {
  background: var(--tag-red-bg);
  border-color: transparent;
  color: var(--tag-red-fg);
}

.fb-btn:disabled {
  opacity: 0.6;
  cursor: not-allowed;
}

.fb-status {
  font-size: 12px;
  color: var(--text-tertiary);
  margin-left: 4px;
}

.down-form {
  margin-top: 12px;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-subtle);
}

.down-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 8px;
}

/* ---------- 历史抽屉 ---------- */
.history-drawer {
  display: flex;
  flex-direction: column;
  gap: 10px;
}

.history-drawer-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
}

.history-drawer-head .muted {
  flex: 1 1 200px;
  font-size: 12.5px;
  line-height: 1.6;
}

.history-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.history-item {
  display: flex;
  flex-direction: column;
  gap: 4px;
  width: 100%;
  text-align: left;
  padding: 10px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #fff;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 0.12s ease, background 0.12s ease;
}

.history-item:hover {
  background: var(--bg-subtle);
  border-color: #d8d7d4;
}

.history-item.is-active {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-ring);
}

.history-item-top {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
  font-size: 12px;
}

.history-q {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.5;
  word-break: break-word;
}

.history-summary {
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.history-metrics {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.history-empty {
  padding: 30px 8px;
  text-align: center;
  line-height: 1.7;
}

/* ---------- 响应式 ---------- */
@media (max-width: 820px) {
  .nlq-guide {
    grid-template-columns: 1fr;
  }

  .composer-kbd {
    display: none;
  }
}
</style>
