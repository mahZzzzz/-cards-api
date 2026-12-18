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

test('a lost response after Create Card succeeds can lead to a duplicate on retry', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    dropNext: [{ method: 'POST', path: '/cards' }],
  })

  await page.locator('.board-create-button').click()
  const dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await dialog.locator('#create-card-title').fill('کارت تکراری')
  await dialog.getByRole('button', { name: 'Create Card' }).click()

  await expect(dialog.locator('#create-card-error')).toHaveText(
    'Could not create the card.',
  )
  await expect(dialog).toBeVisible()

  let state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'کارت تکراری'),
  ).toHaveLength(1)
  expect(state.requests.at(-1)?.status).toBe('dropped')

  // Retry after the lost response creates a second card.
  await dialog.getByRole('button', { name: 'Create Card' }).click()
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

test('a lost response after a comment succeeds can lead to a duplicate on retry', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 1)
  await configureMock({
    dropNext: [{ method: 'POST', path: '/cards/1/comments' }],
  })

  await dialog.locator('#comment-text').fill('نظر تکراری')
  await dialog.getByRole('button', { name: 'Add Comment' }).click()
  await expect(dialog.getByRole('alert')).toHaveText(
    'Could not add the comment.',
  )

  let state = await getMockState()
  expect(
    state.comments.filter((comment) => comment.text === 'نظر تکراری'),
  ).toHaveLength(1)

  await dialog.getByRole('button', { name: 'Add Comment' }).click()
  await expect(dialog.locator('.comment-item')).toHaveCount(3)

  state = await getMockState()
  expect(
    state.comments.filter((comment) => comment.text === 'نظر تکراری'),
  ).toHaveLength(2)
})

test('a lost response after assistant confirmation keeps the proposal and retry duplicates', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()
  await expect(page.locator('.assistant-proposal')).toBeVisible()
  await configureMock({
    dropNext: [{ method: 'POST', path: '/cards' }],
  })

  await page.locator('#assistant-confirm-btn').click()
  await expect(page.locator('#assistant-status')).toHaveText(
    'Could not apply the change.',
  )
  await expect(page.locator('.assistant-proposal')).toBeVisible()

  let state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'کارت دستیار'),
  ).toHaveLength(1)

  await page.locator('#assistant-confirm-btn').click()
  await expect(page.locator('#assistant-status')).toHaveText('Change saved.')
  state = await getMockState()
  expect(
    state.cards.filter((card) => card.title === 'کارت دستیار'),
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
})
