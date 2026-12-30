<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { useRouter } from 'vue-router'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import { getJson } from '../lib/api'

interface TableItem {
  table: string
  row_count: number
  column_count: number
  source: string
  description: string
}
interface HealthRunSummary {
  id: number
  status: string
  rules_total: number
  rules_passed: number
  issues_total: number
  duration_ms: number | null
  started_at: string
}
interface MetricItem {
  id: string
  name: string
  status: string
  version: number
}
interface HistoryItem {
  id: number
  question: string
  answer_type: string
  summary: string
  created_at: string
}
interface DiffHistoryItem {
  id: number
  name: string
  status: string
  created_at: string
}
interface EvalRunSummary {
  id: number
  total_cases: number
  passed_cases: number
  accuracy: number
  created_at: string
}

interface GuideStep {
  key: string
  title: string
  desc: string
  done: boolean
  to: string
  examples?: string[]
}

const CALLOUT_KEY = 'ai_b6_onboarding_callout_dismissed'

const router = useRouter()
const loading = ref(false)
const showCallout = ref(true)

const state = reactive({
  tablesTotal: null as number | null,
  tablesRows: null as number | null,
  healthTotal: null as number | null,
  healthLatest: null as HealthRunSummary | null,
  metricsActive: null as number | null,
  qaTotal: null as number | null,
  qaLatest: null as HistoryItem | null,
  diffTotal: null as number | null,
  diffLatest: null as DiffHistoryItem | null,
  evalTotal: null as number | null,
  evalLatest: null as EvalRunSummary | null,
})

async function safeGet<T>(path: string): Promise<T | null> {
  try {
    return await getJson<T>(path)
  } catch {
    return null
  }
}

async function loadState() {
  loading.value = true
  const [tablesR, healthR, metricsR, qaR, diffR, evalR] = await Promise.all([
    safeGet<{ items: TableItem[]; total: number }>('/api/tables'),
    safeGet<{ items: HealthRunSummary[]; total: number }>('/api/health/runs?limit=1'),
    safeGet<{ items: MetricItem[]; total: number }>('/api/metrics?status=active&limit=1'),
    safeGet<{ items: HistoryItem[]; total: number }>('/api/nlq/history?limit=1'),
    safeGet<{ items: DiffHistoryItem[]; total: number }>('/api/diff?limit=1'),
    safeGet<{ items: EvalRunSummary[]; total: number }>('/api/eval/runs?limit=1'),
  ])

  state.tablesTotal = tablesR ? tablesR.total : null
  state.tablesRows = tablesR
    ? (tablesR.items || []).reduce((sum, t) => sum + (Number(t.row_count) || 0), 0)
    : null

  state.healthTotal = healthR ? healthR.total : null
  state.healthLatest = (healthR && healthR.items && healthR.items[0]) || null

  state.metricsActive = metricsR ? metricsR.total : null

  state.qaTotal = qaR ? qaR.total : null
  state.qaLatest = (qaR && qaR.items && qaR.items[0]) || null

  state.diffTotal = diffR ? diffR.total : null
  state.diffLatest = (diffR && diffR.items && diffR.items[0]) || null

  state.evalTotal = evalR ? evalR.total : null
  state.evalLatest = (evalR && evalR.items && evalR.items[0]) || null

  loading.value = false
}

function fmtInt(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—'
  return Number(v).toLocaleString('zh-CN')
}

function fmtPercent(v: number | null | undefined): string {
  if (v === null || v === undefined || !Number.isFinite(Number(v))) return '—'
  return `${(Number(v) * 100).toFixed(2)}%`
}

function brief(text: string | null | undefined, max = 18): string {
  const s = (text || '').trim()
  if (!s) return ''
  return s.length > max ? `${s.slice(0, max)}…` : s
}

const stats = computed(() => [
  {
    key: 'tables',
    label: '业务表',
    icon: 'table',
    value: state.tablesTotal ? `${state.tablesTotal} 张` : '—',
    sub: state.tablesRows === null ? '无法读取表清单' : `共 ${fmtInt(state.tablesRows)} 行数据`,
    to: '/datasources',
  },
  {
    key: 'health',
    label: '体检问题数',
    icon: 'shield',
    value: state.healthLatest ? fmtInt(state.healthLatest.issues_total) : '—',
    sub: state.healthLatest
      ? `最近一次 #${state.healthLatest.id} · 规则 ${state.healthLatest.rules_total} 条`
      : '尚未运行体检',
    to: '/health',
  },
  {
    key: 'metrics',
    label: '生效口径',
    icon: 'book',
    value: state.metricsActive ? `${state.metricsActive} 条` : '—',
    sub: '仅 active 口径可用于问数',
    to: '/metrics',
  },
  {
    key: 'qa',
    label: '累计问答',
    icon: 'sparkles',
    value: state.qaTotal ? `${fmtInt(state.qaTotal)} 次` : '—',
    sub: state.qaLatest ? `最近：${brief(state.qaLatest.question)}` : '尚无问答记录',
    to: '/nlq',
  },
  {
    key: 'eval',
    label: '最近评测准确率',
    icon: 'check',
    value: state.evalLatest ? fmtPercent(state.evalLatest.accuracy) : '—',
    sub: state.evalLatest
      ? `#${state.evalLatest.id} · ${state.evalLatest.passed_cases}/${state.evalLatest.total_cases} 通过`
      : '尚未运行评测',
    to: '/feedback',
  },
  {
    key: 'diff',
    label: '对拍任务',
    icon: 'compare',
    value: state.diffTotal ? `${fmtInt(state.diffTotal)} 次` : '—',
    sub: state.diffLatest ? `最近一次：${state.diffLatest.status}` : '尚未运行对拍',
    to: '/diff',
  },
])

const steps = computed<GuideStep[]>(() => [
  {
    key: 'datasource',
    title: '查看数据概况',
    desc: '打开「数据源」，查看内置演示库的 6 张业务表、行数与字段画像。',
    done: (state.tablesTotal ?? 0) > 0,
    to: '/datasources',
  },
  {
    key: 'health',
    title: '跑一次数据体检',
    desc: '打开「数据体检」点击「开始体检」，查看预埋的 18 个数据质量问题、证据与修复建议。',
    done: (state.healthTotal ?? 0) > 0,
    to: '/health',
  },
  {
    key: 'metrics',
    title: '浏览口径中心',
    desc: '查看生效口径的定义、维度、固定过滤与版本历史；也可以点「SQL 导入」体验草案人工确认入库。',
    done: (state.metricsActive ?? 0) > 0,
    to: '/metrics',
  },
  {
    key: 'nlq',
    title: '到 AI 问数问一个问题',
    desc: '用自然语言提问，答案附带口径依据、生成 SQL 与校验结果；也可以点下面的示例直接体验：',
    done: (state.qaTotal ?? 0) > 0,
    to: '/nlq',
    examples: [
      '上个月各区县的办件量是多少？',
      '今年按月办结量趋势',
      '办件质效和绩效考核有什么区别？',
    ],
  },
  {
    key: 'diff',
    title: '用对拍核对两份数据',
    desc: '打开「对拍」，用历史问数答案或 SQL 查询与基线 CSV 对拍，查看 PASS / FAIL 与差异样本。',
    done: (state.diffTotal ?? 0) > 0,
    to: '/diff',
  },
])

const doneCount = computed(() => steps.value.filter((s) => s.done).length)
const progressPct = computed(() => Math.round((doneCount.value / steps.value.length) * 100))

function go(path: string) {
  router.push(path)
}

function askExample(q: string) {
  router.push({ path: '/nlq', query: { q } })
}

function dismissCallout() {
  showCallout.value = false
  try {
    localStorage.setItem(CALLOUT_KEY, '1')
  } catch {
    /* localStorage 不可用时仅本次会话隐藏 */
  }
}

onMounted(() => {
  try {
    showCallout.value = localStorage.getItem(CALLOUT_KEY) !== '1'
  } catch {
    showCallout.value = true
  }
  void loadState()
})
</script>

<template>
  <div class="home-page">
    <PageHeader
      title="概览"
      desc="本地用数闭环：数据体检 → 口径中心 → AI 问数 → 反馈修复 → 对拍验收。按下面的步骤走一圈，就能看到完整闭环。"
    >
      <template #title-extra>
        <span class="soft-tag blue">v0.1 MVP</span>
      </template>
      <template #actions>
        <el-button :loading="loading" @click="loadState">
          <AppIcon name="refresh" :size="15" style="margin-right: 6px" />刷新状态
        </el-button>
        <el-button type="primary" @click="go('/nlq')">
          <AppIcon name="sparkles" :size="15" style="margin-right: 6px" />开始问数
        </el-button>
      </template>
    </PageHeader>

    <div v-if="showCallout" class="callout blue onboarding-callout">
      <span class="callout-icon"><AppIcon name="sparkles" :size="16" /></span>
      <div class="callout-body">
        <div class="callout-title">第一次使用？跟着上面的步骤走一圈就能看到完整闭环</div>
        <div class="callout-desc">
          每一步的状态都来自真实接口记录：没有记录时统计显示「—」，不会编造数字。
        </div>
      </div>
      <button type="button" class="callout-close" aria-label="关闭提示" @click="dismissCallout">
        <AppIcon name="close" :size="15" />
      </button>
    </div>

    <section class="stat-strip" aria-label="数据概况">
      <button
        v-for="s in stats"
        :key="s.key"
        type="button"
        class="stat-card"
        :class="{ 'is-empty': s.value === '—' }"
        :data-stat="s.key"
        @click="go(s.to)"
      >
        <div class="stat-top">
          <span class="stat-label">{{ s.label }}</span>
          <AppIcon :name="s.icon" :size="14" class="stat-icon" />
        </div>
        <div class="stat-value tabular">{{ s.value }}</div>
        <div class="stat-sub">{{ s.sub }}</div>
      </button>
    </section>

    <section class="panel guide-panel">
      <div class="guide-head">
        <div>
          <div class="panel-title">开始体验</div>
          <div class="panel-sub" style="margin-top: 2px">
            5 步走完用数闭环：每一步完成后会自动打勾，状态实时读取自后端记录。
          </div>
        </div>
        <div class="guide-progress">
          <div class="guide-progress-text tabular">
            <strong>{{ doneCount }}</strong> / {{ steps.length }}
          </div>
          <div class="progress-track" role="progressbar" :aria-valuenow="doneCount" :aria-valuemax="steps.length">
            <div class="progress-bar" :style="{ width: `${progressPct}%` }" />
          </div>
        </div>
      </div>

      <ol class="guide-steps">
        <li
          v-for="(step, idx) in steps"
          :key="step.key"
          class="guide-step"
          :class="{ 'is-done': step.done }"
          :data-step="step.key"
        >
          <span class="guide-marker">
            <AppIcon v-if="step.done" name="check" :size="14" :stroke-width="2" />
            <template v-else>{{ idx + 1 }}</template>
          </span>
          <div class="guide-main">
            <div class="guide-title-row">
              <span class="guide-title">{{ step.title }}</span>
              <span v-if="step.done" class="soft-tag green">✓ 已完成</span>
            </div>
            <div class="guide-desc">{{ step.desc }}</div>
            <div v-if="step.examples" class="guide-examples">
              <button
                v-for="ex in step.examples"
                :key="ex"
                type="button"
                class="example-btn"
                :title="`到 AI 问数提问：${ex}`"
                @click="askExample(ex)"
              >
                <span>{{ ex }}</span>
                <AppIcon name="arrowRight" :size="13" />
              </button>
            </div>
          </div>
          <div class="guide-action">
            <template v-if="step.done">
              <button type="button" class="text-link" @click="go(step.to)">查看 <AppIcon name="arrowRight" :size="13" /></button>
            </template>
            <template v-else>
              <el-button type="primary" size="small" @click="go(step.to)">去体验 →</el-button>
            </template>
          </div>
        </li>
      </ol>
    </section>

    <footer class="home-foot">
      <span>演示脚本：docs/DEMO.md（30 秒 7 步走完闭环）</span>
      <span class="dot">·</span>
      <span>完整说明：README.md</span>
      <span class="dot">·</span>
      <span>演示数据全部为政务政务服务合成数据，不含任何真实单位与个人信息。</span>
    </footer>
  </div>
</template>

<style scoped>
.onboarding-callout {
  align-items: center;
  margin-bottom: 16px;
}

.stat-strip {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(158px, 1fr));
  gap: 10px;
  margin-bottom: 18px;
}

.stat-card {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  text-align: left;
  gap: 2px;
  padding: 12px 14px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-sm);
  font-family: inherit;
  color: var(--text-primary);
  cursor: pointer;
  transition: border-color 0.12s ease, background 0.12s ease;
  min-height: 96px;
}

.stat-card:hover {
  background: #fcfcfb;
  border-color: #d8d7d4;
}

.stat-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  color: var(--text-secondary);
}

.stat-label {
  font-size: 12px;
  font-weight: 500;
  letter-spacing: 0.01em;
}

.stat-icon {
  opacity: 0.55;
}

.stat-value {
  font-size: 22px;
  font-weight: 600;
  line-height: 1.35;
  letter-spacing: -0.01em;
  color: var(--text-primary);
  margin-top: 4px;
}

.stat-card.is-empty .stat-value {
  color: var(--text-tertiary);
}

.stat-sub {
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--text-tertiary);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

.guide-panel {
  padding: 0;
}

.guide-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 16px 20px 14px;
  border-bottom: 1px solid var(--divider);
}

.guide-progress {
  display: flex;
  flex-direction: column;
  align-items: flex-end;
  gap: 5px;
  flex: 0 0 auto;
}

.guide-progress-text {
  font-size: 12.5px;
  color: var(--text-secondary);
}

.guide-progress-text strong {
  color: var(--text-primary);
  font-size: 15px;
  font-weight: 600;
}

.progress-track {
  width: 132px;
  height: 5px;
  border-radius: 99px;
  background: var(--bg-hover);
  overflow: hidden;
}

.progress-bar {
  height: 100%;
  border-radius: 99px;
  background: var(--accent);
  transition: width 0.25s ease;
}

.guide-steps {
  list-style: none;
  margin: 0;
  padding: 6px 0;
}

.guide-step {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 20px;
  border-bottom: 1px solid var(--divider);
  position: relative;
}

.guide-step:last-child {
  border-bottom: none;
}

.guide-marker {
  flex: 0 0 auto;
  width: 24px;
  height: 24px;
  margin-top: 1px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 12px;
  font-weight: 600;
  color: var(--text-secondary);
  background: var(--bg-subtle);
  border: 1px solid var(--border);
}

.guide-step.is-done .guide-marker {
  background: var(--tag-green-bg);
  border-color: transparent;
  color: var(--tag-green-fg);
}

.guide-main {
  flex: 1 1 auto;
  min-width: 0;
}

.guide-title-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.guide-title {
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.guide-step.is-done .guide-title {
  color: var(--text-secondary);
}

.guide-desc {
  margin-top: 2px;
  font-size: 13px;
  line-height: 1.65;
  color: var(--text-secondary);
}

.guide-examples {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 9px;
}

.example-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  border: 1px solid var(--border);
  border-radius: 99px;
  background: var(--bg-subtle);
  color: var(--text-primary);
  font-family: inherit;
  font-size: 12.5px;
  line-height: 1.5;
  cursor: pointer;
  transition: background 0.12s ease, border-color 0.12s ease;
}

.example-btn:hover {
  background: var(--bg-hover);
  border-color: var(--border-strong);
}

.example-btn .app-icon {
  color: var(--text-tertiary);
}

.guide-action {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 10px;
  padding-top: 1px;
}

.text-link {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 12.5px;
  cursor: pointer;
  padding: 4px 2px;
}

.text-link:hover {
  color: var(--accent);
}

.home-foot {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: 18px;
  font-size: 12px;
  line-height: 1.7;
  color: var(--text-tertiary);
}

.home-foot .dot {
  opacity: 0.6;
}

@media (max-width: 720px) {
  .guide-step {
    flex-wrap: wrap;
  }

  .guide-action {
    padding-left: 36px;
  }
}
</style>
