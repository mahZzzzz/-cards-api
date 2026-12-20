# Vue 3 Frontend Cutover Readiness (B2.6c-1)

**Audit date:** 2026-12-19
**Baseline:** branch `feature/vue3-typescript-frontend`, HEAD `27d2619` (`fix(web): prevent duplicate and stale board loads (B2.6b-5)`), clean worktree before this document was added.
**CI update (B2.6c-2a):** CI now runs the Vue unit/UI suite and Playwright browser acceptance suite with provisioned Chromium. The audit's CI findings below were updated where B2.6c-2a changed them; the hosted GitHub Actions run was still pending at the time of this update.
**Scope:** audit and planning only. No frontend, backend, database, migration, `.env`, generated-schema, auth-contract or deployment files were changed. No live API, database, PDF/OCR or LLM calls were made. No commit, push or branch operation was performed.

No dedicated B2.6c instructor prompt was found in the tracked repository. This assessment uses the task brief, `AGENTS.md`, repository documentation (`README.md`, `TEST_PLAN.md`, `web/README.md`, `web/e2e/FINDINGS.md`), the legacy frontend, the Vue workspace, backend contracts and the validation evidence below. If an instructor checklist becomes available, reconcile it against the parity matrix and cutover gates before cutover.

## 1. Verdict

### **No-Go for a production cutover today.**

The Vue workspace covers the legacy user journeys and has strong isolated test coverage, but the following release blockers remain:

1. **No real-backend or staging acceptance evidence.** Browser tests run only against the in-memory mock API; passing them does not prove real FastAPI/SQLite/PostgreSQL integration, real auth sessions, real PRD processing or real Assistant behavior.
2. **The production serving path is not defined or wired.** The backend does not serve frontend assets, the existing deployment documentation describes serving `frontend/`, and the Vue production build defaults to `http://127.0.0.1:8000` while backend CORS allows only three localhost origins.
3. **CI coverage for the Vue suites is added but not yet verified on a hosted runner.** CI now runs `npm test`, typecheck, production build and the mock-API Playwright browser suite with provisioned Chromium (B2.6c-2a); a green GitHub Actions run remains to be confirmed after push, and browser tests still do not replace real-backend staging validation.
4. **Cutover-facing labels and documentation are stale.** `App.vue` still says the vanilla frontend remains active, `web/README.md` still contains B2.0 statements that conflict with the current workspace, and the static-host/CSP/API-base/rollback runbook is missing.
5. **Two user-facing parity decisions remain open:** the legacy API Online/Offline indicator has no Vue equivalent, and the duplicate-warning copy differs between legacy and Vue.

After the P0 items in Â§7 pass, the recommendation can change to **Conditional Go**, provided the rollback drill and residual-risk sign-off also pass.

## 2. Validation Evidence

All commands were run from the repository root unless noted. `npm.cmd` was used on Windows because PowerShell blocked `npm.ps1`. Project Python commands used `.venv\Scripts\python.exe`.

| Check | Command / method | Result | Notes |
| --- | --- | --- | --- |
| Repository baseline | `git status --short`, `git rev-parse` | Clean at `27d2619` on `feature/vue3-typescript-frontend` | Rechecked after validation; only ignored build/test artifacts existed. |
| OpenAPI export freshness | Exported in-memory FastAPI OpenAPI and compared with committed `web/src/api/openapi.json` | Match, 10 API paths | Compared with `build_openapi_document()` using the repository virtual environment; no live server was started. |
| Generated schema freshness | Ran `openapi-typescript` on committed schema and compared SHA-256 with `web/src/api/schema.d.ts` | Exact hash match | Committed generated types are current with the committed OpenAPI file. |
| Legacy frontend logic tests | `node --test scripts/frontend-logic.test.mjs` | **63 passed, 0 failed** | Covers legacy pure UI logic, including duplicate wording. |
| Vue unit/UI tests | `npm.cmd test` in `web/` | **163 passed, 0 failed** | Eight test files covering board, PRD, Assistant and auth logic/UI. One local run printed a transient `WebSocket server error: Port 24678 is already in use` warning from Vite/HMR; tests exited successfully and the port was free afterward. |
| TypeScript check | `npm.cmd run typecheck` in `web/` | Passed | `vue-tsc` and node `tsc` both clean. |
| Production build | `npm.cmd run build` in `web/` | Passed | Vite 8.4.4 produced `dist/index.html` (0.41 kB), `assets/index-CH0NneAy.css` (9.88 kB) and `assets/index-BvLtlI1l.js` (139.84 kB, 45.93 kB gzip). |
| Browser acceptance tests | `npm.cmd run test:browser` in `web/` | **40 passed, 0 failed** | Playwright used installed system Chrome. Test infrastructure runs a disposable in-memory mock API on `127.0.0.1:5181` and an isolated Vite test server on `127.0.0.1:5180`; it never targets port 8000 or a real database. |

### Evidence limits

- The 40 Playwright tests are **mock-browser tests**. They validate Vue behavior and mocked HTTP contracts, not a live FastAPI process, database persistence, proxy behavior, real PDF extraction/OCR or LLM responses.
- No live TLS/reverse-proxy/static-host/CSP deployment was exercised.
- No real-browser visual parity or full screen-reader/WCAG audit was performed.
- No backend pytest suite was rerun because this audit changed no backend code; backend contract alignment was checked through the exported OpenAPI comparison instead.

## 3. Feature Parity Matrix

Status meanings:

- **Parity** â€” Vue covers the legacy user-facing capability with equivalent behavior.
- **Parity + enhancement** â€” capability is covered, with an intentional Vue improvement that must be accepted/verified in staging.
- **Gap / decision** â€” behavior differs or is missing and requires correction or explicit product acceptance.

| Area | Legacy behavior | Vue 3 equivalent | Status and notes |
| --- | --- | --- | --- |
| Login | Username/password form, invalid-credential error, Sign In. | `LoginForm.vue` with equivalent validation, error sanitization and focus behavior. | **Parity.** Fresh-login role synchronization issue is fixed (B2.6b-1). |
| Session restore | Restores `cardsBoardSession` from per-tab `sessionStorage`; hydrates legacy id-less sessions via `/auth/me`. | Auth store restores the same key/format, hydrates via `/auth/me`, and keeps one session owner. | **Parity.** No `localStorage`; session state resets on logout/expiry/user change. |
| Logout | Clears local session and calls `POST /auth/logout`. | Clears local session and storage synchronously, then sends best-effort logout with the captured old token. | **Parity + enhancement.** Delayed/failed logout cannot keep the old UI active or clear a newer login. Server-side revocation remains best-effort (see Â§6). |
| Session expiry and 401 | 401 returns to login with the legacy expiry message; storage cleared. | Centralized 401 handler, expired-session alert and focus. | **Parity + enhancement.** Alert focus bug is fixed (B2.6b-4). |
| 403 handling | Permission errors keep the session and show a sanitized denial message. | 403 is not treated as 401; board and mutation flows keep the session usable. | **Parity.** Covered by browser and UI tests. |
| Roles and permissions | `admin`, `member`, `agent`; agent approval transitions denied; role-aware UI. | Verified role from session; agent-forbidden Next Stage controls hidden; delete visibility follows role; server remains authoritative. | **Parity.** Agent ownership/assignment scoping remains an open instructor decision, not a Vue-only gap. |
| Board columns and ordering | Five columns in server/card order; Persian text rendered as plain text. | Five columns in the same order, escaped rendering, Persian/RTL handling and `dir="auto"`. | **Parity + enhancement.** Adds loading/empty/error states; browser tests cover Persian and hostile content. |
| Board loads | Loads cards for active view; legacy could issue overlapping loads. | Single fresh-login load; latest-request sequence guard ignores stale responses and previous-session responses. | **Parity + enhancement.** Stale requests are ignored client-side, not aborted with `AbortController` (B2.6b-5). |
| My Cards | In-memory toggle, off by default, reset on session change; active filter maintained after mutations. | Same behavior with consistent filtered refreshes after mutations. | **Parity.** Covered by browser tests. |
| Card Details | Opens card details, comments and actions; closes via button/backdrop/Escape. | Detail dialog with focus trap/restore, keyboard card opening, Escape/backdrop close, alert announcements. | **Parity + enhancement.** Accessibility coverage is better than legacy; manual cross-browser check still recommended. |
| Edit Card | Separate legacy edit modal for title/description; trims input and validates. | Edit form inside Card Details with equivalent trim/validation and Persian preservation. | **Parity.** Interaction differs (inline rather than separate modal); functional tests cover validation and refresh. |
| Next Stage | Advances workflow when allowed; hides/blocks forbidden agent moves. | Equivalent role-aware transition control and status refresh. | **Parity.** Agent denial still enforced by backend; UI mirrors it defensively. |
| Delete Card | Confirmation before delete; role-aware behavior. | Confirmation, admin/role guard, board update and dialog close. | **Parity.** Uses browser confirmation like legacy. |
| Comments | Load and add comments; empty state; 401/403 handling. | Equivalent load/add flow with trimming, loading/empty/error states and ambiguity acknowledgement. | **Parity + enhancement.** Lost-response retry safeguard added; see Â§6. |
| Assignment | Legacy free-text assignee plus identity controls: account ID selection, Assign to me, removal, conflict/validation. | Equivalent assignment controls using `assignee` and `assignee_id`; conflict/validation errors surfaced. | **Parity.** Preserves legacy free-text alongside identity-linked assignment. |
| Create Card | Modal for title/description, local validation, `POST /cards`, refresh. | Equivalent modal, validation, saving guard, refresh and ambiguity safeguard. | **Parity + enhancement.** No backend idempotency; see Â§6. |
| PRD Preview | Multipart PDF upload with optional OCR flag, loading status, drafts with selection checkboxes, ambiguities, scored duplicate advisories, native confirm before sequential card creation. | Equivalent upload/status/preview/selection/ambiguity display, advisory duplicates, confirm before creation and partial-failure handling. | **Parity + enhancement.** Adds ambiguity acknowledgement gate after ambiguous transport failure. |
| Duplicate warning copy | `Possible duplicate â€” review before adding` (em dash) in `frontend/ui-logic.js:513`. | `Possible duplicate - review before adding` (ASCII hyphen) in `web/src/prd/prdPreview.ts:9-10`. | **Gap / decision (minor copy drift).** Vue tests assert the hyphen wording, so this is currently an intentional-looking but undocumented divergence. Align or explicitly accept. |
| PRD/Assistant error safety | Sanitized plain-text errors, no markup injection. | Static/sanitized error messages; no `v-html` or `innerHTML` in Vue components. | **Parity + enhancement.** Ambiguous transport failures show "may already have succeeded" warnings and require acknowledgement. |
| Board Assistant | Chat prompt, reply/proposal display, explicit Confirm applies create/move/comment via existing endpoints, Cancel makes no mutation. | Equivalent chat/proposal flow; Confirm uses existing typed wrappers and refreshes the active board; Cancel discards locally. | **Parity + enhancement.** Confirm has lost-response ambiguity safeguard. |
| API health indicator | Header shows `Checking API connection...`, then `â— API Online` / `â— API Offline` using `GET /health` (`frontend/index.html:89-91`, `frontend/app.js:783-807`). | No Vue health check or API Online/Offline indicator. | **Gap / decision.** Non-core for task workflows, but it is a visible legacy feature. Restore it or obtain explicit acceptance of its removal. |
| Cutover labels/title | Header says `Cards Board`; document title is `Cards Board`. | `web/index.html:6` title is `Cards Board â€” Vue Workspace`; `App.vue:25-28` displays "Vue 3 frontend preview. The vanilla frontend ... remains the active application." | **Cutover blocker (incomplete).** Must be finalized before Vue is the default user-facing app. |
| Modal/confirmation accessibility | Basic modal handling; native `confirm()` for some actions. | Focus trap/restore, Escape/backdrop handling, keyboard card activation, `role="alert"`/`aria-live`; native `confirm()` retained. | **Parity + enhancement.** No full WCAG audit; see checklist. |
| Styling/visual layout | Legacy CSS class names and layout. | New Vue component markup/classes; several legacy class names (`my-cards-control`, `assignment-error`, `proposal-error`, `proposal-result`, `confirmed`, `cancelled`) are replaced by new Vue classes/states. | **Parity + manual visual check needed.** Functional coverage passes, but pixel/layout parity was not audited. |

## 4. API, Session, Text Safety and Accessibility Audit

### 4.1 API and request/response parity

- The committed OpenAPI document matches the in-memory FastAPI application across all 10 paths: `/`, `/assistant/chat`, `/auth/login`, `/auth/logout`, `/auth/me`, `/cards`, `/cards/{card_id}`, `/cards/{card_id}/comments`, `/health`, and `/prd/preview`.
- Vue wraps the same auth, card, comment, PRD and Assistant operations with typed request/response helpers. The only backend endpoint not used by Vue is `/health` (the health-indicator parity gap above). The root `/` endpoint is not a frontend feature.
- `PATCH`/`DELETE`/comment/auth error handling keeps backend status semantics: 401 clears the session through the central handler, 403 remains a permission error, and validation/conflict errors stay visible without logging the user out.
- Transport ambiguity is classified for non-`ApiError` failures and 408/502/503/504 responses (`web/src/api/client.ts:100-110`). This is a client-side safeguard only; see remaining limitations.

### 4.2 Session ownership and isolation

- Vue has a single auth/session owner in `web/src/stores/auth.ts`; tokens and storage are not owned by API wrappers. Both legacy and Vue use the per-tab `cardsBoardSession` `sessionStorage` key.
- Session epoch changes reset board, My Cards selection, card details/comments, PRD preview/creation and Assistant state; stale in-flight responses from an earlier session are ignored.
- Logout clears local state immediately, then sends `POST /auth/logout` with the captured old bearer token (`auth.ts:171-200`). Delayed or failed logout can neither restore the old session nor clear a newer one.
- No double mounting exists today: `frontend/index.html` and `web/index.html` are separate entries, and the Vue app mounts `#app`. Cutover must switch the served entry point deliberately; it must not load both applications or introduce a second session owner.

### 4.3 Persian text and injection safety

- Vue templates do not use `v-html`; no `innerHTML` usage exists in `web/src`. Interpolated titles, descriptions, comments, PRD drafts and Assistant text are escaped by Vue.
- Persian content is rendered with `dir="auto"`/RTL handling in board and detail views, and browser tests cover Persian and hostile text as plain text.
- Error text is sanitized/bounded and rendered through Vue interpolation or static fallback messages; no markup interpretation was found.

### 4.4 Keyboard and modal behavior

- Browser tests cover keyboard opening of cards, focus entry/trap/restore in dialogs, Escape/backdrop closing, expired-session alert focus, and Confirm/Cancel focus handling.
- Native browser `confirm()` remains for destructive/confirmation steps, matching legacy behavior. It is keyboard-operable but not custom-styled or screen-reader-customized.
- Remaining accessibility work is a manual cross-browser/screen-reader and contrast/layout pass; automated tests do not constitute a complete WCAG audit.

## 5. Serving, Build, Deployment and CI Review

### 5.1 Frontend serving boundary

- The FastAPI application does not serve frontend HTML or static assets; `GET /` is an API route. `README.md:95-99` states that the reverse proxy terminating TLS serves `frontend/` and must provide HSTS and static-frontend security headers.
- The Vue production artifact is `web/dist/`; `web/dist` is gitignored and no repository workflow currently publishes it or switches the reverse proxy to it.
- Current Vue UI copy explicitly remains in preview mode (`App.vue:25-28`), and `web/README.md` still describes the vanilla app as active (`web/README.md:3-6`).

### 5.2 API base URL and CORS

- Production builds default to `http://127.0.0.1:8000` (`web/src/config/api.ts:1-13`), matching legacy defaults but unsuitable for a general production origin unless the API is actually reachable there.
- `VITE_CARDS_API_BASE_URL` is a build-time override. A non-empty value is trimmed and trailing slashes removed; an empty value falls back to the default. For same-origin reverse-proxy deployment, `VITE_CARDS_API_BASE_URL=/` normalizes to an empty same-origin base.
- Development uses Vite's proxy for `/auth`, `/cards`, `/health`, `/prd` and `/assistant` to `http://127.0.0.1:8000` (`web/vite.config.ts:4-18`), avoiding CORS during local development.
- `vite preview` is not an integrated deployment: `web/vite.config.ts:20-24` configures no API proxy, and the backend allow-list is only `http://localhost:3000`, `http://localhost:5500` and `http://127.0.0.1:5500` (`app/main.py:271-281`). A preview at `127.0.0.1:4173` would be cross-origin and rejected with the default build.
- The built HTML references root-relative `/assets/...` paths. Serving at an origin root is required, or `base` must be configured for a subpath deployment.

### 5.3 Security headers and CSP

- Backend production responses set `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'` (`app/main.py:96-98, 263-267`). This applies to API responses, not to the static `index.html` or built JS/CSS served by another host/proxy.
- The static host/reverse proxy must define and verify its own TLS, HSTS, CSP and security headers. Its CSP must allow the Vue bundle (`script-src`/`style-src` for the served assets) and the chosen API origin in `connect-src`; this has not been configured or tested.
- Legacy and Vue both authenticate with bearer tokens; cookies are not used (`allow_credentials=False` in CORS), so no cookie/CORS credential mode is required, but the chosen frontend origin must still be allowed for cross-origin API calls.

### 5.4 Build reproducibility and CI coverage

- `web/package.json` pins exact dependency versions and `web/package-lock.json` is present; CI installs with `npm ci` on Node 24. The local build passed and produced hashed assets.
- CI (`.github/workflows/tests.yml`) runs Python tests, legacy `node --test scripts/frontend-logic.test.mjs`, and a `web-build` job with `npm ci`, `npm test`, `npm run typecheck` and `npm run build`.
- A separate `web-browser-test` CI job runs `npm ci`, `npx playwright install --with-deps chromium` and `npm run test:browser`, using only the disposable mock API and isolated Vite test server.
- `web/playwright.config.ts` keeps the local Chrome channel default (`PLAYWRIGHT_CHANNEL=msedge` selects Edge) but omits the channel in CI so the installed bundled Chromium is used; `PLAYWRIGHT_CHANNEL` can override the channel in either environment. Local and CI browser-test commands are documented in `web/README.md`.
- CI still has no OpenAPI/schema freshness gate.
- `package.json` does not declare a Node `engines` constraint; Node 24 is currently enforced only by documentation and CI.

### 5.5 Documentation accuracy

`web/README.md` is stale for cutover purposes:

- It says the vanilla frontend "remains the active application" (`lines 3-6`).
- B2.6c-2a updated the command list and browser-test documentation (including `npm test`, `npm run test:browser` and local/CI browser commands), but cutover serving, API-base/CORS/CSP requirements, CI gaps and rollback remain to be documented.

## 6. Findings, Residual Risks and Limitations

The B2.6a findings in `web/e2e/FINDINGS.md` are all addressed in B2.6b:

1. Fresh-login role synchronization â€” **resolved** (B2.6b-1).
2. Duplicate mutations after lost responses â€” **mitigated client-side** (B2.6b-2); residual risk below.
3. Delayed logout keeping old session active â€” **resolved locally** (B2.6b-3); server revocation limitation below.
4. Expired-session alert focus â€” **resolved** (B2.6b-4).
5. Duplicate board loads / stale responses â€” **resolved** (B2.6b-5); non-abort limitation below.

| ID | Risk / gap | Impact | Evidence | Required disposition |
| --- | --- | --- | --- | --- |
| R1 | No real-backend/staging integration evidence; all browser tests use the mock API. | High â€” mocked contracts can hide proxy, DB, timing, auth-expiry, multipart or real error-contract differences. | `web/scripts/e2e/mock-api.mjs`, `web/README.md:29-41`, validation scope. | Complete real-backend staging acceptance (P0-1). |
| R2 | No serving/deployment cutover path: static host, API base, CORS, CSP/TLS and SPA fallback are undefined or mismatched. | High â€” Vue could fail to load assets, fail all API calls via CORS, or be exposed without static security headers. | `app/main.py:96-98, 271-281`, `web/src/config/api.ts`, `README.md:95-99`, `App.vue`. | Define and verify deployment configuration (P0-2). |
| R3 | Vue unit/UI and Playwright suites were not CI gates and browser tests relied on system Chrome/Edge. | Addressed in CI config by B2.6c-2a, pending first hosted GitHub Actions run. | `.github/workflows/tests.yml`, `web/playwright.config.ts`, `web/README.md`. | Confirm the new `web-build` and `web-browser-test` jobs pass in CI (P0-3). |
| R4 | Legacy `/health` API Online/Offline indicator is absent in Vue. | Medium (visible feature regression, not core workflow). | `frontend/index.html:89-91`, `frontend/app.js:783-807`; no Vue health consumer. | Restore indicator or record explicit product acceptance (P0-5). |
| R5 | UI/docs still say Vue is a preview and vanilla is active; duplicate warning wording differs; README is stale. | Medium â€” confusing operator/user experience and inaccurate runbook. | `App.vue:25-28`, `web/index.html:6`, `web/README.md`, duplicate strings. | Update labels/title/docs or explicitly accept copy changes (P0-4/P0-5). |
| R6 | No backend exactly-once/idempotency for Create Card, comments, Assistant Confirm or PRD POSTs. Client acknowledgement only warns after ambiguous failures; PATCH/DELETE are not covered by the gate. | Medium â€” a user who acknowledges and retries after a lost success response can duplicate data. | `web/e2e/FINDINGS.md:84-111`, `web/src/api/client.ts:100-110`. | Accept documented residual risk with support/monitoring plan, or schedule backend idempotency as a separate approved change. |
| R7 | Server-side logout revocation is best-effort; no revocation list or cross-tab logout broadcast. | Mediumâ€“Low â€” a captured/old token may remain valid until expiry if logout fails or the browser closes. | `web/e2e/FINDINGS.md:149-154`, `auth.ts:171-200`. | Document/accept residual security risk; backend revocation changes require separate approval. |
| R8 | Stale board requests are ignored client-side but not aborted. | Low â€” unnecessary background network/server work; latest response still wins. | `web/e2e/FINDINGS.md:219-222`. | Accept or add `AbortController` later (out of scope for cutover-blocking). |
| R9 | Visual/layout parity and full accessibility audit not performed; new Vue CSS classes replace several legacy classes. | Lowâ€“Medium â€” styling or screen-reader issues may surface only in manual use. | CSS class comparison; automated accessibility coverage only. | Include manual keyboard/visual/screen-reader smoke in staging acceptance. |
| R10 | Legacy frontend remains unchanged during this audit; there is no dual-render or migration bridge. | Low (expected) â€” cutover is an entry-point switch, not an incremental in-page migration. | `web/README.md:87-94`. | Keep legacy files intact for rollback and switch serving atomically (P0-6). |

## 7. Prioritized Cutover Checklist and Pass/Fail Criteria

All P0 gates must pass in a staging/pre-production environment before changing production traffic. Tests must use isolated test databases/accounts and must never touch real `cards.db` or real application data.

### P0 â€” Mandatory before cutover

- [ ] **P0-1. Real-backend staging acceptance**
  - **Pass:** The built Vue `dist/` is served from the intended origin/reverse proxy against a real staging FastAPI instance with an isolated database. The full parity matrix is exercised: login/session restore/logout/expiry, roles (admin/member/agent) and 403/409/422 paths, Board, My Cards, Card Details/edit/Next Stage/delete, comments, assignment, manual Create Card, PRD Preview with an approved fixture (and OCR/live AI only if approved/available), duplicate advisories/ambiguities, Assistant chat and Confirm/Cancel, Persian/RTL content, lost-response/retry behavior and session switching. Network inspection confirms no requests to an unintended `127.0.0.1` API; no unexpected client/console errors or server 5xx errors occur.
  - **Fail:** Any critical journey fails, evidence is mock-only, real data is touched, or a backend contract discrepancy is observed.

- [ ] **P0-2. Production serving, API origin, CORS and static security configuration**
  - **Pass:** A deliberate deployment configuration serves `web/dist` at the chosen origin/path (with static asset MIME types, SPA fallback for `/`, and appropriate caching; root-relative `/assets` paths work or `base` is configured). The build-time API base is deliberately chosen: same-origin proxy with `VITE_CARDS_API_BASE_URL=/` or a cross-origin API origin added to the backend's approved CORS configuration. TLS/HSTS, static-frontend CSP and the other static security headers are configured and verified at the reverse proxy; the CSP permits the Vue assets and API origin. The browser loads the app with no CSP/CORS errors, and only one frontend entry (Vue or legacy, never both) is served.
  - **Fail:** The production bundle silently uses `http://127.0.0.1:8000`, the frontend origin is rejected by CORS, static headers/CSP are missing or block the app, assets 404, or both frontends are loaded.

- [ ] **P0-3. Automated test gates in CI**
  - **Pass:** CI runs the Vue unit/UI suite (`npm test`), typecheck/build, and the browser acceptance suite in addition to existing Python and legacy Node tests. The browser job provisions/selects a supported browser channel deterministically and still points only at the mock API/isolated server. All suites pass repeatedly without relying on local machine state. (Recommended: add an OpenAPI/schema freshness check.)
  - **Fail:** Any Vue suite is absent from CI, browser tests are flaky/unprovisioned, or CI can reach a real backend/database.
  - **Status (B2.6c-2a):** Implemented in `.github/workflows/tests.yml`: `web-build` runs `npm ci`, `npm test`, `npm run typecheck` and `npm run build`; `web-browser-test` installs Playwright Chromium with `npx playwright install --with-deps chromium` and runs `npm run test:browser` against the mock API only. Local equivalents pass; confirm the first hosted CI run before checking this gate.

- [ ] **P0-4. Cutover labels, entry point and documentation**
  - **Pass:** `App.vue` no longer describes Vue as a preview or vanilla as active, the page title/branding is finalized, and `web/README.md` is updated (remove "no Playwright dependency", stale "deferred to B2.6b" text and active-vanilla claims; document `npm test`, `test:browser`, build, API-base/CORS/CSP, deployment artifact and rollback). Root deployment/runbook docs describe serving `web/dist` instead of `frontend/` during cutover. Legacy `frontend/` files remain intact for rollback.
  - **Fail:** User-facing preview copy remains, or operator docs contradict the actual deployment path.

- [ ] **P0-5. Parity decisions and manual accessibility/visual smoke**
  - **Pass:** The `/health` API Online/Offline indicator is restored in Vue or its removal is explicitly accepted in writing; the duplicate-warning punctuation difference is aligned or explicitly accepted; manual keyboard/focus/modal/Escape/backdrop/alert checks, RTL/Persian rendering and a cross-browser visual smoke test pass on the deployed build.
  - **Fail:** An unaccepted visible regression remains, or keyboard/focus/RTL behavior is broken in the real browser build.

### P1 â€” Required before declaring cutover complete

- [ ] **P1-1. Rollback drill**
  - **Pass:** In staging, switch the reverse proxy/static root from Vue `web/dist` back to `frontend/` and confirm the legacy app loads, logs in, reads/writes the same API, and behaves correctly. Confirm session compatibility with `cardsBoardSession` (Vue supports legacy id-less sessions; verify the reverse direction or document clean re-login), and verify no backend/database migration or rollback is needed.
  - **Fail:** Rollback requires application/data changes, serves stale mixed assets, or breaks sessions without a documented recovery step.

- [ ] **P1-2. Residual-risk acceptance and monitoring**
  - **Pass:** Product/operations owners explicitly accept the documented limitations: no exactly-once mutation idempotency, best-effort server logout revocation/cross-tab logout, and non-aborted stale requests. Monitoring/support ownership for post-cutover errors (CORS/CSP failures, 5xx/401/403 spikes, duplicate-mutation reports) is assigned.
  - **Fail:** Data-integrity or security residual risks remain unowned/unaccepted.

### P2 â€” Follow-up hardening (not cutover blockers if accepted)

- [ ] Add backend idempotency keys/exactly-once handling for duplicate-prone POST operations (requires separate backend approval).
- [ ] Add `AbortController` cancellation for stale board/detail requests.
- [ ] Add a deliberate Node `engines` constraint and an automated OpenAPI/schema freshness check.
- [ ] Expand automated accessibility checks and retain a periodic cross-browser visual regression check.
- [ ] Review agent ownership/assignment scoping when the instructor decision is available.

## 8. Rollback Plan

Rollback is a **frontend serving switch**, not a database/application rollback.

1. **Keep rollback assets ready:** Do not delete or modify `frontend/index.html`, `frontend/app.js`, `frontend/ui-logic.js` or `frontend/style.css` as part of cutover. Keep the reverse-proxy route/static-root configuration for serving `frontend/` versioned and ready.
2. **Switch traffic back:** Point the reverse proxy/static web root from the Vue `web/dist` output back to `frontend/`. Keep the same origin when possible so session-storage behavior and API same-origin/proxy routes stay consistent. Ensure `index.html` is not long-cached and hashed Vue assets cannot be mixed with the legacy entry; invalidate any CDN/proxy cache for `/` and HTML.
3. **Preserve API/data:** No backend, schema, migration or API contract change is involved. Both frontends use the same API and the `cardsBoardSession` `sessionStorage` key. Vue supports legacy id-less sessions via `/auth/me`; verify the reverse direction during the rollback drill. If a stored Vue session is not accepted cleanly by legacy, instruct affected users to clear that per-tab session (or re-login) rather than touching application data.
4. **Do not promise data rollback:** Cards, comments, assignments and status changes written through the API during the Vue period are real server-side data; switching clients does not undo them. Any data correction must follow normal backup/audit procedures, not a frontend rollback.
5. **Trigger criteria:** Roll back if authentication/role enforcement is visibly broken, core board/card mutations fail systematically, the static bundle/CSP/CORS prevents normal use, or there is evidence of a data-integrity incident attributable to the cutover. Assign an incident owner before cutover.
6. **Post-rollback verification:** Confirm the legacy entry and assets load at the origin, login/logout and session restore work, board contents match the API, no Vue bundle requests occur, and no backend errors were introduced by the switch.

## 9. Go / No-Go Assessment

| Area | Current assessment |
| --- | --- |
| Feature coverage vs legacy | Strong, with two explicit parity gaps/decisions: `/health` indicator and duplicate-warning punctuation; preview copy/title still stale. |
| Auth, session, roles and permissions | Strong isolated coverage; earlier findings 1â€“5 fixed; real-backend/staging verification and residual-risk sign-off still required. |
| API contract alignment | Committed OpenAPI/schema match current backend exactly; Vue wrappers align, but tested only against the mock API. |
| Browser/unit validation | Strong local evidence: 163 Vue tests, 40 mock-browser tests, 63 legacy tests, typecheck and build pass. CI now runs Vue unit/UI, typecheck/build and provisioned-Chromium mock-browser tests (B2.6c-2a), pending first hosted run; not real-backend integration. |
| Deployment/serving readiness | Not ready: no Vue static cutover path, API base/CORS/CSP/TLS unresolved; CI gates added pending hosted run. |
| Rollback readiness | Viable in principle because legacy remains intact and no backend/DB change is required, but not yet drilled in staging. |
| **Overall** | **NO-GO for production cutover at `27d2619`.** Proceed as **Conditional Go** only after all P0 gates and the P1 rollback drill/risk sign-off pass. |

**Recommended next step:** Approve a separate implementation/operations batch to (1) define and test the Vue static serving/reverse-proxy/API-origin/CSP/CORS configuration, (2) add Vue unit/UI and browser tests to CI with deterministic browser provisioning, (3) update cutover labels and documentation, and (4) resolve or explicitly accept the `/health` and duplicate-copy parity decisions. Then run the real-backend staging acceptance and rollback drill before making Vue the default frontend.
