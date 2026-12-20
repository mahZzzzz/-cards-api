/**
 * Manual Vue UI testing launcher (B2.6c-5b-1).
 *
 * Starts a disposable local environment for a human tester and keeps it running
 * until the operator explicitly stops it (Ctrl+C / SIGTERM):
 *
 * 1. Create a brand-new temporary directory outside the repository
 *    (`cards-manual-ui-*` in the OS temp directory).
 * 2. Verify the disposable SQLite path and safety configuration (shared
 *    `scripts/integration/isolated_env.py` guards).
 * 3. Seed synthetic users/cards/comments into that temporary SQLite file only.
 * 4. Start the real FastAPI app on a dedicated loopback port with `.env`
 *    loading disabled and DATABASE_URL explicitly overridden to the temporary
 *    SQLite URL.
 * 5. Start the Vue dev server (Vite) on a dedicated loopback port whose API
 *    proxy points only at that disposable FastAPI instance.
 * 6. Print the exact browser URL and synthetic credentials, then wait.
 * 7. On shutdown, stop both child processes, remove the temporary directory and
 *    verify the repository's own `cards.db` was never touched.
 *
 * It never loads the repository `.env`, never reads real credentials, never
 * touches the repository `cards.db`, never connects to PostgreSQL and never
 * calls real LLM/embedding/PDF/OCR or other external services. The manual
 * environment is only started when an operator runs this script.
 */
import { spawn } from 'node:child_process'
import { existsSync, statSync } from 'node:fs'
import { access, mkdtemp, rm } from 'node:fs/promises'
import { constants as fsConstants } from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const webRoot = path.resolve(scriptDir, '../..')
const repoRoot = path.resolve(webRoot, '..')
const integrationDir = path.join(webRoot, 'scripts', 'integration')

const host = '127.0.0.1'
const webPort = Number(process.env.CARDS_MANUAL_WEB_PORT || 5194)
const apiPort = Number(process.env.CARDS_MANUAL_API_PORT || 5195)
const TEMP_ROOT_PREFIX = 'cards-manual-ui-'
const DB_FILENAME = 'manual-cards.db'
const WEB_URL = `http://${host}:${webPort}`
const API_URL = `http://${host}:${apiPort}`

// Ports used by the application, mock-browser suite and automated smoke
// harnesses. The manual environment must never collide with them.
const FORBIDDEN_PORTS = new Set([
  8000, 4173, 5173, 5180, 5181, 5190, 5191, 5192, 5193,
])

// Matches the synthetic accounts created by scripts/integration/seed_isolated_db.py.
const SYNTHETIC_ACCOUNTS = [
  { username: 'smoke-admin', password: 'smoke-admin-pass-123', role: 'admin' },
  {
    username: 'smoke-member',
    password: 'smoke-member-pass-123',
    role: 'member',
  },
  { username: 'smoke-agent', password: 'smoke-agent-pass-123', role: 'agent' },
]

if (
  !Number.isInteger(apiPort) ||
  !Number.isInteger(webPort) ||
  FORBIDDEN_PORTS.has(apiPort) ||
  FORBIDDEN_PORTS.has(webPort) ||
  apiPort === webPort ||
  !(1024 <= apiPort && apiPort <= 65535) ||
  !(1024 <= webPort && webPort <= 65535)
) {
  throw new Error(
    'Manual environment ports must be dedicated, distinct and not ' +
      '8000/4173/5173/5180/5181/5190/5191/5192/5193.',
  )
}

function resolvedForCompare(target) {
  const resolved = path.resolve(target)
  return process.platform === 'win32' ? resolved.toLowerCase() : resolved
}

function isWithin(child, parent) {
  const childResolved = resolvedForCompare(child)
  const parentResolved = resolvedForCompare(parent)
  if (childResolved === parentResolved) {
    return true
  }
  const prefix = parentResolved.endsWith(path.sep)
    ? parentResolved
    : `${parentResolved}${path.sep}`
  return childResolved.startsWith(prefix)
}

async function findPython() {
  const candidates = [
    process.env.CARDS_SMOKE_PYTHON,
    path.join(repoRoot, '.venv', 'Scripts', 'python.exe'),
    path.join(repoRoot, '.venv', 'bin', 'python'),
  ].filter(Boolean)

  for (const candidate of candidates) {
    if (!candidate.includes(path.sep) && !candidate.includes('/')) {
      return candidate
    }
    try {
      await access(candidate, fsConstants.F_OK)
      return candidate
    } catch {
      // Try the next candidate.
    }
  }

  return process.platform === 'win32' ? 'python' : 'python3'
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

function checkPortAvailable(port) {
  return new Promise((resolve) => {
    const server = net.createServer()
    server.unref()
    server.once('error', () => resolve(false))
    server.listen({ host, port }, () => {
      server.close(() => resolve(true))
    })
  })
}

function waitForExit(child, timeoutMs) {
  if (!child || child.exitCode !== null) {
    return Promise.resolve(true)
  }

  return new Promise((resolve) => {
    let settled = false
    const finish = (exited) => {
      if (settled) {
        return
      }
      settled = true
      clearTimeout(timer)
      child.off('exit', onExit)
      resolve(exited)
    }
    const onExit = () => finish(true)
    const timer = setTimeout(() => finish(false), timeoutMs)
    child.on('exit', onExit)
  })
}

async function stopChild(child, label) {
  if (!child || child.exitCode !== null) {
    return
  }

  console.log(`[manual-ui] stopping ${label}...`)
  child.kill('SIGTERM')
  if (await waitForExit(child, 5_000)) {
    return
  }
  child.kill('SIGKILL')
  if (!(await waitForExit(child, 3_000))) {
    console.warn(`[manual-ui] ${label} did not exit cleanly`)
  }
}

function spawnChild(command, args, options) {
  const child = spawn(command, args, {
    ...options,
    stdio: 'inherit',
    windowsHide: true,
  })
  child.on('error', (error) => {
    console.error(`[manual-ui] failed to start ${options.label}:`, error.message)
  })
  return child
}

function runToCompletion(command, args, options) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      ...options,
      stdio: 'inherit',
      windowsHide: true,
    })
    child.on('error', reject)
    child.on('exit', (code, signal) => {
      if (signal) {
        reject(new Error(`${options.label} terminated by ${signal}`))
        return
      }
      resolve(code ?? 1)
    })
  })
}

async function waitForHttp(url, child, label, timeoutMs) {
  const deadline = Date.now() + timeoutMs
  let lastError = null

  while (Date.now() < deadline) {
    if (child.exitCode !== null) {
      throw new Error(
        `${label} exited before becoming ready (code ${child.exitCode})`,
      )
    }
    try {
      const response = await fetch(url)
      if (response.ok) {
        return response
      }
      lastError = new Error(`HTTP ${response.status}`)
    } catch (error) {
      lastError = error
    }
    await delay(150)
  }

  throw new Error(
    `${label} did not become ready at ${url}: ${lastError?.message ?? 'timeout'}`,
  )
}

const repositoryDbPath = path.join(repoRoot, 'cards.db')

function snapshotRepositoryDatabase() {
  try {
    const stats = statSync(repositoryDbPath)
    return { exists: true, size: stats.size, mtimeMs: stats.mtimeMs }
  } catch {
    return { exists: false, size: 0, mtimeMs: 0 }
  }
}

const repositoryDbBefore = snapshotRepositoryDatabase()

function repositoryDatabaseChanged() {
  const current = snapshotRepositoryDatabase()
  if (current.exists !== repositoryDbBefore.exists) {
    return true
  }
  if (!current.exists) {
    return false
  }
  return (
    current.size !== repositoryDbBefore.size ||
    current.mtimeMs !== repositoryDbBefore.mtimeMs
  )
}

function printBanner({ dbPath }) {
  const line = '='.repeat(72)
  console.log('')
  console.log(line)
  console.log('  Cards Board Vue UI — manual testing environment (B2.6c-5b-1)')
  console.log(line)
  console.log('')
  console.log(`  Open in a browser:   ${WEB_URL}`)
  console.log('')
  console.log('  Synthetic login accounts (disposable test data only):')
  for (const account of SYNTHETIC_ACCOUNTS) {
    console.log(
      `    ${account.role.padEnd(7)} ${account.username} / ${account.password}`,
    )
  }
  console.log('')
  console.log('  Services (all loopback only):')
  console.log(`    Vue dev server (browser URL): ${WEB_URL}`)
  console.log(`    Isolated FastAPI backend:     ${API_URL}`)
  console.log('')
  console.log('  Disposable test data (deleted on shutdown):')
  console.log(`    temporary directory: ${tempRoot}`)
  console.log(`    SQLite database:     ${dbPath}`)
  console.log('')
  console.log('  Notes:')
  console.log('    - The repository cards.db, .env and PostgreSQL are never used.')
  console.log('    - PRD Preview and Board Assistant need real PDF/OCR/LLM')
  console.log('      services and are intentionally unavailable here.')
  console.log('    - Data you create is synthetic and disappears on shutdown.')
  console.log('')
  console.log('  To stop: press Ctrl+C in this terminal and wait for')
  console.log('           "[manual-ui] shutdown complete".')
  console.log(line)
  console.log('')
}

let tempRoot = null
let apiChild = null
let viteChild = null
let cleanedUp = false
let shuttingDown = false

async function cleanup() {
  if (cleanedUp) {
    return
  }
  cleanedUp = true

  await stopChild(viteChild, 'Vue dev server')
  await stopChild(apiChild, 'isolated FastAPI')

  if (tempRoot) {
    try {
      await rm(tempRoot, {
        recursive: true,
        force: true,
        maxRetries: 10,
        retryDelay: 200,
      })
    } catch (error) {
      console.error(
        `[manual-ui] failed to remove temp directory ${tempRoot}:`,
        error.message,
      )
    }
    console.log(
      `[manual-ui] disposable temp directory removed: ${tempRoot} ` +
        `(exists=${existsSync(tempRoot)})`,
    )
  }

  if (repositoryDatabaseChanged()) {
    console.error(
      '[manual-ui] WARNING: the repository cards.db metadata changed during ' +
        'this session. Investigate before continuing; the manual environment ' +
        'is configured never to open that file.',
    )
  } else {
    console.log(
      '[manual-ui] repository cards.db unchanged (never opened by this run).',
    )
  }
}

async function shutdown(code, reason) {
  if (shuttingDown) {
    return
  }
  shuttingDown = true
  console.log(
    `[manual-ui] shutdown requested${reason ? ` (${reason})` : ''}; ` +
      'stopping services and removing disposable data...',
  )
  await cleanup()
  console.log('[manual-ui] shutdown complete.')
  process.exit(code)
}

for (const [signal, code] of [
  ['SIGINT', 0],
  ['SIGTERM', 0],
  ['SIGBREAK', 0],
]) {
  process.once(signal, () => {
    void shutdown(code, signal)
  })
}

// Alternative explicit stop for terminals where Ctrl+C is intercepted: type
// "stop" (or "quit") and press Enter. End-of-input alone never shuts down.
function attachStopCommand() {
  if (!process.stdin) {
    return
  }
  process.stdin.setEncoding('utf8')
  process.stdin.on('data', (chunk) => {
    for (const rawLine of String(chunk).split(/\r?\n/)) {
      const line = rawLine.trim().toLowerCase()
      if (line === 'stop' || line === 'quit') {
        void shutdown(0, 'stop command')
        return
      }
    }
  })
  process.stdin.on('error', () => {})
  process.stdin.resume()
}

async function main() {
  const osTempRoot = path.resolve(os.tmpdir())
  if (isWithin(osTempRoot, repoRoot)) {
    throw new Error(
      'Refusing to start: the OS temporary directory resolves inside the ' +
        'repository, so disposable data cannot be kept outside it.',
    )
  }

  for (const [label, port] of [
    ['Vue dev server', webPort],
    ['isolated FastAPI', apiPort],
  ]) {
    if (!(await checkPortAvailable(port))) {
      throw new Error(
        `Refusing to start: port ${port} (${label}) is already in use. ` +
          'Stop the other process or set CARDS_MANUAL_WEB_PORT / ' +
          'CARDS_MANUAL_API_PORT to other dedicated ports.',
      )
    }
  }

  tempRoot = await mkdtemp(path.join(osTempRoot, TEMP_ROOT_PREFIX))
  const dbPath = path.join(tempRoot, DB_FILENAME)
  const sqliteUrl = `sqlite:///${dbPath.replaceAll('\\', '/')}`

  if (
    !tempRoot.startsWith(osTempRoot + path.sep) ||
    !tempRoot.split(path.sep).at(-1)?.startsWith(TEMP_ROOT_PREFIX)
  ) {
    throw new Error('Temporary root failed isolation validation.')
  }
  if (isWithin(tempRoot, repoRoot) || isWithin(dbPath, repoRoot)) {
    throw new Error(
      'Refusing to start: disposable database path resolves inside the repository.',
    )
  }
  if (existsSync(dbPath)) {
    throw new Error('Refusing to start: disposable database already exists.')
  }
  if (resolvedForCompare(dbPath) === resolvedForCompare(repositoryDbPath)) {
    throw new Error('Refusing to start: database path is the repository cards.db.')
  }

  const python = await findPython()

  // Strip inherited VITE_* variables so the dev server configuration is exactly
  // the same-origin value set below.
  const baseEnv = { ...process.env }
  for (const key of Object.keys(baseEnv)) {
    if (key.startsWith('VITE_')) {
      delete baseEnv[key]
    }
  }

  const childEnv = {
    ...baseEnv,
    APP_ENV: 'test',
    DATABASE_URL: sqliteUrl,
    CARDS_SMOKE_DB_PATH: dbPath,
    CARDS_SMOKE_TEMP_ROOT: tempRoot,
    CARDS_SMOKE_TEMP_PREFIX: TEMP_ROOT_PREFIX,
    CARDS_SMOKE_DB_FILENAME: DB_FILENAME,
    CARDS_SMOKE_API_HOST: host,
    CARDS_SMOKE_API_PORT: String(apiPort),
    CARDS_SMOKE_WEB_HOST: host,
    CARDS_SMOKE_WEB_PORT: String(webPort),
    CARDS_SMOKE_VITE_CACHE: path.join(tempRoot, 'vite-cache'),
    // Synthetic placeholders; no real credentials are read or used.
    BOOTSTRAP_ADMIN_USERNAME: 'manual-bootstrap-unused',
    BOOTSTRAP_ADMIN_PASSWORD: 'synthetic-bootstrap-unused-123',
    VITE_CARDS_API_BASE_URL: '',
    // Keep any AI/OCR environment unable to reach external services.
    GROQ_API_KEY: '',
    OPENAI_API_KEY: '',
    GROQ_MODELS: '',
    TESSERACT_CMD: '',
    HF_HUB_OFFLINE: '1',
    TRANSFORMERS_OFFLINE: '1',
  }
  delete childEnv.DATABASE_ALLOW_POSTGRES_IN_TESTS
  delete childEnv.PYTEST_CURRENT_TEST

  console.log('[manual-ui] isolation preflight passed.')
  console.log(`[manual-ui] repository root (must remain untouched): ${repoRoot}`)
  console.log(`[manual-ui] disposable database path: ${dbPath}`)
  console.log(
    `[manual-ui] environment override: child DATABASE_URL=${sqliteUrl}`,
  )
  console.log(
    '[manual-ui] child APP_ENV=test; python-dotenv disabled before imports; ' +
      'repository .env is not loaded; PostgreSQL is not configured',
  )
  console.log(
    `[manual-ui] Vue dev server: ${WEB_URL}; isolated FastAPI: ${API_URL}; ` +
      'port 8000 is not used',
  )

  const seedScript = path.join(integrationDir, 'seed_isolated_db.py')
  const seedCode = await runToCompletion(python, [seedScript], {
    cwd: webRoot,
    env: childEnv,
    label: 'manual database seed',
  })
  if (seedCode !== 0) {
    throw new Error(`Manual database seed failed with exit code ${seedCode}.`)
  }
  if (!existsSync(dbPath)) {
    throw new Error('Seeding did not create the disposable SQLite database.')
  }

  const apiScript = path.join(integrationDir, 'serve_isolated_api.py')
  apiChild = spawnChild(python, [apiScript], {
    cwd: webRoot,
    env: childEnv,
    label: 'isolated FastAPI',
  })
  apiChild.on('exit', (code, signal) => {
    if (!shuttingDown) {
      void shutdown(
        1,
        `isolated FastAPI exited unexpectedly (code ${code}, signal ${signal})`,
      )
    }
  })

  const healthResponse = await waitForHttp(
    `${API_URL}/health`,
    apiChild,
    'isolated FastAPI',
    45_000,
  )
  const healthBody = await healthResponse.json()
  if (healthBody?.status !== 'ok') {
    throw new Error('Isolated FastAPI health check did not return status ok.')
  }

  const viteScript = path.join(integrationDir, 'vite-real-api-server.mjs')
  viteChild = spawnChild(process.execPath, [viteScript], {
    cwd: webRoot,
    env: childEnv,
    label: 'Vue dev server',
  })
  viteChild.on('exit', (code, signal) => {
    if (!shuttingDown) {
      void shutdown(
        1,
        `Vue dev server exited unexpectedly (code ${code}, signal ${signal})`,
      )
    }
  })

  const entryResponse = await waitForHttp(
    `${WEB_URL}/`,
    viteChild,
    'Vue dev server',
    45_000,
  )
  const entryHtml = await entryResponse.text()
  if (!entryHtml.includes('id="app"')) {
    throw new Error('Vue dev server did not serve the Vue application entry.')
  }

  // Confirm the same-origin API proxy used by the browser reaches the
  // disposable backend (never the real API on port 8000).
  const proxiedHealth = await fetch(`${WEB_URL}/health`)
  if (!proxiedHealth.ok) {
    throw new Error(
      `Vue dev server API proxy returned HTTP ${proxiedHealth.status}.`,
    )
  }
  const proxiedHealthBody = await proxiedHealth.json()
  if (proxiedHealthBody?.status !== 'ok') {
    throw new Error('Vue dev server API proxy did not reach the isolated API.')
  }

  console.log('[manual-ui] readiness checks passed (entry HTML + proxied /health).')

  printBanner({ dbPath })

  attachStopCommand()

  // Keep both services running until the operator stops this process.
  await new Promise(() => {})
}

main().catch(async (error) => {
  console.error(`[manual-ui] ${error.message}`)
  if (!shuttingDown) {
    shuttingDown = true
    await cleanup()
  }
  process.exit(1)
})
