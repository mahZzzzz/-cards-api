import { after, before, test } from 'node:test'
import assert from 'node:assert/strict'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { createPinia, setActivePinia } from 'pinia'
import { createSSRApp } from 'vue'
import { renderToString } from 'vue/server-renderer'

const webRoot = fileURLToPath(new URL('..', import.meta.url))

let server
let BoardAssistant
let useAssistantStore
let useCardsStore
let createApiClient
let assistantLogic

before(async () => {
  server = await createServer({
    root: webRoot,
    configFile: fileURLToPath(new URL('../vite.config.ts', import.meta.url)),
    appType: 'custom',
    logLevel: 'error',
    server: { middlewareMode: true, hmr: false },
  })

  ;({ default: BoardAssistant } = await server.ssrLoadModule(
    '/src/components/BoardAssistant.vue',
  ))
  ;({ useAssistantStore } = await server.ssrLoadModule(
    '/src/stores/assistant.ts',
  ))
  ;({ useCardsStore } = await server.ssrLoadModule('/src/stores/cards.ts'))
  ;({ createApiClient } = await server.ssrLoadModule('/src/api/client.ts'))
  assistantLogic = await server.ssrLoadModule('/src/assistant/assistant.ts')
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

function useFreshStore() {
  setActivePinia(createPinia())
  return useAssistantStore()
}

function useFreshStores() {
  setActivePinia(createPinia())
  return {
    assistant: useAssistantStore(),
    cards: useCardsStore(),
  }
}

async function renderPanel(patch = {}) {
  setActivePinia(createPinia())
  const store = useAssistantStore()
  store.$patch(patch)

  const app = createSSRApp(BoardAssistant)
  return renderToString(app)
}

test('submitting a prompt uses only POST /assistant/chat and never mutates cards', async () => {
  const proposal = {
    action: 'create_card',
    title: 'کارت\u200cجدید',
    description: 'توضیح فارسی\u200c',
    assignee: 'سارا\u200c',
  }
  const { client, requests } = fakeClient((url, init) => {
    if (url !== 'http://cards.test/assistant/chat' || init.method !== 'POST') {
      throw new Error(`Unexpected request: ${init.method} ${url}`)
    }

    return jsonResponse({
      reply: 'پیشنهاد آماده\u200c است\u200c.',
      proposal,
    })
  })
  const store = useFreshStore()

  const ok = await store.submitPrompt('یک کارت بساز\u200c', client)

  assert.equal(ok, true)
  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'http://cards.test/assistant/chat')
  assert.equal(requests[0].init.method, 'POST')
  assert.equal(requests[0].init.headers['Content-Type'], 'application/json')
  assert.equal(requests[0].init.headers.Authorization, undefined)
  assert.deepEqual(requestBody(requests[0]), {
    message: 'یک کارت بساز\u200c',
  })
  assert.ok(
    requests.every(
      (request) =>
        request.url === 'http://cards.test/assistant/chat' &&
        request.init.method === 'POST',
    ),
  )
  assert.ok(
    !requests.some((request) =>
      new URL(request.url).pathname.startsWith('/cards'),
    ),
  )
  assert.equal(store.requestState, 'idle')
  assert.equal(store.isLoading, false)
  assert.equal(store.errorMessage, '')
  assert.deepEqual(
    store.messages.map((message) => [message.sender, message.text]),
    [
      ['user', 'یک کارت بساز\u200c'],
      ['bot', 'پیشنهاد آماده\u200c است\u200c.'],
    ],
  )
  assert.deepEqual(store.pendingProposal, proposal)
})

test('empty prompt does nothing and sends no request', async () => {
  const { client, requests } = fakeClient(() => jsonResponse({ reply: 'x' }))
  const store = useFreshStore()

  assert.equal(await store.submitPrompt('   ', client), false)
  assert.equal(requests.length, 0)
  assert.equal(store.requestState, 'idle')
  assert.deepEqual(store.messages, [])
  assert.equal(store.pendingProposal, null)
})

test('loading state shows busy status, disables controls and blocks duplicates', async () => {
  let release
  const pendingResponse = new Promise((resolve) => {
    release = resolve
  })
  const { client, requests } = fakeClient(() => pendingResponse)
  const store = useFreshStore()

  const submission = store.submitPrompt('در انتظار پاسخ', client)

  assert.equal(store.requestState, 'loading')
  assert.equal(store.isLoading, true)
  assert.equal(store.messages.length, 1)
  assert.equal(store.messages[0].sender, 'user')
  assert.equal(await store.submitPrompt('دوم', client), false)
  assert.equal(requests.length, 1)

  const loadingHtml = await renderPanel({
    requestState: 'loading',
    messages: store.messages,
  })
  assert.ok(loadingHtml.includes('aria-busy="true"'))
  assert.ok(loadingHtml.includes('Assistant is thinking...'))
  assert.ok(loadingHtml.includes('role="status"'))
  assert.match(
    loadingHtml,
    /<input[^>]*id="assistant-input"[^>]*\bdisabled\b/,
  )
  assert.match(
    loadingHtml,
    /<button[^>]*id="assistant-send-btn"[^>]*\bdisabled\b/,
  )
  assert.ok(loadingHtml.includes('در انتظار پاسخ'))

  release(jsonResponse({ reply: 'پاسخ نهایی' }))
  assert.equal(await submission, true)
  assert.equal(store.requestState, 'idle')
  assert.equal(store.messages.at(-1).text, 'پاسخ نهایی')
})

test('renders the empty state and accessible prompt form', async () => {
  const html = await renderPanel()

  assert.ok(html.includes('id="assistant-section"'))
  assert.ok(html.includes('aria-labelledby="assistant-title"'))
  assert.ok(html.includes('>Cards Board Assistant</h2>'))
  assert.ok(html.includes('Ask questions about your project cards.'))
  assert.ok(html.includes('id="assistant-messages"'))
  assert.ok(html.includes('role="log"'))
  assert.ok(html.includes('aria-live="polite"'))
  assert.ok(html.includes('No messages yet.'))
  assert.ok(html.includes('for="assistant-input"'))
  assert.ok(html.includes('>Your message</label>'))
  assert.ok(html.includes('placeholder="Ask about your board..."'))
  assert.ok(html.includes('dir="auto"'))
  assert.ok(/\brequired\b/.test(html))
  assert.ok(html.includes('maxlength="4000"'))
  assert.ok(html.includes('>Send</button>'))
  assert.ok(!html.includes('assistant-proposal'))
})

test('renders supported proposals with legacy wording and Confirm/Cancel controls', async () => {
  const createHtml = await renderPanel({
    messages: [
      { id: 0, sender: 'user', text: 'کارت بساز' },
      { id: 1, sender: 'bot', text: 'پیشنهاد' },
    ],
    pendingProposal: {
      action: 'create_card',
      title: 'کارت\u200cجدید',
      description: 'توضیح',
    },
  })

  assert.ok(createHtml.includes('Proposed change'))
  assert.ok(createHtml.includes('Create a card titled '))
  assert.ok(createHtml.includes('کارت\u200cجدید'))
  assert.ok(createHtml.includes('Read-only preview. No changes have been made.'))
  assert.ok(createHtml.includes('role="note"'))
  assert.ok(createHtml.includes('aria-labelledby="assistant-proposal-title"'))
  assert.ok(createHtml.includes('assistant-proposal-actions'))
  assert.ok(createHtml.includes('role="group"'))
  assert.ok(createHtml.includes('aria-label="Proposal actions"'))
  assert.ok(createHtml.includes('id="assistant-confirm-btn"'))
  assert.ok(createHtml.includes('id="assistant-cancel-btn"'))
  assert.ok(createHtml.includes('>Confirm</button>'))
  assert.ok(createHtml.includes('>Cancel</button>'))

  const moveHtml = await renderPanel({
    pendingProposal: {
      action: 'move_card',
      card_id: 12,
      status: 'in_progress',
    },
  })
  assert.ok(moveHtml.includes('Move card #12 to '))
  assert.ok(moveHtml.includes('in progress'))

  const commentHtml = await renderPanel({
    pendingProposal: {
      action: 'add_comment',
      card_id: 7,
      author: 'علی\u200c',
      text: 'نظر',
    },
  })
  assert.ok(commentHtml.includes('Add a comment by علی\u200c to card #7.'))
})

test('renders user, reply and proposal content as escaped plain text', async () => {
  const hostile = '<img src=x onerror=alert(1)>'
  const script = '<script>alert(1)</script>'
  const html = await renderPanel({
    messages: [
      { id: 0, sender: 'user', text: `پیام\u200c ${hostile}` },
      { id: 1, sender: 'bot', text: `پاسخ\u200c ${script}` },
    ],
    pendingProposal: {
      action: 'create_card',
      title: `عنوان\u200c ${script}`,
      description: hostile,
    },
  })

  assert.ok(html.includes('پیام\u200c &lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(html.includes('پاسخ\u200c &lt;script&gt;alert(1)&lt;/script&gt;'))
  assert.ok(html.includes('عنوان\u200c &lt;script&gt;alert(1)&lt;/script&gt;'))
  assert.ok(html.includes('&lt;img src=x onerror=alert(1)&gt;'))
  assert.ok(!html.includes('<img'))
  assert.ok(!html.includes('<script>'))
  assert.ok(!html.includes(script))
  assert.ok(html.includes('class="assistant-message user"'))
  assert.ok(html.includes('class="assistant-message bot"'))
  assert.match(html, /<div[^>]*class="assistant-message user"[^>]*dir="auto"/)
  assert.match(html, /<p[^>]*dir="auto"[^>]*>Create a card titled/)
})

test('store error state is sanitized and rendered accessibly as escaped text', async () => {
  const serverFailure = fakeClient(() =>
    jsonResponse(
      { detail: 'Traceback token=secret <img src=x onerror=alert(1)>' },
      500,
    ),
  )
  const store = useFreshStore()

  assert.equal(await store.submitPrompt('سوال', serverFailure.client), false)
  assert.equal(store.requestState, 'error')
  assert.equal(store.isLoading, false)
  assert.equal(
    store.errorMessage,
    "Sorry, I couldn't process your message. Please try again.",
  )
  assert.ok(!store.errorMessage.includes('secret'))
  assert.equal(store.messages.at(-1).sender, 'bot')
  assert.equal(
    store.messages.at(-1).text,
    "Sorry, I couldn't process your message. Please try again.",
  )
  assert.equal(store.pendingProposal, null)

  const serverHtml = await renderPanel({
    requestState: 'error',
    errorMessage: store.errorMessage,
    messages: store.messages,
  })
  assert.ok(serverHtml.includes('role="alert"'))
  assert.ok(serverHtml.includes('tabindex="-1"'))
  assert.ok(
    serverHtml.includes(
      'Error: Sorry, I couldn&#39;t process your message. Please try again.',
    ) ||
      serverHtml.includes(
        "Error: Sorry, I couldn't process your message. Please try again.",
      ),
  )
  assert.ok(!serverHtml.includes('secret'))
  assert.ok(!serverHtml.includes('<img'))

  const validationFailure = fakeClient(() =>
    jsonResponse(
      { detail: [{ msg: 'پیام <b>نامعتبر</b>\u0000' }] },
      422,
    ),
  )
  const validationStore = useFreshStore()
  await validationStore.submitPrompt('سوال', validationFailure.client)
  assert.equal(validationStore.errorMessage, 'پیام <b>نامعتبر</b>')

  const validationHtml = await renderPanel({
    requestState: 'error',
    errorMessage: validationStore.errorMessage,
  })
  assert.ok(validationHtml.includes('role="alert"'))
  assert.ok(validationHtml.includes('پیام &lt;b&gt;نامعتبر&lt;/b&gt;'))
  assert.ok(!validationHtml.includes('<b>نامعتبر'))

  const networkFailure = fakeClient(() => {
    throw new TypeError('fetch failed token=secret')
  })
  const networkStore = useFreshStore()
  await networkStore.submitPrompt('سوال', networkFailure.client)
  assert.equal(networkStore.requestState, 'error')
  assert.ok(!networkStore.errorMessage.includes('secret'))
})

test('a new prompt replaces or clears the earlier pending proposal without applying it', async () => {
  const proposalA = {
    action: 'create_card',
    title: 'First proposal',
    description: '',
  }
  const proposalB = {
    action: 'move_card',
    card_id: 3,
    status: 'review',
  }
  let releaseSecond
  const secondResponse = new Promise((resolve) => {
    releaseSecond = resolve
  })
  let callCount = 0
  const { client, requests } = fakeClient((url, init) => {
    if (url !== 'http://cards.test/assistant/chat' || init.method !== 'POST') {
      throw new Error(`Unexpected mutation request: ${init.method} ${url}`)
    }

    callCount += 1
    if (callCount === 1) {
      return jsonResponse({ reply: 'First reply', proposal: proposalA })
    }
    if (callCount === 2) {
      return secondResponse
    }
    return jsonResponse({ reply: 'No proposal this time' })
  })
  const store = useFreshStore()

  assert.equal(await store.submitPrompt('first prompt', client), true)
  assert.deepEqual(store.pendingProposal, proposalA)

  const secondSubmission = store.submitPrompt('second prompt', client)
  assert.equal(store.requestState, 'loading')
  assert.equal(store.pendingProposal, null)

  const replacementHtml = await renderPanel({
    messages: store.messages,
    pendingProposal: store.pendingProposal,
  })
  assert.ok(!replacementHtml.includes('First proposal'))
  assert.ok(!replacementHtml.includes('assistant-proposal'))

  releaseSecond(
    jsonResponse({ reply: 'Second reply', proposal: proposalB }),
  )
  assert.equal(await secondSubmission, true)
  assert.deepEqual(store.pendingProposal, proposalB)
  assert.equal(store.pendingProposal.action, 'move_card')

  assert.equal(await store.submitPrompt('third prompt', client), true)
  assert.equal(store.pendingProposal, null)

  assert.equal(requests.length, 3)
  assert.ok(
    requests.every(
      (request) =>
        request.url === 'http://cards.test/assistant/chat' &&
        request.init.method === 'POST',
    ),
  )
  assert.ok(
    !requests.some((request) =>
      new URL(request.url).pathname.startsWith('/cards'),
    ),
  )
  assert.deepEqual(
    store.messages.map((message) => [message.sender, message.text]),
    [
      ['user', 'first prompt'],
      ['bot', 'First reply'],
      ['user', 'second prompt'],
      ['bot', 'Second reply'],
      ['user', 'third prompt'],
      ['bot', 'No proposal this time'],
    ],
  )
})

test('confirming create_card sends the exact payload and refreshes My Cards', async () => {
  const proposal = {
    action: 'create_card',
    title: 'کارت\u200cجدید',
    description: 'توضیح\u200c فارسی',
    assignee: 'سارا\u200c',
  }
  const created = {
    id: 40,
    title: proposal.title,
    description: proposal.description,
    status: 'spec',
    assignee: proposal.assignee,
    assignee_id: null,
  }
  const { client, requests } = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'پیشنهاد آماده است.', proposal })
    }

    if (url === 'http://cards.test/cards' && init.method === 'POST') {
      return jsonResponse(created, 201)
    }

    if (url === 'http://cards.test/cards?assignee=7' && init.method === 'GET') {
      return jsonResponse([created])
    }

    throw new Error(`Unexpected request: ${init.method} ${url}`)
  })
  const { assistant, cards } = useFreshStores()
  cards.$patch({ myCardsEnabled: true, currentUserId: 7 })

  assert.equal(await assistant.submitPrompt('کارت بساز\u200c', client), true)
  assert.equal(await assistant.confirmProposal(client), true)

  assert.deepEqual(
    requests.map((request) => [
      request.init.method,
      request.url,
    ]),
    [
      ['POST', 'http://cards.test/assistant/chat'],
      ['POST', 'http://cards.test/cards'],
      ['GET', 'http://cards.test/cards?assignee=7'],
    ],
  )
  assert.deepEqual(requestBody(requests[1]), {
    title: 'کارت\u200cجدید',
    description: 'توضیح\u200c فارسی',
    assignee: 'سارا\u200c',
  })
  assert.equal(assistant.pendingProposal, null)
  assert.equal(assistant.proposalState, 'idle')
  assert.equal(assistant.proposalError, '')
  assert.equal(assistant.noticeMessage, 'Change saved.')
  assert.equal(
    assistant.messages.at(-1).text,
    assistantLogic.ASSISTANT_CONFIRMED_MESSAGE,
  )
  assert.equal(assistant.messages.at(-1).sender, 'bot')
  assert.equal(cards.myCardsEnabled, true)
  assert.deepEqual(cards.cards, [created])
})

test('confirming move_card and add_comment uses only their exact legacy payloads', async () => {
  const moveProposal = {
    action: 'move_card',
    card_id: 12,
    status: 'review',
  }
  const moveFake = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'حرکت کارت.', proposal: moveProposal })
    }
    if (url === 'http://cards.test/cards/12' && init.method === 'PATCH') {
      return jsonResponse({
        id: 12,
        title: 'کارت',
        description: '',
        status: 'review',
        assignee: null,
        assignee_id: null,
      })
    }
    if (url === 'http://cards.test/cards' && init.method === 'GET') {
      return jsonResponse([])
    }
    throw new Error(`Unexpected request: ${init.method} ${url}`)
  })
  const moveStores = useFreshStores()

  assert.equal(
    await moveStores.assistant.submitPrompt('کارت را منتقل کن', moveFake.client),
    true,
  )
  assert.equal(
    await moveStores.assistant.confirmProposal(moveFake.client),
    true,
  )
  assert.deepEqual(
    moveFake.requests.map((request) => [request.init.method, request.url]),
    [
      ['POST', 'http://cards.test/assistant/chat'],
      ['PATCH', 'http://cards.test/cards/12'],
      ['GET', 'http://cards.test/cards'],
    ],
  )
  assert.deepEqual(requestBody(moveFake.requests[1]), { status: 'review' })

  const commentProposal = {
    action: 'add_comment',
    card_id: 7,
    author: 'علی\u200c',
    text: 'نظر\u200c تازه',
  }
  const commentFake = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'افزودن نظر.', proposal: commentProposal })
    }
    if (url === 'http://cards.test/cards/7/comments' && init.method === 'POST') {
      return jsonResponse(
        {
          id: 3,
          card_id: 7,
          author: 'علی\u200c',
          text: commentProposal.text,
        },
        201,
      )
    }
    if (url === 'http://cards.test/cards' && init.method === 'GET') {
      return jsonResponse([])
    }
    throw new Error(`Unexpected request: ${init.method} ${url}`)
  })
  const commentStores = useFreshStores()

  assert.equal(
    await commentStores.assistant.submitPrompt('نظر اضافه کن', commentFake.client),
    true,
  )
  assert.equal(
    await commentStores.assistant.confirmProposal(commentFake.client),
    true,
  )
  assert.deepEqual(
    commentFake.requests.map((request) => [request.init.method, request.url]),
    [
      ['POST', 'http://cards.test/assistant/chat'],
      ['POST', 'http://cards.test/cards/7/comments'],
      ['GET', 'http://cards.test/cards'],
    ],
  )
  assert.deepEqual(requestBody(commentFake.requests[1]), {
    text: 'نظر\u200c تازه',
  })
})

test('cancel discards the pending proposal without any card request', async () => {
  const proposal = {
    action: 'create_card',
    title: 'لغو شود',
    description: '',
  }
  const { client, requests } = fakeClient((url, init) => {
    if (url !== 'http://cards.test/assistant/chat' || init.method !== 'POST') {
      throw new Error(`Unexpected request: ${init.method} ${url}`)
    }
    return jsonResponse({ reply: 'پیشنهاد', proposal })
  })
  const store = useFreshStore()

  assert.equal(await store.submitPrompt('یک کارت بساز', client), true)
  assert.equal(requests.length, 1)
  assert.equal(store.cancelProposal(), true)
  assert.equal(store.cancelProposal(), false)
  assert.equal(await store.confirmProposal(client), false)
  assert.equal(requests.length, 1)
  assert.equal(store.pendingProposal, null)
  assert.equal(store.proposalState, 'idle')
  assert.equal(store.proposalError, '')
  assert.equal(store.noticeMessage, assistantLogic.ASSISTANT_CANCELLED_MESSAGE)
  assert.equal(
    store.messages.at(-1).text,
    assistantLogic.ASSISTANT_CANCELLED_MESSAGE,
  )
  assert.ok(
    !requests.some((request) =>
      new URL(request.url).pathname.startsWith('/cards'),
    ),
  )

  const html = await renderPanel({
    messages: store.messages,
    pendingProposal: store.pendingProposal,
    noticeMessage: store.noticeMessage,
  })
  assert.ok(!html.includes('assistant-proposal'))
  assert.ok(html.includes(assistantLogic.ASSISTANT_CANCELLED_MESSAGE))
})

test('duplicate confirmation is blocked while saving and after success', async () => {
  const proposal = {
    action: 'move_card',
    card_id: 5,
    status: 'in_progress',
  }
  let releaseMutation
  const mutationResponse = new Promise((resolve) => {
    releaseMutation = resolve
  })
  const { client, requests } = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'پیشنهاد', proposal })
    }
    if (url === 'http://cards.test/cards/5' && init.method === 'PATCH') {
      return mutationResponse
    }
    if (url === 'http://cards.test/cards' && init.method === 'GET') {
      return jsonResponse([])
    }
    throw new Error(`Unexpected request: ${init.method} ${url}`)
  })
  const { assistant } = useFreshStores()

  assert.equal(await assistant.submitPrompt('کارت را جلو ببر', client), true)
  const first = assistant.confirmProposal(client)
  assert.equal(assistant.proposalState, 'confirming')
  assert.equal(assistant.isConfirmingProposal, true)
  assert.deepEqual(assistant.pendingProposal, proposal)
  assert.equal(await assistant.confirmProposal(client), false)
  assert.equal(assistant.cancelProposal(), false)
  assert.equal(await assistant.submitPrompt('پیام دیگر', client), false)
  assert.equal(assistant.pendingProposal !== null, true)
  assert.equal(
    requests.filter(
      (request) =>
        request.url === 'http://cards.test/cards/5' &&
        request.init.method === 'PATCH',
    ).length,
    1,
  )

  const busyHtml = await renderPanel({
    messages: assistant.messages,
    pendingProposal: proposal,
    proposalState: 'confirming',
  })
  assert.ok(busyHtml.includes('aria-busy="true"'))
  assert.ok(busyHtml.includes('Saving the confirmed change...'))
  assert.match(
    busyHtml,
    /<button[^>]*id="assistant-confirm-btn"[^>]*\bdisabled\b/,
  )
  assert.match(
    busyHtml,
    /<button[^>]*id="assistant-cancel-btn"[^>]*\bdisabled\b/,
  )
  assert.match(
    busyHtml,
    /<input[^>]*id="assistant-input"[^>]*\bdisabled\b/,
  )
  assert.match(
    busyHtml,
    /<button[^>]*id="assistant-send-btn"[^>]*\bdisabled\b/,
  )

  releaseMutation(
    jsonResponse({
      id: 5,
      title: 'کارت',
      description: '',
      status: 'in_progress',
      assignee: null,
      assignee_id: null,
    }),
  )
  assert.equal(await first, true)
  assert.equal(await assistant.confirmProposal(client), false)
  assert.equal(assistant.pendingProposal, null)
  assert.equal(
    requests.filter(
      (request) =>
        request.url === 'http://cards.test/cards/5' &&
        request.init.method === 'PATCH',
    ).length,
    1,
  )
  assert.equal(
    requests.filter(
      (request) =>
        request.url === 'http://cards.test/cards' &&
        request.init.method === 'GET',
    ).length,
    1,
  )
})

test('failed confirmations keep the preview with sanitized errors and allow recovery', async () => {
  const proposal = {
    action: 'create_card',
    title: 'کارت\u200cنامعتبر',
    description: '',
  }
  const scenarios = [
    {
      detail: 'عنوان <b>نامعتبر</b>\u0000',
      status: 422,
      expected: 'عنوان <b>نامعتبر</b>',
    },
    {
      detail: 'Agents cannot approve specs or move cards to done',
      status: 403,
      expected: 'Agents cannot approve specs or move cards to done',
    },
    {
      detail: 'Card not found',
      status: 404,
      expected: 'Card not found',
    },
    {
      detail: 'Illegal card status transition',
      status: 409,
      expected: 'Illegal card status transition',
    },
    {
      detail: 'Traceback token=secret',
      status: 500,
      expected: assistantLogic.ASSISTANT_CONFIRM_ERROR_MESSAGE,
    },
  ]

  for (const scenario of scenarios) {
    const { client, requests } = fakeClient((url, init) => {
      if (url === 'http://cards.test/assistant/chat') {
        return jsonResponse({ reply: 'پیشنهاد', proposal })
      }
      if (url === 'http://cards.test/cards' && init.method === 'POST') {
        return jsonResponse({ detail: scenario.detail }, scenario.status)
      }
      throw new Error(`Unexpected request: ${init.method} ${url}`)
    })
    const store = useFreshStore()

    assert.equal(await store.submitPrompt('بساز', client), true)
    assert.equal(await store.confirmProposal(client), false)
    assert.equal(store.proposalState, 'idle')
    assert.equal(store.proposalError, scenario.expected)
    assert.equal(store.proposalAmbiguous, false)
    assert.equal(store.proposalAmbiguityAcknowledged, false)
    assert.deepEqual(store.pendingProposal, proposal)
    assert.equal(store.noticeMessage, '')
    assert.equal(requests.length, 2)
    assert.ok(!store.proposalError.includes('secret'))
    assert.ok(
      !requests.some(
        (request) =>
          request.url.startsWith('http://cards.test/cards') &&
          request.init.method === 'GET',
      ),
    )
  }

  const networkFailure = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'پیشنهاد', proposal })
    }
    throw new TypeError('fetch failed token=secret')
  })
  const networkStore = useFreshStore()
  await networkStore.submitPrompt('بساز', networkFailure.client)
  assert.equal(await networkStore.confirmProposal(networkFailure.client), false)
  assert.equal(
    networkStore.proposalError,
    assistantLogic.ASSISTANT_CONFIRM_AMBIGUOUS_MESSAGE,
  )
  assert.equal(networkStore.proposalAmbiguous, true)
  assert.equal(networkStore.proposalAmbiguityAcknowledged, false)
  assert.ok(!networkStore.proposalError.includes('secret'))
  assert.deepEqual(networkStore.pendingProposal, proposal)
  assert.equal(networkFailure.requests.length, 2)
  assert.equal(
    await networkStore.confirmProposal(networkFailure.client),
    false,
  )
  assert.equal(networkFailure.requests.length, 2)
  networkStore.acknowledgeProposalAmbiguity(false)
  assert.equal(
    await networkStore.confirmProposal(networkFailure.client),
    false,
  )
  assert.equal(networkFailure.requests.length, 2)

  const errorHtml = await renderPanel({
    messages: networkStore.messages,
    pendingProposal: proposal,
    proposalError: 'عنوان <b>نامعتبر</b>',
  })
  assert.ok(errorHtml.includes('role="alert"'))
  assert.ok(errorHtml.includes('tabindex="-1"'))
  assert.ok(
    errorHtml.includes('عنوان &lt;b&gt;نامعتبر&lt;/b&gt;'),
  )
  assert.ok(!errorHtml.includes('<b>نامعتبر'))
  assert.ok(errorHtml.includes('assistant-proposal-actions'))
  assert.ok(errorHtml.includes('>Confirm</button>'))
  assert.ok(errorHtml.includes('>Cancel</button>'))

  const retryClient = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'پیشنهاد', proposal })
    }
    if (url === 'http://cards.test/cards' && init.method === 'POST') {
      return jsonResponse(
        {
          id: 1,
          title: proposal.title,
          description: '',
          status: 'spec',
          assignee: null,
          assignee_id: null,
        },
        201,
      )
    }
    if (url === 'http://cards.test/cards' && init.method === 'GET') {
      return jsonResponse([])
    }
    throw new Error(`Unexpected request: ${init.method} ${url}`)
  })
  const retryStore = useFreshStore()
  await retryStore.submitPrompt('بساز', retryClient.client)
  retryStore.proposalError = 'temporary'
  assert.equal(await retryStore.confirmProposal(retryClient.client), true)
  assert.equal(retryStore.pendingProposal, null)
  assert.equal(retryStore.proposalError, '')
})

test('ambiguous confirmations keep the proposal, warn and block retry until acknowledged', async () => {
  const proposal = {
    action: 'create_card',
    title: 'کارت\u200cمبهم',
    description: '',
  }
  let postCount = 0
  const { client, requests } = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'پیشنهاد', proposal })
    }
    if (url === 'http://cards.test/cards' && init.method === 'POST') {
      postCount += 1
      if (postCount === 1) {
        throw new TypeError('socket lost token=secret')
      }
      return jsonResponse(
        {
          id: 55,
          title: proposal.title,
          description: '',
          status: 'spec',
          assignee: null,
          assignee_id: null,
        },
        201,
      )
    }
    if (url === 'http://cards.test/cards' && init.method === 'GET') {
      return jsonResponse([])
    }
    throw new Error(`Unexpected request: ${init.method} ${url}`)
  })
  const { assistant } = useFreshStores()

  assert.equal(await assistant.submitPrompt('بساز', client), true)
  assert.equal(await assistant.confirmProposal(client), false)
  assert.equal(postCount, 1)
  assert.equal(assistant.proposalAmbiguous, true)
  assert.equal(assistant.proposalAmbiguityAcknowledged, false)
  assert.equal(
    assistant.proposalError,
    assistantLogic.ASSISTANT_CONFIRM_AMBIGUOUS_MESSAGE,
  )
  assert.ok(!assistant.proposalError.includes('secret'))
  assert.deepEqual(assistant.pendingProposal, proposal)
  assert.equal(assistant.noticeMessage, '')

  assert.equal(await assistant.confirmProposal(client), false)
  assert.equal(postCount, 1)
  assistant.acknowledgeProposalAmbiguity(false)
  assert.equal(await assistant.confirmProposal(client), false)
  assert.equal(postCount, 1)

  assistant.acknowledgeProposalAmbiguity(true)
  assert.equal(await assistant.confirmProposal(client), true)
  assert.equal(postCount, 2)
  assert.equal(assistant.pendingProposal, null)
  assert.equal(assistant.proposalAmbiguous, false)
  assert.equal(assistant.proposalAmbiguityAcknowledged, false)
  assert.equal(assistant.proposalError, '')
  assert.equal(assistant.noticeMessage, 'Change saved.')
  assert.equal(
    requests.filter((request) => request.url === 'http://cards.test/cards' && request.init.method === 'POST').length,
    2,
  )
})

test('cancelling an ambiguous proposal does not reapply it and notes the uncertainty', async () => {
  const proposal = {
    action: 'create_card',
    title: 'لغو مبهم',
    description: '',
  }
  const { client, requests } = fakeClient((url, init) => {
    if (url === 'http://cards.test/assistant/chat') {
      return jsonResponse({ reply: 'پیشنهاد', proposal })
    }
    throw new TypeError('socket lost token=secret')
  })
  const store = useFreshStore()

  assert.equal(await store.submitPrompt('بساز', client), true)
  assert.equal(await store.confirmProposal(client), false)
  assert.equal(store.proposalAmbiguous, true)
  assert.equal(store.cancelProposal(), true)
  assert.equal(store.pendingProposal, null)
  assert.equal(store.proposalAmbiguous, false)
  assert.equal(store.proposalAmbiguityAcknowledged, false)
  assert.equal(
    store.noticeMessage,
    assistantLogic.ASSISTANT_CANCELLED_AMBIGUOUS_MESSAGE,
  )
  assert.equal(
    store.messages.at(-1).text,
    assistantLogic.ASSISTANT_CANCELLED_AMBIGUOUS_MESSAGE,
  )
  assert.equal(
    requests.filter((request) => request.url.startsWith('http://cards.test/cards')).length,
    1,
  )
  assert.equal(await store.confirmProposal(client), false)
  assert.equal(
    requests.filter((request) => request.url.startsWith('http://cards.test/cards')).length,
    1,
  )
})

test('ambiguous proposal warning renders an acknowledgement checkbox and disabled Confirm', async () => {
  const proposal = {
    action: 'create_card',
    title: 'کارت مبهم',
    description: '',
  }
  const warning = assistantLogic.ASSISTANT_CONFIRM_AMBIGUOUS_MESSAGE
  const blocked = await renderPanel({
    pendingProposal: proposal,
    proposalError: warning,
    proposalAmbiguous: true,
    proposalAmbiguityAcknowledged: false,
  })
  assert.ok(blocked.includes(warning))
  assert.ok(blocked.includes('id="assistant-ambiguous-ack"'))
  assert.ok(
    blocked.includes(
      'I understand the change may already be applied and want to try again',
    ),
  )
  const blockedButton =
    blocked.match(/<button[^>]*id="assistant-confirm-btn"[^>]*>/)?.[0] ?? ''
  assert.ok(/\bdisabled\b/.test(blockedButton))
  assert.ok(blocked.includes('role="alert"'))

  const acknowledged = await renderPanel({
    pendingProposal: proposal,
    proposalError: warning,
    proposalAmbiguous: true,
    proposalAmbiguityAcknowledged: true,
  })
  const acknowledgedButton =
    acknowledged.match(/<button[^>]*id="assistant-confirm-btn"[^>]*>/)?.[0] ??
    ''
  assert.ok(!/\bdisabled\b/.test(acknowledgedButton))
  assert.match(
    acknowledged,
    /<input[^>]*id="assistant-ambiguous-ack"[^>]*\bchecked\b/,
  )
})

test('a new prompt cannot confirm or apply an earlier proposal', async () => {
  const proposalA = {
    action: 'create_card',
    title: 'First proposal',
    description: '',
  }
  let releaseSecond
  const secondResponse = new Promise((resolve) => {
    releaseSecond = resolve
  })
  const { client, requests } = fakeClient((url, init) => {
    if (url !== 'http://cards.test/assistant/chat' || init.method !== 'POST') {
      throw new Error(`Unexpected mutation request: ${init.method} ${url}`)
    }
    if (requests.length === 1) {
      return jsonResponse({ reply: 'First reply', proposal: proposalA })
    }
    return secondResponse
  })
  const store = useFreshStore()

  assert.equal(await store.submitPrompt('first prompt', client), true)
  assert.deepEqual(store.pendingProposal, proposalA)
  const second = store.submitPrompt('second prompt', client)
  assert.equal(store.pendingProposal, null)
  assert.equal(await store.confirmProposal(client), false)
  assert.equal(requests.length, 2)
  assert.ok(
    !requests.some((request) =>
      new URL(request.url).pathname.startsWith('/cards'),
    ),
  )

  releaseSecond(jsonResponse({ reply: 'No proposal' }))
  assert.equal(await second, true)
  assert.equal(store.pendingProposal, null)
  assert.equal(await store.confirmProposal(client), false)
  assert.equal(requests.length, 2)
})

test('unsupported proposals are rejected locally and cannot trigger a mutation', async () => {
  const proposal = { action: 'delete_card', card_id: 1 }
  const { client, requests } = fakeClient((url, init) => {
    if (url !== 'http://cards.test/assistant/chat' || init.method !== 'POST') {
      throw new Error(`Unexpected mutation request: ${init.method} ${url}`)
    }
    return jsonResponse({ reply: 'پیشنهاد', proposal })
  })
  const store = useFreshStore()

  await store.submitPrompt('کارت را حذف کن', client)
  assert.equal(await store.confirmProposal(client), false)
  assert.equal(requests.length, 1)
  assert.equal(store.pendingProposal !== null, true)
  assert.equal(store.proposalState, 'idle')
  assert.equal(
    store.proposalError,
    assistantLogic.ASSISTANT_UNSUPPORTED_PROPOSAL_MESSAGE,
  )
})
