/**
 * Starts the isolated Vue Vite dev server for browser acceptance tests and
 * proxies all API routes to the disposable mock API (never port 8000).
 */
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'

const webRoot = fileURLToPath(new URL('../..', import.meta.url))
const host = process.env.CARDS_E2E_WEB_HOST || '127.0.0.1'
const port = Number(process.env.CARDS_E2E_WEB_PORT || 5180)
const mockTarget = `http://${process.env.CARDS_E2E_MOCK_HOST || '127.0.0.1'}:${process.env.CARDS_E2E_MOCK_PORT || 5181}`

function proxyFor(target) {
  return {
    '/auth': { target, changeOrigin: false },
    '/cards': { target, changeOrigin: false },
    '/health': { target, changeOrigin: false },
    '/prd': { target, changeOrigin: false },
    '/assistant': { target, changeOrigin: false },
  }
}

const server = await createServer({
  root: webRoot,
  configFile: fileURLToPath(new URL('../../vite.config.ts', import.meta.url)),
  logLevel: 'error',
  server: {
    host,
    port,
    strictPort: true,
    proxy: proxyFor(mockTarget),
  },
})

await server.listen()
console.log(`Vite test server listening on http://${host}:${port}`)

async function shutdown() {
  await server.close()
  process.exit(0)
}

process.on('SIGTERM', () => void shutdown())
process.on('SIGINT', () => void shutdown())
