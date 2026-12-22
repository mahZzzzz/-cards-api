import { test, expect } from './fixtures'
import type { Locator, Page } from '@playwright/test'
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

async function assertNoDocumentOverflow(page: Page) {
  const metrics = await page.evaluate(() => ({
    innerWidth: window.innerWidth,
    documentWidth: document.documentElement.scrollWidth,
    bodyWidth: document.body.scrollWidth,
  }))
  expect(
    metrics.documentWidth,
    'document should not overflow horizontally',
  ).toBeLessThanOrEqual(metrics.innerWidth)
  expect(
    metrics.bodyWidth,
    'body should not overflow horizontally',
  ).toBeLessThanOrEqual(metrics.innerWidth)
}

async function expectCustomFocusOutline(target: Locator) {
  const outline = await target.evaluate((element) => {
    const style = getComputedStyle(element)
    return {
      style: style.outlineStyle,
      width: style.outlineWidth,
      color: style.outlineColor,
    }
  })
  expect(outline).toEqual({
    style: 'solid',
    width: '2px',
    color: 'rgb(79, 70, 229)',
  })
}

test('logout by keyboard and reload does not restore the previous session', async ({
  page,
}) => {
  await page.goto('/')
  await expect(page.locator('#login-form')).toBeVisible()
  await page.getByLabel('Username').fill(USERS.member.username)
  await page.getByLabel('Password').fill(USERS.member.password)
  await page.getByLabel('Password').press('Enter')
  await expect(page.getByTestId('session-identity')).toHaveText(
    'Signed in as member (member)',
  )
  await expect(page.locator('.board-shell')).toBeVisible()
  const requestsBeforeLogout = (await getMockState()).requests.length

  await page.locator('#logout-btn').focus()
  await page.keyboard.press('Enter')
  await expect(page.locator('#login-form')).toBeVisible()
  expect(
    await page.evaluate(() => sessionStorage.getItem('cardsBoardSession')),
  ).toBeNull()

  await page.reload()
  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.getByTestId('session-identity')).toHaveCount(0)
  const afterLogout = (await getMockState()).requests.slice(
    requestsBeforeLogout,
  )
  expect(afterLogout.some((request) => request.path === '/auth/me')).toBe(
    false,
  )
  expect(
    afterLogout.some(
      (request) =>
        request.method === 'GET' && request.path === '/cards',
    ),
  ).toBe(false)
})

test('authenticated tab order, keyboard controls and custom focus outlines', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  await page.locator('#logout-btn').focus()
  for (const selector of [
    '#prd-file',
    '#prd-use-ocr',
    '#prd-generate-btn',
    '#assistant-input',
    '#assistant-send-btn',
    '.my-cards-toggle input',
    '.board-create-button',
    '[data-card-id="1"]',
    '[data-card-id="6"]',
  ]) {
    await page.keyboard.press('Tab')
    const target = page.locator(selector)
    await expect(target).toBeFocused()
    await expectCustomFocusOutline(target)
  }

  await page.locator('[data-card-id="1"]').focus()
  await page.keyboard.press('Shift+Tab')
  await expect(page.locator('.board-create-button')).toBeFocused()
  await expectCustomFocusOutline(page.locator('.board-create-button'))

  const myCards = page.getByLabel('My Cards')
  await myCards.focus()
  await page.keyboard.press('Space')
  await expect(myCards).toBeChecked()
  await expect(page.locator('.board [data-card-id]')).toHaveCount(1)
  await expect(page.locator('#my-cards-status')).toHaveText(
    'My Cards: showing 1 assigned card(s) for account #2.',
  )
  await page.keyboard.press('Space')
  await expect(myCards).not.toBeChecked()
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)

  const card = page.locator('[data-card-id="1"]')
  await card.focus()
  await page.keyboard.press('Space')
  const dialog = page.getByRole('dialog', { name: 'Card Details' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(card).toBeFocused()
})

test('Create Card dialog traps focus, closes via cancel/backdrop and retains focus while saving', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  const openButton = page.locator('.board-create-button')
  await expect(openButton).toHaveAttribute('aria-haspopup', 'dialog')
  await openButton.click()
  let dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await expect(dialog).toHaveAttribute('aria-modal', 'true')
  const title = dialog.locator('#create-card-title')
  await expect(title).toBeFocused()
  await expectCustomFocusOutline(title)

  await page.keyboard.press('Tab')
  await expect(dialog.locator('#create-card-description')).toBeFocused()
  await page.keyboard.press('Tab')
  const cancelButton = dialog.getByRole('button', { name: 'Cancel' })
  await expect(cancelButton).toBeFocused()
  await expectCustomFocusOutline(cancelButton)
  const createButton = dialog.getByRole('button', { name: 'Create Card' })
  await page.keyboard.press('Tab')
  await expect(createButton).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(title).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(createButton).toBeFocused()

  await cancelButton.click()
  await expect(dialog).toHaveCount(0)
  await expect(openButton).toBeFocused()

  await openButton.click()
  dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await dialog.locator('#create-card-modal-title').click()
  await expect(dialog).toBeVisible()
  await page.locator('.modal-backdrop').click({ position: { x: 5, y: 5 } })
  await expect(dialog).toHaveCount(0)
  await expect(openButton).toBeFocused()

  await configureMock({
    delay: [{ method: 'POST', path: '/cards' }],
  })
  await openButton.click()
  dialog = page.getByRole('dialog', { name: 'Create New Card' })
  await dialog.locator('#create-card-title').fill('Delayed focus card')
  await dialog.getByRole('button', { name: 'Create Card' }).click()
  await waitForMockRequest(
    (request) =>
      request.method === 'POST' &&
      request.path === '/cards' &&
      request.status === 'held',
  )
  await expect(dialog).toHaveAttribute('aria-busy', 'true')
  await expect(dialog).toBeFocused()
  await expect(dialog.getByRole('button', { name: 'Cancel' })).toBeDisabled()
  await expect(
    dialog.getByRole('button', { name: 'Creating...' }),
  ).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await expect(dialog).toBeFocused()
  await page.locator('.modal-backdrop').click({ position: { x: 5, y: 5 } })
  await expect(dialog).toBeVisible()
  await expect(dialog).toBeFocused()

  await releaseHold('POST', '/cards')
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('.board-create-success')).toHaveText(
    'Card created.',
  )
  await expect(openButton).toBeFocused()
})

test('comment saving retains dialog focus and blocks dismissal; failures focus the alert', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    delay: [{ method: 'POST', path: '/cards/1/comments' }],
  })
  const dialog = await openCardDetails(page, 1)
  await dialog.locator('#comment-text').fill('نظر در حال ارسال')
  const addButton = dialog.getByRole('button', { name: 'Add Comment' })
  await addButton.click()
  await waitForMockRequest(
    (request) =>
      request.method === 'POST' &&
      request.path === '/cards/1/comments' &&
      request.status === 'held',
  )
  await expect(dialog).toBeFocused()
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeDisabled()
  await expect(dialog.getByRole('button', { name: 'Adding...' })).toBeDisabled()
  await expect(dialog.locator('#comment-text')).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await expect(dialog).toBeFocused()
  await page.locator('.modal-backdrop').click({ position: { x: 5, y: 5 } })
  await expect(dialog).toBeVisible()
  await expect(dialog).toBeFocused()

  await releaseHold('POST', '/cards/1/comments')
  await expect(dialog.locator('.comment-item')).toHaveCount(2)
  await expect(dialog.locator('#comment-text')).toHaveValue('')
  await expect(addButton).toBeFocused()

  await configureMock({
    forced: [
      {
        method: 'POST',
        path: '/cards/1/comments',
        status: 500,
        detail: 'internal secret comment detail',
      },
    ],
  })
  await dialog.locator('#comment-text').fill('نظر خطادار')
  await addButton.click()
  const alert = dialog.locator('.comment-form [role="alert"]')
  await expect(alert).toHaveText('Could not add the comment.')
  await expect(alert).toBeFocused()
  await expect(alert).toHaveAttribute('dir', 'auto')
  await expect(alert).toHaveAttribute('tabindex', '-1')
  await expect(page.locator('body')).not.toContainText(
    'internal secret comment detail',
  )
})

test('admin delete confirmation cancel and in-flight delete keep the dialog focused and open', async ({
  page,
}) => {
  await signIn(page, USERS.admin)
  const dialog = await openCardDetails(page, 1)
  const deleteButton = dialog.locator('#delete-card-btn')
  await expect(deleteButton).toBeVisible()
  await deleteButton.focus()
  page.once('dialog', async (confirmDialog) => {
    await confirmDialog.dismiss()
  })
  await page.keyboard.press('Enter')
  await expect(dialog).toBeVisible()
  await expect(deleteButton).toBeFocused()
  expect(
    (await getMockState()).requests.some(
      (request) => request.method === 'DELETE',
    ),
  ).toBe(false)

  await configureMock({
    delay: [{ method: 'DELETE', path: '/cards/1' }],
  })
  page.once('dialog', async (confirmDialog) => {
    await confirmDialog.accept()
  })
  await deleteButton.click()
  await waitForMockRequest(
    (request) =>
      request.method === 'DELETE' &&
      request.path === '/cards/1' &&
      request.status === 'held',
  )
  await expect(dialog).toBeFocused()
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeDisabled()
  await expect(deleteButton).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await expect(dialog).toBeFocused()
  await page.locator('.modal-backdrop').click({ position: { x: 5, y: 5 } })
  await expect(dialog).toBeVisible()
  await expect(dialog).toBeFocused()

  await releaseHold('DELETE', '/cards/1')
  await expect(dialog).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  await expect(page.locator('.board-create-button')).toBeFocused()
})

test('Create, PRD and Assistant failures focus announced errors and preserve field error attributes', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  await page.locator('.board-create-button').click()
  const createDialog = page.getByRole('dialog', { name: 'Create New Card' })
  await createDialog.locator('#create-card-title').fill('   ')
  await createDialog.getByRole('button', { name: 'Create Card' }).click()
  const createError = createDialog.locator('#create-card-error')
  const titleInput = createDialog.locator('#create-card-title')
  await expect(createError).toHaveText(
    'Please check the title and description lengths.',
  )
  await expect(titleInput).toBeFocused()
  await expect(titleInput).toHaveAttribute('aria-invalid', 'true')
  await expect(titleInput).toHaveAttribute(
    'aria-describedby',
    'create-card-error',
  )
  await expect(createError).toHaveAttribute('role', 'alert')
  await expect(createError).toHaveAttribute('dir', 'auto')

  await configureMock({
    forced: [
      {
        method: 'POST',
        path: '/cards',
        status: 500,
        detail: 'secret create detail',
      },
    ],
  })
  await titleInput.fill('Server error card')
  await createDialog.getByRole('button', { name: 'Create Card' }).click()
  await expect(createError).toHaveText('Could not create the card.')
  await expect(createError).toBeFocused()
  await expect(createError).toHaveAttribute('tabindex', '-1')
  await expect(titleInput).toHaveAttribute(
    'aria-describedby',
    'create-card-error',
  )
  await expect(page.locator('body')).not.toContainText('secret create detail')
  await page.keyboard.press('Escape')
  await expect(createDialog).toHaveCount(0)

  await configureMock({
    forced: [
      {
        method: 'POST',
        path: '/prd/preview',
        status: 500,
        detail: 'secret prd detail',
      },
    ],
  })
  await page.locator('#prd-file').setInputFiles({
    name: 'spec.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.locator('#prd-generate-btn').click()
  const prdStatus = page.locator('#prd-upload-status')
  await expect(prdStatus).toHaveText('Could not generate draft cards.')
  await expect(prdStatus).toHaveAttribute('role', 'alert')
  await expect(prdStatus).toBeFocused()
  await expect(prdStatus).toHaveAttribute('dir', 'auto')
  await expect(page.locator('body')).not.toContainText('secret prd detail')

  await configureMock({
    forced: [
      {
        method: 'POST',
        path: '/assistant/chat',
        status: 500,
        detail: 'secret assistant detail',
      },
    ],
  })
  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()
  const assistantStatus = page.locator('#assistant-status')
  await expect(assistantStatus).toHaveText(
    "Error: Sorry, I couldn't process your message. Please try again.",
  )
  await expect(assistantStatus).toHaveAttribute('role', 'alert')
  await expect(assistantStatus).toBeFocused()
  await expect(assistantStatus).toHaveAttribute('dir', 'auto')
  await expect(page.locator('body')).not.toContainText(
    'secret assistant detail',
  )
})

test('Persian, mixed-direction, ZWNJ and em dash content keeps direction and logical text', async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 })
  await signIn(page, USERS.member)
  await assertNoDocumentOverflow(page)

  const persianTitle = page.locator('[data-card-id="1"] h3')
  await expect(persianTitle).toHaveText('کارت آزمایشی')
  await expect(persianTitle).toHaveAttribute('dir', 'auto')
  expect(
    await persianTitle.evaluate((element) => getComputedStyle(element).direction),
  ).toBe('rtl')

  const mixedTitle =
    'کارت نیم\u200cفاصله — Card 123 https://example.com/very/long/path?x=1'
  const latinFirstDescription = `Latin کارت 123 — ${'X'.repeat(280)}`
  await page.locator('.board-create-button').click()
  const createDialog = page.getByRole('dialog', { name: 'Create New Card' })
  await createDialog.locator('#create-card-title').fill(mixedTitle)
  await createDialog
    .locator('#create-card-description')
    .fill(latinFirstDescription)
  await createDialog.getByRole('button', { name: 'Create Card' }).click()
  await expect(createDialog).toHaveCount(0)

  const mixedCard = page.locator('[data-card-id="7"]')
  const mixedHeading = mixedCard.locator('h3')
  await expect(mixedHeading).toHaveText(mixedTitle)
  await expect(mixedHeading).toHaveAttribute('dir', 'auto')
  expect(
    await mixedHeading.evaluate(
      (element) => getComputedStyle(element).direction,
    ),
  ).toBe('rtl')
  const mixedDescription = mixedCard.locator('p')
  await expect(mixedDescription).toHaveText(latinFirstDescription)
  await expect(mixedDescription).toHaveAttribute('dir', 'auto')
  expect(
    await mixedDescription.evaluate(
      (element) => getComputedStyle(element).direction,
    ),
  ).toBe('ltr')
  await assertNoDocumentOverflow(page)
  const cardMetrics = await mixedCard.evaluate((element) => ({
    scrollWidth: element.scrollWidth,
    clientWidth: element.clientWidth,
  }))
  expect(cardMetrics.scrollWidth).toBeLessThanOrEqual(
    cardMetrics.clientWidth + 1,
  )

  const dialog = await openCardDetails(page, 1)
  const comment = dialog.locator('.comment-item p')
  await expect(comment).toHaveText('نظر آزمایشی')
  await expect(comment).toHaveAttribute('dir', 'auto')
  expect(
    await comment.evaluate((element) => getComputedStyle(element).direction),
  ).toBe('rtl')

  const assigneeText =
    'نام فارسی — Mixed 123 https://example.com/assignee'
  await dialog.locator('#assignee-input').fill(assigneeText)
  await dialog.getByRole('button', { name: 'Save Assignment' }).click()
  const assignedRow = dialog
    .locator('.card-detail-row')
    .filter({ hasText: 'Assigned to' })
    .locator('dd')
  await expect(assignedRow).toHaveText(assigneeText)
  await expect(assignedRow).toHaveAttribute('dir', 'auto')
  expect(
    await assignedRow.evaluate(
      (element) => getComputedStyle(element).direction,
    ),
  ).toBe('rtl')

  const persianError = 'وضعیت نامعتبر — دوباره تلاش کنید'
  await configureMock({
    forced: [
      {
        method: 'PATCH',
        path: '/cards/1',
        status: 422,
        detail: persianError,
      },
    ],
  })
  await dialog.getByRole('button', { name: 'Next Stage' }).click()
  const alert = dialog.locator('.card-mutation-error')
  await expect(alert).toHaveText(persianError)
  await expect(alert).toHaveAttribute('role', 'alert')
  await expect(alert).toHaveAttribute('dir', 'auto')
  await expect(alert).toBeFocused()
  expect(
    await alert.evaluate((element) => getComputedStyle(element).direction),
  ).toBe('rtl')
})

test('long unbroken comments wrap inside Card Details at 375px', async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 667 })
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 1)
  const longComment = `${'C'.repeat(900)}—نیم\u200cفاصله`
  await dialog.locator('#comment-text').fill(longComment)
  await dialog.getByRole('button', { name: 'Add Comment' }).click()
  await expect(dialog.locator('.comment-item')).toHaveCount(2)
  const comment = dialog.locator('.comment-item').last()
  await expect(comment.locator('p')).toHaveText(longComment)

  const metrics = await dialog.evaluate((element) => {
    const commentNode = element.querySelector<HTMLElement>(
      '.comment-item:last-child p',
    )
    if (!commentNode) {
      throw new Error('comment node missing')
    }
    const dialogRect = element.getBoundingClientRect()
    return {
      dialogScrollWidth: element.scrollWidth,
      dialogClientWidth: element.clientWidth,
      commentScrollWidth: commentNode.scrollWidth,
      commentClientWidth: commentNode.clientWidth,
      dialogLeft: dialogRect.left,
      dialogRight: dialogRect.right,
      viewportWidth: window.innerWidth,
    }
  })
  expect(metrics.commentScrollWidth).toBeLessThanOrEqual(
    metrics.commentClientWidth + 1,
  )
  expect(metrics.dialogScrollWidth).toBeLessThanOrEqual(
    metrics.dialogClientWidth + 1,
  )
  expect(metrics.dialogLeft).toBeGreaterThanOrEqual(0)
  expect(metrics.dialogRight).toBeLessThanOrEqual(metrics.viewportWidth)
  await assertNoDocumentOverflow(page)
})

test('desktop layout keeps columns equal, aligned and dialogs centered', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await signIn(page, USERS.member)
  await assertNoDocumentOverflow(page)

  const layout = await page.evaluate(() => {
    const shell = document.querySelector<HTMLElement>('.foundation-shell')
    const controls = document.querySelector<HTMLElement>('.board-controls')
    const create = document.querySelector<HTMLElement>('.board-create-button')
    const logout = document.querySelector<HTMLElement>('#logout-btn')
    const board = document.querySelector<HTMLElement>('.board')
    if (!shell || !controls || !create || !logout || !board) {
      throw new Error('desktop layout elements missing')
    }
    const shellRect = shell.getBoundingClientRect()
    const controlsRect = controls.getBoundingClientRect()
    const createRect = create.getBoundingClientRect()
    const logoutRect = logout.getBoundingClientRect()
    const columns = Array.from(
      document.querySelectorAll<HTMLElement>('.column'),
    ).map((column) => column.getBoundingClientRect().width)
    return {
      shellLeft: shellRect.left,
      shellRight: shellRect.right,
      controlsLeft: controlsRect.left,
      controlsRight: controlsRect.right,
      createRight: createRect.right,
      logoutLeft: logoutRect.left,
      logoutRight: logoutRect.right,
      boardScrollWidth: board.scrollWidth,
      boardClientWidth: board.clientWidth,
      columns,
    }
  })
  expect(layout.columns).toHaveLength(5)
  for (const width of layout.columns) {
    expect(Math.abs(width - layout.columns[0])).toBeLessThanOrEqual(1)
  }
  expect(layout.boardScrollWidth).toBeLessThanOrEqual(
    layout.boardClientWidth + 1,
  )
  expect(layout.controlsLeft).toBeGreaterThanOrEqual(layout.shellLeft)
  expect(layout.controlsRight).toBeLessThanOrEqual(layout.shellRight)
  expect(layout.createRight).toBeLessThanOrEqual(layout.shellRight)
  expect(layout.logoutLeft).toBeGreaterThanOrEqual(layout.shellLeft)
  expect(layout.logoutRight).toBeLessThanOrEqual(layout.shellRight)

  await page.locator('.board-create-button').click()
  const createDialog = page.getByRole('dialog', { name: 'Create New Card' })
  await expect(createDialog).toBeVisible()
  const createRect = await createDialog.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    return {
      left: rect.left,
      right: rect.right,
      top: rect.top,
      bottom: rect.bottom,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
    }
  })
  expect(
    Math.abs(
      (createRect.left + createRect.right) / 2 - createRect.viewportWidth / 2,
    ),
  ).toBeLessThanOrEqual(2)
  expect(createRect.top).toBeGreaterThanOrEqual(0)
  expect(createRect.bottom).toBeLessThanOrEqual(createRect.viewportHeight)
  await page.keyboard.press('Escape')

  const dialog = await openCardDetails(page, 1)
  const detailsRect = await dialog.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    return {
      left: rect.left,
      right: rect.right,
      top: rect.top,
      bottom: rect.bottom,
      viewportWidth: window.innerWidth,
      viewportHeight: window.innerHeight,
    }
  })
  expect(
    Math.abs(
      (detailsRect.left + detailsRect.right) / 2 - detailsRect.viewportWidth / 2,
    ),
  ).toBeLessThanOrEqual(2)
  expect(detailsRect.top).toBeGreaterThanOrEqual(0)
  expect(detailsRect.bottom).toBeLessThanOrEqual(detailsRect.viewportHeight)
})

for (const viewport of [
  { name: 'tablet 768px', width: 768, height: 1024 },
  { name: 'mobile 375px', width: 375, height: 812 },
  { name: 'mobile 320px', width: 320, height: 640 },
]) {
  test(`responsive ${viewport.name} keeps login, board, PRD, assistant and dialogs usable`, async ({
    page,
  }) => {
    await page.setViewportSize({
      width: viewport.width,
      height: viewport.height,
    })
    await assertNoDocumentOverflow(page)
    await signIn(page, USERS.member)
    await assertNoDocumentOverflow(page)

    const widths = await page.evaluate(() => {
      const selectors = [
        '#logout-btn',
        '.my-cards-toggle',
        '.board-create-button',
        '#prd-file',
        '#prd-generate-btn',
        '#assistant-input',
        '#assistant-send-btn',
        '.board',
      ]
      const boxes: Record<
        string,
        { left: number; right: number; width: number; height: number }
      > = {}
      for (const selector of selectors) {
        const element = document.querySelector<HTMLElement>(selector)
        if (!element) {
          throw new Error(`Missing responsive element ${selector}`)
        }
        const rect = element.getBoundingClientRect()
        boxes[selector] = {
          left: rect.left,
          right: rect.right,
          width: rect.width,
          height: rect.height,
        }
      }
      const file = document.querySelector<HTMLElement>('#prd-file')
      const form = document.querySelector<HTMLElement>('#prd-upload-form')
      if (!file || !form) {
        throw new Error('PRD upload elements missing')
      }
      const fileRect = file.getBoundingClientRect()
      const formRect = form.getBoundingClientRect()
      return {
        innerWidth: window.innerWidth,
        boxes,
        file: { left: fileRect.left, right: fileRect.right },
        form: { left: formRect.left, right: formRect.right },
      }
    })
    for (const [selector, box] of Object.entries(widths.boxes)) {
      expect(box.left, selector).toBeGreaterThanOrEqual(0)
      expect(box.right, selector).toBeLessThanOrEqual(widths.innerWidth)
    }
    expect(widths.file.left).toBeGreaterThanOrEqual(widths.form.left)
    expect(widths.file.right).toBeLessThanOrEqual(widths.form.right)
    for (const selector of [
      '#logout-btn',
      '.my-cards-toggle',
      '.board-create-button',
      '#prd-generate-btn',
      '#assistant-send-btn',
    ]) {
      expect(widths.boxes[selector].width, selector).toBeGreaterThanOrEqual(24)
      expect(widths.boxes[selector].height, selector).toBeGreaterThanOrEqual(22)
    }

    await page.locator('.board-create-button').click()
    const createDialog = page.getByRole('dialog', { name: 'Create New Card' })
    await expect(createDialog).toBeVisible()
    const createBounds = await createDialog.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      const controls = Array.from(
        element.querySelectorAll<HTMLElement>('input, textarea, button'),
      ).map((node) => {
        const nodeRect = node.getBoundingClientRect()
        return {
          label: node.textContent?.trim() || node.id,
          left: nodeRect.left,
          right: nodeRect.right,
        }
      })
      return {
        left: rect.left,
        right: rect.right,
        top: rect.top,
        bottom: rect.bottom,
        viewportWidth: window.innerWidth,
        viewportHeight: window.innerHeight,
        controls,
      }
    })
    expect(createBounds.left).toBeGreaterThanOrEqual(0)
    expect(createBounds.right).toBeLessThanOrEqual(createBounds.viewportWidth)
    expect(createBounds.top).toBeGreaterThanOrEqual(0)
    expect(createBounds.bottom).toBeLessThanOrEqual(createBounds.viewportHeight)
    for (const control of createBounds.controls) {
      expect(control.left, control.label).toBeGreaterThanOrEqual(
        createBounds.left - 1,
      )
      expect(control.right, control.label).toBeLessThanOrEqual(
        createBounds.right + 1,
      )
    }
    await page.keyboard.press('Escape')
    await expect(createDialog).toHaveCount(0)

    const details = await openCardDetails(page, 1)
    const detailsBounds = await details.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      const buttons = Array.from(
        element.querySelectorAll<HTMLElement>('.modal-actions button'),
      ).map((node) => {
        const nodeRect = node.getBoundingClientRect()
        return {
          text: node.textContent?.trim(),
          left: nodeRect.left,
          right: nodeRect.right,
        }
      })
      return {
        left: rect.left,
        right: rect.right,
        top: rect.top,
        bottom: rect.bottom,
        viewportWidth: window.innerWidth,
        viewportHeight: window.innerHeight,
        overflowY: getComputedStyle(element).overflowY,
        buttons,
      }
    })
    expect(detailsBounds.left).toBeGreaterThanOrEqual(0)
    expect(detailsBounds.right).toBeLessThanOrEqual(
      detailsBounds.viewportWidth,
    )
    expect(detailsBounds.top).toBeGreaterThanOrEqual(0)
    expect(detailsBounds.bottom).toBeLessThanOrEqual(
      detailsBounds.viewportHeight,
    )
    expect(detailsBounds.overflowY).toBe('auto')
    for (const button of detailsBounds.buttons) {
      expect(button.left, button.text).toBeGreaterThanOrEqual(
        detailsBounds.left - 1,
      )
      expect(button.right, button.text).toBeLessThanOrEqual(
        detailsBounds.right + 1,
      )
    }
    await details.evaluate((element) => {
      element.scrollTop = element.scrollHeight
    })
    const actionsVisible = await details.evaluate((element) => {
      const dialogRect = element.getBoundingClientRect()
      return Array.from(
        element.querySelectorAll<HTMLElement>('.modal-actions button'),
      ).map((node) => {
        const nodeRect = node.getBoundingClientRect()
        return {
          text: node.textContent?.trim(),
          withinDialog:
            nodeRect.top >= dialogRect.top - 1 &&
            nodeRect.bottom <= dialogRect.bottom + 1,
          withinViewport:
            nodeRect.top >= 0 && nodeRect.bottom <= window.innerHeight,
        }
      })
    })
    for (const action of actionsVisible) {
      expect(action.withinDialog, `${action.text} inside dialog`).toBe(true)
      expect(action.withinViewport, `${action.text} in viewport`).toBe(true)
    }
    await page.keyboard.press('Escape')
    await expect(details).toHaveCount(0)

    await page.locator('#prd-file').setInputFiles({
      name: 'spec.pdf',
      mimeType: 'application/pdf',
      buffer: Buffer.from('%PDF-1.4 test'),
    })
    await page.locator('#prd-generate-btn').click()
    await expect(page.locator('.prd-draft-card')).toHaveCount(2)
    await assertNoDocumentOverflow(page)
    const prdActions = await page
      .locator('.prd-review-actions button')
      .evaluateAll((buttons) =>
        buttons.map((node) => {
          const rect = node.getBoundingClientRect()
          return {
            label: node.textContent?.trim(),
            width: rect.width,
            height: rect.height,
          }
        }),
      )
    expect(prdActions).toHaveLength(2)
    for (const action of prdActions) {
      expect(action.width, action.label).toBeGreaterThanOrEqual(24)
      expect(action.height, action.label).toBeGreaterThanOrEqual(22)
    }

    await page.locator('#assistant-input').fill('please create a card')
    await page.locator('#assistant-send-btn').click()
    const proposal = page.locator('.assistant-proposal')
    await expect(proposal).toBeVisible()
    await expect(proposal.locator('#assistant-confirm-btn')).toBeVisible()
    await expect(proposal.locator('#assistant-cancel-btn')).toBeVisible()
    const proposalActions = await proposal
      .locator('.assistant-proposal-actions button')
      .evaluateAll((buttons) =>
        buttons.map((node) => {
          const rect = node.getBoundingClientRect()
          return {
            label: node.textContent?.trim(),
            width: rect.width,
            height: rect.height,
          }
        }),
      )
    expect(proposalActions).toHaveLength(2)
    for (const action of proposalActions) {
      expect(action.width, action.label).toBeGreaterThanOrEqual(24)
      expect(action.height, action.label).toBeGreaterThanOrEqual(22)
    }
    await assertNoDocumentOverflow(page)
    const proposalBounds = await proposal.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      return { left: rect.left, right: rect.right }
    })
    expect(proposalBounds.left).toBeGreaterThanOrEqual(0)
    expect(proposalBounds.right).toBeLessThanOrEqual(viewport.width)
  })
}

test('tall dialogs at a short viewport scroll internally and keep actions reachable', async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 420 })
  await signIn(page, USERS.member)
  const dialog = await openCardDetails(page, 1)
  const before = await dialog.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    return {
      top: rect.top,
      bottom: rect.bottom,
      scrollHeight: element.scrollHeight,
      clientHeight: element.clientHeight,
      overflowY: getComputedStyle(element).overflowY,
      viewportHeight: window.innerHeight,
    }
  })
  expect(before.overflowY).toBe('auto')
  expect(before.scrollHeight).toBeGreaterThan(before.clientHeight)
  expect(before.top).toBeGreaterThanOrEqual(0)
  expect(before.bottom).toBeLessThanOrEqual(before.viewportHeight)

  await dialog.evaluate((element) => {
    element.scrollTop = element.scrollHeight
  })
  const actions = await dialog.evaluate((element) => {
    const dialogRect = element.getBoundingClientRect()
    return Array.from(
      element.querySelectorAll<HTMLElement>('.modal-actions button'),
    ).map((node) => {
      const rect = node.getBoundingClientRect()
      return {
        text: node.textContent?.trim(),
        left: rect.left,
        right: rect.right,
        top: rect.top,
        bottom: rect.bottom,
        dialogLeft: dialogRect.left,
        dialogRight: dialogRect.right,
        dialogTop: dialogRect.top,
        dialogBottom: dialogRect.bottom,
      }
    })
  })
  expect(actions.map((action) => action.text)).toEqual([
    'Edit',
    'Next Stage',
    'Close',
  ])
  for (const action of actions) {
    expect(action.left, action.text).toBeGreaterThanOrEqual(
      action.dialogLeft - 1,
    )
    expect(action.right, action.text).toBeLessThanOrEqual(
      action.dialogRight + 1,
    )
    expect(action.top, action.text).toBeGreaterThanOrEqual(
      action.dialogTop - 1,
    )
    expect(action.bottom, action.text).toBeLessThanOrEqual(
      action.dialogBottom + 1,
    )
  }
})

for (const zoomCase of [
  { name: '200% zoom equivalent at 640x400', width: 640, height: 400 },
  { name: '400% reflow equivalent at 320x200', width: 320, height: 200 },
]) {
  test(`${zoomCase.name} keeps content readable without horizontal overflow or clipped controls`, async ({
    page,
  }) => {
    await page.setViewportSize({
      width: zoomCase.width,
      height: zoomCase.height,
    })
    await assertNoDocumentOverflow(page)
    await signIn(page, USERS.member)
    await assertNoDocumentOverflow(page)

    const controls = await page.evaluate(() => {
      const selectors = [
        '#logout-btn',
        '.my-cards-toggle',
        '.board-create-button',
        '#prd-file',
        '#prd-generate-btn',
        '#assistant-input',
        '#assistant-send-btn',
      ]
      return selectors.map((selector) => {
        const element = document.querySelector<HTMLElement>(selector)
        if (!element) {
          throw new Error(`Missing zoom element ${selector}`)
        }
        const rect = element.getBoundingClientRect()
        return {
          selector,
          left: rect.left,
          right: rect.right,
          width: rect.width,
          height: rect.height,
          viewportWidth: window.innerWidth,
        }
      })
    })
    for (const control of controls) {
      expect(control.left, control.selector).toBeGreaterThanOrEqual(0)
      expect(control.right, control.selector).toBeLessThanOrEqual(
        control.viewportWidth,
      )
      expect(control.width, control.selector).toBeGreaterThan(0)
      expect(control.height, control.selector).toBeGreaterThan(0)
    }

    const dialog = await openCardDetails(page, 1)
    const modal = await dialog.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      return {
        left: rect.left,
        right: rect.right,
        top: rect.top,
        bottom: rect.bottom,
        viewportWidth: window.innerWidth,
        viewportHeight: window.innerHeight,
        overflowY: getComputedStyle(element).overflowY,
      }
    })
    expect(modal.left).toBeGreaterThanOrEqual(0)
    expect(modal.right).toBeLessThanOrEqual(modal.viewportWidth)
    expect(modal.top).toBeGreaterThanOrEqual(0)
    expect(modal.bottom).toBeLessThanOrEqual(modal.viewportHeight)
    expect(modal.overflowY).toBe('auto')

    await dialog.evaluate((element) => {
      element.scrollTop = element.scrollHeight
    })
    const close = dialog.getByRole('button', { name: 'Close' })
    await close.focus()
    await expect(close).toBeFocused()
    const closeRect = await close.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      return {
        top: rect.top,
        bottom: rect.bottom,
        left: rect.left,
        right: rect.right,
        viewportHeight: window.innerHeight,
        viewportWidth: window.innerWidth,
      }
    })
    expect(closeRect.top).toBeGreaterThanOrEqual(0)
    expect(closeRect.bottom).toBeLessThanOrEqual(closeRect.viewportHeight)
    expect(closeRect.left).toBeGreaterThanOrEqual(0)
    expect(closeRect.right).toBeLessThanOrEqual(closeRect.viewportWidth)
    await page.keyboard.press('Enter')
    await expect(dialog).toHaveCount(0)
  })
}

test('landmarks, headings, labels and live-region attributes are exposed', async ({
  page,
}) => {
  await page.goto('/')
  await expect(
    page.getByRole('region', { name: 'Cards Board', exact: true }),
  ).toBeVisible()
  await expect(
    page.getByRole('heading', { level: 1, name: 'Cards Board', exact: true }),
  ).toBeVisible()

  await page.getByLabel('Username').fill(USERS.member.username)
  await page.getByLabel('Password').fill('wrong-password')
  await page.locator('#login-submit-btn').click()
  await expect(page.locator('#login-form')).toHaveAttribute(
    'aria-describedby',
    'login-error',
  )
  await expect(page.locator('#login-error')).toHaveAttribute('role', 'alert')
  await expect(page.locator('#login-error')).toHaveAttribute('dir', 'auto')

  await page.getByLabel('Password').fill(USERS.member.password)
  await page.locator('#login-submit-btn').click()
  await expect(page.locator('.board-shell')).toBeVisible()
  await expect(page.getByRole('main')).toBeVisible()
  await expect(
    page.getByRole('region', { name: 'Cards board', exact: true }),
  ).toBeVisible()
  await expect(
    page.getByRole('region', { name: 'Generate Cards with AI' }),
  ).toBeVisible()
  await expect(
    page.getByRole('region', { name: 'Cards Board Assistant' }),
  ).toBeVisible()
  await expect(
    page.getByRole('region', { name: 'Specification' }),
  ).toBeVisible()

  const myCards = page.getByLabel('My Cards')
  await myCards.check()
  await expect(myCards).toHaveAttribute('aria-describedby', 'my-cards-status')
  const filterStatus = page.locator('#my-cards-status')
  await expect(filterStatus).toHaveAttribute('role', 'status')
  await expect(filterStatus).toHaveAttribute('aria-live', 'polite')
  await myCards.uncheck()
  await expect(page.locator('.board [data-card-id]')).toHaveCount(6)

  const messages = page.locator('#assistant-messages')
  await expect(messages).toHaveAttribute('role', 'log')
  await expect(messages).toHaveAttribute(
    'aria-label',
    'Assistant conversation',
  )
  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()
  const proposal = page.getByRole('note', { name: 'Proposed change' })
  await expect(proposal).toBeVisible()
  await expect(
    proposal.getByRole('group', { name: 'Proposal actions' }),
  ).toBeVisible()

  await page.locator('#prd-file').setInputFiles({
    name: 'spec.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.locator('#prd-generate-btn').click()
  await expect(
    page.getByRole('article', { name: 'پیش‌نویس فارسی' }),
  ).toBeVisible()
  await expect(page.locator('.prd-duplicate-notice')).toHaveAttribute(
    'role',
    'note',
  )

  const card = page.locator('[data-card-id="1"]')
  await expect(card).toHaveAttribute('role', 'button')
  await expect(card).toHaveAttribute('aria-haspopup', 'dialog')
  await expect(card).toHaveAttribute('tabindex', '0')
  await card.click()
  const dialog = page.getByRole('dialog', { name: 'Card Details' })
  await expect(dialog).toBeVisible()
  await expect(dialog).toHaveAttribute('aria-modal', 'true')
  await expect(dialog).toHaveAttribute('aria-labelledby', 'card-details-title')
  await expect(
    dialog.getByRole('region', { name: 'Card Assignment' }),
  ).toBeVisible()
  await expect(
    dialog.getByRole('region', { name: 'Comments' }),
  ).toBeVisible()
})
