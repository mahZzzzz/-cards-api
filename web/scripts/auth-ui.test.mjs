import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { createPinia, setActivePinia } from 'pinia'
import { createSSRApp, createRenderer, nextTick, ssrContextKey } from 'vue'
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
let LoginForm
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
  ;({ default: LoginForm } = await server.ssrLoadModule(
    '/src/components/LoginForm.vue',
  ))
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

function createDomlessRenderer() {
  const nodeOps = {
    patchProp() {},
    insert(child, parent) {
      child.parent = parent
      if (parent) {
        parent.children.push(child)
      }
    },
    remove(child) {
      const parent = child.parent
      if (!parent) {
        return
      }
      const index = parent.children.indexOf(child)
      if (index !== -1) {
        parent.children.splice(index, 1)
      }
      child.parent = null
    },
    createElement(type) {
      return { type, children: [], parent: null }
    },
    createText(text) {
      return { text, parent: null }
    },
    createComment(text) {
      return { comment: text, parent: null }
    },
    setText(node, text) {
      node.text = text
    },
    setElementText(node, text) {
      node.text = text
    },
    parentNode(node) {
      return node.parent
    },
    nextSibling(node) {
      if (!node.parent) {
        return null
      }
      const siblings = node.parent.children
      const index = siblings.indexOf(node)
      return siblings[index + 1] ?? null
    },
    querySelector() {
      return null
    },
    setScopeId() {},
    insertStaticContent() {
      return [null, null]
    },
  }

  return createRenderer(nodeOps)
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

test('expired-session login form exposes the legacy alert as a focus target', async () => {
  const auth = useFreshAuth()
  auth.expiredMessage = sessionLogic.SESSION_EXPIRED_MESSAGE

  const html = await renderToString(createSSRApp(LoginForm))

  assert.ok(html.includes('Your session expired. Please sign in again.'))
  assert.match(html, /id="login-error"[^>]*role="alert"/)
  assert.match(html, /id="login-error"[^>]*aria-live="assertive"/)
  assert.match(html, /id="login-error"[^>]*tabindex="-1"/)
  assert.ok(html.includes('aria-describedby="login-error"'))
  assert.equal(
    auth.sessionExpiredMessage,
    'Your session expired. Please sign in again.',
  )

  auth.dismissSessionExpiredMessage()
  const freshHtml = await renderToString(createSSRApp(LoginForm))
  assert.ok(!freshHtml.includes('id="login-error"'))
  assert.ok(!freshHtml.includes('aria-describedby="login-error"'))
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

test('login submits the exact payload, persists the session and hydrates identity', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  const requests = []
  const client = createAppApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      requests.push({ url: target, init })
      if (target.endsWith('/auth/login')) {
        return jsonResponse({
          access_token: 'new-token',
          token_type: 'bearer',
          username: 'alice',
          role: 'member',
        })
      }
      if (target.endsWith('/auth/me')) {
        return jsonResponse({ id: 12, username: 'alice', role: 'member' })
      }
      throw new Error(`unexpected ${target}`)
    },
  })

  const signedIn = await auth.signIn(
    { username: '  alice  ', password: ' secret ' },
    client,
    storage,
  )

  assert.equal(signedIn, true)
  assert.equal(requests.length, 2)
  assert.equal(requests[0].url, 'http://cards.test/auth/login')
  assert.equal(requests[0].init.method, 'POST')
  assert.equal(requests[0].init.headers.Authorization, undefined)
  assert.deepEqual(JSON.parse(requests[0].init.body), {
    username: 'alice',
    password: ' secret ',
  })
  assert.equal(requests[1].url, 'http://cards.test/auth/me')
  assert.equal(requests[1].init.method, 'GET')
  assert.equal(requests[1].init.headers.Authorization, 'Bearer new-token')
  assert.deepEqual(auth.session, {
    token: 'new-token',
    username: 'alice',
    role: 'member',
    id: 12,
  })
  assert.deepEqual(
    JSON.parse(storage.getItem(sessionLogic.SESSION_STORAGE_KEY)),
    auth.session,
  )
  assert.equal(auth.isAuthenticated, true)
  assert.equal(auth.isSigningIn, false)
  assert.equal(auth.loginError, '')
  assert.equal(auth.sessionExpiredMessage, '')
})

test('login failures keep the exact legacy messages and never leak details', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  const invalidClient = createAppApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () =>
      jsonResponse({ detail: '<b>Invalid username or password</b>' }, 401),
  })

  const invalid = await auth.signIn(
    { username: 'alice', password: 'wrong' },
    invalidClient,
    storage,
  )

  assert.equal(invalid, false)
  assert.equal(auth.loginError, 'Invalid username or password.')
  assert.equal(auth.session, null)
  assert.equal(auth.isAuthenticated, false)
  assert.equal(auth.isSigningIn, false)
  assert.equal(auth.sessionExpiredMessage, '')
  assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)

  const genericAuth = useFreshAuth()
  const genericClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () =>
      jsonResponse(
        { detail: '<img src=x onerror=alert(1)>secret stack trace' },
        500,
      ),
  })
  const failed = await genericAuth.signIn(
    { username: 'alice', password: 'wrong' },
    genericClient,
    storage,
  )

  assert.equal(failed, false)
  assert.equal(genericAuth.loginError, 'Sign in failed. Please try again.')
  assert.equal(genericAuth.session, null)
  assert.equal(genericAuth.sessionExpiredMessage, '')
  assert.ok(!genericAuth.loginError.includes('<img'))
  assert.ok(!genericAuth.loginError.includes('secret'))

  const malformedAuth = useFreshAuth()
  const malformedClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () =>
      jsonResponse({
        access_token: 'bad-role-token',
        username: 'alice',
        role: 'owner',
      }),
  })
  assert.equal(
    await malformedAuth.signIn(
      { username: 'alice', password: 'pw' },
      malformedClient,
      storage,
    ),
    false,
  )
  assert.equal(malformedAuth.loginError, 'Sign in failed. Please try again.')
  assert.equal(malformedAuth.session, null)
})

test('logout posts the bearer token best-effort and always clears the session', async () => {
  for (const outcome of ['success', 'http-error', 'network-error', '401']) {
    const storage = memoryStorage()
    const restoreStorage = installGlobalSessionStorage(storage)
    try {
      const auth = useFreshAuth()
      auth.setSession(
        { token: 'logout-token', username: 'alice', role: 'member', id: 7 },
        storage,
      )
      const requests = []
      const fetchImpl = async (url, init) => {
        requests.push({ url: String(url), init })
        if (outcome === 'success') {
          return new Response(null, { status: 204 })
        }
        if (outcome === 'network-error') {
          throw new TypeError('network down')
        }
        if (outcome === '401') {
          return jsonResponse({ detail: 'Invalid or expired token' }, 401)
        }
        return jsonResponse({ detail: 'server error' }, 500)
      }
      const client = createAppApiClient({
        baseUrl: 'http://cards.test',
        fetchImpl,
      })

      await auth.signOut(client, storage)

      assert.equal(requests.length, 1)
      assert.equal(requests[0].url, 'http://cards.test/auth/logout')
      assert.equal(requests[0].init.method, 'POST')
      assert.equal(
        requests[0].init.headers.Authorization,
        'Bearer logout-token',
      )
      assert.equal(auth.session, null)
      assert.equal(auth.isAuthenticated, false)
      assert.equal(auth.isSigningOut, false)
      assert.equal(auth.sessionExpiredMessage, '')
      assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
    } finally {
      restoreStorage()
    }
  }
})

test('logout with no active session clears local state without a request', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  let requests = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      requests += 1
      return new Response(null, { status: 204 })
    },
  })

  await auth.signOut(client, storage)

  assert.equal(requests, 0)
  assert.equal(auth.session, null)
  assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
})

test('signOut clears local session and session-scoped state before the logout request settles', async () => {
  const storage = memoryStorage()
  const restoreStorage = installGlobalSessionStorage(storage)
  try {
    const auth = useFreshAuth()
    auth.setSession(
      { token: 'old-token', username: 'alice', role: 'member', id: 7 },
      storage,
    )
    const cardsStore = useCardsStore()
    const prdStore = usePrdPreviewStore()
    const assistantStore = useAssistantStore()
    cardsStore.$patch({
      cards: [card(1, 'spec', 'Old card')],
      loadState: 'ready',
      myCardsEnabled: true,
      currentUserId: 7,
      currentRole: 'member',
      detailsOpen: true,
      selectedCard: card(1, 'spec', 'Old card'),
    })
    prdStore.$patch({
      previewState: 'ready',
      drafts: [{ id: 1, title: 'Old draft' }],
      selectedDraftIds: [1],
    })
    assistantStore.$patch({
      messages: [{ id: 0, sender: 'user', text: 'Old prompt' }],
      pendingProposal: { action: 'create_card', title: 'Old proposal' },
    })
    const epochBefore = auth.sessionEpoch

    const started = deferred()
    const response = deferred()
    const requests = []
    const client = createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: (url, init) => {
        requests.push({ url: String(url), init })
        started.resolve()
        return response.promise
      },
    })

    const pending = auth.signOut(client, storage)
    await started.promise

    // Local sign-out is already complete while POST /auth/logout is pending.
    assert.equal(auth.session, null)
    assert.equal(auth.isAuthenticated, false)
    assert.equal(auth.token, null)
    assert.equal(auth.isSigningOut, false)
    assert.equal(auth.sessionExpiredMessage, '')
    assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
    assert.ok(auth.sessionEpoch > epochBefore)
    assert.deepEqual(cardsStore.cards, [])
    assert.equal(cardsStore.loadState, 'idle')
    assert.equal(cardsStore.myCardsEnabled, false)
    assert.equal(cardsStore.currentRole, null)
    assert.equal(cardsStore.detailsOpen, false)
    assert.equal(cardsStore.selectedCard, null)
    assert.deepEqual(prdStore.drafts, [])
    assert.deepEqual(prdStore.selectedDraftIds, [])
    assert.equal(prdStore.previewState, 'idle')
    assert.deepEqual(assistantStore.messages, [])
    assert.equal(assistantStore.pendingProposal, null)

    assert.equal(requests.length, 1)
    assert.equal(requests[0].url, 'http://cards.test/auth/logout')
    assert.equal(requests[0].init.method, 'POST')
    assert.equal(requests[0].init.headers.Authorization, 'Bearer old-token')

    response.resolve(new Response(null, { status: 204 }))
    await pending
    assert.equal(auth.session, null)
    assert.equal(auth.isSigningOut, false)
    assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
  } finally {
    restoreStorage()
  }
})

test('a hanging, failed or late logout cannot restore the old session or clear a newer one', async () => {
  for (const outcome of ['resolve', 'reject']) {
    const storage = memoryStorage()
    const auth = useFreshAuth()
    auth.setSession(
      { token: 'old-token', username: 'alice', role: 'member', id: 7 },
      storage,
    )

    const logoutResponse = deferred()
    const requests = []
    const client = createAppApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: (url, init) => {
        requests.push({ url: String(url), init })
        if (String(url).endsWith('/auth/logout')) {
          return logoutResponse.promise
        }
        throw new Error(`unexpected ${url}`)
      },
    })

    // The local session is gone before the hanging request is settled.
    const pending = auth.signOut(client, storage)
    assert.equal(auth.session, null)
    assert.equal(auth.isAuthenticated, false)
    assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
    assert.equal(requests.length, 1)
    assert.equal(requests[0].init.method, 'POST')
    assert.equal(requests[0].url, 'http://cards.test/auth/logout')
    assert.equal(requests[0].init.headers.Authorization, 'Bearer old-token')

    // A new user session appears while the old logout request is still pending.
    auth.setSession(
      { token: 'new-token', username: 'bob', role: 'admin', id: 8 },
      storage,
    )
    assert.equal(auth.token, 'new-token')

    if (outcome === 'resolve') {
      logoutResponse.resolve(new Response(null, { status: 204 }))
    } else {
      logoutResponse.reject(new TypeError('socket hung up'))
    }
    await pending

    assert.equal(auth.token, 'new-token')
    assert.equal(auth.currentUserId, 8)
    assert.equal(auth.currentRole, 'admin')
    assert.equal(auth.sessionExpiredMessage, '')
    assert.deepEqual(
      JSON.parse(storage.getItem(sessionLogic.SESSION_STORAGE_KEY)),
      { token: 'new-token', username: 'bob', role: 'admin', id: 8 },
    )
    // Only the captured old token was sent; the newer token was never used.
    assert.equal(requests.length, 1)
    assert.equal(
      requests[0].init.headers.Authorization,
      'Bearer old-token',
    )
  }
})

test('in-flight responses from the previous session are ignored after immediate logout', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'old-token', username: 'alice', role: 'member', id: 7 },
    storage,
  )
  const cardsStore = useCardsStore()
  const prdStore = usePrdPreviewStore()
  const assistantStore = useAssistantStore()

  const boardStarted = deferred()
  const boardResponse = deferred()
  const boardClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: () => {
      boardStarted.resolve()
      return boardResponse.promise
    },
  })
  const pendingBoard = cardsStore.loadBoard(boardClient)
  await boardStarted.promise

  const cardDetailsResponse = deferred()
  const commentsResponse = deferred()
  const detailsStarted = deferred()
  let detailRequests = 0
  const detailsClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: (url) => {
      detailRequests += 1
      if (detailRequests === 2) {
        detailsStarted.resolve()
      }
      return String(url).endsWith('/comments')
        ? commentsResponse.promise
        : cardDetailsResponse.promise
    },
  })
  const pendingDetails = cardsStore.openCardDetails(
    card(1, 'spec', 'Old card'),
    detailsClient,
  )
  await detailsStarted.promise

  const prdStarted = deferred()
  const prdResponse = deferred()
  const prdClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: () => {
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

  const assistantStarted = deferred()
  const assistantResponse = deferred()
  const assistantClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: () => {
      assistantStarted.resolve()
      return assistantResponse.promise
    },
  })
  const pendingAssistant = assistantStore.submitPrompt(
    'old question',
    assistantClient,
  )
  await assistantStarted.promise

  const pendingLogout = auth.signOut(
    createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: async () => new Response(null, { status: 204 }),
    }),
    storage,
  )

  assert.equal(auth.session, null)
  assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
  await pendingLogout

  boardResponse.resolve(jsonResponse([card(2, 'spec', 'Late card')]))
  cardDetailsResponse.resolve(jsonResponse(card(2, 'spec', 'Late details')))
  commentsResponse.resolve(
    jsonResponse([{ id: 1, card_id: 2, author: 'alice', text: 'Late comment' }]),
  )
  prdResponse.resolve(
    jsonResponse({
      cards: [{ title: 'Late draft' }],
      ambiguities: ['Late ambiguity'],
    }),
  )
  assistantResponse.resolve(
    jsonResponse({
      reply: 'Late reply',
      proposal: { action: 'create_card', title: 'Late proposal' },
    }),
  )

  await Promise.all([
    pendingBoard,
    pendingDetails,
    pendingPrd,
    pendingAssistant,
  ])

  assert.deepEqual(cardsStore.cards, [])
  assert.equal(cardsStore.loadState, 'idle')
  assert.equal(cardsStore.errorMessage, '')
  assert.equal(cardsStore.detailsOpen, false)
  assert.equal(cardsStore.selectedCard, null)
  assert.deepEqual(cardsStore.comments, [])
  assert.equal(cardsStore.cardDetailsLoadState, 'idle')
  assert.deepEqual(prdStore.drafts, [])
  assert.deepEqual(prdStore.ambiguities, [])
  assert.equal(prdStore.previewState, 'idle')
  assert.deepEqual(assistantStore.messages, [])
  assert.equal(assistantStore.pendingProposal, null)
  assert.equal(assistantStore.requestState, 'idle')
  assert.equal(auth.session, null)
  assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
})

test('switching users through login resets board, PRD and assistant state', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'old-token', username: 'alice', role: 'member', id: 7 },
    storage,
  )
  const cardsStore = useCardsStore()
  const prdStore = usePrdPreviewStore()
  const assistantStore = useAssistantStore()
  cardsStore.$patch({
    cards: [card(1, 'spec', 'Alice card')],
    loadState: 'ready',
    myCardsEnabled: true,
    currentUserId: 7,
  })
  prdStore.$patch({
    drafts: [{ id: 1, title: 'Alice draft' }],
    previewState: 'ready',
    ambiguities: ['Alice ambiguity'],
  })
  assistantStore.$patch({
    messages: [{ id: 0, sender: 'user', text: 'Alice prompt' }],
    pendingProposal: { action: 'create_card', title: 'Alice proposal' },
    requestState: 'idle',
  })

  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url) => {
      const target = String(url)
      if (target.endsWith('/auth/login')) {
        return jsonResponse({
          access_token: 'new-token',
          username: 'bob',
          role: 'admin',
        })
      }
      if (target.endsWith('/auth/me')) {
        return jsonResponse({ id: 8, username: 'bob', role: 'admin' })
      }
      throw new Error(`unexpected ${target}`)
    },
  })

  const signedIn = await auth.signIn(
    { username: 'bob', password: 'pw' },
    client,
    storage,
  )

  assert.equal(signedIn, true)
  assert.equal(auth.token, 'new-token')
  assert.equal(auth.currentUserId, 8)
  assert.equal(auth.currentRole, 'admin')
  assert.deepEqual(cardsStore.cards, [])
  assert.equal(cardsStore.loadState, 'idle')
  assert.equal(cardsStore.myCardsEnabled, false)
  assert.equal(cardsStore.currentUserId, null)
  assert.equal(cardsStore.currentRole, null)
  assert.deepEqual(prdStore.drafts, [])
  assert.equal(prdStore.previewState, 'idle')
  assert.deepEqual(prdStore.ambiguities, [])
  assert.deepEqual(assistantStore.messages, [])
  assert.equal(assistantStore.pendingProposal, null)
})

test('a stale login response cannot restore a session after logout', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  const started = deferred()
  const response = deferred()
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url) => {
      const target = String(url)
      if (target.endsWith('/auth/login')) {
        started.resolve()
        return response.promise
      }
      if (target.endsWith('/auth/logout')) {
        return new Response(null, { status: 204 })
      }
      throw new Error(`unexpected ${target}`)
    },
  })

  const pending = auth.signIn(
    { username: 'alice', password: 'pw' },
    client,
    storage,
  )
  await started.promise
  await auth.signOut(client, storage)
  response.resolve(
    jsonResponse({
      access_token: 'late-token',
      username: 'alice',
      role: 'member',
    }),
  )

  assert.equal(await pending, false)
  assert.equal(auth.session, null)
  assert.equal(auth.isAuthenticated, false)
  assert.equal(auth.loginState, 'idle')
  assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
})

test('fresh login hydration re-syncs cardsStore role and identity', async () => {
  const storage = memoryStorage()
  const restoreStorage = installGlobalSessionStorage(storage)
  const originalFetch = globalThis.fetch
  globalThis.fetch = async () => jsonResponse([])

  try {
    for (const [role, id] of [
      ['member', 2],
      ['admin', 1],
      ['agent', 3],
    ]) {
      const auth = useFreshAuth()
      const cardsStore = useCardsStore()
      const loginSession = {
        token: `login-${role}`,
        username: role,
        role,
      }
      auth.setSession(loginSession, storage)

      const renderer = createDomlessRenderer()
      const app = renderer.createApp({ ...CardsBoard, render: () => null })
      app.provide(ssrContextKey, { modules: new Set() })
      const root = { children: [], parent: null }
      app.mount(root)
      await nextTick()
      assert.equal(cardsStore.currentRole, role)
      assert.equal(cardsStore.currentUserId, null)

      const meClient = createApiClient({
        baseUrl: 'http://cards.test',
        fetchImpl: async (url) => {
          if (String(url).endsWith('/auth/me')) {
            return jsonResponse({ id, username: role, role })
          }
          throw new Error(`unexpected ${url}`)
        },
      })

      const epochBeforeHydration = auth.sessionEpoch
      const hydrated = await auth.hydrateIdentity(meClient, storage)
      await nextTick()

      assert.equal(hydrated?.id, id)
      assert.equal(auth.currentRole, role)
      assert.equal(auth.currentUserId, id)
      assert.equal(auth.sessionEpoch, epochBeforeHydration)
      assert.equal(cardsStore.currentRole, role)
      assert.equal(cardsStore.currentUserId, id)

      app.unmount()
    }
  } finally {
    globalThis.fetch = originalFetch
    restoreStorage()
  }
})

test('fresh login hydration keeps one in-flight board load and its session epoch', async () => {
  const storage = memoryStorage()
  const restoreStorage = installGlobalSessionStorage(storage)
  const originalFetch = globalThis.fetch
  const boardStarted = deferred()
  const boardResponse = deferred()
  const boardRequests = []

  globalThis.fetch = (url, init) => {
    const target = String(url)
    const method = init?.method ?? 'GET'
    if (target.endsWith('/cards') && method === 'GET') {
      boardRequests.push({ target, init })
      boardStarted.resolve()
      return boardResponse.promise
    }
    throw new Error(`unexpected fetch ${method} ${target}`)
  }

  try {
    const auth = useFreshAuth()
    const cardsStore = useCardsStore()
    auth.setSession(
      { token: 'fresh-login-token', username: 'member', role: 'member' },
      storage,
    )
    const epochAfterLogin = auth.sessionEpoch

    const renderer = createDomlessRenderer()
    const app = renderer.createApp({ ...CardsBoard, render: () => null })
    app.provide(ssrContextKey, { modules: new Set() })
    const root = { children: [], parent: null }
    app.mount(root)
    await boardStarted.promise

    assert.equal(boardRequests.length, 1)
    assert.equal(
      boardRequests[0].init.headers.Authorization,
      'Bearer fresh-login-token',
    )
    assert.equal(cardsStore.loadState, 'loading')

    const meStarted = deferred()
    const meResponse = deferred()
    const meClient = createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: (url) => {
        if (String(url).endsWith('/auth/me')) {
          meStarted.resolve()
          return meResponse.promise
        }
        throw new Error(`unexpected ${url}`)
      },
    })
    const pendingHydration = auth.hydrateIdentity(meClient, storage)
    await meStarted.promise
    meResponse.resolve(
      jsonResponse({ id: 2, username: 'member', role: 'member' }),
    )
    await pendingHydration
    await nextTick()

    // Same-token identity hydration must not reset or invalidate the board.
    assert.equal(auth.sessionEpoch, epochAfterLogin)
    assert.equal(auth.currentUserId, 2)
    assert.equal(cardsStore.loadState, 'loading')
    assert.equal(cardsStore.currentUserId, 2)
    assert.equal(cardsStore.currentRole, 'member')
    assert.equal(boardRequests.length, 1)

    boardResponse.resolve(jsonResponse([card(1, 'spec', 'Fresh card')]))
    await new Promise((resolve) => setTimeout(resolve, 0))

    assert.equal(boardRequests.length, 1)
    assert.equal(cardsStore.loadState, 'ready')
    assert.deepEqual(
      cardsStore.cards.map((item) => item.id),
      [1],
    )
    assert.equal(cardsStore.errorMessage, '')
    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    restoreStorage()
  }
})

test('a stale /auth/me response cannot overwrite a logout during hydration', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  const meStarted = deferred()
  const meResponse = deferred()
  const requests = []
  const client = createAppApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      requests.push({ url: target, init })
      if (target.endsWith('/auth/login')) {
        return jsonResponse({
          access_token: 'hydrate-token',
          username: 'alice',
          role: 'member',
        })
      }
      if (target.endsWith('/auth/me')) {
        meStarted.resolve()
        return meResponse.promise
      }
      if (target.endsWith('/auth/logout')) {
        return new Response(null, { status: 204 })
      }
      throw new Error(`unexpected ${target}`)
    },
  })

  const pending = auth.signIn(
    { username: 'alice', password: 'pw' },
    client,
    storage,
  )
  await meStarted.promise
  assert.equal(auth.token, 'hydrate-token')

  await auth.signOut(client, storage)
  assert.equal(auth.session, null)
  meResponse.resolve(
    jsonResponse({ id: 5, username: 'alice', role: 'admin' }),
  )

  assert.equal(await pending, false)
  assert.equal(auth.session, null)
  assert.equal(auth.currentRole, null)
  assert.equal(auth.sessionExpiredMessage, '')
  assert.equal(storage.getItem(sessionLogic.SESSION_STORAGE_KEY), null)
  const logoutRequest = requests.find((request) =>
    request.url.endsWith('/auth/logout'),
  )
  assert.ok(logoutRequest)
  assert.equal(
    logoutRequest.init.headers.Authorization,
    'Bearer hydrate-token',
  )
})

test('signed-out shell shows accessible login and hides authenticated operations', async () => {
  const storage = memoryStorage()
  const restoreStorage = installGlobalSessionStorage(storage)
  try {
    const auth = useFreshAuth()
    auth.restoreSession(storage)
    const loginHtml = await renderToString(createSSRApp(LoginForm))

    assert.ok(loginHtml.includes('id="login-form"'))
    assert.ok(loginHtml.includes('for="login-username">Username</label>'))
    assert.ok(loginHtml.includes('for="login-password">Password</label>'))
    assert.ok(
      /<input[^>]*id="login-username"[^>]*type="text"[^>]*autocomplete="username"[^>]*required/.test(
        loginHtml,
      ),
    )
    assert.ok(
      /<input[^>]*id="login-password"[^>]*type="password"[^>]*autocomplete="current-password"[^>]*required/.test(
        loginHtml,
      ),
    )
    assert.ok(loginHtml.includes('id="login-submit-btn"'))
    assert.ok(loginHtml.includes('Sign In'))

    const appHtml = await renderToString(createSSRApp(App))
    assert.ok(appHtml.includes('id="login-form"'))
    assert.ok(!appHtml.includes('id="logout-btn"'))
    assert.ok(!appHtml.includes('Create Card'))
    assert.ok(!appHtml.includes('id="prd-file"'))
    assert.ok(!appHtml.includes('id="assistant-input"'))
    assert.ok(!appHtml.includes('My Cards'))
  } finally {
    restoreStorage()
  }
})

test('login errors render as escaped text and do not inject markup', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () =>
      jsonResponse(
        { detail: '<img src=x onerror=alert(1)>' },
        500,
      ),
  })

  await auth.signIn(
    { username: 'alice', password: 'pw' },
    client,
    storage,
  )

  assert.equal(auth.loginError, 'Sign in failed. Please try again.')
  const rendered = await renderToString(createSSRApp(LoginForm))
  assert.ok(rendered.includes('Sign in failed. Please try again.'))
  assert.ok(rendered.includes('role="alert"'))
  assert.ok(!rendered.includes('<img'))

  auth.loginError = '<script>alert(1)</script>'
  const escaped = await renderToString(createSSRApp(LoginForm))
  assert.ok(!escaped.includes('<script>alert(1)</script>'))
  assert.ok(escaped.includes('&lt;script&gt;alert(1)&lt;/script&gt;'))
})

test('authenticated shell keeps agent permissions and exposes logout', async () => {
  const storage = memoryStorage()
  const auth = useFreshAuth()
  auth.setSession(
    { token: 'agent-token', username: 'carol', role: 'agent', id: 9 },
    storage,
  )
  const cardsStore = useCardsStore()
  cardsStore.$patch({
    loadState: 'ready',
    cards: [card(3, 'spec', 'Agent card')],
    detailsOpen: true,
    detailsRequestId: 1,
    selectedCard: card(3, 'spec', 'Agent card'),
    cardDetailsLoadState: 'ready',
    commentsLoadState: 'ready',
    comments: [],
  })

  const boardHtml = await renderToString(createSSRApp(CardsBoard))
  assert.ok(boardHtml.includes('>Edit</button>'))
  assert.ok(!boardHtml.includes('Next Stage'))
  assert.ok(!boardHtml.includes('Delete'))

  const appHtml = await renderToString(createSSRApp(App))
  assert.ok(appHtml.includes('id="logout-btn"'))
  assert.ok(appHtml.includes('Log out'))
  assert.ok(appHtml.includes('Signed in as carol (agent)'))
  assert.ok(appHtml.includes('id="prd-file"'))
  assert.ok(appHtml.includes('id="assistant-input"'))
})
