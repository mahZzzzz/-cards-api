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
let createApiClient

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

function useFreshStore() {
  setActivePinia(createPinia())
  return useAssistantStore()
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

test('renders supported read-only proposals with legacy wording', async () => {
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
  assert.ok(!createHtml.includes('assistant-proposal-actions'))
  assert.ok(!createHtml.includes('>Confirm</button>'))
  assert.ok(!createHtml.includes('>Cancel</button>'))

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
