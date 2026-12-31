
# Cards API

A REST API for managing task cards, developed with FastAPI and Pydantic.

## Features

- Authenticated access with `admin`, `member`, and `agent` roles (agent
  transition rules enforced; see "Creating members and agents")
- Create new cards
- List existing cards
- Retrieve a card by ID
- Update card details, status, and assignee (free-text label or
  identity-linked `assignee_id`)
- Delete cards (admin only)
- Add and list card comments
- Validate incoming requests
- Enforce allowed status transitions
- Return appropriate HTTP error responses
- Configure CORS for the frontend
- Preview a PRD PDF and add selected draft cards
- Ask a read-only AI assistant about the board and confirm proposed changes

## Technologies

- Python 3.12
- FastAPI
- Pydantic v2
- Uvicorn

## Architecture

Cards use a Router → Service → Repository layout. The configured database
is the source of truth for every card, comment, assistant and PRD read and
write; the in-memory cache in `app/state.py` is a write-through
compatibility mirror that no production path reads for a decision (Batch
D1–D5). See
[ADR 0001: Router/Service/Repository refactor](docs/adr/0001-router-service-repository.md)
for layer responsibilities and limitations; parts of it predate the
database-authoritative read change and are marked historical there.

PostgreSQL support is implemented and was verified live by the opt-in
test suites against a disposable rehearsal database, while SQLite remains
the default backend and no production cutover has been performed or
approved. When `DATABASE_URL` selects PostgreSQL, startup first runs a
read-only preflight that verifies connectivity, the baseline tables and
the application's current Alembic revision
(`0007_agent_operation_intent_hardening`), and refuses to boot otherwise.
Online PostgreSQL Alembic migrations remain disabled, so production
PostgreSQL preparation requires explicitly reviewed offline SQL applied
manually with operator approval. An explicitly invoked SQLite → PostgreSQL
data migration command
(`python -m app.data_migration`) is available for operators. See
[SQLite to PostgreSQL data migration](docs/sqlite-to-postgres-data-migration.md)
for prerequisites, commands, verification and the remaining cutover steps.

## Installation

Create a virtual environment:

```bash
python -m venv .venv
```

Activate it on Windows PowerShell:

```powershell
.\.venv\Scripts\Activate.ps1
```

Install dependencies:

```bash
python -m pip install -r requirements.txt
```

## Run the API

```bash
python -m uvicorn app.main:app --reload
```

Open the interactive API documentation:

http://127.0.0.1:8000/docs

### Runtime environment

`APP_ENV` accepts `development`, `test` or `production` and defaults to
`development`. Unknown values stop the app at startup.

Deployments **must** set `APP_ENV=production`, which disables `/docs`,
`/redoc` and `/openapi.json` and adds a restrictive
`Content-Security-Policy` to API responses.

`X-Content-Type-Options`, `X-Frame-Options` and `Referrer-Policy` are set by
the API. HTTPS, HSTS (`Strict-Transport-Security`) and security headers for
the static frontend must be configured at the reverse proxy that terminates
TLS and serves `frontend/`; the app does not send HSTS because it cannot know
whether a request arrived over HTTPS.

### Agent Runner (C1–C8 contracts and persistence; execution not implemented)

The Agent Runner branch implements contracts and persistence under
`app/agent_runner.py` and `app/agent_runs/`, added by migrations
`0004_agent_runs`, `0005_agent_lifecycle_persistence`,
`0006_agent_operation_intent` and `0007_agent_operation_intent_hardening`:
the disabled-by-default Runner boundary and pure request/approval lifecycle,
Agent Run claim/lease/fencing persistence, non-executable Worker
selection/claim, prototype in-process Worker trust and isolation policy
validation, the pure execution lifecycle contract and its persistence, the
operation-intent/reconciliation contract and persistence, and the pure Worker
credential admission gate. Worker credential admission
(`worker.admit_worker_credential`) is a prototype/in-process verification
boundary using an explicitly supplied in-memory `WorkerIdentityAuthority`;
`worker.resolve_worker_principal` remains fail-closed.

`AgentRunner` remains disabled by default: it is disabled when
`AGENT_RUNNER_ENABLED` is unset or blank, explicit `false`/`0`/`no`/`off`
keeps it disabled, invalid values raise `AgentRunnerConfigurationError` (fail
closed), and even `true` cannot execute anything because no executor exists.
Any execution request is refused before side effects and audited as
`agent_runner.execution.denied`.

**Not implemented:** real Worker execution, container isolation/sandbox
enforcement, worktree creation, Git delivery and PR creation are **NOT**
implemented. There is no Agent Runner HTTP endpoint, scheduler, Worker loop,
dispatcher, network access or credential provisioning, and no production trust
anchor or real Worker credentials exist. Do not provision real Worker
credentials. See
[ADR 0002: Agent Runner contract](docs/adr/0002-agent-runner-contract.md) and
[ADR 0012: Worker trust and runtime isolation readiness](docs/adr/0012-worker-trust-runtime-readiness.md)
for the guardrails, prototype boundaries and unresolved product decisions.

## Authentication and onboarding

The API uses server-side users with roles and opaque bearer tokens. Human
roles are `admin` and `member`; an `agent` account role exists for coding
agents and is denied the `spec → ready` approval and the `review → done`
completion (see "Creating members and agents" below).

### Bootstrap admin

The first admin is created at startup from environment variables. Set both
before the first run; startup fails if no users exist and either variable is
missing, and a bootstrap password shorter than 15 characters is rejected.

PowerShell:

```powershell
$env:BOOTSTRAP_ADMIN_USERNAME = "admin"
$env:BOOTSTRAP_ADMIN_PASSWORD = "replace-with-at-least-15-characters"
python -m uvicorn app.main:app --reload
```

Bash:

```bash
export BOOTSTRAP_ADMIN_USERNAME="admin"
export BOOTSTRAP_ADMIN_PASSWORD="replace-with-at-least-15-characters"
python -m uvicorn app.main:app --reload
```

Use a unique, strong password; do not commit it or reuse a development value.
The variables are only read while the `users` table is empty, so later starts
ignore them and never overwrite an existing account.

### Login and logout

`POST /auth/login` accepts `{"username": "...", "password": "..."}` and returns
`access_token`, `token_type`, `username`, and `role`. Send the token on every
protected request as `Authorization: Bearer <token>`.

```bash
curl -X POST http://127.0.0.1:8000/auth/login \
  -H "Content-Type: application/json" \
  -d '{"username": "admin", "password": "replace-with-your-password"}'
```

Only a hash of the token is stored server-side. Tokens expire after 8 hours.
`POST /auth/logout` revokes the token used for the request and returns `204`.
All endpoints except `GET /`, `GET /health`, and `POST /auth/login` require
a bearer token — including `POST /auth/logout`, which needs a valid token
and revokes the one presented; a missing, invalid, or expired token returns
`401`.

### Creating members and agents (operator only)

> **Agent enforcement is partial by design; still do not provision real
> agent accounts.** The 9 December review's core rule — an agent token must
> not approve a spec (`spec → ready`) or move a card to Done
> (`review → done`) — is enforced server-side on `PATCH /cards/{id}`
> (Batch D: the attempt returns `403`, writes nothing, and is audited as
> one `authz.denied` event; the Board Assistant confirmation path uses the
> same route and cannot bypass it). Batch B added identity-linked
> assignment: `assignee_id` references a real `admin`/`member`/`agent`
> account (validated, database-enforced FK) while the legacy free-text
> `assignee` keeps working unchanged. **E1–E4 (frontend) are done:** the UI
> accepts `admin`/`member`/`agent` sessions, resolves the authoritative
> identity from `GET /auth/me`, filters the board with the "My Cards"
> toggle, assigns by numeric account ID or "Assign to me" alongside the
> preserved free-text name field, and hides the Next Stage action on the
> moves Batch D denies agents (`spec → ready`, `review → done`) while
> keeping the working moves. **These UI rules are informational only —
> the server enforces them for every client.** **Remaining limits:** no
> username picker or `GET /users` directory (IDs are typed or taken from
> your own verified session), and whether an agent may act only on cards
> assigned to it is still an open instructor decision — the UI makes no
> such claim. Real agent credentials must therefore stay unissued outside
> isolated tests until the bundle is reviewed and a browser acceptance
> pass is recorded.

Cards accept two mutually exclusive assignment forms: the legacy
`assignee` free-text label and the identity-linked `assignee_id` (an
existing user's numeric ID, human or agent). Setting one clears the other;
sending both non-null in one request returns `422`; `"assignee": null` or
`"assignee_id": null` clears the respective form; an unknown `assignee_id`
returns `422` with `"Assignee does not reference a known user"`. Stored
free-text assignments are never rewritten. `GET /cards?assignee=<user id>`
filters the board to the cards assigned to that account by identity
(the instructor's "My cards" filter: a query parameter, not a separate
list); unknown ids return an empty list. `GET /auth/me` returns the calling
token's `{id, username, role}` so a client can run its own My-Cards filter
without a user-management endpoint. The UI uses `/auth/me` for a
trustworthy identity, the "My Cards" toggle for filtering, and (since E3)
an account-ID field plus "Assign to me" for identity-linked assignment; a
username picker remains blocked on the open `GET /users` decision.

There is no registration endpoint, user-management API, or user-management
screen. Additional members are created out-of-band by an operator with direct
database access. Run this from the repository root with the project virtual
environment active:

```python
from datetime import datetime, timezone

import database
from app.auth import hash_password

database.initialize_database()

database.create_user(
    username="replace-with-username",
    password_hash=hash_password("replace-with-a-strong-password"),
    role="member",  # "admin", "member", or "agent" (agent: see the warning above)
    created_at=datetime.now(timezone.utc).isoformat(),
)
```

`database.create_user(username, password_hash, role, created_at)` accepts
`admin`, `member`, or `agent` for the role, and usernames are unique. This
procedure needs host and shell access, which is equivalent to administrative
access. There is no self-service password reset; an operator with database
access can replace a stored hash with
`database.update_user_password_hash(user_id, password_hash)`.

Members may create, read, update, move, assign, and comment on any card. Only
admins may delete a card; a member's or an agent's delete attempt returns
`403`. Agents are not granted admin rights. An `agent` may move a card
`ready → in_progress` and `in_progress → review` (the doing-work steps) but
receives `403` and changes nothing when it attempts `spec → ready` or
`review → done`. No approval restriction is imposed on human roles: whether
the person who moved a card may also approve it is an open instructor
decision.

New SQLite databases bootstrap the three-role constraint, the
`cards.assignee_id` column and the Agent Runner tables automatically.
Existing databases keep their old schema (the bootstrap uses `CREATE TABLE IF
NOT EXISTS`), so an operator must bring them to the current head
`0007_agent_operation_intent_hardening` before running this build: agent rows
need `0002_agent_role`, card reads require `0003_assignee_identity`, and the
Agent Runner claim, lifecycle and operation-intent tables come from
`0004_agent_runs` through `0007_agent_operation_intent_hardening`. There is no
automatic startup migration; see
[SQLite to PostgreSQL data migration](docs/sqlite-to-postgres-data-migration.md)
for the reviewed Alembic workflow.

## Endpoints

All endpoints except `GET /`, `GET /health`, and `POST /auth/login` require
`Authorization: Bearer <token>`; `POST /auth/logout` also requires a valid
bearer token.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | Running message |
| GET | `/health` | Health check |
| POST | `/auth/login` | Exchange username and password for a bearer token |
| GET | `/auth/me` | Return the caller's `{id, username, role}` from the bearer session |
| POST | `/auth/logout` | Revoke the current bearer token |
| GET | `/cards` | List cards; optional `?assignee=<user id>` filters by identity-linked assignment (My Cards) |
| POST | `/cards` | Create a card (always starts as `spec`) |
| GET | `/cards/{card_id}` | Retrieve a card |
| PATCH | `/cards/{card_id}` | Update card fields, status, or assignment (`assignee` text or `assignee_id`; mutually exclusive) |
| DELETE | `/cards/{card_id}` | Delete a card and its comments (admin only) |
| POST | `/cards/{card_id}/comments` | Add a comment |
| GET | `/cards/{card_id}/comments` | List a card's comments |
| POST | `/prd/preview` | Upload a PDF and return draft cards without saving them |
| POST | `/assistant/chat` | Ask the read-only board assistant; may return an unsaved proposal |

## HTTP Status Codes

- 200: Successful request
- 201: Resource created
- 204: Deleted or logged out; no content
- 400: Uploaded file is not a PDF or is not a valid PDF
- 401: Missing, invalid, or expired bearer token
- 403: Authenticated user lacks the required role (card deletion requires
  `admin`; an `agent` attempting `spec → ready` or `review → done` is denied)
- 404: Card not found
- 409: Illegal status transition
- 413: Upload exceeds the size, page, or extracted-text limit
- 422: Invalid request data
- 429: Login lockout or exhausted AI quota
- 503: Assistant or OCR service unavailable

## Storage

Cards and comments are stored in the configured database: SQLite in
`cards.db` by default, or PostgreSQL when `DATABASE_URL` explicitly selects
it. Writes are persisted immediately, so data survives backend restarts.
Card and comment IDs are tracked in the `counters` table and are never
reused after deletion or restart.

### Database backend selection

`DATABASE_URL` selects the backend and is read from the environment (an
`.env` file is loaded when present; real environment variables win):

- unset or blank: SQLite at `cards.db` next to the application;
- `sqlite:///relative/path.db` or `sqlite:////absolute/path.db`: SQLite at
  another file (in-memory SQLite is refused);
- `postgres://`, `postgresql://` or `postgresql+psycopg://…`: PostgreSQL via
  the pinned `psycopg` driver (connection attempts are bounded to 10 s).

Invalid or unsupported URLs fail at startup instead of silently falling
back to SQLite, and the URL is never echoed in error messages. PostgreSQL
schema creation is never automatic: it stays an explicit Alembic operation
(offline SQL in this build), and a non-baseline database fails the startup
preflight. Under `pytest`, PostgreSQL is refused unless
`DATABASE_ALLOW_POSTGRES_IN_TESTS=1` is set explicitly.

Authentication and quota state use separate tables in the same database
(`users`, `sessions`, `login_attempts`, `ai_usage`). There is no user-facing
user management; see [Authentication and onboarding](#authentication-and-onboarding).

Automated tests use isolated temporary SQLite databases and never modify the
real `cards.db`.

## Project Status

The API includes persistence, bearer-token authentication with `admin`,
`member`, and `agent` roles (agent transition rules enforced server-side),
status workflow enforcement, comments and assignment (free-text or
identity-linked `assignee_id`), role-aware frontend identity, My Cards and
assignment controls (E1–E4, pending a browser acceptance pass), an automated
pytest suite plus Node.js frontend logic tests, a read-only board assistant
with confirmable proposals, PRD preview with selected-draft creation, and
database-authoritative card, comment, assistant and PRD reads and writes
(Batch D1–D5, verified across
independent connections, threads, and — via opt-in suites — a live PostgreSQL
rehearsal database). PostgreSQL support is implemented and rehearsal-tested
but not activated: SQLite remains the default and production backend, and
no production cutover has been approved or performed. The Agent Runner branch
also contains C1–C8 contract/persistence modules (migrations `0004_agent_runs`
through `0007_agent_operation_intent_hardening`) but no execution runtime;
`AgentRunner` remains disabled by default (see "Agent Runner" above).

## API Usage Examples

All card, comment, PRD, and assistant requests require a bearer token; see
[Authentication and onboarding](#authentication-and-onboarding).

### Create a Card

Send a POST request to `/cards` with the following JSON body:

```json
{
  "title": "Implement API tests",
  "description": "Write automated tests using pytest"
}
```

A successful request returns HTTP 201 with a generated card ID and the initial status `spec`.

### Retrieve Cards

Use `GET /cards` to retrieve all existing cards.

Use `GET /cards/{card_id}` to retrieve a specific card.

### Update a Card

Send a PATCH request to `/cards/{card_id}`:

```json
{
  "status": "ready"
}
```

Status changes must follow the allowed workflow. Invalid transitions return HTTP 409 Conflict.

### Delete a Card

Send a DELETE request to `/cards/{card_id}`.

A successful deletion returns HTTP 204 No Content.

### Interactive Documentation

All endpoints can be explored and tested using Swagger UI in development:

http://127.0.0.1:8000/docs

`APP_ENV=production` disables `/docs`, `/redoc`, and `/openapi.json`.


## Automated Testing

The Cards API includes automated Python tests using pytest and FastAPI
TestClient, plus a Node.js test suite for the pure frontend logic helpers in
`frontend/ui-logic.js`. The Python suite covers the API layer, authentication
and authorization, persistence, AI quotas, the assistant proposal flow, and PRD
preview.

### Test Coverage

Coverage is measured with `coverage.py` over the `app` package. The suite grows
over time, so run it locally for the current count and coverage percentage
rather than relying on a fixed number here.

### Tested Features

- Root and health check endpoints
- Card creation, listing, retrieval, update, and deletion
- Authentication, roles, token expiry, and logout
- Comments, assignment, and comment authorship
- Handling nonexistent cards (404)
- Rejecting illegal status transitions (409)
- Validating invalid input (422)
- Complete card status workflow
- Persistence across restarts and non-reused IDs
- Assistant proposals without automatic writes
- PRD preview without board writes and upload limits
- Frontend session/identity, My Cards, assignment, and agent status helpers
  (Node.js)

### Running Tests

Install project dependencies:

```bash
python -m pip install -r requirements.txt
```

Run all automated tests:

```bash
python -m pytest tests -v
```

Run tests with coverage:

```bash
python -m coverage run --source=app -m pytest tests -v
python -m coverage report -m
```

Run the frontend logic tests with Node.js (CI uses Node.js 24; no npm install is
required):

```bash
node --test scripts/frontend-logic.test.mjs
```

### Test Isolation

An automatic pytest fixture points the database at a fresh temporary SQLite
file for each test and reloads the in-memory cache, so tests do not interfere
with each other or with the real `cards.db`. Ordinary runs never open a
PostgreSQL connection: the PostgreSQL integration modules under `tests/`
(`tests/test_postgres_live*.py`) stay inert unless
`DATABASE_ALLOW_POSTGRES_IN_TESTS=1` is set and `CARDS_POSTGRES_TEST_URL`
names the disposable `cards_api_test` database; a guard in `database.py`
refuses any other PostgreSQL target under pytest.

### Manual Checks

`pytest` collects only `tests/`. The helper programs under
`scripts/` are manual operator checks, not automated tests: they
call the Groq API, run local Tesseract OCR, load the embedding
model or write extracted-text files, so they are excluded from
collection by `testpaths` and `norecursedirs` in `pytest.ini`.
Each one is inert on import and only runs when executed directly
from the repository root:

| Script | What it checks | Needs |
|---|---|---|
| `scripts/check_groq.py` | Groq chat completion validates a `Breakdown` | `GROQ_API_KEY` |
| `scripts/check_instructor.py` | instructor-based structured card extraction | `GROQ_API_KEY` |
| `scripts/check_llm.py` | model fallback after a dead primary model | `GROQ_API_KEY` |
| `scripts/check_ocr.py` | PyMuPDF page rendering plus Tesseract OCR | Tesseract, `sample_prds/sample.pdf` |
| `scripts/check_importer.py` | plain-text PDF section extraction | `sample_prds/sample_english.pdf` |
| `scripts/check_similarity.py` | embedding similarity ranking for titles | sentence-transformer model |
| `scripts/check_persian_pdf_to_cards.py` | end-to-end Persian PDF → draft cards | `GROQ_API_KEY`, Tesseract, `sample_prds/sample.pdf` |

Example:

```bash
python scripts/check_importer.py
```
