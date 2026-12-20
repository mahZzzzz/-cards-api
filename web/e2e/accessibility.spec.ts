import { test, expect } from './fixtures'
import type { Locator, Page } from '@playwright/test'
import {
  USERS,
  configureMock,
  openCardDetails,
  releaseHold,
  resetMock,
  signIn,
  waitForMockRequest,
} from './fixtures'

test.beforeEach(async () => {
  await resetMock()
})

async function focusOutline(page: Page, target: Locator) {
  return target.evaluate((element) => {
    const style = getComputedStyle(element)
    return {
      style: style.outlineStyle,
      width: style.outlineWidth,
      color: style.outlineColor,
    }
  })
}

test('card details actions wrap at 320px and edit state manages focus', async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 })
  await signIn(page, USERS.admin)
  const dialog = await openCardDetails(page, 1)

  const geometry = await dialog.evaluate((element) => {
    const dialogRect = element.getBoundingClientRect()
    return {
      scrollWidth: element.scrollWidth,
      clientWidth: element.clientWidth,
      buttons: Array.from(
        element.querySelectorAll<HTMLElement>('.modal-actions button'),
      ).map((button) => {
        const rect = button.getBoundingClientRect()
        return {
          text: button.textContent?.trim(),
          left: rect.left,
          right: rect.right,
          dialogLeft: dialogRect.left,
          dialogRight: dialogRect.right,
        }
      }),
    }
  })
  expect(geometry.buttons.map((button) => button.text)).toEqual([
    'Edit',
    'Next Stage',
    'Delete',
    'Close',
  ])
  expect(geometry.scrollWidth).toBeLessThanOrEqual(geometry.clientWidth + 1)
  for (const button of geometry.buttons) {
    expect(button.left).toBeGreaterThanOrEqual(button.dialogLeft)
    expect(button.right).toBeLessThanOrEqual(button.dialogRight)
  }

  const editButton = dialog.getByRole('button', { name: 'Edit' })
  await editButton.focus()
  await page.keyboard.press('Enter')
  await expect(dialog.locator('#edit-card-title')).toBeFocused()

  await page.keyboard.press('Tab')
  await expect(dialog.locator('#edit-card-description')).toBeFocused()

  await dialog.getByRole('button', { name: 'Cancel' }).focus()
  await page.keyboard.press('Enter')
  await expect(editButton).toBeFocused()

  await page.keyboard.press('Enter')
  await expect(dialog.locator('#edit-card-title')).toBeFocused()
  await dialog.locator('#edit-card-title').fill('   ')
  await dialog.getByRole('button', { name: 'Save Changes' }).focus()
  await page.keyboard.press('Enter')

  const alert = dialog.getByRole('alert')
  await expect(alert).toHaveText('Please check the title and description lengths.')
  await expect(alert).toBeFocused()
  await expect(alert).toHaveAttribute('dir', 'auto')

  await dialog.locator('#edit-card-title').fill('عنوان دسترس‌پذیر')
  await dialog.getByRole('button', { name: 'Save Changes' }).focus()
  await page.keyboard.press('Enter')
  await expect(dialog.locator('.card-details-fields')).toContainText(
    'عنوان دسترس‌پذیر',
  )
  await expect(editButton).toBeFocused()
})

test('card details blocks Escape while saving, keeps focus and restores it on success', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    delay: [{ method: 'PATCH', path: '/cards/1' }],
  })
  const dialog = await openCardDetails(page, 1)

  await dialog.getByRole('button', { name: 'Edit' }).click()
  await dialog.locator('#edit-card-title').fill('Delayed edit')
  await dialog.getByRole('button', { name: 'Save Changes' }).click()
  await waitForMockRequest(
    (request) =>
      request.method === 'PATCH' &&
      request.path === '/cards/1' &&
      request.status === 'held',
  )

  await expect(dialog.getByRole('button', { name: 'Close' })).toBeDisabled()
  await expect(dialog).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeVisible()
  await expect(dialog).toBeFocused()

  await releaseHold('PATCH', '/cards/1')
  await expect(dialog.locator('.card-details-fields')).toContainText(
    'Delayed edit',
  )
  await expect(dialog.getByRole('button', { name: 'Edit' })).toBeFocused()
})

test('admin deletion returns focus to the board Create Card action', async ({
  page,
}) => {
  await signIn(page, USERS.admin)
  const dialog = await openCardDetails(page, 1)

  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe(
      'Are you sure you want to delete this card?',
    )
    await confirmDialog.accept()
  })
  await dialog.getByRole('button', { name: 'Delete' }).focus()
  await page.keyboard.press('Enter')

  await expect(dialog).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  await expect(page.locator('.board-create-button')).toBeFocused()
})

test('assistant Confirm success restores focus to the prompt input', async ({
  page,
}) => {
  await signIn(page, USERS.member)

  await page.locator('#assistant-input').fill('please create a card')
  await page.locator('#assistant-send-btn').click()
  const proposal = page.locator('.assistant-proposal')
  await expect(proposal).toBeVisible()

  await page.locator('#assistant-confirm-btn').focus()
  await page.keyboard.press('Enter')
  await expect(proposal).toHaveCount(0)
  await expect(page.locator('#assistant-status')).toHaveText('Change saved.')
  await expect(page.locator('#assistant-status')).toHaveAttribute('dir', 'auto')
  await expect(page.locator('#assistant-input')).toBeFocused()
})

test('PRD draft checkboxes include the draft title and creation success focuses status', async ({
  page,
}) => {
  await signIn(page, USERS.member)
  await configureMock({
    prdResponse: {
      cards: [
        {
          title: 'درفت یک',
          goal: 'هدف',
          acceptance_criteria: [],
          dependencies: [],
          prd_section: 'بخش',
          possible_duplicate: false,
          duplicate_matches: [],
        },
      ],
      ambiguities: [],
    },
  })

  await page.locator('#prd-file').setInputFiles({
    name: 'spec.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.locator('#prd-generate-btn').click()
  await expect(page.locator('.prd-draft-card')).toHaveCount(1)

  const checkbox = page.locator('#prd-draft-select-0')
  await expect(checkbox).toHaveAccessibleName(/Select this card.*درفت یک/)
  await checkbox.check()

  page.once('dialog', async (confirmDialog) => {
    expect(confirmDialog.message()).toBe('Add 1 selected cards to the board?')
    await confirmDialog.accept()
  })
  await page.locator('#prd-add-selected-btn').click()
  await expect(page.locator('#prd-draft-list .prd-draft-card')).toHaveCount(0)

  const status = page.locator('#prd-upload-status')
  await expect(status).toHaveText('1 cards added to the board. 0 cards failed.')
  await expect(status).toBeFocused()
  await expect(status).toHaveAttribute('dir', 'auto')
})

test('320px layout, long unbroken text and PRD ambiguities stay within the viewport', async ({
  page,
}) => {
  await page.setViewportSize({ width: 320, height: 640 })
  await signIn(page, USERS.member)

  const fileInputBounds = await page.evaluate(() => {
    const fileInput = document.querySelector<HTMLElement>('#prd-file')
    const form = document.querySelector<HTMLElement>('#prd-upload-form')
    if (!fileInput || !form) {
      throw new Error('PRD upload elements missing')
    }
    const fileRect = fileInput.getBoundingClientRect()
    const formRect = form.getBoundingClientRect()
    return {
      fileLeft: fileRect.left,
      fileRight: fileRect.right,
      formLeft: formRect.left,
      formRight: formRect.right,
    }
  })
  expect(fileInputBounds.fileLeft).toBeGreaterThanOrEqual(
    fileInputBounds.formLeft,
  )
  expect(fileInputBounds.fileRight).toBeLessThanOrEqual(
    fileInputBounds.formRight,
  )

  await page.locator('.board-create-button').click()
  const createDialog = page.getByRole('dialog', { name: 'Create New Card' })
  await createDialog.locator('#create-card-title').fill('L'.repeat(100))
  await createDialog.locator('#create-card-description').fill('D'.repeat(1000))
  await createDialog.getByRole('button', { name: 'Create Card' }).click()
  await expect(createDialog).toHaveCount(0)
  await expect(page.locator('.board-create-success')).toHaveAttribute(
    'dir',
    'auto',
  )

  const longCard = page.locator('[data-card-id="7"]')
  const cardMetrics = await longCard.evaluate((element) => {
    const measure = (selector: string) => {
      const node = element.querySelector<HTMLElement>(selector)
      if (!node) {
        throw new Error(`Missing card node ${selector}`)
      }
      return { scrollWidth: node.scrollWidth, clientWidth: node.clientWidth }
    }
    return {
      scrollWidth: element.scrollWidth,
      clientWidth: element.clientWidth,
      title: measure('h3'),
      description: measure('p'),
    }
  })
  expect(cardMetrics.scrollWidth).toBeLessThanOrEqual(
    cardMetrics.clientWidth + 1,
  )
  expect(cardMetrics.title.scrollWidth).toBeLessThanOrEqual(
    cardMetrics.title.clientWidth + 1,
  )
  expect(cardMetrics.description.scrollWidth).toBeLessThanOrEqual(
    cardMetrics.description.clientWidth + 1,
  )

  await configureMock({
    prdResponse: {
      cards: [
        {
          title: 'T'.repeat(200),
          goal: 'G'.repeat(500),
          acceptance_criteria: [],
          dependencies: [],
          prd_section: 'S'.repeat(100),
          possible_duplicate: true,
          duplicate_matches: [
            { id: 1, title: 'M'.repeat(100), similarity: 0.9 },
          ],
        },
      ],
      ambiguities: ['A'.repeat(300)],
    },
  })
  await page.locator('#prd-file').setInputFiles({
    name: 'spec.pdf',
    mimeType: 'application/pdf',
    buffer: Buffer.from('%PDF-1.4 test'),
  })
  await page.locator('#prd-generate-btn').click()
  await expect(page.locator('.prd-draft-card')).toHaveCount(1)

  const prdMetrics = await page.evaluate(() => {
    const section = document.querySelector<HTMLElement>('.prd-upload-section')
    const draft = document.querySelector<HTMLElement>('.prd-draft-card')
    const ambiguities = document.querySelector<HTMLElement>('#prd-ambiguities')
    if (!section || !draft || !ambiguities) {
      throw new Error('PRD result elements missing')
    }
    const measure = (selector: string) => {
      const node = draft.querySelector<HTMLElement>(selector)
      if (!node) {
        throw new Error(`Missing PRD node ${selector}`)
      }
      return { selector, scrollWidth: node.scrollWidth, clientWidth: node.clientWidth }
    }
    return {
      innerWidth: window.innerWidth,
      documentWidth: document.documentElement.scrollWidth,
      section: { scrollWidth: section.scrollWidth, clientWidth: section.clientWidth },
      draft: { scrollWidth: draft.scrollWidth, clientWidth: draft.clientWidth },
      ambiguities: {
        scrollWidth: ambiguities.scrollWidth,
        clientWidth: ambiguities.clientWidth,
      },
      texts: [
        measure('h4'),
        measure('p'),
        measure('small'),
        measure('.prd-duplicate-matches li'),
        (() => {
          const node = document.querySelector<HTMLElement>('#prd-ambiguities li')
          if (!node) {
            throw new Error('Missing PRD node #prd-ambiguities li')
          }
          return {
            selector: '#prd-ambiguities li',
            scrollWidth: node.scrollWidth,
            clientWidth: node.clientWidth,
          }
        })(),
      ],
    }
  })
  expect(prdMetrics.documentWidth).toBeLessThanOrEqual(prdMetrics.innerWidth)
  expect(prdMetrics.section.scrollWidth).toBeLessThanOrEqual(
    prdMetrics.section.clientWidth + 1,
  )
  expect(prdMetrics.draft.scrollWidth).toBeLessThanOrEqual(
    prdMetrics.draft.clientWidth + 1,
  )
  expect(prdMetrics.ambiguities.scrollWidth).toBeLessThanOrEqual(
    prdMetrics.ambiguities.clientWidth + 1,
  )
  for (const text of prdMetrics.texts) {
    expect(
      text.scrollWidth,
      `${text.selector} should wrap inside its container`,
    ).toBeLessThanOrEqual(text.clientWidth + 1)
  }
})

test('keyboard focus indicators use the visible custom outline', async ({
  page,
}) => {
  const expectedOutline = {
    style: 'solid',
    width: '2px',
    color: 'rgb(79, 70, 229)',
  }

  await page.goto('/')
  await expect(page.locator('#login-username')).toBeFocused()
  await page.keyboard.press('Tab')
  await page.keyboard.press('Tab')
  await expect(page.locator('#login-submit-btn')).toBeFocused()
  expect(await focusOutline(page, page.locator('#login-submit-btn'))).toEqual(
    expectedOutline,
  )

  await page.getByLabel('Username').fill('member')
  await page.getByLabel('Password').fill('member-pass')
  await page.locator('#login-submit-btn').click()
  await expect(page.locator('.board')).toBeVisible()

  for (const selector of [
    '#logout-btn',
    '#prd-file',
    '#prd-use-ocr',
    '#prd-generate-btn',
    '#assistant-input',
    '#assistant-send-btn',
  ]) {
    await page.keyboard.press('Tab')
    const target = page.locator(selector)
    await expect(target).toBeFocused()
    expect(await focusOutline(page, target)).toEqual(expectedOutline)
  }
})
