/**
 * Isolated Vite dev server for the real-FastAPI smoke harness.
 *
 * It proxies API routes only to the disposable smoke FastAPI instance on a
 * dedicated loopback port and explicitly refuses the normal API/mock ports.
 */
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import path from 'node:path'

const webRoot = fileURLToPath(new URL('../..', import.meta.url))
const host = process.env.CARDS_SMOKE_WEB_HOST || '127.0.0.1'
const port = Number(process.env.CARDS_SMOKE_WEB_PORT || 5190)
const apiHost = process.env.CARDS_SMOKE_API_HOST || '127.0.0.1'
const apiPort = Number(process.env.CARDS_SMOKE_API_PORT || 5191)

const FORBIDDEN_PORTS = new Set([8000, 5173, 5180, 5181])

if (
  host !== '127.0.0.1' ||
  apiHost !== '127.0.0.1' ||
  FORBIDDEN_PORTS.has(port) ||
  FORBIDDEN_PORTS.has(apiPort) ||
  port === apiPort
) {
  throw new Error(
    'Refusing to start the isolated smoke Vite server with non-isolated hosts/ports.',
  )
}

const apiTarget = `http://${apiHost}:${apiPort}`
const cacheDir = process.env.CARDS_SMOKE_VITE_CACHE
  ? path.resolve(process.env.CARDS_SMOKE_VITE_CACHE)
  : undefined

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
  ...(cacheDir ? { cacheDir } : {}),
  server: {
    host,
    port,
    strictPort: true,
    proxy: proxyFor(apiTarget),
  },
})

await server.listen()
console.log(
  `[isolated-web] Vite proxy listening on http://${host}:${port} -> ${apiTarget}`,
)

async function shutdown() {
  await server.close()
  process.exit(0)
}

process.on('SIGTERM', () => void shutdown())
process.on('SIGINT', () => void shutdown())
