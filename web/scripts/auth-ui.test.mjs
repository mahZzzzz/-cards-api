import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { createPinia, setActivePinia } from 'pinia'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

const webRoot = fileURLToPath(new URL('..', import.meta.url))

let server
let useAuthStore
let useCardsStore
let usePrdPreviewStore
let useAssistantStore
let createAppApiClient
let createApiClient
let listCards
let createCard
let previewPrd
let chatWithAssistant
let CardsBoard
let App
let sessionLogic

before(async () => {
  server = await createServer({
    root: webRoot,
    configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
    appType: 'custom',
    logLevel: 'error',
    server: { middlewareMode: true, hmr: false },
  })

  ;({ useAuthStore } = await server.ssrLoadModule('/src/stores/auth.ts'))
  ;({ useCardsStore } = await server.ssrLoadModule('/src/stores/cards.ts'))
  ;({ usePrdPreviewStore } = await server.ssrLoadModule(
    '/src/stores/prd.ts',
  ))
  ;({ useAssistantStore } = await server.ssrLoadModule(
    '/src/stores/assistant.ts',
  ))
  ;({ createAppApiClient } = await server.ssrLoadModule(
    '/src/api/instance.ts',
  ))
  ;({ createApiClient } = await server.ssrLoadModule('/src/api/client.ts'))
  ;({ listCards, createCard } = await server.ssrLoadModule(
    '/src/api/cards.ts',
  ))
  ;({ previewPrd } = await server.ssrLoadModule('/src/api/prd.ts'))
  ;({ chatWithAssistant } = await server.ssrLoadModule(
    '/src/api/assistant.ts',
  ))
  ;({ default: CardsBoard } = await server.ssrLoadModule(
    '/src/components/CardsBoard.vue',
  ))
  ;({ default: App } = await server.ssrLoadModule('/src/App.vue'))
  sessionLogic = await server.ssrLoadModule('/src/auth/session.ts')
})

after(async () => {
  await server?.close()
})

function memoryStorage() {
  const data = new Map()
  return {
    data,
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

function installGlobalSessionStorage(storage) {
  const original = Object.getOwnPropertyDescriptor(
    globalThis,
    'sessionStorage',
  )
  Object.defineProperty(globalThis, 'sessionStorage', {
    value: storage,
    configurable: true,
    writable: true,
  })
  return () => {
    if (original) {
      Object.defineProperty(globalThis, 'sessionStorage', original)
    } else {
      delete globalThis.sessionStorage
    }
  }
}

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

function deferred() {
  let resolve
  let reject
  const promise = new Promise((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

function useFreshAuth() {
  setActivePinia(createPinia())
  return useAuthStore()
}

function card(id, status, title) {
  return {
    id,
    status,
    title,
    description: '',
    assignee: null,
    assignee_id: null,
  }
}

test('auth store restores the legacy session shape and exposes identity/role', () => {
  const storage = memoryStorage()
  const raw = JSON.stringify({
    token: 'legacy-token',
    username: 'alice',
    role: 'member',
    ignored: true,
  })
  storage.setItem(sessionLogic.SESSION_STORAGE_KEY, raw)
  const auth = useFreshAuth()

  const restored = auth.restoreSession(storage)

  assert.deepEqual(restored, {
    token: 'legacy-token',
    username: 'alice',
    role: 'member',
  })
  assert.equal(auth.restored, true)
  assert.equal(auth.isAuthenticated, true)
  assert.equal(auth.token, 'legacy-token')
  assert.equal(auth.currentUsername, 'alice')
  assert.equal(auth.currentRole, 'member')
  assert.equal(auth.currentUserId, null)
  assert.equal(auth.hasVerifiedIdentity, false)
  assert.equal(auth.identityLabel, 'alice (member)')
  // Restoration is read-only, matching legacy readSession behavior.
  assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), raw)

  storage.setItem(sessionLogic.SESSION_STORAGE_KEY, '{broken')
  const second = useFreshAuth()
  assert.equal(second.restoreSession(storage), null)
  assert.equal(second.isAuthenticated, false)
  assert.equal(second.token, null)
})

test('setSession writes the per-tab key and clearSession removes it', () => {
  const storage = memoryStorage()
  let localStorageReads = 0
  const originalLocal = Object.getOwnPropertyDescriptor(
    globalThis,
    'localStorage',
  )

  Object.defineProperty(globalThis, 'localStorage', {
    get() {
      localStorageReads += 1
      return memoryStorage()
    },
    configurable: true,
  })

  try {
    const auth = useFreshAuth()
    const session = {
      token: 'tab-token',
      username: 'bob',
      role: 'agent',
      id: 5,
    }

    assert.deepEqual(auth.setSession(session, storage), session)
    assert.deepEqual(
      JSON.parse(storage.getItem(sessionLogic.SESSION_STORAGE_KEY)),
      { token: 'tab-token', username: 'bob', role: 'agent', id: 5 },
    )
    assert.deepEqual([...storage.data.keys()], [
      sessionLogic.SESSION_STORAGE_KEY,
    ])
    assert.equal(auth.currentUserId, 5)
    assert.equal(auth.currentRole, 'agent')
    assert.equal(auth.hasVerifiedIdentity, true)
    assert.equal(localStorageReads, 0)

    auth.clearSession(storage)
    assert.equal(auth.session, null)
    assert.equal(storage.data.size, 0)
    assert.equal(localStorageReads, 0)
  } finally {
    if (originalLocal) {
      Object.defineProperty(globalThis, 'localStorage', originalLocal)
    } else {
      delete globalThis.localStorage
    }
  }
})

test('hydrateIdentity merges /auth/me into a legacy session without replacing its token', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.restoreSession(storage)
  assert.deepEqual(
    auth.setSession(
      { token: 'legacy-token', username: 'stale', role: 'member' },
      storage,
    ),
    { token: 'legacy-token', username: 'stale', role: 'member' },
  )

  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      return jsonResponse({ id: 11, username: 'server-name', role: 'admin' })
    },
  })

  const hydrated = await auth.hydrateIdentity(client, storage)

  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'http://cards.test/auth/me')
  assert.deepEqual(hydrated, {
    token: 'legacy-token',
    username: 'server-name',
    role: 'admin',
    id: 11,
  })
  assert.equal(auth.token, 'legacy-token')
  assert.equal(auth.currentUserId, 11)
  assert.equal(auth.currentRole, 'admin')
  assert.deepEqual(
    JSON.parse(storage.getItem(sessionLogic.SESSION_STORAGE_KEY)),
    hydrated,
  )

  // A session that already has a verified id makes no /auth/me request.
  const noRequest = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      throw new Error('unexpected request')
    },
  })
  assert.deepEqual(
    await auth.hydrateIdentity(noRequest, storage),
    hydrated,
  )
})

test('shared app client attaches the auth store bearer token to every typed slice', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'shared-token', username: 'alice', role: 'member', id: 7 },
    storage,
  )

  const requests = []
  const client = createAppApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, method, init })
      if (target.endsWith('/auth/me')) {
        return jsonResponse({ id: 7, username: 'alice', role: 'member' })
      }
      if (target.includes('/prd/preview')) {
        return jsonResponse({ cards: [], ambiguities: [] })
      }
      if (target.endsWith('/assistant/chat')) {
        return jsonResponse({ reply: 'ok', proposal: null })
      }
      if (target.endsWith('/cards') && method === 'POST') {
        return jsonResponse(card(1, 'spec', 'Created'), 201)
      }
      return jsonResponse([])
    },
  })

  await listCards(client)
  await createCard(client, { title: 'Created', description: '' })
  await previewPrd(
    client,
    new File(['%PDF-1.4'], 'spec.pdf', { type: 'application/pdf' }),
    { use_ocr: false },
  )
  await chatWithAssistant(client, { message: 'hello' })

  assert.equal(requests.length, 4)
  assert.ok(
    requests.every(
      (request) =>
        request.init.headers.Authorization === 'Bearer shared-token',
    ),
  )

  auth.clearSession(storage)
  await listCards(client)
  assert.equal(requests[4].init.headers.Authorization, undefined)
})

test('centralized 401 clears the expired session and exposes the legacy message', async () => {
  const storage = memoryStorage()
  const restoreStorage = installGlobalSessionStorage(storage)

  try {
    const auth = useFreshAuth()
    auth.setSession(
      { token: 'expired-token', username: 'alice', role: 'member', id: 7 },
      storage,
    )
    const client = createAppApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: async () =>
        jsonResponse({ detail: 'Invalid or expired token' }, 401),
    })

    await assert.rejects(
      () => listCards(client),
      (error) => {
        assert.equal(error.status, 401)
        return true
      },
    )

    assert.equal(auth.session, null)
    assert.equal(auth.token, null)
    assert.equal(
      auth.sessionExpiredMessage,
      'Your session expired. Please sign in again.',
    )
    assert.equal(sessionLogic.SESSION_EXPIRED_MESSAGE, auth.sessionExpiredMessage)
    assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
  } finally {
    restoreStorage()
  }
})

test('a stale 401 from an earlier token cannot expire a newer session', async () => {
  const storage = memoryStorage()
  const restoreStorage = installGlobalSessionStorage(storage)
  const started = deferred()
  const response = deferred()

  try {
    const auth = useFreshAuth()
    auth.setSession(
      { token: 'old-token', username: 'alice', role: 'member', id: 7 },
      storage,
    )
    const client = createAppApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: async () => {
        started.resolve()
        return response.promise
      },
    })

    const pending = listCards(client)
    await started.promise

    auth.setSession(
      { token: 'new-token', username: 'bob', role: 'admin', id: 8 },
      storage,
    )
    response.resolve(jsonResponse({ detail: 'Invalid or expired token' }, 401))

    await assert.rejects(() => pending, (error) => error.status === 401)
    assert.equal(auth.token, 'new-token')
    assert.equal(auth.currentUserId, 8)
    assert.equal(auth.currentRole, 'admin')
    assert.equal(auth.sessionExpiredMessage, '')
  } finally {
    restoreStorage()
  }
})

test('403 stays a permission error without logging out or losing the session', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'valid-token', username: 'agent-user', role: 'agent', id: 9 },
    storage,
  )
  const cardsStore = useCardsStore()
  const client = createAppApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () =>
      jsonResponse(
        { detail: 'Agents cannot approve specs or move cards to done' },
        403,
      ),
  })

  await cardsStore.loadBoard(client)

  assert.equal(auth.token, 'valid-token')
  assert.equal(auth.sessionExpiredMessage, '')
  assert.equal(cardsStore.loadState, 'error')
  assert.equal(
    cardsStore.errorMessage,
    'Agents cannot approve specs or move cards to done',
  )
})

test('stale board responses cannot overwrite data after logout', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'old-token', username: 'alice', role: 'member', id: 7 },
    storage,
  )
  const cardsStore = useCardsStore()
  cardsStore.$patch({
    loadState: 'ready',
    cards: [card(1, 'spec', 'Previous session card')],
  })

  const started = deferred()
  const response = deferred()
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      started.resolve()
      return response.promise
    },
  })

  const pending = cardsStore.loadBoard(client)
  await started.promise

  auth.clearSession(storage)
  assert.deepEqual(cardsStore.cards, [])
  assert.equal(cardsStore.loadState, 'idle')

  response.resolve(jsonResponse([card(2, 'spec', 'Late old-user card')]))
  await pending

  assert.deepEqual(cardsStore.cards, [])
  assert.equal(cardsStore.loadState, 'idle')
  assert.equal(cardsStore.errorMessage, '')
})

test('stale assistant and PRD responses cannot overwrite data after a user change', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'old-token', username: 'alice', role: 'member', id: 7 },
    storage,
  )
  const assistantStore = useAssistantStore()
  const prdStore = usePrdPreviewStore()

  const assistantStarted = deferred()
  const assistantResponse = deferred()
  const assistantClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      assistantStarted.resolve()
      return assistantResponse.promise
    },
  })

  const pendingAssistant = assistantStore.submitPrompt(
    'old question',
    assistantClient,
  )
  await assistantStarted.promise

  const prdStarted = deferred()
  const prdResponse = deferred()
  const prdClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      prdStarted.resolve()
      return prdResponse.promise
    },
  })
  const pendingPrd = prdStore.loadPreview(
    new File(['%PDF-1.4'], 'spec.pdf', { type: 'application/pdf' }),
    false,
    prdClient,
  )
  await prdStarted.promise

  auth.setSession(
    { token: 'new-token', username: 'bob', role: 'admin', id: 8 },
    storage,
  )

  assistantResponse.resolve(
    jsonResponse({
      reply: 'Old reply',
      proposal: { action: 'create_card', title: 'Old' },
    }),
  )
  prdResponse.resolve(
    jsonResponse({
      cards: [{ title: 'Old draft' }],
      ambiguities: ['Old ambiguity'],
    }),
  )

  assert.equal(await pendingAssistant, false)
  assert.equal(await pendingPrd, false)
  assert.deepEqual(assistantStore.messages, [])
  assert.equal(assistantStore.pendingProposal, null)
  assert.equal(assistantStore.requestState, 'idle')
  assert.deepEqual(prdStore.drafts, [])
  assert.deepEqual(prdStore.ambiguities, [])
  assert.equal(prdStore.previewState, 'idle')
})

test('auth session identity and role drive My Cards and permission-aware UI', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'admin-token', username: 'alice', role: 'admin', id: 7 },
    storage,
  )
  const cardsStore = useCardsStore()
  cardsStore.$patch({
    loadState: 'ready',
    cards: [card(1, 'spec', 'Admin card')],
    detailsOpen: true,
    detailsRequestId: 1,
    selectedCard: card(1, 'spec', 'Admin card'),
    cardDetailsLoadState: 'ready',
    commentsLoadState: 'ready',
    comments: [],
  })

  const boardApp = createSSRApp(CardsBoard)
  const boardHtml = await renderToString(boardApp)

  assert.equal(cardsStore.currentUserId, 7)
  assert.equal(cardsStore.currentRole, 'admin')
  assert.equal(cardsStore.canUseMyCards, true)
  assert.ok(!/<input[^>]*type="checkbox"[^>]*disabled/.test(boardHtml))
  assert.ok(boardHtml.includes('id="delete-card-btn"'))
  assert.ok(boardHtml.includes('>Delete</button>'))
  assert.ok(boardHtml.includes('>Next Stage</button>'))

  const memberAuth = useFreshAuth()
  memberAuth.setSession(
    { token: 'member-token', username: 'bob', role: 'member', id: 8 },
    storage,
  )
  const memberCards = useCardsStore()
  memberCards.$patch({
    loadState: 'ready',
    cards: [card(2, 'spec', 'Member card')],
    detailsOpen: true,
    detailsRequestId: 1,
    selectedCard: card(2, 'spec', 'Member card'),
    cardDetailsLoadState: 'ready',
    commentsLoadState: 'ready',
    comments: [],
  })
  const memberHtml = await renderToString(createSSRApp(CardsBoard))
  assert.ok(!memberHtml.includes('id="delete-card-btn"'))
  assert.ok(memberHtml.includes('>Next Stage</button>'))

  const appHtml = await renderToString(createSSRApp(App))
  assert.ok(appHtml.includes('Signed in as bob (member)'))
})
