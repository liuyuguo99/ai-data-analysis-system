<script setup lang="ts">
import { onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import HelpTip from '../components/HelpTip.vue'
import { errorMessage, getJson, uploadFile } from '../lib/api'

interface Datasource {
  id: number
  type: 'duckdb_demo' | 'csv_upload'
  name: string
  path: string | null
  table_name: string | null
  status: string
  config: Record<string, unknown>
  created_at: string
}

interface TableInfo {
  table: string
  row_count: number
  column_count: number
  source: 'demo' | 'upload'
  description: string
}

interface TopValue {
  value: string | number | boolean | null
  count: number
}

interface ProfileColumn {
  name: string
  type: string
  ordinal: number
  nullable: boolean
  null_count: number
  null_rate: number
  distinct_count: number
  min: string | number | null
  max: string | number | null
  top_values: TopValue[]
  sample_values: Array<string | number | boolean | null>
}

interface TableProfile {
  table: string
  row_count: number
  column_count: number
  source: string
  profiled_at: string
  as_of_date: string | null
  columns: ProfileColumn[]
}

interface UploadResult {
  id: number
  type: string
  name: string
  path: string
  table_name: string
  status: string
  columns: Array<{ name: string; type: string }>
  row_count: number
  created_at: string
}

const MAX_UPLOAD_BYTES = 20 * 1024 * 1024

const datasources = ref<Datasource[]>([])
const tables = ref<TableInfo[]>([])
const loadingDs = ref(false)
const loadingTables = ref(false)

const fileInput = ref<HTMLInputElement | null>(null)
const selectedFile = ref<File | null>(null)
const uploading = ref(false)
const showAdvanced = ref(false)
const uploadForm = reactive({
  tableName: '',
  encoding: 'auto',
  datasourceName: '',
})

const profile = ref<TableProfile | null>(null)
const profileLoading = ref(false)
const profileTableName = ref('')

async function loadDatasources() {
  loadingDs.value = true
  try {
    const res = await getJson<{ items: Datasource[]; total: number }>('/api/datasources')
    datasources.value = res.items
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingDs.value = false
  }
}

async function loadTables() {
  loadingTables.value = true
  try {
    const res = await getJson<{ items: TableInfo[]; total: number }>('/api/tables')
    tables.value = res.items
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    loadingTables.value = false
  }
}

async function refreshAll() {
  await Promise.all([loadDatasources(), loadTables()])
}

function chooseFile() {
  fileInput.value?.click()
}

function onFileChange(event: Event) {
  const input = event.target as HTMLInputElement
  const file = input.files && input.files.length > 0 ? input.files[0] : null
  if (file && !file.name.toLowerCase().endsWith('.csv')) {
    ElMessage.warning('仅支持上传 .csv 文件')
    selectedFile.value = null
    input.value = ''
    return
  }
  if (file && file.size > MAX_UPLOAD_BYTES) {
    ElMessage.warning('文件超过 20MB 上限，请拆分后再上传')
    selectedFile.value = null
    input.value = ''
    return
  }
  selectedFile.value = file
}

function clearFile() {
  selectedFile.value = null
  if (fileInput.value) fileInput.value.value = ''
}

async function submitUpload() {
  if (!selectedFile.value) {
    ElMessage.warning('请先选择要上传的 CSV 文件')
    return
  }
  const form = new FormData()
  form.append('file', selectedFile.value)
  if (uploadForm.tableName.trim()) form.append('table_name', uploadForm.tableName.trim())
  form.append('encoding', uploadForm.encoding)
  if (uploadForm.datasourceName.trim()) form.append('datasource_name', uploadForm.datasourceName.trim())
  uploading.value = true
  try {
    const res = await uploadFile<UploadResult>('/api/datasources/upload', form)
    ElMessage.success(
      `上传成功：表 ${res.table_name}（${res.row_count} 行，${res.columns.length} 列）`,
    )
    uploadForm.tableName = ''
    uploadForm.datasourceName = ''
    clearFile()
    await Promise.all([loadDatasources(), loadTables()])
    await loadProfile(res.table_name)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    uploading.value = false
  }
}

async function loadProfile(table: string) {
  profileLoading.value = true
  profileTableName.value = table
  try {
    profile.value = await getJson<TableProfile>(`/api/tables/${encodeURIComponent(table)}/profile`)
  } catch (e) {
    ElMessage.error(errorMessage(e))
  } finally {
    profileLoading.value = false
  }
}

function onTableRowClick(row: TableInfo) {
  void loadProfile(row.table)
}

function formatNumber(v: number | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return Number(v).toLocaleString('zh-CN')
}

function formatRate(rate: number): string {
  const n = Number(rate)
  if (!Number.isFinite(n)) return '—'
  return `${(n * 100).toFixed(2)}%`
}

function formatValue(v: string | number | boolean | null | undefined): string {
  if (v === null || v === undefined) return '—'
  return String(v)
}

function closeProfile() {
  profile.value = null
  profileTableName.value = ''
}

onMounted(() => {
  void Promise.all([loadDatasources(), loadTables()])
})
</script>

<template>
  <div class="datasource-page">
    <PageHeader
      title="数据源"
      desc="管理内置演示库与上传数据源，查看业务表清单与字段画像；CSV 上传后自动在 DuckDB 建表并写入元数据。"
    >
      <template #actions>
        <el-button :loading="loadingDs || loadingTables" @click="refreshAll">
          <AppIcon name="refresh" :size="15" style="margin-right: 6px" />刷新
        </el-button>
      </template>
    </PageHeader>

    <!-- 数据源列表 -->
    <section class="panel panel-datasources">
      <div class="panel-head">
        <div class="panel-title">
          数据源列表
          <span class="panel-sub">共 {{ datasources.length }} 个</span>
          <HelpTip term="datasource_demo" />
        </div>
        <span class="panel-sub">内置演示库为只读 DuckDB 政务合成数据；上传表可读写画像元数据</span>
      </div>
      <div v-loading="loadingDs" class="panel-body flush">
        <table class="data-table">
          <thead>
            <tr>
              <th style="width: 56px">ID</th>
              <th style="width: 108px">类型</th>
              <th>名称</th>
              <th>路径</th>
              <th style="width: 150px">关联表</th>
              <th style="width: 88px">状态</th>
              <th style="width: 168px">创建时间</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="row in datasources" :key="row.id">
              <td class="muted tabular">{{ row.id }}</td>
              <td>
                <span class="soft-tag" :class="row.type === 'duckdb_demo' ? 'green' : 'yellow'">
                  {{ row.type === 'duckdb_demo' ? '内置演示库' : 'CSV 上传' }}
                </span>
              </td>
              <td class="ds-name">{{ row.name }}</td>
              <td class="mono muted">{{ row.path || '—' }}</td>
              <td class="mono">{{ row.table_name || '—' }}</td>
              <td>
                <span class="status-inline">
                  <span class="dot" :class="{ ok: row.status === 'connected' }" />
                  {{ row.status === 'connected' ? '已连接' : row.status }}
                </span>
              </td>
              <td class="muted tabular">{{ row.created_at }}</td>
            </tr>
          </tbody>
        </table>
        <div v-if="!loadingDs && datasources.length === 0" class="empty-inline">暂无数据源</div>
      </div>
    </section>

    <!-- CSV 上传 -->
    <section class="panel panel-upload">
      <div class="panel-head">
        <div class="panel-title">
          CSV 上传导入
          <HelpTip term="datasource" />
        </div>
        <span class="panel-sub">仅 .csv，≤ 20MB；上传后自动在 DuckDB 建表</span>
      </div>
      <div class="panel-body">
        <div class="upload-row">
          <input
            ref="fileInput"
            type="file"
            accept=".csv,text/csv"
            style="display: none"
            @change="onFileChange"
          />
          <el-button @click="chooseFile">
            <AppIcon name="upload" :size="15" style="margin-right: 6px" />选择 CSV 文件
          </el-button>
          <span class="file-name" :class="{ 'is-selected': !!selectedFile }">
            {{
              selectedFile
                ? `${selectedFile.name}（${(selectedFile.size / 1024).toFixed(1)} KB）`
                : '未选择文件（仅 .csv，≤ 20MB）'
            }}
          </span>
          <button v-if="selectedFile" type="button" class="text-btn" @click="clearFile">清除</button>
          <div class="spacer" />
          <el-button type="primary" :loading="uploading" @click="submitUpload">上传导入</el-button>
        </div>

        <button
          type="button"
          class="adv-toggle"
          :aria-expanded="showAdvanced"
          @click="showAdvanced = !showAdvanced"
        >
          <AppIcon :name="showAdvanced ? 'chevronDown' : 'chevronRight'" :size="14" />
          高级选项（表名 / 编码 / 数据源名称）
        </button>

        <div v-show="showAdvanced" class="adv-grid">
          <div class="field">
            <label class="field-label">表名（可选）</label>
            <el-input
              v-model="uploadForm.tableName"
              placeholder="留空则由文件名清洗为 upload_xxx；需匹配 ^[a-z_][a-z0-9_]{1,63}$"
              maxlength="64"
            />
          </div>
          <div class="field">
            <label class="field-label">编码</label>
            <el-select v-model="uploadForm.encoding" style="width: 100%">
              <el-option label="自动（先 UTF-8 后 GBK）" value="auto" />
              <el-option label="UTF-8" value="utf-8" />
              <el-option label="GBK" value="gbk" />
            </el-select>
          </div>
          <div class="field">
            <label class="field-label">数据源名称</label>
            <el-input
              v-model="uploadForm.datasourceName"
              placeholder="可选，默认使用原文件名"
              maxlength="100"
            />
          </div>
        </div>

        <div class="hint" style="margin-top: 10px">
          上传后将在 DuckDB 中创建真实表，并写入 datasources / tables / columns 元数据。
        </div>
      </div>
    </section>

    <!-- 表清单 -->
    <section class="panel panel-tables">
      <div class="panel-head">
        <div class="panel-title">
          表清单
          <span class="panel-sub">共 {{ tables.length }} 张表 · 点击任意表行查看字段画像</span>
        </div>
        <el-button size="small" :loading="loadingTables" @click="loadTables">
          <AppIcon name="refresh" :size="14" style="margin-right: 5px" />刷新
        </el-button>
      </div>
      <div v-loading="loadingTables" class="panel-body flush">
        <table class="data-table table-clickable">
          <thead>
            <tr>
              <th style="width: 190px">表名</th>
              <th style="width: 92px">来源</th>
              <th style="width: 120px" class="num">行数</th>
              <th style="width: 72px" class="num">列数</th>
              <th>描述</th>
              <th style="width: 96px"></th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="row in tables"
              :key="row.table"
              class="is-clickable"
              :class="{ 'is-selected': row.table === profileTableName }"
              @click="onTableRowClick(row)"
            >
              <td class="mono table-name">{{ row.table }}</td>
              <td>
                <span class="soft-tag" :class="row.source === 'demo' ? 'green' : 'yellow'">
                  {{ row.source === 'demo' ? '演示库' : '上传表' }}
                </span>
              </td>
              <td class="num tabular">{{ formatNumber(row.row_count) }}</td>
              <td class="num tabular">{{ row.column_count }}</td>
              <td class="muted table-desc">{{ row.description || '—' }}</td>
              <td style="text-align: right">
                <el-button
                  link
                  type="primary"
                  size="small"
                  :loading="profileLoading && profileTableName === row.table"
                  @click.stop="loadProfile(row.table)"
                >
                  查看画像
                </el-button>
              </td>
            </tr>
          </tbody>
        </table>
        <div v-if="!loadingTables && tables.length === 0" class="empty-inline">暂无表</div>
      </div>
    </section>

    <!-- 表画像 -->
    <section v-if="profile" v-loading="profileLoading" class="panel panel-profile">
      <div class="panel-head">
        <div class="panel-title">
          <span class="mono profile-table-name">{{ profile.table }}</span>
          表画像
          <span class="soft-tag" :class="profile.source === 'demo' ? 'green' : 'yellow'">
            {{ profile.source === 'demo' ? '演示库' : '上传表' }}
          </span>
        </div>
        <el-button size="small" @click="closeProfile">收起画像</el-button>
      </div>
      <div class="panel-body">
        <div class="profile-meta">
          <div class="meta-cell">
            <span class="meta-k">行数</span>
            <span class="meta-v tabular">{{ formatNumber(profile.row_count) }}</span>
          </div>
          <div class="meta-cell">
            <span class="meta-k">列数</span>
            <span class="meta-v tabular">{{ profile.column_count }}</span>
          </div>
          <div class="meta-cell">
            <span class="meta-k">画像时间</span>
            <span class="meta-v small tabular">{{ profile.profiled_at }}</span>
          </div>
          <div class="meta-cell">
            <span class="meta-k">数据基准日</span>
            <span class="meta-v small tabular">{{ profile.as_of_date || '—' }}</span>
          </div>
        </div>
        <div class="profile-table-wrap">
          <table class="data-table profile-table">
            <thead>
              <tr>
                <th style="width: 44px">#</th>
                <th style="width: 190px">列名 / 类型</th>
                <th style="width: 60px">可空</th>
                <th style="width: 140px">空值率</th>
                <th style="width: 96px" class="num">去重数</th>
                <th style="width: 152px">最小值</th>
                <th style="width: 152px">最大值</th>
                <th style="min-width: 220px">Top 值（≤5）</th>
                <th style="min-width: 180px">样例（≤5）</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="col in profile.columns" :key="col.name">
                <td class="muted tabular">{{ col.ordinal }}</td>
                <td>
                  <div class="col-name mono">{{ col.name }}</div>
                  <div class="col-type">{{ col.type }}</div>
                </td>
                <td class="muted">{{ col.nullable ? '是' : '否' }}</td>
                <td>
                  <div class="null-cell">
                    <span class="tabular null-rate">{{ formatRate(col.null_rate) }}</span>
                    <span class="null-count tertiary">{{ formatNumber(col.null_count) }} 行</span>
                  </div>
                  <div class="null-track">
                    <div class="null-bar" :style="{ width: `${Math.min(100, col.null_rate * 100)}%` }" />
                  </div>
                </td>
                <td class="num tabular">{{ formatNumber(col.distinct_count) }}</td>
                <td class="mono nowrap-cell">{{ formatValue(col.min) }}</td>
                <td class="mono nowrap-cell">{{ formatValue(col.max) }}</td>
                <td>
                  <div class="chips">
                    <span v-for="(t, i) in col.top_values" :key="i" class="chip">
                      {{ formatValue(t.value) }}<em>×{{ t.count }}</em>
                    </span>
                    <span v-if="!col.top_values || col.top_values.length === 0" class="muted">—</span>
                  </div>
                </td>
                <td>
                  <div class="chips">
                    <span
                      v-for="(v, i) in col.sample_values"
                      :key="i"
                      class="chip ghost"
                    >
                      {{ formatValue(v) }}
                    </span>
                    <span v-if="!col.sample_values || col.sample_values.length === 0" class="muted">—</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="hint" style="margin-top: 10px">
          画像实时计算空值率、去重数、min/max、Top 值、样例（top_values 最多 5 项、sample_values 最多 5 个非空去重值），并缓存写回 tables / columns 元数据。
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.panel-body.flush {
  padding: 2px 6px 6px;
}

.ds-name {
  font-weight: 600;
  color: var(--text-primary);
}

.status-inline {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--text-secondary);
}

.status-inline .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--text-tertiary);
}

.status-inline .dot.ok {
  background: var(--tag-green-fg);
}

.empty-inline {
  padding: 26px 12px;
  text-align: center;
  color: var(--text-tertiary);
  font-size: 13px;
}

.upload-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.file-name {
  font-size: 13px;
  color: var(--text-tertiary);
}

.file-name.is-selected {
  color: var(--text-primary);
  font-weight: 500;
}

.text-btn {
  border: none;
  background: transparent;
  color: var(--accent);
  font-family: inherit;
  font-size: 12.5px;
  cursor: pointer;
  padding: 2px 4px;
}

.text-btn:hover {
  text-decoration: underline;
}

.adv-toggle {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-top: 12px;
  padding: 4px 2px;
  border: none;
  background: transparent;
  color: var(--text-secondary);
  font-family: inherit;
  font-size: 12.5px;
  cursor: pointer;
}

.adv-toggle:hover {
  color: var(--text-primary);
}

.adv-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
  gap: 12px 16px;
  margin-top: 10px;
  padding: 14px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-subtle);
}

.field {
  display: flex;
  flex-direction: column;
  gap: 5px;
  min-width: 0;
}

.field-label {
  font-size: 12.5px;
  font-weight: 500;
  color: var(--text-secondary);
}

.table-name {
  font-weight: 600;
  font-size: 13px;
  color: var(--text-primary);
}

.table-desc {
  font-size: 12.5px;
  line-height: 1.5;
}

.profile-table-name {
  font-size: 14px;
  font-weight: 600;
}

.profile-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 28px;
  padding-bottom: 14px;
  margin-bottom: 12px;
  border-bottom: 1px solid var(--divider);
}

.meta-cell {
  display: flex;
  flex-direction: column;
  gap: 1px;
}

.meta-k {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.meta-v {
  font-size: 16px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.4;
}

.meta-v.small {
  font-size: 13px;
  font-weight: 500;
}

.profile-table-wrap {
  overflow-x: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius);
}

.profile-table {
  min-width: 980px;
}

.profile-table th {
  background: var(--bg-subtle);
}

.col-name {
  font-weight: 600;
  color: var(--text-primary);
  font-size: 12.5px;
}

.col-type {
  font-size: 11.5px;
  color: var(--text-tertiary);
  font-family: var(--font-mono);
}

.nowrap-cell {
  white-space: nowrap;
}

.null-cell {
  display: flex;
  align-items: baseline;
  gap: 6px;
}

.null-rate {
  font-size: 12.5px;
  font-weight: 600;
  color: var(--text-primary);
}

.null-count {
  font-size: 11px;
}

.null-track {
  margin-top: 3px;
  height: 3px;
  border-radius: 99px;
  background: var(--bg-hover);
  overflow: hidden;
  max-width: 110px;
}

.null-bar {
  height: 100%;
  background: #d4a24c;
  border-radius: 99px;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  padding: 1px 6px;
  border-radius: 4px;
  background: var(--bg-subtle);
  border: 1px solid var(--border);
  font-size: 11.5px;
  line-height: 1.55;
  color: var(--text-primary);
  white-space: nowrap;
}

.chip em {
  font-style: normal;
  color: var(--text-tertiary);
  font-size: 10.5px;
}

.chip.ghost {
  background: transparent;
  color: var(--text-secondary);
}
</style>
