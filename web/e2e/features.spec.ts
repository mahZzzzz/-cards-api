import { test, expect } from './fixtures'
import {
  USERS,
  getMockState,
  openCardDetails,
  resetMock,
  signIn,
} from './fixtures'

test.beforeEach(async () => {
  await resetMock()
})

test('manual Create Card validates locally, traps focus, announces success and refreshes the board', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  const openButton = page.locator('.board-create-button')
  await openButton.click()
  const dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await expect(dialog).toBeVisible()
  await expect(dialog.locator('#create-card-title')).toBeFocused()

  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(openButton).toBeFocused()

  await openButton.click()
  await expect(dialog).toBeVisible()
  await dialog.locator('#create-card-title').fill('   ')
  await dialog.getByRole('button', { name: 'Create Card' }).click()
  await expect(dialog.getByRole('alert')).toHaveText(
    'Please check the title and description lengths.',
  )
  await expect(dialog.locator('#create-card-title')).toBeFocused()
  expect(
    (await getMockState()).requests.some(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toBe(false)

  await dialog.locator('#create-card-title').fill('  کارت ساخته‌شده  ')
  await dialog
    .locator('#create-card-description')
    .fill('  توضیح ساخته‌شده  ')
  await dialog.getByRole('button', { name: 'Create Card' }).click()

  await expect(dialog).toHaveCount(0)
  await expect(page.getByText('Card created.')).toBeVisible()
  const createdCard = page.locator('[data-card-id="7"]')
  await expect(createdCard).toContainText('کارت ساخته‌شده')
  await expect(createdCard.locator('h3')).toHaveText('کارت ساخته‌شده')
  await expect(createdCard.locator('h3')).toHaveAttribute('dir', 'auto')

  const state = await getMockState()
  const createRequest = state.requests.find(
    (request) => request.method === 'POST' && request.path === '/cards',
  )
  expect(createRequest?.body).toEqual({
    title: 'کارت ساخته‌شده',
    description: 'توضیح ساخته‌شده',
  })
  expect(state.cards.find((card) => card.id === 7)).toMatchObject({
    title: 'کارت ساخته‌شده',
    description: 'توضیح ساخته‌شده',
    status: 'spec',
  })
})

test('PRD preview shows Persian drafts, advisory duplicate warnings and confirms before adding', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  await page.locator('#prd-file').setInputFiles({
    name: 'spec.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.locator('#prd-generate-btn').click()

  const resultsHeading = page.getByRole('heading', { name: 'Suggested Cards' })
  await expect(resultsHeading).toBeVisible()
  await expect(resultsHeading).toBeFocused()
  await expect(page.locator('#prd-upload-status')).toHaveText(
    '2 draft cards generated successfully.',
  )

  const draftCards = page.locator('.prd-draft-card')
  await expect(draftCards).toHaveCount(2)

  const persianDraft = draftCards.first()
  await expect(persianDraft.locator('h4')).toHaveText('پیش‌نویس فارسی')
  await expect(persianDraft.locator('h4')).toHaveAttribute('dir', 'auto')
  const duplicateNotice = persianDraft.locator('.prd-duplicate-notice')
  await expect(duplicateNotice).toContainText(
    'Possible duplicate - review before adding',
  )
  await expect(duplicateNotice).toContainText('کارت موجود')
  await expect(duplicateNotice).toContainText('similarity 0.87')
  await expect(duplicateNotice).toContainText('Existing card')
  await expect(duplicateNotice).toContainText('similarity 0.50')
  // Advisory only: the duplicate draft can still be selected.
  await expect(persianDraft.locator('input[type="checkbox"]')).not.toBeChecked()
  await expect(draftCards.nth(1).locator('.prd-duplicate-notice')).toHaveCount(0)

  let state = await getMockState()
  const previewRequest = state.requests.find(
    (request) => request.path === '/prd/preview',
  )
  expect(previewRequest?.query.use_ocr).toBe('false')
  expect(previewRequest?.body).toMatchObject({
    multipart: true,
    filename: 'spec.pdf',
  })
  expect(
    state.requests.some(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toBe(false)

  // No selection is rejected locally without a confirm or POST.
  await page.locator('#prd-add-selected-btn').click()
  await expect(page.locator('#prd-upload-status')).toHaveText(
    'Please select at least one card.',
  )

  await persianDraft.locator('input[type="checkbox"]').check()
  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe('Add 1 selected cards to the board?')
    await confirmDialog.dismiss()
  })
  await page.locator('#prd-add-selected-btn').click()
  await expect(page.locator('#prd-draft-list .prd-draft-card')).toHaveCount(2)
  state = await getMockState()
  expect(
    state.requests.some(
      (request) => request.method === 'POST' && request.path === '/cards',
    ),
  ).toBe(false)

  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe('Add 1 selected cards to the board?')
    await confirmDialog.accept()
  })
  await page.locator('#prd-add-selected-btn').click()

  await expect(page.locator('#prd-upload-status')).toHaveText(
    '1 cards added to the board. 0 cards failed.',
  )
  await expect(page.locator('#prd-draft-list .prd-draft-card')).toHaveCount(1)
  await expect(page.locator('.board')).toContainText('پیش‌نویس فارسی')

  state = await getMockState()
  const createRequests = state.requests.filter(
    (request) => request.method === 'POST' && request.path === '/cards',
  )
  expect(createRequests).toHaveLength(1)
  expect(createRequests[0]?.body).toMatchObject({
    title: 'پیش‌نویس فارسی',
  })
  const description = (
    createRequests[0]?.body as { description: string }
  ).description
  expect(description).toContain('Goal: هدف پیش‌نویس')
  expect(description).toContain('Acceptance Criteria:')
  expect(description).toContain('- معیار اول')
  expect(description).toContain('- معیار دوم')
  expect(description).toContain('Dependencies: وابستگی')
  expect(description).toContain('Source: بخش ۱')
  expect(state.cards.find((card) => card.id === 7)).toMatchObject({
    title: 'پیش‌نویس فارسی',
    status: 'spec',
    assignee: null,
    assignee_id: null,
  })
  // The board was refreshed once through the active All Cards plan.
  const lastGet = state.requests
    .filter((request) => request.method === 'GET' && request.path === '/cards')
    .at(-1)
  expect(lastGet?.query.assignee).toBeUndefined()
})

test('PRD upload sends the OCR flag as a query parameter', async ({ page }) => {
  await signIn(page, USERS.member)
  await page.locator('#prd-use-ocr').check()
  await page.locator('#prd-file').setInputFiles({
    name: 'persian-scan.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 scanned'),
  })
  await page.locator('#prd-generate-btn').click()
  await expect(page.getByRole('heading', { name: 'Suggested Cards' })).toBeVisible()

  const state = await getMockState()
  const previewRequest = state.requests.find(
    (request) => request.path === '/prd/preview',
  )
  expect(previewRequest?.query.use_ocr).toBe('true')
  expect(previewRequest?.body).toMatchObject({
    multipart: true,
    filename: 'persian-scan.pdf',
  })
})

test('assistant proposals stay read-only until Confirm and Cancel never mutates', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await expect(page.locator('#assistant-messages')).toContainText(
    'No messages yet.',
  )

  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()

  const proposal = page.locator('.assistant-proposal')
  await expect(proposal).toBeVisible()
  await expect(proposal).toContainText(
    'Create a card titled "کارت دستیار".',
  )
  await expect(proposal).toContainText(
    'Read-only preview. No changes have been made.',
  )
  await expect(proposal.locator('p').first()).toHaveAttribute('dir', 'auto')
  await expect(page.locator('#assistant-status')).toHaveText(
    'Review the proposed change. No changes have been made.',
  )

  let state = await getMockState()
  expect(
    state.requests.some(
      (request) =>
        request.path.startsWith('/cards') && request.method !== 'GET',
    ),
  ).toBe(false)
  expect(state.cards).toHaveLength(6)
  expect(state.requests.some((request) => request.path === '/assistant/chat')).toBe(
    true,
  )

  await page.locator('#assistant-cancel-btn').click()
  await expect(proposal).toHaveCount(0)
  await expect(page.locator('#assistant-status')).toHaveText(
    'Proposal cancelled. No changes were made.',
  )
  await expect(page.locator('#assistant-messages')).toContainText(
    'Proposal cancelled. No changes were made.',
  )
  await expect(page.locator('#assistant-input')).toBeFocused()

  state = await getMockState()
  expect(
    state.requests.some(
      (request) =>
        request.path.startsWith('/cards') && request.method !== 'GET',
    ),
  ).toBe(false)
})

test('assistant Confirm applies create, move and comment proposals through the existing endpoints', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()
  await expect(page.locator('.assistant-proposal')).toContainText(
    'Create a card titled "کارت دستیار".',
  )
  await page.locator('#assistant-confirm-btn').click()
  await expect(page.locator('.assistant-proposal')).toHaveCount(0)
  await expect(page.locator('#assistant-status')).toHaveText('Change saved.')
  await expect(page.locator('#assistant-messages')).toContainText(
    'The board was updated successfully.',
  )
  await expect(page.locator('.board')).toContainText('کارت دستیار')

  await page.locator('#assistant-input').fill('please move card 1')
  await page.locator('#assistant-send-btn').click()
  await expect(page.locator('.assistant-proposal')).toContainText(
    'Move card #1 to "ready".',
  )
  await page.locator('#assistant-confirm-btn').click()
  await expect(page.locator('.assistant-proposal')).toHaveCount(0)
  await expect(page.locator('#assistant-status')).toHaveText('Change saved.')
  await expect(
    page.locator('.column[data-status="ready"] [data-card-id="1"]'),
  ).toHaveCount(1)

  await page.locator('#assistant-input').fill('please add a comment')
  await page.locator('#assistant-send-btn').click()
  await expect(page.locator('.assistant-proposal')).toContainText(
    'Add a comment by assistant to card #1.',
  )
  await page.locator('#assistant-confirm-btn').click()
  await expect(page.locator('.assistant-proposal')).toHaveCount(0)
  await expect(page.locator('#assistant-status')).toHaveText('Change saved.')

  const state = await getMockState()
  expect(
    state.requests.find(
      (request) => request.method === 'POST' && request.path === '/cards',
    )?.body,
  ).toEqual({
    title: 'کارت دستیار',
    description: 'پیشنهاد دستیار برای بررسی',
  })
  expect(
    state.requests.find(
      (request) => request.method === 'PATCH' && request.path === '/cards/1',
    )?.body,
  ).toEqual({ status: 'ready' })
  expect(
    state.requests.find(
      (request) =>
        request.method === 'POST' && request.path === '/cards/1/comments',
    )?.body,
  ).toEqual({ text: 'نظر دستیار' })
  expect(state.cards.find((card) => card.id === 7)?.title).toBe('کارت دستیار')
})
