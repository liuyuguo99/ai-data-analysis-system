import { createRouter, createWebHashHistory, type RouteRecordRaw } from 'vue-router'

import HomeView from '../views/HomeView.vue'
import DatasourceView from '../views/DatasourceView.vue'
import HealthView from '../views/HealthView.vue'
import MetricsView from '../views/MetricsView.vue'
import NlqView from '../views/NlqView.vue'
import DiffView from '../views/DiffView.vue'
import FeedbackView from '../views/FeedbackView.vue'
import SettingsView from '../views/SettingsView.vue'

// 8 个路由（hash 模式，便于本地静态托管）：概览 + 7 个业务页面
// 问数页单独用更窄的阅读宽度（meta.narrow），其余页面保持 1120px 主内容宽度
export const routes: RouteRecordRaw[] = [
  { path: '/', redirect: '/home' },
  { path: '/home', name: 'home', component: HomeView, meta: { title: '概览' } },
  { path: '/datasources', name: 'datasources', component: DatasourceView, meta: { title: '数据源' } },
  { path: '/health', name: 'health', component: HealthView, meta: { title: '数据体检' } },
  { path: '/metrics', name: 'metrics', component: MetricsView, meta: { title: '口径中心' } },
  { path: '/nlq', name: 'nlq', component: NlqView, meta: { title: 'AI 问数', narrow: true } },
  { path: '/diff', name: 'diff', component: DiffView, meta: { title: '对拍' } },
  { path: '/feedback', name: 'feedback', component: FeedbackView, meta: { title: '反馈与评测' } },
  { path: '/settings', name: 'settings', component: SettingsView, meta: { title: '设置' } },
  { path: '/:pathMatch(.*)*', redirect: '/home' },
]

const router = createRouter({
  history: createWebHashHistory(),
  routes,
})

router.afterEach((to) => {
  const title = (to.meta?.title as string | undefined) ?? ''
  document.title = title ? `${title} · AI 数据分析系统` : 'AI 数据分析系统'
})

export default router
