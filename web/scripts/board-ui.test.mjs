import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { createPinia, setActivePinia } from 'pinia'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

const webRoot = fileURLToPath(new URL('..', import.meta.url))

let server
let CardsBoard
let useCardsStore
let useAuthStore
let createApiClient

before(async () => {
  server = await createServer({
    root: webRoot,
    configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
    appType: 'custom',
    logLevel: 'error',
    server: { middlewareMode: true, hmr: false },
  })

  ;({ default: CardsBoard } = await server.ssrLoadModule(
    '/src/components/CardsBoard.vue',
  ))
  ;({ useCardsStore } = await server.ssrLoadModule('/src/stores/cards.ts'))
  ;({ useAuthStore } = await server.ssrLoadModule('/src/stores/auth.ts'))
  ;({ createApiClient } = await server.ssrLoadModule('/src/api/client.ts'))
})

after(async () => {
  await server?.close()
})

function card(id, status, title, description = '') {
  return { id, status, title, description }
}

function fakeClient(respond) {
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      requests.push({ url, init })
      return respond(url, init)
    },
  })
  return { client, requests }
}

function requestBody(request) {
  return typeof request.init.body === 'string'
    ? JSON.parse(request.init.body)
    : undefined
}

function fakeMutationClient({ card, updated, board, patchResponse }) {
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === `http://cards.test/cards/${card.id}` && method === 'GET') {
        return jsonResponse(card)
      }

      if (target === `http://cards.test/cards/${card.id}/comments`) {
        return jsonResponse([])
      }

      if (target === `http://cards.test/cards/${card.id}` && method === 'PATCH') {
        if (patchResponse) {
          return patchResponse()
        }
        return jsonResponse(updated)
      }

      if (target === 'http://cards.test/cards?assignee=7') {
        return jsonResponse(board)
      }

      if (target === 'http://cards.test/cards') {
        return jsonResponse(board)
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  return { client, requests }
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

function useFreshStore() {
  setActivePinia(createPinia())
  return useCardsStore()
}

async function renderBoard(patch, props) {
  setActivePinia(createPinia())
  const store = useCardsStore()
  store.$patch(patch)

  const app = createSSRApp(CardsBoard, props)
  return renderToString(app)
}

function columnHtml(html, status) {
  const match = html.match(
    new RegExp(
      `<section[^>]*data-status="${status}"[^>]*>([\\s\\S]*?)</section>`,
    ),
  )
  return match?.[1] ?? ''
}

test('store loads cards through the typed GET /cards wrapper in server order', async () => {
  const cards = [
    card(4, 'spec', 'Second spec', 'Persian: کارت آزمایشی'),
    card(1, 'done', 'Done card'),
    card(2, 'spec', 'First spec'),
  ]
  const { client, requests } = fakeClient(() => jsonResponse(cards))
  const store = useFreshStore()

  await store.loadBoard(client)

  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'http://cards.test/cards')
  assert.equal(requests[0].init.method, 'GET')
  assert.equal(requests[0].init.headers.Authorization, undefined)
  assert.equal(store.loadState, 'ready')
  assert.equal(store.hasCards, true)
  assert.deepEqual(
    store.cards.map((item) => item.id),
    [4, 1, 2],
  )
  assert.deepEqual(
    store.groups.find((group) => group.column.status === 'spec').cards.map(
      (item) => item.id,
    ),
    [4, 2],
  )
})

test('store surfaces sanitized server error detail and clears cards', async () => {
  const { client } = fakeClient(() =>
    jsonResponse({ detail: 'Agents cannot approve specs' }, 403),
  )
  const store = useFreshStore()
  store.$patch({ cards: [card(1, 'spec', 'Stale')], loadState: 'ready' })

  await store.loadBoard(client)

  assert.equal(store.loadState, 'error')
  assert.equal(store.errorMessage, 'Agents cannot approve specs')
  assert.deepEqual(store.cards, [])
  assert.equal(store.hasCards, false)
})

test('store falls back for generic HTTP details and network failures', async () => {
  const generic = useFreshStore()
  const genericSource = fakeClient(() => jsonResponse({ detail: 'HTTP 503' }, 503))

  await generic.loadBoard(genericSource.client)
  assert.equal(generic.loadState, 'error')
  assert.equal(generic.errorMessage, 'Could not load the cards board.')

  const network = useFreshStore()
  const networkClient = fakeClient(() => {
    throw new TypeError('fetch failed: token=secret')
  })
  await network.loadBoard(networkClient.client)
  assert.equal(network.loadState, 'error')
  assert.equal(network.errorMessage, 'Could not load the cards board.')
  assert.ok(!network.errorMessage.includes('secret'))
})

test('renders the five columns with server order, labels and Persian text', async () => {
  const html = await renderBoard({
    loadState: 'ready',
    cards: [
      card(1, 'spec', 'Second spec title'),
      card(2, 'ready', 'Ready title'),
      card(3, 'in_progress', 'In progress title'),
      card(4, 'review', 'Review title'),
      card(5, 'done', 'Done title'),
      card(6, 'spec', 'کارت فارسی', 'توضیح فارسی'),
    ],
  })

  const labels = ['Specification', 'Ready', 'In Progress', 'Review', 'Done']
  const positions = labels.map((label) => html.indexOf(`>${label}</h2>`))
  assert.ok(positions.every((position) => position !== -1))
  assert.deepEqual([...positions].sort((a, b) => a - b), positions)

  const spec = columnHtml(html, 'spec')
  assert.ok(spec.indexOf('Second spec title') < spec.indexOf('کارت فارسی'))
  assert.ok(spec.includes('<h3 dir="auto">کارت فارسی</h3>'))
  assert.ok(spec.includes('<p dir="auto">توضیح فارسی</p>'))
  assert.ok(columnHtml(html, 'ready').includes('Ready title'))
  assert.ok(columnHtml(html, 'in_progress').includes('In progress title'))
  assert.ok(columnHtml(html, 'review').includes('Review title'))
  assert.ok(columnHtml(html, 'done').includes('Done title'))
  assert.ok(!html.includes('Loading cards...'))
  assert.ok(!html.includes('No cards yet.'))
})

test('renders loading and empty states', async () => {
  const loading = await renderBoard({ loadState: 'loading', cards: [] })
  assert.ok(loading.includes('role="status"'))
  assert.ok(loading.includes('Loading cards...'))

  const idle = await renderBoard({ loadState: 'idle', cards: [] })
  assert.ok(idle.includes('Loading cards...'))

  const empty = await renderBoard({ loadState: 'ready', cards: [] })
  assert.ok(empty.includes('role="status"'))
  assert.ok(empty.includes('No cards yet.'))
  assert.ok(!empty.includes('data-status='))
})

test('renders error state as escaped text, never markup', async () => {
  const html = await renderBoard({
    loadState: 'error',
    errorMessage: '<img src=x onerror=alert(1)>',
  })

  assert.ok(html.includes('role="alert"'))
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(!html.includes('<img'))
  assert.ok(!html.includes('data-status='))
})

test('renders card titles and descriptions as escaped text', async () => {
  const html = await renderBoard({
    loadState: 'ready',
    cards: [card(1, 'spec', '<b>Title</b>', '<script>alert(1)</script>')],
  })

  assert.ok(html.includes('&lt;b&gt;Title&lt;/b&gt;'))
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'))
  assert.ok(!html.includes('<b>Title</b>'))
  assert.ok(!html.includes('<script>'))
})

test('My Cards requests GET /cards?assignee={id} through the typed client', async () => {
  const cards = [card(3, 'spec', 'Mine'), card(4, 'done', 'Also mine')]
  const { client, requests } = fakeClient(() => jsonResponse(cards))
  const store = useFreshStore()
  store.setCurrentUserId(7)

  await store.setMyCardsEnabled(true, client)

  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'http://cards.test/cards?assignee=7')
  assert.equal(requests[0].init.method, 'GET')
  assert.equal(store.myCardsEnabled, true)
  assert.equal(store.loadState, 'ready')
  assert.equal(
    store.filterNotice,
    'My Cards: showing 2 assigned card(s) for account #7.',
  )
  assert.deepEqual(
    store.cards.map((item) => item.id),
    [3, 4],
  )
})

test('switching from My Cards back to All Cards requests the unfiltered board', async () => {
  const { client, requests } = fakeClient(() =>
    jsonResponse([card(3, 'spec', 'Card')]),
  )
  const store = useFreshStore()
  store.setCurrentUserId(7)

  await store.setMyCardsEnabled(true, client)
  assert.equal(requests[0].url, 'http://cards.test/cards?assignee=7')

  await store.setMyCardsEnabled(false, client)

  assert.equal(requests.length, 2)
  assert.equal(requests[1].url, 'http://cards.test/cards')
  assert.equal(store.myCardsEnabled, false)
  assert.equal(store.filterNotice, '')
})

test('an older board response is ignored while a newer filter request is pending', async () => {
  const responses = [deferred(), deferred()]
  const requests = []
  let call = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: (url) => {
      requests.push(String(url))
      return responses[call++].promise
    },
  })
  const store = useFreshStore()
  store.setCurrentUserId(7)

  const allLoad = store.loadBoard(client)
  const mineLoad = store.setMyCardsEnabled(true, client)
  assert.equal(store.myCardsEnabled, true)
  assert.equal(store.loadState, 'loading')
  assert.deepEqual(requests, [
    'http://cards.test/cards',
    'http://cards.test/cards?assignee=7',
  ])

  responses[0].resolve(jsonResponse([card(1, 'spec', 'Stale All Cards')]))
  await allLoad
  assert.equal(store.loadState, 'loading')
  assert.deepEqual(store.cards, [])
  assert.equal(store.errorMessage, '')

  responses[1].resolve(jsonResponse([card(3, 'spec', 'Newest My Cards')]))
  await mineLoad
  assert.equal(store.loadState, 'ready')
  assert.deepEqual(
    store.cards.map((item) => item.id),
    [3],
  )
  assert.equal(
    store.filterNotice,
    'My Cards: showing 1 assigned card(s) for account #7.',
  )
})

test('a late filtered response or error cannot overwrite newer All Cards state', async () => {
  for (const staleOutcome of ['success', 'error']) {
    const responses = [deferred(), deferred()]
    let call = 0
    const client = createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: () => responses[call++].promise,
    })
    const store = useFreshStore()
    store.setCurrentUserId(7)

    const mineLoad = store.setMyCardsEnabled(true, client)
    const allLoad = store.setMyCardsEnabled(false, client)
    assert.equal(store.myCardsEnabled, false)

    responses[1].resolve(jsonResponse([card(1, 'spec', 'Newest All Cards')]))
    await allLoad
    assert.equal(store.loadState, 'ready')

    if (staleOutcome === 'success') {
      responses[0].resolve(jsonResponse([card(3, 'spec', 'Late My Cards')]))
    } else {
      responses[0].resolve(jsonResponse({ detail: 'Stale failure' }, 500))
    }
    await Promise.all([mineLoad, allLoad])

    assert.equal(store.loadState, 'ready')
    assert.equal(store.errorMessage, '')
    assert.deepEqual(
      store.cards.map((item) => item.id),
      [1],
    )
    assert.equal(store.myCardsEnabled, false)
    assert.equal(store.filterNotice, '')
  }
})

test('a stale board error from the previous session cannot alter the newer session board', async () => {
  const store = useFreshStore()
  const auth = useAuthStore()
  const responses = [deferred(), deferred()]
  const requests = []
  let call = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: (url) => {
      requests.push(String(url))
      return responses[call++].promise
    },
  })

  auth.setSession(
    { token: 'old-session-token', username: 'alice', role: 'member', id: 7 },
    null,
  )
  store.setCurrentUserId(7)
  const oldLoad = store.loadBoard(client)

  auth.setSession(
    { token: 'new-session-token', username: 'bob', role: 'admin', id: 8 },
    null,
  )
  assert.deepEqual(store.cards, [])
  assert.equal(store.loadState, 'idle')
  store.setCurrentUserId(8)
  const newLoad = store.setMyCardsEnabled(true, client)

  responses[1].resolve(
    jsonResponse([card(6, 'spec', 'New session My Cards')]),
  )
  await newLoad
  assert.equal(store.loadState, 'ready')

  responses[0].resolve(jsonResponse({ detail: 'Old session failed' }, 500))
  await oldLoad

  assert.equal(store.loadState, 'ready')
  assert.equal(store.errorMessage, '')
  assert.deepEqual(
    store.cards.map((item) => item.id),
    [6],
  )
  assert.equal(
    store.filterNotice,
    'My Cards: showing 1 assigned card(s) for account #8.',
  )
  assert.deepEqual(requests, [
    'http://cards.test/cards',
    'http://cards.test/cards?assignee=8',
  ])
})

test('My Cards stays disabled and truthfully reverts when identity is unavailable', async () => {
  const { client, requests } = fakeClient(() => jsonResponse([]))
  const store = useFreshStore()

  await store.setMyCardsEnabled(true, client)

  assert.equal(requests.length, 0)
  assert.equal(store.myCardsEnabled, false)
  assert.equal(store.loadState, 'idle')
  assert.equal(
    store.filterNotice,
    'My Cards is unavailable because your account ID could not be verified. Please sign in again.',
  )

  store.setCurrentUserId(7)
  store.$patch({ myCardsEnabled: true })
  store.setCurrentUserId(0)

  assert.equal(store.myCardsEnabled, false)
  assert.match(store.filterNotice, /account ID could not be verified/)
})

test('renders keyboard-accessible board cards', async () => {
  const html = await renderBoard({
    loadState: 'ready',
    cards: [card(1, 'spec', 'Clickable card')],
  })
  const article = html.match(/<article[^>]*data-card-id="1"[^>]*>/)?.[0] ?? ''

  assert.ok(article.includes('role="button"'))
  assert.ok(article.includes('tabindex="0"'))
  assert.ok(article.includes('aria-haspopup="dialog"'))
  assert.ok(article.includes('aria-label="View details for Clickable card"'))
})

test('opening and closing details loads typed endpoints without touching the board', async () => {
  const boardCards = [
    card(5, 'spec', 'Fifth'),
    card(2, 'ready', 'Second'),
    card(7, 'spec', 'Seventh'),
  ]
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards/5') {
        return jsonResponse({ ...boardCards[0], title: 'Updated fifth' })
      }

      if (target === 'http://cards.test/cards/5/comments') {
        return jsonResponse([
          { id: 9, card_id: 5, author: 'Second comment', text: 'Later id' },
          { id: 3, card_id: 5, author: 'First comment', text: 'Earlier id' },
        ])
      }

      throw new Error(`Unexpected request: ${target}`)
    },
  })
  const store = useFreshStore()
  store.$patch({
    loadState: 'ready',
    cards: boardCards,
    currentUserId: 7,
    myCardsEnabled: true,
  })
  const cardOrderBefore = store.cards.map((item) => item.id)
  const groupOrderBefore = store.groups.map((group) =>
    group.cards.map((item) => item.id),
  )
  const filterNoticeBefore = store.filterNotice

  await store.openCardDetails(boardCards[0], client)

  assert.equal(requests.length, 2)
  assert.deepEqual(
    requests.map((request) => request.url).sort(),
    [
      'http://cards.test/cards/5',
      'http://cards.test/cards/5/comments',
    ],
  )
  assert.ok(requests.every((request) => request.init.method === 'GET'))
  assert.equal(store.detailsOpen, true)
  assert.equal(store.cardDetailsLoadState, 'ready')
  assert.equal(store.selectedCard.title, 'Updated fifth')
  assert.equal(store.commentsLoadState, 'ready')
  assert.deepEqual(
    store.comments.map((comment) => comment.id),
    [9, 3],
  )
  assert.deepEqual(
    store.cards.map((item) => item.id),
    cardOrderBefore,
  )
  assert.deepEqual(
    store.groups.map((group) => group.cards.map((item) => item.id)),
    groupOrderBefore,
  )
  assert.equal(store.myCardsEnabled, true)
  assert.equal(store.filterNotice, filterNoticeBefore)

  const requestCount = requests.length
  store.closeCardDetails()

  assert.equal(requests.length, requestCount)
  assert.equal(store.detailsOpen, false)
  assert.equal(store.selectedCard, null)
  assert.deepEqual(store.comments, [])
  assert.deepEqual(
    store.cards.map((item) => item.id),
    cardOrderBefore,
  )
  assert.equal(store.myCardsEnabled, true)
})

test('store exposes loading states and ignores stale responses after closing', async () => {
  let releaseDetails
  let releaseComments
  const detailsPromise = new Promise((resolve) => {
    releaseDetails = resolve
  })
  const commentsPromise = new Promise((resolve) => {
    releaseComments = resolve
  })
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url) => {
      if (String(url).endsWith('/comments')) {
        return commentsPromise
      }
      return detailsPromise
    },
  })
  const store = useFreshStore()
  const selected = card(4, 'spec', 'Selected')

  const pending = store.openCardDetails(selected, client)
  assert.equal(store.detailsOpen, true)
  assert.equal(store.cardDetailsLoadState, 'loading')
  assert.equal(store.commentsLoadState, 'loading')
  assert.equal(store.cardDetailsError, '')
  assert.equal(store.commentsError, '')

  store.closeCardDetails()
  releaseDetails(jsonResponse({ ...selected, title: 'Late detail' }))
  releaseComments(
    jsonResponse([
      { id: 1, card_id: 4, author: 'Late', text: 'Late comment' },
    ]),
  )
  await pending

  assert.equal(store.detailsOpen, false)
  assert.equal(store.selectedCard, null)
  assert.equal(store.cardDetailsLoadState, 'idle')
  assert.equal(store.commentsLoadState, 'idle')
  assert.deepEqual(store.comments, [])
})

test('store sanitizes details and comments errors without leaking transport text', async () => {
  const serverErrors = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url) => {
      if (String(url).endsWith('/comments')) {
        return jsonResponse(
          { detail: 'Comment access <b>denied</b>\u0000' },
          403,
        )
      }
      return jsonResponse({ detail: 'HTTP 404' }, 404)
    },
  })
  const serverStore = useFreshStore()
  await serverStore.openCardDetails(card(8, 'spec', 'Gone'), serverErrors)

  assert.equal(serverStore.cardDetailsLoadState, 'error')
  assert.equal(serverStore.cardDetailsError, 'Could not load card details.')
  assert.equal(serverStore.commentsLoadState, 'error')
  assert.equal(serverStore.commentsError, 'Comment access <b>denied</b>')

  const networkClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      throw new TypeError('fetch failed: token=secret')
    },
  })
  const networkStore = useFreshStore()
  await networkStore.openCardDetails(card(8, 'spec', 'Gone'), networkClient)

  assert.equal(networkStore.cardDetailsError, 'Could not load card details.')
  assert.equal(networkStore.commentsError, 'Could not load comments.')
  assert.ok(!networkStore.cardDetailsError.includes('secret'))
  assert.ok(!networkStore.commentsError.includes('secret'))
})

test('renders read-only details and comments safely in server order', async () => {
  const html = await renderBoard({
    loadState: 'ready',
    cards: [card(1, 'spec', 'Board card')],
    detailsOpen: true,
    selectedCard: {
      id: 7,
      title: '<b>عنوان</b>',
      description: '<script>alert(1)</script>',
      status: 'in_progress',
      assignee: '<img src=x onerror=alert(1)>',
      assignee_id: null,
    },
    cardDetailsLoadState: 'ready',
    commentsLoadState: 'ready',
    comments: [
      {
        id: 9,
        card_id: 7,
        author: '<i>نویسنده</i>',
        text: 'اولین <b>نظر</b>',
      },
      { id: 3, card_id: 7, author: 'مریم', text: 'دومین نظر' },
    ],
  })

  assert.ok(html.includes('role="dialog"'))
  assert.ok(html.includes('aria-modal="true"'))
  assert.ok(html.includes('aria-labelledby="card-details-title"'))
  assert.ok(html.includes('id="card-details-title"'))
  assert.ok(html.includes('>Card Details</h2>'))
  assert.ok(html.includes('>in progress<'))
  assert.ok(html.includes('&lt;b&gt;عنوان&lt;/b&gt;'))
  assert.ok(html.includes('&lt;script&gt;alert(1)&lt;/script&gt;'))
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(html.includes('&lt;i&gt;نویسنده&lt;/i&gt;'))
  assert.ok(html.includes('اولین &lt;b&gt;نظر&lt;/b&gt;'))
  assert.ok(html.includes('دومین نظر'))
  assert.ok(html.indexOf('اولین') < html.indexOf('دومین نظر'))
  assert.ok(!html.includes('<img'))
  assert.ok(!html.includes('<script>'))
  assert.ok(!html.includes('<b>عنوان'))
  assert.ok(!html.includes('<i>نویسنده'))
  assert.ok(html.includes('>Close</button>'))
  assert.ok(html.includes('>Edit</button>'))
  // No role was injected, so Next Stage and admin Delete stay unavailable.
  assert.ok(!html.includes('Next Stage'))
  assert.ok(!html.includes('Delete'))
  // Membership-level assignment and comment controls are available.
  assert.ok(html.includes('id="assignee-id-input"'))
  assert.ok(html.includes('>Save Assignment</button>'))
  assert.ok(html.includes('>Assign to me</button>'))
  assert.ok(html.includes('>Remove Assignment</button>'))
  assert.ok(html.includes('id="comment-text"'))
  assert.ok(html.includes('>Add Comment</button>'))
})

test('renders modal loading, empty and sanitized error states', async () => {
  const loading = await renderBoard({
    loadState: 'ready',
    cards: [card(1, 'spec', 'Card')],
    detailsOpen: true,
    selectedCard: card(1, 'spec', 'Card'),
    cardDetailsLoadState: 'loading',
    commentsLoadState: 'loading',
  })
  assert.ok(loading.includes('Loading card details...'))
  assert.ok(loading.includes('Loading comments...'))

  const empty = await renderBoard({
    loadState: 'ready',
    cards: [card(1, 'spec', 'Card')],
    detailsOpen: true,
    selectedCard: {
      id: 1,
      title: 'Card',
      description: '',
      status: 'spec',
      assignee: null,
      assignee_id: null,
    },
    cardDetailsLoadState: 'ready',
    commentsLoadState: 'ready',
    comments: [],
  })
  assert.ok(empty.includes('No description'))
  assert.ok(empty.includes('Unassigned'))
  assert.ok(empty.includes('No comments yet.'))

  const errors = await renderBoard({
    loadState: 'ready',
    cards: [card(1, 'spec', 'Card')],
    detailsOpen: true,
    selectedCard: card(1, 'spec', 'Card'),
    cardDetailsLoadState: 'error',
    cardDetailsError: '<img src=x>Could not load card details.',
    commentsLoadState: 'error',
    commentsError: '<script>alert(1)</script>Could not load comments.',
  })
  assert.ok(errors.includes('role="alert"'))
  assert.ok(errors.includes('&lt;img src=x&gt;Could not load card details.'))
  assert.ok(
    errors.includes(
      '&lt;script&gt;alert(1)&lt;/script&gt;Could not load comments.',
    ),
  )
  assert.ok(!errors.includes('<img'))
  assert.ok(!errors.includes('<script>'))
})

test('renders an accessible My Cards toggle with injected identity', async () => {
  const available = await renderBoard(
    {
      currentUserId: 7,
      myCardsEnabled: true,
      loadState: 'ready',
      cards: [card(1, 'spec', 'Mine')],
    },
    { currentUserId: 7 },
  )
  assert.match(available, /<input[^>]*type="checkbox"/)
  assert.ok(!/<input[^>]*type="checkbox"[^>]*disabled/.test(available))
  assert.ok(available.includes('My Cards'))
  assert.ok(
    available.includes(
      'My Cards: showing 1 assigned card(s) for account #7.',
    ),
  )
  assert.ok(available.includes('aria-live="polite"'))
  assert.ok(available.includes('role="status"'))
  assert.ok(available.includes('aria-describedby="my-cards-status"'))

  const unavailable = await renderBoard(
    { loadState: 'ready', cards: [] },
    {},
  )
  assert.match(unavailable, /<input[^>]*type="checkbox"[^>]*disabled/)
  assert.ok(
    unavailable.includes(
      'My Cards is unavailable because your account ID could not be verified. Please sign in again.',
    ),
  )
  assert.ok(unavailable.includes('aria-describedby="my-cards-status"'))
})

test('store saves title and description edits and refreshes filtered My Cards board', async () => {
  const original = {
    id: 5,
    status: 'spec',
    title: 'Old title',
    description: 'Old description',
    assignee: null,
    assignee_id: 7,
  }
  const updated = {
    ...original,
    title: 'کارت ویرایش‌شده',
    description: 'توضیح تازه',
  }
  const { client, requests } = fakeMutationClient({
    card: original,
    updated,
    board: [updated],
  })
  const store = useFreshStore()
  store.setCurrentUserId(7)
  store.setCurrentRole('member')
  store.$patch({
    loadState: 'ready',
    cards: [original],
    myCardsEnabled: true,
  })

  await store.openCardDetails(original, client)
  store.startCardEdit()
  assert.equal(store.editOpen, true)

  const saved = await store.saveCardEdit(
    { title: '  کارت ویرایش‌شده  ', description: '  توضیح تازه  ' },
    client,
  )

  assert.equal(saved, true)
  const patchRequest = requests.find(
    (request) =>
      request.url === 'http://cards.test/cards/5' &&
      request.init.method === 'PATCH',
  )
  assert.ok(patchRequest)
  assert.deepEqual(requestBody(patchRequest), {
    title: 'کارت ویرایش‌شده',
    description: 'توضیح تازه',
  })
  assert.deepEqual(store.selectedCard, updated)
  assert.deepEqual(store.cards, [updated])
  assert.equal(store.editOpen, false)
  assert.equal(store.cardMutationState, 'idle')
  assert.equal(store.cardMutationError, '')
  assert.equal(store.myCardsEnabled, true)
  assert.equal(
    store.filterNotice,
    'My Cards: showing 1 assigned card(s) for account #7.',
  )
  assert.equal(
    requests[requests.length - 1].url,
    'http://cards.test/cards?assignee=7',
  )
})

test('store advances to the next stage and keeps selected card and My Cards coherent', async () => {
  const original = {
    id: 6,
    status: 'ready',
    title: 'Ready card',
    description: 'Move me',
    assignee: null,
    assignee_id: 7,
  }
  const updated = { ...original, status: 'in_progress' }
  const { client, requests } = fakeMutationClient({
    card: original,
    updated,
    board: [updated],
  })
  const store = useFreshStore()
  store.setCurrentUserId(7)
  store.setCurrentRole('agent')
  store.$patch({
    loadState: 'ready',
    cards: [original],
    myCardsEnabled: true,
  })

  await store.openCardDetails(original, client)
  const moved = await store.advanceCard(client)

  assert.equal(moved, true)
  const patchRequest = requests.find(
    (request) =>
      request.url === 'http://cards.test/cards/6' &&
      request.init.method === 'PATCH',
  )
  assert.ok(patchRequest)
  assert.deepEqual(requestBody(patchRequest), { status: 'in_progress' })
  assert.equal(store.selectedCard.status, 'in_progress')
  assert.deepEqual(store.cards, [updated])
  assert.equal(store.myCardsEnabled, true)
  assert.equal(
    store.filterNotice,
    'My Cards: showing 1 assigned card(s) for account #7.',
  )
  assert.equal(
    requests[requests.length - 1].url,
    'http://cards.test/cards?assignee=7',
  )
})

test('edit validation failures keep the form open and sanitize server detail', async () => {
  const original = {
    id: 8,
    status: 'spec',
    title: 'Original',
    description: 'Original description',
    assignee: null,
    assignee_id: null,
  }
  let patchAttempts = 0
  const { client, requests } = fakeMutationClient({
    card: original,
    updated: original,
    board: [original],
    patchResponse: () => {
      patchAttempts += 1
      return jsonResponse(
        {
          detail: [
            { msg: 'Title cannot be empty <b>x</b>\u0000' },
            { msg: 'Bad length' },
          ],
        },
        422,
      )
    },
  })
  const store = useFreshStore()
  store.$patch({ loadState: 'ready', cards: [original] })
  await store.openCardDetails(original, client)
  store.startCardEdit()

  assert.equal(
    await store.saveCardEdit({ title: '   ', description: 'ok' }, client),
    false,
  )
  assert.equal(patchAttempts, 0)
  assert.equal(
    store.cardMutationError,
    'Please check the title and description lengths.',
  )
  assert.equal(store.editOpen, true)
  assert.deepEqual(store.selectedCard, original)
  assert.deepEqual(store.cards, [original])
  assert.ok(!requests.some((request) => request.init.method === 'PATCH'))

  assert.equal(
    await store.saveCardEdit(
      { title: 'Valid title', description: 'Valid description' },
      client,
    ),
    false,
  )
  assert.equal(patchAttempts, 1)
  assert.equal(
    store.cardMutationError,
    'Title cannot be empty <b>x</b>; Bad length',
  )
  assert.equal(store.editOpen, true)
  assert.equal(store.cardMutationState, 'idle')
  assert.deepEqual(store.selectedCard, original)
  assert.deepEqual(store.cards, [original])
  assert.ok(
    !requests.some((request) => request.url.includes('?assignee=')),
  )
})

test('mutation server failures and network errors never expose raw exceptions', async () => {
  const original = {
    id: 9,
    status: 'spec',
    title: 'Original',
    description: 'Original description',
    assignee: null,
    assignee_id: null,
  }
  const serverStore = useFreshStore()
  const serverClient = fakeMutationClient({
    card: original,
    updated: original,
    board: [original],
    patchResponse: () =>
      jsonResponse({ detail: 'Traceback secret token=abc' }, 500),
  })
  serverStore.$patch({
    detailsOpen: true,
    selectedCard: original,
    cards: [original],
  })
  serverStore.startCardEdit()
  assert.equal(
    await serverStore.saveCardEdit(
      { title: 'Changed', description: 'Changed' },
      serverClient.client,
    ),
    false,
  )
  assert.equal(serverStore.cardMutationError, 'Could not save changes.')
  assert.ok(!serverStore.cardMutationError.includes('secret'))

  const networkClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      throw new TypeError('fetch failed: token=secret')
    },
  })
  const networkStore = useFreshStore()
  networkStore.$patch({
    detailsOpen: true,
    selectedCard: { ...original, status: 'ready' },
    cards: [original],
    currentRole: 'member',
  })
  assert.equal(await networkStore.advanceCard(networkClient), false)
  assert.equal(
    networkStore.cardMutationError,
    'Could not move the card to the next stage.',
  )
  assert.ok(!networkStore.cardMutationError.includes('secret'))
})

test('agent and server-denied transitions are blocked or sanitized without writes', async () => {
  const spec = {
    id: 10,
    status: 'spec',
    title: 'Spec card',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const memberSpec = { ...spec }
  const requests = []
  const rejectingClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      throw new Error('Unexpected request')
    },
  })
  const agentStore = useFreshStore()
  agentStore.setCurrentRole('agent')
  agentStore.$patch({
    detailsOpen: true,
    selectedCard: { ...spec },
    cards: [{ ...spec }],
  })

  assert.equal(await agentStore.advanceCard(rejectingClient), false)
  assert.equal(requests.length, 0)
  assert.equal(
    agentStore.cardMutationError,
    'Agents cannot approve specs. A human must move this card to Ready.',
  )
  assert.equal(agentStore.selectedCard.status, 'spec')

  agentStore.$patch({ selectedCard: { ...spec, status: 'review' } })
  assert.equal(await agentStore.advanceCard(rejectingClient), false)
  assert.equal(requests.length, 0)
  assert.equal(
    agentStore.cardMutationError,
    'Agents cannot move cards to Done. A human must validate and close this card.',
  )

  const memberStore = useFreshStore()
  memberStore.setCurrentRole('member')
  memberStore.setCurrentUserId(7)
  memberStore.$patch({
    detailsOpen: true,
    selectedCard: memberSpec,
    cards: [memberSpec],
    myCardsEnabled: true,
  })
  const denied = fakeMutationClient({
    card: memberSpec,
    updated: memberSpec,
    board: [memberSpec],
    patchResponse: () =>
      jsonResponse(
        { detail: 'Agents cannot approve specs or move cards to done' },
        403,
      ),
  })

  assert.equal(await memberStore.advanceCard(denied.client), false)
  const patchRequest = denied.requests.find(
    (request) => request.init.method === 'PATCH',
  )
  assert.ok(patchRequest)
  assert.deepEqual(requestBody(patchRequest), { status: 'ready' })
  assert.equal(
    memberStore.cardMutationError,
    'Agents cannot approve specs or move cards to done',
  )
  assert.equal(memberStore.cardMutationState, 'idle')
  assert.deepEqual(memberStore.selectedCard, memberSpec)
  assert.ok(
    !denied.requests.some((request) => request.url.includes('?assignee=')),
  )
})

test('terminal, unknown-role and illegal transitions make no write or surface sanitized conflict', async () => {
  const done = {
    id: 11,
    status: 'done',
    title: 'Done card',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  let requests = 0
  const countingClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      requests += 1
      throw new Error('Unexpected request')
    },
  })
  const memberStore = useFreshStore()
  memberStore.setCurrentRole('member')
  memberStore.$patch({ detailsOpen: true, selectedCard: done, cards: [done] })
  assert.equal(await memberStore.advanceCard(countingClient), false)
  assert.equal(
    memberStore.cardMutationError,
    'This card cannot move to another stage.',
  )
  assert.equal(requests, 0)

  const unknownRoleStore = useFreshStore()
  unknownRoleStore.$patch({
    detailsOpen: true,
    selectedCard: { ...done, status: 'spec' },
    cards: [done],
  })
  assert.equal(await unknownRoleStore.advanceCard(countingClient), false)
  assert.equal(
    unknownRoleStore.cardMutationError,
    'You cannot move this card to the next stage.',
  )
  assert.equal(requests, 0)

  const spec = { ...done, id: 12, status: 'spec', title: 'Spec card' }
  const conflict = fakeMutationClient({
    card: spec,
    updated: spec,
    board: [spec],
    patchResponse: () =>
      jsonResponse({ detail: 'Illegal card status transition' }, 409),
  })
  memberStore.$patch({ selectedCard: spec, cards: [spec] })
  assert.equal(await memberStore.advanceCard(conflict.client), false)
  assert.equal(
    memberStore.cardMutationError,
    'Illegal card status transition',
  )
  assert.deepEqual(memberStore.selectedCard, spec)
})

test('renders role-aware Edit and Next Stage actions', async () => {
  async function renderDetails(status, role) {
    return renderBoard(
      {
        loadState: 'ready',
        cards: [card(1, status, 'Card')],
        detailsOpen: true,
        selectedCard: {
          id: 1,
          title: 'Card',
          description: '',
          status,
          assignee: null,
          assignee_id: null,
        },
        cardDetailsLoadState: 'ready',
        commentsLoadState: 'ready',
        comments: [],
      },
      role === undefined ? {} : { currentRole: role },
    )
  }

  const memberSpec = await renderDetails('spec', 'member')
  assert.ok(memberSpec.includes('>Edit</button>'))
  assert.ok(memberSpec.includes('>Next Stage</button>'))
  assert.ok(!memberSpec.includes('Delete'))
  assert.ok(memberSpec.includes('>Add Comment</button>'))
  assert.ok(memberSpec.includes('>Save Assignment</button>'))

  const adminReady = await renderDetails('ready', 'admin')
  assert.ok(adminReady.includes('>Next Stage</button>'))
  assert.ok(adminReady.includes('>Delete</button>'))
  assert.ok((await renderDetails('done', 'member')).includes('>Next Stage</button>'))
  assert.ok(!(await renderDetails('done', 'member')).includes('Delete'))

  const agentSpec = await renderDetails('spec', 'agent')
  assert.ok(agentSpec.includes('>Edit</button>'))
  assert.ok(!agentSpec.includes('Next Stage'))
  assert.ok(!agentSpec.includes('Delete'))

  assert.ok(!(await renderDetails('review', 'agent')).includes('Next Stage'))
  assert.ok((await renderDetails('ready', 'agent')).includes('>Next Stage</button>'))
  assert.ok(
    (await renderDetails('in_progress', 'agent')).includes('>Next Stage</button>'),
  )
  assert.ok(!(await renderDetails('spec', undefined)).includes('Next Stage'))
})

test('renders the edit form with Persian values and escapes mutation errors', async () => {
  const html = await renderBoard(
    {
      loadState: 'ready',
      cards: [card(1, 'spec', 'Board card')],
      detailsOpen: true,
      editOpen: true,
      cardMutationError: '<img src=x onerror=alert(1)>',
      selectedCard: {
        id: 7,
        title: 'عنوان فارسی',
        description: 'توضیح <script>alert(1)</script>',
        status: 'spec',
        assignee: null,
        assignee_id: null,
      },
      cardDetailsLoadState: 'ready',
      commentsLoadState: 'ready',
      comments: [],
    },
    { currentRole: 'member' },
  )

  assert.ok(html.includes('id="edit-card-title"'))
  assert.ok(html.includes('value="عنوان فارسی"'))
  assert.ok(html.includes('dir="auto"'))
  assert.ok(html.includes('id="edit-card-description"'))
  assert.ok(html.includes('توضیح &lt;script&gt;alert(1)&lt;/script&gt;'))
  assert.ok(html.includes('>Save Changes</button>'))
  assert.ok(html.includes('>Cancel</button>'))
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(!html.includes('<img'))
  assert.ok(!html.includes('<script>'))
  assert.ok(!html.includes('Next Stage'))
  assert.ok(!html.includes('Delete'))
  assert.ok(html.includes('>Add Comment</button>'))
})

test('admin deletion removes the card, closes details and preserves My Cards', async () => {
  const original = {
    id: 21,
    status: 'spec',
    title: 'Delete me',
    description: '',
    assignee: null,
    assignee_id: 7,
  }
  const remaining = {
    id: 22,
    status: 'ready',
    title: 'Keep me',
    description: '',
    assignee: null,
    assignee_id: 7,
  }
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards/21' && method === 'GET') {
        return jsonResponse(original)
      }
      if (
        target === 'http://cards.test/cards/21/comments' &&
        method === 'GET'
      ) {
        return jsonResponse([])
      }
      if (target === 'http://cards.test/cards/21' && method === 'DELETE') {
        return new Response(null, { status: 204 })
      }
      if (
        target === 'http://cards.test/cards?assignee=7' &&
        method === 'GET'
      ) {
        return jsonResponse([remaining])
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  store.setCurrentUserId(7)
  store.setCurrentRole('admin')
  store.$patch({
    loadState: 'ready',
    cards: [original, remaining],
    myCardsEnabled: true,
  })

  await store.openCardDetails(original, client)
  const deleted = await store.deleteCard(client)

  assert.equal(deleted, true)
  const deleteRequest = requests.find(
    (request) => request.init.method === 'DELETE',
  )
  assert.ok(deleteRequest)
  assert.equal(deleteRequest.url, 'http://cards.test/cards/21')
  assert.equal(deleteRequest.init.body, undefined)
  assert.equal(store.detailsOpen, false)
  assert.equal(store.selectedCard, null)
  assert.deepEqual(store.comments, [])
  assert.deepEqual(
    store.cards.map((item) => item.id),
    [22],
  )
  assert.equal(store.myCardsEnabled, true)
  assert.equal(store.loadState, 'ready')
  assert.equal(store.cardMutationState, 'idle')
  assert.equal(store.cardMutationError, '')
  assert.equal(
    store.filterNotice,
    'My Cards: showing 1 assigned card(s) for account #7.',
  )
  assert.equal(
    requests[requests.length - 1].url,
    'http://cards.test/cards?assignee=7',
  )
})

test('non-admin deletion is refused locally without a DELETE request', async () => {
  const original = {
    id: 23,
    status: 'spec',
    title: 'Protected card',
    description: '',
    assignee: null,
    assignee_id: null,
  }

  for (const role of ['member', 'agent', null]) {
    let requests = 0
    const client = createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: async () => {
        requests += 1
        throw new Error('Unexpected request')
      },
    })
    const store = useFreshStore()
    store.setCurrentRole(role)
    store.$patch({
      detailsOpen: true,
      selectedCard: { ...original },
      cards: [{ ...original }],
      cardDetailsLoadState: 'ready',
    })

    assert.equal(await store.deleteCard(client), false)
    assert.equal(requests, 0)
    assert.equal(
      store.cardMutationError,
      'You do not have permission to delete cards.',
    )
    assert.equal(store.cardMutationState, 'idle')
    assert.equal(store.detailsOpen, true)
    assert.deepEqual(store.selectedCard, original)
    assert.deepEqual(store.cards, [original])
  }
})

test('assignment by account ID PATCHes one representation and refreshes My Cards', async () => {
  const original = {
    id: 30,
    status: 'spec',
    title: 'Assigned to me',
    description: '',
    assignee: null,
    assignee_id: 7,
  }
  const updated = { ...original, assignee_id: 4 }
  const { client, requests } = fakeMutationClient({
    card: original,
    updated,
    board: [],
  })
  const store = useFreshStore()
  store.setCurrentUserId(7)
  store.setCurrentRole('member')
  store.$patch({
    loadState: 'ready',
    cards: [original],
    myCardsEnabled: true,
  })

  await store.openCardDetails(original, client)
  const saved = await store.saveCardAssignment(
    {
      text: '',
      accountIdRaw: '4',
      originalText: '',
      originalAccountId: 7,
    },
    client,
  )

  assert.equal(saved, true)
  const patchRequest = requests.find(
    (request) => request.init.method === 'PATCH',
  )
  assert.ok(patchRequest)
  assert.deepEqual(requestBody(patchRequest), { assignee_id: 4 })
  assert.deepEqual(store.selectedCard, updated)
  assert.deepEqual(store.cards, [])
  assert.equal(store.cardMutationState, 'idle')
  assert.equal(store.cardMutationError, '')
  assert.equal(store.myCardsEnabled, true)
  assert.equal(
    store.filterNotice,
    'My Cards: no cards are assigned to account #7.',
  )
  assert.equal(
    requests[requests.length - 1].url,
    'http://cards.test/cards?assignee=7',
  )
})

test('assignment local validation and server 422 errors stay sanitized', async () => {
  const original = {
    id: 31,
    status: 'spec',
    title: 'Validation card',
    description: '',
    assignee: 'Legacy name',
    assignee_id: null,
  }
  let patchAttempts = 0
  const { client, requests } = fakeMutationClient({
    card: original,
    updated: original,
    board: [original],
    patchResponse: () => {
      patchAttempts += 1
      return jsonResponse(
        {
          detail: [
            {
              msg: 'Assignee does not reference a known user <b>\u0000',
            },
          ],
        },
        422,
      )
    },
  })
  const store = useFreshStore()
  store.$patch({ loadState: 'ready', cards: [original] })
  await store.openCardDetails(original, client)

  assert.equal(
    await store.saveCardAssignment({ accountIdRaw: '0' }, client),
    false,
  )
  assert.equal(patchAttempts, 0)
  assert.equal(
    store.cardMutationError,
    'Account ID must be a positive whole number.',
  )

  assert.equal(
    await store.saveCardAssignment(
      { text: 'Changed name', accountIdRaw: '4' },
      client,
    ),
    false,
  )
  assert.equal(patchAttempts, 0)
  assert.equal(
    store.cardMutationError,
    "Cannot set both 'assignee' and 'assignee_id' - use one " +
      'assignment form at a time.',
  )
  assert.ok(!requests.some((request) => request.init.method === 'PATCH'))

  assert.equal(
    await store.saveCardAssignment(
      { text: 'Legacy name', accountIdRaw: '999' },
      client,
    ),
    false,
  )
  assert.equal(patchAttempts, 1)
  assert.equal(
    store.cardMutationError,
    'Assignee does not reference a known user <b>',
  )
  assert.equal(store.cardMutationState, 'idle')
  assert.deepEqual(store.selectedCard, original)
  assert.deepEqual(store.cards, [original])
  assert.ok(!requests.some((request) => request.url.includes('?assignee=')))
})

test('assignment removal clears identity or legacy representation and reports noop', async () => {
  const identityCard = {
    id: 32,
    status: 'spec',
    title: 'Identity card',
    description: '',
    assignee: null,
    assignee_id: 7,
  }
  const identityUpdated = { ...identityCard, assignee_id: null }
  const identitySource = fakeMutationClient({
    card: identityCard,
    updated: identityUpdated,
    board: [identityUpdated],
  })
  const identityStore = useFreshStore()
  identityStore.$patch({
    loadState: 'ready',
    detailsOpen: true,
    selectedCard: { ...identityCard },
    cards: [{ ...identityCard }],
    cardDetailsLoadState: 'ready',
  })

  assert.equal(
    await identityStore.removeCardAssignment(identitySource.client),
    true,
  )
  const identityPatch = identitySource.requests.find(
    (request) => request.init.method === 'PATCH',
  )
  assert.ok(identityPatch)
  assert.deepEqual(requestBody(identityPatch), { assignee_id: null })
  assert.deepEqual(identityStore.selectedCard, identityUpdated)
  assert.equal(identityStore.cardMutationError, '')

  const legacyCard = {
    ...identityCard,
    id: 33,
    assignee: 'نام قدیمی',
    assignee_id: null,
  }
  const legacyUpdated = { ...legacyCard, assignee: null }
  const legacySource = fakeMutationClient({
    card: legacyCard,
    updated: legacyUpdated,
    board: [legacyUpdated],
  })
  const legacyStore = useFreshStore()
  legacyStore.$patch({
    loadState: 'ready',
    detailsOpen: true,
    selectedCard: { ...legacyCard },
    cards: [{ ...legacyCard }],
    cardDetailsLoadState: 'ready',
  })

  assert.equal(await legacyStore.removeCardAssignment(legacySource.client), true)
  const legacyPatch = legacySource.requests.find(
    (request) => request.init.method === 'PATCH',
  )
  assert.ok(legacyPatch)
  assert.deepEqual(requestBody(legacyPatch), { assignee: null })

  let noRequests = 0
  const rejectClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      noRequests += 1
      throw new Error('Unexpected request')
    },
  })
  const unassigned = { ...identityCard, id: 34, assignee: null, assignee_id: null }
  const noopStore = useFreshStore()
  noopStore.$patch({
    detailsOpen: true,
    selectedCard: unassigned,
    cards: [unassigned],
  })
  assert.equal(await noopStore.removeCardAssignment(rejectClient), false)
  assert.equal(noRequests, 0)
  assert.equal(noopStore.cardMutationError, 'This card is already unassigned.')
  assert.deepEqual(noopStore.selectedCard, unassigned)
})

test('assign to me uses only the verified identity and refuses unavailable identity', async () => {
  const original = {
    id: 35,
    status: 'spec',
    title: 'Assign me',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const updated = { ...original, assignee_id: 7 }
  const { client, requests } = fakeMutationClient({
    card: original,
    updated,
    board: [updated],
  })
  const store = useFreshStore()
  store.setCurrentUserId(7)
  store.$patch({
    loadState: 'ready',
    cards: [original],
    myCardsEnabled: true,
  })

  await store.openCardDetails(original, client)
  assert.equal(await store.assignCardToMe(client), true)
  const patchRequest = requests.find(
    (request) => request.init.method === 'PATCH',
  )
  assert.ok(patchRequest)
  assert.deepEqual(requestBody(patchRequest), { assignee_id: 7 })
  assert.deepEqual(store.selectedCard, updated)
  assert.deepEqual(store.cards, [updated])

  let noRequests = 0
  const rejectClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      noRequests += 1
      throw new Error('Unexpected request')
    },
  })
  const unavailableStore = useFreshStore()
  unavailableStore.$patch({
    detailsOpen: true,
    selectedCard: { ...original },
    cards: [{ ...original }],
  })
  assert.equal(await unavailableStore.assignCardToMe(rejectClient), false)
  assert.equal(noRequests, 0)
  assert.equal(
    unavailableStore.cardMutationError,
    'Your verified account identity is unavailable. Please sign in again.',
  )
  assert.deepEqual(unavailableStore.selectedCard, original)
})

test('comment creation posts text and refreshes the existing comments list', async () => {
  const original = {
    id: 40,
    status: 'spec',
    title: 'Comment card',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const existing = { id: 1, card_id: 40, author: 'مریم', text: 'قبلی' }
  const created = { id: 2, card_id: 40, author: 'علی', text: 'نظر تازه' }
  const requests = []
  let commentGets = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards/40' && method === 'GET') {
        return jsonResponse(original)
      }
      if (
        target === 'http://cards.test/cards/40/comments' &&
        method === 'GET'
      ) {
        commentGets += 1
        return jsonResponse(commentGets === 1 ? [existing] : [existing, created])
      }
      if (
        target === 'http://cards.test/cards/40/comments' &&
        method === 'POST'
      ) {
        return jsonResponse(created, 201)
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  await store.openCardDetails(original, client)

  assert.equal(await store.createComment('  نظر تازه  ', client), true)
  const postRequest = requests.find(
    (request) => request.init.method === 'POST',
  )
  assert.ok(postRequest)
  assert.equal(postRequest.url, 'http://cards.test/cards/40/comments')
  assert.deepEqual(requestBody(postRequest), { text: 'نظر تازه' })
  assert.equal(commentGets, 2)
  assert.deepEqual(store.comments, [existing, created])
  assert.equal(store.commentsLoadState, 'ready')
  assert.equal(store.commentsError, '')
  assert.equal(store.commentMutationState, 'idle')
  assert.equal(store.commentMutationError, '')
})

test('comment creation keeps the returned comment when refresh fails', async () => {
  const original = {
    id: 41,
    status: 'spec',
    title: 'Fallback comments',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const existing = { id: 1, card_id: 41, author: 'Existing', text: 'Old' }
  const created = { id: 2, card_id: 41, author: 'Me', text: 'New' }
  let commentGets = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'

      if (target === 'http://cards.test/cards/41' && method === 'GET') {
        return jsonResponse(original)
      }
      if (
        target === 'http://cards.test/cards/41/comments' &&
        method === 'GET'
      ) {
        commentGets += 1
        if (commentGets === 1) {
          return jsonResponse([existing])
        }
        return jsonResponse({ detail: 'Could not load comments.' }, 500)
      }
      if (
        target === 'http://cards.test/cards/41/comments' &&
        method === 'POST'
      ) {
        return jsonResponse(created, 201)
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  await store.openCardDetails(original, client)

  assert.equal(await store.createComment('New', client), true)
  assert.deepEqual(store.comments, [existing, created])
  assert.equal(store.commentsLoadState, 'ready')
  assert.equal(store.commentMutationState, 'idle')
  assert.equal(store.commentMutationError, '')
})

test('comment validation and server errors never expose raw exceptions', async () => {
  const original = {
    id: 42,
    status: 'spec',
    title: 'Comment errors',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  let postAttempts = 0
  const validationClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      if (target === 'http://cards.test/cards/42' && method === 'GET') {
        return jsonResponse(original)
      }
      if (
        target === 'http://cards.test/cards/42/comments' &&
        method === 'GET'
      ) {
        return jsonResponse([])
      }
      if (
        target === 'http://cards.test/cards/42/comments' &&
        method === 'POST'
      ) {
        postAttempts += 1
        return jsonResponse(
          {
            detail: [
              {
                msg:
                  'Text cannot be empty or contain only invisible ' +
                  'characters <b>\u0000',
              },
            ],
          },
          422,
        )
      }
      throw new Error('Unexpected request')
    },
  })
  const store = useFreshStore()
  await store.openCardDetails(original, validationClient)

  assert.equal(await store.createComment('   ', validationClient), false)
  assert.equal(postAttempts, 0)
  assert.equal(store.commentMutationError, 'Please enter a comment.')
  assert.equal(store.commentMutationState, 'idle')

  assert.equal(await store.createComment('<b>bad</b>', validationClient), false)
  assert.equal(postAttempts, 1)
  assert.equal(
    store.commentMutationError,
    'Text cannot be empty or contain only invisible characters <b>',
  )
  assert.equal(store.commentMutationState, 'idle')
  assert.deepEqual(store.comments, [])

  const serverClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      if (target === 'http://cards.test/cards/42' && method === 'GET') {
        return jsonResponse(original)
      }
      if (
        target === 'http://cards.test/cards/42/comments' &&
        method === 'GET'
      ) {
        return jsonResponse([])
      }
      if (
        target === 'http://cards.test/cards/42/comments' &&
        method === 'POST'
      ) {
        return jsonResponse({ detail: 'Traceback secret token=abc' }, 500)
      }
      throw new Error('Unexpected request')
    },
  })
  const serverStore = useFreshStore()
  await serverStore.openCardDetails(original, serverClient)
  assert.equal(await serverStore.createComment('Valid', serverClient), false)
  assert.equal(
    serverStore.commentMutationError,
    'Could not add the comment.',
  )
  assert.ok(!serverStore.commentMutationError.includes('secret'))

  const networkClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      throw new TypeError('fetch failed: token=secret')
    },
  })
  const networkStore = useFreshStore()
  networkStore.$patch({
    detailsOpen: true,
    selectedCard: original,
    cards: [original],
    commentsLoadState: 'ready',
  })
  assert.equal(await networkStore.createComment('Valid', networkClient), false)
  assert.equal(
    networkStore.commentMutationError,
    'The connection was lost after the request was sent. ' +
      'The comment may already have been added. ' +
      'Check the comments before trying again.',
  )
  assert.equal(networkStore.commentAmbiguous, true)
  assert.equal(networkStore.commentAmbiguityAcknowledged, false)
  assert.ok(!networkStore.commentMutationError.includes('secret'))
  assert.equal(serverStore.commentAmbiguous, false)
  assert.equal(store.commentAmbiguous, false)
})

test('ambiguous comment failures block retries until explicitly acknowledged', async () => {
  const original = {
    id: 43,
    status: 'spec',
    title: 'Ambiguous comment card',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const created = { id: 2, card_id: 43, author: 'Me', text: 'Retry comment' }
  let postCount = 0
  let commentsGetCount = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      if (target === 'http://cards.test/cards/43' && method === 'GET') {
        return jsonResponse(original)
      }
      if (target === 'http://cards.test/cards/43/comments' && method === 'GET') {
        commentsGetCount += 1
        return jsonResponse(commentsGetCount === 1 ? [] : [created])
      }
      if (
        target === 'http://cards.test/cards/43/comments' &&
        method === 'POST'
      ) {
        postCount += 1
        if (postCount === 1) {
          throw new TypeError('socket lost token=secret')
        }
        return jsonResponse(created, 201)
      }
      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  await store.openCardDetails(original, client)

  assert.equal(await store.createComment('Retry comment', client), false)
  assert.equal(postCount, 1)
  assert.equal(store.commentAmbiguous, true)
  assert.equal(store.commentAmbiguityAcknowledged, false)
  assert.ok(!store.commentMutationError.includes('secret'))

  assert.equal(await store.createComment('Retry comment', client), false)
  assert.equal(postCount, 1)
  store.acknowledgeCommentAmbiguity(false)
  assert.equal(await store.createComment('Retry comment', client), false)
  assert.equal(postCount, 1)

  store.acknowledgeCommentAmbiguity(true)
  assert.equal(await store.createComment('Retry comment', client), true)
  assert.equal(postCount, 2)
  assert.equal(store.commentAmbiguous, false)
  assert.equal(store.commentAmbiguityAcknowledged, false)
  assert.equal(store.commentMutationError, '')
  assert.deepEqual(store.comments, [created])
})

test('delete errors keep the card and modal intact with sanitized messages', async () => {
  const original = {
    id: 36,
    status: 'spec',
    title: 'Delete error',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const makeClient = (responseFactory) =>
    createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: async (url, init) => {
        const target = String(url)
        const method = init.method ?? 'GET'
        if (target === 'http://cards.test/cards/36' && method === 'GET') {
          return jsonResponse(original)
        }
        if (
          target === 'http://cards.test/cards/36/comments' &&
          method === 'GET'
        ) {
          return jsonResponse([])
        }
        if (target === 'http://cards.test/cards/36' && method === 'DELETE') {
          return responseFactory()
        }
        throw new Error(`Unexpected request: ${method} ${target}`)
      },
    })
  const serverStore = useFreshStore()
  serverStore.setCurrentRole('admin')
  serverStore.$patch({ cards: [original] })
  const serverClient = makeClient(() =>
    jsonResponse({ detail: 'Traceback secret token=abc' }, 500),
  )
  await serverStore.openCardDetails(original, serverClient)
  assert.equal(await serverStore.deleteCard(serverClient), false)
  assert.equal(serverStore.cardMutationError, 'Could not delete the card.')
  assert.ok(!serverStore.cardMutationError.includes('secret'))
  assert.equal(serverStore.cardMutationState, 'idle')
  assert.equal(serverStore.detailsOpen, true)
  assert.deepEqual(serverStore.selectedCard, original)
  assert.deepEqual(serverStore.cards, [original])

  const deniedStore = useFreshStore()
  deniedStore.setCurrentRole('admin')
  deniedStore.$patch({ cards: [original] })
  const deniedClient = makeClient(() =>
    jsonResponse({ detail: 'Card not found <i>x</i>' }, 404),
  )
  await deniedStore.openCardDetails(original, deniedClient)
  assert.equal(await deniedStore.deleteCard(deniedClient), false)
  assert.equal(
    deniedStore.cardMutationError,
    'Card not found <i>x</i>',
  )
  assert.equal(deniedStore.detailsOpen, true)
  assert.deepEqual(deniedStore.selectedCard, original)
})

test('renders admin-only Delete, assignment controls and escaped comment states', async () => {
  const basePatch = {
    loadState: 'ready',
    cards: [card(1, 'spec', 'Board card')],
    detailsOpen: true,
    selectedCard: {
      id: 7,
      title: 'عنوان فارسی',
      description: 'توضیح',
      status: 'spec',
      assignee: 'نام قدیمی',
      assignee_id: 4,
    },
    cardDetailsLoadState: 'ready',
    commentsLoadState: 'ready',
    comments: [],
  }

  const admin = await renderBoard(basePatch, {
    currentRole: 'admin',
    currentUserId: 4,
  })
  assert.ok(admin.includes('>Delete</button>'))
  assert.ok(admin.includes('id="delete-card-btn"'))
  assert.ok(admin.includes('id="assignee-input"'))
  assert.ok(admin.includes('id="assignee-id-input"'))
  assert.ok(admin.includes('>Save Assignment</button>'))
  assert.ok(admin.includes('>Assign to me</button>'))
  assert.ok(admin.includes('>Remove Assignment</button>'))
  assert.ok(admin.includes('id="comment-text"'))
  assert.ok(admin.includes('>Add Comment</button>'))
  assert.ok(admin.includes('value="نام قدیمی"'))
  assert.ok(admin.includes('value="4"'))

  const member = await renderBoard(basePatch, { currentRole: 'member' })
  assert.ok(!member.includes('Delete'))
  assert.ok(member.includes('>Save Assignment</button>'))
  assert.ok(member.includes('>Add Comment</button>'))

  const agent = await renderBoard(basePatch, { currentRole: 'agent' })
  assert.ok(!agent.includes('Delete'))
  assert.ok(agent.includes('>Add Comment</button>'))

  const saving = await renderBoard(
    {
      ...basePatch,
      commentMutationState: 'saving',
      commentMutationError: '<img src=x onerror=alert(1)>',
    },
    { currentRole: 'member' },
  )
  assert.ok(saving.includes('>Adding...</button>'))
  assert.ok(saving.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(!saving.includes('<img'))

  const ambiguousWarning =
    'The connection was lost after the request was sent. ' +
    'The comment may already have been added. ' +
    'Check the comments before trying again.'
  const ambiguous = await renderBoard(
    {
      ...basePatch,
      commentMutationError: ambiguousWarning,
      commentAmbiguous: true,
      commentAmbiguityAcknowledged: false,
    },
    { currentRole: 'member' },
  )
  assert.ok(ambiguous.includes(ambiguousWarning))
  assert.ok(ambiguous.includes('id="comment-ambiguous-ack"'))
  assert.ok(
    ambiguous.includes(
      'I understand the comment may already exist and want to try again',
    ),
  )
  const ambiguousButton =
    ambiguous.match(/<button[^>]*id="add-comment-btn"[^>]*>/)?.[0] ?? ''
  assert.ok(/\bdisabled\b/.test(ambiguousButton))

  const ambiguousAcknowledged = await renderBoard(
    {
      ...basePatch,
      commentMutationError: ambiguousWarning,
      commentAmbiguous: true,
      commentAmbiguityAcknowledged: true,
    },
    { currentRole: 'member' },
  )
  const acknowledgedButton =
    ambiguousAcknowledged.match(
      /<button[^>]*id="add-comment-btn"[^>]*>/,
    )?.[0] ?? ''
  assert.ok(!/\bdisabled\b/.test(acknowledgedButton))
})

test('store creates a card through typed POST /cards, refreshes All Cards and announces success', async () => {
  const existing = {
    id: 1,
    status: 'spec',
    title: 'Existing',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const created = {
    id: 2,
    status: 'spec',
    title: 'کارت جدید\u200c',
    description: 'توضیح فارسی\u200c',
    assignee: null,
    assignee_id: null,
  }
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards' && method === 'POST') {
        return jsonResponse(created, 201)
      }
      if (target === 'http://cards.test/cards' && method === 'GET') {
        return jsonResponse([existing, created])
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  store.$patch({ loadState: 'ready', cards: [existing] })
  store.openCreateCard()

  assert.equal(store.createOpen, true)
  const ok = await store.createCard(
    {
      title: '  کارت جدید\u200c  ',
      description: '  توضیح فارسی\u200c  ',
    },
    client,
  )

  assert.equal(ok, true)
  assert.deepEqual(
    requests.map((request) => [request.init.method ?? 'GET', request.url]),
    [
      ['POST', 'http://cards.test/cards'],
      ['GET', 'http://cards.test/cards'],
    ],
  )
  const payload = requestBody(requests[0])
  assert.deepEqual(payload, {
    title: 'کارت جدید\u200c',
    description: 'توضیح فارسی\u200c',
  })
  assert.deepEqual(Object.keys(payload).sort(), ['description', 'title'])
  assert.equal(store.createOpen, false)
  assert.equal(store.createMutationState, 'idle')
  assert.equal(store.createError, '')
  assert.equal(store.createSuccessMessage, 'Card created.')
  assert.deepEqual(
    store.cards.map((item) => item.id),
    [1, 2],
  )
  assert.equal(store.myCardsEnabled, false)
})

test('successful creation refreshes My Cards with the active filter intact', async () => {
  const mine = {
    id: 3,
    status: 'spec',
    title: 'Mine',
    description: '',
    assignee: null,
    assignee_id: 7,
  }
  const created = {
    id: 4,
    status: 'spec',
    title: 'Unassigned new',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards' && method === 'POST') {
        return jsonResponse(created, 201)
      }
      if (
        target === 'http://cards.test/cards?assignee=7' &&
        method === 'GET'
      ) {
        return jsonResponse([mine])
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  store.setCurrentUserId(7)
  store.$patch({
    loadState: 'ready',
    cards: [mine],
    myCardsEnabled: true,
  })
  store.openCreateCard()

  assert.equal(
    await store.createCard({ title: 'Unassigned new', description: '' }, client),
    true,
  )

  const getRequests = requests.filter(
    (request) => (request.init.method ?? 'GET') === 'GET',
  )
  assert.equal(getRequests.length, 1)
  assert.equal(getRequests[0].url, 'http://cards.test/cards?assignee=7')
  assert.equal(store.myCardsEnabled, true)
  assert.deepEqual(
    store.cards.map((item) => item.id),
    [3],
  )
  assert.equal(
    store.filterNotice,
    'My Cards: showing 1 assigned card(s) for account #7.',
  )
  assert.equal(store.createSuccessMessage, 'Card created.')
})

test('create validation failures keep the form open and make no request', async () => {
  let requests = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      requests += 1
      throw new Error('Unexpected request')
    },
  })
  const store = useFreshStore()
  store.$patch({ loadState: 'ready', cards: [] })
  store.openCreateCard()

  assert.equal(
    await store.createCard({ title: '   ', description: 'ok' }, client),
    false,
  )
  assert.equal(requests, 0)
  assert.equal(store.createOpen, true)
  assert.equal(store.createMutationState, 'idle')
  assert.equal(
    store.createError,
    'Please check the title and description lengths.',
  )
  assert.equal(store.createErrorField, 'title')
  assert.equal(store.createSuccessMessage, '')

  assert.equal(
    await store.createCard(
      { title: 'Valid', description: 'y'.repeat(1001) },
      client,
    ),
    false,
  )
  assert.equal(requests, 0)
  assert.equal(store.createErrorField, 'description')
  assert.equal(store.cards.length, 0)
})

test('concurrent create calls send one POST and closing is blocked while saving', async () => {
  const created = {
    id: 5,
    status: 'spec',
    title: 'Once',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  let postCount = 0
  let getCount = 0
  let releasePost
  const pendingPost = new Promise((resolve) => {
    releasePost = resolve
  })
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      if (target === 'http://cards.test/cards' && method === 'POST') {
        postCount += 1
        return pendingPost
      }
      if (target === 'http://cards.test/cards' && method === 'GET') {
        getCount += 1
        return jsonResponse([created])
      }
      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  store.$patch({ loadState: 'ready', cards: [] })
  store.openCreateCard()

  const first = store.createCard({ title: 'Once', description: '' }, client)
  assert.equal(store.createMutationState, 'saving')
  store.closeCreateCard()
  assert.equal(store.createOpen, true)

  const second = await store.createCard(
    { title: 'Again', description: '' },
    client,
  )
  assert.equal(second, false)
  assert.equal(postCount, 1)

  releasePost(jsonResponse(created, 201))
  assert.equal(await first, true)
  assert.equal(postCount, 1)
  assert.equal(getCount, 1)
  assert.equal(store.createMutationState, 'idle')
})

test('creation supports admin, member and agent roles without a local admin gate', async () => {
  for (const role of ['admin', 'member', 'agent']) {
    const created = {
      id: 6,
      status: 'spec',
      title: `Role ${role}`,
      description: '',
      assignee: null,
      assignee_id: null,
    }
    let posted = false
    const client = createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: async (url, init) => {
        const target = String(url)
        const method = init.method ?? 'GET'
        if (target === 'http://cards.test/cards' && method === 'POST') {
          posted = true
          return jsonResponse(created, 201)
        }
        if (target === 'http://cards.test/cards' && method === 'GET') {
          return jsonResponse([created])
        }
        throw new Error(`Unexpected request: ${method} ${target}`)
      },
    })
    const store = useFreshStore()
    store.setCurrentRole(role)
    store.$patch({ loadState: 'ready', cards: [] })
    store.openCreateCard()

    assert.equal(
      await store.createCard({ title: `Role ${role}`, description: '' }, client),
      true,
    )
    assert.equal(posted, true)
    assert.equal(store.createSuccessMessage, 'Card created.')
  }
})

test('creation surfaces sanitized server validation, permission and transport errors', async () => {
  const existing = {
    id: 7,
    status: 'spec',
    title: 'Existing',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  const makeClient = (postResponse, onGet) =>
    createApiClient({
      baseUrl: 'http://cards.test',
      fetchImpl: async (url, init) => {
        const target = String(url)
        const method = init.method ?? 'GET'
        if (target === 'http://cards.test/cards' && method === 'POST') {
          return postResponse()
        }
        if (target === 'http://cards.test/cards' && method === 'GET') {
          onGet?.()
          return jsonResponse([])
        }
        throw new Error(`Unexpected request: ${method} ${target}`)
      },
    })

  const validationStore = useFreshStore()
  validationStore.$patch({ loadState: 'ready', cards: [existing] })
  validationStore.openCreateCard()
  let validationGets = 0
  const validationClient = makeClient(
    () =>
      jsonResponse(
        {
          detail: [
            { msg: 'Text cannot be empty <b>\u0000' },
            { msg: 'Bad length' },
          ],
        },
        422,
      ),
    () => {
      validationGets += 1
    },
  )
  assert.equal(
    await validationStore.createCard(
      { title: 'Valid', description: '' },
      validationClient,
    ),
    false,
  )
  assert.equal(
    validationStore.createError,
    'Text cannot be empty <b>; Bad length',
  )
  assert.equal(validationStore.createOpen, true)
  assert.equal(validationStore.createMutationState, 'idle')
  assert.equal(validationStore.createSuccessMessage, '')
  assert.equal(validationGets, 0)
  assert.deepEqual(validationStore.cards, [existing])

  const permissionStore = useFreshStore()
  permissionStore.$patch({ loadState: 'ready', cards: [existing] })
  permissionStore.openCreateCard()
  let permissionGets = 0
  const permissionClient = makeClient(
    () => jsonResponse({ detail: 'Sign in required <i>x</i>' }, 403),
    () => {
      permissionGets += 1
    },
  )
  assert.equal(
    await permissionStore.createCard(
      { title: 'Valid', description: '' },
      permissionClient,
    ),
    false,
  )
  assert.equal(permissionStore.createError, 'Sign in required <i>x</i>')
  assert.equal(permissionStore.createOpen, true)
  assert.equal(permissionGets, 0)
  assert.deepEqual(permissionStore.cards, [existing])

  const serverStore = useFreshStore()
  serverStore.$patch({ loadState: 'ready', cards: [existing] })
  serverStore.openCreateCard()
  const serverClient = makeClient(() =>
    jsonResponse({ detail: 'Traceback secret token=abc' }, 500),
  )
  assert.equal(
    await serverStore.createCard({ title: 'Valid', description: '' }, serverClient),
    false,
  )
  assert.equal(serverStore.createError, 'Could not create the card.')
  assert.ok(!serverStore.createError.includes('secret'))

  const networkClient = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async () => {
      throw new TypeError('fetch failed: token=secret')
    },
  })
  const networkStore = useFreshStore()
  networkStore.$patch({ loadState: 'ready', cards: [existing] })
  networkStore.openCreateCard()
  assert.equal(
    await networkStore.createCard(
      { title: 'Valid', description: '' },
      networkClient,
    ),
    false,
  )
  assert.equal(
    networkStore.createError,
    'The connection was lost after the request was sent. ' +
      'The card may already have been created. ' +
      'Check the board before trying again.',
  )
  assert.equal(networkStore.createAmbiguous, true)
  assert.equal(networkStore.createAmbiguityAcknowledged, false)
  assert.ok(!networkStore.createError.includes('secret'))
  assert.equal(validationStore.createAmbiguous, false)
  assert.equal(permissionStore.createAmbiguous, false)
  assert.equal(serverStore.createAmbiguous, false)
})

test('ambiguous create failures block duplicate submissions until explicitly acknowledged', async () => {
  const created = {
    id: 9,
    status: 'spec',
    title: 'Ambiguous card',
    description: '',
    assignee: null,
    assignee_id: null,
  }
  let postCount = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      if (target === 'http://cards.test/cards' && method === 'POST') {
        postCount += 1
        if (postCount === 1) {
          throw new TypeError('socket lost token=secret')
        }
        return jsonResponse(created, 201)
      }
      if (target === 'http://cards.test/cards' && method === 'GET') {
        return jsonResponse([created])
      }
      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const store = useFreshStore()
  store.$patch({ loadState: 'ready', cards: [] })
  store.openCreateCard()

  assert.equal(
    await store.createCard({ title: 'Ambiguous card', description: '' }, client),
    false,
  )
  assert.equal(postCount, 1)
  assert.equal(store.createAmbiguous, true)
  assert.equal(store.createAmbiguityAcknowledged, false)
  assert.ok(!store.createError.includes('secret'))

  assert.equal(
    await store.createCard({ title: 'Ambiguous card', description: '' }, client),
    false,
  )
  assert.equal(postCount, 1)
  store.acknowledgeCreateAmbiguity(false)
  assert.equal(
    await store.createCard({ title: 'Ambiguous card', description: '' }, client),
    false,
  )
  assert.equal(postCount, 1)

  store.acknowledgeCreateAmbiguity(true)
  assert.equal(
    await store.createCard({ title: 'Ambiguous card', description: '' }, client),
    true,
  )
  assert.equal(postCount, 2)
  assert.equal(store.createOpen, false)
  assert.equal(store.createAmbiguous, false)
  assert.equal(store.createAmbiguityAcknowledged, false)
  assert.equal(store.createError, '')
  assert.equal(store.createSuccessMessage, 'Card created.')
})

test('ambiguous create warning renders an acknowledgement checkbox and disabled submit', async () => {
  const warning =
    'The connection was lost after the request was sent. ' +
    'The card may already have been created. ' +
    'Check the board before trying again.'
  const blocked = await renderBoard({
    loadState: 'ready',
    cards: [],
    createOpen: true,
    createError: warning,
    createAmbiguous: true,
    createAmbiguityAcknowledged: false,
  })
  assert.ok(blocked.includes(warning))
  assert.ok(blocked.includes('id="create-card-ambiguous-ack"'))
  assert.ok(
    blocked.includes(
      'I understand the card may already exist and want to try again',
    ),
  )
  const blockedButton =
    blocked.match(
      /<button[^>]*type="submit"[^>]*>Create Card<\/button>/,
    )?.[0] ?? ''
  assert.ok(/\bdisabled\b/.test(blockedButton))
  assert.doesNotMatch(
    blocked,
    /<input[^>]*id="create-card-ambiguous-ack"[^>]*\bchecked\b/,
  )

  const acknowledged = await renderBoard({
    loadState: 'ready',
    cards: [],
    createOpen: true,
    createError: warning,
    createAmbiguous: true,
    createAmbiguityAcknowledged: true,
  })
  const acknowledgedButton =
    acknowledged.match(
      /<button[^>]*type="submit"[^>]*>Create Card<\/button>/,
    )?.[0] ?? ''
  assert.ok(!/\bdisabled\b/.test(acknowledgedButton))
  assert.match(
    acknowledged,
    /<input[^>]*id="create-card-ambiguous-ack"[^>]*\bchecked\b/,
  )
})

test('create modal open and close reset feedback and refuse closing while saving', () => {
  const store = useFreshStore()
  store.$patch({
    createSuccessMessage: 'Card created.',
    createError: 'Old error',
    createErrorField: 'title',
  })

  store.openCreateCard()
  assert.equal(store.createOpen, true)
  assert.equal(store.createError, '')
  assert.equal(store.createErrorField, null)
  assert.equal(store.createSuccessMessage, '')

  store.$patch({ createMutationState: 'saving' })
  store.closeCreateCard()
  assert.equal(store.createOpen, true)

  store.$patch({ createMutationState: 'idle' })
  store.closeCreateCard()
  assert.equal(store.createOpen, false)
})

test('renders an accessible Create Card control, modal form and success/error feedback', async () => {
  const board = await renderBoard({ loadState: 'ready', cards: [] })
  assert.ok(board.includes('>Create Card</button>'))
  assert.ok(board.includes('aria-haspopup="dialog"'))
  assert.ok(!board.includes('role="dialog"'))

  const html = await renderBoard({
    loadState: 'ready',
    cards: [],
    createOpen: true,
    createMutationState: 'idle',
    createError: '<img src=x onerror=alert(1)>',
    createErrorField: 'title',
  })
  assert.ok(html.includes('role="dialog"'))
  assert.ok(html.includes('aria-modal="true"'))
  assert.ok(html.includes('aria-labelledby="create-card-modal-title"'))
  assert.ok(html.includes('id="create-card-modal-title"'))
  assert.ok(html.includes('>Create New Card</h2>'))
  assert.ok(html.includes('<label for="create-card-title">Title</label>'))
  assert.ok(
    html.includes('<label for="create-card-description">Description</label>'),
  )
  const titleInput =
    html.match(/<input[^>]*id="create-card-title"[^>]*>/)?.[0] ?? ''
  assert.ok(titleInput.includes('type="text"'))
  assert.ok(titleInput.includes('dir="auto"'))
  assert.ok(titleInput.includes('maxlength="100"'))
  assert.ok(/\brequired\b/.test(titleInput))
  assert.ok(/\bautofocus\b/.test(titleInput))
  assert.ok(titleInput.includes('aria-invalid="true"'))
  assert.ok(titleInput.includes('aria-describedby="create-card-error"'))
  const description =
    html.match(/<textarea[^>]*id="create-card-description"[^>]*>/)?.[0] ?? ''
  assert.ok(description.includes('dir="auto"'))
  assert.ok(description.includes('maxlength="1000"'))
  assert.ok(!html.includes('create-card-status'))
  assert.ok(!html.includes('create-card-assignee'))
  assert.ok(html.includes('role="alert"'))
  assert.ok(html.includes('tabindex="-1"'))
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(!html.includes('<img'))
  assert.ok(html.includes('>Cancel</button>'))
  assert.ok(html.includes('>Create Card</button>'))

  const saving = await renderBoard({
    loadState: 'ready',
    cards: [],
    createOpen: true,
    createMutationState: 'saving',
  })
  assert.ok(saving.includes('aria-busy="true"'))
  assert.ok(saving.includes('>Creating...</button>'))
  assert.match(
    saving,
    /<input[^>]*id="create-card-title"[^>]*\bdisabled\b/,
  )
  assert.match(
    saving,
    /<textarea[^>]*id="create-card-description"[^>]*\bdisabled\b/,
  )
  assert.match(saving, /<button[^>]*>Cancel<\/button>/)
  const cancelButton =
    saving.match(/<button[^>]*>Cancel<\/button>/)?.[0] ?? ''
  assert.ok(/\bdisabled\b/.test(cancelButton))
  const submitButton =
    saving.match(/<button[^>]*>Creating\.\.\.<\/button>/)?.[0] ?? ''
  assert.ok(/\bdisabled\b/.test(submitButton))

  const success = await renderBoard({
    loadState: 'ready',
    cards: [],
    createSuccessMessage: 'Card created.',
  })
  assert.ok(success.includes('role="status"'))
  assert.ok(success.includes('aria-live="polite"'))
  assert.ok(success.includes('>Card created.</p>'))
  assert.ok(!success.includes('role="dialog"'))
})
