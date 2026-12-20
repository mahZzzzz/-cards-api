/**
 * Orchestrates the isolated production-build reverse-proxy/security smoke suite.
 *
 * Reuses the B2.6c-3a isolation model:
 * 1. Create a brand-new temporary directory outside the repository.
 * 2. Verify the disposable SQLite path and safety configuration.
 * 3. Build the Vue production bundle with VITE_CARDS_API_BASE_URL=/ (same-origin).
 * 4. Seed synthetic users/cards into the temporary SQLite file only.
 * 5. Start the real FastAPI app on a dedicated loopback port with .env loading
 *    disabled and DATABASE_URL explicitly overridden to the temporary SQLite URL.
 * 6. Serve web/dist through a disposable reverse proxy that emulates the
 *    reference nginx routing, caching and static security headers.
 * 7. Run the Playwright production-build spec and always stop both servers and
 *    remove the temporary directory/database.
 */
import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import {
  access,
  mkdtemp,
  readdir,
  readFile,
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
const apiPort = Number(
  process.env.CARDS_PROD_SMOKE_API_PORT ||
    process.env.CARDS_SMOKE_API_PORT ||
    5193,
)
const webPort = Number(
  process.env.CARDS_PROD_SMOKE_WEB_PORT ||
    process.env.CARDS_SMOKE_WEB_PORT ||
    5192,
)
const FORBIDDEN_PORTS = new Set([8000, 5173, 5180, 5181, 5190, 5191])

if (
  !Number.isInteger(apiPort) ||
  !Number.isInteger(webPort) ||
  FORBIDDEN_PORTS.has(apiPort) ||
  FORBIDDEN_PORTS.has(webPort) ||
  apiPort === webPort
) {
  throw new Error(
    'Production smoke ports must be dedicated, distinct and not 8000/5173/5180/5181/5190/5191.',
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

  console.log(`[production-build-smoke] stopping ${label}...`)
  child.kill('SIGTERM')
  if (await waitForExit(child, 5_000)) {
    return
  }
  child.kill('SIGKILL')
  if (!(await waitForExit(child, 3_000))) {
    console.warn(
      `[production-build-smoke] ${label} did not exit cleanly`,
    )
  }
}

function spawnChild(command, args, options) {
  const child = spawn(command, args, {
    ...options,
    stdio: 'inherit',
    windowsHide: true,
  })
  child.on('error', (error) => {
    console.error(
      `[production-build-smoke] failed to start ${options.label}:`,
      error.message,
    )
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

async function runNpmScript(scriptName, options) {
  const npmCli = process.env.npm_execpath
  if (npmCli && existsSync(npmCli)) {
    return runToCompletion(process.execPath, [npmCli, 'run', scriptName], options)
  }
  if (process.platform === 'win32') {
    return runToCompletion(
      process.env.ComSpec || 'cmd.exe',
      ['/d', '/s', '/c', `npm run ${scriptName}`],
      options,
    )
  }
  return runToCompletion('npm', ['run', scriptName], options)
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

async function verifyProductionBundle(distDir) {
  const indexPath = path.join(distDir, 'index.html')
  const html = await readFile(indexPath, 'utf8')
  if (!html.includes('/assets/')) {
    throw new Error('Production index.html does not reference /assets/.')
  }
  if (/@vite\/client|\/src\/main/.test(html)) {
    throw new Error('Production index.html contains Vite dev references.')
  }
  const assetDir = path.join(distDir, 'assets')
  const assetNames = await readdir(assetDir)
  const jsAssets = assetNames.filter((name) => name.endsWith('.js'))
  const cssAssets = assetNames.filter((name) => name.endsWith('.css'))
  if (jsAssets.length === 0 || cssAssets.length === 0) {
    throw new Error(
      'Production build is missing hashed JS/CSS assets under dist/assets.',
    )
  }
  const forbiddenOrigin = /(?:localhost|127\.0\.0\.1):8000\b/
  for (const name of assetNames) {
    if (!/\.(?:js|css)$/.test(name)) {
      continue
    }
    const content = await readFile(path.join(assetDir, name), 'utf8')
    if (forbiddenOrigin.test(content)) {
      throw new Error(
        `Production asset ${name} contains a localhost:8000 API literal.`,
      )
    }
  }
  console.log(
    `[production-build-smoke] verified production bundle assets: ${assetNames.join(', ')}`,
  )
}

let tempRoot = null
let apiChild = null
let proxyChild = null
let cleanedUp = false

async function cleanup() {
  if (cleanedUp) {
    return
  }
  cleanedUp = true

  await stopChild(proxyChild, 'disposable production proxy')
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
        `[production-build-smoke] failed to remove temp directory ${tempRoot}:`,
        error.message,
      )
    }
    console.log(
      `[production-build-smoke] teardown removed disposable temp directory: ${tempRoot} ` +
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

  // Strip inherited VITE_* variables so the production API-base configuration
  // is exactly the same-origin value set below.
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
    CARDS_SMOKE_API_HOST: host,
    CARDS_SMOKE_API_PORT: String(apiPort),
    CARDS_SMOKE_WEB_HOST: host,
    CARDS_SMOKE_WEB_PORT: String(webPort),
    CARDS_SMOKE_DIST_DIR: path.join(webRoot, 'dist'),
    CARDS_SMOKE_ARTIFACT_DIR: path.join(
      tempRoot,
      'playwright-production-artifacts',
    ),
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

  console.log('[production-build-smoke] Isolation preflight passed.')
  console.log(
    `[production-build-smoke] repository root (must remain untouched): ${repoRoot}`,
  )
  console.log(`[production-build-smoke] disposable database path: ${dbPath}`)
  console.log(
    `[production-build-smoke] environment override mechanism: child DATABASE_URL=${sqliteUrl}`,
  )
  console.log(
    '[production-build-smoke] child APP_ENV=test; python-dotenv disabled before imports; ' +
      'existing .env is not loaded; PostgreSQL is not configured',
  )
  console.log(
    `[production-build-smoke] isolated FastAPI port: ${apiPort}; disposable production host port: ${webPort}; ` +
      'port 8000 is not used; no nginx/TLS process is started',
  )

  console.log(
    '[production-build-smoke] building Vue production bundle with VITE_CARDS_API_BASE_URL=/ (same-origin)...',
  )
  const buildCode = await runNpmScript('build', {
    cwd: webRoot,
    env: { ...childEnv, VITE_CARDS_API_BASE_URL: '/' },
    label: 'Vue production build',
  })
  if (buildCode !== 0) {
    throw new Error(`Vue production build failed with exit code ${buildCode}.`)
  }
  await verifyProductionBundle(path.join(webRoot, 'dist'))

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

  const proxyScript = path.join(scriptDir, 'production-reverse-proxy.mjs')
  proxyChild = spawnChild(process.execPath, [proxyScript], {
    cwd: webRoot,
    env: childEnv,
    label: 'disposable production proxy',
  })
  const entryResponse = await waitForHttp(
    `http://${host}:${webPort}/`,
    proxyChild,
    'disposable production proxy',
    30_000,
  )
  if (!entryResponse.headers.get('content-type')?.includes('text/html')) {
    throw new Error(
      'Disposable production proxy did not serve HTML at the origin root.',
    )
  }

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
    [
      playwrightCli,
      'test',
      '--config',
      'playwright.production-build.config.ts',
    ],
    {
      cwd: webRoot,
      env: {
        ...childEnv,
        CARDS_SMOKE_WEB_URL: `http://${host}:${webPort}`,
        CARDS_SMOKE_API_URL: `http://${host}:${apiPort}`,
      },
      label: 'Playwright production-build smoke suite',
    },
  )
  exitCode = playwrightCode
} catch (error) {
  console.error(`[production-build-smoke] ${error.message}`)
  exitCode = 1
} finally {
  await cleanup()
}

process.exit(exitCode)
