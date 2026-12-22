import { test, expect } from './real-fixtures'
import {
  SEEDED_CARDS,
  USERS,
  authHeaders,
  loginViaApi,
  openCardDetails,
  signIn,
  storedSession,
  type SeedCard,
} from './real-fixtures'

test('health and auth contracts, real login/session hydration, board and My Cards', async ({
  page,
  request,
}) => {
  // Direct safe API contract checks through the isolated Vite proxy.
  const health = await request.get('/health')
  expect(health.status()).toBe(200)
  expect(await health.json()).toEqual({ status: 'ok' })
  expect(health.headers()['x-content-type-options']).toBe('nosniff')
  expect(health.headers()['x-frame-options']).toBe('DENY')
  expect(health.headers()['referrer-policy']).toBe('no-referrer')
  expect(health.url()).not.toContain(':8000')

  const unauthenticatedCards = await request.get('/cards')
  expect(unauthenticatedCards.status()).toBe(401)
  expect(await unauthenticatedCards.json()).toEqual({
    detail: 'Not authenticated',
  })

  await page.goto('/')
  await expect(page.locator('#login-form')).toBeVisible()

  await page.getByLabel('Username').fill(USERS.member.username)
  await page.getByLabel('Password').fill('wrong-password')
  await page.locator('#login-submit-btn').click()
  await expect(page.locator('#login-error')).toHaveText(
    'Invalid username or password.',
  )
  expect(await storedSession(page)).toBeNull()

  await page.getByLabel('Password').fill(USERS.member.password)
  await page.locator('#login-submit-btn').click()
  await expect(page.getByTestId('session-identity')).toHaveText(
    `Signed in as ${USERS.member.username} (${USERS.member.role})`,
  )
  await expect(page.locator('#api-status')).toHaveText('● API Online')
  await expect(page.locator('.board-shell')).toBeVisible()
  await expect(page.getByText('Loading cards...')).toHaveCount(0)

  expect(await storedSession(page)).toMatchObject({
    username: USERS.member.username,
    role: USERS.member.role,
    id: USERS.member.id,
  })

  await expect(page.locator('.column')).toHaveCount(5)
  for (const card of SEEDED_CARDS) {
    await expect(page.locator(`[data-card-id="${card.id}"]`)).toBeVisible()
  }
  const persianCard = page.locator('[data-card-id="1"]')
  await expect(persianCard.locator('h3')).toHaveText(
    SEEDED_CARDS[0].title as string,
  )
  await expect(persianCard.locator('h3')).toHaveAttribute('dir', 'auto')

  await page.getByLabel('My Cards').check()
  await expect(page.locator('[data-card-id="3"]')).toBeVisible()
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  await expect(page.locator('#my-cards-status')).toContainText('account #2')
})

test('legacy id-less session hydrates via real /auth/me and restores on reload', async ({
  page,
  request,
}) => {
  const token = await loginViaApi(request, USERS.member)

  await page.addInitScript(({ accessToken }) => {
    // Seed the legacy id-less session only on the first navigation. A reload
    // keeps the hydrated id that the app persisted to sessionStorage.
    if (sessionStorage.getItem('cardsBoardSession') === null) {
      sessionStorage.setItem(
        'cardsBoardSession',
        JSON.stringify({
          token: accessToken,
          username: 'smoke-member',
          role: 'member',
        }),
      )
    }
  }, { accessToken: token })

  const authRequests: string[] = []
  page.on('request', (outgoing) => {
    const pathname = new URL(outgoing.url()).pathname
    if (pathname === '/auth/me' || pathname === '/auth/login' || pathname === '/cards') {
      authRequests.push(`${outgoing.method()} ${pathname}`)
    }
  })

  await page.goto('/')
  await expect(page.getByTestId('session-identity')).toHaveText(
    `Signed in as ${USERS.member.username} (${USERS.member.role})`,
  )
  expect(await storedSession(page)).toMatchObject({
    token,
    username: USERS.member.username,
    role: USERS.member.role,
    id: USERS.member.id,
  })
  expect(authRequests).toContain('GET /auth/me')
  expect(authRequests.filter((entry) => entry === 'GET /cards')).toHaveLength(1)
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()

  authRequests.length = 0
  await page.reload()
  await expect(page.getByTestId('session-identity')).toHaveText(
    `Signed in as ${USERS.member.username} (${USERS.member.role})`,
  )
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()
  expect(authRequests).not.toContain('GET /auth/me')
  expect(authRequests).not.toContain('POST /auth/login')
  expect(authRequests.filter((entry) => entry === 'GET /cards')).toHaveLength(1)
})

test('member creates, edits, advances, assigns and comments on a real card', async ({
  page,
  request,
}) => {
  await signIn(page, USERS.member)
  const session = await storedSession(page)
  const token = session?.token as string
  expect(token).toBeTruthy()

  const unique = `Smoke UI Card ${Date.now()}`
  await page.locator('.board-create-button').click()
  const createDialog = page.getByRole('dialog', { name: 'Create New Card' })
  await expect(createDialog).toBeVisible()

  await createDialog.locator('#create-card-title').fill('   ')
  await createDialog.getByRole('button', { name: 'Create Card' }).click()
  await expect(createDialog.getByRole('alert')).toHaveText(
    'Please check the title and description lengths.',
  )

  const createResponsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/cards' &&
      response.request().method() === 'POST',
  )
  await createDialog.locator('#create-card-title').fill(`  ${unique}  `)
  await createDialog
    .locator('#create-card-description')
    .fill('  توضیح ساخته‌شده دود  ')
  await createDialog.getByRole('button', { name: 'Create Card' }).click()

  const createResponse = await createResponsePromise
  expect(createResponse.status()).toBe(201)
  const created = (await createResponse.json()) as SeedCard
  expect(created).toMatchObject({
    title: unique,
    description: 'توضیح ساخته‌شده دود',
    status: 'spec',
    assignee: null,
    assignee_id: null,
  })
  await expect(createDialog).toHaveCount(0)
  await expect(page.getByText('Card created.')).toBeVisible()
  await expect(page.locator(`[data-card-id="${created.id}"]`)).toContainText(
    unique,
  )

  const details = await openCardDetails(page, created.id)

  // Edit with trimmed Persian text and verify the persisted API row.
  const editedTitle = `عنوان ویرایش‌شده ${Date.now()}`
  await details.getByRole('button', { name: 'Edit' }).click()
  await details.locator('#edit-card-title').fill(`  ${editedTitle}  `)
  await details.locator('#edit-card-description').fill('  توضیح ویرایش‌شده  ')
  await details.getByRole('button', { name: 'Save Changes' }).click()
  await expect(details.getByRole('button', { name: 'Edit' })).toBeVisible()
  await expect(details.locator('.card-details-fields')).toContainText(
    editedTitle,
  )
  await expect(details.locator('.card-details-fields')).toContainText(
    'توضیح ویرایش‌شده',
  )

  let cardResponse = await request.get(`/cards/${created.id}`, {
    headers: authHeaders(token),
  })
  expect(cardResponse.status()).toBe(200)
  let card = (await cardResponse.json()) as SeedCard
  expect(card).toMatchObject({
    title: editedTitle,
    description: 'توضیح ویرایش‌شده',
    status: 'spec',
  })

  // Status transition spec -> ready through the real PATCH endpoint.
  await details.getByRole('button', { name: 'Next Stage' }).click()
  await expect(
    details.locator('.card-detail-row').filter({ hasText: 'Status' }),
  ).toContainText('ready')
  await expect(
    page.locator(`.column[data-status="ready"] [data-card-id="${created.id}"]`),
  ).toHaveCount(1)
  cardResponse = await request.get(`/cards/${created.id}`, {
    headers: authHeaders(token),
  })
  card = (await cardResponse.json()) as SeedCard
  expect(card.status).toBe('ready')

  // Assignment by account ID, Assign to me, legacy free text and removal.
  await details.locator('#assignee-id-input').fill(String(USERS.admin.id))
  await details.getByRole('button', { name: 'Save Assignment' }).click()
  await expect(details.locator('.card-details-fields')).toContainText(
    `Account #${USERS.admin.id}`,
  )
  cardResponse = await request.get(`/cards/${created.id}`, {
    headers: authHeaders(token),
  })
  card = (await cardResponse.json()) as SeedCard
  expect(card).toMatchObject({
    assignee: null,
    assignee_id: USERS.admin.id,
  })

  await details.getByRole('button', { name: 'Assign to me' }).click()
  await expect(details.locator('.card-details-fields')).toContainText(
    `Account #${USERS.member.id} (you)`,
  )
  cardResponse = await request.get(`/cards/${created.id}`, {
    headers: authHeaders(token),
  })
  card = (await cardResponse.json()) as SeedCard
  expect(card).toMatchObject({
    assignee: null,
    assignee_id: USERS.member.id,
  })

  await details.locator('#assignee-input').fill('  نام آزاد دود  ')
  await details.getByRole('button', { name: 'Save Assignment' }).click()
  await expect(details.locator('.card-details-fields')).toContainText(
    'نام آزاد دود',
  )
  cardResponse = await request.get(`/cards/${created.id}`, {
    headers: authHeaders(token),
  })
  card = (await cardResponse.json()) as SeedCard
  expect(card).toMatchObject({
    assignee: 'نام آزاد دود',
    assignee_id: null,
  })

  await details.getByRole('button', { name: 'Remove Assignment' }).click()
  await expect(details.locator('.card-details-fields')).toContainText(
    'Unassigned',
  )
  cardResponse = await request.get(`/cards/${created.id}`, {
    headers: authHeaders(token),
  })
  card = (await cardResponse.json()) as SeedCard
  expect(card).toMatchObject({ assignee: null, assignee_id: null })

  // Comments persist with the verified author from the real session.
  await expect(details.locator('.comment-item')).toHaveCount(0)
  await details.locator('#comment-text').fill('  نظر جدید دود  ')
  await details.getByRole('button', { name: 'Add Comment' }).click()
  await expect(details.locator('.comment-item')).toHaveCount(1)
  await expect(details.locator('.comment-item')).toContainText(
    'نظر جدید دود',
  )
  await expect(details.locator('.comment-item')).toContainText(
    USERS.member.username,
  )
  await expect(details.locator('#comment-text')).toHaveValue('')

  const commentsResponse = await request.get(`/cards/${created.id}/comments`, {
    headers: authHeaders(token),
  })
  expect(commentsResponse.status()).toBe(200)
  const comments = (await commentsResponse.json()) as Array<{
    card_id: number
    author: string
    text: string
  }>
  expect(comments).toEqual([
    expect.objectContaining({
      card_id: created.id,
      author: USERS.member.username,
      text: 'نظر جدید دود',
    }),
  ])

  await details.getByRole('button', { name: 'Close' }).click()
  await page.reload()
  await expect(page.locator(`[data-card-id="${created.id}"]`)).toContainText(
    editedTitle,
  )
})

test('deletion permissions: member controls are hidden and admin delete confirms and persists', async ({
  page,
  request,
}) => {
  await signIn(page, USERS.member)
  let dialog = await openCardDetails(page, 1)
  await expect(dialog.getByRole('button', { name: 'Delete' })).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Close' }).click()

  await page.locator('#logout-btn').click()
  await expect(page.locator('#login-form')).toBeVisible()

  await signIn(page, USERS.admin)
  const adminSession = await storedSession(page)
  const adminToken = adminSession?.token as string

  const createResponse = await request.post('/cards', {
    headers: authHeaders(adminToken),
    data: {
      title: 'Smoke Delete Target',
      description: 'Disposable deletion target',
    },
  })
  expect(createResponse.status()).toBe(201)
  const target = (await createResponse.json()) as SeedCard

  await page.reload()
  await expect(page.locator(`[data-card-id="${target.id}"]`)).toBeVisible()
  dialog = await openCardDetails(page, target.id)
  await expect(dialog.getByRole('button', { name: 'Delete' })).toBeVisible()

  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe(
      'Are you sure you want to delete this card?',
    )
    await confirmDialog.dismiss()
  })
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toBeVisible()
  let stillThere = await request.get(`/cards/${target.id}`, {
    headers: authHeaders(adminToken),
  })
  expect(stillThere.status()).toBe(200)

  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe(
      'Are you sure you want to delete this card?',
    )
    await confirmDialog.accept()
  })
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator(`[data-card-id="${target.id}"]`)).toHaveCount(0)
  stillThere = await request.get(`/cards/${target.id}`, {
    headers: authHeaders(adminToken),
  })
  expect(stillThere.status()).toBe(404)
  expect(await stillThere.json()).toEqual({ detail: 'Card not found' })
})

test('agent role hides forbidden moves in the browser and completes an allowed real transition', async ({
  page,
  request,
}) => {
  await signIn(page, USERS.agent)
  const session = await storedSession(page)
  const token = session?.token as string
  expect(token).toBeTruthy()

  // spec -> ready and review -> done are denied for agents and not offered.
  let dialog = await openCardDetails(page, 1)
  await expect(dialog.getByRole('button', { name: 'Next Stage' })).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: 'Delete' })).toHaveCount(0)
  await expect(dialog.getByRole('button', { name: 'Edit' })).toBeVisible()
  await dialog.getByRole('button', { name: 'Close' }).click()

  dialog = await openCardDetails(page, 4)
  await expect(dialog.getByRole('button', { name: 'Next Stage' })).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Close' }).click()

  // ready -> in_progress remains available and persists through real FastAPI.
  dialog = await openCardDetails(page, 2)
  await expect(dialog.getByRole('button', { name: 'Next Stage' })).toBeVisible()
  await dialog.getByRole('button', { name: 'Next Stage' }).click()
  await expect(
    dialog.locator('.card-detail-row').filter({ hasText: 'Status' }),
  ).toContainText('in progress')
  const cardResponse = await request.get('/cards/2', {
    headers: authHeaders(token),
  })
  expect(cardResponse.status()).toBe(200)
  expect(await cardResponse.json()).toMatchObject({
    id: 2,
    status: 'in_progress',
  })
})

test('safe API error contracts (401/403/404/409/422) hold on real FastAPI', async ({
  request,
}) => {
  const memberToken = await loginViaApi(request, USERS.member)
  const agentToken = await loginViaApi(request, USERS.agent)

  const unauthorized = await request.get('/cards')
  expect(unauthorized.status()).toBe(401)
  expect(await unauthorized.json()).toEqual({ detail: 'Not authenticated' })

  const missingTitle = await request.post('/cards', {
    headers: authHeaders(memberToken),
    data: { description: 'No title' },
  })
  expect(missingTitle.status()).toBe(422)

  const conflictingAssignment = await request.post('/cards', {
    headers: authHeaders(memberToken),
    data: {
      title: 'Smoke conflicting assignment',
      assignee: 'Smoke Person',
      assignee_id: USERS.member.id,
    },
  })
  expect(conflictingAssignment.status()).toBe(422)
  const conflictBody = await conflictingAssignment.text()
  expect(conflictBody).toContain(
    "Cannot set both 'assignee' and 'assignee_id'",
  )

  const unknownAssignee = await request.post('/cards', {
    headers: authHeaders(memberToken),
    data: { title: 'Smoke unknown assignee', assignee_id: 999999 },
  })
  expect(unknownAssignee.status()).toBe(422)
  expect(await unknownAssignee.json()).toEqual({
    detail: 'Assignee does not reference a known user',
  })

  const illegalTransition = await request.patch('/cards/1', {
    headers: authHeaders(memberToken),
    data: { status: 'done' },
  })
  expect(illegalTransition.status()).toBe(409)
  expect(await illegalTransition.json()).toEqual({
    detail: 'Illegal card status transition',
  })

  const agentForbidden = await request.patch('/cards/1', {
    headers: authHeaders(agentToken),
    data: { status: 'ready' },
  })
  expect(agentForbidden.status()).toBe(403)
  expect(await agentForbidden.json()).toEqual({
    detail: 'Agents cannot approve specs or move cards to done',
  })

  const unchanged = await request.get('/cards/1', {
    headers: authHeaders(memberToken),
  })
  expect(unchanged.status()).toBe(200)
  expect(await unchanged.json()).toMatchObject({ id: 1, status: 'spec' })

  const memberDelete = await request.delete('/cards/1', {
    headers: authHeaders(memberToken),
  })
  expect(memberDelete.status()).toBe(403)
  expect(await memberDelete.json()).toEqual({
    detail: 'Admin privileges required',
  })

  const missingCard = await request.get('/cards/999999', {
    headers: authHeaders(memberToken),
  })
  expect(missingCard.status()).toBe(404)
  expect(await missingCard.json()).toEqual({ detail: 'Card not found' })

  const commentOnMissing = await request.post('/cards/999999/comments', {
    headers: authHeaders(memberToken),
    data: { text: 'Orphan comment' },
  })
  expect(commentOnMissing.status()).toBe(404)
  expect(await commentOnMissing.json()).toEqual({ detail: 'Card not found' })

  const invalidFilter = await request.get('/cards?assignee=0', {
    headers: authHeaders(memberToken),
  })
  expect(invalidFilter.status()).toBe(422)
})

test('logout revokes the real server session and a 401 returns to login with expiry message', async ({
  page,
  request,
}) => {
  await signIn(page, USERS.member)
  let session = await storedSession(page)
  const firstToken = session?.token as string
  expect(firstToken).toBeTruthy()

  const logoutResponsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/auth/logout' &&
      response.request().method() === 'POST',
  )
  await page.locator('#logout-btn').click()
  await expect(page.locator('#login-form')).toBeVisible()
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()
  const logoutResponse = await logoutResponsePromise
  expect(logoutResponse.status()).toBe(204)

  const meAfterLogout = await request.get('/auth/me', {
    headers: authHeaders(firstToken),
  })
  expect(meAfterLogout.status()).toBe(401)
  expect(await meAfterLogout.json()).toEqual({
    detail: 'Invalid or expired token',
  })

  await signIn(page, USERS.member)
  session = await storedSession(page)
  const secondToken = session?.token as string
  expect(secondToken).toBeTruthy()

  // Simulate server-side expiry/revocation by logging the token out directly.
  const revokeResponse = await request.post('/auth/logout', {
    headers: authHeaders(secondToken),
  })
  expect(revokeResponse.status()).toBe(204)

  await page.getByLabel('My Cards').click()
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.locator('#login-error')).toHaveText(
    'Your session expired. Please sign in again.',
  )
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()
})
