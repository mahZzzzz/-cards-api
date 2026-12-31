# Cards Board Specification

## Purpose

The Cards Board is a small project-management application for tracking task cards through a fixed workflow. It provides a FastAPI REST API, a persistence layer (SQLite by default; PostgreSQL is selectable via `DATABASE_URL` and is not the activated default), and a vanilla JavaScript Kanban-style frontend.

The board lets users create cards, move them through stages, assign cards, and add comments. Data is stored in the configured database — SQLite by default — and survives backend restarts.

## Card Fields

| Field | Type | Rules |
|---|---|---|
| `id` | integer | Assigned by the server; never reused. |
| `title` | string | Required; 1–100 characters. |
| `description` | string | Optional on create; defaults to `""`; maximum 1000 characters. |
| `status` | enum | `spec`, `ready`, `in_progress`, `review`, or `done`; new cards start as `spec`. |
| `assignee` | string or null | Optional; `null` means unassigned; empty or whitespace-only values are rejected. Legacy free-text label, ≤100 characters. |
| `assignee_id` | integer or null | Optional (Batch B); `null` means no identity-linked assignment; when set, references an existing `users.id` (human or agent), enforced by a foreign key. |

`assignee` (free text) and `assignee_id` (identity reference) are mutually exclusive representations: a payload setting both non-null is rejected with `422` (`"Cannot set both 'assignee' and 'assignee_id'"`), setting one clears the other, and each explicit `null` clears only its own representation. Cards still record no creator or owner field. Legacy stored free-text values are never rewritten; `assignee_id` is added alongside them, null on existing rows until someone assigns by identity.

## Statuses and Transitions

Allowed transitions:

| From | To |
|---|---|
| `spec` | `ready` |
| `ready` | `in_progress` |
| `in_progress` | `review` |
| `review` | `done` |
| `done` | none |

Forbidden transitions:

- Moving backwards, such as `review` → `in_progress`.
- Skipping stages, such as `spec` → `done`.
- Any transition away from `done`.
- Any status value outside the five defined values.

An illegal transition returns HTTP `409` with `{"detail": "Illegal card status transition"}`. Submitting the card's current status is accepted and leaves the status unchanged.

Role gate (Batch D): the `agent` account role is denied two otherwise-legal transitions — `spec → ready` (approving a spec) and `review → done` (completing a card). A no-op (re-sending the card's current status) is not a move and stays accepted for every role. An agent attempt returns HTTP `403` with `{"detail": "Agents cannot approve specs or move cards to done"}`, changes no stored field (the denial happens inside the update transaction, which rolls back), and emits one `authz.denied` audit event; no `card.updated` success event follows. The gate applies to every route that changes status, including the Board Assistant confirmation path, which calls this same endpoint. Human roles are unchanged: members and admins can perform every allowed transition; no independent-approval rule is imposed on humans (open instructor decision).

Backward moves, including `review` → `in_progress`, remain forbidden; no rework path is approved (N-7 decision 3).

## API Endpoints

| Method | Endpoint | Behavior |
|---|---|---|
| GET | `/` | Returns a running message. |
| GET | `/health` | Returns `{"status": "ok"}`. |
| GET | `/cards` | Lists all cards. Optional `?assignee=<positive integer>` filters to cards whose `assignee_id` equals that user id (My Cards); unknown ids return `200 []`, invalid values `422`. |
| POST | `/cards` | Creates a card; returns `201`; status is always `spec`. |
| GET | `/cards/{card_id}` | Returns one card; `404` if missing. |
| PATCH | `/cards/{card_id}` | Updates any supplied card fields; omitted fields stay unchanged; `404` if missing; `403` when an `agent` attempts a denied approval/completion move (status changes roll back entirely). |
| DELETE | `/cards/{card_id}` | Deletes the card and its comments (admin only); returns `204`; `404` if missing. |
| POST | `/cards/{card_id}/comments` | Adds a comment; returns `201`; `404` if the card is missing. |
| GET | `/cards/{card_id}/comments` | Lists the card's comments; `404` if the card is missing. |
| POST | `/prd/preview` | Uploads a PDF and returns draft cards and ambiguities; does not save cards. |
| POST | `/assistant/chat` | Answers a question about the board using `{"message": "..."}` and returns `{"reply": "..."}`; may also return an unsaved `proposal`. |
| POST | `/auth/login` | Exchange a username and password for a bearer token. |
| GET | `/auth/me` | Return `{id, username, role}` for the presented token's session. |
| POST | `/auth/logout` | Revokes the bearer token; returns `204`. |

All endpoints except `GET /`, `GET /health`, and `POST /auth/login` require `Authorization: Bearer <token>`. `POST /auth/logout` also requires a valid bearer token because it revokes the token presented with the request. A missing, invalid, or expired token returns `401`.

The assistant's **answers are read-only**. It may additionally return a proposed `create_card`, `move_card`, or `add_comment` action. That proposal is not a database write: it is applied only when the user explicitly confirms it in the frontend, which then calls the normal card and comment endpoints and is subject to their usual validation and authorization checks.

## Authentication and Roles

- Users are stored server-side; passwords are salted and hashed with scrypt.
- Login returns an opaque bearer token. Only the token's hash is stored, and tokens expire after 8 hours.
- Two human roles exist: `admin` and `member`. A third account role, `agent`, was introduced in December 2026 as the identity foundation for coding-agent accounts (Batch A) and given its core transition restrictions (Batch D).
- Agent accounts authenticate through the same `/auth/login` route as humans and hold no admin rights. An `agent` token is denied `spec → ready` and `review → done` with `403`, and cards can be assigned to agent accounts by id (`assignee_id`). Other surfaces (card field edits, other legal moves, comments, assistant, PRD preview) remain member-level; whether an agent may act only on cards assigned to it remains an open instructor decision. The board UI (Batches E1–E4) accepts all three roles, verifies identity through `GET /auth/me`, provides the My Cards toggle, supports identity-linked assignment by account ID or "Assign to me", and hides only the agent-denied Next Stage actions while the server remains authoritative. Real agent credentials must stay unissued outside isolated tests until the bundle is reviewed and a browser acceptance pass is recorded.
- The first admin is created at startup from the `BOOTSTRAP_ADMIN_USERNAME` and `BOOTSTRAP_ADMIN_PASSWORD` environment variables. Startup fails if no users exist and those variables are missing, and a bootstrap password shorter than 15 characters is rejected.
- All card, comment, assistant, and PRD operations require a signed-in user.
- `member` may list and read cards, create cards, update card fields including status and assignee, add and list comments, use the assistant, and use PRD preview.
- `admin` may do everything a member may do, and is additionally the only role allowed to delete cards. A member's attempt to delete a card returns `403`.
- There is currently no endpoint to create, list, edit, or delete users. `GET /auth/me` (Batch C) returns only the caller's own `{id, username, role}`, derived entirely from the server-side session behind the bearer token; it exposes no other account and does not relax the no-registration rule. Additional members and agent accounts are created by an operator with direct database access (see Confirmed Product Decisions and the seeding procedure in `README.md`).

## Validation and Error Rules

### HTTP 422 — Invalid request data

- Missing or empty `title`; title longer than 100 characters.
- Description longer than 1000 characters.
- Invalid `status` value.
- Explicitly null `status` on update; detail is `"Status cannot be null"`.
- Explicitly null `title` on update; detail is `"Title cannot be null"`.
- Explicitly null `description` on update; detail is `"Description cannot be null"`.
- Empty or whitespace-only `assignee`; assignee longer than 100 characters.
- Comment `text` shorter than 1 character or longer than 5000 characters.
- Assistant `message` that is empty or whitespace-only; detail is `"Message cannot be empty"`.
- Malformed request bodies or wrong field types.
- A PRD with no readable sections, or a PRD breakdown that produced no draft cards.

Comment `author` sent in a request body is ignored. The stored author is always the authenticated username, which is at most 100 characters.

### HTTP 409 — Illegal status transition

- Any transition not listed in the allowed table.

### Other errors

- `401` — not authenticated, or the bearer token is invalid or expired.
- `403` — the authenticated user lacks the required role (card deletion requires `admin`; an `agent` attempting `spec → ready` or `review → done` is denied).
- `404` — card not found, including comment operations on a missing card.
- `400` — PRD upload is not a PDF or is not a valid PDF.
- `413` — PRD upload exceeds 10 MB, or exceeds the page limit (50 pages, or 20 pages with OCR), or extracted text exceeds 50,000 characters.
- `429` — too many failed logins, or an AI quota is exhausted. A `Retry-After` header is returned.
- `503` — the assistant or OCR service is unavailable.

## Comments and Assignment

**Comments**
- A comment has `id`, `card_id`, `author`, and `text`.
- `author` and `text` are required and must contain at least one character; stored `author` is limited to 100 characters and `text` to 5000 characters.
- `author` is always the authenticated username. A client-supplied `author` is ignored.
- Comments belong to an existing card.
- Any authenticated user may comment on any existing card.
- There is no endpoint to edit or delete an individual comment.
- Deleting a card also deletes its comments.

**Assignment**
- A card can be assigned two ways, never simultaneously: the legacy `assignee` free-text label, or the identity-linked `assignee_id`.
- `assignee` may be set when creating a card; it is free text (≤100 characters), not a reference, and blank or whitespace-only values return `422`. This existing behavior is unchanged for clients that keep sending `assignee`.
- `assignee_id` (Batch B) references an existing `users.id` — a human or an agent account. It must be a positive integer; zero or negative values return `422`. An id that does not reference an existing user returns `422` with `"Assignee does not reference a known user"`; the same sanitized message answers a user deleted in a write race (the database foreign key prevents any dangling reference and never surfaces as `500`).
- Setting one representation clears the other (switching between legacy text and an identity id is well-defined). A payload that sets both non-null returns `422` with `"Cannot set both 'assignee' and 'assignee_id'"`.
- `PATCH /cards/{card_id}` can assign, change, or remove either form. Sending `"assignee": null` clears the text label and `"assignee_id": null` clears the identity reference; a `null` clears only its own form.
- Adding `assignee_id` is backward compatible: existing rows keep their stored `assignee` text with `assignee_id` null, and prior free-text assignment tests are unaffected.
- Cards have no separate owner or creator field, and no assignment-based edit restriction is enforced (any authenticated user may edit any card, N-7 decision 1). Whether an agent may act only on cards assigned to it remains an open instructor decision (see §19 of `architecture.md`).

## SQLite Persistence

Implementation note (2026-12, `feature/postgresql-alembic`): SQLite remains
the default and production backend described by this contract. A PostgreSQL
backend is selectable through `DATABASE_URL` (adapter, Alembic baseline,
startup preflight and migration tooling are implemented and verified by
opt-in live tests against a disposable rehearsal database), but it is not
activated by default and no production cutover has been performed. The rules
below describe the SQLite path.

- Data is stored in `cards.db` using the `cards`, `comments`, and `counters` tables. Since Batch B, `cards.assignee_id` carries a foreign key to `users.id` (null for unassigned and for legacy free-text assignments).
- Authentication and quota state use additional `users`, `sessions`, `login_attempts`, and `ai_usage` tables.
- On startup with SQLite, the schema is initialized and persisted cards and comments are loaded into the application. When PostgreSQL is selected, startup never creates schema: it runs a read-only preflight against the Alembic-managed database and refuses to boot unless the required baseline and Agent Runner tables and the application's current Alembic revision (`0007_agent_operation_intent_hardening`, the current head) are present.
- Card and comment writes are persisted immediately, so data survives backend restarts.
- Card and comment IDs are tracked in the `counters` table and are never reused after deletion or restart. Existing databases without counters are initialized from their highest stored IDs.
- Deleting a card removes the card and its comments in one database transaction.
- Automated tests use isolated temporary SQLite databases and do not modify the real `cards.db`.

## Current Implemented Behavior

This section describes how the running application behaves today. It is descriptive, not a new requirement. Where behavior goes beyond the original requirements, it is noted here.

### Permissions

- Every card, comment, assistant, and PRD route requires a bearer token; otherwise `401`.
- `member` can create cards, read all cards, update any card's title, description, status, or assignee, add and list comments on any card, use the assistant, and use PRD preview.
- `admin` can do everything a member can, and is the only role allowed to delete a card. A member's delete attempt returns `403`.
- `agent` is an account role added as the identity foundation (Batch A) with the two instructor-required transition denials enforced server-side (Batch D): `spec → ready` and `review → done` return `403` with `"Agents cannot approve specs or move cards to done"`, write nothing, and audit as one `authz.denied` event with no success `card.updated` event. The check runs inside the single card-update transaction, so a mixed PATCH (status plus other fields) is denied atomically, and a concurrent status change cannot slip a forbidden move past it. The Board Assistant confirmation path reuses the same PATCH route and inherits the gate; `/assistant/chat` itself writes nothing. Remaining limits: agents keep the member-level surface on all other card operations (no ownership or assignment-scope policy yet — an open instructor decision), and DELETE stays admin-only. Frontend identity integration E1–E4 is implemented (role-aware sessions, My Cards toggle, identity assignment controls, and agent-aware Next Stage visibility); real agent credentials must still stay unissued outside isolated tests until the bundle is reviewed and a browser acceptance pass is recorded.
- No endpoint creates users. The first admin comes from bootstrap environment variables; additional members and agent accounts require direct database seeding. `GET /auth/me` returns the calling token's own `{id, username, role}` from the server-side session; client-supplied identity parameters cannot influence it.
- The frontend hides the delete control for non-admins and repeats the admin check before issuing a delete.
- Batch E1 (frontend identity): the board UI accepts sessions for all three roles (`admin`, `member`, `agent`), treats the stored numeric user id as optional (legacy sessions remain valid), and resolves the authoritative `{id, username, role}` from `GET /auth/me` after login and on session restore; the server response always overrides locally cached identity values, and a 401 follows the existing expired-session sign-out path. `403` failures display the backend's sanitized detail when present (generic fallback otherwise).
- Batch E2 (My Cards toggle): the session bar has an accessible "My Cards" checkbox, off by default and reset on login and logout. Off, the board requests `GET /cards` exactly as before. On, it requests `GET /cards?assignee=<id>` using only the id verified via `GET /auth/me` — never a typed or unverified value; when no verified id is available the toggle reverts and an explicit, announced message asks the user to sign in again instead of pretending the board is filtered. While filtered, a status line reports the shown count and account, with a distinct empty-state message; all refresh flows (create, edit, comment, PRD, assistant) keep the current filter through one central `loadCards()` decision. Card rendering, ordering, and permissions are unchanged.
- Batch E3 (identity assignment controls): the details modal now offers an "Assign by account ID" numeric input and an "Assign to me" button alongside the preserved free-text name field. A tested planner (`ui-logic.js`) guarantees the UI never sends both representations in one request: both filled → a local conflict message (no request); invalid/non-positive id → a local error; only an id → `PATCH {assignee_id: N}`; only a name → `PATCH {assignee}` (backend switching semantics, setting one clears the other, are relied on, not reimplemented). "Assign to me" may use only the `/auth/me`-verified numeric id; without it, the action refuses with a sign-in prompt. Remove Assignment clears only the currently active representation via the matching null field. Identity assignments display as "Account #N" (never an invented username); legacy free-text values display exactly as stored with no automatic conversion. Server-side validation errors (e.g. unknown account id → 422 with `"Assignee does not reference a known user"`) are shown inline, sanitized, and the board/modal state is left untouched on failure; successful changes refresh through the filter-aware `loadCards()`.

- Batch E4 (agent-aware status controls): the details modal hides the "Next Stage" action for `spec` and `review` cards when the verified session role is `agent` (with an explanatory `title` tooltip), keeping `ready → in_progress` and `in_progress → review` available; `member`/`admin` see every existing move and the terminal `done` behavior is unchanged for all roles. A click-time guard repeats the same decision as defense in depth, and the backend remains the sole authority: any request that reaches the server is still answered by Batch D rules and its sanitized 403 detail is displayed through the existing `apiFetch` path. The UI makes no claim about cards being restricted to their assignee — that policy remains an open instructor question. With E4, the E batch's frontend work is complete pending a browser acceptance pass and the unresolved product decisions; no backend code changed in E1–E4.

### Card operations

- Creating a card returns `201`, a server-assigned ID, and status `spec`.
- `GET /cards` lists the full board in creation (ID) order. `GET /cards?assignee=<id>` (Batch C) returns only cards whose `assignee_id` equals that id, in the same order and shape; without the parameter the response is exactly as before the filter existed. Unknown ids return `200 []`; non-integer or non-positive values return the standard `422`. The filter matches the identity reference only — legacy free-text `assignee` rows are never matched — and any signed-in user may query any id (shared board; no per-user ACL).
- `PATCH` applies only supplied fields; omitted fields are unchanged. Sending the card's current status is accepted and changes nothing.
- Explicitly null `status`, `title`, or `description` returns `422` with the corresponding `... cannot be null` detail.
- Deleting a card returns `204`, removes the card and its comments in one database transaction, and returns `404` if the card is missing.
- Card and comment IDs come from the `counters` table and are never reused.
- No creator or owner is recorded, and no per-card access check exists.

### Status transitions

- Only `spec → ready → in_progress → review → done` is accepted, one stage at a time.
- `review` may only move to `done`; `done` is terminal.
- Backward, skipped, and post-`done` moves return `409` with `"Illegal card status transition"` for every role, including agents (409 precedence is unchanged).
- The Batch D role gate applies after legality: an agent performing a legal `spec → ready` or `review → done` gets `403`; a human performing the same move gets the existing `200`.
- The assistant validates move proposals against the same transition map; role denial happens when the confirmed proposal reaches `PATCH`.

### Comment authorship

- A stored comment has `id`, `card_id`, `author`, and `text`.
- `author` is always the authenticated username; any `author` in the request body is ignored.
- Any authenticated user may comment on any existing card.
- Comments cannot be edited or deleted individually; they are removed only when their card is deleted.

### AI assistant

- `/assistant/chat` answers from a snapshot of the persisted board and never writes to the database.
- It may return at most one proposal: create a card, move a card, or add a comment.
- The proposal is validated server-side (existing card, legal transition, valid comment text) before being returned.
- The frontend shows the proposal and requires an explicit Confirm or Cancel. Confirm is the only path that writes, and it calls the normal card or comment endpoint, so validation and role checks still apply. Cancel discards it. Only one proposal may be pending at a time.
- Empty messages return `422`; assistant failures return `503`; usage is limited per user (10 requests per 60 seconds).

### PRD preview and selected-card approval

- `/prd/preview` validates the upload (PDF extension, PDF signature, 10 MB limit, 50 pages or 20 with OCR, 50,000 extracted characters), returns draft cards and ambiguities, and saves nothing.
- Each draft contains `title`, `goal`, `acceptance_criteria`, `dependencies`, `prd_section`, and `possible_duplicate`; the duplicate flag is advisory.
- The frontend lets the user select drafts and confirm "Add selected"; each selected draft is created with `POST /cards` as a `spec`, unassigned card.
- The created description is assembled from the draft's goal, acceptance criteria, dependencies, and source section, then truncated to the 1000-character description limit. There is no edit-before-add step; later changes use `PATCH`.
- Successful drafts are removed from the preview list and failures are counted and reported.
- Usage is limited per user (5 previews per hour, 3 of them OCR).

### Validation limits

- `title`: 1–100 characters; whitespace-only or invisible-only titles are rejected.
- `description`: at most 1000 characters; defaults to `""`.
- `assignee`: at most 100 characters; `null` allowed; blank, whitespace-only, or invisible-only values rejected.
- `assignee_id`: positive integer or `null`; unknown user ids rejected with `"Assignee does not reference a known user"`; a payload setting both `assignee` and `assignee_id` non-null rejected with `"Cannot set both 'assignee' and 'assignee_id'"`.
- `status`: one of the five defined values.
- Comment `text`: 1–5000 characters; invisible-only text rejected.
- Assistant `message`: at most 4000 characters.
- PRD upload: at most 10 MB.

### HTTP status codes

`200`, `201`, and `204` for success; `400` for a non-PDF or invalid PDF; `401` for missing or invalid authentication; `403` for insufficient role (admin-only card deletion; `spec → ready` and `review → done` denial for agents); `404` for a missing card; `409` for an illegal transition; `413` for oversized uploads or too many pages; `422` for invalid data; `429` for login lockout or exhausted AI quota; `503` for an unavailable assistant or OCR service.

## Confirmed Product Decisions (N-7)

These six policies were reviewed against the implementation and confirmed as the project baseline. They are requirements, not proposals, and they describe behavior the running application already provides. They do not add endpoints, roles, ownership fields, or workflow transitions.

1. **Card ownership versus assignee.** `assignee` is a descriptive free-text label and does not reference a user account. Cards record no creator or owner, and any signed-in user may create, read, edit, move, assign, or comment on any card. Editing is board-wide by design; a per-card owner, per-card ACL, or creator-only restriction is not approved.
2. **Member permissions.** A `member` may create, read, update, move, assign, and comment on any card, use the assistant, and use PRD preview. Only an `admin` may delete a card; a member's delete attempt returns `403`. Access is not limited by assignee or creator.
3. **Backward status transitions.** Only `spec → ready → in_progress → review → done` is accepted, one stage at a time. Backward moves, including `review → in_progress`, skipped stages, and every move away from `done`, remain forbidden and return `409`. No rework transition is approved.
4. **User onboarding.** The first admin is created at startup from `BOOTSTRAP_ADMIN_USERNAME` and `BOOTSTRAP_ADMIN_PASSWORD`; startup fails when no users exist and those variables are missing, and a password shorter than 15 characters is rejected. There is no registration endpoint and no user-management endpoint or screen. Additional members are created only by an operator with direct database access, using the seeding procedure documented in `README.md`. Public registration is not approved.
5. **PRD preview and draft approval.** `/prd/preview` returns draft cards and saves nothing. The frontend lists each draft with a checkbox; the user selects drafts and confirms "Add selected", which sends one `POST /cards` per selected draft as an unassigned `spec` card. There is no editing of drafts before creation. The created description is assembled from the draft's goal, acceptance criteria, dependencies, and source section, then truncated to the 1000-character description limit. After creation, changes use `PATCH /cards/{card_id}` for title, description, status, or assignee, with the usual validation and transition rules.
6. **Assistant write proposals.** `/assistant/chat` answers are read-only and never write to the database. The assistant may return at most one unsaved `create_card`, `move_card`, or `add_comment` proposal, validated server-side. The proposal is applied only after the user clicks Confirm in the frontend; Confirm calls the normal card or comment endpoint, so authentication, authorization, validation, and transition checks still apply. Cancel discards the proposal, and only one proposal may be pending at a time. Automatic or assistant-initiated writes are not approved.

**Post-N7 change (December 2026, agent identity batches).** These batches implement the instructor's week-5 next step from the 9 December review ("Add agent accounts (a role that cannot approve or move to `done`), make the assignee a user or agent ID, and add a `?assignee=` filter for 'My cards'"). Batch A added the role and its schema/validation layers; Batch D enforces the "cannot approve or move to `done`" rule server-side (`403`, audited, transactional); Batch B adds the identity-linked `assignee_id` reference alongside the preserved free-text `assignee` (superseding the free-text-only half of decision 1 exactly as the instructor's next step requires — card ownership, per-card ACLs, and assignment-based edit restrictions remain declined by decision 1 and are not introduced); Batch C adds the backend My-Cards capability: the `GET /cards?assignee=<id>` filter (by identity reference, 200-empty for unknown ids, 422 for invalid values) and `GET /auth/me` for the caller's session-derived `{id, username, role}`. Batches E1–E4 add the frontend identity integration: all three roles with server-verified identity (E1), the "My Cards" toggle (E2), identity-linked assignment controls including "Assign to me" (E3), and agent-aware Next Stage visibility (E4). Not yet delivered: `/users` (so there is no username picker or directory; IDs are typed or taken from the verified session); no human independent-approval rule was added (open instructor questions stand); no registration or user-management endpoint exists (decision 4 stands — `/auth/me` exposes only the caller's own identity). Real agent credentials must stay unissued outside isolated tests until the bundle is reviewed and a browser acceptance pass is recorded.

## Acceptance Criteria

- [ ] Creating a card returns `201`, a server-assigned ID, and status `spec`.
- [ ] Cards can be listed, retrieved, updated, and deleted.
- [ ] Invalid input returns `422`; illegal status changes return `409`; missing cards return `404`.
- [ ] The full `spec → ready → in_progress → review → done` workflow succeeds.
- [ ] Comments can be added and listed, and are removed when their card is deleted.
- [ ] An assignee can be set, changed, and removed; blank assignees are rejected.
- [ ] Cards, statuses, assignees, and comments survive a backend restart.
- [ ] Deleted card and comment IDs are not reused after restart.
- [ ] The board assistant and PRD preview use the persisted board state.
- [ ] Requests without a valid bearer token return `401`; members can manage cards and comments, and only admins can delete cards (`403` otherwise).
- [ ] Card access is board-wide: the legacy `assignee` remains a free-text label and the identity-linked `assignee_id` records assignment only; no owner or creator is recorded, and any authenticated member may edit any card.
- [ ] Only the bootstrap admin is created at startup; members are created by an operator, and no registration or user-management endpoint exists.
- [ ] The assistant's answers are read-only; any proposed action is applied only after explicit user confirmation through the normal endpoints.
- [ ] PRD preview saves no cards; only selected drafts are added, as `spec` cards, and later edits use `PATCH`.
- [ ] Comment authorship is taken from the authenticated user and cannot be set by the request body.
- [ ] (Batch A foundation) The role set is `admin`, `member`, and `agent` in the SQLite bootstrap DDL, the Alembic migration chain (introduced in `0002_agent_role`; current head `0007_agent_operation_intent_hardening`), and the data-migration validator; unknown roles are rejected. An `agent` token authenticates but is rejected by `require_admin`, and human card permissions are unchanged. Agent card-transition restrictions were **not** part of that batch and are enforced by Batch D below.
- [ ] (Batch D enforcement) An `agent` token moving a card `spec → ready` or `review → done` returns `403` with the fixed detail, whether the status arrives alone or mixed with other fields; no card field, status, or ID counter changes; one sanitized `authz.denied` event is logged and no `card.updated` success event is emitted. Illegal/skipped moves stay `409`, missing cards stay `404`, unauthenticated stays `401`, current-status no-ops stay `200`, agents keep `ready → in_progress` and `in_progress → review`, and admins/members can complete the full workflow. The Board Assistant confirmation path cannot bypass the gate.
- [ ] (Batch B identity assignment) `cards.assignee_id` is a nullable integer with a database-level foreign key to `users.id`, added by Alembic revision `0003_assignee_identity` without editing earlier revisions; fresh and migrated schemas match, and upgrade/downgrade preserves all rows and legacy assignee text. `CardCreate`/`CardUpdate`/`CardRead` gained `assignee_id` additively; legacy `assignee` behavior is byte-for-byte unchanged. Setting one representation clears the other; both non-null is `422`; unknown or raced-away ids answer `422` with the sanitized message (never 500); agent accounts are assignable; assistant and PRD AI context rows keep the previous five-key shape.
- [ ] (Batch C My Cards + identity) `GET /cards?assignee=<positive integer>` returns only cards whose `assignee_id` matches, in creation (ID) order and the same response shape; an unfiltered `GET /cards` is byte-for-byte the previous full board. Unknown ids return `200 []`; non-integer, zero, negative, or empty values return `422`. The filter matches the identity reference only (legacy free-text assignees never match) and any signed-in user may query any id (no ACL added). `GET /auth/me` returns the bearer session's `{id, username, role}` derived entirely server-side (client-supplied identity params are ignored), requires a valid token (`401` otherwise), and the `POST /auth/login` response keys are unchanged.
