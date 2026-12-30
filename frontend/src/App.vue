<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useRoute } from 'vue-router'
import AppIcon from './components/AppIcon.vue'

const route = useRoute()

const navItems = [
  { path: '/home', label: '概览', icon: 'home' },
  { path: '/datasources', label: '数据源', icon: 'database' },
  { path: '/health', label: '数据体检', icon: 'shield' },
  { path: '/metrics', label: '口径中心', icon: 'book' },
  { path: '/nlq', label: 'AI 问数', icon: 'sparkles' },
  { path: '/diff', label: '对拍', icon: 'compare' },
  { path: '/feedback', label: '反馈与评测', icon: 'message' },
  { path: '/settings', label: '设置', icon: 'settings' },
]

type BackendState = 'checking' | 'ok' | 'down'
const backendState = ref<BackendState>('checking')
const backendVersion = ref('')
const backendDetail = ref('检查后端连接中…')

async function checkBackend() {
  backendState.value = 'checking'
  backendDetail.value = '检查后端连接中…'
  try {
    const resp = await fetch('/api/healthz')
    const data = await resp.json()
    if (resp.ok && data.status === 'ok') {
      backendState.value = 'ok'
      backendVersion.value = data.version ? String(data.version) : ''
      backendDetail.value = `后端正常 · v${data.version} · 端口 ${data.port}`
    } else {
      backendState.value = 'down'
      backendDetail.value = `后端状态异常：${data.status ?? resp.status}`
    }
  } catch {
    backendState.value = 'down'
    backendDetail.value = '后端未连接（请启动 uvicorn，端口 8790）'
  }
}

const isNarrow = computed(() => !!route.meta?.narrow)

onMounted(checkBackend)
</script>

<template>
  <div class="app-shell">
    <aside class="layout-aside">
      <div class="brand">
        <span class="brand-mark"><AppIcon name="chart" :size="16" :stroke-width="1.8" /></span>
        <div class="brand-text">
          <div class="brand-name">AI 数据分析系统</div>
          <div class="brand-sub">本地用数工作台</div>
        </div>
      </div>

      <nav class="nav" aria-label="主导航">
        <RouterLink
          v-for="item in navItems"
          :key="item.path"
          :to="item.path"
          class="nav-item"
          :class="{ 'is-active': route.path === item.path }"
          :title="item.label"
        >
          <AppIcon :name="item.icon" :size="16" />
          <span>{{ item.label }}</span>
        </RouterLink>
      </nav>

      <div class="aside-foot">
        <div class="backend-status" :class="`is-${backendState}`" :title="backendDetail">
          <span class="status-dot" />
          <span v-if="backendState === 'ok'">
            后端已连接<span v-if="backendVersion" class="backend-ver"> · v{{ backendVersion }}</span>
          </span>
          <span v-else-if="backendState === 'checking'">检查后端连接中…</span>
          <span v-else>后端未连接</span>
        </div>
        <p class="aside-disclaimer">
          演示数据全部为政务政务服务合成数据（虚构区县/部门/事项/办件/评价），不含任何真实单位与个人信息。
        </p>
      </div>
    </aside>

    <main class="layout-main">
      <div class="main-inner" :class="{ narrow: isNarrow }">
        <router-view />
      </div>
    </main>
  </div>
</template>
