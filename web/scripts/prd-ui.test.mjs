import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { createPinia, setActivePinia } from 'pinia'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

const webRoot = fileURLToPath(new URL('..', import.meta.url))

let server
let PrdUploadPanel
let usePrdPreviewStore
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

  ;({ default: PrdUploadPanel } = await server.ssrLoadModule(
    '/src/components/PrdUploadPanel.vue',
  ))
  ;({ usePrdPreviewStore } = await server.ssrLoadModule(
    '/src/stores/prd.ts',
  ))
  ;({ useCardsStore } = await server.ssrLoadModule('/src/stores/cards.ts'))
  ;({ createApiClient } = await server.ssrLoadModule('/src/api/client.ts'))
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

function fakeClient(respond) {
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      return respond(String(url), init)
    },
  })
  return { client, requests }
}

function requestBody(request) {
  return typeof request.init.body === 'string'
    ? JSON.parse(request.init.body)
    : undefined
}

function previewCard(overrides = {}) {
  return {
    title: 'Draft card',
    goal: 'Draft goal',
    prd_section: 'Draft section',
    acceptance_criteria: ['Criterion'],
    dependencies: ['Dependency'],
    possible_duplicate: false,
    duplicate_matches: [],
    ...overrides,
  }
}

function draft(id, overrides = {}) {
  return {
    id,
    title: `Draft ${id}`,
    goal: `Goal ${id}`,
    prdSection: `Section ${id}`,
    acceptanceCriteria: [`Criterion ${id}`],
    dependencies: [],
    duplicateNotice: null,
    ...overrides,
  }
}

function duplicateNotice(title = 'Existing card', score = '0.90') {
  return {
    message: 'Possible duplicate - review before adding',
    matches: [{ title, score }],
  }
}

function useFreshStores() {
  setActivePinia(createPinia())
  return {
    prd: usePrdPreviewStore(),
    cards: useCardsStore(),
  }
}

async function renderPanel(patch) {
  setActivePinia(createPinia())
  const prd = usePrdPreviewStore()
  prd.$patch(patch)

  const app = createSSRApp(PrdUploadPanel)
  return renderToString(app)
}

test('store uploads through the typed multipart contract and maps drafts', async () => {
  const { client, requests } = fakeClient(() =>
    jsonResponse({
      cards: [
        previewCard({
          title: 'کارت فارسی\u200c',
          goal: 'هدف فارسی',
          prd_section: 'بخش اول',
          possible_duplicate: true,
          duplicate_matches: [
            { id: 7, title: 'Existing login', similarity: 0.876 },
          ],
        }),
        previewCard({ title: 'Second draft' }),
      ],
      ambiguities: ['چه کسی مالک است؟'],
    }),
  )
  const { prd } = useFreshStores()
  const file = new File(['%PDF-1.4'], 'spec.pdf', {
    type: 'application/pdf',
  })

  const ok = await prd.loadPreview(file, true, client)

  assert.equal(ok, true)
  assert.equal(requests.length, 1)
  assert.equal(
    requests[0].url,
    'http://cards.test/prd/preview?use_ocr=true',
  )
  assert.equal(requests[0].init.method, 'POST')
  assert.ok(requests[0].init.body instanceof FormData)
  assert.equal(requests[0].init.body.get('file').name, 'spec.pdf')
  assert.equal(prd.previewState, 'ready')
  assert.equal(
    prd.previewMessage,
    '2 draft cards generated successfully.',
  )
  assert.equal(prd.previewError, '')
  assert.deepEqual(
    prd.drafts.map((item) => item.title),
    ['کارت فارسی\u200c', 'Second draft'],
  )
  assert.deepEqual(prd.selectedDraftIds, [])
  assert.deepEqual(prd.ambiguities, ['چه کسی مالک است؟'])
  assert.equal(
    prd.drafts[0].duplicateNotice.matches[0].score,
    '0.88',
  )
  assert.equal(prd.createState, 'idle')
})

test('store upload errors are sanitized and leave an error state', async () => {
  const validation = fakeClient(() =>
    jsonResponse(
      {
        detail: [
          { msg: 'No extractable text <b>\u0000' },
          { msg: 'Use OCR' },
        ],
      },
      422,
    ),
  )
  const validationStore = useFreshStores().prd
  const file = new File(['%PDF-1.4'], 'scan.pdf', {
    type: 'application/pdf',
  })

  assert.equal(
    await validationStore.loadPreview(file, false, validation.client),
    false,
  )
  assert.equal(validationStore.previewState, 'error')
  assert.equal(
    validationStore.previewError,
    'No extractable text <b>; Use OCR',
  )
  assert.deepEqual(validationStore.drafts, [])

  const serverFailure = fakeClient(() =>
    jsonResponse({ detail: 'Traceback token=secret' }, 500),
  )
  const serverStore = useFreshStores().prd
  await serverStore.loadPreview(file, false, serverFailure.client)
  assert.equal(serverStore.previewState, 'error')
  assert.equal(serverStore.previewError, 'Could not generate draft cards.')
  assert.ok(!serverStore.previewError.includes('secret'))

  const networkFailure = fakeClient(() => {
    throw new TypeError('fetch failed: token=secret')
  })
  const networkStore = useFreshStores().prd
  await networkStore.loadPreview(file, false, networkFailure.client)
  assert.equal(networkStore.previewState, 'error')
  assert.equal(networkStore.previewError, 'Could not generate draft cards.')
  assert.ok(!networkStore.previewError.includes('secret'))
})

test('missing PDF reports the legacy message without a request', async () => {
  const { client, requests } = fakeClient(() => jsonResponse({}))
  const { prd } = useFreshStores()

  assert.equal(await prd.loadPreview(null, false, client), false)

  assert.equal(requests.length, 0)
  assert.equal(prd.previewState, 'error')
  assert.equal(prd.previewError, 'Please select a PDF file.')
})

test('a new preview resets selections and never blocks duplicate drafts', async () => {
  const { client } = fakeClient(() =>
    jsonResponse({
      cards: [
        previewCard({
          title: 'Duplicate draft',
          possible_duplicate: true,
          duplicate_matches: [
            { id: 1, title: 'Existing', similarity: 0.9 },
          ],
        }),
      ],
    }),
  )
  const { prd } = useFreshStores()
  prd.$patch({ selectedDraftIds: [4] })
  const file = new File(['%PDF-1.4'], 'spec.pdf', {
    type: 'application/pdf',
  })

  await prd.loadPreview(file, false, client)

  assert.deepEqual(prd.selectedDraftIds, [])
  assert.equal(prd.drafts.length, 1)
  assert.ok(prd.drafts[0].duplicateNotice)
})

test('selection toggles preserve preview order and duplicate warnings', () => {
  const { prd } = useFreshStores()
  prd.$patch({
    drafts: [
      draft(0, { duplicateNotice: duplicateNotice() }),
      draft(1),
      draft(2),
    ],
  })

  prd.toggleDraftSelection(2)
  prd.toggleDraftSelection(0)
  assert.deepEqual(prd.selectedDraftIds, [2, 0])
  assert.deepEqual(
    prd.selectedDrafts.map((item) => item.id),
    [0, 2],
  )
  assert.equal(prd.selectedCount, 2)
  assert.equal(prd.allDraftsSelected, false)
  assert.ok(prd.drafts[0].duplicateNotice)

  prd.toggleDraftSelection(0)
  assert.deepEqual(prd.selectedDraftIds, [2])
  assert.equal(prd.drafts[0].duplicateNotice.message, 'Possible duplicate - review before adding')

  prd.toggleAllDraftsSelection()
  assert.deepEqual(prd.selectedDraftIds, [0, 1, 2])
  assert.equal(prd.allDraftsSelected, true)

  prd.toggleAllDraftsSelection()
  assert.deepEqual(prd.selectedDraftIds, [])

  prd.toggleDraftSelection(99)
  assert.deepEqual(prd.selectedDraftIds, [])
})

test('selected draft creation posts in preview order and refreshes My Cards once', async () => {
  const existing = {
    id: 1,
    status: 'spec',
    title: 'Existing',
    description: '',
    assignee: null,
    assignee_id: 7,
  }
  const requests = []
  let createdId = 10
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards' && method === 'POST') {
        createdId += 1
        return jsonResponse(
          {
            id: createdId,
            status: 'spec',
            title: 'Created',
            description: '',
            assignee: null,
            assignee_id: null,
          },
          201,
        )
      }
      if (
        target === 'http://cards.test/cards?assignee=7' &&
        method === 'GET'
      ) {
        return jsonResponse([existing])
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const { prd, cards } = useFreshStores()
  cards.setCurrentUserId(7)
  cards.$patch({
    loadState: 'ready',
    cards: [existing],
    myCardsEnabled: true,
  })
  prd.$patch({
    previewState: 'ready',
    drafts: [
      draft(0, {
        title: '  کارت اول\u200c  ',
        goal: 'هدف اول',
        prdSection: 'بخش اول',
        acceptanceCriteria: ['معیار یک'],
        dependencies: ['API'],
      }),
      draft(1, {
        title: 'Second draft',
        goal: 'Second goal',
        prdSection: 'Second section',
        acceptanceCriteria: ['Second criterion'],
        dependencies: [],
      }),
    ],
    selectedDraftIds: [1, 0],
  })

  assert.equal(await prd.createSelectedDrafts(client), true)

  assert.deepEqual(
    requests.map((request) => [request.init.method ?? 'GET', request.url]),
    [
      ['POST', 'http://cards.test/cards'],
      ['POST', 'http://cards.test/cards'],
      ['GET', 'http://cards.test/cards?assignee=7'],
    ],
  )
  assert.deepEqual(requestBody(requests[0]), {
    title: 'کارت اول\u200c',
    description:
      'Goal: هدف اول\n\n' +
      'Acceptance Criteria:\n- معیار یک\n\n' +
      'Dependencies: API\n' +
      'Source: بخش اول',
  })
  assert.deepEqual(requestBody(requests[1]), {
    title: 'Second draft',
    description:
      'Goal: Second goal\n\n' +
      'Acceptance Criteria:\n- Second criterion\n\n' +
      'Dependencies: None\n' +
      'Source: Second section',
  })
  assert.equal(requests[0].init.headers['Content-Type'], 'application/json')
  assert.deepEqual(prd.drafts, [])
  assert.deepEqual(prd.selectedDraftIds, [])
  assert.equal(prd.createState, 'idle')
  assert.equal(
    prd.createMessage,
    '2 cards added to the board. 0 cards failed.',
  )
  assert.equal(cards.myCardsEnabled, true)
  assert.equal(
    cards.filterNotice,
    'My Cards: showing 1 assigned card(s) for account #7.',
  )
})

test('partial failures keep failed drafts selected and still refresh the board', async () => {
  const requests = []
  let postCount = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards' && method === 'POST') {
        postCount += 1
        if (postCount === 2) {
          return jsonResponse({ detail: 'Title rejected <b>' }, 422)
        }
        return jsonResponse(
          {
            id: 100 + postCount,
            status: 'spec',
            title: 'Created',
            description: '',
            assignee: null,
            assignee_id: null,
          },
          201,
        )
      }
      if (target === 'http://cards.test/cards' && method === 'GET') {
        return jsonResponse([])
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const { prd } = useFreshStores()
  prd.$patch({
    previewState: 'ready',
    drafts: [draft(0), draft(1), draft(2)],
    selectedDraftIds: [0, 1, 2],
  })

  assert.equal(await prd.createSelectedDrafts(client), true)

  assert.deepEqual(
    requests.map((request) => [request.init.method ?? 'GET', request.url]),
    [
      ['POST', 'http://cards.test/cards'],
      ['POST', 'http://cards.test/cards'],
      ['POST', 'http://cards.test/cards'],
      ['GET', 'http://cards.test/cards'],
    ],
  )
  assert.deepEqual(
    prd.drafts.map((item) => item.id),
    [1],
  )
  assert.deepEqual(prd.selectedDraftIds, [1])
  assert.equal(prd.createState, 'idle')
  assert.equal(prd.createError, '')
  assert.equal(
    prd.createMessage,
    '2 cards added to the board. 1 cards failed.',
  )
})

test('ambiguous transport failure stops further posts, warns and blocks retry until acknowledged', async () => {
  let postCount = 0
  let getCount = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      if (target === 'http://cards.test/cards' && method === 'POST') {
        postCount += 1
        if (postCount === 2) {
          throw new TypeError('socket lost token=secret')
        }
        return jsonResponse(
          {
            id: 300 + postCount,
            status: 'spec',
            title: `Created ${postCount}`,
            description: '',
            assignee: null,
            assignee_id: null,
          },
          201,
        )
      }
      if (target === 'http://cards.test/cards' && method === 'GET') {
        getCount += 1
        return jsonResponse([])
      }
      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const { prd } = useFreshStores()
  prd.$patch({
    previewState: 'ready',
    drafts: [draft(0), draft(1), draft(2)],
    selectedDraftIds: [0, 1, 2],
  })

  assert.equal(await prd.createSelectedDrafts(client), true)

  assert.equal(postCount, 2)
  assert.equal(getCount, 1)
  assert.deepEqual(
    prd.drafts.map((item) => item.id),
    [1, 2],
  )
  assert.deepEqual(prd.selectedDraftIds, [1, 2])
  assert.equal(prd.createState, 'idle')
  assert.equal(prd.createMessage, '')
  assert.equal(prd.createAmbiguous, true)
  assert.equal(prd.createAmbiguityAcknowledged, false)
  assert.equal(
    prd.createError,
    '1 cards were added before the connection was lost. ' +
      'A selected card may already have been added. ' +
      'Check the board before trying again.',
  )
  assert.ok(!prd.createError.includes('secret'))

  assert.equal(await prd.createSelectedDrafts(client), false)
  assert.equal(postCount, 2)
  assert.equal(getCount, 1)
  prd.acknowledgeCreateAmbiguity(false)
  assert.equal(await prd.createSelectedDrafts(client), false)
  assert.equal(postCount, 2)

  prd.acknowledgeCreateAmbiguity(true)
  assert.equal(await prd.createSelectedDrafts(client), true)
  assert.equal(postCount, 4)
  assert.equal(getCount, 2)
  assert.deepEqual(prd.drafts, [])
  assert.deepEqual(prd.selectedDraftIds, [])
  assert.equal(prd.createState, 'idle')
  assert.equal(prd.createAmbiguous, false)
  assert.equal(prd.createAmbiguityAcknowledged, false)
  assert.equal(prd.createError, '')
  assert.equal(
    prd.createMessage,
    '2 cards added to the board. 0 cards failed.',
  )
})

test('a 401 stops further attempts and keeps the remaining drafts selected', async () => {
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'
      requests.push({ url: target, init })

      if (target === 'http://cards.test/cards' && method === 'POST') {
        return jsonResponse({ detail: 'Sign in required' }, 401)
      }
      if (target === 'http://cards.test/cards' && method === 'GET') {
        return jsonResponse([])
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const { prd } = useFreshStores()
  prd.$patch({
    previewState: 'ready',
    drafts: [draft(0), draft(1)],
    selectedDraftIds: [0, 1],
  })

  assert.equal(await prd.createSelectedDrafts(client), false)

  assert.equal(
    requests.filter((request) => request.init.method === 'POST').length,
    1,
  )
  assert.deepEqual(
    prd.drafts.map((item) => item.id),
    [0, 1],
  )
  assert.deepEqual(prd.selectedDraftIds, [0, 1])
  assert.equal(
    prd.createMessage,
    '0 cards added to the board. 1 cards failed.',
  )
})

test('concurrent creation calls send one batch and one board refresh', async () => {
  let postCount = 0
  let getCount = 0
  let releaseFirst
  const firstPost = new Promise((resolve) => {
    releaseFirst = resolve
  })
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      const target = String(url)
      const method = init.method ?? 'GET'

      if (target === 'http://cards.test/cards' && method === 'POST') {
        postCount += 1
        if (postCount === 1) {
          return firstPost
        }
        return jsonResponse(
          {
            id: 200 + postCount,
            status: 'spec',
            title: 'Created',
            description: '',
            assignee: null,
            assignee_id: null,
          },
          201,
        )
      }
      if (target === 'http://cards.test/cards' && method === 'GET') {
        getCount += 1
        return jsonResponse([])
      }

      throw new Error(`Unexpected request: ${method} ${target}`)
    },
  })
  const { prd } = useFreshStores()
  prd.$patch({
    previewState: 'ready',
    drafts: [draft(0), draft(1)],
    selectedDraftIds: [0, 1],
  })

  const first = prd.createSelectedDrafts(client)
  assert.equal(prd.createState, 'saving')
  assert.equal(await prd.createSelectedDrafts(client), false)
  assert.equal(postCount, 1)

  releaseFirst(
    jsonResponse(
      {
        id: 200,
        status: 'spec',
        title: 'Created',
        description: '',
        assignee: null,
        assignee_id: null,
      },
      201,
    ),
  )
  assert.equal(await first, true)

  assert.equal(postCount, 2)
  assert.equal(getCount, 1)
  assert.equal(prd.createState, 'idle')
  assert.deepEqual(prd.drafts, [])
})

test('no selection reports the legacy message without a request', async () => {
  const { client, requests } = fakeClient(() => jsonResponse([]))
  const { prd } = useFreshStores()
  prd.$patch({ drafts: [draft(0)], selectedDraftIds: [] })

  assert.equal(await prd.createSelectedDrafts(client), false)

  assert.equal(requests.length, 0)
  assert.equal(prd.createState, 'idle')
  assert.equal(prd.createError, 'Please select at least one card.')
  assert.equal(prd.createMessage, '')
})

test('renders the upload form and idle status accessibly', async () => {
  const html = await renderPanel({})

  assert.ok(html.includes('id="prd-upload-section"'))
  assert.ok(html.includes('aria-labelledby="prd-upload-title"'))
  assert.ok(html.includes('>Generate Cards with AI</h2>'))
  assert.ok(html.includes('<label for="prd-file">Select your PRD (PDF)</label>'))
  assert.ok(html.includes('id="prd-file"'))
  assert.ok(html.includes('accept=".pdf,application/pdf"'))
  assert.ok(/\brequired\b/.test(html))
  assert.ok(html.includes('id="prd-use-ocr"'))
  assert.ok(html.includes('Use OCR for Persian or scanned PDFs'))
  assert.ok(html.includes('id="prd-generate-btn"'))
  assert.ok(html.includes('>Generate Draft Cards</button>'))
  assert.ok(html.includes('id="prd-upload-status"'))
  assert.ok(html.includes('role="status"'))
  assert.ok(html.includes('aria-live="polite"'))
  assert.ok(!html.includes('id="prd-results"'))
})

test('renders uploading state with disabled controls and busy semantics', async () => {
  const html = await renderPanel({ previewState: 'uploading' })

  assert.ok(html.includes('aria-busy="true"'))
  assert.ok(html.includes('Analyzing PDF and generating cards...'))
  assert.ok(html.includes('>Generating...</button>'))
  assert.match(html, /<input[^>]*id="prd-file"[^>]*\bdisabled\b/)
  assert.match(html, /<input[^>]*id="prd-use-ocr"[^>]*\bdisabled\b/)
  assert.match(
    html,
    /<button[^>]*id="prd-generate-btn"[^>]*\bdisabled\b/,
  )
})

test('renders Persian, ZWNJ, duplicate hints and hostile text as escaped text', async () => {
  const hostile = '<img src=x onerror=alert(1)>'
  const html = await renderPanel({
    previewState: 'ready',
    previewMessage: '2 draft cards generated successfully.',
    drafts: [
      draft(0, {
        title: 'عنوان فارسی\u200c',
        goal: 'هدف <script>alert(1)</script>',
        prdSection: 'بخش\u200cاول',
        duplicateNotice: duplicateNotice('کارت موجود <b>', '0.90'),
      }),
      draft(1, {
        title: hostile,
        goal: 'Goal',
        prdSection: 'Section',
        duplicateNotice: duplicateNotice('No score', null),
      }),
    ],
    selectedDraftIds: [0],
    ambiguities: ['ابهام <i>مهم</i>'],
  })

  assert.ok(html.includes('id="prd-results"'))
  assert.match(html, /<h3[^>]*>\s*Suggested Cards\s*<\/h3>/)
  assert.ok(html.includes('role="note"'))
  assert.ok(html.includes('Possible duplicate - review before adding'))
  assert.ok(html.includes('— similarity 0.90'))
  assert.ok(html.includes('عنوان فارسی\u200c'))
  assert.ok(html.includes('بخش\u200cاول'))
  assert.ok(html.includes('کارت موجود &lt;b&gt;'))
  assert.ok(html.includes('هدف &lt;script&gt;alert(1)&lt;/script&gt;'))
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(html.includes('ابهام &lt;i&gt;مهم&lt;/i&gt;'))
  assert.ok(!html.includes('<img'))
  assert.ok(!html.includes('<script>'))
  assert.ok(!html.includes('<i>مهم'))
  assert.ok(html.includes('dir="auto"'))
  assert.match(
    html,
    /<h4[^>]*id="prd-draft-title-0"[^>]*dir="auto"/,
  )
  assert.match(
    html,
    /<p[^>]*dir="auto"[^>]*>هدف &lt;script&gt;/,
  )
  assert.match(
    html,
    /<small[^>]*dir="auto"[^>]*>Source: بخش/,
  )
  assert.match(
    html,
    /<input[^>]*id="prd-draft-select-0"[^>]*\bchecked\b/,
  )
  assert.ok(html.includes('>Select All</button>'))
  assert.ok(html.includes('>Add Selected Cards to Board</button>'))
})

test('renders empty, submitting, success and sanitized error states', async () => {
  const empty = await renderPanel({
    previewState: 'ready',
    drafts: [],
    previewMessage: '',
  })
  assert.ok(empty.includes('No draft cards are available.'))
  assert.ok(empty.includes('role="status"'))

  const submitting = await renderPanel({
    previewState: 'ready',
    drafts: [draft(0)],
    selectedDraftIds: [0],
    createState: 'saving',
  })
  assert.ok(submitting.includes('aria-busy="true"'))
  assert.ok(submitting.includes('>Adding cards...</button>'))
  assert.match(
    submitting,
    /<input[^>]*id="prd-draft-select-0"[^>]*\bdisabled\b/,
  )
  assert.match(
    submitting,
    /<button[^>]*id="prd-add-selected-btn"[^>]*\bdisabled\b/,
  )

  const success = await renderPanel({
    previewState: 'ready',
    drafts: [],
    createMessage: '2 cards added to the board. 0 cards failed.',
  })
  assert.ok(success.includes('role="status"'))
  assert.ok(success.includes('2 cards added to the board. 0 cards failed.'))
  assert.ok(!success.includes('No draft cards are available.'))

  const error = await renderPanel({
    previewState: 'error',
    previewError: '<img src=x onerror=alert(1)>',
  })
  assert.ok(error.includes('role="alert"'))
  assert.ok(error.includes('tabindex="-1"'))
  assert.ok(error.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(!error.includes('<img'))

  const selectionError = await renderPanel({
    previewState: 'ready',
    drafts: [draft(0)],
    createError: 'Please select at least one card.',
  })
  assert.ok(selectionError.includes('role="alert"'))
  assert.ok(selectionError.includes('Please select at least one card.'))

  const warning =
    'The connection was lost after the request was sent. ' +
    'A selected card may already have been added. ' +
    'Check the board before trying again.'
  const ambiguous = await renderPanel({
    previewState: 'ready',
    drafts: [draft(0)],
    selectedDraftIds: [0],
    createError: warning,
    createAmbiguous: true,
    createAmbiguityAcknowledged: false,
  })
  assert.ok(ambiguous.includes('role="alert"'))
  assert.ok(ambiguous.includes(warning))
  assert.ok(ambiguous.includes('id="prd-ambiguous-ack"'))
  assert.ok(
    ambiguous.includes(
      'I understand a selected card may already have been added and want to try again',
    ),
  )
  const ambiguousButton =
    ambiguous.match(/<button[^>]*id="prd-add-selected-btn"[^>]*>/)?.[0] ?? ''
  assert.ok(/\bdisabled\b/.test(ambiguousButton))

  const acknowledged = await renderPanel({
    previewState: 'ready',
    drafts: [draft(0)],
    selectedDraftIds: [0],
    createError: warning,
    createAmbiguous: true,
    createAmbiguityAcknowledged: true,
  })
  const acknowledgedButton =
    acknowledged.match(/<button[^>]*id="prd-add-selected-btn"[^>]*>/)?.[0] ??
    ''
  assert.ok(!/\bdisabled\b/.test(acknowledgedButton))
  assert.match(
    acknowledged,
    /<input[^>]*id="prd-ambiguous-ack"[^>]*\bchecked\b/,
  )
})
