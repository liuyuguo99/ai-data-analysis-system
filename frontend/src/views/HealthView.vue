<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import HelpTip from '../components/HelpTip.vue'
import EmptyState from '../components/EmptyState.vue'
import { buildQuery, delJson, errorMessage, getJson, postJson, putJson } from '../lib/api'
import { initChart, type EChartsOption } from '../lib/echarts'

interface HealthRule {
  id: string
  name: string
  table: string
  column: string | null
  rule_type: string
  threshold: number | null
  params: Record<string, unknown>
  severity: string
  enabled: boolean
  is_default: boolean
  description: string
  created_at: string
  updated_at: string
}

interface RunSummary {
  id: number
  status: string
  started_at: string
  finished_at: string | null
  duration_ms: number | null
  rules_total: number
  rules_passed: number
  issues_total: number
  issues_by_severity: Record<string, number>
  issues_by_rule_type: Record<string, number>
}

interface HealthIssue {
  id: number
  run_id: number
  rule_id: string | null
  rule_type: string
  table: string
  column: string | null
  severity: string
  title: string
  description: string
  evidence_json: Record<string, unknown>
  suggestion: string
  status: string
  created_at: string
}

interface RuleError {
  rule_id: string
  rule_type: string
  table?: string
  message: string
}

interface HealthReport {
  id: number
  run_id: number
  status: string
  started_at: string
  finished_at: string | null
  duration_ms: number | null
  rules_total: number
  rules_passed: number
  issues_total: number
  issues_by_severity: Record<string, number>
  issues_by_rule_type: Record<string, number>
  issues: HealthIssue[]
  rule_errors?: RuleError[]
}

interface TableItem {
  table: string
  row_count: number
  column_count: number
  source: string
  description: string
}

type TagType = 'primary' | 'success' | 'info' | 'warning' | 'danger'

const RULE_TYPES = [
  { value: 'null_rate', label: '空值率' },
  { value: 'uniqueness', label: '唯一性' },
  { value: 'enum_domain', label: '枚举值域' },
  { value: 'value_range', label: '数值范围/异常' },
  { value: 'freshness', label: '时间新鲜度' },
  { value: 'row_volume', label: '行数波动' },
  { value: 'cross_table_consistency', label: '跨表一致性' },
  { value: 'diff_consistency', label: '对拍差异' },
]
const RULE_TYPE_LABELS: Record<string, string> = Object.fromEntries(
  RULE_TYPES.map((t) => [t.value, t.label]),
)
const SEVERITIES = [
  { value: 'high', label: '高' },
  { value: 'medium', label: '中' },
  { value: 'low', label: '低' },
]
const SEVERITY_LABELS: Record<string, string> = { high: '高', medium: '中', low: '低' }
const STATUS_LABELS: Record<string, string> = {
  open: '待处理',
  ignored: '已忽略',
  resolved: '已处理',
}

const rules = ref<HealthRule[]>([])
const tables = ref<TableItem[]>([])
const runs = ref<RunSummary[]>([])
const runsTotal = ref(0)
const loadingRules = ref(false)
const loadingRuns = ref(false)
const running = ref(false)
const loadingReport = ref(false)
const report = ref<HealthReport | null>(null)
const openEvidence = reactive<Record<number, boolean>>({})

const filter = reactive({
  table: '',
  rule_type: '',
  enabled: '',
})

const dialogVisible = ref(false)
const dialogMode = ref<'create' | 'edit'>('create')
const editingId = ref('')
const saving = ref(false)
const form = reactive({
  id: '',
  name: '',
  table: '',
  column: '',
  rule_type: 'null_rate',
  thresholdText: '',
  paramsText: '{}',
  severity: 'medium',
  enabled: true,
  description: '',
})

const typeChartEl = ref<HTMLDivElement | null>(null)
const sevChartEl = ref<HTMLDivElement | null>(null)
let typeChart: ReturnType<typeof initChart> | null = null
let sevChart: ReturnType<typeof initChart> | null = null

function clearEvidence() {
  for (const k of Object.keys(openEvidence)) delete openEvidence[Number(k)]
}

function toggleEvidence(id: number) {
  openEvidence[id] = !openEvidence[id]
}

async function loadRules() {
  loadingRules.value = true
  try {
    const qs = buildQuery({
      table: filter.table,
      rule_type: filter.rule_type,
      enabled: filter.enabled,
    })
    const res = await getJson<{ items: HealthRule[]; total: number }>(`/api/health/rules${qs}`)
    rules.value = res.items
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingRules.value = false
  }
}

async function loadTables() {
  try {
    const res = await getJson<{ items: TableItem[]; total: number }>('/api/tables')
    tables.value = res.items
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

async function loadRuns() {
  loadingRuns.value = true
  try {
    const res = await getJson<{ items: RunSummary[]; total: number }>('/api/health/runs?limit=20')
    runs.value = res.items
    runsTotal.value = res.total
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingRuns.value = false
  }
}

function openCreateDialog() {
  dialogMode.value = 'create'
  editingId.value = ''
  form.id = ''
  form.name = ''
  form.table = filter.table || tables.value[0]?.table || 'cases'
  form.column = ''
  form.rule_type = filter.rule_type || 'null_rate'
  form.thresholdText = ''
  form.paramsText = '{}'
  form.severity = 'medium'
  form.enabled = true
  form.description = ''
  dialogVisible.value = true
}

function openEditDialog(row: HealthRule) {
  dialogMode.value = 'edit'
  editingId.value = row.id
  form.id = row.id
  form.name = row.name
  form.table = row.table
  form.column = row.column || ''
  form.rule_type = row.rule_type
  form.thresholdText = row.threshold === null || row.threshold === undefined ? '' : String(row.threshold)
  form.paramsText = JSON.stringify(row.params ?? {}, null, 2)
  form.severity = row.severity
  form.enabled = row.enabled
  form.description = row.description || ''
  dialogVisible.value = true
}

async function submitRule() {
  if (!form.name.trim()) {
    ElMessage.warning('请填写规则名称')
    return
  }
  if (!form.table.trim()) {
    ElMessage.warning('请选择所属表')
    return
  }
  if (!form.rule_type) {
    ElMessage.warning('请选择规则类型')
    return
  }
  let params: Record<string, unknown>
  try {
    const parsed: unknown = JSON.parse(form.paramsText.trim() || '{}')
    if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
      ElMessage.error('参数 JSON 必须是对象，例如 {"allowed_values": ["窗口", "网上大厅"]}')
      return
    }
    params = parsed as Record<string, unknown>
  } catch (e) {
    ElMessage.error(`参数 JSON 解析失败：${e instanceof Error ? e.message : String(e)}`)
    return
  }
  let threshold: number | null
  const t = form.thresholdText.trim()
  if (t === '') {
    threshold = null
  } else {
    const n = Number(t)
    if (!Number.isFinite(n)) {
      ElMessage.error('阈值必须是数字（或留空使用类型默认阈值）')
      return
    }
    threshold = n
  }
  saving.value = true
  try {
    if (dialogMode.value === 'create') {
      const payload: Record<string, unknown> = {
        name: form.name.trim(),
        table: form.table,
        column: form.column.trim() || null,
        rule_type: form.rule_type,
        threshold,
        params,
        severity: form.severity,
        enabled: form.enabled,
        description: form.description,
      }
      if (form.id.trim()) payload.id = form.id.trim()
      const created = await postJson<HealthRule>('/api/health/rules', payload)
      ElMessage.success(`已创建规则：${created.id}`)
    } else {
      const payload: Record<string, unknown> = {
        name: form.name.trim(),
        column: form.column.trim() || null,
        threshold,
        params,
        severity: form.severity,
        enabled: form.enabled,
        description: form.description,
      }
      const updated = await putJson<HealthRule>(
        `/api/health/rules/${encodeURIComponent(editingId.value)}`,
        payload,
      )
      ElMessage.success(`已更新规则：${updated.id}`)
    }
    dialogVisible.value = false
    await loadRules()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    saving.value = false
  }
}

async function onSwitchChange(row: HealthRule) {
  try {
    await putJson<HealthRule>(`/api/health/rules/${encodeURIComponent(row.id)}`, {
      enabled: row.enabled,
    })
    ElMessage.success(`${row.enabled ? '已启用' : '已停用'}：${row.id}`)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    await loadRules()
  }
}

async function deleteRule(row: HealthRule) {
  try {
    await ElMessageBox.confirm(
      `确定删除规则「${row.name}」（${row.id}）吗？删除后不可恢复。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await delJson(`/api/health/rules/${encodeURIComponent(row.id)}`)
    ElMessage.success(`已删除规则：${row.id}`)
    await loadRules()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

async function runCheck() {
  running.value = true
  try {
    const rep = await postJson<HealthReport>('/api/health/run', {})
    report.value = rep
    clearEvidence()
    ElMessage.success(
      `体检完成：规则 ${rep.rules_total} 条，通过 ${rep.rules_passed} 条，发现问题 ${rep.issues_total} 个，耗时 ${rep.duration_ms ?? '—'} ms`,
    )
    await loadRuns()
    await renderCharts()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    running.value = false
  }
}

async function loadReport(runId: number) {
  loadingReport.value = true
  try {
    report.value = await getJson<HealthReport>(`/api/health/runs/${runId}`)
    clearEvidence()
    await renderCharts()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingReport.value = false
  }
}

async function updateIssueStatus(issue: HealthIssue, status: string) {
  try {
    const updated = await putJson<HealthIssue>(`/api/health/issues/${issue.id}`, { status })
    issue.status = updated.status
    ElMessage.success(`问题 #${issue.id} 已标记为「${STATUS_LABELS[status] || status}」`)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

function exportUrl(runId: number, format: 'html' | 'json'): string {
  return `/api/health/runs/${runId}/export?format=${format}`
}

function ruleTypeLabel(rt: string): string {
  return RULE_TYPE_LABELS[rt] || rt
}

function severityLabel(sev: string): string {
  return SEVERITY_LABELS[sev] || sev
}

function severityTagType(sev: string): TagType {
  if (sev === 'high') return 'danger'
  if (sev === 'medium') return 'warning'
  if (sev === 'low') return 'success'
  return 'info'
}

function statusTagType(status: string): TagType {
  if (status === 'resolved') return 'success'
  if (status === 'ignored') return 'info'
  return 'primary'
}

function severitySummary(rec: Record<string, number>): string {
  if (!rec) return '—'
  const parts: string[] = []
  for (const s of SEVERITIES) {
    const c = rec[s.value]
    if (c) parts.push(`${s.label} ${c}`)
  }
  return parts.length ? parts.join(' / ') : '—'
}

function typeSummary(rec: Record<string, number>): string {
  if (!rec) return '—'
  const parts: string[] = []
  for (const t of RULE_TYPES) {
    const c = rec[t.value]
    if (c) parts.push(`${t.label} ${c}`)
  }
  return parts.length ? parts.join('、') : '—'
}

function formatJson(obj: unknown): string {
  try {
    return JSON.stringify(obj, null, 2) ?? ''
  } catch {
    return String(obj)
  }
}

async function renderCharts() {
  await nextTick()
  const rep = report.value
  if (!rep) return

  if (typeChartEl.value) {
    if (!typeChart) typeChart = initChart(typeChartEl.value)
    const items = RULE_TYPES.map((t) => ({
      label: t.label,
      count: rep.issues_by_rule_type?.[t.value] ?? 0,
    })).filter((x) => x.count > 0)
    const labels = items.length ? items.map((x) => x.label) : ['无问题']
    const values = items.length ? items.map((x) => x.count) : [0]
    const option: EChartsOption = {
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow', shadowStyle: { color: 'rgba(55,53,47,0.04)' } },
        borderColor: '#E9E9E7',
        backgroundColor: '#fff',
        textStyle: { color: '#37352F', fontSize: 12 },
      },
      grid: { left: 40, right: 16, top: 18, bottom: 58 },
      xAxis: {
        type: 'category',
        data: labels,
        axisTick: { show: false },
        axisLine: { lineStyle: { color: '#E9E9E7' } },
        axisLabel: { interval: 0, rotate: 22, fontSize: 11, color: '#787774' },
      },
      yAxis: {
        type: 'value',
        minInterval: 1,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: '#9B9A97', fontSize: 11 },
        splitLine: { lineStyle: { color: '#F1F1EF' } },
      },
      series: [
        {
          type: 'bar',
          data: values,
          barWidth: 26,
          itemStyle: { color: '#2383E2', borderRadius: [4, 4, 0, 0] },
          label: { show: true, position: 'top', fontSize: 11, color: '#787774' },
        },
      ],
    }
    typeChart.setOption(option, true)
  }

  if (sevChartEl.value) {
    if (!sevChart) sevChart = initChart(sevChartEl.value)
    const sevDefs = [
      { key: 'high', label: '高', color: '#D44C47' },
      { key: 'medium', label: '中', color: '#CB912F' },
      { key: 'low', label: '低', color: '#448361' },
    ]
    const data = sevDefs
      .map((s) => ({
        name: s.label,
        value: rep.issues_by_severity?.[s.key] ?? 0,
        itemStyle: { color: s.color },
      }))
      .filter((x) => x.value > 0)
    const option: EChartsOption = {
      tooltip: {
        trigger: 'item',
        formatter: '{b}: {c}（{d}%）',
        borderColor: '#E9E9E7',
        backgroundColor: '#fff',
        textStyle: { color: '#37352F', fontSize: 12 },
      },
      legend: { bottom: 0, icon: 'circle', itemWidth: 8, itemHeight: 8, textStyle: { color: '#787774', fontSize: 12 } },
      series: [
        {
          type: 'pie',
          radius: ['40%', '66%'],
          center: ['50%', '44%'],
          itemStyle: { borderColor: '#fff', borderWidth: 2 },
          data: data.length ? data : [{ name: '无问题', value: 0, itemStyle: { color: '#E9E9E7' } }],
          label: { formatter: '{b} {c}', color: '#37352F', fontSize: 12 },
          labelLine: { lineStyle: { color: '#D6D5D2' } },
        },
      ],
    }
    sevChart.setOption(option, true)
  }
}

function handleResize() {
  typeChart?.resize()
  sevChart?.resize()
}

onMounted(async () => {
  window.addEventListener('resize', handleResize)
  await Promise.all([loadRules(), loadTables(), loadRuns()])
  if (runs.value.length > 0) {
    await loadReport(runs.value[0].id)
  }
})

onBeforeUnmount(() => {
  window.removeEventListener('resize', handleResize)
  typeChart?.dispose()
  typeChart = null
  sevChart?.dispose()
  sevChart = null
})
</script>

<template>
  <div class="health-page">
    <PageHeader
      title="数据体检"
      desc="按规则对演示库做确定性体检：空值率、唯一性、枚举值域、数值范围、时间新鲜度、行数波动、跨表一致性与对拍差异；每条问题附结构化证据与修复建议。"
    >
      <template #title-extra>
        <HelpTip term="rule_type" />
      </template>
      <template #actions>
        <el-button type="primary" :loading="running" @click="runCheck">
          <AppIcon name="play" :size="14" style="margin-right: 6px" />开始体检
        </el-button>
      </template>
    </PageHeader>

    <!-- 体检报告 -->
    <section v-if="report" v-loading="loadingReport" class="panel report-panel">
      <div class="panel-head">
        <div class="panel-title">
          体检报告 #{{ report.run_id }}
          <el-tag size="small" type="success" effect="plain">
            {{ report.status === 'completed' ? '已完成' : report.status }}
          </el-tag>
        </div>
        <div class="report-head-right">
          <span class="tertiary tabular">{{ report.started_at }} → {{ report.finished_at || '—' }}</span>
          <a class="export-link" :href="exportUrl(report.run_id, 'html')" target="_blank" rel="noopener">
            <AppIcon name="download" :size="13" />导出 HTML
          </a>
          <a class="export-link" :href="exportUrl(report.run_id, 'json')" target="_blank" rel="noopener">
            <AppIcon name="download" :size="13" />导出 JSON
          </a>
        </div>
      </div>

      <div class="panel-body">
        <div class="kpi-grid">
          <div class="kpi-card">
            <div class="kpi-label">规则总数</div>
            <div class="kpi-value tabular">{{ report.rules_total }}</div>
            <div class="kpi-sub">已启用规则执行数</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">通过规则</div>
            <div class="kpi-value ok tabular">{{ report.rules_passed }}</div>
            <div class="kpi-sub">未产生问题（零误报）</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">问题总数</div>
            <div class="kpi-value danger tabular">{{ report.issues_total }}</div>
            <div class="kpi-sub">{{ severitySummary(report.issues_by_severity) }}</div>
          </div>
          <div class="kpi-card">
            <div class="kpi-label">耗时</div>
            <div class="kpi-value tabular">
              {{ report.duration_ms ?? '—' }}<span class="kpi-unit">ms</span>
            </div>
            <div class="kpi-sub">全部在 DuckDB 内聚合</div>
          </div>
        </div>

        <el-alert
          v-if="report.rule_errors && report.rule_errors.length"
          class="rule-error-alert"
          type="warning"
          :closable="false"
          show-icon
          title="部分规则执行失败（不影响其他规则结果）"
        >
          <div v-for="err in report.rule_errors" :key="err.rule_id" class="rule-error-line">
            {{ err.rule_id }}（{{ ruleTypeLabel(err.rule_type) }}）：{{ err.message }}
          </div>
        </el-alert>

        <div class="charts">
          <div class="chart-card">
            <div class="chart-title">按规则类型分布</div>
            <div ref="typeChartEl" class="chart-box"></div>
          </div>
          <div class="chart-card">
            <div class="chart-title">按严重级别分布</div>
            <div ref="sevChartEl" class="chart-box"></div>
          </div>
        </div>

        <div class="issues-head">
          <div class="section-label">
            问题清单（{{ report.issues.length }}）
            <HelpTip term="evidence" />
          </div>
          <span class="tertiary">证据与样本默认折叠，点击「查看证据」展开；状态可标记为已忽略 / 已处理</span>
        </div>

        <div v-if="report.issues.length === 0" class="empty-report">
          <AppIcon name="check" :size="18" />
          本次体检未发现问题，全部规则通过。
        </div>

        <div v-for="(issue, idx) in report.issues" :key="issue.id" class="issue-card">
          <div class="issue-top">
            <div class="issue-title-row">
              <span class="issue-index">#{{ idx + 1 }}</span>
              <span class="issue-title">{{ issue.title }}</span>
              <el-tag size="small" :type="severityTagType(issue.severity)">
                {{ severityLabel(issue.severity) }}（{{ issue.severity }}）
              </el-tag>
              <el-tag size="small" effect="plain">{{ ruleTypeLabel(issue.rule_type) }}</el-tag>
              <el-tag size="small" :type="statusTagType(issue.status)">
                {{ STATUS_LABELS[issue.status] || issue.status }}
              </el-tag>
            </div>
            <div class="issue-actions">
              <el-button
                link
                size="small"
                :disabled="issue.status === 'ignored'"
                @click="updateIssueStatus(issue, 'ignored')"
              >
                标记忽略
              </el-button>
              <el-button
                link
                type="success"
                size="small"
                :disabled="issue.status === 'resolved'"
                @click="updateIssueStatus(issue, 'resolved')"
              >
                标记已处理
              </el-button>
              <el-button
                v-if="issue.status !== 'open'"
                link
                size="small"
                @click="updateIssueStatus(issue, 'open')"
              >
                恢复待处理
              </el-button>
            </div>
          </div>

          <div class="issue-meta">
            <span>表 <code>{{ issue.table }}{{ issue.column ? '.' + issue.column : '' }}</code></span>
            <span class="sep">·</span>
            <span>规则 ID <code>{{ issue.rule_id || '—' }}</code></span>
            <span class="sep">·</span>
            <span>问题 #{{ issue.id }}</span>
            <span class="sep">·</span>
            <span>{{ issue.created_at }}</span>
          </div>

          <div class="issue-desc">{{ issue.description }}</div>

          <button
            type="button"
            class="issue-toggle"
            :aria-expanded="!!openEvidence[issue.id]"
            @click="toggleEvidence(issue.id)"
          >
            <AppIcon :name="openEvidence[issue.id] ? 'chevronDown' : 'chevronRight'" :size="14" />
            {{ openEvidence[issue.id] ? '收起证据' : '查看证据' }}（evidence_json，含样本）
          </button>

          <div v-show="openEvidence[issue.id]" class="issue-evidence">
            <div class="evidence-label">证据（evidence_json，含样本）</div>
            <pre class="code-block evidence">{{ formatJson(issue.evidence_json) }}</pre>
            <div class="issue-suggestion"><b>修复建议：</b>{{ issue.suggestion }}</div>
          </div>
        </div>
      </div>
    </section>

    <!-- 无体检记录 -->
    <section v-else class="panel">
      <EmptyState
        icon="shield"
        title="还没有体检记录"
        desc="运行一次数据体检：25 条默认规则会在 DuckDB 内聚合执行（约 0.3 秒），检出演示库预埋的 18 个数据质量问题并生成证据与修复建议。"
      >
        <el-button type="primary" :loading="running" @click="runCheck">开始体检 →</el-button>
        <span class="hint">也可以先在下方的规则管理里查看 25 条默认规则。</span>
      </EmptyState>
    </section>

    <!-- 运行历史 -->
    <section class="panel history-panel">
      <div class="panel-head">
        <div class="panel-title">
          运行历史
          <span class="panel-sub">共 {{ runsTotal }} 次（显示最近 {{ runs.length }} 次）</span>
        </div>
        <el-button size="small" :loading="loadingRuns" @click="loadRuns">
          <AppIcon name="refresh" :size="14" style="margin-right: 5px" />刷新
        </el-button>
      </div>
      <div class="panel-body">
        <el-table
          :data="runs"
          v-loading="loadingRuns"
          size="small"
          empty-text="暂无体检记录，点击上方「开始体检」生成第一份报告"
        >
          <el-table-column prop="id" label="ID" width="64" />
          <el-table-column label="状态" width="88">
            <template #default="{ row }">
              <el-tag size="small" type="success" effect="plain">
                {{ row.status === 'completed' ? '已完成' : row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="started_at" label="开始时间" width="170" />
          <el-table-column label="耗时" width="88" align="right">
            <template #default="{ row }">{{ row.duration_ms ?? '—' }} ms</template>
          </el-table-column>
          <el-table-column label="通过 / 规则总数" width="126" align="center">
            <template #default="{ row }">{{ row.rules_passed }} / {{ row.rules_total }}</template>
          </el-table-column>
          <el-table-column prop="issues_total" label="问题数" width="76" align="right" />
          <el-table-column label="严重级别分布" min-width="130">
            <template #default="{ row }">{{ severitySummary(row.issues_by_severity) }}</template>
          </el-table-column>
          <el-table-column label="类型分布" min-width="200" show-overflow-tooltip>
            <template #default="{ row }">{{ typeSummary(row.issues_by_rule_type) }}</template>
          </el-table-column>
          <el-table-column label="操作" width="236">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="loadReport(row.id)">查看报告</el-button>
              <a class="export-link" :href="exportUrl(row.id, 'html')" target="_blank" rel="noopener">导出 HTML</a>
              <a class="export-link" :href="exportUrl(row.id, 'json')" target="_blank" rel="noopener">导出 JSON</a>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </section>

    <!-- 规则管理 -->
    <section class="panel rules-panel">
      <div class="panel-head">
        <div class="panel-title">
          体检规则
          <span class="panel-sub">当前筛选结果共 {{ rules.length }} 条 · 阈值语义随规则类型不同（实测值 &gt; 阈值触发）</span>
        </div>
        <div class="row-gap">
          <el-button size="small" :loading="loadingRules" @click="loadRules">刷新规则</el-button>
          <el-button size="small" type="primary" plain @click="openCreateDialog">
            <AppIcon name="plus" :size="14" style="margin-right: 4px" />新建规则
          </el-button>
        </div>
      </div>
      <div class="panel-body">
        <div class="rules-toolbar">
          <el-select v-model="filter.table" placeholder="按表筛选" clearable style="width: 160px" @change="loadRules">
            <el-option v-for="t in tables" :key="t.table" :label="t.table" :value="t.table" />
          </el-select>
          <el-select v-model="filter.rule_type" placeholder="按类型筛选" clearable style="width: 170px" @change="loadRules">
            <el-option v-for="t in RULE_TYPES" :key="t.value" :label="t.label" :value="t.value" />
          </el-select>
          <el-select v-model="filter.enabled" placeholder="启用状态" clearable style="width: 120px" @change="loadRules">
            <el-option label="已启用" value="true" />
            <el-option label="已停用" value="false" />
          </el-select>
        </div>
        <el-table :data="rules" v-loading="loadingRules" size="small" empty-text="暂无规则">
          <el-table-column label="规则" min-width="230" show-overflow-tooltip>
            <template #default="{ row }">
              <div class="rule-name">{{ row.name }}</div>
              <div class="rule-id mono muted">{{ row.id }}</div>
            </template>
          </el-table-column>
          <el-table-column label="表 / 列" min-width="150">
            <template #default="{ row }">
              <span class="mono">{{ row.table }}{{ row.column ? '.' + row.column : '' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="类型" width="106">
            <template #default="{ row }">
              <el-tag size="small" effect="plain">{{ ruleTypeLabel(row.rule_type) }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="阈值" width="72" align="right">
            <template #default="{ row }">{{ row.threshold ?? '—' }}</template>
          </el-table-column>
          <el-table-column label="参数" min-width="150" show-overflow-tooltip>
            <template #default="{ row }"><span class="mono muted">{{ JSON.stringify(row.params) }}</span></template>
          </el-table-column>
          <el-table-column label="级别" width="72">
            <template #default="{ row }">
              <el-tag size="small" :type="severityTagType(row.severity)">
                {{ severityLabel(row.severity) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="启用" width="72">
            <template #default="{ row }">
              <el-switch v-model="row.enabled" size="small" @change="onSwitchChange(row)" />
            </template>
          </el-table-column>
          <el-table-column label="来源" width="78">
            <template #default="{ row }">
              <span class="soft-tag" :class="row.is_default ? '' : 'blue'">{{ row.is_default ? '默认' : '自定义' }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="110" align="center">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openEditDialog(row)">编辑</el-button>
              <el-button link type="danger" size="small" @click="deleteRule(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </section>

    <!-- 新建 / 编辑规则 -->
    <el-dialog
      v-model="dialogVisible"
      :title="dialogMode === 'create' ? '新建体检规则' : `编辑规则：${editingId}`"
      width="640px"
      destroy-on-close
    >
      <el-form label-width="100px" @submit.prevent>
        <el-form-item v-if="dialogMode === 'create'" label="规则 ID">
          <el-input
            v-model="form.id"
            placeholder="可选，留空自动生成 hr_<8位十六进制>；格式 ^[a-z][a-z0-9_]{2,63}$"
            maxlength="64"
          />
        </el-form-item>
        <el-form-item label="名称" required>
          <el-input v-model="form.name" placeholder="规则名称" maxlength="120" />
        </el-form-item>
        <el-form-item label="所属表" required>
          <el-select v-model="form.table" :disabled="dialogMode === 'edit'" filterable style="width: 100%">
            <el-option
              v-for="t in tables"
              :key="t.table"
              :label="`${t.table}（${t.source === 'demo' ? '演示库' : '上传表'}）`"
              :value="t.table"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="列">
          <el-input
            v-model="form.column"
            placeholder="可为空（组合键唯一性 / 汇总 / 对拍类规则）；留空表示 null"
            maxlength="64"
          />
        </el-form-item>
        <el-form-item label="规则类型" required>
          <el-select v-model="form.rule_type" :disabled="dialogMode === 'edit'" style="width: 100%">
            <el-option
              v-for="t in RULE_TYPES"
              :key="t.value"
              :label="`${t.label}（${t.value}）`"
              :value="t.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="阈值">
          <el-input v-model="form.thresholdText" placeholder="留空使用类型默认阈值；如 0.05 / 0 / 7 / 0.40" />
        </el-form-item>
        <el-form-item label="参数 JSON">
          <el-input
            v-model="form.paramsText"
            type="textarea"
            :rows="5"
            placeholder='JSON 对象，例如 {"allowed_values": ["窗口", "网上大厅"]}'
          />
        </el-form-item>
        <el-form-item label="严重级别">
          <el-select v-model="form.severity" style="width: 180px">
            <el-option
              v-for="s in SEVERITIES"
              :key="s.value"
              :label="`${s.label}（${s.value}）`"
              :value="s.value"
            />
          </el-select>
        </el-form-item>
        <el-form-item label="启用">
          <el-switch v-model="form.enabled" />
        </el-form-item>
        <el-form-item label="说明">
          <el-input v-model="form.description" type="textarea" :rows="2" placeholder="规则说明（可选）" />
        </el-form-item>
      </el-form>
      <template #footer>
        <el-button @click="dialogVisible = false">取消</el-button>
        <el-button type="primary" :loading="saving" @click="submitRule">保存</el-button>
      </template>
    </el-dialog>
  </div>
</template>

<style scoped>
.report-head-right {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.export-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 3px 8px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  color: var(--text-secondary);
  font-size: 12px;
  line-height: 1.5;
  text-decoration: none;
  background: #fff;
  transition: background 0.12s ease, color 0.12s ease;
}

.export-link:hover {
  background: var(--bg-subtle);
  color: var(--text-primary);
  text-decoration: none;
}

.export-link .app-icon {
  opacity: 0.7;
}

.kpi-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(170px, 1fr));
  gap: 10px;
}

.kpi-card {
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #fff;
}

.kpi-label {
  font-size: 12px;
  font-weight: 500;
  color: var(--text-secondary);
}

.kpi-value {
  font-size: 26px;
  font-weight: 600;
  line-height: 1.3;
  letter-spacing: -0.01em;
  color: var(--text-primary);
  margin-top: 2px;
}

.kpi-value.ok {
  color: var(--tag-green-fg);
}

.kpi-value.danger {
  color: var(--tag-red-fg);
}

.kpi-unit {
  font-size: 12px;
  font-weight: 400;
  color: var(--text-tertiary);
  margin-left: 4px;
}

.kpi-sub {
  margin-top: 1px;
  font-size: 11.5px;
  color: var(--text-tertiary);
  line-height: 1.5;
}

.rule-error-alert {
  margin-top: 14px;
}

.rule-error-line {
  font-size: 12px;
  line-height: 1.7;
}

.charts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 12px;
  margin-top: 16px;
}

.chart-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 10px 12px 2px;
  background: #fff;
}

.chart-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-secondary);
}

.chart-box {
  width: 100%;
  height: 240px;
}

.issues-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin: 22px 0 10px;
}

.empty-report {
  display: flex;
  align-items: center;
  gap: 8px;
  border: 1px dashed var(--border-strong);
  border-radius: var(--radius);
  padding: 22px;
  color: var(--text-secondary);
  font-size: 13px;
  justify-content: center;
}

.issue-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px;
  margin-bottom: 10px;
  background: #fff;
  transition: border-color 0.12s ease;
}

.issue-card:hover {
  border-color: #d8d7d4;
}

.issue-top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.issue-title-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

.issue-index {
  color: var(--text-tertiary);
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}

.issue-title {
  font-size: 14.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.issue-actions {
  display: flex;
  align-items: center;
  gap: 2px;
  flex-wrap: wrap;
}

.issue-meta {
  color: var(--text-tertiary);
  font-size: 12px;
  margin: 6px 0 4px;
  line-height: 1.7;
}

.issue-meta code {
  font-size: 11.5px;
  color: var(--text-secondary);
  background: var(--bg-subtle);
  padding: 1px 4px;
  border-radius: 3px;
}

.sep {
  margin: 0 5px;
  opacity: 0.6;
}

.issue-desc {
  color: var(--text-primary);
  font-size: 13.5px;
  line-height: 1.65;
  margin-bottom: 6px;
}

.issue-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 12.5px;
  padding: 3px 2px;
  cursor: pointer;
}

.issue-toggle:hover {
  color: var(--text-primary);
}

.issue-evidence {
  margin-top: 8px;
  padding-top: 10px;
  border-top: 1px dashed var(--divider);
}

.evidence-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  margin-bottom: 5px;
}

.evidence {
  max-height: 300px;
  overflow: auto;
  font-size: 12.5px;
}

.issue-suggestion {
  margin-top: 8px;
  font-size: 13px;
  line-height: 1.65;
  color: #7c543f;
  background: var(--tag-yellow-bg);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
}

.rules-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}

.rule-name {
  font-weight: 550;
  font-size: 13.5px;
  color: var(--text-primary);
  line-height: 1.45;
}

.rule-id {
  font-size: 11.5px;
  line-height: 1.45;
}
</style>
