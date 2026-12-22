import {
  test as base,
  expect,
  SEEDED_CARDS,
  USERS,
  authHeaders,
  signIn,
  storedSession,
  type SeedCard,
} from './real-fixtures'

const ALLOWED_ORIGIN = new URL(
  process.env.CARDS_SMOKE_WEB_URL || 'http://127.0.0.1:5192',
).origin

const EXPECTED_STATIC_CSP =
  "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'"

interface CspViolation {
  directive: string
  blockedURI: string
  disposition?: string
}

const test = base.extend<{ productionGuard: void }>({
  productionGuard: [
    async ({ page }, use) => {
      const requests: string[] = []
      const cspViolations: CspViolation[] = []

      await page.exposeFunction(
        '__cardsReportCspViolation',
        (violation: CspViolation) => {
          cspViolations.push(violation)
        },
      )
      await page.addInitScript(() => {
        window.addEventListener('securitypolicyviolation', (event) => {
          const reporter = (
            window as unknown as {
              __cardsReportCspViolation?: (value: CspViolation) => void
            }
          ).__cardsReportCspViolation
          reporter?.({
            directive: event.violatedDirective,
            blockedURI: event.blockedURI,
            disposition: event.disposition,
          })
        })
      })

      page.on('request', (outgoing) => {
        requests.push(outgoing.url())
      })
      page.on('console', (message) => {
        const text = message.text()
        if (
          message.type() === 'error' &&
          /refused to|content security policy|securitypolicyviolation/i.test(
            text,
          )
        ) {
          cspViolations.push({
            directive: 'console',
            blockedURI: text,
          })
        }
      })

      await use()

      expect(
        cspViolations,
        'strict CSP violations observed in the production build',
      ).toEqual([])
      expect(
        requests.filter((url) => /:8000(?:\/|$)/.test(url)),
        'browser requests must never target port 8000',
      ).toEqual([])
      for (const url of requests) {
        const parsed = new URL(url)
        if (parsed.protocol === 'http:' || parsed.protocol === 'https:') {
          expect(
            parsed.origin,
            `non-isolated browser request observed: ${url}`,
          ).toBe(ALLOWED_ORIGIN)
        }
      }
    },
    { auto: true },
  ],
})

function expectStaticSecurityHeaders(headers: Record<string, string>) {
  expect(headers['x-content-type-options']).toBe('nosniff')
  expect(headers['x-frame-options']).toBe('DENY')
  expect(headers['referrer-policy']).toBe('no-referrer')
  expect(headers['strict-transport-security']).toBe('max-age=31536000')
  expect(headers['content-security-policy']).toBe(EXPECTED_STATIC_CSP)
  expect(headers['content-security-policy']).not.toMatch(
    /unsafe-inline|unsafe-eval/,
  )
  expect(headers['content-security-policy']).toMatch(/frame-ancestors 'none'/)
  expect(headers['content-security-policy']).toMatch(/connect-src 'self'/)
}

test('production bundle serves static entry, SPA fallback, hashed caching and strict static headers', async ({
  request,
}) => {
  const entry = await request.get('/')
  expect(entry.status()).toBe(200)
  expect(entry.url()).toBe(`${ALLOWED_ORIGIN}/`)
  expect(entry.headers()['content-type']).toContain('text/html')
  expect(entry.headers()['cache-control']).toBe('no-cache')
  expectStaticSecurityHeaders(entry.headers())

  const html = await entry.text()
  expect(html).toContain('<div id="app"></div>')
  expect(html).not.toContain('Cards API is running')
  expect(html).not.toContain('@vite/client')
  expect(html).not.toContain('/src/main')

  const assetRefs = [
    ...html.matchAll(/(?:src|href)="(\/assets\/[^"]+)"/g),
  ].map((match) => match[1])
  expect(assetRefs.length).toBeGreaterThanOrEqual(2)
  expect(assetRefs.some((ref) => ref.endsWith('.js'))).toBe(true)
  expect(assetRefs.some((ref) => ref.endsWith('.css'))).toBe(true)

  for (const ref of assetRefs) {
    expect(ref).toMatch(/^\/assets\/index-[A-Za-z0-9_-]+\.(?:js|css)$/)
    const asset = await request.get(ref)
    expect(asset.status()).toBe(200)
    expectStaticSecurityHeaders(asset.headers())
    expect(asset.headers()['cache-control']).toBe(
      'public, max-age=31536000, immutable',
    )
    if (ref.endsWith('.js')) {
      expect(asset.headers()['content-type']).toContain('javascript')
      const bundle = await asset.text()
      expect(bundle).not.toMatch(/(?:localhost|127\.0\.0\.1):8000\b/)
      expect(bundle).not.toContain('/@vite/client')
    } else {
      expect(asset.headers()['content-type']).toContain('text/css')
    }
  }

  const directIndex = await request.get('/index.html')
  expect(directIndex.status()).toBe(200)
  expect(directIndex.headers()['cache-control']).toBe('no-cache')
  expectStaticSecurityHeaders(directIndex.headers())
  expect(await directIndex.text()).toBe(html)

  const spaFallback = await request.get('/board/deep/link?tab=my-cards')
  expect(spaFallback.status()).toBe(200)
  expect(spaFallback.headers()['content-type']).toContain('text/html')
  expect(spaFallback.headers()['cache-control']).toBe('no-cache')
  expectStaticSecurityHeaders(spaFallback.headers())
  expect(await spaFallback.text()).toBe(html)

  const headFallback = await request.head('/deep-link')
  expect(headFallback.status()).toBe(200)
  expect(headFallback.headers()['content-type']).toContain('text/html')
  expect(headFallback.headers()['cache-control']).toBe('no-cache')
  expectStaticSecurityHeaders(headFallback.headers())

  for (const missingPath of [
    '/assets/does-not-exist-abc123.js',
    '/assets/does-not-exist-abc123.css',
  ]) {
    const missing = await request.get(missingPath)
    expect(missing.status()).toBe(404)
    expectStaticSecurityHeaders(missing.headers())
    expect(missing.headers()['cache-control']).toBe(
      'public, max-age=31536000, immutable',
    )
    expect(await missing.text()).not.toContain('<div id="app">')
  }
})

test('disposable reverse proxy forwards only exact FastAPI routes and preserves API contracts and headers', async ({
  request,
}) => {
  const health = await request.get('/health')
  expect(health.status()).toBe(200)
  expect(await health.json()).toEqual({ status: 'ok' })
  expect(health.headers()['x-content-type-options']).toBe('nosniff')
  expect(health.headers()['x-frame-options']).toBe('DENY')
  expect(health.headers()['referrer-policy']).toBe('no-referrer')
  expect(health.headers()['strict-transport-security']).toBe(
    'max-age=31536000',
  )
  // API responses keep FastAPI's headers, not the static CSP/cache headers.
  expect(health.headers()['content-security-policy']).toBeUndefined()
  expect(health.headers()['cache-control'] ?? '').not.toContain('immutable')

  // Only exact /health is proxied; other /health paths are SPA fallback.
  const healthDetail = await request.get('/health/details')
  expect(healthDetail.status()).toBe(200)
  expect(healthDetail.headers()['content-type']).toContain('text/html')
  expect(healthDetail.headers()['cache-control']).toBe('no-cache')
  expectStaticSecurityHeaders(healthDetail.headers())

  const unauthenticatedChecks = [
    ['/cards', 'Not authenticated'],
    ['/cards/1', 'Not authenticated'],
    ['/cards/1/comments', 'Not authenticated'],
    ['/auth/me', 'Not authenticated'],
  ] as const
  for (const [path, detail] of unauthenticatedChecks) {
    const response = await request.get(path)
    expect(response.status(), path).toBe(401)
    expect(await response.json(), path).toEqual({ detail })
    expect(response.headers()['content-type']).toContain('application/json')
  }

  const login = await request.post('/auth/login', {
    data: {
      username: USERS.member.username,
      password: USERS.member.password,
    },
  })
  expect(login.status()).toBe(200)
  const loginBody = (await login.json()) as {
    access_token: string
    token_type: string
    username: string
    role: string
  }
  expect(loginBody).toMatchObject({
    token_type: 'bearer',
    username: USERS.member.username,
    role: USERS.member.role,
  })
  const token = loginBody.access_token
  expect(token).toBeTruthy()

  const me = await request.get('/auth/me', {
    headers: authHeaders(token),
  })
  expect(me.status()).toBe(200)
  expect(await me.json()).toMatchObject({
    id: USERS.member.id,
    username: USERS.member.username,
    role: USERS.member.role,
  })

  const filtered = await request.get(`/cards?assignee=${USERS.member.id}`, {
    headers: authHeaders(token),
  })
  expect(filtered.status()).toBe(200)
  const filteredCards = (await filtered.json()) as SeedCard[]
  expect(filteredCards.map((card) => card.id)).toContain(3)
  expect(filteredCards.every((card) => card.assignee_id === USERS.member.id)).toBe(
    true,
  )

  const invalidFilter = await request.get('/cards?assignee=0', {
    headers: authHeaders(token),
  })
  expect(invalidFilter.status()).toBe(422)

  const cardDetail = await request.get('/cards/1', {
    headers: authHeaders(token),
  })
  expect(cardDetail.status()).toBe(200)
  expect(await cardDetail.json()).toMatchObject({
    id: 1,
    status: 'spec',
  })

  // GET on these POST-only routes proves /prd/* and /assistant/* are proxied
  // without invoking any PDF/OCR or LLM service.
  for (const route of ['/prd/preview', '/assistant/chat']) {
    const response = await request.get(route)
    expect(response.status(), route).toBe(405)
    expect(response.headers()['content-type']).toContain('application/json')
    expect(await response.json()).toEqual({ detail: 'Method Not Allowed' })
  }

  const logout = await request.post('/auth/logout', {
    headers: authHeaders(token),
  })
  expect(logout.status()).toBe(204)

  const afterLogout = await request.get('/auth/me', {
    headers: authHeaders(token),
  })
  expect(afterLogout.status()).toBe(401)
  expect(await afterLogout.json()).toEqual({
    detail: 'Invalid or expired token',
  })
})

test('production build browser flow: strict CSP, login, board, My Cards and session restoration', async ({
  page,
}) => {
  const recorded: Array<{ method: string; url: string }> = []
  page.on('request', (outgoing) => {
    recorded.push({ method: outgoing.method(), url: outgoing.url() })
  })

  const navigation = await page.goto('/')
  expect(navigation?.status()).toBe(200)
  expectStaticSecurityHeaders(navigation?.headers() ?? {})
  expect(navigation?.headers()['cache-control']).toBe('no-cache')

  await expect(page.locator('#login-form')).toBeVisible()
  await expect(page.locator('script[type="module"]')).toHaveAttribute(
    'src',
    /^\/assets\/index-[A-Za-z0-9_-]+\.js$/,
  )
  await expect(page.locator('link[rel="stylesheet"]')).toHaveAttribute(
    'href',
    /^\/assets\/index-[A-Za-z0-9_-]+\.css$/,
  )

  await page.getByLabel('Username').fill(USERS.member.username)
  await page.getByLabel('Password').fill(USERS.member.password)
  const loginResponsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/auth/login' &&
      response.request().method() === 'POST',
  )
  await page.locator('#login-submit-btn').click()
  const loginResponse = await loginResponsePromise
  expect(loginResponse.status()).toBe(200)

  await expect(page.getByTestId('session-identity')).toHaveText(
    `Signed in as ${USERS.member.username} (${USERS.member.role})`,
  )
  await expect(page.locator('#api-status')).toHaveText('● API Online')
  await expect(page.locator('.board-shell')).toBeVisible()
  await expect(page.getByText('Loading cards...')).toHaveCount(0)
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

  const firstSession = await storedSession(page)
  expect(firstSession).toMatchObject({
    username: USERS.member.username,
    role: USERS.member.role,
    id: USERS.member.id,
  })

  recorded.length = 0
  await page.reload()
  await expect(page.getByTestId('session-identity')).toHaveText(
    `Signed in as ${USERS.member.username} (${USERS.member.role})`,
  )
  await expect(page.locator('.board-shell')).toBeVisible()
  await expect(page.getByText('Loading cards...')).toHaveCount(0)
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()
  expect(await storedSession(page)).toMatchObject({
    token: firstSession?.token,
    username: USERS.member.username,
    role: USERS.member.role,
    id: USERS.member.id,
  })

  const reloadSummaries = recorded.map(({ method, url }) => {
    const parsed = new URL(url)
    return `${method} ${parsed.pathname}`
  })
  expect(reloadSummaries).not.toContain('POST /auth/login')
  expect(reloadSummaries).toContain('GET /cards')
  expect(recorded.length).toBeGreaterThan(0)
  for (const { url } of recorded) {
    expect(new URL(url).origin).toBe(ALLOWED_ORIGIN)
  }
})

test('production build browser flow: mobile RTL, keyboard focus and dialog behavior under strict CSP', async ({
  page,
}) => {
  await page.setViewportSize({ width: 375, height: 812 })
  await signIn(page, USERS.member)

  const documentWidth = await page.evaluate(() => ({
    innerWidth: window.innerWidth,
    scrollWidth: document.documentElement.scrollWidth,
  }))
  expect(documentWidth.scrollWidth).toBeLessThanOrEqual(
    documentWidth.innerWidth,
  )

  const persianTitle = page.locator('[data-card-id="1"] h3')
  await expect(persianTitle).toHaveText(SEEDED_CARDS[0].title as string)
  await expect(persianTitle).toHaveAttribute('dir', 'auto')
  expect(
    await persianTitle.evaluate(
      (element) => getComputedStyle(element).direction,
    ),
  ).toBe('rtl')

  const generateHeight = await page
    .locator('#prd-generate-btn')
    .evaluate((element) => element.getBoundingClientRect().height)
  expect(generateHeight).toBeGreaterThanOrEqual(22)

  // Keyboard focus reaches My Cards with the custom outline and toggles it.
  await page.locator('.board-create-button').focus()
  await page.keyboard.press('Shift+Tab')
  const myCards = page.getByLabel('My Cards')
  await expect(myCards).toBeFocused()
  expect(
    await myCards.evaluate((element) => {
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
  await page.keyboard.press('Space')
  await expect(myCards).toBeChecked()
  await expect(page.locator('[data-card-id="3"]')).toBeVisible()
  await expect(page.locator('[data-card-id="1"]')).toHaveCount(0)
  await page.keyboard.press('Space')
  await expect(myCards).not.toBeChecked()
  await expect(page.locator('[data-card-id="1"]')).toBeVisible()

  // Enter opens the real card dialog, Escape closes and restores focus.
  const card = page.locator('[data-card-id="1"]')
  await card.focus()
  await page.keyboard.press('Enter')
  const dialog = page.getByRole('dialog', { name: 'Card Details' })
  await expect(dialog).toBeVisible()
  await expect(dialog.getByRole('button', { name: 'Close' })).toBeFocused()
  const dialogBounds = await dialog.evaluate((element) => {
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
  expect(dialogBounds.left).toBeGreaterThanOrEqual(0)
  expect(dialogBounds.right).toBeLessThanOrEqual(dialogBounds.viewportWidth)
  expect(dialogBounds.top).toBeGreaterThanOrEqual(0)
  expect(dialogBounds.bottom).toBeLessThanOrEqual(dialogBounds.viewportHeight)
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(card).toBeFocused()
})

test('production build browser flow: safe card mutation and logout revocation under strict CSP', async ({
  page,
  request,
}) => {
  await signIn(page, USERS.member)
  const session = await storedSession(page)
  const token = session?.token as string
  expect(token).toBeTruthy()

  const unique = `Production Build Smoke Card ${Date.now()}`
  await page.locator('.board-create-button').click()
  const createDialog = page.getByRole('dialog', { name: 'Create New Card' })
  await expect(createDialog).toBeVisible()

  const createResponsePromise = page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === '/cards' &&
      response.request().method() === 'POST',
  )
  await createDialog.locator('#create-card-title').fill(`  ${unique}  `)
  await createDialog
    .locator('#create-card-description')
    .fill('  Built bundle mutation  ')
  await createDialog.getByRole('button', { name: 'Create Card' }).click()

  const createResponse = await createResponsePromise
  expect(createResponse.status()).toBe(201)
  const created = (await createResponse.json()) as SeedCard
  expect(created).toMatchObject({
    title: unique,
    description: 'Built bundle mutation',
    status: 'spec',
  })
  await expect(createDialog).toHaveCount(0)
  await expect(page.locator(`[data-card-id="${created.id}"]`)).toContainText(
    unique,
  )

  const persisted = await request.get(`/cards/${created.id}`, {
    headers: authHeaders(token),
  })
  expect(persisted.status()).toBe(200)
  expect(await persisted.json()).toMatchObject({
    id: created.id,
    title: unique,
    description: 'Built bundle mutation',
    status: 'spec',
  })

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

  const revoked = await request.get('/auth/me', {
    headers: authHeaders(token),
  })
  expect(revoked.status()).toBe(401)
  expect(await revoked.json()).toEqual({
    detail: 'Invalid or expired token',
  })
})
