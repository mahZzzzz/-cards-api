# Cards Board — Vue 3 workspace

Separate Vue 3 + TypeScript + Pinia + Vite workspace for the incremental
frontend migration. The existing vanilla frontend in `../frontend/` is
unchanged and remains the active application until an approved cutover.
Nothing in this workspace is mounted into `frontend/index.html`. B2.6c-2b
prepares and validates same-origin hosting and API-origin configuration; it
does not deploy a server, choose a production domain or switch production
traffic.

## Commands

Run from `web/` with Node.js 24:

```bash
npm ci
npm run dev
npm test
npm run typecheck
npm run build
npm run test:browser
npm run test:integration:smoke
npm run test:integration:production
npm run manual:ui
npm run openapi:generate
```

- `npm run dev` starts an isolated Vite entry point at
  `http://127.0.0.1:5173`. The dev server proxies `/auth`, `/cards`, `/health`,
  `/prd` and `/assistant` to `http://127.0.0.1:8000` so no backend CORS change
  is needed.
- `npm run build` runs the TypeScript/Vue typecheck, validates the configured
  production API base URL, and writes the deployable static bundle to
  `web/dist/` (gitignored).
- `npm test` runs the Vue unit/UI suites plus the API-configuration and
  deployment-template validation tests.
- `npm run openapi:generate` exports the existing FastAPI application's
  OpenAPI document to `src/api/openapi.json` without starting Uvicorn, entering
  the application lifespan, or opening a database connection, then regenerates
  the typed definitions in `src/api/schema.d.ts`.
- `npm run test:browser` runs the isolated Playwright browser acceptance suite
  in `e2e/`. It starts a disposable in-memory mock API on
  `http://127.0.0.1:5181` and a Vite test server on `http://127.0.0.1:5180`
  whose `/auth`, `/cards`, `/health`, `/prd` and `/assistant` proxy points only
  at that mock (never the real backend on port 8000). Locally it uses the
  installed Chrome channel by default (`PLAYWRIGHT_CHANNEL=msedge` selects
  Edge). CI runs `npx playwright install --with-deps chromium` followed by
  `npm run test:browser`, which uses that bundled Chromium because no channel
  is selected outside the local-only default; `PLAYWRIGHT_CHANNEL` can override
  the channel in either environment. The suite covers login/logout, roles,
  Board, My Cards, Card Details, editing, status transitions, assignment,
  comments, deletion, manual Create Card, PRD Preview and duplicate warnings,
  Board Assistant Confirm/Cancel, keyboard focus, Persian rendering, session
  expiry/switching, 403 handling and network failure behavior. Known findings
  from earlier batches are recorded in `e2e/FINDINGS.md`.
- `npm run test:integration:smoke` runs the isolated real-FastAPI smoke suite in
  `integration/` (B2.6c-3a). The orchestrator creates a brand-new temporary
  directory outside the repository, disables `python-dotenv` before importing
  backend modules, forces `APP_ENV=test` and `DATABASE_URL` to a synthetic
  `smoke-cards.db` in that directory, seeds synthetic users/cards/one comment,
  and starts the real FastAPI app on `http://127.0.0.1:5191` behind a dedicated
  Vite proxy on `http://127.0.0.1:5190` (never ports `8000`/`5173`/`5180`/`5181`).
  It does not load the repository `.env`, connect to PostgreSQL or any existing
  database, and stops both processes and removes the temporary directory in
  teardown. The suite covers real login/session hydration, Board/My Cards, card
  creation, editing, status transition, assignment, comments, deletion
  permissions, logout/session expiry and safe 401/403/404/409/422 contracts
  with synthetic data. It does not exercise PRD/Assistant happy paths because
  those require real PDF/OCR or LLM services; those remain staging-acceptance
  items. The existing mock-browser suite (`npm run test:browser`) is unchanged.
- `npm run test:integration:production` runs the isolated production-build
  reverse-proxy/security smoke suite in `integration/production-build.spec.ts`
  (B2.6c-3b). It reuses the B2.6c-3a safety model: a brand-new temporary
  directory outside the repository, a disposable `smoke-cards.db`, disabled
  `python-dotenv`, `APP_ENV=test`, an explicit child `DATABASE_URL` override,
  synthetic users/cards, disabled external AI/OCR settings and teardown that
  stops all processes and removes the temporary directory. It builds the Vue
  production bundle with `VITE_CARDS_API_BASE_URL=/` (same-origin), serves
  `web/dist` through a disposable loopback reverse proxy on
  `http://127.0.0.1:5192` that emulates the reference nginx routing/caching/
  static headers, and runs the real isolated FastAPI app on
  `http://127.0.0.1:5193` (never ports `8000`/`5173`/`5180`/`5181`/`5190`/
  `5191`). It verifies `/`, `/assets/*` and SPA fallback behavior, hashed
  immutable caching, missing-asset `404`s, static CSP/`nosniff`/frame/referrer/
  HSTS headers, exact API route proxying, restrictive-CSP browser compatibility
  without `unsafe-inline`/`unsafe-eval`, and browser login/board/My Cards/safe
  create/session-reload/logout flows with no browser request leaving the proxy
  origin. It does not run nginx/TLS or exercise PRD/Assistant happy paths.
  The disposable host differs from the real nginx template: it is plain
  loopback HTTP (no nginx process, TLS handshake, certificates or HTTP-to-HTTPS
  redirect; HSTS and `X-Forwarded-Proto: https` emulate the template's 443
  server block), has no `client_max_body_size 12m` limit or upstream keepalive,
  and simplifies nginx error bodies/path normalization. Staging verification of
  the real template remains required.
- The isolated integration smoke suites (`npm run test:integration:smoke` and
  `npm run test:integration:production`) are local-only audit/developer
  verification and are not run by `.github/workflows/tests.yml`. Hosted CI
  (workflow `Cards API Tests`, run #73,
  `https://github.com/mahZzzzz/-cards-api/actions/runs/50621881777`) passed for
  branch `feature/vue3-typescript-frontend` at commit `38ba12a` with all five
  jobs (`test`, `frontend-test`, `web-build`, `web-browser-test`,
  `dependency-audit`); see `CUTOVER_READINESS.md` for the exact scope. The
  local-only smoke suites do not replace staging acceptance.
- `npm run manual:ui` starts the human manual-testing environment (B2.6c-5b-1)
  and keeps it running until the operator presses Ctrl+C. It reuses the
  B2.6c-3a isolation model (new `cards-manual-ui-*` temporary directory outside
  the repository, disposable `manual-cards.db`, disabled `python-dotenv`,
  `APP_ENV=test`, explicit child `DATABASE_URL`, synthetic users/cards/comment,
  disabled external AI/OCR settings) and serves the Vue app on
  `http://127.0.0.1:5194` behind an API proxy to the isolated FastAPI app on
  `http://127.0.0.1:5195` (never ports `8000`/`4173`/`5173`/`5180`/`5181`/
  `5190`–`5193`). Startup prints the browser URL and synthetic credentials;
  shutdown stops both processes, removes the temporary directory and verifies
  the repository `cards.db` was untouched. Nothing starts it automatically and
  CI does not run it. See `MANUAL_TESTING.md` for the manual checklist.
- The export script requires the backend Python dependencies. With the
  repository virtual environment active it runs via `npm run openapi:export`;
  on Windows without activation run
  `..\.venv\Scripts\python.exe scripts\export_openapi.py` from `web/`.

## API base URL configuration

`VITE_CARDS_API_BASE_URL` is a build-time setting. If unset or blank, both
development and production use the same origin that served the Vue bundle
(empty base URL):

- In development, Vite's proxy (above) forwards the API routes to the local
  FastAPI process, so the browser still calls the same origin.
- In production, the reverse proxy serves `web/dist` and forwards the API
  routes to FastAPI on the same origin. There is **no** browser-facing
  `http://127.0.0.1:8000` default for production builds.

For an explicitly configured build:

- Same-origin proxying is recommended: `VITE_CARDS_API_BASE_URL=/` normalizes
  to the same-origin empty base. A root-relative path such as `/cards-api`
  (without `//`, queries, fragments, whitespace or backslashes) also works if
  the reverse proxy mounts the API under that prefix.
- A genuinely cross-origin API requires an absolute `https://` URL with no
  embedded credentials, query string or fragment. Production builds reject
  `http://` URLs and `localhost`/loopback hosts. Development overrides may
  still use `http://` (for example a local API on another port).
- Malformed or unsafe values fail `npm run build` with an
  `Invalid VITE_CARDS_API_BASE_URL: ...` error instead of silently shipping a
  broken bundle. Error messages never echo embedded credentials.

Examples from `web/`:

```powershell
$env:VITE_CARDS_API_BASE_URL = '/'
npm run build
```

```bash
VITE_CARDS_API_BASE_URL=/ npm run build
```

Do not commit a `.env` or `.env.local` file with deployment values. `vite
preview` is a local preview tool only: it has no API proxy and is not the
production hosting configuration.

## Production hosting configuration

The prepared reference configuration is
[`deploy/nginx.cards-vue.conf.example`](deploy/nginx.cards-vue.conf.example).
It is a **placeholder template only**: it uses `cards.example.invalid`,
example certificate paths and an example `web/dist` path, is not installed or
wired anywhere, and must be adapted and verified in staging by the operator
after the cutover approvals. A real production domain and TLS certificates
have deliberately not been selected.

### Chosen approach: same-origin static hosting + reverse proxy

Serve the built Vue `web/dist/` as static files and proxy the FastAPI routes
on the same origin. This avoids browser cross-origin API calls, avoids
extending the backend CORS allow-list for an unknown production domain, and
lets the reverse proxy own TLS, HSTS, CSP and static security headers.

Build for this layout from `web/`:

```bash
VITE_CARDS_API_BASE_URL=/ npm run build
```

### Routes forwarded to FastAPI

Only the API routes used by the Vue app are forwarded. The path, HTTP method,
query string, request body and `Authorization`/`Content-Type` headers must be
preserved (`proxy_pass` must not rewrite or strip the API prefix).

| Route | Methods | Behavior |
| --- | --- | --- |
| `/auth/*` | `GET`, `POST`, `OPTIONS` | FastAPI: `/auth/login`, `/auth/logout`, `/auth/me` |
| `/cards` | `GET`, `POST`, `OPTIONS` | FastAPI: list/create cards |
| `/cards/*` | `GET`, `PATCH`, `DELETE`, `OPTIONS` | FastAPI: card item and `/cards/{card_id}/comments` (comments also `POST`) |
| `/health` | `GET`, `OPTIONS` | FastAPI health check (exact path, not as an SPA fallback) |
| `/prd/*` | `POST`, `OPTIONS` | FastAPI: `/prd/preview` multipart upload |
| `/assistant/*` | `POST`, `OPTIONS` | FastAPI: `/assistant/chat` |

The template matches `/auth`, `/cards`, `/prd` and `/assistant` with path
boundaries plus exact `/health`. The proxy body limit must allow the backend's
10 MB PRD upload limit plus multipart overhead (the template uses
`client_max_body_size 12m`). FastAPI's `GET /` JSON root route is **not**
forwarded: `/` is the Vue `index.html`. In production FastAPI disables
`/docs`, `/redoc` and `/openapi.json`, and the template does not expose them.

### Static and SPA fallback behavior

- `GET /` and `GET /index.html` serve `web/dist/index.html` with
  `Cache-Control: no-cache` so a deployment or rollback cannot leave a stale
  entry referencing old hashed assets.
- `/assets/*` serves Vite's content-hashed files with long-lived immutable
  caching. A missing `/assets/...` file returns a real `404` and must never
  fall back to `index.html`.
- Other non-proxied `GET`/`HEAD` paths fall back to `/index.html` for SPA
  history routing. Proxied API prefixes and exact `/health` take precedence
  and are never sent to the SPA fallback. The current Vue app has one entry at
  `/`, so this is forward-compatible behavior rather than a required router.
- Keep legacy `frontend/` intact. Rollback is a proxy/static-root switch back
  to `frontend/` with the same origin, not a backend or database rollback.

### HTTPS, security headers and CSP

- Terminate TLS at the reverse proxy, redirect HTTP to HTTPS, and use
  TLS 1.2/1.3. Set `Strict-Transport-Security` only on HTTPS responses (the
  template uses `max-age=31536000`; add `includeSubDomains`/`preload` only
  after the domain owner approves them). FastAPI does not emit HSTS.
- Static Vue responses need their own headers because FastAPI's middleware
  only covers API responses: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, plus HSTS and CSP.
- The template CSP is:
  `default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'`.
  It allows the local Vue bundle and same-origin API calls without
  `unsafe-inline` or `unsafe-eval`. If a cross-origin API is explicitly
  approved later, add only that exact `https://` origin to `connect-src` and
  re-verify the build.
- Proxied API responses keep FastAPI's own security headers and production CSP
  (`default-src 'none'; frame-ancestors 'none'`); the static CSP must not
  overwrite them. In nginx, `add_header` in a location overrides server-level
  `add_header`, so the template repeats the static headers in each static
  location and leaves API headers to FastAPI (with server-level HSTS inherited
  by the proxy locations).
- Verify headers and TLS with staging checks; the repository tests validate
  the placeholder template structure and B2.6c-3b exercises the routing,
  caching and headers through a disposable loopback proxy emulation, but no
  live nginx/TLS setup has been run.

### CORS implications

- **Same-origin (preferred):** the browser calls the API on the origin that
  served the bundle, so no CORS preflight or production-origin allow-list
  entry is needed. Authentication remains bearer-token based in per-tab
  `sessionStorage` (`allow_credentials=False`), not cookies.
- **Cross-origin (alternative, not configured):** an absolute
  `VITE_CARDS_API_BASE_URL=https://...` build also requires adding the exact
  frontend origin to the backend `CORSMiddleware` allow-list in `app/main.py`
  (currently only three localhost origins), deploying that reviewed backend
  change, and adding the API origin to the CSP `connect-src`. Do not use a
  wildcard origin. That backend change requires separate approval and is not
  part of this workspace.

### Remaining approval gates

No production cutover has been performed. Hosted CI passed for commit
`38ba12a` (workflow `Cards API Tests`, run #73), but before serving Vue in
production `CUTOVER_READINESS.md` still requires real-backend staging
acceptance, staged verification of this serving/TLS/CSP/CORS configuration,
cutover labels/root deployment documentation, parity decisions, and the
rollback drill/residual-risk sign-off. Local mock-browser, configuration and
disposable production-proxy smoke tests do not replace those gates, and the
isolated integration smoke commands are local-only and not part of hosted CI.

## API types and client

- `src/api/openapi.json` is generated from the existing FastAPI application.
- `src/api/schema.d.ts` is generated by `openapi-typescript` and must not be
  edited by hand.
- `src/api/client.ts` provides a typed transport foundation (`createApiClient`,
  typed operation response/request/query helpers, and `ApiError`). The client
  never reads or writes browser storage. Bearer tokens are supplied by an
  injected `getAccessToken` callback, and a centralized `onUnauthorized` hook
  fires only for 401 responses (403 stays an ordinary permission error).
- `src/api/instance.ts` binds the shared Vue transport to the Pinia auth store:
  tokens are read only from that store and 401s are routed through its central
  handler.
- `src/config/api.ts` / `src/config/apiBaseUrl.ts` resolve and validate the
  API base URL; the production default is the same origin.
- `src/stores/auth.ts` is the single Vue auth/session owner. It restores and
  persists the legacy per-tab `sessionStorage` entry `cardsBoardSession`
  (never `localStorage`), exposes the verified user id/role/username,
  hydrates legacy sessions without an `id` via `GET /auth/me`, and exposes the
  legacy expired-session message after a 401.
- `src/api/auth.ts` provides typed wrappers for `GET /auth/me`,
  `POST /auth/login` and `POST /auth/logout`. The auth store exposes `signIn`
  and `signOut`; `LoginForm.vue` renders the accessible credential form and
  the authenticated shell renders the logout control. Login/logout reset
  session-scoped board, My Cards, PRD and Assistant state through the shared
  session epoch.

## Ownership boundaries for future migration batches

- **Backend contract**: the FastAPI application owns routes, validation,
  roles, error contracts and OpenAPI output. This workspace only consumes the
  generated schema; it does not change backend behavior or CORS.
- **Auth/session**: the existing vanilla frontend still owns the active
  authentication UI until cutover. Within Vue, `src/stores/auth.ts` is the
  single session owner (restoration, per-tab storage compatibility,
  identity/role exposure, `/auth/me` hydration, login/logout, token injection
  and centralized 401 handling). Do not create another Vue session store.
- **Existing frontend**: `frontend/index.html`, `app.js`, `ui-logic.js` and
  `style.css` stay functional and unchanged until a feature slice is explicitly
  cut over. Migration batches must not mount Vue into existing DOM elements or
  load Vue assets from the vanilla page.
- **Vue feature slices**: future batches own only the views, Pinia stores and
  supporting styles they introduce under `web/src/`. Pinia stores may own Vue
  view state after a slice is migrated, but must not mirror authoritative
  server state or replace existing frontend logic before cutover.
- **API client**: endpoint wrappers live under `web/src/api/` and use the
  generated schema. Authorization decisions remain backend-owned; Vue stores
  only reflect the verified identity/role from the auth session.
- **Build/dev isolation**: `web/` keeps its own package manager files,
  lockfile, TypeScript config and Vite dev/preview servers. Browser acceptance
  tests live in `e2e/` and run only against the disposable mock API, locally
  via `npm run test:browser` and in CI against Playwright's installed Chromium.
  The reference hosting template lives in `deploy/` and is not deployed by the
  workspace.
- **Data and secrets**: no database, migration, `.env`, or external AI API
  changes belong in this workspace.
