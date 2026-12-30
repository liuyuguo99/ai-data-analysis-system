<script setup lang="ts">
import { computed, onMounted, reactive, ref } from 'vue'
import { ElMessage } from 'element-plus'
import PageHeader from '../components/PageHeader.vue'
import AppIcon from '../components/AppIcon.vue'
import HelpTip from '../components/HelpTip.vue'
import { errorMessage, getJson, putJson } from '../lib/api'

interface PublicSettings {
  llm: {
    provider: string
    base_url: string
    api_key_set: boolean
    api_key_masked: string
    model: string
    timeout_s: number
  }
  guardrails: {
    query_timeout_s: number
    max_rows: number
  }
}

const loading = ref(false)
const saving = ref(false)
const errorText = ref('')
const clearApiKey = ref(false)
const publicInfo = ref<PublicSettings | null>(null)

const form = reactive({
  llm: {
    provider: 'none',
    base_url: '',
    api_key: '',
    model: '',
    timeout_s: 30,
  },
  guardrails: {
    query_timeout_s: 15,
    max_rows: 1000,
  },
})

const providerOptions = [
  {
    value: 'none',
    label: '不接模型（none，规则模式）',
    short: '不接模型',
    tag: 'none',
    desc: '规则模式：不调用任何模型，问数意图解析、概念解释、SQL 编译、口径 / 体检 / 对拍 / 评测全部由确定性规则完成，评测基线标记 skipped。',
  },
  {
    value: 'openai_compatible',
    label: 'OpenAI 兼容 API（openai_compatible）',
    short: 'OpenAI 兼容 API',
    tag: 'openai_compatible',
    desc: '云端 OpenAI 兼容：填写 base_url、api_key 与 model；模型只产出 QueryPlan 语义或润色措辞，失败自动回退规则模式。',
  },
  {
    value: 'ollama',
    label: '本地 Ollama（ollama）',
    short: '本地 Ollama',
    tag: 'ollama',
    desc: '本地 Ollama：默认 http://127.0.0.1:11434，填写 model（如 qwen2.5:7b）；数据不出本机，失败自动回退规则模式。',
  },
]

const apiKeyPlaceholder = computed(() => {
  const info = publicInfo.value?.llm
  if (info?.api_key_set) {
    return `已设置（${info.api_key_masked}），留空保持不变`
  }
  return '未设置（留空保持不变；填写后保存即覆盖）'
})

const currentKeyStatus = computed(() => {
  const info = publicInfo.value?.llm
  if (!info) return '尚未加载'
  if (!info.api_key_set) return '未设置 API Key'
  return `已设置 API Key（掩码：${info.api_key_masked}）`
})

const providerHint = computed(() => {
  if (form.llm.provider === 'openai_compatible') {
    return 'OpenAI 兼容：base_url 填 API 根地址（如 https://api.example.com/v1），model 必填；api_key 仅写入不回传明文。'
  }
  if (form.llm.provider === 'ollama') {
    return 'Ollama：base_url 为空时自动填 http://127.0.0.1:11434，model 必填（如 qwen2.5:7b）。'
  }
  return '不接模型：provider=none 时所有功能由确定性规则兜底（规则问数、概念解释、SQL 编译、口径 / 体检 / 对拍 / 评测均可运行，不因缺少 LLM 报错，评测基线为 skipped）。'
})

function applyPublic(data: PublicSettings) {
  publicInfo.value = data
  form.llm.provider = data.llm.provider
  form.llm.base_url = data.llm.base_url
  form.llm.model = data.llm.model
  form.llm.timeout_s = data.llm.timeout_s
  form.guardrails.query_timeout_s = data.guardrails.query_timeout_s
  form.guardrails.max_rows = data.guardrails.max_rows
  form.llm.api_key = ''
  clearApiKey.value = false
}

async function load() {
  loading.value = true
  errorText.value = ''
  try {
    const data = await getJson<PublicSettings>('/api/settings')
    applyPublic(data)
  } catch (e) {
    errorText.value = errorMessage(e)
    ElMessage.error(errorText.value)
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  errorText.value = ''
  try {
    const llm: Record<string, any> = {
      provider: form.llm.provider,
      base_url: (form.llm.base_url || '').trim(),
      model: (form.llm.model || '').trim(),
      timeout_s: Number(form.llm.timeout_s),
    }
    if (clearApiKey.value) {
      llm.api_key = ''
    } else if ((form.llm.api_key || '').trim() !== '') {
      llm.api_key = form.llm.api_key.trim()
    }
    const payload = {
      llm,
      guardrails: {
        query_timeout_s: Number(form.guardrails.query_timeout_s),
        max_rows: Number(form.guardrails.max_rows),
      },
    }
    const data = await putJson<PublicSettings>('/api/settings', payload)
    applyPublic(data)
    ElMessage.success('设置已保存')
  } catch (e) {
    errorText.value = errorMessage(e)
    ElMessage.error(errorText.value)
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="settings-page">
    <PageHeader
      title="设置"
      desc="配置 LLM 模型（默认不接模型，规则模式全功能可用）与只读查询护栏；保存后立即生效并写入本地元数据库。"
    >
      <template #title-extra>
        <HelpTip term="guardrail" />
      </template>
    </PageHeader>

    <div v-if="errorText" class="callout red form-error">
      <span class="callout-icon"><AppIcon name="alert" :size="15" /></span>
      <div class="callout-body">
        <div class="callout-title">保存失败</div>
        <div class="callout-desc">{{ errorText }}</div>
      </div>
    </div>

    <!-- LLM 配置 -->
    <section class="panel" v-loading="loading">
      <div class="panel-head">
        <div class="panel-title">
          <span>LLM 配置</span>
          <HelpTip term="llm" />
        </div>
        <el-tag
          size="small"
          :type="publicInfo?.llm.provider === 'none' || !publicInfo ? 'info' : 'success'"
          effect="plain"
        >
          当前 provider：{{ publicInfo?.llm.provider || 'none' }}
        </el-tag>
      </div>
      <div class="panel-body">
        <div class="provider-cards" role="radiogroup" aria-label="provider">
          <button
            v-for="opt in providerOptions"
            :key="opt.value"
            type="button"
            role="radio"
            class="provider-card"
            :class="{ 'is-active': form.llm.provider === opt.value }"
            :aria-checked="form.llm.provider === opt.value"
            :data-provider="opt.value"
            @click="form.llm.provider = opt.value"
          >
            <span class="provider-radio" />
            <span class="provider-main">
              <span class="provider-title">{{ opt.short }} <code>{{ opt.tag }}</code></span>
              <span class="provider-desc">{{ opt.desc }}</span>
            </span>
          </button>
        </div>
        <div class="hint provider-hint">{{ providerHint }}</div>

        <el-form label-width="140px" label-position="right" style="margin-top: 16px">
          <el-form-item label="base_url">
            <el-input
              v-model="form.llm.base_url"
              :placeholder="form.llm.provider === 'ollama' ? 'http://127.0.0.1:11434（留空自动填充）' : 'https://api.example.com/v1'"
              clearable
            />
            <div v-if="form.llm.provider === 'openai_compatible'" class="muted form-hint">
              必填：OpenAI 兼容 API 根地址（如 https://host/v1）
            </div>
            <div v-else-if="form.llm.provider === 'ollama'" class="muted form-hint">
              可选：本地 Ollama 地址，留空保存时自动填 http://127.0.0.1:11434
            </div>
          </el-form-item>

          <el-form-item label="api_key">
            <el-input
              v-model="form.llm.api_key"
              type="password"
              show-password
              :placeholder="apiKeyPlaceholder"
              autocomplete="new-password"
            />
            <div class="muted form-hint">
              {{ currentKeyStatus }} · 明文永不出现在接口响应中；留空不修改，填写则覆盖已保存值。
            </div>
            <el-checkbox v-model="clearApiKey" style="margin-top: 4px" :disabled="!publicInfo?.llm.api_key_set">
              清除已保存的 API Key（保存后生效，发送空字符串）
            </el-checkbox>
          </el-form-item>

          <el-form-item label="model">
            <el-input v-model="form.llm.model" placeholder="模型名，如 demo-model 或 qwen2.5:7b" clearable />
            <div class="muted form-hint">
              provider=openai_compatible 时必填；provider=ollama 时必填；provider=none 时无需填写。
            </div>
          </el-form-item>

          <el-form-item label="请求超时 timeout_s">
            <el-input-number v-model="form.llm.timeout_s" :min="1" :max="300" :step="1" />
            <span class="muted" style="margin-left: 10px">单次 LLM 请求超时秒数（1~300，默认 30）</span>
          </el-form-item>
        </el-form>
      </div>
    </section>

    <!-- 查询护栏 -->
    <section class="panel">
      <div class="panel-head">
        <div class="panel-title">
          <span>查询护栏（guardrails）</span>
          <HelpTip term="guardrail" />
        </div>
      </div>
      <div class="panel-body">
        <el-form label-width="140px" label-position="right">
          <el-form-item label="query_timeout_s">
            <el-input-number v-model="form.guardrails.query_timeout_s" :min="1" :max="120" :step="1" />
            <span class="muted" style="margin-left: 10px">
              只读 SQL 执行超时秒数（1~120，默认 15）；超时返回 SQL_TIMEOUT 并在问数校验中标记失败
            </span>
          </el-form-item>
          <el-form-item label="max_rows">
            <el-input-number v-model="form.guardrails.max_rows" :min="1" :max="100000" :step="100" />
            <span class="muted" style="margin-left: 10px">
              查询最多返回行数（1~100000，默认 1000）；超过时截断并提示
            </span>
          </el-form-item>
        </el-form>
        <div class="callout green">
          <span class="callout-icon"><AppIcon name="shield" :size="15" /></span>
          <div class="callout-body">
            <div class="callout-title">只读 SQL 护栏始终生效</div>
            <div class="callout-desc">
              无论是否配置模型，问数 / 对拍 SQL 仅允许单条 SELECT 或 WITH ... SELECT；禁止多语句、注释绕过与 DDL/DML；
              维度关联 LEFT JOIN、口径强制关联 INNER JOIN；所有查询在只读 DuckDB 连接执行。
            </div>
          </div>
        </div>
        <div class="save-row">
          <el-button type="primary" :loading="saving" :disabled="loading" @click="save">保存设置</el-button>
          <el-button :disabled="loading || saving" @click="load">重新加载</el-button>
          <span class="hint">保存调用 PUT /api/settings；校验失败时在页面顶部与上方显示后端返回的中文错误（如 INVALID_SETTINGS）。</span>
        </div>
      </div>
    </section>

    <!-- 当前配置概览 -->
    <section class="panel">
      <div class="panel-head">
        <div class="panel-title">当前配置概览</div>
        <span class="panel-sub">最近一次从 GET /api/settings 读取或保存成功后的生效值</span>
      </div>
      <div class="panel-body">
        <div class="overview-grid">
          <div class="overview-cell">
            <span class="overview-k">provider</span>
            <span class="overview-v">
              <span class="soft-tag" :class="publicInfo?.llm.provider === 'none' || !publicInfo ? '' : 'green'">
                {{ publicInfo?.llm.provider || 'none' }}
              </span>
            </span>
          </div>
          <div class="overview-cell">
            <span class="overview-k">model</span>
            <span class="overview-v">{{ publicInfo?.llm.model || '—' }}</span>
          </div>
          <div class="overview-cell">
            <span class="overview-k">base_url</span>
            <span class="overview-v mono">{{ publicInfo?.llm.base_url || '—' }}</span>
          </div>
          <div class="overview-cell">
            <span class="overview-k">API Key</span>
            <span class="overview-v">{{ currentKeyStatus }}</span>
          </div>
          <div class="overview-cell">
            <span class="overview-k">LLM 超时</span>
            <span class="overview-v tabular">{{ publicInfo?.llm.timeout_s ?? 30 }} 秒</span>
          </div>
          <div class="overview-cell">
            <span class="overview-k">查询超时</span>
            <span class="overview-v tabular">{{ publicInfo?.guardrails.query_timeout_s ?? 15 }} 秒</span>
          </div>
          <div class="overview-cell">
            <span class="overview-k">最大行数</span>
            <span class="overview-v tabular">{{ publicInfo?.guardrails.max_rows ?? 1000 }} 行</span>
          </div>
          <div class="overview-cell">
            <span class="overview-k">运行模式</span>
            <span class="overview-v">
              {{
                publicInfo?.llm.provider && publicInfo.llm.provider !== 'none'
                  ? '规则 + LLM 增强（auto 可回退规则）'
                  : '纯规则模式（provider=none）'
              }}
            </span>
          </div>
        </div>
      </div>
    </section>
  </div>
</template>

<style scoped>
.form-error {
  margin-bottom: 16px;
}

.provider-cards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}

.provider-card {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  text-align: left;
  padding: 12px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: #fff;
  font-family: inherit;
  cursor: pointer;
  transition: border-color 0.12s ease, background 0.12s ease, box-shadow 0.12s ease;
  min-height: 96px;
}

.provider-card:hover {
  border-color: #d0cfcc;
  background: #fcfcfb;
}

.provider-card.is-active {
  border-color: var(--accent);
  background: #f7fbff;
  box-shadow: 0 0 0 2px var(--accent-ring);
}

.provider-radio {
  flex: 0 0 auto;
  width: 15px;
  height: 15px;
  margin-top: 2px;
  border-radius: 50%;
  border: 1.5px solid var(--border-strong);
  background: #fff;
  position: relative;
}

.provider-card.is-active .provider-radio {
  border-color: var(--accent);
}

.provider-card.is-active .provider-radio::after {
  content: '';
  position: absolute;
  inset: 2.5px;
  border-radius: 50%;
  background: var(--accent);
}

.provider-main {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}

.provider-title {
  font-size: 13.5px;
  font-weight: 600;
  color: var(--text-primary);
  line-height: 1.45;
}

.provider-title code {
  font-family: var(--font-mono);
  font-size: 11px;
  font-weight: 400;
  color: var(--text-tertiary);
  margin-left: 3px;
}

.provider-desc {
  font-size: 12px;
  line-height: 1.6;
  color: var(--text-secondary);
}

.provider-hint {
  margin-top: 10px;
  padding: 8px 10px;
  border-radius: var(--radius-sm);
  background: var(--bg-subtle);
  border: 1px solid var(--border);
}

.form-hint {
  margin-top: 4px;
  line-height: 1.6;
  font-size: 12px;
  width: 100%;
}

.save-row {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 16px;
  flex-wrap: wrap;
}

.save-row .hint {
  flex: 1 1 280px;
}

.overview-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
}

.overview-cell {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 9px 12px;
  border-bottom: 1px solid var(--divider);
  border-right: 1px solid var(--divider);
  min-width: 0;
}

.overview-cell:nth-child(4n) {
  border-right: none;
}

.overview-cell:nth-last-child(-n + 4) {
  border-bottom: none;
}

.overview-k {
  font-size: 11.5px;
  color: var(--text-tertiary);
}

.overview-v {
  font-size: 13px;
  color: var(--text-primary);
  word-break: break-word;
}

@media (max-width: 1000px) {
  .provider-cards {
    grid-template-columns: 1fr;
  }

  .provider-card {
    min-height: 0;
  }

  .overview-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }

  .overview-cell:nth-child(4n) {
    border-right: 1px solid var(--divider);
  }

  .overview-cell:nth-child(2n) {
    border-right: none;
  }

  .overview-cell:nth-last-child(-n + 4) {
    border-bottom: 1px solid var(--divider);
  }

  .overview-cell:nth-last-child(-n + 2) {
    border-bottom: none;
  }
}
</style>
