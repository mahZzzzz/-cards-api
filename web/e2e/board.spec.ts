import { test, expect } from './fixtures'
import {
  TOKENS,
  USERS,
  getMockState,
  openCardDetails,
  resetMock,
  signIn,
} from './fixtures'

test.beforeEach(async () => {
  await resetMock()
})

test('board renders the five columns in order with Persian text and escaped content', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  const columns = page.locator('.column')
  await expect(columns).toHaveCount(5)
  await expect(columns.locator('h2')).toHaveText([
    'Specification',
    'Ready',
    'In Progress',
    'Review',
    'Done',
  ])
  await expect(
    page.locator('.column[data-status="spec"] [data-card-id]'),
  ).toHaveCount(2)

  const persianCard = page.locator('[data-card-id="1"]')
  const title = persianCard.locator('h3')
  const description = persianCard.locator('p')
  await expect(title).toHaveText('کارت آزمایشی')
  await expect(description).toHaveText('توضیح فارسی کارت')
  await expect(title).toHaveAttribute('dir', 'auto')
  await expect(description).toHaveAttribute('dir', 'auto')
  expect(await title.evaluate((element) => getComputedStyle(element).direction)).toBe(
    'rtl',
  )
  await expect(persianCard).toHaveAccessibleName('View details for کارت آزمایشی')
})

test('cards can be opened with keyboard and the details modal traps and restores focus', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  const card = page.locator('[data-card-id="1"]')
  await card.focus()
  await page.keyboard.press('Enter')

  const dialog = page.getByRole('dialog', { name: 'Card Details' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeFocused()

  await expect(dialog.locator('.card-details-fields')).toContainText(
    'کارت آزمایشی',
  )
  await expect(dialog.locator('.card-details-fields')).toContainText(
    'توضیح فارسی کارت',
  )
  await expect(dialog.locator('.card-details-fields')).toContainText(
    'Unassigned',
  )
  await expect(dialog.locator('.comment-item')).toContainText('نظر آزمایشی')

  // Tab wraps from the last control (Close) to the first assignment input.
  await page.keyboard.press('Tab')
  await expect(dialog.locator('#assignee-input')).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeFocused()

  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(card).toBeFocused()

  // Backdrop click closes, but clicking inside the dialog does not.
  await card.click()
  await expect(dialog).toBeVisible()
  await dialog.locator('#card-details-title').click()
  await expect(dialog).toBeVisible()
  await page.locator('.modal-backdrop').click({ position: { x: 5, y: 5 } })
  await expect(dialog).toHaveCount(0)
  await expect(card).toBeFocused()
})

test('editing a card trims input, preserves Persian text and keeps validation local', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 1)

  await dialog.getByRole('button', { name: 'Edit' }).click()
  await expect(dialog.locator('#edit-card-title')).toHaveValue('کارت آزمایشی')

  await dialog.locator('#edit-card-title').fill('   ')
  await dialog.getByRole('button', { name: 'Save Changes' }).click()
  await expect(dialog.getByRole('alert')).toHaveText(
    'Please check the title and description lengths.',
  )
  await expect(dialog.locator('#edit-card-title')).toBeVisible()
  expect(
    (await getMockState()).requests.some(
      (request) => request.method === 'PATCH',
    ),
  ).toBe(false)

  const persianTitle = '  عنوان ویرایش‌شده  '
  const persianDescription = '  توضیح ویرایش‌شده  '
  await dialog.locator('#edit-card-title').fill(persianTitle)
  await dialog.locator('#edit-card-description').fill(persianDescription)
  await dialog.getByRole('button', { name: 'Save Changes' }).click()

  await expect(dialog.getByRole('button', { name: 'Edit' })).toBeVisible()
  await expect(dialog.locator('.card-details-fields')).toContainText(
    'عنوان ویرایش‌شده',
  )
  await expect(dialog.locator('.card-details-fields')).toContainText(
    'توضیح ویرایش‌شده',
  )
  await expect(page.locator('[data-card-id="1"] h3')).toHaveText(
    'عنوان ویرایش‌شده',
  )

  const state = await getMockState()
  const patch = state.requests.find(
    (request) => request.method === 'PATCH' && request.path === '/cards/1',
  )
  expect(patch?.body).toEqual({
    title: 'عنوان ویرایش‌شده',
    description: 'توضیح ویرایش‌شده',
  })
  expect(state.cards.find((card) => card.id === 1)?.title).toBe(
    'عنوان ویرایش‌شده',
  )
})

test('status transitions advance member cards and keep the filtered board consistent', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 2)

  await dialog.getByRole('button', { name: 'Next Stage' }).click()
  await expect(
    dialog.locator('.card-detail-row').filter({ hasText: 'Status' }),
  ).toContainText('in progress', { timeout: 1500 })
  await expect(page.locator('.column[data-status="in_progress"] [data-card-id="2"]')).toHaveCount(1)

  const state = await getMockState()
  const patch = state.requests.find(
    (request) => request.method === 'PATCH' && request.path === '/cards/2',
  )
  expect(patch?.body).toEqual({ status: 'in_progress' })
})

test('status transitions and terminal handling work after a restored-session reload', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await page.reload()
  await expect(page.locator('[data-card-id="2"]')).toBeVisible()

  const dialog = await openCardDetails(page, 2)
  await dialog.getByRole('button', { name: 'Next Stage' }).click()
  await expect(
    dialog.locator('.card-detail-row').filter({ hasText: 'Status' }),
  ).toContainText('in progress')
  await expect(
    page.locator('.column[data-status="in_progress"] [data-card-id="2"]'),
  ).toHaveCount(1)

  const state = await getMockState()
  const patch = state.requests.find(
    (request) => request.method === 'PATCH' && request.path === '/cards/2',
  )
  expect(patch?.body).toEqual({ status: 'in_progress' })

  // A terminal card refuses the action locally without sending a PATCH.
  await dialog.getByRole('button', { name: 'Close' }).click()
  const doneDialog = await openCardDetails(page, 5)
  await doneDialog.getByRole('button', { name: 'Next Stage' }).click()
  await expect(doneDialog.getByRole('alert')).toHaveText(
    'This card cannot move to another stage.',
  )
  const afterTerminal = await getMockState()
  expect(
    afterTerminal.requests.filter(
      (request) => request.method === 'PATCH' && request.path === '/cards/5',
    ),
  ).toHaveLength(0)
})

test('agent role hides forbidden approval moves and delete controls', async ({
  page,
}) => {
  await signIn(page, USERS.agent)

  const specDialog = await openCardDetails(page, 1)
  await expect(specDialog.getByRole('button', { name: 'Next Stage' })).toHaveCount(0)
  await expect(specDialog.getByRole('button', { name: 'Delete' })).toHaveCount(0)
  await expect(specDialog.getByRole('button', { name: 'Edit' })).toBeVisible()
  await specDialog.getByRole('button', { name: 'Close' }).click()

  const reviewDialog = await openCardDetails(page, 4)
  await expect(reviewDialog.getByRole('button', { name: 'Next Stage' })).toHaveCount(0)
  await reviewDialog.getByRole('button', { name: 'Close' }).click()
})

test('agent allowed transitions work after a fresh login', async ({ page }) => {
  await signIn(page, USERS.agent)

  const readyDialog = await openCardDetails(page, 2)
  await expect(readyDialog.getByRole('button', { name: 'Next Stage' })).toBeVisible()
  await readyDialog.getByRole('button', { name: 'Next Stage' }).click()
  await expect(
    readyDialog.locator('.card-detail-row').filter({ hasText: 'Status' }),
  ).toContainText('in progress')
  const state = await getMockState()
  const patch = state.requests.find(
    (request) => request.method === 'PATCH' && request.path === '/cards/2',
  )
  expect(patch?.body).toEqual({ status: 'in_progress' })
})

test('agent allowed transitions work after a restored-session reload', async ({
  page,
}) => {
  await signIn(page, USERS.agent)
  await page.reload()
  await expect(page.locator('[data-card-id="2"]')).toBeVisible()

  const readyDialog = await openCardDetails(page, 2)
  await expect(readyDialog.getByRole('button', { name: 'Next Stage' })).toBeVisible()
  await readyDialog.getByRole('button', { name: 'Next Stage' }).click()
  await expect(
    readyDialog.locator('.card-detail-row').filter({ hasText: 'Status' }),
  ).toContainText('in progress')
  const state = await getMockState()
  const patch = state.requests.find(
    (request) => request.method === 'PATCH' && request.path === '/cards/2',
  )
  expect(patch?.body).toEqual({ status: 'in_progress' })
})

test('My Cards filters by verified identity and mutations refresh the active filter', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  await page.getByLabel('My Cards').check()

  await expect(page.locator('.board [data-card-id]')).toHaveCount(1)
  await expect(page.locator('[data-card-id="3"]')).toBeVisible()
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  await expect(page.locator('#my-cards-status')).toHaveText(
    'My Cards: showing 1 assigned card(s) for account #2.',
  )

  let state = await getMockState()
  const filteredRequest = state.requests.find(
    (request) => request.path === '/cards' && request.query.assignee === '2',
  )
  expect(filteredRequest?.token).toBe('token-member-test')

  // Removing the assignment from a filtered card refreshes with ?assignee=2.
  const dialog = await openCardDetails(page, 3)
  await dialog.getByRole('button', { name: 'Remove Assignment' }).click()
  await expect(dialog.locator('.card-details-fields')).toContainText('Unassigned')
  await page.keyboard.press('Escape')
  await expect(page.locator('.board')).toHaveCount(0)
  await expect(page.getByText('No cards yet.')).toBeVisible()
  await expect(page.locator('#my-cards-status')).toHaveText(
    'My Cards: no cards are assigned to account #2.',
  )
  state = await getMockState()
  const lastGet = state.requests
    .filter((request) => request.method === 'GET' && request.path === '/cards')
    .at(-1)
  expect(lastGet?.query.assignee).toBe('2')

  // All Cards shows the same card with the updated assignment.
  await page.getByLabel('My Cards').uncheck()
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  await expect(page.locator('[data-card-id="3"]')).toBeVisible()
  await expect(page.locator('[data-card-id="3"]')).toContainText('Member card')
  state = await getMockState()
  const allCardsRequest = state.requests
    .filter((request) => request.method === 'GET' && request.path === '/cards')
    .at(-1)
  expect(allCardsRequest?.query.assignee).toBeUndefined()
})

test('admin My Cards shows only cards assigned to the verified admin account', async ({
  page,
}) => {
  await signIn(page, USERS.admin)
  await page.getByLabel('My Cards').check()

  await expect(page.locator('.board [data-card-id]')).toHaveCount(1)
  await expect(page.locator('[data-card-id="6"]')).toBeVisible()
  await expect(page.locator('#my-cards-status')).toHaveText(
    'My Cards: showing 1 assigned card(s) for account #1.',
  )
})

test('a late My Cards response cannot overwrite All Cards after a rapid filter switch', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  let releaseFiltered
  const filteredGate = new Promise((resolve) => {
    releaseFiltered = resolve
  })
  let filteredStartedResolve
  const filteredStarted = new Promise((resolve) => {
    filteredStartedResolve = resolve
  })
  let filteredServedResolve
  const filteredServed = new Promise((resolve) => {
    filteredServedResolve = resolve
  })
  const staleFilteredCards = [
    {
      id: 3,
      title: 'Member card',
      description: 'Assigned to member',
      status: 'in_progress',
      assignee: null,
      assignee_id: 2,
    },
  ]

  await page.route('**/cards*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (
      request.method() === 'GET' &&
      url.pathname === '/cards' &&
      url.searchParams.get('assignee') === '2'
    ) {
      filteredStartedResolve()
      await filteredGate
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(staleFilteredCards),
      })
      filteredServedResolve()
      return
    }

    await route.continue()
  })

  const myCards = page.getByLabel('My Cards')
  await myCards.check()
  await filteredStarted
  await myCards.uncheck()

  // The newer All Cards load finishes first.
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  await expect(myCards).not.toBeChecked()

  const staleResponse = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return (
      response.request().method() === 'GET' &&
      url.pathname === '/cards' &&
      url.searchParams.get('assignee') === '2'
    )
  })
  releaseFiltered()
  await filteredServed
  const response = await staleResponse
  await response.finished()
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)))

  // The older filtered response must not replace the newer All Cards result.
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()
  await expect(page.locator('#my-cards-status')).toHaveCount(0)
  await expect(myCards).not.toBeChecked()
  await expect(page.getByText('Loading cards...')).toHaveCount(0)
})

test('a stale board response from the previous session cannot alter the next session', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  let releaseMemberRequest
  const memberGate = new Promise((resolve) => {
    releaseMemberRequest = resolve
  })
  let memberStartedResolve
  const memberStarted = new Promise((resolve) => {
    memberStartedResolve = resolve
  })
  let memberServedResolve
  const memberServed = new Promise((resolve) => {
    memberServedResolve = resolve
  })
  const staleMemberCards = [
    {
      id: 999,
      title: 'Stale member card',
      description: 'Must be ignored after logout',
      status: 'spec',
      assignee: null,
      assignee_id: 2,
    },
  ]

  await page.route('**/cards*', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    if (
      request.method() === 'GET' &&
      url.pathname === '/cards' &&
      request.headers().authorization === `Bearer ${TOKENS.member}`
    ) {
      memberStartedResolve()
      await memberGate
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(staleMemberCards),
      })
      memberServedResolve()
      return
    }

    await route.continue()
  })

  await page.getByLabel('My Cards').check()
  await memberStarted

  await page.locator('#logout-btn').click()
  await expect(page.locator('#login-form')).toBeVisible()
  await page.getByLabel('Username').fill('admin')
  await page.getByLabel('Password').fill('admin-pass')
  await page.locator('#login-submit-btn').click()
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as admin (admin)',
  )
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  await expect(page.locator('[data-card-id="6"]')).toBeVisible()

  const staleResponse = page.waitForResponse((response) => {
    const url = new URL(response.url())
    return (
      response.request().method() === 'GET' &&
      url.pathname === '/cards' &&
      response.request().headers().authorization === `Bearer ${TOKENS.member}`
    )
  })
  releaseMemberRequest()
  await memberServed
  const response = await staleResponse
  await response.finished()
  await page.evaluate(() => new Promise((resolve) => setTimeout(resolve, 0)))

  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as admin (admin)',
  )
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  await expect(page.locator('[data-card-id="999"]')).toHaveCount(0)
  await expect(page.locator('#my-cards-status')).toHaveCount(0)
  await expect(page.getByLabel('My Cards')).not.toBeChecked()
})

test('mutation refresh after fresh login reloads the active My Cards filter once', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  let state = await getMockState()
  expect(
    state.requests.filter(
      (request) => request.method === 'GET' && request.path === '/cards',
    ),
  ).toHaveLength(1)

  await page.getByLabel('My Cards').check()
  await expect(page.locator('.board [data-card-id]')).toHaveCount(1)
  const dialog = await openCardDetails(page, 3)
  await dialog.getByRole('button', { name: 'Next Stage' }).click()
  await expect(
    dialog.locator('.card-detail-row').filter({ hasText: 'Status' }),
  ).toContainText('review')
  await expect(
    page.locator('.column[data-status="review"] [data-card-id="3"]'),
  ).toHaveCount(1)

  state = await getMockState()
  const boardLoads = state.requests.filter(
    (request) => request.method === 'GET' && request.path === '/cards',
  )
  // Initial All Cards load, the toggle's My Cards load, one mutation refresh.
  expect(boardLoads).toHaveLength(3)
  expect(
    boardLoads.filter((request) => request.query.assignee === '2'),
  ).toHaveLength(2)
  expect(boardLoads.at(-1)?.query.assignee).toBe('2')
  expect(
    state.requests.filter(
      (request) => request.method === 'PATCH' && request.path === '/cards/3',
    ),
  ).toHaveLength(1)
})

test('assignment supports account ID, Assign to me, legacy text, removal and local conflict validation', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 1)

  // Both fields edited at once is a local conflict with no PATCH.
  await dialog.locator('#assignee-input').fill('Ali')
  await dialog.locator('#assignee-id-input').fill('4')
  await dialog.getByRole('button', { name: 'Save Assignment' }).click()
  await expect(dialog.getByRole('alert')).toContainText(
    "Cannot set both 'assignee' and 'assignee_id'",
  )
  expect(
    (await getMockState()).requests.some(
      (request) => request.method === 'PATCH',
    ),
  ).toBe(false)

  // Clear the name and save the account ID.
  await dialog.locator('#assignee-input').fill('')
  await dialog.locator('#assignee-id-input').fill('4')
  await dialog.getByRole('button', { name: 'Save Assignment' }).click()
  await expect(dialog.locator('.card-details-fields')).toContainText('Account #4')

  let state = await getMockState()
  let patches = state.requests.filter(
    (request) => request.method === 'PATCH' && request.path === '/cards/1',
  )
  expect(patches.at(-1)?.body).toEqual({ assignee_id: 4 })
  expect(state.cards.find((card) => card.id === 1)).toMatchObject({
    assignee: null,
    assignee_id: 4,
  })

  await dialog.getByRole('button', { name: 'Assign to me' }).click()
  await expect(dialog.locator('.card-details-fields')).toContainText(
    'Account #2 (you)',
  )
  state = await getMockState()
  patches = state.requests.filter(
    (request) => request.method === 'PATCH' && request.path === '/cards/1',
  )
  expect(patches.at(-1)?.body).toEqual({ assignee_id: 2 })

  await dialog.getByRole('button', { name: 'Remove Assignment' }).click()
  await expect(dialog.locator('.card-details-fields')).toContainText('Unassigned')
  state = await getMockState()
  patches = state.requests.filter(
    (request) => request.method === 'PATCH' && request.path === '/cards/1',
  )
  expect(patches.at(-1)?.body).toEqual({ assignee_id: null })

  // Legacy free-text assignment keeps exact Persian text and clears by name.
  await dialog.getByRole('button', { name: 'Close' }).click()
  const legacyDialog = await openCardDetails(page, 2)
  await expect(legacyDialog.locator('.card-details-fields')).toContainText(
    'Legacy Person',
  )
  await legacyDialog.locator('#assignee-input').fill('نام جدید')
  await legacyDialog.getByRole('button', { name: 'Save Assignment' }).click()
  await expect(legacyDialog.locator('.card-details-fields')).toContainText(
    'نام جدید',
  )
  state = await getMockState()
  expect(
    state.requests
      .filter(
        (request) =>
          request.method === 'PATCH' && request.path === '/cards/2',
      )
      .at(-1)?.body,
  ).toEqual({ assignee: 'نام جدید' })

  await legacyDialog.getByRole('button', { name: 'Remove Assignment' }).click()
  await expect(legacyDialog.locator('.card-details-fields')).toContainText(
    'Unassigned',
  )
  state = await getMockState()
  expect(
    state.requests
      .filter(
        (request) =>
          request.method === 'PATCH' && request.path === '/cards/2',
      )
      .at(-1)?.body,
  ).toEqual({ assignee: null })
})

test('comments render existing and new Persian comments and clear the form on success', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 1)

  await expect(dialog.locator('.comment-item')).toHaveCount(1)
  await expect(dialog.locator('.comment-item')).toContainText('نظر آزمایشی')

  await dialog.locator('#comment-text').fill('  نظر جدید  ')
  await dialog.getByRole('button', { name: 'Add Comment' }).click()

  await expect(dialog.locator('.comment-item')).toHaveCount(2)
  await expect(dialog.locator('.comment-item').last()).toContainText('نظر جدید')
  await expect(dialog.locator('#comment-text')).toHaveValue('')

  const state = await getMockState()
  const post = state.requests.find(
    (request) =>
      request.method === 'POST' && request.path === '/cards/1/comments',
  )
  expect(post?.body).toEqual({ text: 'نظر جدید' })
  expect(state.comments.at(-1)).toMatchObject({
    card_id: 1,
    author: 'member',
    text: 'نظر جدید',
  })
})

test('member and agent users do not see Delete in card details', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  let dialog = await openCardDetails(page, 2)
  await expect(dialog.getByRole('button', { name: 'Delete' })).toHaveCount(0)
  await dialog.getByRole('button', { name: 'Close' }).click()

  await page.locator('#logout-btn').click()
  await signIn(page, USERS.agent)
  dialog = await openCardDetails(page, 2)
  await expect(dialog.getByRole('button', { name: 'Delete' })).toHaveCount(0)
})

test('fresh UI login admin deletion confirms and updates the board', async ({
  page,
}) => {
  await signIn(page, USERS.admin)
  const dialog = await openCardDetails(page, 1)
  await expect(dialog.getByRole('button', { name: 'Delete' })).toBeVisible()

  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe(
      'Are you sure you want to delete this card?',
    )
    await confirmDialog.accept()
  })
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  const state = await getMockState()
  expect(state.cards.some((card) => card.id === 1)).toBe(false)
  expect(
    state.requests.some(
      (request) =>
        request.method === 'DELETE' && request.path === '/cards/1',
    ),
  ).toBe(true)
})

test('admin deletion requires confirmation and updates the board after session restore', async ({
  page,
}) => {
  await signIn(page, USERS.admin)
  await page.reload()
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()
  const dialog = await openCardDetails(page, 1)
  await expect(dialog.getByRole('button', { name: 'Delete' })).toBeVisible()

  // Dismissing the native confirmation sends no DELETE.
  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe(
      'Are you sure you want to delete this card?',
    )
    await confirmDialog.dismiss()
  })
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toBeVisible()
  expect(
    (await getMockState()).requests.some(
      (request) => request.method === 'DELETE',
    ),
  ).toBe(false)

  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe(
      'Are you sure you want to delete this card?',
    )
    await confirmDialog.accept()
  })
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  const state = await getMockState()
  expect(state.cards.some((card) => card.id === 1)).toBe(false)
  expect(
    state.requests.some(
      (request) =>
        request.method === 'DELETE' && request.path === '/cards/1',
    ),
  ).toBe(true)
})
