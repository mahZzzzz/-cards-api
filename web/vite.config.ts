import { fileURLToPath } from 'node:url'
import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { resolveApiBaseUrl } from './src/config/apiBaseUrl.ts'

const webRoot = fileURLToPath(new URL('.', import.meta.url))
const apiTarget = 'http://127.0.0.1:8000'

export default defineConfig(({ command, mode }) => {
  if (command === 'build') {
    const env = loadEnv(mode, webRoot, 'VITE_')
    const configuredApiBaseUrl =
      process.env.VITE_CARDS_API_BASE_URL ?? env.VITE_CARDS_API_BASE_URL
    // Fail the production build fast on an unsafe or malformed API base URL.
    resolveApiBaseUrl(configuredApiBaseUrl, false)
  }

  return {
    plugins: [vue()],
    server: {
      host: '127.0.0.1',
      port: 5173,
      strictPort: true,
      proxy: {
        '/auth': { target: apiTarget, changeOrigin: false },
        '/cards': { target: apiTarget, changeOrigin: false },
        '/health': { target: apiTarget, changeOrigin: false },
        '/prd': { target: apiTarget, changeOrigin: false },
        '/assistant': { target: apiTarget, changeOrigin: false },
      },
    },
    preview: {
      host: '127.0.0.1',
      port: 4173,
      strictPort: true,
    },
    build: {
      outDir: 'dist',
      emptyOutDir: true,
    },
  }
})
