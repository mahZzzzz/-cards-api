# B2.6a Vue integration audit — findings for B2.6b

This pass only added isolated browser acceptance tests and test infrastructure.
No application, backend, database, migration, `.env`, generated schema or
legacy frontend files were changed, so the findings below are documented for
B2.6b rather than fixed here.

> **Status update:** B2.6b-1 fixed finding 1 (fresh-login role
> synchronization) and its two `test.fail` browser tests now pass normally.
> B2.6b-2 added a client-side ambiguity safeguard for finding 2 (see its
> resolution below). B2.6b-3 fixed finding 3 (immediate local logout with safe
> session invalidation). B2.6b-4 fixed finding 4 (expired-session alert focus
> and announcement). B2.6b-5 fixed finding 5 (duplicate board loads and stale
> board responses). All findings 1–5 are now addressed.

## 1. Fresh UI login clears `cardsStore.currentRole` after `/auth/me` hydration (high)

**Observed behavior**

- After logging in through `LoginForm` with a member, admin or agent account,
  `CardsBoard` mounts as soon as `signIn` installs the session from
  `POST /auth/login` (before `POST /auth/me` completes).
- The immediate role watcher sets `cardsStore.currentRole` from that session.
  Then `hydrateIdentity` receives the verified `id` and calls `setSession`,
  bumping `sessionEpoch`. `bindAuthSessionReset` resets the cards store,
  including `currentRole = null` and `currentUserId = null`.
- The `effectiveUserId` watcher runs again because `currentUserId` changes
  from `null` to the verified id. The `effectiveRole` watcher does **not** run
  again because the role string did not change, leaving `currentRole` null in
  the store even though the UI receives the correct role prop from the auth
  store.

**User-visible effects**

- Member/admin/agent clicking **Next Stage** after a fresh login gets the local
  refusal "You cannot move this card to the next stage." and no PATCH is sent.
- An admin sees **Delete** (the dialog uses the correct role prop) but clicking
  it after confirming gets "You do not have permission to delete cards." and no
  DELETE is sent.
- An agent's allowed Next Stage moves (for example `ready -> in_progress`) are
  refused the same way locally; forbidden agent moves remain hidden as expected.
- Reloading the page restores the stored session and hydrates before mount, so
  these actions work after a reload in the current implementation. That
  isolates the defect to the fresh-login hydration race.

**Acceptance tests**

- `e2e/board.spec.ts`: "status transitions advance member cards..." and
  "fresh UI login admin deletion confirms and updates the board" were
  previously marked `test.fail` with this B2.6b reference and now run as
  ordinary passing tests. The restored-session variants also pass and confirm
  the underlying PATCH/DELETE flows.
- **Resolution (B2.6b-1):** `CardsBoard` now re-synchronizes the cards-store
  identity mirror whenever the auth `sessionEpoch` changes, so the synchronous
  session reset during `/auth/me` hydration cannot leave `currentRole` or
  `currentUserId` stale/null when the deduplicated role/id string is unchanged.
  The auth store session remains the single source of truth.

## 2. Duplicate mutations after a lost response (medium)

**Observed behavior**

- Manual **Create Card**: if the server creates the card but the response is
  lost (browser sees a network failure), the modal shows "Could not create the
  card." and keeps the form open. Retrying sends a second `POST /cards` and
  creates a duplicate card.
- **Add Comment**: a lost response after the server stored the comment shows
  "Could not add the comment."; retrying sends a second `POST` and creates a
  duplicate comment.
- **Assistant Confirm**: a lost response after `create_card` is applied keeps
  the proposal pending with "Could not apply the change."; retrying Confirm
  creates a second card.
- The same response-loss retry risk applies to the PRD sequential
  `POST /cards` loop for any draft whose response is lost.
- In-flight guards do work for ordinary delays: during a held Create Card
  request the button shows "Creating..." and is disabled, and only one POST is
  recorded.

**Acceptance tests**

- `e2e/resilience.spec.ts`: lost-response tests for Create Card, comments,
  Assistant confirmation and PRD card creation, plus the delayed in-flight
  guard test.
- **Resolution (B2.6b-2, client-side safeguard):** non-`ApiError` transport
  failures and proxy/gateway timeout responses (408/502/503/504, such as the
  Vite dev proxy's 502 when the mock socket drops) are treated as ambiguous,
  while definitive HTTP responses (`ApiError` such as 403/404/409/422/500)
  keep sanitized rejection messages and existing recovery behavior. On an
  ambiguous manual Create Card, Add Comment, Assistant Confirm or PRD
  selected-card POST, the UI now shows a static warning that the operation may
  already have succeeded and instructs the user to verify the board/comments
  before trying again.
  - The same operation cannot be immediately resubmitted until the user
    explicitly checks an acknowledgement checkbox (which can also be
    unchecked); there is no automatic retry.
  - Assistant confirmation keeps the pending proposal rather than silently
    reapplying it. Cancelling an ambiguous proposal discards it locally and
    notes that the change may already have been applied.
  - A PRD transport failure stops the sequential `POST /cards` loop
    immediately, keeps the ambiguous and remaining drafts selected, and
    blocks the batch retry until acknowledged. Definitive 422/401 behavior
    and partial-failure summaries are unchanged.
  - Regression coverage: `scripts/board-ui.test.mjs`,
    `scripts/assistant-ui.test.mjs`, `scripts/prd-ui.test.mjs`,
    `scripts/prd-logic.test.mjs` and `e2e/resilience.spec.ts`.
- **Remaining limitation:** this does not provide exactly-once execution and
  adds no backend idempotency keys or API endpoints. After the user explicitly
  acknowledges the uncertainty and retries, a request that already succeeded
  server-side can still create a duplicate. Existing PATCH/DELETE mutation
  flows keep their previous definitive-error handling; they are not covered by
  this ambiguity acknowledgement gate.

## 3. Delayed logout keeps the previous session active (medium)

**Observed behavior**

- `authStore.signOut` awaits `POST /auth/logout` before clearing local state.
- While the logout request is held, the app still shows the authenticated shell,
  the session remains in `sessionStorage`, the board/PRD/assistant remain
  interactive, and only the Log out button is disabled with "Logging out...".
- If the logout request never resolves, local sign-out never completes.
- If logout returns 500, the local session is still cleared and no expired
  banner remains (covered by a passing browser test).

**Acceptance tests**

- `e2e/auth.spec.ts`: "delayed logout clears the local session immediately and
  preserves a newer login"; `e2e/resilience.spec.ts`: failed and dropped logout
  tests plus the stale in-flight board response test.
- **Resolution (B2.6b-3):** `authStore.signOut` now clears the in-memory session
  and the legacy `cardsBoardSession` `sessionStorage` entry synchronously before
  the optional network call, so the authenticated shell is replaced by the
  login form immediately. The Log out button no longer waits in a disabled
  "Logging out..." state.
  - The old bearer token is captured before local clearing and passed
    explicitly to the best-effort `POST /auth/logout`, so the request never
    picks up a newer user's token from the shared auth store. A completed,
    delayed, failed, dropped or 401 logout response never restores the old
    session and never clears a newer session created while it was in flight;
    the logout request also bypasses the centralized 401 expiry handler so no
    stale expired-session banner appears.
  - Clearing increments `sessionEpoch`, resetting Board/My Cards, Card Details
    and comments, PRD preview/creation and Assistant state and invalidating
    their in-flight responses. Any late response or error from the previous
    session is ignored instead of repopulating the stores.
  - Centralized 401/403 behavior for authenticated requests is unchanged.
    Coverage: `scripts/auth-ui.test.mjs`, `scripts/auth-logic.test.mjs`,
    `e2e/auth.spec.ts` and `e2e/resilience.spec.ts`.
- **Remaining limitation:** local logout is guaranteed and immediate, but
  server-side token invalidation remains best-effort. If the browser closes
  before the request is sent, or the logout request fails/drops, the old token
  may remain valid on the server until it expires; there is no server-side
  callbacks/revocation list or cross-tab logout broadcast in this frontend
  scope. The legacy vanilla frontend is unchanged.

## 4. Session-expiry banner is not focused on initial mount (low / accessibility)

- On a 401 expiry, `LoginForm` mounts with `sessionExpiredMessage` already set.
  The error is rendered as `role="alert"`, but its watcher is not immediate, so
  focus goes to the Username input rather than the banner. Invalid-credential
  errors submitted while the form is already mounted do focus the error.
- Covered by `e2e/auth.spec.ts` ("session expiry on a 401...").
- **Resolution (B2.6b-4):** `LoginForm` now checks the current error message in
  `onMounted`. When an expired-session alert is already present (the usual
  authenticated-shell → login-screen transition), it focuses the existing
  `#login-error` element (`role="alert"`, `aria-live="assertive"`,
  `tabindex="-1"`) instead of the Username input, so the exact legacy message
  "Your session expired. Please sign in again." is announced and focused with
  no competing username autofocus. Ordinary signed-out mounts, fresh-login
  mounts and ordinary logout still focus Username; invalid-credential errors
  submitted while the form is already mounted continue to focus the alert
  through the existing watcher. Keyboard users can Shift+Tab from the alert
  back to the Sign In button/password field; the form controls' Tab order is
  unchanged. Centralized 401/403 semantics, immediate local logout,
  `sessionStorage` handling and session isolation are unchanged. Coverage:
  `scripts/auth-ui.test.mjs` and `e2e/auth.spec.ts`.
- **Remaining limitation:** this is client focus management for the single
  expiry alert; it does not add a broader screen-reader announcement system or
  change the legacy vanilla frontend.

## 5. Fresh login triggers duplicate board loads (low, related to finding 1)

**Observed behavior**

- Because `CardsBoard` mounts before `/auth/me` completes and then reacts to the
  `sessionEpoch` increment after hydration, a fresh UI login performs two
  `GET /cards` loads (the observed 403 test saw the first forced 403 followed by
  a second successful load). This is also the mechanism behind the role reset
  in finding 1.
- `loadBoard` has no per-request sequence guard (only a session epoch guard),
  so overlapping loads from rapid filter changes could resolve out of order in
  future work; the tested My Cards/All Cards flows were consistent.

**Acceptance tests**

- `e2e/auth.spec.ts`: fresh-login single-load assertion, delayed `/auth/me`
  hydration, reload restore, and legacy id-less hydrate tests;
  `e2e/board.spec.ts`: rapid filter switch/out-of-order test, session-switch
  stale response test, and mutation refresh count test;
  `scripts/auth-ui.test.mjs`: hydration keeps the in-flight board load and
  epoch; `scripts/board-ui.test.mjs`: overlapping request ordering, stale
  filter success/error, and stale previous-session error tests.
- **Resolution (B2.6b-5):**
  - `/auth/me` identity enrichment of the same bearer token is no longer
    treated as a new session: `sessionEpoch` advances only when the session
    token is replaced or cleared. Hydration therefore updates the verified
    id/role without resetting Board/PRD/Assistant state or invalidating the
    board load already started for that token. `CardsBoard` loads once on mount
    and once when the authenticated token actually changes while mounted,
    instead of reloading on every epoch increment.
  - `loadBoard` now has a monotonic per-store request sequence (also advanced on
    session reset) in addition to the session-epoch check. Only the latest
    request may change `cards`, `loadState` or `errorMessage`; late successes
    and errors from an earlier filter, an earlier overlapping request or a
    previous session are ignored.
  - All Cards/My Cards filtering, session switching, login/logout resets,
    session restore and mutation-triggered refreshes keep using the active
    filter and still issue their one necessary board load.
- **Remaining limitation:** stale requests are ignored client-side rather than
  aborted with an `AbortController`, so their network/server work can still
  complete in the background. This batch only changes board-load ordering; it
  does not add response caching or alter the legacy vanilla frontend.

## Verified without findings

- Login/logout UI, invalid-credential and expired-session messages, legacy
  id-less session hydration via `/auth/me`, session reload restore, and session
  switching with session-scoped state reset.
- Board columns/order/server card order, Persian text and `dir="auto"` with RTL
  computed direction, modal keyboard focus entry/trap/Escape/backdrop and focus
  restoration, Create modal validation/focus.
- Card editing (trim/Persian/validation), assignments (account ID, Assign to
  me, legacy name, removal, conflict/validation), comments, admin/non-admin
  Delete visibility and confirmation flow after session restore, My Cards
  filtering and All Cards/My Cards consistency after mutations.
- PRD multipart upload with OCR flag, Persian drafts and ambiguities, advisory
  duplicate warning wording/scores without blocking selection, no-selection
  feedback and native confirm before sequential posting.
- Assistant chat stays read-only until explicit Confirm; Cancel sends no
  mutation and restores input focus; Confirm uses the existing create/move/
  comment endpoints and refreshes the active board.
- 403 handling on board load and card mutations keeps the session; 401 expiry
  returns to login with cleared storage.

## 6. B2.6c-5a pre-staging accessibility, RTL and responsive audit

This pass audited the Vue login, authenticated header, Board, My Cards, Card
Details, Create Card, PRD Preview, Board Assistant, confirmation dialogs and
error/status surfaces for keyboard navigation, visible focus, accessible names,
dialog focus trapping/restoration, Escape/backdrop behavior, screen-reader
announcements, Persian/RTL content, long-text wrapping and desktop/tablet/mobile
layouts. No backend, database, migration, generated schema, `.env`, legacy
`frontend/`, or production hosting file was changed. No live LLM, embedding,
PDF, OCR or external network service was used; browser checks ran against the
isolated mock API and Vite test server.

### Confirmed defects fixed

| Area | Confirmed defect | Fix and regression coverage |
| --- | --- | --- |
| Responsive dialog actions | At 320px the Card Details action row did not wrap; the first `Edit` button rendered outside the dialog/viewport (`left=-40`). | `.modal-actions` now wraps. `e2e/accessibility.spec.ts` checks all Card Details actions remain within the dialog at 320px. |
| Long unbroken text | Long unbroken card and PRD text expanded Board cards and PRD drafts beyond the viewport (for example, a 375px page reached `scrollWidth=5576`; card title/description overflowed a 136px card). | Added `min-width: 0` and `overflow-wrap: anywhere` to affected card, detail/comment, PRD, assistant and status/error containers. The regression test verifies 320px card/PRD/duplicate/ambiguity text wraps without document overflow. |
| PRD file input | At 320px `#prd-file` overflowed its form (`right=307` vs form `right=266`). | Bounded the file input with `box-sizing: border-box`, `max-width: 100%` and `min-width: 0`; the 320px test checks its bounds against the form. |
| Card Details edit focus | Opening Edit left focus on `<body>`; Cancel/Save also lost focus instead of returning to a useful control. | `CardDetailsModal.vue` focuses `#edit-card-title` on Edit open and restores focus to the Edit button on Cancel/Save; validation/mutation/comment errors receive focus. Covered in `accessibility.spec.ts`. |
| Card Details in-flight mutation | Disabling the focused save/action control dropped focus to `<body>`, and Escape/Close/backdrop were not blocked while a Card Details mutation was in flight. | The dialog retains focus while saving/comment-saving, Close/Escape/backdrop are blocked during in-flight work, and successful actions restore the remembered action (or Close). The delayed PATCH regression test checks focus retention, blocked Escape and post-save focus. |
| Delete success focus | Admin Delete success unmounted the dialog and left focus on `<body>` because the store closed details internally and removed the card trigger. | `CardsBoard.vue` restores focus from a `detailsOpen` watcher, falling back to the stable Create Card button when the trigger/card no longer exists. Covered by the admin delete test. |
| Assistant Confirm success | Confirm success removed the proposal and left focus on `<body>`. | `BoardAssistant.vue` returns focus to `#assistant-input` after a successful confirmation; the regression test checks focus and status direction. |
| PRD add success | Adding selected drafts removed the result controls and left focus on `<body>`. | `PrdUploadPanel.vue` focuses the status message after creation success (with `tabindex="-1"` while focusable); the regression test verifies the success status receives focus. |
| PRD checkbox names | Every draft checkbox was announced as only `"Select this card"`, making drafts indistinguishable to screen readers. | Added a visually hidden `: <draft title>` suffix to each checkbox label while preserving the visible label. The test asserts the accessible name includes the Persian draft title. |
| Dynamic direction/status | Several dynamic status/error surfaces lacked automatic direction, and long status text could overflow. | Added `dir="auto"` to Board success/error, Card Details details/comments/mutation/comment errors, Create Card mutation error, Login error, and PRD/Assistant status text, plus wrapping rules. |
| Focus indicator consistency | Native controls (`#login-submit-btn`, PRD file/OCR/generate, Assistant input/send) used browser-default outlines while custom controls used the 2px `#4f46e5` outline. | Added a shared `:focus-visible` rule for those controls and focusable status/error elements. The keyboard focus-indicator test verifies the computed outline. |

### Remaining manual accessibility/RTL/responsive checklist (P0-5 stays open)

Automated browser checks are not a complete WCAG audit. Before cutover, run
the following against the deployed staging build (real reverse proxy/TLS/CSP,
real FastAPI and isolated staging data, plus approved PRD/Assistant fixtures):

- [ ] **Keyboard-only pass (Chrome, Edge, Firefox, Safari):** Tab/Shift+Tab order through login, header, Board, My Cards, Create Card, Card Details (details/edit/assignment/comments/actions), PRD Preview and Assistant; activate cards with Enter/Space; confirm every interactive control has a clearly visible focus indicator; confirm no keyboard trap and that dialogs trap focus, close only when intended, and restore focus after close/cancel/save/delete/confirm.
- [ ] **Escape/backdrop/native confirm:** Verify Escape and backdrop close idle dialogs, do not close during in-flight mutations, and native confirmation dialogs are usable by keyboard and announced correctly. Verify busy controls are disabled and status text updates.
- [ ] **Screen-reader pass (NVDA, JAWS, VoiceOver, TalkBack):** Verify landmarks/headings/labels, dialog names and descriptions, per-draft PRD checkbox names including Persian titles, button names, `role="status"`/`role="alert"` announcements without duplicate noise, focus moving to errors/success status, and reading of Persian content with correct direction.
- [ ] **Persian/RTL mixed content:** Check Persian, ZWNJ, English, numbers, URLs and long unbroken strings in card titles/descriptions, comments, assignee names, PRD drafts/duplicates/ambiguities, Assistant proposals/messages and dynamic status/errors. Confirm bidi order, automatic direction and wrapping with no horizontal page scroll at mobile widths.
- [ ] **Responsive/zoom pass:** Inspect desktop (1280px+), tablet (768px) and mobile (375px/320px) layouts; test browser zoom/text scaling (200% and 400% reflow where applicable) and long content. Verify Card Details action wrapping, PRD file input bounds, Board column scrolling, modal height/scroll behavior and no clipped controls or content.
- [ ] **Visual/contrast pass:** Check color contrast of focus outlines, error/success/health colors, disabled controls and muted text in the deployed theme; check touch target sizes and native file-input/confirm appearance on mobile.
- [ ] **Staging integration:** Re-run the full journey with real auth/session/expiry, roles, network latency/failure states, and approved PRD/Assistant fixtures; verify no console/CSP/network errors and no unintended API origin requests.

## 7. B2.6c-5b-2 automated Vue browser acceptance audit

Audit date: 2026-12-22, branch `feature/vue3-typescript-frontend`, baseline HEAD
`5fafb04` (working-tree changes only; no commit, push or branch operation). This
pass automated the reliably verifiable parts of the section 6 / `web/MANUAL_TESTING.md`
checklist and did not repeat existing happy-path coverage.

Added `web/e2e/acceptance-audit.spec.ts` with 16 focused mock-browser tests
(11 test blocks, including viewport/zoom loops): keyboard logout/reload,
authenticated Tab/Shift+Tab order and custom focus outlines, Create Card dialog
focus trap/cancel/backdrop/in-flight focus, comment-saving focus and blocked
dismissal with error alert focus, admin delete confirmation cancel and in-flight
delete focus, Create/PRD/Assistant error focus and ARIA attributes,
Persian/mixed-direction/ZWNJ/em-dash content, 375px long unbroken comments,
1280px desktop column alignment/dialog centering, responsive 768/375/320px
layouts and touch-target bounds, tall-dialog internal scrolling at 375x420,
200%/400% viewport-equivalent zoom/reflow at 640x400 and 320x200, and
landmark/heading/label/live-region attributes. Also added one isolated
real-FastAPI browser test for the agent role (`web/integration/real-api.smoke.spec.ts`,
7 tests total) and one production-build 375px mobile RTL/keyboard/dialog/CSP
browser test (`web/integration/production-build.spec.ts`, 5 tests total), plus
an outline assertion on the ambiguous-comment acknowledgement checkbox already
exercised by `web/e2e/resilience.spec.ts`.

Scope/safety: only Vue components/styles, Vue browser/integration tests and
`web/` documentation were changed. No backend, database, migration, generated
schema, `.env`, legacy `frontend/`, production hosting/CI file, real `cards.db`,
PostgreSQL, real credentials, external LLM/PDF/OCR service or ports
`5194`/`5195` were used. Mock-browser runs used the disposable mock API and
isolated Vite server; integration runs used disposable temporary SQLite
databases/directories removed on teardown.

### 7.1 Coverage matrix (manual checklist to automated coverage)

| Manual checklist area | Automated coverage (existing + B2.6c-5b-2) | Remaining manual-only (P0-5) |
| --- | --- | --- |
| Functional smoke: login/board/health; create/edit/Next Stage/assign/comment/delete; My Cards; agent forbidden moves; logout/reload | Existing `auth.spec.ts`, `board.spec.ts`, `features.spec.ts`, `health.spec.ts`; new keyboard logout + reload test; new isolated real-FastAPI agent browser test (forbidden `spec -> ready` / `review -> done` controls hidden, allowed `ready -> in_progress` persisted); production-build browser flows. | Full deployed-staging end-to-end run with real auth/session/expiry, network latency/failures and approved PRD/Assistant fixtures; no real LLM/PDF/OCR services were used locally. |
| Desktop layout (1280px+): column sizing/alignment, no document overflow, centered dialogs, internal scroll | Existing board/layout assertions; new 1280x800 column width/alignment and Create/Card Details dialog centering test; existing 320px wrapping tests. | Human visual parity/alignment review at staging, including actual fonts, theme, images and browser chrome. |
| Responsive layout (768px/375px/320px): login/board/Create/Card Details/PRD/Assistant usable; action wrapping; PRD file bounds; touch targets; no overflow | Existing `accessibility.spec.ts` 320px checks; new tests at 768/375/320px for no document overflow, control bounds/touch-target dimensions (including PRD and Assistant action buttons), Create/Card Details bounds and action reachability, PRD/Assistant proposal bounds; tall-dialog internal scrolling at 375x420; new production-build 375px mobile flow. | Real mobile devices/emulation edge cases; native file-input and `confirm()` appearance/usability; touch/gesture pass and visual inspection at 200%/400% actual browser zoom. |
| Keyboard navigation and focus: Tab/Shift+Tab order, custom outlines, keyboard My Cards/card open, focus restore | Existing `accessibility.spec.ts`, `auth.spec.ts`, `board.spec.ts`; new authenticated Tab/Shift+Tab sequence and computed custom outline checks, keyboard My Cards toggle and Space-open/Escape-return; new ambiguous-comment checkbox outline assertion; production-build mobile keyboard focus flow. | Cross-browser keyboard-only pass (Chrome, Edge, Firefox, Safari) and complete control-by-control visual focus review on deployed staging. |
| Dialogs and Escape/backdrop: traps, idle close/cancel/backdrop, in-flight focus retention and blocked dismissal, native confirm | New Create Card trap/cancel/backdrop/in-flight focus test, comment-saving busy Escape/backdrop + error alert focus test, admin delete cancel and in-flight delete test; existing `accessibility.spec.ts` edit/busy/delete-success/Assistant/PRD focus tests. | Native browser confirmation dialog keyboard/screen-reader behavior and actual staging modal/appearance check; busy-state visual check. |
| Error/status announcements: focus, `role=alert/status`, `aria-describedby`/`aria-invalid`, no secret leakage | New Create validation/server errors, PRD preview failure and Assistant failure focus + ARIA/direction/sanitization test; existing expired-session alert focus, Assistant/PRD status and ambiguity tests. | Real screen-reader announcement pass (NVDA, JAWS, VoiceOver, TalkBack) without duplicate noise. |
| Persian/RTL and mixed content: Persian, ZWNJ, em dash, Latin/numbers/URLs, comments/assignee/errors | Existing board/PRD Persian tests; new Persian/mixed-direction/ZWNJ/em-dash card/comment/assignee/error direction and logical-text test; new production-build 375px RTL direction check. | Human bidi/typography review and screen-reader reading/pronunciation of Persian content on deployed staging. |
| Long text wrapping | Existing 320px unbroken Board/PRD/status wrapping regressions; new 375px 900-character unbroken comment inside Card Details without dialog/document overflow. | Visual review of unusually long mixed content and actual browser text scaling at staging. |
| Zoom/reflow (200%/400%) | New viewport-equivalent 200% (640x400) and 400% reflow (320x200) tests verifying no horizontal overflow, visible controls, in-viewport internally scrolling Card Details dialog and reachable Close action. | Actual browser zoom/text-scaling pass in Chrome/Edge/Firefox/Safari on deployed staging (viewport-equivalent tests are not literal browser zoom). |
| Landmarks/headings/labels/live regions | Existing accessibility/PRD/Assistant tests; new landmarks, heading levels, form labels/error associations, region names, `role=status/alert/log/note`, dialog `aria-modal`/`aria-labelledby` and card role/aria attributes test. | Full real screen-reader pass and semantic review with assistive technology. |
| Visual/contrast and touch targets | New minimum width/height (>=24x22px) assertions for header/board/PRD/Assistant buttons and existing 320/375px bounds; custom focus outline computed-color checks. | Contrast-ratio/color audit of focus outlines, error/success/health colors, disabled/muted text, and visual parity review against the legacy theme. |
| Deployed staging integration | Local isolated real-FastAPI/SQLite and production-build disposable-proxy smoke coverage only (7 + 5 tests). | Deployed staging with real nginx/TLS/domain/CSP/static headers, real PostgreSQL/isolated staging data, approved PRD/Assistant fixtures, network/console/CSP checks, rollback drill (P1) and residual-risk sign-off. |

### 7.2 Confirmed defects fixed in scope

| Area | Confirmed reproducible defect | Fix | Regression coverage |
| --- | --- | --- | --- |
| Create Card in-flight focus | During a held `POST /cards` the focused submit button was disabled and focus fell to `<body>`; the open dialog was no longer focused (including after Escape/backdrop while busy). | `CardCreateModal.vue` watches `isSaving` and moves focus to the dialog on the next tick; busy backdrop clicks keep/restore dialog focus instead of dropping it. | `e2e/acceptance-audit.spec.ts` Create Card focus test (held POST, Escape/backdrop blocked, focus retained, post-create focus restore). |
| Card Details busy backdrop focus | Clicking the non-focusable backdrop during a held comment/delete/mutation blurred the open dialog to `<body>` even though dismissal was refused. | `CardDetailsModal.vue` `onBackdropClick` ignores backdrop clicks while busy and refocuses the dialog. | `e2e/acceptance-audit.spec.ts` comment-saving and admin-delete held-request tests. |
| Missing custom focus outline | The My Cards checkbox (and the ambiguous-comment acknowledgement checkbox in the comment form) received the browser-default outline instead of the app's 2px `#4f46e5` `:focus-visible` rule. | Added `.my-cards-toggle input:focus-visible` and `.comment-form input:focus-visible` to the shared custom outline rule in `style.css`. | `e2e/acceptance-audit.spec.ts` authenticated tab-order/outline test; `e2e/resilience.spec.ts` ambiguous-comment acknowledgement outline assertion. |
| Undersized/unstyled PRD action buttons | `#prd-generate-btn` rendered about 21px high (below the shared button/touch-target sizing), and the PRD select/add actions lacked the standard button styling. | `PrdUploadPanel.vue` now applies the existing `modal-close-button` sizing class to `#prd-generate-btn`, `#prd-select-all-btn` and `#prd-add-selected-btn`. | `e2e/acceptance-audit.spec.ts` responsive 768/375/320px touch-target assertions for PRD (and Assistant) actions; production-build mobile `#prd-generate-btn` height check. |

### 7.3 Validation and remaining manual-only gate

B2.6c-5b-2 working-tree validation passed: 180 Vue unit/config/deploy tests,
66 mock-browser tests, 7 isolated real-FastAPI smoke tests, 5 production-build
proxy smoke tests, 63 legacy Node tests, typecheck, production build and
`git diff --check`.

P0-5 remains **open** and overall cutover remains **NO-GO**. The remaining
manual-only items are the deployed-staging cross-browser keyboard/focus and
screen-reader pass, visual/contrast review, actual browser zoom/text scaling,
native mobile control/confirmation checks, and staging integration with real
nginx/TLS/PostgreSQL and approved PRD/Assistant fixtures listed in section 6 and
section 7.1. Automated tests do not constitute a complete WCAG audit.
