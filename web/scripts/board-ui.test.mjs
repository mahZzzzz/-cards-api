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
      return respond()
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
