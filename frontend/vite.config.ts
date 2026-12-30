import { defineConfig } from 'vite'
import vue from '@vitejs/plugin-vue'

// 前端开发端口 5173；/api 代理到后端 http://127.0.0.1:8790（端口约定见 docs/CONTRACT.md）
export default defineConfig({
  plugins: [vue()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8790',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
  },
})
