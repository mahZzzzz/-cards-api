/**
 * Disposable mock Cards API for browser acceptance tests only.
 *
 * It implements the subset of the FastAPI contract consumed by the Vue app
 * in memory. No real database, PDF processor, LLM, or credentials are used.
 */
import http from 'node:http'

const HOST = process.env.CARDS_E2E_MOCK_HOST || '127.0.0.1'
const PORT = Number(process.env.CARDS_E2E_MOCK_PORT || 5181)

export const TEST_USERS = {
  admin: { id: 1, username: 'admin', role: 'admin', password: 'admin-pass' },
  member: { id: 2, username: 'member', role: 'member', password: 'member-pass' },
  agent: { id: 3, username: 'agent', role: 'agent', password: 'agent-pass' },
}

const TOKENS = {
  admin: 'token-admin-test',
  member: 'token-member-test',
  agent: 'token-agent-test',
}

function defaultCards() {
  return [
    {
      id: 1,
      title: 'کارت آزمایشی',
      description: 'توضیح فارسی کارت',
      status: 'spec',
      assignee: null,
      assignee_id: null,
    },
    {
      id: 2,
      title: 'Ready card',
      description: 'Ready description',
      status: 'ready',
      assignee: 'Legacy Person',
      assignee_id: null,
    },
    {
      id: 3,
      title: 'Member card',
      description: 'Assigned to member',
      status: 'in_progress',
      assignee: null,
      assignee_id: 2,
    },
    {
      id: 4,
      title: 'Review card',
      description: 'Needs review',
      status: 'review',
      assignee: null,
      assignee_id: null,
    },
    {
      id: 5,
      title: 'Done card',
      description: 'Completed',
      status: 'done',
      assignee: null,
      assignee_id: null,
    },
    {
      id: 6,
      title: 'Admin card',
      description: 'Assigned to admin',
      status: 'spec',
      assignee: null,
      assignee_id: 1,
    },
  ]
}

const DEFAULT_PRD_RESPONSE = {
  cards: [
    {
      title: 'پیش‌نویس فارسی',
      goal: 'هدف پیش‌نویس',
      acceptance_criteria: ['معیار اول', 'معیار دوم'],
      dependencies: ['وابستگی'],
      prd_section: 'بخش ۱',
      possible_duplicate: true,
      duplicate_matches: [
        { id: 1, title: 'کارت موجود', similarity: 0.873 },
        { id: 2, title: 'Existing card', similarity: 0.5 },
      ],
    },
    {
      title: 'Unique draft',
      goal: 'Second goal',
      acceptance_criteria: [],
      dependencies: [],
      prd_section: 'Section 2',
      possible_duplicate: false,
      duplicate_matches: [],
    },
  ],
  ambiguities: ['ابهام اول'],
}

function freshState() {
  return {
    cards: defaultCards(),
    nextCardId: 7,
    comments: [
      {
        id: 1,
        card_id: 1,
        author: 'member',
        text: 'نظر آزمایشی',
      },
    ],
    nextCommentId: 2,
    sessions: new Map(),
    expiredTokens: new Set(),
    requests: [],
    nextRequestId: 1,
    holds: [],
    dropNext: [],
    forced: [],
    prdResponse: DEFAULT_PRD_RESPONSE,
  }
}

let state = freshState()

function deferred() {
  let resolve
  const promise = new Promise((res) => {
    resolve = res
  })
  return { promise, resolve }
}

function toPublicUser(user) {
  return { id: user.id, username: user.username, role: user.role }
}

function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = []
    req.on('data', (chunk) => chunks.push(chunk))
    req.on('end', () => resolve(Buffer.concat(chunks)))
    req.on('error', reject)
  })
}

function parseJsonBody(buffer, contentType = '') {
  if (!buffer.length) {
    return undefined
  }

  if (contentType.includes('application/json')) {
    try {
      return JSON.parse(buffer.toString('utf8'))
    } catch {
      return undefined
    }
  }

  return undefined
}

function parseMultipartMeta(buffer) {
  const text = buffer.toString('latin1')
  const filename = /filename="([^"]*)"/.exec(text)?.[1] ?? null
  return { multipart: true, filename }
}

function jsonResult(status, body, headers = {}) {
  return { status, body, headers }
}

function currentSession(req) {
  const header = req.headers.authorization || ''
  if (!header.startsWith('Bearer ')) {
    return null
  }

  const token = header.slice('Bearer '.length).trim()
  if (!token || state.expiredTokens.has(token)) {
    return null
  }

  const session = state.sessions.get(token)
  return session ? { ...session, token } : null
}

function requireSession(req) {
  const session = currentSession(req)
  if (!session) {
    return {
      session: null,
      error: jsonResult(
        401,
        { detail: 'Invalid or expired token' },
        { 'WWW-Authenticate': 'Bearer' },
      ),
    }
  }

  return { session, error: null }
}

function findCard(cardId) {
  return state.cards.find((card) => card.id === cardId) ?? null
}

function cardNotFound() {
  return jsonResult(404, { detail: 'Card not found' })
}

const ALLOWED_TRANSITIONS = {
  spec: 'ready',
  ready: 'in_progress',
  in_progress: 'review',
  review: 'done',
  done: null,
}

function handleLogin(req, body) {
  const username =
    typeof body?.username === 'string' ? body.username.trim() : ''
  const password = typeof body?.password === 'string' ? body.password : ''
  const user = Object.values(TEST_USERS).find(
    (candidate) => candidate.username === username,
  )

  if (!user || user.password !== password) {
    return jsonResult(401, { detail: 'Invalid username or password' })
  }

  const token = TOKENS[user.username]
  state.sessions.set(token, toPublicUser(user))
  state.expiredTokens.delete(token)
  return jsonResult(200, {
    access_token: token,
    token_type: 'bearer',
    username: user.username,
    role: user.role,
  })
}

function handleCardsList(url) {
  const assigneeRaw = url.searchParams.get('assignee')
  if (assigneeRaw === null) {
    return jsonResult(200, state.cards)
  }

  if (!/^\d+$/.test(assigneeRaw) || Number(assigneeRaw) <= 0) {
    return jsonResult(422, {
      detail: [
        {
          loc: ['query', 'assignee'],
          msg: 'Input should be a valid positive integer',
          type: 'value_error',
        },
      ],
    })
  }

  const assigneeId = Number(assigneeRaw)
  return jsonResult(
    200,
    state.cards.filter((card) => card.assignee_id === assigneeId),
  )
}

function handleCreateCard(body) {
  const title = typeof body?.title === 'string' ? body.title.trim() : ''
  const description =
    typeof body?.description === 'string' ? body.description.trim() : ''

  if (!title) {
    return jsonResult(422, {
      detail: [{ loc: ['body', 'title'], msg: 'Field required', type: 'missing' }],
    })
  }

  if (body?.assignee && body?.assignee_id) {
    return jsonResult(422, {
      detail: "Cannot set both 'assignee' and 'assignee_id'",
    })
  }

  const card = {
    id: state.nextCardId++,
    title,
    description,
    status: 'spec',
    assignee: typeof body?.assignee === 'string' ? body.assignee : null,
    assignee_id:
      typeof body?.assignee_id === 'number' && body.assignee_id > 0
        ? body.assignee_id
        : null,
  }
  state.cards.push(card)
  return jsonResult(201, card)
}

function handlePatchCard(card, body, session) {
  if (!card) {
    return cardNotFound()
  }

  if (
    body?.status !== undefined &&
    body?.status !== null &&
    body?.status !== card.status
  ) {
    const nextStatus = ALLOWED_TRANSITIONS[card.status]
    if (!ALLOWED_TRANSITIONS[body.status] && body.status !== 'done') {
      return jsonResult(422, {
        detail: [{ loc: ['body', 'status'], msg: 'Invalid status', type: 'value_error' }],
      })
    }

    if (nextStatus !== body.status) {
      return jsonResult(409, {
        detail: `Cannot move card from '${card.status}' to '${body.status}'`,
      })
    }

    if (
      session.role === 'agent' &&
      ((card.status === 'spec' && body.status === 'ready') ||
        (card.status === 'review' && body.status === 'done'))
    ) {
      return jsonResult(403, {
        detail: 'Agents cannot approve specs or move cards to done',
      })
    }

    card.status = body.status
  }

  if (body?.title !== undefined && body?.title !== null) {
    card.title = String(body.title).trim()
  }

  if (body?.description !== undefined && body?.description !== null) {
    card.description = String(body.description).trim()
  }

  const hasAssignee = Object.prototype.hasOwnProperty.call(
    body ?? {},
    'assignee',
  )
  const hasAssigneeId = Object.prototype.hasOwnProperty.call(
    body ?? {},
    'assignee_id',
  )

  if (
    hasAssignee &&
    body.assignee !== null &&
    hasAssigneeId &&
    body.assignee_id !== null
  ) {
    return jsonResult(422, {
      detail: "Cannot set both 'assignee' and 'assignee_id'",
    })
  }

  if (hasAssigneeId) {
    if (body.assignee_id === null) {
      card.assignee_id = null
    } else if (
      typeof body.assignee_id === 'number' &&
      Number.isInteger(body.assignee_id) &&
      body.assignee_id > 0
    ) {
      card.assignee_id = body.assignee_id
      card.assignee = null
    } else {
      return jsonResult(422, {
        detail: 'assignee_id must be a positive integer',
      })
    }
  }

  if (hasAssignee) {
    if (body.assignee === null) {
      card.assignee = null
    } else if (typeof body.assignee === 'string' && body.assignee.trim()) {
      card.assignee = body.assignee.trim()
      card.assignee_id = null
    } else {
      return jsonResult(422, {
        detail: 'assignee must be a non-empty string',
      })
    }
  }

  return jsonResult(200, card)
}

function handleAssistantChat(body) {
  const message = typeof body?.message === 'string' ? body.message : ''
  const lower = message.toLowerCase()

  if (lower.includes('create')) {
    return jsonResult(200, {
      reply: 'Here is a proposed card for your review.',
      proposal: {
        action: 'create_card',
        title: 'کارت دستیار',
        description: 'پیشنهاد دستیار برای بررسی',
      },
    })
  }

  if (lower.includes('move')) {
    return jsonResult(200, {
      reply: 'Here is a proposed status change.',
      proposal: { action: 'move_card', card_id: 1, status: 'ready' },
    })
  }

  if (lower.includes('comment')) {
    return jsonResult(200, {
      reply: 'Here is a proposed comment.',
      proposal: {
        action: 'add_comment',
        card_id: 1,
        author: 'assistant',
        text: 'نظر دستیار',
      },
    })
  }

  return jsonResult(200, {
    reply: 'No changes proposed. Ask about your cards.',
    proposal: null,
  })
}

async function routeRequest(req, url, method, body, rawBuffer) {
  const path = url.pathname

  if (path === '/health') {
    return jsonResult(200, { status: 'ok' })
  }

  if (path === '/__admin/state' && method === 'GET') {
    return jsonResult(200, {
      cards: state.cards,
      comments: state.comments,
      requests: state.requests,
      holds: state.holds.map((hold) => ({
        method: hold.method,
        path: hold.path,
        released: hold.released,
      })),
    })
  }

  if (path === '/__admin/reset' && method === 'POST') {
    for (const hold of state.holds) {
      hold.released = true
      hold.gate.resolve()
    }
    state = freshState()
    return jsonResult(200, { reset: true })
  }

  if (path === '/__admin/config' && method === 'POST') {
    const config = body ?? {}

    if (config.delay) {
      for (const rule of config.delay) {
        const gate = deferred()
        state.holds.push({
          method: rule.method,
          path: rule.path,
          released: false,
          gate,
        })
      }
    }

    if (config.dropNext) {
      for (const rule of config.dropNext) {
        const count = Number.isInteger(rule.count) ? rule.count : 1
        for (let i = 0; i < count; i += 1) {
          state.dropNext.push({ method: rule.method, path: rule.path })
        }
      }
    }

    if (config.forced) {
      for (const rule of config.forced) {
        const count = Number.isInteger(rule.count) ? rule.count : 1
        for (let i = 0; i < count; i += 1) {
          state.forced.push({
            method: rule.method,
            path: rule.path,
            status: rule.status ?? 500,
            detail: rule.detail ?? 'Forced test failure',
          })
        }
      }
    }

    if (config.prdResponse) {
      state.prdResponse = config.prdResponse
    }

    if (config.expireTokens) {
      for (const token of config.expireTokens) {
        state.expiredTokens.add(token)
      }
    }

    return jsonResult(200, { configured: true })
  }

  if (path === '/__admin/release' && method === 'POST') {
    for (const hold of state.holds) {
      if (
        (!body?.method || hold.method === body.method) &&
        (!body?.path || hold.path === body.path)
      ) {
        hold.released = true
        hold.gate.resolve()
      }
    }
    return jsonResult(200, { released: true })
  }

  if (path === '/__admin/expire' && method === 'POST') {
    const token = body?.token
    if (token) {
      state.expiredTokens.add(token)
      state.sessions.delete(token)
    } else {
      for (const activeToken of state.sessions.keys()) {
        state.expiredTokens.add(activeToken)
      }
      state.sessions.clear()
    }
    return jsonResult(200, { expired: true })
  }

  if (path === '/auth/login' && method === 'POST') {
    return handleLogin(req, body)
  }

  if (path === '/auth/logout' && method === 'POST') {
    const { session, error } = requireSession(req)
    if (error) {
      return error
    }

    state.sessions.delete(session.token)
    return jsonResult(204)
  }

  if (path === '/auth/me' && method === 'GET') {
    const { session, error } = requireSession(req)
    if (error) {
      return error
    }

    return jsonResult(200, {
      id: session.id,
      username: session.username,
      role: session.role,
    })
  }

  if (path === '/prd/preview' && method === 'POST') {
    const { error } = requireSession(req)
    if (error) {
      return error
    }

    return jsonResult(200, state.prdResponse)
  }

  if (path === '/assistant/chat' && method === 'POST') {
    const { error } = requireSession(req)
    if (error) {
      return error
    }

    return handleAssistantChat(body)
  }

  if (path === '/cards' && method === 'GET') {
    const { error } = requireSession(req)
    if (error) {
      return error
    }

    return handleCardsList(url)
  }

  if (path === '/cards' && method === 'POST') {
    const { error } = requireSession(req)
    if (error) {
      return error
    }

    return handleCreateCard(body)
  }

  const cardMatch = /^\/cards\/(\d+)$/.exec(path)
  if (cardMatch) {
    const { session, error } = requireSession(req)
    if (error) {
      return error
    }

    const cardId = Number(cardMatch[1])
    const card = findCard(cardId)

    if (method === 'GET') {
      return card ? jsonResult(200, card) : cardNotFound()
    }

    if (method === 'PATCH') {
      return handlePatchCard(card, body, session)
    }

    if (method === 'DELETE') {
      if (session.role !== 'admin') {
        return jsonResult(403, { detail: 'Admin access required' })
      }

      if (!card) {
        return cardNotFound()
      }

      state.cards = state.cards.filter((item) => item.id !== cardId)
      state.comments = state.comments.filter(
        (comment) => comment.card_id !== cardId,
      )
      return jsonResult(204)
    }
  }

  const commentMatch = /^\/cards\/(\d+)\/comments$/.exec(path)
  if (commentMatch) {
    const { session, error } = requireSession(req)
    if (error) {
      return error
    }

    const cardId = Number(commentMatch[1])
    const card = findCard(cardId)

    if (method === 'GET') {
      if (!card) {
        return cardNotFound()
      }

      return jsonResult(
        200,
        state.comments.filter((comment) => comment.card_id === cardId),
      )
    }

    if (method === 'POST') {
      if (!card) {
        return cardNotFound()
      }

      const text = typeof body?.text === 'string' ? body.text.trim() : ''
      if (!text) {
        return jsonResult(422, {
          detail: [
            { loc: ['body', 'text'], msg: 'Field required', type: 'missing' },
          ],
        })
      }

      const comment = {
        id: state.nextCommentId++,
        card_id: cardId,
        author: session.username,
        text,
      }
      state.comments.push(comment)
      return jsonResult(201, comment)
    }
  }

  return jsonResult(404, { detail: 'Not found' })
}

function findAndConsumeRule(queue, method, path) {
  const index = queue.findIndex(
    (rule) => rule.method === method && rule.path === path,
  )
  if (index === -1) {
    return null
  }

  return queue.splice(index, 1)[0]
}

async function handleRequest(req, res) {
  const url = new URL(req.url || '/', `http://${req.headers.host || HOST}`)
  const method = (req.method || 'GET').toUpperCase()
  const rawBuffer = await readBody(req)
  const contentType = req.headers['content-type'] || ''
  const body = parseJsonBody(rawBuffer, contentType)
  const path = url.pathname

  if (path.startsWith('/__admin/')) {
    const outcome = await routeRequest(
      req,
      url,
      method,
      body,
      rawBuffer,
    )
    writeOutcome(res, outcome)
    return
  }

  const logEntry = {
    id: state.nextRequestId++,
    method,
    path,
    query: Object.fromEntries(url.searchParams.entries()),
    body:
      path === '/auth/login' && body
        ? { username: body.username }
        : body !== undefined
          ? body
          : path === '/prd/preview'
            ? parseMultipartMeta(rawBuffer)
            : undefined,
    token: (req.headers.authorization || '').replace(/^Bearer\s+/, '') || null,
    status: 'pending',
  }
  state.requests.push(logEntry)

  const hold = state.holds.find(
    (candidate) =>
      !candidate.released &&
      candidate.method === method &&
      candidate.path === path,
  )
  if (hold) {
    logEntry.status = 'held'
    await hold.gate.promise
  }

  const forced = findAndConsumeRule(state.forced, method, path)
  if (forced) {
    const outcome = jsonResult(forced.status, { detail: forced.detail })
    logEntry.status = forced.status
    writeOutcome(res, outcome)
    return
  }

  const outcome = await routeRequest(req, url, method, body, rawBuffer)
  logEntry.status = outcome.status

  const drop = findAndConsumeRule(state.dropNext, method, path)
  if (drop) {
    logEntry.status = 'dropped'
    req.socket.destroy()
    return
  }

  writeOutcome(res, outcome)
}

function writeOutcome(res, outcome) {
  const headers = { ...(outcome.headers || {}) }
  if (outcome.status === 204 || outcome.body === undefined) {
    res.writeHead(outcome.status, headers)
    res.end()
    return
  }

  const payload = JSON.stringify(outcome.body)
  headers['content-type'] = 'application/json'
  res.writeHead(outcome.status, headers)
  res.end(payload)
}

const server = http.createServer((req, res) => {
  void handleRequest(req, res).catch((error) => {
    if (!res.headersSent) {
      res.writeHead(500, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ detail: 'Mock server error' }))
    }
    console.error(error)
  })
})

server.listen(PORT, HOST, () => {
  console.log(`Mock Cards API listening on http://${HOST}:${PORT}`)
})

function shutdown() {
  server.close(() => process.exit(0))
  setTimeout(() => process.exit(0), 1000).unref()
}

process.on('SIGTERM', shutdown)
process.on('SIGINT', shutdown)
