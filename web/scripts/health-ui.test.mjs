import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { createPinia, setActivePinia } from 'pinia'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

const webRoot = fileURLToPath(new URL('..', import.meta.url))

let server
let getHealth
let createApiClient
let ApiHealthIndicator
let App
let useAuthStore
let healthLogic

before(async () => {
  server = await createServer({
    root: webRoot,
    configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
    appType: 'custom',
    logLevel: 'error',
    server: { middlewareMode: true, hmr: false },
  })

  ;({ getHealth } = await server.ssrLoadModule('/src/api/health.ts'))
  ;({ createApiClient } = await server.ssrLoadModule('/src/api/client.ts'))
  ;({ default: ApiHealthIndicator } = await server.ssrLoadModule(
    '/src/components/ApiHealthIndicator.vue',
  ))
  ;({ default: App } = await server.ssrLoadModule('/src/App.vue'))
  ;({ useAuthStore } = await server.ssrLoadModule('/src/stores/auth.ts'))
  healthLogic = await server.ssrLoadModule('/src/health/health.ts')
})

after(async () => {
  await server?.close()
})

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function memoryStorage() {
  const data = new Map()
  return {
    getItem(key) {
      return data.has(key) ? data.get(key) : null
    },
    setItem(key, value) {
      data.set(key, String(value))
    },
    removeItem(key) {
      data.delete(key)
    },
  }
}

function fakeClient(respond, extras = {}) {
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      return respond(String(url), init)
    },
    ...extras,
  })
  return { client, requests }
}

test('getHealth uses the typed GET /health contract without auth side effects', async () => {
  let unauthorizedCalls = 0
  const { client, requests } = fakeClient(
    () => jsonResponse({ status: 'ok' }),
    {
      getAccessToken: () => 'secret-session-token',
      onUnauthorized: () => {
        unauthorizedCalls += 1
      },
    },
  )

  const payload = await getHealth(client)

  assert.deepEqual(payload, { status: 'ok' })
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'http://cards.test/health')
  assert.equal(requests[0].init.method, 'GET')
  assert.equal(requests[0].init.headers.Authorization, undefined)
  assert.equal(unauthorizedCalls, 0)

  const unauthorized = fakeClient(
    () => jsonResponse({ detail: 'Traceback token=secret' }, 401),
    {
      getAccessToken: () => 'secret-session-token',
      onUnauthorized: () => {
        unauthorizedCalls += 1
      },
    },
  )

  await assert.rejects(
    () => getHealth(unauthorized.client),
    (error) => {
      assert.equal(error.status, 401)
      return true
    },
  )
  assert.equal(
    unauthorized.requests[0].init.headers.Authorization,
    undefined,
  )
  assert.equal(unauthorizedCalls, 0)
})

test('health messages preserve the legacy wording and indicator dots', () => {
  assert.equal(
    healthLogic.API_HEALTH_CHECKING_MESSAGE,
    'Checking API connection...',
  )
  assert.equal(healthLogic.API_HEALTH_ONLINE_MESSAGE, '● API Online')
  assert.equal(healthLogic.API_HEALTH_OFFLINE_MESSAGE, '● API Offline')
  assert.equal(healthLogic.apiHealthMessage('checking'), 'Checking API connection...')
  assert.equal(healthLogic.apiHealthMessage('online'), '● API Online')
  assert.equal(healthLogic.apiHealthMessage('offline'), '● API Offline')
  assert.equal(healthLogic.isHealthyResponse({ status: 'ok' }), true)
  assert.equal(healthLogic.isHealthyResponse({ status: 'degraded' }), false)
  assert.equal(healthLogic.isHealthyResponse(null), false)
  assert.equal(healthLogic.isHealthyResponse('ok'), false)
})

test('checkApiHealth maps ok responses online and every failure offline safely', async () => {
  const success = fakeClient(() => jsonResponse({ status: 'ok' }))
  assert.equal(await healthLogic.checkApiHealth(success.client), 'online')
  assert.equal(success.requests[0].url, 'http://cards.test/health')
  assert.equal(success.requests[0].init.headers.Authorization, undefined)

  for (const payload of [
    { status: 'degraded' },
    { status: '' },
    {},
    null,
    'ok',
  ]) {
    const unexpected = fakeClient(() => jsonResponse(payload))
    assert.equal(
      await healthLogic.checkApiHealth(unexpected.client),
      'offline',
    )
  }

  const serverFailure = fakeClient(() =>
    jsonResponse({ detail: 'Traceback token=secret' }, 500),
  )
  assert.equal(
    await healthLogic.checkApiHealth(serverFailure.client),
    'offline',
  )

  const networkFailure = fakeClient(() => {
    throw new TypeError('fetch failed: token=secret')
  })
  assert.equal(
    await healthLogic.checkApiHealth(networkFailure.client),
    'offline',
  )
})

test('App renders the health indicator in the authenticated header only', async () => {
  setActivePinia(createPinia())
  const auth = useAuthStore()
  const signedOutHtml = await renderToString(createSSRApp(App))

  assert.ok(signedOutHtml.includes('id="login-form"'))
  assert.ok(!signedOutHtml.includes('id="api-status"'))
  assert.ok(!signedOutHtml.includes('Checking API connection...'))

  auth.setSession(
    {
      token: 'member-token',
      username: 'member',
      role: 'member',
      id: 2,
    },
    memoryStorage(),
  )

  const indicatorHtml = await renderToString(
    createSSRApp(ApiHealthIndicator),
  )
  assert.match(indicatorHtml, /<p[^>]*id="api-status"/)
  assert.match(indicatorHtml, /<p[^>]*role="status"/)
  assert.match(indicatorHtml, /<p[^>]*aria-live="polite"/)
  assert.ok(indicatorHtml.includes('Checking API connection...'))
  assert.ok(!indicatorHtml.includes('API Online'))
  assert.ok(!indicatorHtml.includes('API Offline'))

  const signedInHtml = await renderToString(createSSRApp(App))
  assert.ok(signedInHtml.includes('id="api-status"'))
  assert.ok(signedInHtml.includes('Checking API connection...'))
  assert.ok(signedInHtml.includes('Signed in as member (member)'))
})
