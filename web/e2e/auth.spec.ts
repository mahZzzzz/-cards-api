import { test, expect } from './fixtures'
import {
  USERS,
  TOKENS,
  configureMock,
  expireAllTokens,
  getMockState,
  openCardDetails,
  releaseHold,
  resetMock,
  signIn,
  waitForMockRequest,
} from './fixtures'

test.beforeEach(async () => {
  await resetMock()
})

test('login validates credentials, focuses errors and restores the accessible board shell', async ({
  page,
}) => {
  await page.goto('/')

  const username = page.getByLabel('Username')
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(username).toBeFocused()
  await expect(page.getByRole('button', { name: 'Sign In' })).toBeEnabled()

  await username.fill('  member  ')
  await page.getByLabel('Password').fill('wrong-password')
  await page.locator('#login-submit-btn').click()

  const error = page.locator('#login-error')
  await expect(error).toHaveText('Invalid username or password.')
  await expect(error).toBeFocused()
  await expect(page.getByTestId('session-identity')).toHaveCount(0)

  const stateAfterFailure = await getMockState()
  const failedLogin = stateAfterFailure.requests.find(
    (request) => request.path === '/auth/login',
  )
  expect(failedLogin?.body).toEqual({ username: 'member' })
  expect(failedLogin?.status).toBe(401)

  await page.getByLabel('Password').fill('member-pass')
  await page.locator('#login-submit-btn').click()

  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  await expect(
    page.getByRole('heading', { name: 'Cards Board', exact: true }),
  ).toBeVisible()
  await expect(page.locator('#logout-btn')).toBeVisible()
  await expect(page.locator('.board-shell')).toBeVisible()
  await expect(page.locator('#prd-upload-section')).toBeVisible()
  await expect(page.locator('#assistant-section')).toBeVisible()
  await expect(page.getByText('Loading cards...')).toHaveCount(0)
  // The session lives per-tab in sessionStorage and is server-hydrated.
  const stored = await page.evaluate(() =>
    sessionStorage.getItem('cardsBoardSession'),
  )
  expect(JSON.parse(stored ?? '{}')).toMatchObject({
    username: 'member',
    role: 'member',
    id: 2,
  })
  // Fresh login loading + /auth/me hydration produce exactly one board load.
  const boardLoads = (await getMockState()).requests.filter(
    (request) => request.method === 'GET' && request.path === '/cards',
  )
  expect(boardLoads).toHaveLength(1)
  expect(boardLoads[0].token).toBe(TOKENS.member)
})

test('fresh login keeps its single board load while /auth/me hydration completes', async ({
  page,
}) => {
  await configureMock({
    delay: [{ method: 'GET', path: '/auth/me' }],
  })
  await signIn(page, USERS.member)

  await waitForMockRequest(
    (request) =>
      request.method === 'GET' &&
      request.path === '/auth/me' &&
      request.status === 'held',
  )
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  let state = await getMockState()
  expect(
    state.requests.filter(
      (request) => request.method === 'GET' && request.path === '/cards',
    ),
  ).toHaveLength(1)

  await releaseHold('GET', '/auth/me')
  await waitForMockRequest(
    (request) =>
      request.method === 'GET' &&
      request.path === '/auth/me' &&
      request.status === 200,
  )

  // Hydration updates the verified identity without resetting or reloading
  // the board that was started for the same token.
  await expect(page.getByLabel('My Cards')).toBeEnabled()
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  await expect(page.getByText('Loading cards...')).toHaveCount(0)
  const stored = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem('cardsBoardSession') || '{}'),
  )
  expect(stored).toMatchObject({
    token: TOKENS.member,
    username: 'member',
    role: 'member',
    id: 2,
  })
  state = await getMockState()
  expect(
    state.requests.filter(
      (request) => request.method === 'GET' && request.path === '/cards',
    ),
  ).toHaveLength(1)
})

test('authenticated session restores from sessionStorage after reload without a new login', async ({
  page,
}) => {
  await signIn(page, USERS.admin)
  const requestsBeforeReload = (await getMockState()).requests.length

  await page.reload()

  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as admin (admin)',
  )
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()
  const state = await getMockState()
  const newRequests = state.requests.slice(requestsBeforeReload)
  expect(newRequests.some((request) => request.path === '/auth/login')).toBe(
    false,
  )
  // A stored session that already has its verified id needs no /auth/me call.
  expect(newRequests.some((request) => request.path === '/auth/me')).toBe(false)
  const restoredBoardLoads = newRequests.filter(
    (request) => request.method === 'GET' && request.path === '/cards',
  )
  expect(restoredBoardLoads).toHaveLength(1)
  expect(restoredBoardLoads[0].token).toBe(TOKENS.admin)
})

test('legacy id-less session hydrates identity from /auth/me and enables My Cards', async ({
  page,
}) => {
  await page.addInitScript(() => {
    sessionStorage.setItem(
      'cardsBoardSession',
      JSON.stringify({
        token: 'token-member-test',
        username: 'member',
        role: 'member',
      }),
    )
  })
  // Establish the mock token before the app boots.
  await page.request.post('http://127.0.0.1:5181/auth/login', {
    data: { username: 'member', password: 'member-pass' },
  })
  await page.goto('/')

  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  const state = await getMockState()
  expect(state.requests.some((request) => request.path === '/auth/me')).toBe(
    true,
  )
  expect(
    state.requests.filter(
      (request) => request.method === 'GET' && request.path === '/cards',
    ),
  ).toHaveLength(1)
  const stored = await page.evaluate(() =>
    JSON.parse(sessionStorage.getItem('cardsBoardSession') || '{}'),
  )
  expect(stored).toMatchObject({
    token: TOKENS.member,
    username: 'member',
    role: 'member',
    id: 2,
  })
  const myCards = page.getByLabel('My Cards')
  await expect(myCards).toBeEnabled()
  await myCards.check()
  await expect(page.locator('[data-card-id="3"]')).toBeVisible()
})

test('logout clears session-scoped state and allows a different user to sign in', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await page.getByLabel('My Cards').check()
  await expect(page.locator('[data-card-id="3"]')).toBeVisible()
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)

  // Create assistant/PRD state that must not survive the session change.
  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()
  await expect(page.locator('#assistant-confirm-btn')).toBeVisible()

  await page.locator('#logout-btn').click()
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.getByTestId('session-identity')).toHaveCount(0)
  await expect(page.locator('#login-error')).toHaveCount(0)
  // Ordinary logout has no alert, so the username keeps the initial focus.
  await expect(page.getByLabel('Username')).toBeFocused()
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()

  await page.getByLabel('Username').fill('admin')
  await page.getByLabel('Password').fill('admin-pass')
  await page.locator('#login-submit-btn').click()

  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as admin (admin)',
  )
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()
  await expect(page.locator('[data-card-id="6"]')).toBeVisible()
  await expect(page.getByLabel('My Cards')).not.toBeChecked()
  await expect(page.locator('#assistant-confirm-btn')).toHaveCount(0)
  await expect(page.locator('#assistant-messages')).not.toContainText(
    'please create',
  )

  const state = await getMockState()
  const logout = state.requests.find(
    (request) =>
      request.method === 'POST' && request.path === '/auth/logout',
  )
  expect(logout?.token).toBe(TOKENS.member)
  const boardRequests = state.requests.filter(
    (request) => request.path === '/cards' && request.method === 'GET',
  )
  expect(boardRequests.at(-1)?.token).toBe(TOKENS.admin)
})

test('delayed logout clears the local session immediately and preserves a newer login', async ({
  page,
}) => {
  await configureMock({
    delay: [{ method: 'POST', path: '/auth/logout' }],
  })
  await signIn(page, USERS.member)

  await page.locator('#logout-btn').click()
  const heldLogout = await waitForMockRequest(
    (request) =>
      request.method === 'POST' &&
      request.path === '/auth/logout' &&
      request.status === 'held',
  )

  // Local sign-out completes immediately, before the server responds.
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.getByTestId('session-identity')).toHaveCount(0)
  await expect(page.locator('#prd-upload-section')).toHaveCount(0)
  await expect(page.locator('#assistant-input')).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()

  // Another user can sign in while the old logout request is still held.
  await page.getByLabel('Username').fill('admin')
  await page.getByLabel('Password').fill('admin-pass')
  await page.locator('#login-submit-btn').click()
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as admin (admin)',
  )
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()

  await releaseHold('POST', '/auth/logout')
  await waitForMockRequest(
    (request) =>
      request.id === heldLogout.id && request.status === 204,
  )

  // The late logout response neither uses nor clears the newer admin session.
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as admin (admin)',
  )
  await expect(page.locator('#login-form')).toHaveCount(0)
  expect(
    JSON.parse(
      (await page.evaluate(() =>
        sessionStorage.getItem('cardsBoardSession'),
      )) || '{}',
    ),
  ).toMatchObject({ username: 'admin', role: 'admin' })
  const state = await getMockState()
  const logouts = state.requests.filter(
    (request) =>
      request.method === 'POST' && request.path === '/auth/logout',
  )
  expect(logouts).toHaveLength(1)
  expect(logouts[0].token).toBe(TOKENS.member)
})

test('session expiry on a 401 returns to login with the expired-session message and clears stored state', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await expireAllTokens()

  // Any authenticated request now receives 401; use the My Cards refresh.
  // click() rather than check(): the 401 unmounts the board before the
  // checkbox can remain checked.
  await page.getByLabel('My Cards').click()

  await expect(page.locator('#login-form')).toBeVisible()
  const expired = page.locator('#login-error')
  await expect(expired).toHaveText(
    'Your session expired. Please sign in again.',
  )
  await expect(expired).toHaveAttribute('role', 'alert')
  await expect(expired).toHaveAttribute('aria-live', 'assertive')
  await expect(expired).toHaveAttribute('tabindex', '-1')
  // The expiry alert takes initial focus instead of the username input.
  await expect(expired).toBeFocused()
  await expect(page.getByLabel('Username')).not.toBeFocused()
  await expect(page.getByTestId('session-identity')).toHaveCount(0)
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()

  // Keyboard users can move from the alert back into the login form.
  await page.keyboard.press('Shift+Tab')
  await expect(page.locator('#login-submit-btn')).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(page.getByLabel('Password')).toBeFocused()
  await page.getByLabel('Username').fill('member')
  await page.getByLabel('Password').fill('member-pass')
  await page.locator('#login-submit-btn').click()
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  await expect(page.locator('#login-error')).toHaveCount(0)
})

test('403 on board load is shown as a permission error without logging out', async ({
  page,
}) => {
  await configureMock({
    forced: [
      {
        method: 'GET',
        path: '/cards',
        status: 403,
        detail: 'You do not have permission to view these cards.',
        count: 5,
      },
    ],
  })
  await signIn(page, USERS.member)

  await expect(page.getByRole('alert')).toContainText(
    'You do not have permission to view these cards.',
  )
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  await expect(page.locator('#logout-btn')).toBeVisible()
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).not.toBeNull()
})

test('403 on a card mutation keeps the dialog and session usable', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    forced: [
      {
        method: 'PATCH',
        path: '/cards/1',
        status: 403,
        detail: 'Agents cannot approve specs or move cards to done',
      },
    ],
  })
  const dialog = await openCardDetails(page, 1)
  await dialog.getByRole('button', { name: 'Edit' }).click()
  await dialog.locator('#edit-card-title').fill('Denied edit')
  await dialog.getByRole('button', { name: 'Save Changes' }).click()

  await expect(dialog.getByRole('alert')).toHaveText(
    'Agents cannot approve specs or move cards to done',
  )
  await expect(dialog).toBeVisible()
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).not.toBeNull()
})
