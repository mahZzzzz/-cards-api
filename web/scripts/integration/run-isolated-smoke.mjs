/**
 * Orchestrates the isolated real-FastAPI integration smoke suite.
 *
 * Flow:
 * 1. Create a brand-new temporary directory outside the repository.
 * 2. Verify the disposable SQLite path and safety configuration.
 * 3. Seed synthetic users/cards into that temporary SQLite file only.
 * 4. Start the real FastAPI app on a dedicated loopback port with .env loading
 *    disabled and DATABASE_URL explicitly overridden to the temporary SQLite URL.
 * 5. Start an isolated Vite dev server whose proxy points only at that API.
 * 6. Run the Playwright smoke spec and always stop both servers and remove the
 *    temporary directory/database.
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import {
  access,
  mkdtemp,
  rm,
} from 'node:fs/promises'
import { constants as fsConstants } from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const scriptDir = path.dirname(fileURLToPath(import.meta.url))
const webRoot = path.resolve(scriptDir, '../..')
const repoRoot = path.resolve(webRoot, '..')

const host = '127.0.0.1'
const apiPort = Number(process.env.CARDS_SMOKE_API_PORT || 5191)
const webPort = Number(process.env.CARDS_SMOKE_WEB_PORT || 5190)
const FORBIDDEN_PORTS = new Set([8000, 5173, 5180, 5181])

if (
  !Number.isInteger(apiPort) ||
  !Number.isInteger(webPort) ||
  FORBIDDEN_PORTS.has(apiPort) ||
  FORBIDDEN_PORTS.has(webPort) ||
  apiPort === webPort
) {
  throw new Error(
    'Smoke ports must be dedicated, distinct and not 8000/5173/5180/5181.',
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

  console.log(`[isolated-smoke] stopping ${label}...`)
  child.kill('SIGTERM')
  if (await waitForExit(child, 5_000)) {
    return
  }
  child.kill('SIGKILL')
  if (!(await waitForExit(child, 3_000))) {
    console.warn(`[isolated-smoke] ${label} did not exit cleanly`)
  }
}

function spawnChild(command, args, options) {
  const child = spawn(command, args, {
    ...options,
    stdio: 'inherit',
    windowsHide: true,
  })
  child.on('error', (error) => {
    console.error(`[isolated-smoke] failed to start ${options.label}:`, error.message)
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
      throw new Error(`${label} exited before becoming ready (code ${child.exitCode})`)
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

let tempRoot = null
let apiChild = null
let viteChild = null
let cleanedUp = false

async function cleanup() {
  if (cleanedUp) {
    return
  }
  cleanedUp = true

  await stopChild(viteChild, 'Vite proxy')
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
        `[isolated-smoke] failed to remove temp directory ${tempRoot}:`,
        error.message,
      )
    }
    console.log(
      `[isolated-smoke] teardown removed disposable temp directory: ${tempRoot} ` +
        `(exists=${existsSync(tempRoot)})`,
    )
  }
}

process.once('SIGINT', async () => {
  await cleanup()
  process.exit(130)
})
process.once('SIGTERM', async () => {
  await cleanup()
  process.exit(143)
})

let exitCode = 1
try {
  const osTempRoot = path.resolve(os.tmpdir())
  tempRoot = await mkdtemp(path.join(osTempRoot, 'cards-real-api-smoke-'))
  const dbPath = path.join(tempRoot, 'smoke-cards.db')
  const sqlitePathForUrl = dbPath.replaceAll('\\', '/')
  const sqliteUrl = `sqlite:///${sqlitePathForUrl}`

  if (
    !tempRoot.startsWith(osTempRoot + path.sep) ||
    !tempRoot.split(path.sep).at(-1)?.startsWith('cards-real-api-smoke-')
  ) {
    throw new Error('Temporary root failed isolation validation.')
  }
  if (isWithin(tempRoot, repoRoot) || isWithin(dbPath, repoRoot)) {
    throw new Error(
      'Refusing to run: temporary database path resolves inside the repository.',
    )
  }
  if (existsSync(dbPath)) {
    throw new Error('Refusing to run: disposable database path already exists.')
  }

  const python = await findPython()

  const childEnv = {
    ...process.env,
    APP_ENV: 'test',
    DATABASE_URL: sqliteUrl,
    CARDS_SMOKE_DB_PATH: dbPath,
    CARDS_SMOKE_TEMP_ROOT: tempRoot,
    CARDS_SMOKE_API_HOST: host,
    CARDS_SMOKE_API_PORT: String(apiPort),
    CARDS_SMOKE_WEB_HOST: host,
    CARDS_SMOKE_WEB_PORT: String(webPort),
    CARDS_SMOKE_VITE_CACHE: path.join(tempRoot, 'vite-cache'),
    CARDS_SMOKE_ARTIFACT_DIR: path.join(tempRoot, 'playwright-artifacts'),
    // Synthetic placeholders; no real credentials are read or used.
    BOOTSTRAP_ADMIN_USERNAME: 'smoke-bootstrap-unused',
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

  console.log('[isolated-smoke] Isolation preflight passed.')
  console.log(`[isolated-smoke] repository root (must remain untouched): ${repoRoot}`)
  console.log(`[isolated-smoke] disposable database path: ${dbPath}`)
  console.log(
    `[isolated-smoke] environment override mechanism: child DATABASE_URL=${sqliteUrl}`,
  )
  console.log(
    '[isolated-smoke] child APP_ENV=test; python-dotenv disabled before imports; ' +
      'existing .env is not loaded; PostgreSQL is not configured',
  )
  console.log(
    `[isolated-smoke] real API port: ${apiPort}; isolated Vite proxy port: ${webPort}; ` +
      'port 8000 is not used',
  )

  const seedScript = path.join(scriptDir, 'seed_isolated_db.py')
  const seedCode = await runToCompletion(python, [seedScript], {
    cwd: webRoot,
    env: childEnv,
    label: 'isolated database seed',
  })
  if (seedCode !== 0) {
    throw new Error(`Isolated database seed failed with exit code ${seedCode}.`)
  }

  const apiScript = path.join(scriptDir, 'serve_isolated_api.py')
  apiChild = spawnChild(python, [apiScript], {
    cwd: webRoot,
    env: childEnv,
    label: 'isolated FastAPI',
  })
  const healthResponse = await waitForHttp(
    `http://${host}:${apiPort}/health`,
    apiChild,
    'isolated FastAPI',
    45_000,
  )
  const healthBody = await healthResponse.json()
  if (healthBody?.status !== 'ok') {
    throw new Error('Isolated FastAPI health check did not return status ok.')
  }

  const viteScript = path.join(scriptDir, 'vite-real-api-server.mjs')
  viteChild = spawnChild(process.execPath, [viteScript], {
    cwd: webRoot,
    env: childEnv,
    label: 'isolated Vite proxy',
  })
  await waitForHttp(
    `http://${host}:${webPort}/`,
    viteChild,
    'isolated Vite proxy',
    30_000,
  )

  const playwrightCli = path.join(
    webRoot,
    'node_modules',
    '@playwright',
    'test',
    'cli.js',
  )
  if (!existsSync(playwrightCli)) {
    throw new Error(
      `Playwright CLI not found at ${playwrightCli}; run npm ci in web/.`,
    )
  }

  const playwrightCode = await runToCompletion(
    process.execPath,
    [playwrightCli, 'test', '--config', 'playwright.integration.config.ts'],
    {
      cwd: webRoot,
      env: {
        ...childEnv,
        CARDS_SMOKE_WEB_URL: `http://${host}:${webPort}`,
        CARDS_SMOKE_API_URL: `http://${host}:${apiPort}`,
      },
      label: 'Playwright isolated smoke suite',
    },
  )
  exitCode = playwrightCode
} catch (error) {
  console.error(`[isolated-smoke] ${error.message}`)
  exitCode = 1
} finally {
  await cleanup()
}

process.exit(exitCode)
