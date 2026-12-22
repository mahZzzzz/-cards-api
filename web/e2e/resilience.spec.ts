import { test, expect } from './fixtures'
import {
  USERS,
  configureMock,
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

test('a lost response after Create Card warns and blocks retry until acknowledged', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    dropNext: [{ method: 'POST', path: '/cards' }],
  })

  await page.locator('.board-create-button').click()
  const dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await dialog.locator('#create-card-title').fill('کارت تکراری')
  const createButton = dialog.getByRole('button', { name: 'Create Card' })
  await createButton.click()

  await expect(dialog.locator('#create-card-error')).toHaveText(
    'The connection was lost after the request was sent. ' +
      'The card may already have been created. ' +
      'Check the board before trying again.',
  )
  await expect(dialog).toBeVisible()
  await expect(createButton).toBeDisabled()

  let state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'کارت تکراری'),
  ).toHaveLength(1)
  expect(state.requests.at(-1)?.status).toBe('dropped')
  expect(
    state.requests.filter(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toHaveLength(1)

  await dialog.locator('#create-card-ambiguous-ack').check()
  await expect(createButton).toBeEnabled()
  await createButton.click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByText('Card created.')).toBeVisible()

  state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'کارت تکراری'),
  ).toHaveLength(2)
  expect(
    state.requests.filter(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toHaveLength(2)
})

test('a lost response after a comment warns and blocks retry until acknowledged', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 1)
  await configureMock({
    dropNext: [{ method: 'POST', path: '/cards/1/comments' }],
  })

  await dialog.locator('#comment-text').fill('نظر تکراری')
  const addButton = dialog.getByRole('button', { name: 'Add Comment' })
  await addButton.click()
  await expect(dialog.getByRole('alert')).toHaveText(
    'The connection was lost after the request was sent. ' +
      'The comment may already have been added. ' +
      'Check the comments before trying again.',
  )
  await expect(addButton).toBeDisabled()

  let state = await getMockState()
  expect(
    state.comments.filter((comment) => comment.text === 'نظر تکراری'),
  ).toHaveLength(1)
  expect(
    state.requests.filter(
      (request) =>
        request.method === 'POST' && request.path === '/cards/1/comments',
    ),
  ).toHaveLength(1)

  const acknowledgement = dialog.locator('#comment-ambiguous-ack')
  await dialog.locator('#comment-text').focus()
  await page.keyboard.press('Tab')
  await expect(acknowledgement).toBeFocused()
  expect(
    await acknowledgement.evaluate((element) => {
      const style = getComputedStyle(element)
      return {
        style: style.outlineStyle,
        width: style.outlineWidth,
        color: style.outlineColor,
      }
    }),
  ).toEqual({
    style: 'solid',
    width: '2px',
    color: 'rgb(79, 70, 229)',
  })
  await acknowledgement.check()
  await expect(addButton).toBeEnabled()
  await addButton.click()
  await expect(dialog.locator('.comment-item')).toHaveCount(3)

  state = await getMockState()
  expect(
    state.comments.filter((comment) => comment.text === 'نظر تکراری'),
  ).toHaveLength(2)
  expect(
    state.requests.filter(
      (request) =>
        request.method === 'POST' && request.path === '/cards/1/comments',
    ),
  ).toHaveLength(2)
})

test('a lost response after assistant confirmation warns and blocks retry until acknowledged', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()
  await expect(page.locator('.assistant-proposal')).toBeVisible()
  await configureMock({
    dropNext: [{ method: 'POST', path: '/cards' }],
  })

  const confirmButton = page.locator('#assistant-confirm-btn')
  await confirmButton.click()
  await expect(page.locator('#assistant-status')).toHaveText(
    'The connection was lost after the request was sent. ' +
      'The change may already have been applied. ' +
      'Check the board and comments before trying again.',
  )
  await expect(page.locator('.assistant-proposal')).toBeVisible()
  await expect(confirmButton).toBeDisabled()

  let state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'کارت دستیار'),
  ).toHaveLength(1)
  expect(
    state.requests.filter(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toHaveLength(1)

  await page.locator('#assistant-ambiguous-ack').check()
  await expect(confirmButton).toBeEnabled()
  await confirmButton.click()
  await expect(page.locator('#assistant-status')).toHaveText('Change saved.')
  state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'کارت دستیار'),
  ).toHaveLength(2)
  expect(
    state.requests.filter(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toHaveLength(2)
})

test('a lost response during PRD card creation warns, stops posting and blocks retry until acknowledged', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    dropNext: [{ method: 'POST', path: '/cards' }],
  })

  await page.locator('#prd-file').setInputFiles({
    name: 'spec.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.locator('#prd-generate-btn').click()
  await expect(page.locator('.prd-draft-card')).toHaveCount(2)

  await page.locator('#prd-select-all-btn').click()
  const addButton = page.locator('#prd-add-selected-btn')
  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe('Add 2 selected cards to the board?')
    await confirmDialog.accept()
  })
  await addButton.click()

  const warning =
    'The connection was lost after the request was sent. ' +
    'A selected card may already have been added. ' +
    'Check the board before trying again.'
  await expect(page.locator('#prd-upload-status')).toHaveText(warning)
  await expect(page.locator('#prd-upload-status')).toHaveAttribute(
    'role',
    'alert',
  )
  await expect(page.locator('#prd-draft-list .prd-draft-card')).toHaveCount(2)
  await expect(addButton).toBeDisabled()

  let state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'پیش‌نویس فارسی'),
  ).toHaveLength(1)
  expect(
    state.requests.filter(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toHaveLength(1)

  await page.locator('#prd-ambiguous-ack').check()
  await expect(addButton).toBeEnabled()
  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe('Add 2 selected cards to the board?')
    await confirmDialog.accept()
  })
  await addButton.click()
  await expect(page.locator('#prd-upload-status')).toHaveText(
    '2 cards added to the board. 0 cards failed.',
  )
  await expect(page.locator('#prd-draft-list .prd-draft-card')).toHaveCount(0)

  state = await getMockState()
  expect(
    state.requests.filter(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toHaveLength(3)
  expect(
    state.cards.filter((card) => card.title === 'پیش‌نویس فارسی'),
  ).toHaveLength(2)
})

test('in-flight create guards against duplicate submission until the delayed response completes', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    delay: [{ method: 'POST', path: '/cards' }],
  })

  await page.locator('.board-create-button').click()
  const dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await dialog.locator('#create-card-title').fill('Delayed card')
  await dialog.getByRole('button', { name: 'Create Card' }).click()

  await waitForMockRequest(
    (request) =>
      request.method === 'POST' &&
      request.path === '/cards' &&
      request.status === 'held',
  )
  await expect(
    dialog.getByRole('button', { name: 'Creating...' }),
  ).toBeDisabled()
  await expect(dialog.locator('#create-card-title')).toBeDisabled()

  await releaseHold('POST', '/cards')
  await expect(dialog).toHaveCount(0)
  const state = await getMockState()
  expect(
    state.requests.filter(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toHaveLength(1)
  expect(state.cards.filter((card) => card.title === 'Delayed card')).toHaveLength(
    1,
  )
})

test('a failed logout still clears local state when the server returns an error', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    forced: [
      {
        method: 'POST',
        path: '/auth/logout',
        status: 500,
        detail: 'server error',
      },
    ],
  })

  await page.locator('#logout-btn').click()
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.getByTestId('session-identity')).toHaveCount(0)
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()
  await expect(page.locator('#login-error')).toHaveCount(0)
  await waitForMockRequest(
    (request) =>
      request.method === 'POST' &&
      request.path === '/auth/logout' &&
      request.status === 500,
  )
})

test('a dropped logout request still clears local state immediately', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    dropNext: [{ method: 'POST', path: '/auth/logout' }],
  })

  await page.locator('#logout-btn').click()
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.getByTestId('session-identity')).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()
  await expect(page.locator('#login-error')).toHaveCount(0)
  await waitForMockRequest(
    (request) =>
      request.method === 'POST' &&
      request.path === '/auth/logout' &&
      request.status === 'dropped',
  )
})

test('an in-flight board response from the previous session is ignored after logout', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    delay: [{ method: 'GET', path: '/cards' }],
  })

  await page.getByLabel('My Cards').check()
  const held = await waitForMockRequest(
    (request) =>
      request.method === 'GET' &&
      request.path === '/cards' &&
      request.status === 'held',
  )

  await page.locator('#logout-btn').click()
  await expect(page.locator('#login-form')).toBeVisible()
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()

  const lateResponse = page.waitForResponse(
    (response) =>
      response.url().includes('/cards') &&
      response.request().method() === 'GET',
  )
  await releaseHold('GET', '/cards')
  await waitForMockRequest(
    (request) =>
      request.id === held.id &&
      (request.status === 200 || request.status === 401),
  )
  await lateResponse

  // The stale response must not restore board data, a session or a banner.
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.locator('#login-error')).toHaveCount(0)
  await expect(page.getByTestId('session-identity')).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()
})
