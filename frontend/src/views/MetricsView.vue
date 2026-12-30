<script setup lang="ts">
/**
 * 口径中心：口径列表/新建/编辑/详情/版本历史与差异/回滚/启停/SQL 导入草案确认入库。
 * 接口契约见 docs/CONTRACT.md §4.3 / §5.1。页面自包含，不修改共享文件。
 */
import { onMounted, reactive, ref } from 'vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import type { UploadFile } from 'element-plus'
import { buildQuery, delJson, errorMessage, getJson, postJson, putJson } from '../lib/api'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import HelpTip from '../components/HelpTip.vue'

// ----------------------------- 类型定义 -----------------------------
interface DimensionJoin {
  table: string
  on: string
}

interface DimensionDef {
  code: string
  name: string
  field: string
  label_field: string | null
  joins: DimensionJoin[]
}

interface FilterCondition {
  field: string
  op: string
  value: unknown
  semantic?: string | null
}

interface BaseJoin {
  table: string
  on: string
}

interface Metric {
  id: string
  name: string
  aliases: string[]
  definition: string
  base_table: string
  base_joins: BaseJoin[]
  dimensions: DimensionDef[]
  filters: FilterCondition[]
  time_field: string
  formula: string
  source_sql: string
  source_tables: string[]
  owner: string
  status: string
  unit: string
  is_additive: boolean | null
  precision: number | null
  version: number
  change_note: string
  created_at: string
  updated_at: string
}

interface MetricListResp {
  items: Metric[]
  total: number
}

interface MetricVersion {
  metric_id: string
  version: number
  snapshot: Record<string, any>
  change_note: string
  created_by: string
  created_at: string
}

interface VersionListResp {
  items: MetricVersion[]
  total: number
}

interface MetricDraft {
  draft_id: string
  name: string
  aliases: string[]
  definition: string
  base_table: string
  base_joins: BaseJoin[]
  dimensions: DimensionDef[]
  filters: FilterCondition[]
  time_field: string | null
  formula: string
  source_sql: string
  source_tables: string[]
  owner: string
  status: string
  unit: string | null
  is_additive: boolean | null
  precision: number | null
  confidence: number
  warnings: string[]
  parser: string
  raw_sql: string
}

interface ImportSqlResp {
  import_id: number
  parse_status: string
  parser: string
  statements_total: number
  drafts: MetricDraft[]
  warnings: string[]
}

interface ConfirmResp {
  import_id: number
  created: Metric[]
}

interface DimensionForm {
  code: string
  name: string
  field: string
  label_field: string
  joins: { table: string; on: string }[]
}

interface FilterForm {
  field: string
  op: string
  value: string
  semantic: string
}

interface MetricFormModel {
  id: string
  name: string
  aliases: string[]
  definition: string
  base_table: string
  base_joins: { table: string; on: string }[]
  dimensions: DimensionForm[]
  filters: FilterForm[]
  time_field: string
  formula: string
  source_sql: string
  source_tables: string[]
  owner: string
  status: string
  unit: string
  is_additive: boolean
  precision: number
  change_note: string
  confirmed: boolean
}

interface DiffRow {
  field: string
  oldValue: string
  newValue: string
}

type FormMode = 'create' | 'edit' | 'confirm'

// ----------------------------- 常量 -----------------------------
const FILTER_OP_OPTIONS = [
  { value: 'eq', label: '等于 (eq)' },
  { value: 'ne', label: '不等于 (ne)' },
  { value: 'in', label: '属于 (in)' },
  { value: 'not_in', label: '不属于 (not_in)' },
  { value: 'gt', label: '大于 (gt)' },
  { value: 'gte', label: '大于等于 (gte)' },
  { value: 'lt', label: '小于 (lt)' },
  { value: 'lte', label: '小于等于 (lte)' },
  { value: 'between', label: '区间 (between)' },
  { value: 'is_null', label: '为空 (is_null)' },
  { value: 'not_null', label: '非空 (not_null)' },
]

const DIFF_FIELD_LABELS: Record<string, string> = {
  name: '名称',
  aliases: '别名',
  definition: '定义',
  base_table: '主表',
  base_joins: '强制关联',
  dimensions: '维度',
  filters: '固定过滤',
  time_field: '时间字段',
  formula: '公式',
  source_sql: '来源 SQL',
  source_tables: '来源表',
  owner: '负责人',
  status: '状态',
  unit: '单位',
  is_additive: '可加总',
  precision: '精度',
  change_note: '版本说明',
}

const LIST_LIMIT_MAX = 200

// ----------------------------- 列表状态 -----------------------------
const metrics = ref<Metric[]>([])
const total = ref(0)
const listLoading = ref(false)
const statusFilter = ref('')
const keyword = ref('')
const page = ref(1)
const pageSize = ref(20)

async function loadMetrics() {
  listLoading.value = true
  try {
    const limit = Math.min(pageSize.value, LIST_LIMIT_MAX)
    const query = buildQuery({
      status: statusFilter.value || undefined,
      q: keyword.value.trim() || undefined,
      limit,
      offset: (page.value - 1) * limit,
    })
    const resp = await getJson<MetricListResp>(`/api/metrics${query}`)
    metrics.value = resp.items || []
    total.value = resp.total || 0
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    listLoading.value = false
  }
}

function handleSearch() {
  page.value = 1
  loadMetrics()
}

function handleReset() {
  statusFilter.value = ''
  keyword.value = ''
  page.value = 1
  loadMetrics()
}

function handlePageChange(p: number) {
  page.value = p
  loadMetrics()
}

function handleSizeChange(size: number) {
  pageSize.value = size
  page.value = 1
  loadMetrics()
}

// ----------------------------- 展示辅助 -----------------------------
function statusMeta(status: string): { label: string; type: 'success' | 'info' | 'warning' | 'danger' } {
  if (status === 'active') return { label: '生效', type: 'success' }
  if (status === 'disabled') return { label: '停用', type: 'info' }
  if (status === 'draft') return { label: '草稿', type: 'warning' }
  return { label: status || '未知', type: 'info' }
}

function fmtTime(value: string | null | undefined): string {
  if (!value) return '—'
  return value.replace('T', ' ')
}

function valueText(value: unknown): string {
  if (value === null || value === undefined) return 'null'
  if (Array.isArray(value)) return value.map((v) => String(v)).join(', ')
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

function joinsText(joins: DimensionJoin[] | { table: string; on: string }[] | undefined): string {
  if (!joins || joins.length === 0) return '—'
  return joins.map((j) => `${j.table}: ${j.on}`).join('；')
}

function aliasesText(m: Metric): string {
  return m.aliases && m.aliases.length ? m.aliases.join('、') : '—'
}

function displayValue(value: unknown): string {
  if (value === null || value === undefined) return '—'
  if (typeof value === 'string') return value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  return JSON.stringify(value, null, 2)
}

// ----------------------------- 启停 / 删除 -----------------------------
const actionLoadingId = ref('')

async function toggleStatus(m: Metric) {
  const action = m.status === 'active' ? 'disable' : 'enable'
  actionLoadingId.value = m.id
  try {
    const updated = await postJson<Metric>(`/api/metrics/${encodeURIComponent(m.id)}/${action}`)
    ElMessage.success(`${action === 'enable' ? '已启用' : '已停用'}：${updated.name}`)
    if (selectedMetric.value && selectedMetric.value.id === updated.id) {
      selectedMetric.value = updated
    }
    await loadMetrics()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    actionLoadingId.value = ''
  }
}

async function removeMetric(m: Metric) {
  try {
    await ElMessageBox.confirm(
      `确认删除口径「${m.name}」（${m.id}）？删除后其版本历史将一并清除且不可恢复。`,
      '删除确认',
      { type: 'warning', confirmButtonText: '确认删除', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    await delJson(`/api/metrics/${encodeURIComponent(m.id)}`)
    ElMessage.success(`已删除口径：${m.name}`)
    if (selectedMetric.value && selectedMetric.value.id === m.id) {
      detailVisible.value = false
      selectedMetric.value = null
    }
    await loadMetrics()
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

// ----------------------------- 详情 / 版本 -----------------------------
const detailVisible = ref(false)
const selectedMetric = ref<Metric | null>(null)
const versions = ref<MetricVersion[]>([])
const versionsLoading = ref(false)
const diffVersion = ref<number | null>(null)
const diffRows = ref<DiffRow[]>([])

async function loadVersions(metricId: string) {
  versionsLoading.value = true
  try {
    const resp = await getJson<VersionListResp>(`/api/metrics/${encodeURIComponent(metricId)}/versions`)
    versions.value = resp.items || []
  } catch (e) {
    ElMessage.error(errorMessage(e))
    versions.value = []
  } finally {
    versionsLoading.value = false
  }
}

async function openDetail(m: Metric) {
  selectedMetric.value = m
  detailVisible.value = true
  diffVersion.value = null
  diffRows.value = []
  versions.value = []
  await loadVersions(m.id)
}

function valuesEqual(a: unknown, b: unknown): boolean {
  return JSON.stringify(a ?? null) === JSON.stringify(b ?? null)
}

function computeDiff(version: MetricVersion, current: Metric | null): DiffRow[] {
  if (!current) return []
  const rows: DiffRow[] = []
  const snap = version.snapshot || {}
  for (const [field, label] of Object.entries(DIFF_FIELD_LABELS)) {
    const oldVal = snap[field]
    const newVal = (current as any)[field]
    if (!valuesEqual(oldVal, newVal)) {
      rows.push({ field: label, oldValue: displayValue(oldVal), newValue: displayValue(newVal) })
    }
  }
  return rows
}

function toggleDiff(v: MetricVersion) {
  if (diffVersion.value === v.version) {
    diffVersion.value = null
    diffRows.value = []
    return
  }
  diffVersion.value = v.version
  diffRows.value = computeDiff(v, selectedMetric.value)
}

async function rollbackTo(version: number) {
  const current = selectedMetric.value
  if (!current) return
  try {
    await ElMessageBox.confirm(
      `确认将口径「${current.name}」回滚到 v${version}？回滚会生成新版本（v${current.version + 1}），不会删除历史版本。`,
      '回滚确认',
      { type: 'warning', confirmButtonText: '确认回滚', cancelButtonText: '取消' },
    )
  } catch {
    return
  }
  try {
    const updated = await postJson<Metric>(`/api/metrics/${encodeURIComponent(current.id)}/rollback`, { version })
    ElMessage.success(`已回滚到 v${version}，当前版本 v${updated.version}`)
    selectedMetric.value = updated
    diffVersion.value = null
    diffRows.value = []
    await Promise.all([loadVersions(updated.id), loadMetrics()])
  } catch (e) {
    ElMessage.error(errorMessage(e))
  }
}

// ----------------------------- 表单（新建 / 编辑 / 草稿确认） -----------------------------
function emptyFormModel(): MetricFormModel {
  return {
    id: '',
    name: '',
    aliases: [],
    definition: '',
    base_table: '',
    base_joins: [],
    dimensions: [],
    filters: [],
    time_field: '',
    formula: '',
    source_sql: '',
    source_tables: [],
    owner: 'owner',
    status: 'draft',
    unit: '',
    is_additive: true,
    precision: 0,
    change_note: '',
    confirmed: false,
  }
}

const form = reactive<MetricFormModel>(emptyFormModel())
const formVisible = ref(false)
const formMode = ref<FormMode>('create')
const editingId = ref<string | null>(null)
const importIdForForm = ref<number | null>(null)
const draftIdForForm = ref<string | null>(null)
const submitLoading = ref(false)
const editStatus = ref('')

function formTitle(): string {
  if (formMode.value === 'edit') return `编辑口径${editingId.value ? ' · ' + editingId.value : ''}`
  if (formMode.value === 'confirm') return `编辑草案并确认入库${draftIdForForm.value ? ' · ' + draftIdForForm.value : ''}`
  return '新建口径'
}

function filterToFormValue(f: FilterCondition): string {
  const v = f.value
  if (f.op === 'is_null' || f.op === 'not_null') return ''
  if (Array.isArray(v)) return v.map((x) => String(x)).join(', ')
  if (v === null || v === undefined) return ''
  return String(v)
}

function toFormDimensions(dims: DimensionDef[] | undefined): DimensionForm[] {
  return (dims || []).map((d) => ({
    code: d.code || '',
    name: d.name || '',
    field: d.field || '',
    label_field: d.label_field ?? '',
    joins: (d.joins || []).map((j) => ({ table: j.table || '', on: j.on || '' })),
  }))
}

function toFormFilters(filters: FilterCondition[] | undefined): FilterForm[] {
  return (filters || []).map((f) => ({
    field: f.field || '',
    op: f.op || 'eq',
    value: filterToFormValue(f),
    semantic: f.semantic ?? '',
  }))
}

function toFormJoins(joins: BaseJoin[] | undefined): { table: string; on: string }[] {
  return (joins || []).map((j) => ({ table: j.table || '', on: j.on || '' }))
}

function openCreate() {
  formMode.value = 'create'
  editingId.value = null
  importIdForForm.value = null
  draftIdForForm.value = null
  editStatus.value = ''
  Object.assign(form, emptyFormModel())
  formVisible.value = true
}

function openEdit(m: Metric) {
  formMode.value = 'edit'
  editingId.value = m.id
  importIdForForm.value = null
  draftIdForForm.value = null
  editStatus.value = m.status
  Object.assign(form, {
    id: m.id,
    name: m.name || '',
    aliases: [...(m.aliases || [])],
    definition: m.definition || '',
    base_table: m.base_table || '',
    base_joins: toFormJoins(m.base_joins),
    dimensions: toFormDimensions(m.dimensions),
    filters: toFormFilters(m.filters),
    time_field: m.time_field || '',
    formula: m.formula || '',
    source_sql: m.source_sql || '',
    source_tables: [...(m.source_tables || [])],
    owner: m.owner || 'owner',
    status: m.status,
    unit: m.unit || '',
    is_additive: m.is_additive === null || m.is_additive === undefined ? true : !!m.is_additive,
    precision: m.precision === null || m.precision === undefined ? 0 : Number(m.precision),
    change_note: '',
    confirmed: false,
  } as MetricFormModel)
  formVisible.value = true
}

function openDraftConfirm(draft: MetricDraft, importId: number) {
  formMode.value = 'confirm'
  editingId.value = null
  importIdForForm.value = importId
  draftIdForForm.value = draft.draft_id
  editStatus.value = 'draft'
  Object.assign(form, {
    id: '',
    name: draft.name || '',
    aliases: [...(draft.aliases || [])],
    definition: draft.definition || '',
    base_table: draft.base_table || '',
    base_joins: toFormJoins(draft.base_joins),
    dimensions: toFormDimensions(draft.dimensions),
    filters: toFormFilters(draft.filters),
    time_field: draft.time_field || '',
    formula: draft.formula || '',
    source_sql: draft.source_sql || '',
    source_tables: [...(draft.source_tables || [])],
    owner: draft.owner || 'owner',
    status: 'active',
    unit: draft.unit ?? '',
    is_additive: draft.is_additive === null || draft.is_additive === undefined ? true : !!draft.is_additive,
    precision: draft.precision === null || draft.precision === undefined ? 0 : Number(draft.precision),
    change_note: 'SQL 导入确认入库',
    confirmed: true,
  } as MetricFormModel)
  formVisible.value = true
}

// 维度 / 过滤 / 关联的增删
function addBaseJoin() {
  form.base_joins.push({ table: '', on: '' })
}
function removeBaseJoin(index: number) {
  form.base_joins.splice(index, 1)
}
function addDimension() {
  form.dimensions.push({ code: '', name: '', field: '', label_field: '', joins: [] })
}
function removeDimension(index: number) {
  form.dimensions.splice(index, 1)
}
function addDimensionJoin(dim: DimensionForm) {
  dim.joins.push({ table: '', on: '' })
}
function removeDimensionJoin(dim: DimensionForm, index: number) {
  dim.joins.splice(index, 1)
}
function addFilter() {
  form.filters.push({ field: '', op: 'eq', value: '', semantic: '' })
}
function removeFilter(index: number) {
  form.filters.splice(index, 1)
}
function onFilterOpChange(f: FilterForm) {
  if (f.op === 'is_null' || f.op === 'not_null') {
    f.value = ''
  }
}
function filterValuePlaceholder(op: string): string {
  if (op === 'in' || op === 'not_in') return '多个值用逗号分隔，如：网上大厅, APP'
  if (op === 'between') return '两个值用逗号分隔，如：1, 20'
  if (op === 'is_null' || op === 'not_null') return '无需填写（null）'
  return '过滤值'
}

function splitList(raw: string): string[] {
  return raw
    .split(/[,，]/)
    .map((s) => s.trim())
    .filter((s) => s.length > 0)
}

/** 纯数字（无前导零歧义）自动转 number，其余保留字符串 */
function smartScalar(raw: string): string | number {
  const s = raw.trim()
  if (/^-?(0|[1-9]\d*)(\.\d+)?$/.test(s)) return Number(s)
  return s
}

function filterValueOut(f: FilterForm): unknown {
  if (f.op === 'is_null' || f.op === 'not_null') return null
  if (f.op === 'in' || f.op === 'not_in') {
    return splitList(f.value).map((s) => smartScalar(s))
  }
  if (f.op === 'between') {
    const parts = splitList(f.value)
    return [smartScalar(parts[0] ?? ''), smartScalar(parts[1] ?? '')]
  }
  return smartScalar(f.value)
}

function validateForm(): string | null {
  if (!form.name.trim()) return '请填写口径名称'
  if (!form.definition.trim()) return '请填写业务定义'
  if (!form.base_table.trim()) return '请填写主表 base_table'
  if (!form.time_field.trim()) return '请填写时间字段 time_field（格式 表.字段）'
  if (!form.formula.trim()) return '请填写聚合公式 formula'
  for (let i = 0; i < form.filters.length; i++) {
    const f = form.filters[i]
    if (!f.field.trim()) return `第 ${i + 1} 个固定过滤缺少字段`
    if (f.op === 'in' || f.op === 'not_in') {
      if (splitList(f.value).length === 0) return `第 ${i + 1} 个固定过滤（${f.op}）至少填写一个值`
    }
    if (f.op === 'between') {
      const parts = splitList(f.value)
      if (parts.length !== 2) return `第 ${i + 1} 个固定过滤（between）需填写两个值，用逗号分隔`
    }
  }
  return null
}

function buildPayload(): Record<string, any> {
  const baseTable = form.base_table.trim()
  const sourceTables = form.source_tables.map((s) => s.trim()).filter(Boolean)
  return {
    name: form.name.trim(),
    aliases: form.aliases.map((s) => s.trim()).filter(Boolean),
    definition: form.definition.trim(),
    base_table: baseTable,
    base_joins: form.base_joins
      .filter((j) => j.table.trim() || j.on.trim())
      .map((j) => ({ table: j.table.trim(), on: j.on.trim() })),
    dimensions: form.dimensions.map((d) => ({
      code: d.code.trim(),
      name: d.name.trim(),
      field: d.field.trim(),
      label_field: d.label_field.trim() ? d.label_field.trim() : null,
      joins: d.joins
        .filter((j) => j.table.trim() || j.on.trim())
        .map((j) => ({ table: j.table.trim(), on: j.on.trim() })),
    })),
    filters: form.filters.map((f) => {
      const out: Record<string, any> = {
        field: f.field.trim(),
        op: f.op,
        value: filterValueOut(f),
      }
      if (f.semantic.trim()) out.semantic = f.semantic.trim()
      return out
    }),
    time_field: form.time_field.trim(),
    formula: form.formula.trim(),
    source_sql: form.source_sql,
    source_tables: sourceTables.length ? sourceTables : baseTable ? [baseTable] : [],
    owner: form.owner.trim() || 'owner',
    unit: form.unit.trim(),
    is_additive: form.is_additive,
    precision: Number(form.precision) || 0,
    change_note: form.change_note.trim(),
  }
}

async function submitForm() {
  const err = validateForm()
  if (err) {
    ElMessage.warning(err)
    return
  }
  submitLoading.value = true
  try {
    const payload = buildPayload()
    if (formMode.value === 'create') {
      if (form.id.trim()) payload.id = form.id.trim()
      payload.status = form.status === 'active' ? 'active' : 'draft'
      payload.confirmed = payload.status === 'active' ? form.confirmed : false
      const created = await postJson<Metric>('/api/metrics', payload)
      ElMessage.success(`已创建口径：${created.name}（v${created.version}）`)
      formVisible.value = false
      await loadMetrics()
    } else if (formMode.value === 'edit') {
      if (!editingId.value) return
      const updated = await putJson<Metric>(`/api/metrics/${encodeURIComponent(editingId.value)}`, payload)
      ElMessage.success(`已保存，当前版本 v${updated.version}`)
      formVisible.value = false
      if (selectedMetric.value && selectedMetric.value.id === updated.id) {
        selectedMetric.value = updated
        await loadVersions(updated.id)
      }
      await loadMetrics()
    } else {
      if (importIdForForm.value === null || !draftIdForForm.value) return
      const item: Record<string, any> = {
        draft_id: draftIdForForm.value,
        ...payload,
        status: form.status === 'draft' ? 'draft' : 'active',
        change_note: form.change_note.trim() || 'SQL 导入确认入库',
      }
      if (form.id.trim()) item.id = form.id.trim()
      const resp = await postJson<ConfirmResp>('/api/metrics/import-sql/confirm', {
        import_id: importIdForForm.value,
        metrics: [item],
      })
      const created = resp.created && resp.created.length ? resp.created[0] : null
      ElMessage.success(created ? `已确认入库：${created.name}（v${created.version}）` : '已确认入库')
      formVisible.value = false
      // 从导入结果中移除已确认的草案
      if (confirmDraftId) {
        if (importResult.value) {
          importResult.value.drafts = importResult.value.drafts.filter((d) => d.draft_id !== confirmDraftId)
        }
      }
      await loadMetrics()
    }
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    submitLoading.value = false
  }
}

// ----------------------------- SQL 导入 -----------------------------
const importVisible = ref(false)
const importSql = ref('')
const importFilename = ref('')
const importLoading = ref(false)
const importResult = ref<ImportSqlResp | null>(null)
const confirmedMark = ref<Record<string, boolean>>({})

function openImport() {
  importSql.value = ''
  importFilename.value = ''
  importResult.value = null
  confirmedMark.value = {}
  importVisible.value = true
}

function handleSqlFile(file: UploadFile) {
  const raw = file.raw
  if (!raw) return
  const reader = new FileReader()
  reader.onload = () => {
    importSql.value = String(reader.result || '')
    if (!importFilename.value.trim()) importFilename.value = raw.name
  }
  reader.onerror = () => ElMessage.error('读取 .sql 文件失败')
  reader.readAsText(raw, 'utf-8')
}

async function parseImportSql() {
  if (!importSql.value.trim()) {
    ElMessage.warning('请粘贴或上传 SQL 后再解析')
    return
  }
  importLoading.value = true
  try {
    const resp = await postJson<ImportSqlResp>('/api/metrics/import-sql', {
      sql: importSql.value,
      filename: importFilename.value.trim() || null,
    })
    importResult.value = resp
    confirmedMark.value = {}
    if (resp.parse_status === 'failed') {
      ElMessage.warning('SQL 未能解析出有效草案，请查看 warnings')
    } else if (resp.parse_status === 'partial') {
      ElMessage.warning('部分内容未能确定识别，请在确认前检查 warnings 并编辑草案')
    } else {
      ElMessage.success(`解析完成：共 ${resp.statements_total} 条语句，生成 ${resp.drafts.length} 条草案`)
    }
  } catch (e) {
    ElMessage.error(errorMessage(e))
    importResult.value = null
  } finally {
    importLoading.value = false
  }
}

let confirmDraftId: string | null = null
function editDraft(draft: MetricDraft, importId: number) {
  confirmDraftId = draft.draft_id
  openDraftConfirm(draft, importId)
}

function discardDraft(draftId: string) {
  if (!importResult.value) return
  importResult.value.drafts = importResult.value.drafts.filter((d) => d.draft_id !== draftId)
}

function importStatusMeta(status: string): { label: string; type: 'success' | 'info' | 'warning' | 'danger' } {
  if (status === 'ok') return { label: '解析成功 (ok)', type: 'success' }
  if (status === 'partial') return { label: '部分解析 (partial)', type: 'warning' }
  if (status === 'failed') return { label: '解析失败 (failed)', type: 'danger' }
  return { label: status, type: 'info' }
}

function parserLabel(parser: string): string {
  if (parser === 'rule+llm') return '规则 + LLM 润色'
  if (parser === 'llm') return 'LLM'
  return '确定性规则'
}

// ----------------------------- 初始化 -----------------------------
onMounted(loadMetrics)
</script>

<template>
  <div class="metrics-page">
    <PageHeader
      title="口径中心"
      desc="口径即代码：每个指标有唯一定义、主表、时间字段、聚合公式、固定过滤、可用维度与版本快照；问数只允许引用生效（active）口径。"
    >
      <template #title-extra>
        <HelpTip term="metric_center" />
      </template>
      <template #actions>
        <el-button @click="openImport">
          <AppIcon name="upload" :size="15" style="margin-right: 6px" />SQL 导入
        </el-button>
        <el-button type="primary" @click="openCreate">
          <AppIcon name="plus" :size="15" style="margin-right: 6px" />新建口径
        </el-button>
      </template>
    </PageHeader>

    <!-- 口径列表 -->
    <section class="panel list-panel">
      <div class="panel-head">
        <div class="panel-title">
          口径列表
          <HelpTip term="metric" />
          <span class="panel-sub">共 {{ total }} 条 · 新建 / 修改每次生成新版本并保留快照</span>
        </div>
        <el-button size="small" :loading="listLoading" @click="loadMetrics">
          <AppIcon name="refresh" :size="14" style="margin-right: 5px" />刷新
        </el-button>
      </div>
      <div class="panel-body">
        <div class="toolbar">
          <el-select
            v-model="statusFilter"
            placeholder="全部状态"
            clearable
            style="width: 132px"
            @change="handleSearch"
            @clear="handleSearch"
          >
            <el-option label="草稿 (draft)" value="draft" />
            <el-option label="生效 (active)" value="active" />
            <el-option label="停用 (disabled)" value="disabled" />
          </el-select>
          <el-input
            v-model="keyword"
            placeholder="按名称 / 别名 / 定义搜索"
            clearable
            style="width: 280px"
            @keyup.enter="handleSearch"
            @clear="handleSearch"
          />
          <el-button type="primary" plain @click="handleSearch">查询</el-button>
          <el-button @click="handleReset">重置</el-button>
        </div>

        <el-table
          :data="metrics"
          v-loading="listLoading"
          style="width: 100%"
          empty-text="暂无口径：点击右上角「新建口径」或「SQL 导入」创建第一条口径"
        >
          <el-table-column prop="name" label="名称" min-width="150" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="metric-name">{{ row.name }}</span>
            </template>
          </el-table-column>
          <el-table-column label="别名" min-width="180" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="muted">{{ aliasesText(row) }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="unit" label="单位" width="66" align="center">
            <template #default="{ row }">{{ row.unit || '—' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="82" align="center">
            <template #default="{ row }">
              <el-tag :type="statusMeta(row.status).type" size="small">{{ statusMeta(row.status).label }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="版本" width="70" align="center">
            <template #default="{ row }">
              <el-tag type="info" size="small" effect="plain">v{{ row.version }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column prop="time_field" label="时间字段" min-width="168" show-overflow-tooltip>
            <template #default="{ row }">
              <span class="mono">{{ row.time_field || '—' }}</span>
            </template>
          </el-table-column>
          <el-table-column prop="owner" label="负责人" width="100" show-overflow-tooltip />
          <el-table-column label="更新时间" width="164">
            <template #default="{ row }">
              <span class="muted tabular">{{ fmtTime(row.updated_at) }}</span>
            </template>
          </el-table-column>
          <el-table-column label="操作" width="232" fixed="right">
            <template #default="{ row }">
              <el-button link type="primary" size="small" @click="openDetail(row)">详情</el-button>
              <el-button link type="primary" size="small" @click="openEdit(row)">编辑</el-button>
              <el-button
                link
                :type="row.status === 'active' ? 'warning' : 'success'"
                size="small"
                :loading="actionLoadingId === row.id"
                @click="toggleStatus(row)"
              >
                {{ row.status === 'active' ? '停用' : '启用' }}
              </el-button>
              <el-button link type="danger" size="small" @click="removeMetric(row)">删除</el-button>
            </template>
          </el-table-column>
        </el-table>

        <div class="pager">
          <el-pagination
            :current-page="page"
            :page-size="pageSize"
            :total="total"
            :page-sizes="[10, 20, 50, 100]"
            layout="total, sizes, prev, pager, next, jumper"
            background
            @current-change="handlePageChange"
            @size-change="handleSizeChange"
          />
        </div>
      </div>
    </section>

    <!-- 口径详情抽屉 -->
    <el-drawer v-model="detailVisible" title="口径详情" size="760px" destroy-on-close>
      <div v-if="selectedMetric" class="detail-body">
        <div class="detail-head">
          <div class="detail-head-main">
            <div class="detail-name">{{ selectedMetric.name }}</div>
            <div class="mono muted detail-id">{{ selectedMetric.id }}</div>
          </div>
          <div class="detail-tags">
            <el-tag :type="statusMeta(selectedMetric.status).type">{{ statusMeta(selectedMetric.status).label }}</el-tag>
            <el-tag type="info" effect="plain">v{{ selectedMetric.version }}</el-tag>
          </div>
        </div>

        <div class="detail-actions">
          <el-button
            size="small"
            :type="selectedMetric.status === 'active' ? 'warning' : 'success'"
            plain
            @click="toggleStatus(selectedMetric)"
          >
            {{ selectedMetric.status === 'active' ? '停用' : '启用' }}
          </el-button>
          <el-button size="small" type="primary" plain @click="openEdit(selectedMetric)">编辑口径</el-button>
        </div>

        <div class="section-title">业务定义</div>
        <div class="definition-box">{{ selectedMetric.definition || '—' }}</div>

        <div class="section-title">基本信息</div>
        <div class="info-grid">
          <div class="info-cell">
            <span class="info-k">主表 base_table</span>
            <span class="info-v mono">{{ selectedMetric.base_table || '—' }}</span>
          </div>
          <div class="info-cell">
            <span class="info-k">时间字段 time_field</span>
            <span class="info-v mono">{{ selectedMetric.time_field || '—' }}</span>
          </div>
          <div class="info-cell">
            <span class="info-k">单位</span>
            <span class="info-v">{{ selectedMetric.unit || '—' }}</span>
          </div>
          <div class="info-cell">
            <span class="info-k">是否可加总 is_additive</span>
            <span class="info-v">
              {{
                selectedMetric.is_additive === null || selectedMetric.is_additive === undefined
                  ? '—'
                  : selectedMetric.is_additive
                    ? '是'
                    : '否'
              }}
            </span>
          </div>
          <div class="info-cell">
            <span class="info-k">精度 precision</span>
            <span class="info-v tabular">{{ selectedMetric.precision ?? 0 }}</span>
          </div>
          <div class="info-cell">
            <span class="info-k">负责人 owner</span>
            <span class="info-v">{{ selectedMetric.owner || '—' }}</span>
          </div>
          <div class="info-cell">
            <span class="info-k">创建时间</span>
            <span class="info-v tabular">{{ fmtTime(selectedMetric.created_at) }}</span>
          </div>
          <div class="info-cell">
            <span class="info-k">更新时间</span>
            <span class="info-v tabular">{{ fmtTime(selectedMetric.updated_at) }}</span>
          </div>
          <div class="info-cell span-2">
            <span class="info-k">当前版本说明 change_note</span>
            <span class="info-v">{{ selectedMetric.change_note || '—' }}</span>
          </div>
        </div>

        <div class="section-title">
          同义词 / 别名
          <HelpTip term="alias" />
        </div>
        <div class="tag-list">
          <el-tag v-for="a in selectedMetric.aliases" :key="a" size="small" effect="plain">{{ a }}</el-tag>
          <span v-if="!selectedMetric.aliases || selectedMetric.aliases.length === 0" class="muted">—</span>
        </div>

        <div class="section-title">
          聚合公式 formula
          <HelpTip term="formula" />
        </div>
        <pre class="code-block">{{ selectedMetric.formula || '—' }}</pre>

        <div class="section-title">强制关联 base_joins</div>
        <table v-if="selectedMetric.base_joins && selectedMetric.base_joins.length" class="data-table mini-table">
          <thead>
            <tr><th style="width: 160px">表</th><th>关联条件 ON（INNER JOIN）</th></tr>
          </thead>
          <tbody>
            <tr v-for="(j, i) in selectedMetric.base_joins" :key="i">
              <td class="mono">{{ j.table }}</td>
              <td class="mono">{{ j.on }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="muted">无强制关联</div>

        <div class="section-title">
          维度 dimensions（{{ selectedMetric.dimensions.length }}）
          <HelpTip term="dimension" />
        </div>
        <table v-if="selectedMetric.dimensions.length" class="data-table mini-table">
          <thead>
            <tr>
              <th style="width: 110px">编码 code</th>
              <th style="width: 90px">名称</th>
              <th>物理字段</th>
              <th>标签字段</th>
              <th>关联 joins（LEFT JOIN）</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in selectedMetric.dimensions" :key="d.code">
              <td class="mono">{{ d.code }}</td>
              <td>{{ d.name }}</td>
              <td class="mono">{{ d.field }}</td>
              <td class="mono">{{ d.label_field || '—' }}</td>
              <td class="mono muted">{{ joinsText(d.joins) }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="muted">无维度</div>

        <div class="section-title">
          固定过滤 filters（{{ selectedMetric.filters.length }}）
          <HelpTip term="fixed_filter" />
        </div>
        <table v-if="selectedMetric.filters.length" class="data-table mini-table">
          <thead>
            <tr>
              <th>字段</th>
              <th style="width: 86px">操作</th>
              <th style="width: 130px">值</th>
              <th style="width: 150px">说明</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(f, i) in selectedMetric.filters" :key="i">
              <td class="mono">{{ f.field }}</td>
              <td class="mono">{{ f.op }}</td>
              <td class="mono">{{ valueText(f.value) }}</td>
              <td class="muted">{{ f.semantic || '—' }}</td>
            </tr>
          </tbody>
        </table>
        <div v-else class="muted">无固定过滤</div>

        <div class="section-title">来源表 source_tables</div>
        <div class="tag-list">
          <el-tag v-for="t in selectedMetric.source_tables" :key="t" size="small" type="info" effect="plain">{{ t }}</el-tag>
          <span v-if="!selectedMetric.source_tables || selectedMetric.source_tables.length === 0" class="muted">—</span>
        </div>

        <div class="section-title">来源 SQL source_sql（参考 / 审计）</div>
        <pre class="code-block">{{ selectedMetric.source_sql || '—' }}</pre>

        <div class="section-title">
          版本历史（{{ versions.length }}）
          <HelpTip term="version" />
        </div>
        <div v-loading="versionsLoading">
          <el-table :data="versions" size="small" empty-text="暂无版本历史">
            <el-table-column label="版本" width="72" align="center">
              <template #default="{ row }">
                <el-tag type="info" size="small" effect="plain">v{{ row.version }}</el-tag>
              </template>
            </el-table-column>
            <el-table-column prop="change_note" label="版本说明" min-width="150" show-overflow-tooltip />
            <el-table-column prop="created_by" label="创建人" width="88" />
            <el-table-column label="时间" width="150">
              <template #default="{ row }"><span class="muted tabular">{{ fmtTime(row.created_at) }}</span></template>
            </el-table-column>
            <el-table-column label="操作" width="146">
              <template #default="{ row }">
                <el-button link type="primary" size="small" @click="toggleDiff(row)">
                  {{ diffVersion === row.version ? '收起差异' : '查看差异' }}
                </el-button>
                <el-button link type="warning" size="small" @click="rollbackTo(row.version)">回滚</el-button>
              </template>
            </el-table-column>
          </el-table>
        </div>

        <div v-if="diffVersion !== null" class="diff-box">
          <div class="diff-title">v{{ diffVersion }} 与当前版本（v{{ selectedMetric.version }}）的字段差异</div>
          <table v-if="diffRows.length" class="data-table mini-table diff-table">
            <thead>
              <tr>
                <th style="width: 110px">字段</th>
                <th>{{ '该版本 v' + diffVersion + ' 的值' }}</th>
                <th>当前版本的值</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in diffRows" :key="r.field">
                <td>{{ r.field }}</td>
                <td><pre class="diff-value diff-old">{{ r.oldValue }}</pre></td>
                <td><pre class="diff-value diff-new">{{ r.newValue }}</pre></td>
              </tr>
            </tbody>
          </table>
          <div v-else class="diff-same">该版本与当前版本的内容完全一致，无字段差异。</div>
        </div>
      </div>
    </el-drawer>

    <!-- 新建 / 编辑 / 草稿确认表单 -->
    <el-dialog v-model="formVisible" :title="formTitle()" width="940px" top="3vh" :close-on-click-modal="false">
      <div class="form-scroll">
        <el-form label-width="118px" label-position="right" size="small">
          <div class="form-section">基本信息</div>
          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="口径 ID">
                <el-input
                  v-model="form.id"
                  :disabled="formMode === 'edit'"
                  placeholder="留空自动生成 m_xxxxxxxx；正则 ^[a-z][a-z0-9_]{1,63}$"
                />
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item label="名称" required>
                <el-input v-model="form.name" maxlength="100" show-word-limit placeholder="如：办件量（全局唯一）" />
              </el-form-item>
            </el-col>
          </el-row>

          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="状态">
                <template v-if="formMode !== 'edit'">
                  <el-select v-model="form.status" style="width: 100%">
                    <el-option label="草稿 draft（不用于问数）" value="draft" />
                    <el-option label="生效 active（可用于问数）" value="active" />
                  </el-select>
                </template>
                <template v-else>
                  <el-tag :type="statusMeta(editStatus).type">{{ statusMeta(editStatus).label }}</el-tag>
                  <span class="muted" style="margin-left: 8px">状态请使用列表的启用 / 停用按钮修改</span>
                </template>
              </el-form-item>
            </el-col>
            <el-col :span="12">
              <el-form-item label="负责人">
                <el-input v-model="form.owner" placeholder="owner" />
              </el-form-item>
            </el-col>
          </el-row>

          <el-form-item v-if="formMode === 'create' && form.status === 'active'" label="人工确认">
            <el-checkbox v-model="form.confirmed">我已知晓并确认该口径（创建为 active 必须勾选）</el-checkbox>
          </el-form-item>
          <div v-if="formMode === 'confirm'" class="callout blue" style="margin-bottom: 12px">
            <span class="callout-icon"><AppIcon name="info" :size="15" /></span>
            <div class="callout-body">
              <div class="callout-title">第 ③ 步 · 确认入库</div>
              <div class="callout-desc">
                确认入库即生效（默认 active），无需再传 confirmed；如需仅保存为草稿请把状态改为 draft。
              </div>
            </div>
          </div>

          <el-form-item label="别名 / 同义词">
            <el-select
              v-model="form.aliases"
              multiple
              filterable
              allow-create
              default-first-option
              placeholder="输入后按回车添加别名，如：受理量"
              style="width: 100%"
            >
              <el-option v-for="a in form.aliases" :key="a" :label="a" :value="a" />
            </el-select>
          </el-form-item>

          <el-form-item label="业务定义" required>
            <el-input
              v-model="form.definition"
              type="textarea"
              :rows="3"
              placeholder="业务定义与口径说明（建议包含时间口径 / 固定过滤 / 口径陷阱）"
            />
          </el-form-item>

          <div class="form-section">口径表达式</div>
          <el-row :gutter="12">
            <el-col :span="8">
              <el-form-item label="主表 base_table" required>
                <el-input v-model="form.base_table" placeholder="如：cases / case_evals" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="时间字段" required>
                <el-input v-model="form.time_field" placeholder="如：cases.accept_time" />
              </el-form-item>
            </el-col>
            <el-col :span="8">
              <el-form-item label="单位">
                <el-input v-model="form.unit" placeholder="件 / % / 天 / 分 / 元" />
              </el-form-item>
            </el-col>
          </el-row>

          <el-form-item label="公式 formula" required>
            <el-input
              v-model="form.formula"
              type="textarea"
              :rows="2"
              placeholder="聚合表达式，如 COUNT(*) / AVG(cases.actual_days) / 100.0 * SUM(CASE WHEN ...) / NULLIF(COUNT(*), 0)"
            />
          </el-form-item>

          <el-row :gutter="12">
            <el-col :span="12">
              <el-form-item label="来源表 source_tables">
                <el-select
                  v-model="form.source_tables"
                  multiple
                  filterable
                  allow-create
                  default-first-option
                  placeholder="留空默认 [base_table]"
                  style="width: 100%"
                >
                  <el-option v-for="t in form.source_tables" :key="t" :label="t" :value="t" />
                </el-select>
              </el-form-item>
            </el-col>
            <el-col :span="6">
              <el-form-item label="可加总">
                <el-switch v-model="form.is_additive" active-text="是" inactive-text="否" />
              </el-form-item>
            </el-col>
            <el-col :span="6">
              <el-form-item label="小数位">
                <el-input-number v-model="form.precision" :min="0" :max="6" :step="1" style="width: 100%" />
              </el-form-item>
            </el-col>
          </el-row>

          <el-form-item label="来源 SQL">
            <el-input
              v-model="form.source_sql"
              type="textarea"
              :rows="3"
              placeholder="参考/审计 SQL（DuckDB 方言，单条只读 SELECT，可留空）"
            />
          </el-form-item>

          <div class="form-section">
            强制关联 base_joins
            <el-button link type="primary" size="small" @click="addBaseJoin">添加关联</el-button>
          </div>
          <div v-if="form.base_joins.length === 0" class="muted empty-hint">
            无强制关联（如评价口径可添加 cases: case_evals.case_id = cases.case_id）
          </div>
          <div v-for="(j, ji) in form.base_joins" :key="ji" class="join-row">
            <el-input v-model="j.table" placeholder="表名，如 cases" style="width: 180px" />
            <el-input v-model="j.on" placeholder="ON 条件，如 case_evals.case_id = cases.case_id" />
            <el-button link type="danger" @click="removeBaseJoin(ji)">删除</el-button>
          </div>

          <div class="form-section">
            维度 dimensions
            <HelpTip term="dimension" />
            <el-button link type="primary" size="small" @click="addDimension">添加维度</el-button>
          </div>
          <div v-if="form.dimensions.length === 0" class="muted empty-hint">
            无维度（问数将只能按时间粒度统计）
          </div>
          <div v-for="(dim, di) in form.dimensions" :key="di" class="dim-card">
            <div class="dim-head">
              <span class="dim-title">维度 #{{ di + 1 }}</span>
              <el-button link type="danger" size="small" @click="removeDimension(di)">删除维度</el-button>
            </div>
            <el-row :gutter="10">
              <el-col :span="6">
                <el-form-item label="code" label-width="78px">
                  <el-input v-model="dim.code" placeholder="region" />
                </el-form-item>
              </el-col>
              <el-col :span="6">
                <el-form-item label="名称" label-width="60px">
                  <el-input v-model="dim.name" placeholder="区县" />
                </el-form-item>
              </el-col>
              <el-col :span="6">
                <el-form-item label="字段" label-width="60px">
                  <el-input v-model="dim.field" placeholder="dim_region.region_code" />
                </el-form-item>
              </el-col>
              <el-col :span="6">
                <el-form-item label="标签字段" label-width="78px">
                  <el-input v-model="dim.label_field" placeholder="可空，dim_region.region_name" />
                </el-form-item>
              </el-col>
            </el-row>
            <div class="dim-joins">
              <div class="muted" style="margin-bottom: 4px">
                维度关联 joins（使用时 LEFT JOIN）：
                <el-button link type="primary" size="small" @click="addDimensionJoin(dim)">添加关联</el-button>
              </div>
              <div v-for="(j, ji) in dim.joins" :key="ji" class="join-row">
                <el-input v-model="j.table" placeholder="表名，如 dim_region" style="width: 170px" />
                <el-input v-model="j.on" placeholder="ON 条件，如 cases.region_code = dim_region.region_code" />
                <el-button link type="danger" @click="removeDimensionJoin(dim, ji)">删除</el-button>
              </div>
              <div v-if="dim.joins.length === 0" class="muted">无需 join（维度字段直接在主表上）</div>
            </div>
          </div>

          <div class="form-section">
            固定过滤 filters
            <HelpTip term="fixed_filter" />
            <el-button link type="primary" size="small" @click="addFilter">添加过滤</el-button>
          </div>
          <div v-if="form.filters.length === 0" class="muted empty-hint">
            无固定过滤（如：排除已撤销 cases.case_status ne 已撤销）
          </div>
          <div v-for="(f, fi) in form.filters" :key="fi" class="filter-row">
            <el-input v-model="f.field" placeholder="字段，如 cases.case_status" style="width: 190px" />
            <el-select v-model="f.op" style="width: 150px" @change="onFilterOpChange(f)">
              <el-option v-for="op in FILTER_OP_OPTIONS" :key="op.value" :label="op.label" :value="op.value" />
            </el-select>
            <el-input
              v-model="f.value"
              :disabled="f.op === 'is_null' || f.op === 'not_null'"
              :placeholder="filterValuePlaceholder(f.op)"
              style="flex: 1"
            />
            <el-input v-model="f.semantic" placeholder="过滤说明（可选）" style="width: 170px" />
            <el-button link type="danger" @click="removeFilter(fi)">删除</el-button>
          </div>

          <div class="form-section">版本说明</div>
          <el-form-item label="change_note">
            <el-input
              v-model="form.change_note"
              :placeholder="
                formMode === 'edit'
                  ? '不填默认：更新口径'
                  : formMode === 'confirm'
                    ? '不填默认：SQL 导入确认入库'
                    : '不填默认：新建口径'
              "
            />
          </el-form-item>
        </el-form>
      </div>
      <template #footer>
        <el-button @click="formVisible = false">取消</el-button>
        <el-button type="primary" :loading="submitLoading" @click="submitForm">
          {{ formMode === 'edit' ? '保存（生成新版本）' : formMode === 'confirm' ? '确认入库' : '创建口径' }}
        </el-button>
      </template>
    </el-dialog>

    <!-- SQL 导入对话框 -->
    <el-dialog
      v-model="importVisible"
      title="SQL 导入口径草案（人工确认后入库）"
      width="960px"
      top="4vh"
      :close-on-click-modal="false"
    >
      <div class="import-steps">
        <div class="import-step" :class="{ active: !importResult, done: !!importResult }">
          <span class="step-no">1</span>
          <div>
            <div class="step-title">粘贴 / 选择 SQL</div>
            <div class="step-desc">支持分号分隔的多条 SELECT 语句</div>
          </div>
        </div>
        <span class="step-arrow"><AppIcon name="arrowRight" :size="14" /></span>
        <div
          class="import-step"
          :class="{
            active: !!importResult && (importResult.drafts?.length ?? 0) > 0,
            done: !!importResult && (importResult.drafts?.length ?? 0) === 0,
          }"
        >
          <span class="step-no">2</span>
          <div>
            <div class="step-title">编辑草案（显示 warnings）</div>
            <div class="step-desc">确定性解析，不直接入库；可人工修改名称 / 定义 / 别名 / 单位</div>
          </div>
        </div>
        <span class="step-arrow"><AppIcon name="arrowRight" :size="14" /></span>
        <div class="import-step" :class="{ active: !!importResult && (importResult.drafts?.length ?? 0) > 0 }">
          <span class="step-no">3</span>
          <div>
            <div class="step-title">确认入库</div>
            <div class="step-desc">在草案上点「编辑草案并确认入库」，确认后生成 v1</div>
          </div>
        </div>
      </div>

      <div class="hint" style="margin-bottom: 12px">
        粘贴或上传 .sql 文件 → 确定性解析生成草案（不写入口径库）→ 编辑草案并确认入库。AI 不直接写库、不改权威口径。
      </div>

      <el-form label-width="88px" size="small">
        <el-form-item label="文件名">
          <div class="upload-row">
            <el-input v-model="importFilename" placeholder="可选，如：办件量.sql" style="width: 280px" />
            <el-upload
              :auto-upload="false"
              :show-file-list="false"
              accept=".sql,.txt"
              :on-change="handleSqlFile"
            >
              <el-button>选择 .sql 文件</el-button>
            </el-upload>
          </div>
        </el-form-item>
        <el-form-item label="SQL 脚本">
          <el-input
            v-model="importSql"
            type="textarea"
            :rows="8"
            class="mono-input"
            placeholder="支持分号分隔的多条 SELECT 语句，例如：&#10;SELECT date_trunc('month', accept_time) AS month, COUNT(*) AS cnt FROM cases WHERE case_status <> '已撤销' GROUP BY 1"
          />
        </el-form-item>
        <el-form-item>
          <el-button type="primary" :loading="importLoading" @click="parseImportSql">解析生成草案</el-button>
          <span class="muted" style="margin-left: 10px">
            provider=none 时使用 sqlglot 确定性规则解析；配置模型后仅润色名称/别名/定义，不改公式、SQL 与过滤
          </span>
        </el-form-item>
      </el-form>

      <div v-if="importResult" class="import-result">
        <div class="import-summary">
          <el-tag :type="importStatusMeta(importResult.parse_status).type">
            {{ importStatusMeta(importResult.parse_status).label }}
          </el-tag>
          <el-tag type="info" effect="plain">解析方式：{{ parserLabel(importResult.parser) }}</el-tag>
          <el-tag type="info" effect="plain">语句数：{{ importResult.statements_total }}</el-tag>
          <el-tag type="info" effect="plain">草案数：{{ importResult.drafts.length }}</el-tag>
          <span class="muted">导入记录 #{{ importResult.import_id }}</span>
        </div>

        <el-alert
          v-for="(w, wi) in importResult.warnings"
          :key="wi"
          :title="w"
          type="warning"
          :closable="false"
          show-icon
          style="margin-bottom: 8px"
        />
        <el-alert
          v-if="importResult.parse_status === 'failed'"
          type="error"
          :closable="false"
          show-icon
          title="所有语句均无法解析出有效草案，请修改 SQL 后重试。"
          style="margin-bottom: 8px"
        />

        <div v-if="importResult.drafts.length" class="section-title" style="padding-left: 0; border: none">
          草案列表（可编辑后确认入库）
        </div>
        <div v-else-if="importResult.parse_status !== 'failed'" class="muted">该脚本的草案已处理完毕。</div>

        <div v-for="d in importResult.drafts" :key="d.draft_id" class="draft-card">
          <div class="draft-head">
            <div class="draft-head-main">
              <span class="draft-id mono">{{ d.draft_id }}</span>
              <span class="draft-name">{{ d.name }}</span>
              <el-tag size="small" type="info" effect="plain">置信度 {{ d.confidence }}</el-tag>
              <el-tag size="small" type="info" effect="plain">{{ parserLabel(d.parser) }}</el-tag>
            </div>
            <div class="row-gap">
              <el-button type="primary" size="small" @click="editDraft(d, importResult.import_id)">
                编辑草案并确认入库
              </el-button>
              <el-button size="small" link @click="discardDraft(d.draft_id)">丢弃</el-button>
            </div>
          </div>
          <div class="draft-grid">
            <div class="draft-cell">
              <span class="draft-k">主表</span>
              <span class="draft-v mono">{{ d.base_table || '—' }}</span>
            </div>
            <div class="draft-cell">
              <span class="draft-k">时间字段</span>
              <span class="draft-v mono">{{ d.time_field || '（未识别）' }}</span>
            </div>
            <div class="draft-cell span-2">
              <span class="draft-k">公式</span>
              <span class="draft-v mono">{{ d.formula || '（未识别，请手动补充）' }}</span>
            </div>
            <div class="draft-cell">
              <span class="draft-k">别名</span>
              <span class="draft-v">{{ d.aliases && d.aliases.length ? d.aliases.join('、') : '—' }}</span>
            </div>
            <div class="draft-cell">
              <span class="draft-k">来源表</span>
              <span class="draft-v mono">{{ d.source_tables && d.source_tables.length ? d.source_tables.join('、') : '—' }}</span>
            </div>
            <div class="draft-cell span-2">
              <span class="draft-k">固定过滤</span>
              <span class="draft-v">
                <template v-if="d.filters && d.filters.length">
                  <div v-for="(f, fi) in d.filters" :key="fi" class="draft-line">
                    <span class="mono">{{ f.field }}</span> {{ f.op }} {{ valueText(f.value) }}
                    <span v-if="f.semantic" class="muted">（{{ f.semantic }}）</span>
                  </div>
                </template>
                <span v-else>无</span>
              </span>
            </div>
            <div class="draft-cell span-2">
              <span class="draft-k">维度</span>
              <span class="draft-v">
                <template v-if="d.dimensions && d.dimensions.length">
                  <div v-for="(dim, di) in d.dimensions" :key="di" class="draft-line">
                    {{ dim.name }}（<span class="mono">{{ dim.code }}</span>）→
                    <span class="mono">{{ dim.field }}</span>
                    <span v-if="dim.joins && dim.joins.length" class="muted">；joins: {{ joinsText(dim.joins) }}</span>
                  </div>
                </template>
                <span v-else>无</span>
              </span>
            </div>
          </div>
          <div v-for="(w, wi) in d.warnings" :key="wi" class="warning-line">
            <AppIcon name="alert" :size="13" />
            <span>{{ w }}</span>
          </div>
        </div>
      </div>
    </el-dialog>
  </div>
</template>

<style scoped>
.metrics-page {
  min-height: 300px;
}

.toolbar {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 14px;
}

.pager {
  display: flex;
  justify-content: flex-end;
  margin-top: 14px;
}

.metric-name {
  font-weight: 600;
  color: var(--text-primary);
}

.section-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-secondary);
  margin: 20px 0 8px;
  display: flex;
  align-items: center;
  gap: 6px;
}

.detail-body {
  padding: 0 0 24px;
}

.detail-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 12px;
}

.detail-head-main {
  min-width: 0;
}

.detail-name {
  font-size: 21px;
  font-weight: 600;
  letter-spacing: -0.01em;
  line-height: 1.35;
}

.detail-id {
  margin-top: 4px;
  font-size: 12px;
}

.detail-tags {
  display: flex;
  gap: 6px;
  align-items: center;
  flex: 0 0 auto;
}

.detail-actions {
  margin-top: 12px;
  display: flex;
  gap: 8px;
}

.definition-box {
  background: var(--bg-subtle);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 11px 13px;
  line-height: 1.75;
  font-size: 13.5px;
  color: var(--text-primary);
  white-space: pre-wrap;
  word-break: break-word;
}

.info-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
}

.info-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 9px 12px;
  border-bottom: 1px solid var(--divider);
  border-right: 1px solid var(--divider);
  min-width: 0;
}

.info-cell:nth-child(2n) {
  border-right: none;
}

.info-cell.span-2 {
  grid-column: span 2;
  border-right: none;
}

.info-cell:last-child {
  border-bottom: none;
}

.info-k {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.info-v {
  font-size: 13px;
  color: var(--text-primary);
  word-break: break-word;
}

.tag-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

.code-block {
  max-height: 220px;
  overflow: auto;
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
  padding: 8px 10px;
}

.diff-box {
  margin-top: 14px;
  padding: 12px;
  border: 1px solid #efe2ba;
  border-radius: var(--radius);
  background: #fdfaef;
}

.diff-title {
  font-weight: 600;
  font-size: 13px;
  margin-bottom: 8px;
  color: #7c543f;
}

.diff-value {
  margin: 0;
  font-family: var(--font-mono);
  font-size: 12px;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 180px;
  overflow: auto;
}

.diff-old {
  color: #b23d39;
}

.diff-new {
  color: #355f49;
}

.diff-table {
  background: #fff;
}

.diff-same {
  font-size: 12.5px;
  color: #355f49;
}

.form-scroll {
  max-height: 70vh;
  overflow-y: auto;
  padding-right: 8px;
}

.form-section {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-secondary);
  letter-spacing: 0.02em;
  margin: 20px 0 10px;
  padding-bottom: 6px;
  border-bottom: 1px solid var(--divider);
  display: flex;
  align-items: center;
  gap: 8px;
}

.form-section:first-child {
  margin-top: 2px;
}

.form-section .el-button {
  margin-left: auto;
}

.empty-hint {
  margin-bottom: 8px;
  font-size: 12.5px;
}

.join-row {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
}

.dim-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 10px 12px 2px;
  margin-bottom: 10px;
  background: var(--bg-subtle);
}

.dim-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 8px;
}

.dim-title {
  font-weight: 600;
  font-size: 12.5px;
  color: var(--text-secondary);
}

.dim-joins {
  margin-bottom: 8px;
  padding-left: 2px;
}

.filter-row {
  display: flex;
  gap: 8px;
  align-items: center;
  margin-bottom: 8px;
}

.upload-row {
  display: flex;
  align-items: center;
  gap: 12px;
}

.import-steps {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  padding: 12px 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-subtle);
  margin-bottom: 12px;
}

.import-step {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  flex: 1 1 180px;
  min-width: 0;
  opacity: 0.72;
}

.import-step.active,
.import-step.done {
  opacity: 1;
}

.step-no {
  flex: 0 0 auto;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 11.5px;
  font-weight: 600;
  background: #fff;
  border: 1px solid var(--border-strong);
  color: var(--text-secondary);
  margin-top: 1px;
}

.import-step.active .step-no {
  background: var(--accent);
  border-color: var(--accent);
  color: #fff;
}

.import-step.done .step-no {
  background: var(--tag-green-bg);
  border-color: transparent;
  color: var(--tag-green-fg);
}

.step-title {
  font-size: 13px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.45;
}

.step-desc {
  font-size: 11.5px;
  color: var(--text-secondary);
  line-height: 1.5;
}

.step-arrow {
  color: var(--text-tertiary);
  display: inline-flex;
  flex: 0 0 auto;
}

.import-result {
  margin-top: 8px;
  padding-top: 12px;
  border-top: 1px solid var(--divider);
}

.import-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 10px;
}

.draft-card {
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 12px 14px;
  margin-bottom: 12px;
  background: #fff;
}

.draft-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 10px;
  flex-wrap: wrap;
}

.draft-head-main {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}

.draft-id {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.draft-name {
  font-weight: 600;
  font-size: 14px;
}

.draft-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
}

.draft-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
  min-width: 0;
}

.draft-cell.span-2 {
  grid-column: span 2;
}

.draft-k {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.draft-v {
  font-size: 13px;
  color: var(--text-primary);
  word-break: break-word;
}

.draft-line {
  line-height: 1.7;
  word-break: break-word;
}

.warning-line {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin-top: 8px;
  padding: 7px 10px;
  border-radius: var(--radius-sm);
  background: var(--tag-yellow-bg);
  color: #7c543f;
  font-size: 12.5px;
  line-height: 1.6;
}

.warning-line .app-icon {
  margin-top: 2px;
  flex: 0 0 auto;
}

.mono-input :deep(textarea) {
  font-family: var(--font-mono);
  font-size: 12.5px;
}

@media (max-width: 720px) {
  .info-grid,
  .draft-grid {
    grid-template-columns: 1fr;
  }

  .info-cell,
  .info-cell:nth-child(2n) {
    border-right: none;
  }

  .info-cell.span-2,
  .draft-cell.span-2 {
    grid-column: span 1;
  }
}
</style>
