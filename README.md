
# Cards API

A REST API for managing task cards, developed with FastAPI and Pydantic.

## Features

- Authenticated access with `admin` and `member` roles
- Create new cards
- List existing cards
- Retrieve a card by ID
- Update card details, status, and assignee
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

Cards use a Router → Service → Repository layout with a temporary
single-process in-memory cache. See
[ADR 0001: Router/Service/Repository refactor](docs/adr/0001-router-service-repository.md)
for layer responsibilities and limitations.

An explicitly invoked, offline-tested SQLite → PostgreSQL data migration
command exists. PostgreSQL has an opt-in psycopg connection path. When
`DATABASE_URL` selects PostgreSQL, startup first runs a read-only preflight
that verifies connectivity, the baseline tables and the `0001_initial`
Alembic revision, and refuses to boot otherwise; SQLite remains the default
and online PostgreSQL Alembic migrations remain disabled.
See
[SQLite to PostgreSQL data migration](docs/sqlite-to-postgres-data-migration.md)
for prerequisites, commands, verification and the remaining blockers.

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

## Authentication and onboarding

The API uses server-side users with two roles, `admin` and `member`, and
opaque bearer tokens.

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
All endpoints except `GET /`, `GET /health`, `POST /auth/login`, and
`POST /auth/logout` require a bearer token; a missing, invalid, or expired
token returns `401`.

### Creating members (operator only)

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
    role="member",
    created_at=datetime.now(timezone.utc).isoformat(),
)
```

`database.create_user(username, password_hash, role, created_at)` accepts only
`admin` or `member` for the role, and usernames are unique. This procedure
needs host and shell access, which is equivalent to administrative access.
There is no self-service password reset; an operator with database access can
replace a stored hash with
`database.update_user_password_hash(user_id, password_hash)`.

Members may create, read, update, move, assign, and comment on any card. Only
admins may delete a card; a member's delete attempt returns `403`.

## Endpoints

All endpoints except `GET /`, `GET /health`, `POST /auth/login`, and
`POST /auth/logout` require `Authorization: Bearer <token>`.

| Method | Endpoint | Description |
|--------|----------|-------------|
| GET | `/` | Running message |
| GET | `/health` | Health check |
| POST | `/auth/login` | Exchange username and password for a bearer token |
| POST | `/auth/logout` | Revoke the current bearer token |
| GET | `/cards` | List cards |
| POST | `/cards` | Create a card (always starts as `spec`) |
| GET | `/cards/{card_id}` | Retrieve a card |
| PATCH | `/cards/{card_id}` | Update card fields, status, or assignee |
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
- 403: Authenticated user lacks the required role (card deletion requires `admin`)
- 404: Card not found
- 409: Illegal status transition
- 413: Upload exceeds the size, page, or extracted-text limit
- 422: Invalid request data
- 429: Login lockout or exhausted AI quota
- 503: Assistant or OCR service unavailable

## Storage

Cards and comments are stored in SQLite in `cards.db`. Writes are persisted
immediately, so data survives backend restarts. Card and comment IDs are
tracked in the `counters` table and are never reused after deletion or restart.

Authentication and quota state use separate tables in the same database
(`users`, `sessions`, `login_attempts`, `ai_usage`). There is no user-facing
user management; see [Authentication and onboarding](#authentication-and-onboarding).

Automated tests use isolated temporary SQLite databases and never modify the
real `cards.db`.

## Project Status

The API includes persistence, bearer-token authentication with `admin` and
`member` roles, status workflow enforcement, comments and assignment, an
automated pytest suite, a read-only board assistant with confirmable proposals,
and PRD preview with selected-draft creation.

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

The Cards API includes automated tests using pytest
and FastAPI TestClient. The suite covers the API layer, authentication and
authorization, persistence, AI quotas, the assistant proposal flow, and PRD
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

### Test Isolation

An automatic pytest fixture points the database at a fresh temporary SQLite
file for each test and reloads the in-memory cache, so tests do not interfere
with each other or with the real `cards.db`.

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
