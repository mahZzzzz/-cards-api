import { test as base, expect } from '@playwright/test'
import type { Locator, Page } from '@playwright/test'

export const test = base.extend<{ pageErrors: string[] }>({
  pageErrors: async ({ page }, use) => {
    const errors: string[] = []
    page.on('pageerror', (error) => {
      errors.push(error.message)
    })

    await use(errors)
    expect(errors, 'uncaught browser page errors').toEqual([])
  },
})

export { expect }

export const MOCK_ORIGIN = 'http://127.0.0.1:5181'

export interface MockConfig {
  delay?: Array<{ method: string; path: string }>
  dropNext?: Array<{ method: string; path: string; count?: number }>
  forced?: Array<{
    method: string
    path: string
    status?: number
    detail?: string
    count?: number
  }>
  prdResponse?: unknown
  expireTokens?: string[]
}

export interface MockRequest {
  id: number
  method: string
  path: string
  query: Record<string, string>
  body: unknown
  token: string | null
  status: string | number
}

export interface MockState {
  cards: Array<{
    id: number
    title: string
    description: string
    status: string
    assignee: string | null
    assignee_id: number | null
  }>
  comments: Array<{
    id: number
    card_id: number
    author: string
    text: string
  }>
  requests: MockRequest[]
  holds: Array<{ method: string; path: string; released: boolean }>
}

export const USERS = {
  admin: { id: 1, username: 'admin', password: 'admin-pass', role: 'admin' },
  member: {
    id: 2,
    username: 'member',
    password: 'member-pass',
    role: 'member',
  },
  agent: { id: 3, username: 'agent', password: 'agent-pass', role: 'agent' },
} as const

export const TOKENS = {
  admin: 'token-admin-test',
  member: 'token-member-test',
  agent: 'token-agent-test',
} as const

export async function resetMock(): Promise<void> {
  const response = await fetch(`${MOCK_ORIGIN}/__admin/reset`, {
    method: 'POST',
  })
  if (!response.ok) {
    throw new Error(`Mock reset failed: ${response.status}`)
  }
}

export async function configureMock(config: MockConfig): Promise<void> {
  const response = await fetch(`${MOCK_ORIGIN}/__admin/config`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(config),
  })
  if (!response.ok) {
    throw new Error(`Mock configure failed: ${response.status}`)
  }
}

export async function releaseHold(
  method: string,
  path: string,
): Promise<void> {
  const response = await fetch(`${MOCK_ORIGIN}/__admin/release`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ method, path }),
  })
  if (!response.ok) {
    throw new Error(`Mock release failed: ${response.status}`)
  }
}

export async function expireAllTokens(): Promise<void> {
  const response = await fetch(`${MOCK_ORIGIN}/__admin/expire`, {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({}),
  })
  if (!response.ok) {
    throw new Error(`Mock expire failed: ${response.status}`)
  }
}

export async function getMockState(): Promise<MockState> {
  const response = await fetch(`${MOCK_ORIGIN}/__admin/state`)
  if (!response.ok) {
    throw new Error(`Mock state failed: ${response.status}`)
  }
  return (await response.json()) as MockState
}

export async function waitForMockRequest(
  predicate: (request: MockRequest) => boolean,
  timeoutMs = 5_000,
): Promise<MockRequest> {
  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    const state = await getMockState()
    const match = state.requests.find(predicate)
    if (match) {
      return match
    }
    await new Promise((resolve) => setTimeout(resolve, 25))
  }
  throw new Error('Timed out waiting for mock request')
}

export async function signIn(
  page: Page,
  user: (typeof USERS)[keyof typeof USERS],
): Promise<void> {
  await page.goto('/')
  await expect(page.locator('#login-form')).toBeVisible()
  await page.getByLabel('Username').fill(user.username)
  await page.getByLabel('Password').fill(user.password)
  await page.locator('#login-submit-btn').click()
  await expect(page.getByTestId('session-identity')).toHaveText(
    `Signed in as ${user.username} (${user.role})`,
  )
  await expect(page.locator('.board-shell')).toBeVisible()
  await expect(page.getByText('Loading cards...')).toHaveCount(0)
}

export async function openCardDetails(
  page: Page,
  cardId: number,
): Promise<Locator> {
  const card = page.locator(`[data-card-id="${cardId}"]`)
  await card.click()
  const dialog = page.getByRole('dialog', { name: 'Card Details' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText('Loading card details...')).toHaveCount(0)
  await expect(dialog.getByText('Loading comments...')).toHaveCount(0)
  return dialog
}
