# Cards Board Specification

## Purpose

The Cards Board is a small project-management application for tracking task cards through a fixed workflow. It provides a FastAPI REST API, a persistence layer (SQLite by default; PostgreSQL is selectable via `DATABASE_URL` on the `feature/postgresql-alembic` branch and is not the activated default), and a vanilla JavaScript Kanban-style frontend.

The board lets users create cards, move them through stages, assign an owner, and add comments. Data is stored in the configured database — SQLite by default — and survives backend restarts.

## Card Fields

| Field | Type | Rules |
|---|---|---|
| `id` | integer | Assigned by the server; never reused. |
| `title` | string | Required; 1–100 characters. |
| `description` | string | Optional on create; defaults to `""`; maximum 1000 characters. |
| `status` | enum | `spec`, `ready`, `in_progress`, `review`, or `done`; new cards start as `spec`. |
| `assignee` | string or null | Optional; `null` means unassigned; empty or whitespace-only values are rejected. |

`assignee` is free text and does not reference a user account; cards have no separate owner or creator field. Implemented limits, including the 100-character `assignee` limit, are listed under Current Implemented Behavior.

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

Backward moves, including `review` → `in_progress`, remain forbidden; no rework path is approved (N-7 decision 3).

## API Endpoints

| Method | Endpoint | Behavior |
|---|---|---|
| GET | `/` | Returns a running message. |
| GET | `/health` | Returns `{"status": "ok"}`. |
| GET | `/cards` | Lists all cards. |
| POST | `/cards` | Creates a card; returns `201`; status is always `spec`. |
| GET | `/cards/{card_id}` | Returns one card; `404` if missing. |
| PATCH | `/cards/{card_id}` | Updates any supplied card fields; omitted fields stay unchanged; `404` if missing. |
| DELETE | `/cards/{card_id}` | Deletes the card and its comments (admin only); returns `204`; `404` if missing. |
| POST | `/cards/{card_id}/comments` | Adds a comment; returns `201`; `404` if the card is missing. |
| GET | `/cards/{card_id}/comments` | Lists the card's comments; `404` if the card is missing. |
| POST | `/prd/preview` | Uploads a PDF and returns draft cards and ambiguities; does not save cards. |
| POST | `/assistant/chat` | Answers a question about the board using `{"message": "..."}` and returns `{"reply": "..."}`; may also return an unsaved `proposal`. |
| POST | `/auth/login` | Exchanges a username and password for a bearer token. |
| POST | `/auth/logout` | Revokes the bearer token; returns `204`. |

All endpoints except `GET /`, `GET /health`, and `POST /auth/login` require `Authorization: Bearer <token>`. `POST /auth/logout` also requires a valid bearer token because it revokes the token presented with the request. A missing, invalid, or expired token returns `401`.

The assistant's **answers are read-only**. It may additionally return a proposed `create_card`, `move_card`, or `add_comment` action. That proposal is not a database write: it is applied only when the user explicitly confirms it in the frontend, which then calls the normal card and comment endpoints and is subject to their usual validation and authorization checks.

## Authentication and Roles

- Users are stored server-side; passwords are salted and hashed with scrypt.
- Login returns an opaque bearer token. Only the token's hash is stored, and tokens expire after 8 hours.
- Two human roles exist: `admin` and `member`. A third account role, `agent`, was introduced in December 2026 (Batch A) as the identity foundation for future coding-agent accounts; it is deliberately an incomplete foundation (see below).
- Agent accounts authenticate through the same `/auth/login` route as humans. Until the follow-up batch implements agent-specific transition restrictions, an `agent` token behaves like an ordinary signed-in `member` token and holds no admin rights. **No real agent accounts should be provisioned until those restrictions ship.**
- The first admin is created at startup from the `BOOTSTRAP_ADMIN_USERNAME` and `BOOTSTRAP_ADMIN_PASSWORD` environment variables. Startup fails if no users exist and those variables are missing, and a bootstrap password shorter than 15 characters is rejected.
- All card, comment, assistant, and PRD operations require a signed-in user.
- `member` may list and read cards, create cards, update card fields including status and assignee, add and list comments, use the assistant, and use PRD preview.
- `admin` may do everything a member may do, and is additionally the only role allowed to delete cards. A member's attempt to delete a card returns `403`.
- There is currently no endpoint to create, list, edit, or delete users. Additional members are created by an operator with direct database access (see Confirmed Product Decisions and the seeding procedure in `README.md`). Agent accounts, once restrictions ship, will use the same operator-only seeding procedure with role `agent`.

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
- `403` — the authenticated user lacks the required role (card deletion requires `admin`).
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
- `assignee` may be set when creating a card.
- `PATCH /cards/{card_id}` can assign, change, or remove the assignee.
- Sending `"assignee": null` removes the assignment.
- Blank or whitespace-only assignees return `422`.
- `assignee` is limited to 100 characters and is currently a free-text label, not a reference to a user account.
- Cards have no separate owner or creator field. Any authenticated user may edit any card (N-7 decision 1).

## SQLite Persistence

Implementation note (2026-12, `feature/postgresql-alembic`): SQLite remains
the default and production backend described by this contract. A PostgreSQL
backend is selectable through `DATABASE_URL` (adapter, Alembic baseline,
startup preflight and migration tooling are implemented and verified by
opt-in live tests against a disposable rehearsal database), but it is not
activated by default and no production cutover has been performed. The rules
below describe the SQLite path.

- Data is stored in `cards.db` using the `cards`, `comments`, and `counters` tables.
- Authentication and quota state use additional `users`, `sessions`, `login_attempts`, and `ai_usage` tables.
- On startup with SQLite, the schema is initialized and persisted cards and comments are loaded into the application. When PostgreSQL is selected, startup never creates schema: it runs a read-only preflight against the Alembic-managed database and refuses to boot unless the baseline tables and the application's current Alembic revision (`0002_agent_role` as of the agent-role foundation) are present.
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
- `agent` is an account role added in December 2026 (Batch A) purely as the identity foundation for coding-agent cards. Today it authenticates like any signed-in user and inherits the ordinary member-level card permissions; it is not granted admin. **Agent-specific restrictions from the instructor's plan — an agent token must not move a card to `done`, and must not approve specs — are not enforced yet.** Until that enforcement batch ships, real agent accounts must not be provisioned or given credentials outside isolated tests; the operator seeding procedure below describes the mechanism but is gated by this policy.
- No endpoint creates users. The first admin comes from bootstrap environment variables; additional members (and, once restricted enforcement ships, agent accounts) currently require direct database seeding.
- The frontend hides the delete control for non-admins and repeats the admin check before issuing a delete.

### Card operations

- Creating a card returns `201`, a server-assigned ID, and status `spec`.
- `PATCH` applies only supplied fields; omitted fields are unchanged. Sending the card's current status is accepted and changes nothing.
- Explicitly null `status`, `title`, or `description` returns `422` with the corresponding `... cannot be null` detail.
- Deleting a card returns `204`, removes the card and its comments in one database transaction, and returns `404` if the card is missing.
- Card and comment IDs come from the `counters` table and are never reused.
- No creator or owner is recorded, and no per-card access check exists.

### Status transitions

- Only `spec → ready → in_progress → review → done` is accepted, one stage at a time.
- `review` may only move to `done`; `done` is terminal.
- Backward, skipped, and post-`done` moves return `409` with `"Illegal card status transition"`.
- The assistant validates move proposals against the same transition map.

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
- `status`: one of the five defined values.
- Comment `text`: 1–5000 characters; invisible-only text rejected.
- Assistant `message`: at most 4000 characters.
- PRD upload: at most 10 MB.

### HTTP status codes

`200`, `201`, and `204` for success; `400` for a non-PDF or invalid PDF; `401` for missing or invalid authentication; `403` for insufficient role; `404` for a missing card; `409` for an illegal transition; `413` for oversized uploads or too many pages; `422` for invalid data; `429` for login lockout or exhausted AI quota; `503` for an unavailable assistant or OCR service.

## Confirmed Product Decisions (N-7)

These six policies were reviewed against the implementation and confirmed as the project baseline. They are requirements, not proposals, and they describe behavior the running application already provides. They do not add endpoints, roles, ownership fields, or workflow transitions.

1. **Card ownership versus assignee.** `assignee` is a descriptive free-text label and does not reference a user account. Cards record no creator or owner, and any signed-in user may create, read, edit, move, assign, or comment on any card. Editing is board-wide by design; a per-card owner, per-card ACL, or creator-only restriction is not approved.
2. **Member permissions.** A `member` may create, read, update, move, assign, and comment on any card, use the assistant, and use PRD preview. Only an `admin` may delete a card; a member's delete attempt returns `403`. Access is not limited by assignee or creator.
3. **Backward status transitions.** Only `spec → ready → in_progress → review → done` is accepted, one stage at a time. Backward moves, including `review → in_progress`, skipped stages, and every move away from `done`, remain forbidden and return `409`. No rework transition is approved.
4. **User onboarding.** The first admin is created at startup from `BOOTSTRAP_ADMIN_USERNAME` and `BOOTSTRAP_ADMIN_PASSWORD`; startup fails when no users exist and those variables are missing, and a password shorter than 15 characters is rejected. There is no registration endpoint and no user-management endpoint or screen. Additional members are created only by an operator with direct database access, using the seeding procedure documented in `README.md`. Public registration is not approved.
5. **PRD preview and draft approval.** `/prd/preview` returns draft cards and saves nothing. The frontend lists each draft with a checkbox; the user selects drafts and confirms "Add selected", which sends one `POST /cards` per selected draft as an unassigned `spec` card. There is no editing of drafts before creation. The created description is assembled from the draft's goal, acceptance criteria, dependencies, and source section, then truncated to the 1000-character description limit. After creation, changes use `PATCH /cards/{card_id}` for title, description, status, or assignee, with the usual validation and transition rules.
6. **Assistant write proposals.** `/assistant/chat` answers are read-only and never write to the database. The assistant may return at most one unsaved `create_card`, `move_card`, or `add_comment` proposal, validated server-side. The proposal is applied only after the user clicks Confirm in the frontend; Confirm calls the normal card or comment endpoint, so authentication, authorization, validation, and transition checks still apply. Cancel discards the proposal, and only one proposal may be pending at a time. Automatic or assistant-initiated writes are not approved.

**Post-N7 change (December 2026, agent-role foundation).** The `agent` account role added by Batch A implements the instructor's week-5 next step from the 9 December review ("Add agent accounts (a role that cannot approve or move to `done`) ..."). It does not change decisions 1–6 for human roles. The role currently exists only as a credential and identity foundation; the "cannot approve or move to `done`" rule is not yet enforced, the assignment column remains free text (decision 1 stands until a later batch), and no registration or user-management endpoint was added (decision 4 stands). Until enforcement ships, real agent accounts must not be provisioned.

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
- [ ] Card access is board-wide: `assignee` is a free-text label, no owner or creator is recorded, and any authenticated member may edit any card.
- [ ] Only the bootstrap admin is created at startup; members are created by an operator, and no registration or user-management endpoint exists.
- [ ] The assistant's answers are read-only; any proposed action is applied only after explicit user confirmation through the normal endpoints.
- [ ] PRD preview saves no cards; only selected drafts are added, as `spec` cards, and later edits use `PATCH`.
- [ ] Comment authorship is taken from the authenticated user and cannot be set by the request body.
- [ ] (Batch A foundation) The role set is `admin`, `member`, and `agent` in the SQLite bootstrap DDL, the Alembic migration chain (head `0002_agent_role`), and the data-migration validator; unknown roles are rejected. An `agent` token authenticates but is rejected by `require_admin`, and human card permissions are unchanged. Agent card-transition restrictions are **not** part of this batch, and no real agent accounts may be provisioned until they ship.
