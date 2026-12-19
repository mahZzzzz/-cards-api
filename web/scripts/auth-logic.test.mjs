import { test } from 'node:test'
import assert from 'node:assert/strict'
import {
  applyMeIdentity,
  clearStoredSession,
  meHydrationNeeded,
  normalizeSession,
  readStoredSession,
  SESSION_EXPIRED_MESSAGE,
  SESSION_STORAGE_KEY,
  sessionsEqual,
  writeStoredSession,
} from '../src/auth/session.ts'
import { ApiError, createApiClient } from '../src/api/client.ts'
import {
  getCurrentUser,
  login,
  logout,
} from '../src/api/auth.ts'
import {
  buildLoginCredentials,
  INVALID_CREDENTIALS_MESSAGE,
  LOGIN_FAILED_MESSAGE,
  loginErrorMessage,
  mapLoginResponse,
} from '../src/auth/login.ts'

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

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  })
}

test('legacy session shape and role validation are preserved', () => {
  assert.deepEqual(
    normalizeSession({
      token: 'opaque',
      username: 'alice',
      role: 'member',
      extra: 'dropped',
    }),
    { token: 'opaque', username: 'alice', role: 'member' },
  )
  assert.deepEqual(
    normalizeSession({
      token: 'opaque',
      username: 'agent-user',
      role: 'agent',
      id: 42,
    }),
    { token: 'opaque', username: 'agent-user', role: 'agent', id: 42 },
  )
  assert.deepEqual(
    normalizeSession({
      token: 'opaque',
      username: 'alice',
      role: 'admin',
      id: '7',
    }),
    { token: 'opaque', username: 'alice', role: 'admin' },
  )
  assert.deepEqual(
    normalizeSession({
      token: 'opaque',
      username: 'alice',
      role: 'admin',
      id: -1,
    }),
    { token: 'opaque', username: 'alice', role: 'admin' },
  )
  assert.equal(normalizeSession(null), null)
  assert.equal(
    normalizeSession({ token: '', username: 'alice', role: 'admin' }),
    null,
  )
  assert.equal(
    normalizeSession({ token: 't', username: 7, role: 'admin' }),
    null,
  )
  assert.equal(
    normalizeSession({ token: 't', username: 'alice', role: 'owner' }),
    null,
  )
})

test('session storage uses only the per-tab cardsBoardSession key', () => {
  const storage = memoryStorage()
  const session = { token: 't1', username: 'alice', role: 'member', id: 3 }

  assert.equal(writeStoredSession(session, storage), true)
  assert.deepEqual([...storage.data.keys()], [SESSION_STORAGE_KEY])
  assert.deepEqual(JSON.parse(storage.data.get(SESSION_STORAGE_KEY)), session)
  assert.deepEqual(readStoredSession(storage), session)

  clearStoredSession(storage)
  assert.equal(storage.data.size, 0)
  assert.equal(readStoredSession(storage), null)
  assert.equal(writeStoredSession({ token: '' }, storage), false)
})

test('malformed storage or blocked storage never throws', () => {
  const malformed = memoryStorage()
  malformed.setItem(SESSION_STORAGE_KEY, '{not json')
  assert.equal(readStoredSession(malformed), null)

  const invalidShape = memoryStorage()
  invalidShape.setItem(
    SESSION_STORAGE_KEY,
    JSON.stringify({ token: 't', username: 'a', role: 'nope' }),
  )
  assert.equal(readStoredSession(invalidShape), null)

  const blocked = {
    getItem() {
      throw new Error('blocked')
    },
    setItem() {
      throw new Error('blocked')
    },
    removeItem() {
      throw new Error('blocked')
    },
  }
  assert.equal(readStoredSession(blocked), null)
  assert.equal(writeStoredSession({ token: 't', username: 'a', role: 'member' }, blocked), false)
  assert.doesNotThrow(() => clearStoredSession(blocked))
  assert.doesNotThrow(() => readStoredSession(null))
  assert.doesNotThrow(() => clearStoredSession(null))
})

test('identity hydration helpers keep legacy sessions valid and server-authoritative', () => {
  const legacy = { token: 'keep-me', username: 'old', role: 'member' }
  assert.equal(meHydrationNeeded(legacy), true)
  assert.equal(
    meHydrationNeeded({ ...legacy, id: 9 }),
    false,
  )
  assert.equal(meHydrationNeeded({ token: 't' }), false)

  assert.deepEqual(
    applyMeIdentity(legacy, { id: 9, username: 'server', role: 'agent' }),
    { token: 'keep-me', username: 'server', role: 'agent', id: 9 },
  )
  assert.equal(
    applyMeIdentity(legacy, { id: 0, username: 'server', role: 'agent' }),
    null,
  )
  assert.equal(
    applyMeIdentity(legacy, { id: 9, username: 'server', role: 'root' }),
    null,
  )
  assert.equal(sessionsEqual(legacy, { ...legacy }), true)
  assert.equal(sessionsEqual(legacy, { ...legacy, id: 9 }), false)
  assert.equal(sessionsEqual(null, null), true)
  assert.equal(sessionsEqual(legacy, null), false)
  assert.ok(SESSION_EXPIRED_MESSAGE.includes('session expired'))
})

test('typed auth wrappers target the generated auth contracts', async () => {
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      if (String(url).endsWith('/auth/logout')) {
        return new Response(null, { status: 204 })
      }
      if (String(url).endsWith('/auth/login')) {
        return jsonResponse({
          access_token: 't',
          token_type: 'bearer',
          username: 'alice',
          role: 'member',
        })
      }
      return jsonResponse({ id: 1, username: 'alice', role: 'member' })
    },
  })

  assert.deepEqual(await getCurrentUser(client), {
    id: 1,
    username: 'alice',
    role: 'member',
  })
  await login(client, { username: 'alice', password: 'secret' })
  await logout(client, 'captured-logout-token')

  assert.deepEqual(
    requests.map((request) => [
      request.init.method ?? 'GET',
      request.url,
    ]),
    [
      ['GET', 'http://cards.test/auth/me'],
      ['POST', 'http://cards.test/auth/login'],
      ['POST', 'http://cards.test/auth/logout'],
    ],
  )
  assert.deepEqual(JSON.parse(requests[1].init.body), {
    username: 'alice',
    password: 'secret',
  })
  assert.equal(
    requests[2].init.headers.Authorization,
    'Bearer captured-logout-token',
  )
})

test('logout sends the captured bearer token without firing the 401 expiry handler', async () => {
  let unauthorizedCalls = 0
  const requests = []
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    getAccessToken: () => 'newer-session-token',
    onUnauthorized: () => {
      unauthorizedCalls += 1
    },
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      return jsonResponse({ detail: 'Invalid or expired token' }, 401)
    },
  })

  await assert.rejects(() => logout(client, 'old-session-token'), (error) => {
    assert.equal(error.status, 401)
    return true
  })

  assert.equal(requests.length, 1)
  assert.equal(requests[0].init.method, 'POST')
  assert.equal(requests[0].url, 'http://cards.test/auth/logout')
  assert.equal(
    requests[0].init.headers.Authorization,
    'Bearer old-session-token',
  )
  assert.equal(unauthorizedCalls, 0)
})

test('login helpers preserve legacy messages and reject malformed responses', () => {
  assert.deepEqual(
    buildLoginCredentials({ username: '  alice  ', password: ' secret ' }),
    { username: 'alice', password: ' secret ' },
  )
  assert.equal(buildLoginCredentials(null), null)
  assert.equal(buildLoginCredentials({ username: 7, password: 'x' }), null)
  assert.equal(buildLoginCredentials({ username: 'a' }), null)

  assert.deepEqual(
    mapLoginResponse({
      access_token: 'token-1',
      token_type: 'bearer',
      username: 'alice',
      role: 'member',
      ignored: true,
    }),
    { token: 'token-1', username: 'alice', role: 'member' },
  )
  assert.equal(
    mapLoginResponse({
      access_token: 'token-1',
      username: 'alice',
      role: 'owner',
    }),
    null,
  )
  assert.equal(mapLoginResponse(null), null)

  assert.equal(
    loginErrorMessage(new ApiError(401, { detail: '<b>leak</b>' })),
    INVALID_CREDENTIALS_MESSAGE,
  )
  assert.equal(
    loginErrorMessage(new ApiError(500, { detail: 'secret stack' })),
    LOGIN_FAILED_MESSAGE,
  )
  assert.equal(loginErrorMessage(new Error('network down')), LOGIN_FAILED_MESSAGE)
  assert.equal(INVALID_CREDENTIALS_MESSAGE, 'Invalid username or password.')
  assert.equal(LOGIN_FAILED_MESSAGE, 'Sign in failed. Please try again.')
})

test('login request carries only the exact credentials without bearer or 401 hook', async () => {
  const requests = []
  let unauthorized = 0
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    getAccessToken: () => 'existing-token',
    onUnauthorized: () => {
      unauthorized += 1
    },
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      return jsonResponse({ detail: 'Invalid username or password' }, 401)
    },
  })

  await assert.rejects(
    () => login(client, { username: 'alice', password: 'wrong' }),
    (error) => {
      assert.ok(error instanceof ApiError)
      assert.equal(error.status, 401)
      return true
    },
  )

  assert.equal(requests.length, 1)
  assert.equal(requests[0].url, 'http://cards.test/auth/login')
  assert.equal(requests[0].init.method, 'POST')
  assert.equal(requests[0].init.headers.Authorization, undefined)
  assert.equal(
    requests[0].init.headers['Content-Type'],
    'application/json',
  )
  assert.deepEqual(JSON.parse(requests[0].init.body), {
    username: 'alice',
    password: 'wrong',
  })
  assert.equal(unauthorized, 0)
})

test('client injects one provider token and reports the token on 401 only', async () => {
  const requests = []
  let unauthorized = 0
  let forbidden = 0
  let seenToken = null
  const client = createApiClient({
    baseUrl: 'http://cards.test',
    getAccessToken: () => 'bearer-token',
    onUnauthorized: (_error, context) => {
      unauthorized += 1
      seenToken = context.token
    },
    fetchImpl: async (url, init) => {
      requests.push({ url: String(url), init })
      if (String(url).endsWith('/forbidden')) {
        forbidden += 1
        return jsonResponse({ detail: 'Admin privileges required' }, 403)
      }
      return jsonResponse({ detail: 'Invalid or expired token' }, 401)
    },
  })

  await assert.rejects(() => getCurrentUser(client), (error) => {
    assert.ok(error instanceof ApiError)
    assert.equal(error.status, 401)
    return true
  })
  assert.equal(requests[0].init.headers.Authorization, 'Bearer bearer-token')
  assert.equal(unauthorized, 1)
  assert.equal(seenToken, 'bearer-token')

  await assert.rejects(
    () => client.request('/forbidden'),
    (error) => {
      assert.ok(error instanceof ApiError)
      assert.equal(error.status, 403)
      assert.equal(error.message, 'Admin privileges required')
      return true
    },
  )
  assert.equal(forbidden, 1)
  assert.equal(unauthorized, 1)
})
