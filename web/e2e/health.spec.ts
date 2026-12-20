import { test, expect } from './fixtures'
import {
  USERS,
  configureMock,
  getMockState,
  releaseHold,
  resetMock,
  signIn,
  waitForMockRequest,
} from './fixtures'

test.beforeEach(async () => {
  await resetMock()
})

test('header health indicator shows checking then the legacy online status', async ({
  page,
}) => {
  await configureMock({
    delay: [{ method: 'GET', path: '/health' }],
  })
  await signIn(page, USERS.member)

  const status = page.locator('#api-status')
  await expect(status).toBeVisible()
  await expect(status).toHaveAttribute('role', 'status')
  await expect(status).toHaveAttribute('aria-live', 'polite')
  await expect(status).toHaveText('Checking API connection...')

  await waitForMockRequest(
    (request) =>
      request.method === 'GET' &&
      request.path === '/health' &&
      request.status === 'held',
  )

  // The board remains usable while the health check is still pending.
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)

  await releaseHold('GET', '/health')
  await expect(status).toHaveText('● API Online')
  await expect(status).toHaveClass(/api-status-online/)

  const state = await getMockState()
  const healthRequest = state.requests.find(
    (request) => request.method === 'GET' && request.path === '/health',
  )
  expect(healthRequest?.status).toBe(200)
  expect(healthRequest?.token).toBeNull()
})

test('health server failures show offline without exposing details or blocking card creation', async ({
  page,
}) => {
  await configureMock({
    forced: [
      {
        method: 'GET',
        path: '/health',
        status: 500,
        detail: 'Traceback token=super-secret-health-detail',
      },
    ],
  })
  await signIn(page, USERS.member)

  const status = page.locator('#api-status')
  await expect(status).toHaveText('● API Offline')
  await expect(status).toHaveClass(/api-status-offline/)
  await expect(page.locator('body')).not.toContainText('super-secret-health-detail')
  await expect(page.locator('body')).not.toContainText('Traceback')
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)

  const state = await getMockState()
  const healthRequest = state.requests.find(
    (request) => request.method === 'GET' && request.path === '/health',
  )
  expect(healthRequest?.status).toBe(500)
  expect(healthRequest?.token).toBeNull()

  await page.locator('.board-create-button').click()
  const dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await dialog.locator('#create-card-title').fill('Still works offline health')
  await dialog.locator('#create-card-description').fill('Authenticated flow')
  await dialog.getByRole('button', { name: 'Create Card' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('[data-card-id="7"]')).toContainText(
    'Still works offline health',
  )
})

test('an unexpected 401 from health does not expire the active session', async ({
  page,
}) => {
  await configureMock({
    forced: [
      {
        method: 'GET',
        path: '/health',
        status: 401,
        detail: 'Invalid or expired token',
      },
    ],
  })
  await signIn(page, USERS.member)

  await expect(page.locator('#api-status')).toHaveText('● API Offline')
  await expect(page.locator('#login-form')).toHaveCount(0)
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).not.toBeNull()
})
