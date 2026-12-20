import { test as base, expect } from '@playwright/test'
import type {
  APIRequestContext,
  Locator,
  Page,
} from '@playwright/test'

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

/** Synthetic accounts seeded only into the disposable smoke database. */
export const USERS = {
  admin: {
    id: 1,
    username: 'smoke-admin',
    password: 'smoke-admin-pass-123',
    role: 'admin',
  },
  member: {
    id: 2,
    username: 'smoke-member',
    password: 'smoke-member-pass-123',
    role: 'member',
  },
  agent: {
    id: 3,
    username: 'smoke-agent',
    password: 'smoke-agent-pass-123',
    role: 'agent',
  },
} as const

export interface SeedCard {
  id: number
  title: string
  description: string
  status: string
  assignee: string | null
  assignee_id: number | null
}

export const SEEDED_CARDS: readonly SeedCard[] = [
  {
    id: 1,
    title: 'کارت دود آزمایشی',
    description: 'توضیح فارسی آزمایشی',
    status: 'spec',
    assignee: null,
    assignee_id: null,
  },
  {
    id: 2,
    title: 'Smoke Ready Card',
    description: 'Synthetic ready card',
    status: 'ready',
    assignee: 'Smoke Legacy Person',
    assignee_id: null,
  },
  {
    id: 3,
    title: 'Smoke Member Card',
    description: 'Synthetic card assigned to the member',
    status: 'in_progress',
    assignee: null,
    assignee_id: 2,
  },
  {
    id: 4,
    title: 'Smoke Review Card',
    description: 'Synthetic review card',
    status: 'review',
    assignee: null,
    assignee_id: null,
  },
  {
    id: 5,
    title: 'Smoke Done Card',
    description: 'Synthetic completed card',
    status: 'done',
    assignee: null,
    assignee_id: null,
  },
  {
    id: 6,
    title: 'Smoke Admin Card',
    description: 'Synthetic card assigned to the admin',
    status: 'spec',
    assignee: null,
    assignee_id: 1,
  },
]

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

export async function loginViaApi(
  request: APIRequestContext,
  user: (typeof USERS)[keyof typeof USERS],
): Promise<string> {
  const response = await request.post('/auth/login', {
    data: { username: user.username, password: user.password },
  })
  expect(response.status()).toBe(200)
  const body = (await response.json()) as {
    access_token: string
    token_type: string
    username: string
    role: string
  }
  expect(body).toMatchObject({
    token_type: 'bearer',
    username: user.username,
    role: user.role,
  })
  return body.access_token
}

export async function storedSession(page: Page): Promise<Record<string, unknown> | null> {
  return page.evaluate(() => {
    const raw = sessionStorage.getItem('cardsBoardSession')
    return raw ? (JSON.parse(raw) as Record<string, unknown>) : null
  })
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

export function authHeaders(token: string): { Authorization: string } {
  return { Authorization: `Bearer ${token}` }
}
