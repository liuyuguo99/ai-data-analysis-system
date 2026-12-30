<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import type { UploadFile } from 'element-plus'
import { buildQuery, errorMessage, getJson, postJson, uploadFile } from '../lib/api'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import HelpTip from '../components/HelpTip.vue'

/* ---------------- 类型（对应 docs/CONTRACT.md §5.6） ---------------- */
type SideType = 'sql' | 'table' | 'qa' | 'dataset' | 'inline'

interface ColumnMeta {
  name: string
  type?: string
}

interface DatasetRef {
  type: SideType
  sql?: string
  table?: string
  qa_id?: number
  dataset_id?: string
  columns?: string[]
  rows?: unknown[][]
  label?: string
}

interface SideForm {
  type: SideType
  sql: string
  table: string
  qaId: number | undefined
  datasetId: string
  inlineText: string
  label: string
  qaColumns: string[]
  uploadedFilename: string
  uploadedColumns: ColumnMeta[]
  uploadedRowCount: number | null
  uploading: boolean
}

interface AggForm {
  name: string
  dimensions: string[]
  measure: string
  agg: 'sum' | 'avg' | 'min' | 'max' | 'count'
}

interface TableItem {
  table: string
  row_count: number
  column_count: number
  source: string
  description: string
}

interface QaHistoryItem {
  id: number
  question: string
  answer_type: string
  intent: string | null
  created_at: string
}

interface UploadedDatasetResp {
  dataset_id: string
  filename: string
  columns: ColumnMeta[]
  row_count: number
  created_at: string
}

interface DiffSideInfo {
  ref: DatasetRef
  label: string
  row_count: number
  column_names: string[]
}

interface KeyCheck {
  ok: boolean
  duplicate_keys_a: number
  duplicate_keys_b: number
  samples_a: Record<string, unknown>[]
  samples_b: Record<string, unknown>[]
}

interface KeyDiff {
  only_in_a_count: number
  only_in_b_count: number
  common_count: number
  only_in_a: Record<string, unknown>[]
  only_in_b: Record<string, unknown>[]
}

interface ByColumnItem {
  column: string
  diff_count: number
  samples: Record<string, unknown>[]
}

interface FieldDiffSample {
  key: Record<string, unknown>
  column: string
  a: unknown
  b: unknown
  diff: unknown
}

interface FieldDiff {
  common_rows: number
  diff_rows: number
  diff_rate: number
  by_column: ByColumnItem[]
  samples: FieldDiffSample[]
}

interface AggRow {
  key: Record<string, unknown>
  a: unknown
  b: unknown
  diff: unknown
  equal: boolean
}

interface AggDiff {
  name: string
  dimensions: string[]
  measure: string
  agg: string
  rows: AggRow[]
  diff_count: number
  all_equal: boolean
}

interface DiffResult {
  id: number
  name: string
  status: string
  created_at: string
  duration_ms: number
  keys: string[]
  compare_columns: string[]
  tolerance: { abs: number; rel: number }
  side_a: DiffSideInfo
  side_b: DiffSideInfo
  key_check: KeyCheck
  row_count: { a: number; b: number; diff: number }
  key_diff: KeyDiff
  field_diff: FieldDiff
  aggregation_diff: AggDiff[]
  summary: string
  samples_truncated: boolean
}

interface DiffHistoryItem {
  id: number
  name: string
  status: string
  row_count_a: number | null
  row_count_b: number | null
  only_in_a: number
  only_in_b: number
  field_diff_rows: number
  duration_ms: number | null
  created_at: string
}

/* ---------------- 工具 ---------------- */
function makeSide(): SideForm {
  return {
    type: 'sql',
    sql: '',
    table: '',
    qaId: undefined,
    datasetId: '',
    inlineText: '',
    label: '',
    qaColumns: [],
    uploadedFilename: '',
    uploadedColumns: [],
    uploadedRowCount: null,
    uploading: false,
  }
}

function parseCsvCell(raw: string): unknown {
  const s = raw.trim()
  if (s === '') return null
  if (/^[+-]?\d+$/.test(s)) {
    const n = Number(s)
    if (Number.isSafeInteger(n)) return n
  }
  if (/^[+-]?(?:\d+\.\d*|\.\d+|\d+)(?:[eE][+-]?\d+)?$/.test(s)) {
    const n = Number(s)
    if (Number.isFinite(n)) return n
  }
  return s
}

/** 前端内联 CSV 解析（支持引号包裹、逗号、换行；首行为表头） */
function parseCsvText(text: string): { columns: string[]; rows: unknown[][] } {
  const records: string[][] = []
  let cur: string[] = []
  let field = ''
  let inQuotes = false
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          field += '"'
          i++
        } else {
          inQuotes = false
        }
      } else {
        field += ch
      }
      continue
    }
    if (ch === '"') {
      inQuotes = true
    } else if (ch === ',') {
      cur.push(field)
      field = ''
    } else if (ch === '\n' || ch === '\r') {
      if (ch === '\r' && text[i + 1] === '\n') i++
      cur.push(field)
      field = ''
      if (cur.some((c) => c.trim() !== '')) records.push(cur)
      cur = []
    } else {
      field += ch
    }
  }
  if (field !== '' || cur.length > 0) {
    cur.push(field)
    if (cur.some((c) => c.trim() !== '')) records.push(cur)
  }
  if (!records.length) throw new Error('CSV 内容为空')
  const columns = records[0].map((c) => c.trim())
  if (columns.some((c) => !c)) throw new Error('CSV 表头存在空列名')
  if (new Set(columns).size !== columns.length) throw new Error('CSV 表头存在重复列名')
  const rows = records.slice(1).map((rec) => columns.map((_, idx) => parseCsvCell(rec[idx] ?? '')))
  return { columns, rows }
}

function fmtVal(v: unknown): string {
  if (v === null || v === undefined) return 'NULL'
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}

function fmtKey(obj: Record<string, unknown> | null | undefined): string {
  if (!obj) return '（全局）'
  const entries = Object.entries(obj)
  if (!entries.length) return '（全局）'
  return entries.map(([k, v]) => `${k}=${fmtVal(v)}`).join('，')
}

function rateText(v: number): string {
  if (!Number.isFinite(v)) return '—'
  return `${(v * 100).toFixed(2)}%`
}

/* ---------------- 状态 ---------------- */
const sideA = reactive<SideForm>(makeSide())
const sideB = reactive<SideForm>(makeSide())
sideB.type = 'inline'

const form = reactive({
  name: '',
  keys: [] as string[],
  compareColumns: [] as string[],
  toleranceAbs: 0,
  toleranceRel: 0,
  sampleLimit: 50,
})
const aggs = ref<AggForm[]>([])

const tables = ref<TableItem[]>([])
const qaHistory = ref<QaHistoryItem[]>([])
const running = ref(false)
const loadingHistory = ref(false)
const loadingDetail = ref(false)
const result = ref<DiffResult | null>(null)
const history = ref<DiffHistoryItem[]>([])
const historyTotal = ref(0)

const sideTypes: { value: SideType; label: string }[] = [
  { value: 'sql', label: 'SQL 查询（演示库只读）' },
  { value: 'table', label: '表（演示库/上传表全表）' },
  { value: 'qa', label: 'QA 历史答案' },
  { value: 'dataset', label: '上传 CSV/XLSX 数据集' },
  { value: 'inline', label: '内联数据（粘贴 CSV）' },
]

const aggOptions = [
  { value: 'sum', label: 'sum（求和）' },
  { value: 'avg', label: 'avg（平均）' },
  { value: 'min', label: 'min（最小）' },
  { value: 'max', label: 'max（最大）' },
  { value: 'count', label: 'count（计数，measure 可为 *）' },
]

const columnOptions = computed<string[]>(() => {
  const set = new Set<string>()
  for (const side of [sideA, sideB]) {
    if (side.type === 'inline') {
      try {
        const parsed = parseCsvText(side.inlineText)
        parsed.columns.forEach((c) => set.add(c))
      } catch {
        /* 解析失败时忽略列选项 */
      }
    } else if (side.type === 'dataset') {
      side.uploadedColumns.forEach((c) => set.add(c.name))
    } else if (side.type === 'qa') {
      side.qaColumns.forEach((c) => set.add(c))
    }
  }
  return Array.from(set)
})

const inlinePreviewA = computed(() => inlinePreview(sideA))
const inlinePreviewB = computed(() => inlinePreview(sideB))

function inlinePreview(side: SideForm): { ok: boolean; text: string } {
  if (side.type !== 'inline') return { ok: true, text: '' }
  if (!side.inlineText.trim()) return { ok: false, text: '粘贴 CSV 文本（首行为表头）' }
  try {
    const parsed = parseCsvText(side.inlineText)
    return { ok: true, text: `已解析：${parsed.columns.length} 列 / ${parsed.rows.length} 行` }
  } catch (e) {
    return { ok: false, text: `解析失败：${errorMessage(e)}` }
  }
}

/* ---------------- 数据加载 ---------------- */
async function loadTables() {
  try {
    const resp = await getJson<{ items: TableItem[]; total: number }>('/api/tables')
    tables.value = resp.items || []
  } catch (e) {
    ElMessage.error(`加载表清单失败：${errorMessage(e)}`)
  }
}

async function loadQaHistory() {
  try {
    const resp = await getJson<{ items: QaHistoryItem[]; total: number }>(
      '/api/nlq/history?limit=50&answer_type=answer',
    )
    qaHistory.value = resp.items || []
  } catch (e) {
    ElMessage.error(`加载问数历史失败：${errorMessage(e)}`)
  }
}

async function loadHistory() {
  loadingHistory.value = true
  try {
    const resp = await getJson<{ items: DiffHistoryItem[]; total: number }>(
      `/api/diff${buildQuery({ limit: 20, offset: 0 })}`,
    )
    history.value = resp.items || []
    historyTotal.value = resp.total || 0
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingHistory.value = false
  }
}

async function onQaChange(side: SideForm) {
  side.qaColumns = []
  if (!side.qaId) return
  try {
    const ans = await getJson<{ table?: { columns?: { name: string }[] } | null }>(
      `/api/nlq/${side.qaId}`,
    )
    const cols = ans?.table?.columns
    if (Array.isArray(cols)) {
      side.qaColumns = cols.map((c) => String(c.name ?? c))
    }
  } catch {
    /* 历史不存在等错误在运行时给出明确提示 */
  }
}

function onFileA(file: UploadFile) {
  return onDatasetFileChange(file, sideA)
}

function onFileB(file: UploadFile) {
  return onDatasetFileChange(file, sideB)
}

async function onDatasetFileChange(file: UploadFile, side: SideForm) {
  const raw = file.raw
  if (!raw) return
  side.uploading = true
  try {
    const fd = new FormData()
    fd.append('file', raw)
    const resp = await uploadFile<UploadedDatasetResp>('/api/diff/datasets', fd)
    side.datasetId = resp.dataset_id
    side.uploadedFilename = resp.filename
    side.uploadedColumns = resp.columns || []
    side.uploadedRowCount = resp.row_count
    ElMessage.success(
      `已上传数据集 ${resp.dataset_id}：${resp.filename}（${resp.row_count} 行，${resp.columns.length} 列）`,
    )
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    side.uploading = false
  }
}

/* ---------------- 构建请求 ---------------- */
function buildRef(side: SideForm, sideName: string): DatasetRef {
  const refObj: DatasetRef = { type: side.type }
  if (side.label.trim()) refObj.label = side.label.trim()
  if (side.type === 'sql') {
    if (!side.sql.trim()) throw new Error(`${sideName} SQL 不能为空`)
    refObj.sql = side.sql.trim()
  } else if (side.type === 'table') {
    if (!side.table) throw new Error(`${sideName} 请选择表`)
    refObj.table = side.table
  } else if (side.type === 'qa') {
    if (!side.qaId) throw new Error(`${sideName} 请选择或填写问答历史 ID`)
    refObj.qa_id = side.qaId
  } else if (side.type === 'dataset') {
    if (!side.datasetId.trim()) throw new Error(`${sideName} 请上传 CSV/XLSX 或填写数据集 ID`)
    refObj.dataset_id = side.datasetId.trim()
  } else {
    const parsed = parseCsvText(side.inlineText)
    if (!parsed.columns.length) throw new Error(`${sideName} 内联数据缺少列`)
    refObj.columns = parsed.columns
    refObj.rows = parsed.rows
  }
  return refObj
}

async function runDiff() {
  if (!form.keys.length) {
    ElMessage.warning('请至少选择一个对齐键（keys）')
    return
  }
  let sideARef: DatasetRef
  let sideBRef: DatasetRef
  try {
    sideARef = buildRef(sideA, 'A 侧')
    sideBRef = buildRef(sideB, 'B 侧')
  } catch (e) {
    ElMessage.warning(errorMessage(e))
    return
  }
  const aggList: AggForm[] = []
  for (const [idx, a] of aggs.value.entries()) {
    if (!a.name.trim() && !a.measure.trim()) continue
    if (!a.name.trim()) {
      ElMessage.warning(`第 ${idx + 1} 个聚合对拍项缺少名称`)
      return
    }
    if (!a.measure.trim()) {
      ElMessage.warning(`聚合对拍项「${a.name}」缺少 measure 列`)
      return
    }
    aggList.push({
      name: a.name.trim(),
      dimensions: [...a.dimensions],
      measure: a.measure.trim(),
      agg: a.agg,
    })
  }
  const payload: Record<string, unknown> = {
    side_a: sideARef,
    side_b: sideBRef,
    keys: form.keys,
    tolerance: {
      abs: Number.isFinite(Number(form.toleranceAbs)) ? Number(form.toleranceAbs) : 0,
      rel: Number.isFinite(Number(form.toleranceRel)) ? Number(form.toleranceRel) : 0,
    },
    sample_limit: Number(form.sampleLimit) || 50,
  }
  if (form.name.trim()) payload.name = form.name.trim()
  if (form.compareColumns.length) payload.compare_columns = form.compareColumns
  if (aggList.length) payload.aggregations = aggList

  running.value = true
  try {
    const resp = await postJson<DiffResult>('/api/diff/run', payload)
    result.value = resp
    ElMessage[resp.status === 'PASS' ? 'success' : 'warning'](
      `对拍完成：${resp.status}（#${resp.id}）`,
    )
    await loadHistory()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    running.value = false
  }
}

async function loadDiffDetail(diffId: number) {
  loadingDetail.value = true
  try {
    result.value = await getJson<DiffResult>(`/api/diff/${diffId}`)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingDetail.value = false
  }
}

function exportUrl(diffId: number, format: 'html' | 'json'): string {
  return `/api/diff/${diffId}/export?format=${format}`
}

function addAgg() {
  aggs.value.push({ name: '', dimensions: [], measure: '', agg: 'sum' })
}

function removeAgg(idx: number) {
  aggs.value.splice(idx, 1)
}

function resetForm() {
  Object.assign(sideA, makeSide())
  Object.assign(sideB, makeSide())
  sideB.type = 'inline'
  form.name = ''
  form.keys = []
  form.compareColumns = []
  form.toleranceAbs = 0
  form.toleranceRel = 0
  form.sampleLimit = 50
  aggs.value = []
}

onMounted(async () => {
  await Promise.all([loadTables(), loadQaHistory(), loadHistory()])
})
</script>

<template>
  <div class="diff-page">
    <PageHeader
      title="对拍"
      desc="把两份结果集按对齐键逐行、逐字段、按聚合值比对：键唯一性 → 行数差 → 键差集 → 同键字段差异 → 按维度聚合对拍，输出 PASS / FAIL 与可导出报告。"
    >
      <template #title-extra>
        <HelpTip term="diff" />
      </template>
    </PageHeader>

    <!-- 配置区 -->
    <section class="panel config-panel">
      <div class="panel-head">
        <div class="panel-title">对拍配置</div>
        <span class="panel-sub">两侧来源支持 SQL / 表 / QA 历史答案 / 上传数据集 / 内联 CSV</span>
      </div>
      <div class="panel-body">
        <div class="name-row">
          <label class="field-label">任务名称</label>
          <el-input v-model="form.name" placeholder="例如：月度办件量对拍" style="max-width: 380px" />
        </div>

        <div class="side-grid">
          <div class="side-box">
            <div class="side-title">
              <span class="side-badge">A</span>
              A 侧来源
            </div>
            <el-form label-width="74px" size="small">
              <el-form-item label="类型">
                <el-select v-model="sideA.type" style="width: 100%">
                  <el-option v-for="t in sideTypes" :key="t.value" :label="t.label" :value="t.value" />
                </el-select>
              </el-form-item>
              <el-form-item label="标签">
                <el-input v-model="sideA.label" placeholder="可选，例如：A侧：演示库直接统计" />
              </el-form-item>
              <template v-if="sideA.type === 'sql'">
                <el-form-item label="SQL">
                  <el-input
                    v-model="sideA.sql"
                    type="textarea"
                    :rows="5"
                    class="mono-input"
                    placeholder="单条只读 SELECT / WITH 查询（最多 200,000 行）"
                  />
                </el-form-item>
              </template>
              <template v-else-if="sideA.type === 'table'">
                <el-form-item label="表">
                  <el-select v-model="sideA.table" filterable placeholder="选择演示库/上传表" style="width: 100%">
                    <el-option
                      v-for="t in tables"
                      :key="t.table"
                      :label="`${t.table}（${t.row_count} 行，${t.source === 'demo' ? '演示' : '上传'}）`"
                      :value="t.table"
                    />
                  </el-select>
                </el-form-item>
              </template>
              <template v-else-if="sideA.type === 'qa'">
                <el-form-item label="问答 ID">
                  <el-input-number
                    v-model="sideA.qaId"
                    :min="1"
                    :controls="false"
                    placeholder="qa_id"
                    style="width: 130px"
                    @change="onQaChange(sideA)"
                  />
                </el-form-item>
                <el-form-item label="从历史选">
                  <el-select
                    v-model="sideA.qaId"
                    filterable
                    clearable
                    placeholder="选择问数历史（answer）"
                    style="width: 100%"
                    @change="onQaChange(sideA)"
                  >
                    <el-option v-for="q in qaHistory" :key="q.id" :label="`#${q.id} ${q.question}`" :value="q.id" />
                  </el-select>
                </el-form-item>
              </template>
              <template v-else-if="sideA.type === 'dataset'">
                <el-form-item label="上传文件">
                  <el-upload :auto-upload="false" :show-file-list="false" accept=".csv,.xlsx" :on-change="onFileA">
                    <el-button size="small" :loading="sideA.uploading">选择 CSV/XLSX 上传</el-button>
                  </el-upload>
                </el-form-item>
                <el-form-item label="数据集 ID">
                  <el-input v-model="sideA.datasetId" placeholder="ds_xxxxxxxx" />
                </el-form-item>
                <div v-if="sideA.uploadedFilename" class="muted side-info">
                  已上传：{{ sideA.uploadedFilename }}（{{ sideA.uploadedRowCount }} 行，列：
                  {{ sideA.uploadedColumns.map((c) => c.name).join('、') || '—' }}）
                </div>
              </template>
              <template v-else>
                <el-form-item label="CSV 文本">
                  <el-input
                    v-model="sideA.inlineText"
                    type="textarea"
                    :rows="5"
                    class="mono-input"
                    placeholder="粘贴 CSV：首行为表头，例如&#10;region_code,cnt&#10;QC01,1234"
                  />
                </el-form-item>
                <div class="side-info" :class="inlinePreviewA.ok ? 'muted' : 'bad'">{{ inlinePreviewA.text }}</div>
              </template>
            </el-form>
          </div>

          <div class="side-box">
            <div class="side-title">
              <span class="side-badge">B</span>
              B 侧来源
            </div>
            <el-form label-width="74px" size="small">
              <el-form-item label="类型">
                <el-select v-model="sideB.type" style="width: 100%">
                  <el-option v-for="t in sideTypes" :key="t.value" :label="t.label" :value="t.value" />
                </el-select>
              </el-form-item>
              <el-form-item label="标签">
                <el-input v-model="sideB.label" placeholder="可选，例如：B侧：基线 CSV" />
              </el-form-item>
              <template v-if="sideB.type === 'sql'">
                <el-form-item label="SQL">
                  <el-input
                    v-model="sideB.sql"
                    type="textarea"
                    :rows="5"
                    class="mono-input"
                    placeholder="单条只读 SELECT / WITH 查询（最多 200,000 行）"
                  />
                </el-form-item>
              </template>
              <template v-else-if="sideB.type === 'table'">
                <el-form-item label="表">
                  <el-select v-model="sideB.table" filterable placeholder="选择演示库/上传表" style="width: 100%">
                    <el-option
                      v-for="t in tables"
                      :key="t.table"
                      :label="`${t.table}（${t.row_count} 行，${t.source === 'demo' ? '演示' : '上传'}）`"
                      :value="t.table"
                    />
                  </el-select>
                </el-form-item>
              </template>
              <template v-else-if="sideB.type === 'qa'">
                <el-form-item label="问答 ID">
                  <el-input-number
                    v-model="sideB.qaId"
                    :min="1"
                    :controls="false"
                    placeholder="qa_id"
                    style="width: 130px"
                    @change="onQaChange(sideB)"
                  />
                </el-form-item>
                <el-form-item label="从历史选">
                  <el-select
                    v-model="sideB.qaId"
                    filterable
                    clearable
                    placeholder="选择问数历史（answer）"
                    style="width: 100%"
                    @change="onQaChange(sideB)"
                  >
                    <el-option v-for="q in qaHistory" :key="q.id" :label="`#${q.id} ${q.question}`" :value="q.id" />
                  </el-select>
                </el-form-item>
              </template>
              <template v-else-if="sideB.type === 'dataset'">
                <el-form-item label="上传文件">
                  <el-upload :auto-upload="false" :show-file-list="false" accept=".csv,.xlsx" :on-change="onFileB">
                    <el-button size="small" :loading="sideB.uploading">选择 CSV/XLSX 上传</el-button>
                  </el-upload>
                </el-form-item>
                <el-form-item label="数据集 ID">
                  <el-input v-model="sideB.datasetId" placeholder="ds_xxxxxxxx" />
                </el-form-item>
                <div v-if="sideB.uploadedFilename" class="muted side-info">
                  已上传：{{ sideB.uploadedFilename }}（{{ sideB.uploadedRowCount }} 行，列：
                  {{ sideB.uploadedColumns.map((c) => c.name).join('、') || '—' }}）
                </div>
              </template>
              <template v-else>
                <el-form-item label="CSV 文本">
                  <el-input
                    v-model="sideB.inlineText"
                    type="textarea"
                    :rows="5"
                    class="mono-input"
                    placeholder="粘贴 CSV：首行为表头，例如&#10;region_code,cnt&#10;QC01,1234"
                  />
                </el-form-item>
                <div class="side-info" :class="inlinePreviewB.ok ? 'muted' : 'bad'">{{ inlinePreviewB.text }}</div>
              </template>
            </el-form>
          </div>
        </div>

        <div class="config-group">
          <div class="group-title">
            <span>对齐键 / 对比列 / 容差 / 聚合对拍</span>
            <HelpTip term="baseline" />
          </div>
          <el-form label-width="96px" size="small">
            <el-row :gutter="16">
              <el-col :xs="24" :md="12">
                <el-form-item label="对齐键">
                  <el-select
                    v-model="form.keys"
                    multiple
                    filterable
                    allow-create
                    default-first-option
                    placeholder="必选：两侧都必须包含的对齐键列"
                    style="width: 100%"
                  >
                    <el-option v-for="c in columnOptions" :key="c" :label="c" :value="c" />
                  </el-select>
                </el-form-item>
              </el-col>
              <el-col :xs="24" :md="12">
                <el-form-item label="对比列">
                  <el-select
                    v-model="form.compareColumns"
                    multiple
                    filterable
                    allow-create
                    default-first-option
                    placeholder="可选：留空则默认两侧除 keys 外的共有列"
                    style="width: 100%"
                  >
                    <el-option v-for="c in columnOptions" :key="c" :label="c" :value="c" />
                  </el-select>
                </el-form-item>
              </el-col>
            </el-row>
            <el-row :gutter="16">
              <el-col :xs="24" :md="12">
                <el-form-item label="数值容差">
                  <div class="inline-fields">
                    <span class="muted">abs</span>
                    <el-input-number v-model="form.toleranceAbs" :min="0" :step="0.0001" :precision="6" controls-position="right" style="width: 126px" />
                    <span class="muted">rel</span>
                    <el-input-number v-model="form.toleranceRel" :min="0" :step="0.001" :precision="6" controls-position="right" style="width: 126px" />
                    <span class="muted">|a-b| ≤ abs + rel×|b|</span>
                  </div>
                </el-form-item>
              </el-col>
              <el-col :xs="24" :md="12">
                <el-form-item label="sample_limit">
                  <el-input-number v-model="form.sampleLimit" :min="1" :max="500" :step="10" controls-position="right" style="width: 140px" />
                  <span class="muted" style="margin-left: 8px">各差异样本列表最多条数（1~500，默认 50）</span>
                </el-form-item>
              </el-col>
            </el-row>

            <el-form-item label="聚合对拍">
              <div style="width: 100%">
                <div v-for="(a, idx) in aggs" :key="idx" class="agg-row">
                  <el-input v-model="a.name" placeholder="名称，如：总计" style="width: 150px" />
                  <el-select v-model="a.dimensions" multiple filterable allow-create default-first-option placeholder="分组维度（空=全局）" style="width: 210px">
                    <el-option v-for="c in columnOptions" :key="c" :label="c" :value="c" />
                  </el-select>
                  <el-select v-model="a.measure" filterable allow-create default-first-option placeholder="measure 列" style="width: 150px">
                    <el-option label="*（计数行数）" value="*" />
                    <el-option v-for="c in columnOptions" :key="c" :label="c" :value="c" />
                  </el-select>
                  <el-select v-model="a.agg" style="width: 186px">
                    <el-option v-for="op in aggOptions" :key="op.value" :label="op.label" :value="op.value" />
                  </el-select>
                  <el-button link type="danger" @click="removeAgg(idx)">移除</el-button>
                </div>
                <el-button size="small" @click="addAgg">+ 添加聚合对拍项</el-button>
                <span class="muted" style="margin-left: 8px">可选：按维度分组对 sum/avg/min/max/count 做全外对齐比对</span>
              </div>
            </el-form-item>
          </el-form>
        </div>

        <div class="config-actions">
          <el-button type="primary" :loading="running" @click="runDiff">
            <AppIcon name="play" :size="14" style="margin-right: 6px" />开始对拍
          </el-button>
          <el-button @click="resetForm">重置配置</el-button>
          <span class="hint">
            提示：SQL / 表来源在演示库只读执行（单侧最多 200,000 行，护栏拦截写操作/多语句/注释）；重复键会直接判定 FAIL 并跳过字段与聚合对拍。
          </span>
        </div>
      </div>
    </section>

    <!-- 结果区 -->
    <el-card v-if="result" v-loading="loadingDetail" shadow="never" class="page-card result-panel">
      <div class="result-head">
        <div class="result-head-left">
          <span class="result-id">对拍结果 #{{ result.id }}</span>
          <span class="verdict-label" :class="result.status === 'PASS' ? 'is-pass' : 'is-fail'">
            {{ result.status === 'PASS' ? 'PASS 通过' : 'FAIL 不一致' }}
          </span>
          <span class="tertiary">{{ result.name }} · {{ result.created_at }} · 耗时 {{ result.duration_ms }} ms</span>
        </div>
        <div class="row-gap">
          <a :href="exportUrl(result.id, 'html')" target="_blank" class="export-link">导出 HTML 报告</a>
          <a :href="exportUrl(result.id, 'json')" target="_blank" class="export-link">导出 JSON</a>
        </div>
      </div>

      <div class="verdict-banner" :class="result.status === 'PASS' ? 'is-pass' : 'is-fail'">
        <div class="verdict-mark">
          <AppIcon :name="result.status === 'PASS' ? 'check' : 'alert'" :size="18" :stroke-width="2" />
        </div>
        <div class="verdict-body">
          <div class="verdict-title">结论 {{ result.status }}</div>
          <div class="verdict-summary">{{ result.summary }}</div>
        </div>
      </div>

      <div v-if="result.samples_truncated" class="callout yellow" style="margin-bottom: 14px">
        <span class="callout-icon"><AppIcon name="alert" :size="15" /></span>
        <div class="callout-body">差异样本已按 sample_limit 截断显示，各项计数为全量精确值。</div>
      </div>

      <!-- 两侧来源 & 行数对比 -->
      <div class="result-section">
        <div class="result-section-head">
          <div class="result-section-title">行数对比 <span class="tertiary">行数差（A-B）：</span>
            <span :class="result.row_count.diff === 0 ? 'ok' : 'bad'">{{ result.row_count.diff }}</span>
          </div>
          <span class="tertiary">
            对齐键：{{ result.keys.join('、') }} · 对比列：{{ result.compare_columns.join('、') || '（无）' }} · 容差 abs={{ result.tolerance.abs }} / rel={{ result.tolerance.rel }}
          </span>
        </div>
        <div class="side-summary-grid">
          <div class="side-summary">
            <div class="side-summary-top">
              <span class="side-badge">A</span>
              <span class="soft-tag blue">{{ result.side_a.ref?.type }}</span>
              <span class="side-summary-label">{{ result.side_a.label }}</span>
            </div>
            <div class="side-summary-rows tabular">{{ result.side_a.row_count }} 行</div>
            <div class="tertiary mono">列：{{ result.side_a.column_names.join('、') }}</div>
          </div>
          <div class="side-summary">
            <div class="side-summary-top">
              <span class="side-badge">B</span>
              <span class="soft-tag blue">{{ result.side_b.ref?.type }}</span>
              <span class="side-summary-label">{{ result.side_b.label }}</span>
            </div>
            <div class="side-summary-rows tabular">{{ result.side_b.row_count }} 行</div>
            <div class="tertiary mono">列：{{ result.side_b.column_names.join('、') }}</div>
          </div>
          <div class="side-summary diff-summary">
            <div class="tertiary">行数差（A - B）</div>
            <div class="side-summary-rows tabular" :class="result.row_count.diff === 0 ? 'ok' : 'bad'">
              {{ result.row_count.diff > 0 ? '+' : '' }}{{ result.row_count.diff }}
            </div>
            <div class="tertiary">A {{ result.row_count.a }} vs B {{ result.row_count.b }}</div>
          </div>
        </div>
      </div>

      <!-- 键唯一性 -->
      <div class="result-section">
        <div class="result-section-head">
          <div class="result-section-title">键唯一性检查</div>
          <span class="soft-tag" :class="result.key_check.ok ? 'green' : 'red'">
            {{ result.key_check.ok ? '键唯一' : '存在重复键' }}
          </span>
        </div>
        <div v-if="!result.key_check.ok" class="callout red" style="margin-bottom: 8px">
          <span class="callout-icon"><AppIcon name="alert" :size="15" /></span>
          <div class="callout-body">
            存在重复键：A 侧多出 {{ result.key_check.duplicate_keys_a }} 行，B 侧多出 {{ result.key_check.duplicate_keys_b }} 行；已跳过字段差异与聚合对拍。
          </div>
        </div>
        <div v-else class="callout green">
          <span class="callout-icon"><AppIcon name="check" :size="15" /></span>
          <div class="callout-body">两侧对齐键均唯一，可进行键对齐与字段/聚合对拍。</div>
        </div>
        <table
          v-if="result.key_check.samples_a.length || result.key_check.samples_b.length"
          class="data-table mini-table"
          style="margin-top: 10px"
        >
          <thead>
            <tr>
              <th style="width: 80px">侧</th>
              <th style="width: 150px">重复键多出行数</th>
              <th>重复键样本（含全部键列对象）</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in [
              { side: 'A 侧', count: result.key_check.duplicate_keys_a, samples: result.key_check.samples_a },
              { side: 'B 侧', count: result.key_check.duplicate_keys_b, samples: result.key_check.samples_b },
            ]" :key="row.side">
              <td>{{ row.side }}</td>
              <td class="tabular">{{ row.count }}</td>
              <td>
                <span v-if="!row.samples.length" class="muted">无</span>
                <div v-for="(s, i) in row.samples" :key="i" class="mono">{{ fmtKey(s) }}</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <!-- 键差集 -->
      <div class="result-section">
        <div class="result-section-head">
          <div class="result-section-title">键差集（全外连接）</div>
        </div>
        <div class="stat-inline-grid">
          <div class="stat-inline">
            <span class="stat-inline-k">仅在 A 侧</span>
            <span class="stat-inline-v tabular" :class="result.key_diff.only_in_a_count ? 'bad' : ''">{{ result.key_diff.only_in_a_count }}</span>
          </div>
          <div class="stat-inline">
            <span class="stat-inline-k">仅在 B 侧</span>
            <span class="stat-inline-v tabular" :class="result.key_diff.only_in_b_count ? 'bad' : ''">{{ result.key_diff.only_in_b_count }}</span>
          </div>
          <div class="stat-inline">
            <span class="stat-inline-k">共有键</span>
            <span class="stat-inline-v tabular">{{ result.key_diff.common_count }}</span>
          </div>
        </div>
        <div class="key-diff-grid">
          <div>
            <div class="sub-title">仅在 A 侧（{{ result.key_diff.only_in_a_count }} 个，样本 {{ result.key_diff.only_in_a.length }} 条）</div>
            <table class="data-table mini-table">
              <thead><tr><th>键值</th></tr></thead>
              <tbody>
                <tr v-for="(k, i) in result.key_diff.only_in_a" :key="i"><td class="mono">{{ fmtKey(k) }}</td></tr>
                <tr v-if="!result.key_diff.only_in_a.length"><td class="muted">无</td></tr>
              </tbody>
            </table>
          </div>
          <div>
            <div class="sub-title">仅在 B 侧（{{ result.key_diff.only_in_b_count }} 个，样本 {{ result.key_diff.only_in_b.length }} 条）</div>
            <table class="data-table mini-table">
              <thead><tr><th>键值</th></tr></thead>
              <tbody>
                <tr v-for="(k, i) in result.key_diff.only_in_b" :key="i"><td class="mono">{{ fmtKey(k) }}</td></tr>
                <tr v-if="!result.key_diff.only_in_b.length"><td class="muted">无</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- 字段差异 -->
      <div class="result-section">
        <div class="result-section-head">
          <div class="result-section-title">字段差异</div>
          <span class="soft-tag" :class="result.field_diff.diff_rows === 0 ? 'green' : 'red'">
            {{ result.field_diff.diff_rows === 0 ? '无字段差异' : `${result.field_diff.diff_rows} 行差异` }}
          </span>
        </div>
        <div class="stat-inline-grid">
          <div class="stat-inline">
            <span class="stat-inline-k">共有行（common_rows）</span>
            <span class="stat-inline-v tabular">{{ result.field_diff.common_rows }}</span>
          </div>
          <div class="stat-inline">
            <span class="stat-inline-k">差异行（diff_rows）</span>
            <span class="stat-inline-v tabular" :class="result.field_diff.diff_rows === 0 ? 'ok' : 'bad'">{{ result.field_diff.diff_rows }}</span>
          </div>
          <div class="stat-inline">
            <span class="stat-inline-k">差异率（diff_rate）</span>
            <span class="stat-inline-v tabular">{{ rateText(result.field_diff.diff_rate) }}<span class="stat-inline-sub">（{{ result.field_diff.diff_rate }}）</span></span>
          </div>
        </div>
        <div class="sub-title">按列汇总（按 compare_columns 顺序）</div>
        <table class="data-table mini-table">
          <thead>
            <tr>
              <th style="width: 160px">列</th>
              <th style="width: 100px">差异行数</th>
              <th>列内差异样本（键 + a / b / diff）</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="col in result.field_diff.by_column" :key="col.column">
              <td class="mono">{{ col.column }}</td>
              <td class="tabular" :class="col.diff_count ? 'bad' : ''">{{ col.diff_count }}</td>
              <td>
                <span v-if="!col.samples.length" class="muted">无</span>
                <div v-for="(s, i) in col.samples" :key="i" class="mono">
                  {{ fmtKey(s) }} → a={{ fmtVal(s.a) }}，b={{ fmtVal(s.b) }}，diff={{ fmtVal(s.diff) }}
                </div>
              </td>
            </tr>
            <tr v-if="!result.field_diff.by_column.length"><td colspan="3" class="muted">无对比列</td></tr>
          </tbody>
        </table>
        <div class="sub-title">差异样本（跨列汇总）</div>
        <table class="data-table mini-table">
          <thead>
            <tr>
              <th>键</th>
              <th style="width: 100px">列</th>
              <th style="width: 110px">A 值</th>
              <th style="width: 110px">B 值</th>
              <th style="width: 110px">差值（a-b）</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(s, i) in result.field_diff.samples" :key="i">
              <td class="mono">{{ fmtKey(s.key) }}</td>
              <td class="mono">{{ s.column }}</td>
              <td class="mono">{{ fmtVal(s.a) }}</td>
              <td class="mono">{{ fmtVal(s.b) }}</td>
              <td class="mono">{{ fmtVal(s.diff) }}</td>
            </tr>
            <tr v-if="!result.field_diff.samples.length"><td colspan="5" class="muted">无字段差异样本</td></tr>
          </tbody>
        </table>
      </div>

      <!-- 聚合对拍 -->
      <div class="result-section">
        <div class="result-section-head">
          <div class="result-section-title">聚合对拍</div>
        </div>
        <div v-if="!result.aggregation_diff.length" class="muted">未配置聚合对拍项。</div>
        <div v-for="(agg, idx) in result.aggregation_diff" :key="idx" class="agg-result">
          <div class="agg-result-head">
            <div>
              <span class="agg-name">{{ agg.name }}</span>
              <span class="muted" style="margin-left: 8px">
                （dimensions={{ agg.dimensions.length ? agg.dimensions.join('、') : '空(全局)' }}，measure={{ agg.measure }}，agg={{ agg.agg }}）
              </span>
            </div>
            <span class="soft-tag" :class="agg.all_equal ? 'green' : 'red'">
              {{ agg.all_equal ? '全部一致' : `${agg.diff_count} 组不一致` }}
            </span>
          </div>
          <table class="data-table mini-table">
            <thead>
              <tr>
                <th>分组键</th>
                <th style="width: 110px">A 侧值</th>
                <th style="width: 110px">B 侧值</th>
                <th style="width: 110px">差值（a-b）</th>
                <th style="width: 96px">是否一致</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="(row, ri) in agg.rows" :key="ri">
                <td class="mono">{{ fmtKey(row.key) }}</td>
                <td class="mono">{{ fmtVal(row.a) }}</td>
                <td class="mono">{{ fmtVal(row.b) }}</td>
                <td class="mono">{{ fmtVal(row.diff) }}</td>
                <td>
                  <span class="soft-tag" :class="row.equal ? 'green' : 'red'">{{ row.equal ? '一致' : '不一致' }}</span>
                </td>
              </tr>
              <tr v-if="!agg.rows.length"><td colspan="5" class="muted">无分组</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    </el-card>

    <!-- 历史 -->
    <el-card shadow="never" class="page-card history-panel">
      <template #header>
        <div class="card-head">
          <span class="panel-title">对拍历史 <span class="panel-sub">共 {{ historyTotal }} 条，显示最近 {{ history.length }} 条</span></span>
          <el-button size="small" :loading="loadingHistory" @click="loadHistory">
            <AppIcon name="refresh" :size="14" style="margin-right: 5px" />刷新
          </el-button>
        </div>
      </template>
      <el-table
        :data="history"
        v-loading="loadingHistory"
        size="small"
        empty-text="暂无对拍记录，配置 A/B 两侧后点击「开始对拍」"
      >
        <el-table-column prop="id" label="ID" width="66" />
        <el-table-column prop="name" label="名称" min-width="180" show-overflow-tooltip />
        <el-table-column label="结论" width="86">
          <template #default="{ row }">
            <el-tag size="small" :type="row.status === 'PASS' ? 'success' : 'danger'">
              {{ row.status }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="行数 A / B" width="116">
          <template #default="{ row }">{{ row.row_count_a ?? '—' }} / {{ row.row_count_b ?? '—' }}</template>
        </el-table-column>
        <el-table-column label="键差 A\B / B\A" width="128">
          <template #default="{ row }">{{ row.only_in_a }} / {{ row.only_in_b }}</template>
        </el-table-column>
        <el-table-column prop="field_diff_rows" label="字段差异行" width="98" />
        <el-table-column label="耗时" width="86">
          <template #default="{ row }">{{ row.duration_ms ?? '—' }} ms</template>
        </el-table-column>
        <el-table-column prop="created_at" label="执行时间" width="168" />
        <el-table-column label="操作" width="140">
          <template #default="{ row }">
            <el-button link type="primary" size="small" @click="loadDiffDetail(row.id)">查看结果</el-button>
            <a :href="exportUrl(row.id, 'html')" target="_blank" class="table-link">HTML</a>
          </template>
        </el-table-column>
      </el-table>
    </el-card>
  </div>
</template>

<style scoped>
.name-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 14px;
}

.field-label {
  font-size: 13px;
  font-weight: 500;
  color: var(--text-secondary);
  white-space: nowrap;
}

.side-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 14px;
}

.side-box {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px 0;
  background: var(--bg-subtle);
  min-width: 0;
}

.side-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-weight: 600;
  font-size: 13.5px;
  color: var(--text-primary);
  margin-bottom: 10px;
}

.side-badge {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 20px;
  height: 20px;
  border-radius: 5px;
  background: #fff;
  border: 1px solid var(--border-strong);
  font-size: 11px;
  font-weight: 700;
  color: var(--text-secondary);
  flex: 0 0 auto;
}

.side-info {
  margin: -6px 0 10px 74px;
  font-size: 12px;
  line-height: 1.55;
  word-break: break-word;
}

.bad {
  color: var(--tag-red-fg);
  font-weight: 600;
}

.ok {
  color: var(--tag-green-fg);
  font-weight: 600;
}

.config-group {
  margin-top: 16px;
  padding-top: 4px;
  border-top: 1px solid var(--divider);
}

.group-title {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
  margin: 12px 0 12px;
}

.inline-fields {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.agg-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.config-actions {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 6px;
  padding-top: 14px;
  border-top: 1px solid var(--divider);
}

.config-actions .hint {
  flex: 1 1 300px;
  min-width: 200px;
}

.mono-input :deep(textarea) {
  font-family: var(--font-mono);
  font-size: 12.5px;
}

/* ---------- 结果区 ---------- */
.result-panel {
  margin-top: 18px;
}

.result-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 14px;
}

.result-head-left {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.result-id {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
}

.verdict-label {
  display: inline-flex;
  align-items: center;
  height: 24px;
  padding: 0 9px;
  border-radius: 5px;
  font-size: 12.5px;
  font-weight: 600;
}

.verdict-label.is-pass {
  background: var(--tag-green-bg);
  color: var(--tag-green-fg);
}

.verdict-label.is-fail {
  background: var(--tag-red-bg);
  color: var(--tag-red-fg);
}

.export-link {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 4px 10px;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius-sm);
  color: var(--text-primary);
  font-size: 12.5px;
  line-height: 1.5;
  text-decoration: none;
  background: #fff;
  transition: background 0.12s ease;
}

.export-link:hover {
  background: var(--bg-subtle);
  text-decoration: none;
}

.verdict-banner {
  display: flex;
  align-items: flex-start;
  gap: 12px;
  padding: 14px 16px;
  border-radius: var(--radius);
  border: 1px solid transparent;
  margin-bottom: 16px;
}

.verdict-banner.is-pass {
  background: var(--tag-green-bg);
  border-color: #d6e5d4;
}

.verdict-banner.is-fail {
  background: var(--tag-red-bg);
  border-color: #f5d0d1;
}

.verdict-mark {
  width: 32px;
  height: 32px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: 0 0 auto;
  background: rgba(255, 255, 255, 0.7);
}

.verdict-banner.is-pass .verdict-mark {
  color: var(--tag-green-fg);
}

.verdict-banner.is-fail .verdict-mark {
  color: var(--tag-red-fg);
}

.verdict-title {
  font-size: 15px;
  font-weight: 700;
  letter-spacing: 0.01em;
  line-height: 1.4;
}

.verdict-banner.is-pass .verdict-title,
.verdict-banner.is-pass .verdict-summary {
  color: #2f5a41;
}

.verdict-banner.is-fail .verdict-title,
.verdict-banner.is-fail .verdict-summary {
  color: #983632;
}

.verdict-summary {
  font-size: 13.5px;
  line-height: 1.65;
  margin-top: 2px;
}

.result-section {
  padding: 16px 0 4px;
  border-top: 1px solid var(--divider);
}

.result-section-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 10px;
}

.result-section-title {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 14px;
  font-weight: 600;
  color: var(--text-primary);
}

.side-summary-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.side-summary {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 10px 12px;
  background: #fff;
  min-width: 0;
}

.side-summary.diff-summary {
  background: var(--bg-subtle);
}

.side-summary-top {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.side-summary-label {
  font-size: 12.5px;
  color: var(--text-secondary);
  word-break: break-word;
}

.side-summary-rows {
  font-size: 20px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--text-primary);
  margin: 4px 0 2px;
}

.stat-inline-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin-bottom: 12px;
}

.stat-inline {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 9px 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #fff;
  min-width: 0;
}

.stat-inline-k {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.stat-inline-v {
  font-size: 18px;
  font-weight: 600;
  line-height: 1.4;
  color: var(--text-primary);
}

.stat-inline-sub {
  font-size: 11.5px;
  font-weight: 400;
  color: var(--text-tertiary);
  margin-left: 4px;
}

.key-diff-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}

.sub-title {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-secondary);
  margin: 12px 0 6px;
}

.key-diff-grid .sub-title {
  margin-top: 0;
}

.mini-table {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
}

.mini-table th {
  background: var(--bg-subtle);
  padding: 7px 10px;
}

.mini-table td {
  padding: 7px 10px;
  font-size: 12.5px;
}

.agg-result {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 10px 12px;
  margin-bottom: 10px;
  background: #fff;
}

.agg-result-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-bottom: 8px;
}

.agg-name {
  font-weight: 600;
  font-size: 13.5px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
}

.table-link {
  margin-left: 8px;
  color: var(--accent);
  text-decoration: none;
  font-size: 12px;
}

.table-link:hover {
  text-decoration: underline;
}

@media (max-width: 900px) {
  .side-grid,
  .side-summary-grid,
  .stat-inline-grid,
  .key-diff-grid {
    grid-template-columns: 1fr;
  }
}
</style>
