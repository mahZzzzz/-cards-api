/**
 * Disposable production-like static host + reverse proxy for the Vue build.
 *
 * It emulates the request routing, caching and static security headers of
 * `web/deploy/nginx.cards-vue.conf.example` on a dedicated loopback HTTP port
 * and proxies the exact FastAPI routes to the isolated smoke API only.
 *
 * Deliberate differences from real nginx/TLS (also recorded in web/README.md):
 * - Plain loopback HTTP, no nginx binary, no TLS handshake/certificates and no
 *   80 -> 443 redirect. The 443 server block's HSTS header and
 *   X-Forwarded-Proto=https are emulated.
 * - `client_max_body_size 12m` and upstream keepalive are not reproduced.
 * - Error bodies/content negotiation and exact nginx path normalization are
 *   simplified; routing decisions, status codes, cache headers and security
 *   headers follow the reference template.
 */
import { existsSync } from 'node:fs'
import { readFile, stat } from 'node:fs/promises'
import { createServer, request as httpRequest } from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const webRoot = fileURLToPath(new URL('../..', import.meta.url))

const host = process.env.CARDS_SMOKE_WEB_HOST || '127.0.0.1'
const port = Number(process.env.CARDS_SMOKE_WEB_PORT || 5192)
const apiHost = process.env.CARDS_SMOKE_API_HOST || '127.0.0.1'
const apiPort = Number(process.env.CARDS_SMOKE_API_PORT || 5193)
const distDir = path.resolve(
  process.env.CARDS_SMOKE_DIST_DIR || path.join(webRoot, 'dist'),
)

const FORBIDDEN_PORTS = new Set([8000, 5173, 5180, 5181, 5190, 5191])

if (
  host !== '127.0.0.1' ||
  apiHost !== '127.0.0.1' ||
  FORBIDDEN_PORTS.has(port) ||
  FORBIDDEN_PORTS.has(apiPort) ||
  port === apiPort ||
  !(1024 <= port && port <= 65535) ||
  !(1024 <= apiPort && apiPort <= 65535)
) {
  throw new Error(
    'Refusing to start the disposable production host with non-isolated hosts/ports.',
  )
}

const indexPath = path.join(distDir, 'index.html')
if (!existsSync(indexPath)) {
  throw new Error(
    `Production build entry not found at ${indexPath}; run the build first.`,
  )
}

// Copied verbatim from the reference nginx template's static locations.
const STATIC_CSP =
  "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"
const HSTS = 'max-age=31536000'
const STATIC_SECURITY_HEADERS = {
  'Strict-Transport-Security': HSTS,
  'X-Content-Type-Options': 'nosniff',
  'X-Frame-Options': 'DENY',
  'Referrer-Policy': 'no-referrer',
  'Content-Security-Policy': STATIC_CSP,
}
const ASSET_CACHE = 'public, max-age=31536000, immutable'
const ENTRY_CACHE = 'no-cache'

const API_ROUTE = /^\/(?:auth|cards|prd|assistant)(?:\/|$)/
const HEALTH_ROUTE = '/health'

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
  '.png': 'image/png',
  '.jpg': 'image/jpeg',
  '.jpeg': 'image/jpeg',
  '.gif': 'image/gif',
  '.webp': 'image/webp',
  '.woff': 'font/woff',
  '.woff2': 'font/woff2',
  '.txt': 'text/plain; charset=utf-8',
}

function normalizedForCompare(target) {
  const resolved = path.resolve(target)
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

function isWithin(child, parent) {
  const childText = normalizedForCompare(child)
  const parentText = normalizedForCompare(parent)
  if (childText === parentText) {
    return true
  }
  const prefix = parentText.endsWith(path.sep)
    ? parentText
    : `${parentText}${path.sep}`
  return childText.startsWith(prefix)
}

function applyStaticHeaders(res, cacheControl) {
  for (const [name, value] of Object.entries(STATIC_SECURITY_HEADERS)) {
    res.setHeader(name, value)
  }
  res.setHeader('Cache-Control', cacheControl)
}

function sendStatic(status, contentType, body, cacheControl, req, res) {
  applyStaticHeaders(res, cacheControl)
  const buffer = Buffer.isBuffer(body) ? body : Buffer.from(body, 'utf8')
  res.setHeader('Content-Type', contentType)
  res.setHeader('Content-Length', String(buffer.length))
  res.writeHead(status)
  if (req.method === 'HEAD') {
    res.end()
    return
  }
  res.end(buffer)
}

async function resolveRegularFile(candidate) {
  if (!isWithin(candidate, distDir)) {
    return null
  }
  try {
    const info = await stat(candidate)
    return info.isFile() ? candidate : null
  } catch {
    return null
  }
}

async function serveFile(req, res, filePath, cacheControl) {
  let content
  try {
    content = await readFile(filePath)
  } catch {
    sendStatic(
      404,
      'text/plain; charset=utf-8',
      'Not Found',
      cacheControl,
      req,
      res,
    )
    return
  }
  const contentType =
    MIME_TYPES[path.extname(filePath).toLowerCase()] ||
    'application/octet-stream'
  sendStatic(200, contentType, content, cacheControl, req, res)
}

function proxyToApi(req, res, rawUrl) {
  const incomingHost = (req.headers.host || `${host}:${port}`).split(':')[0]
  const headers = { ...req.headers }
  // Mirrors the reference nginx proxy_set_header directives. The template
  // listens on 443, so X-Forwarded-Proto is https even though this disposable
  // host itself speaks plain loopback HTTP.
  headers.host = incomingHost
  headers['x-real-ip'] = '127.0.0.1'
  headers['x-forwarded-for'] = req.headers['x-forwarded-for']
    ? `${req.headers['x-forwarded-for']}, 127.0.0.1`
    : '127.0.0.1'
  headers['x-forwarded-proto'] = 'https'
  headers.connection = 'close'

  const upstream = httpRequest(
    {
      host: apiHost,
      port: apiPort,
      method: req.method,
      path: rawUrl,
      headers,
    },
    (upstreamResponse) => {
      const responseHeaders = { ...upstreamResponse.headers }
      // Server-level add_header in the reference template applies to proxied
      // responses too; the static CSP/cache headers do not.
      if (!responseHeaders['strict-transport-security']) {
        responseHeaders['strict-transport-security'] = HSTS
      }
      res.writeHead(upstreamResponse.statusCode || 502, responseHeaders)
      upstreamResponse.pipe(res)
    },
  )

  upstream.on('error', () => {
    if (!res.headersSent) {
      res.writeHead(502, {
        'Content-Type': 'text/plain; charset=utf-8',
        'Strict-Transport-Security': HSTS,
      })
      res.end('Bad Gateway')
    } else {
      res.destroy()
    }
  })
  req.pipe(upstream)
}

const server = createServer(async (req, res) => {
  const rawUrl = req.url || '/'
  const rawPath = rawUrl.split('?')[0]
  let pathname
  try {
    pathname = decodeURIComponent(rawPath)
  } catch {
    sendStatic(
      400,
      'text/plain; charset=utf-8',
      'Bad Request',
      ENTRY_CACHE,
      req,
      res,
    )
    return
  }

  if (pathname === HEALTH_ROUTE || API_ROUTE.test(pathname)) {
    proxyToApi(req, res, rawUrl)
    return
  }

  if (req.method !== 'GET' && req.method !== 'HEAD') {
    sendStatic(
      405,
      'text/plain; charset=utf-8',
      'Method Not Allowed',
      ENTRY_CACHE,
      req,
      res,
    )
    return
  }

  if (pathname.startsWith('/assets/')) {
    if (pathname.includes('\0')) {
      sendStatic(
        404,
        'text/plain; charset=utf-8',
        'Not Found',
        ASSET_CACHE,
        req,
        res,
      )
      return
    }
    const candidate = path.resolve(distDir, `.${pathname}`)
    const filePath = await resolveRegularFile(candidate)
    if (!filePath) {
      sendStatic(
        404,
        'text/plain; charset=utf-8',
        'Not Found',
        ASSET_CACHE,
        req,
        res,
      )
      return
    }
    await serveFile(req, res, filePath, ASSET_CACHE)
    return
  }

  // location / { try_files $uri /index.html; }
  if (pathname !== '/' && !pathname.includes('\0')) {
    const candidate = path.resolve(distDir, `.${pathname}`)
    const filePath = await resolveRegularFile(candidate)
    if (filePath) {
      await serveFile(req, res, filePath, ENTRY_CACHE)
      return
    }
  }
  await serveFile(req, res, indexPath, ENTRY_CACHE)
})

server.listen(port, host, () => {
  console.log(
    `[isolated-production-host] serving ${distDir} at http://${host}:${port} ` +
      `-> isolated FastAPI http://${apiHost}:${apiPort} ` +
      '(reference nginx routing/headers emulated; plain loopback HTTP, no TLS)',
  )
})

async function shutdown() {
  console.log('[isolated-production-host] shutting down...')
  server.close(() => process.exit(0))
  server.closeAllConnections?.()
  setTimeout(() => process.exit(0), 2_000).unref()
}

process.on('SIGTERM', () => void shutdown())
process.on('SIGINT', () => void shutdown())
