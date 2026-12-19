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
