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
  assert.ok(!html.includes('Delete'))
  // No role was injected, so Next Stage stays unavailable to the view.
  assert.ok(!html.includes('Next Stage'))
  assert.ok(!html.includes('Add Comment'))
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
  assert.ok(!memberSpec.includes('Add Comment'))

  assert.ok((await renderDetails('ready', 'admin')).includes('>Next Stage</button>'))
  assert.ok((await renderDetails('done', 'member')).includes('>Next Stage</button>'))

  const agentSpec = await renderDetails('spec', 'agent')
  assert.ok(agentSpec.includes('>Edit</button>'))
  assert.ok(!agentSpec.includes('Next Stage'))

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
  assert.ok(!html.includes('Add Comment'))
})
