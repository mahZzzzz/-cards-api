# AGENTS.md

Project: university Cards Board application — FastAPI backend (SQLite by default; optional PostgreSQL via `DATABASE_URL`) and a vanilla JavaScript frontend.

## Current stack

- Backend: Python 3.12, FastAPI, Pydantic v2, Uvicorn.
- Persistence: SQLite at `cards.db` by default; opt-in PostgreSQL via `DATABASE_URL` with pinned `psycopg`, SQLAlchemy and Alembic (SQL execution seam in `app/sql.py`; no runtime ORM). SQLite remains the default backend and no production cutover has been performed.
- Frontend: static vanilla JS in `frontend/` (`app.js`, `ui-logic.js`, `index.html`, `style.css`); pure helpers in `frontend/ui-logic.js` are tested with the Node.js built-in test runner at `scripts/frontend-logic.test.mjs` (no npm dependencies or bundler).
- AI/PDF: Groq/OpenAI via `instructor`/SDK clients, `sentence-transformers`, PyMuPDF and Tesseract OCR.

## Architecture

- Cards use a Router → Service → Repository slice (`app/cards/router.py`, `service.py`, `repository.py`). The configured database is authoritative for card, comment, assistant and PRD reads/writes; `app/state.py` is a write-through compatibility mirror and is not read for production decisions.
- `app/main.py` holds the app factory, middleware/CORS/security headers, `/prd/preview`, `/assistant/chat` and comment routes; `app/auth.py` handles password hashing, sessions, login/logout, role dependencies and bootstrap admin; `app/models.py` holds Pydantic contracts, validation and status transitions; `app/security_logging.py` emits structured audit events on the `cards.security` logger.
- Roles are `admin`, `member`, and `agent`. An `agent` token is denied `spec → ready` and `review → done` with `403` and no write; other surfaces remain member-level and agent ownership/assignment scoping is an open instructor decision. Frontend identity integration E1–E4 is delivered (role-aware sessions, My Cards toggle, identity assignment controls, agent-aware Next Stage visibility), pending a browser acceptance pass. There is no `/users` endpoint or username picker. Do not provision real agent accounts or credentials outside isolated tests.
- Alembic head is `0007_agent_operation_intent_hardening`. The complete chain is `0001_initial` → `0002_agent_role` → `0003_assignee_identity` → `0004_agent_runs` → `0005_agent_lifecycle_persistence` → `0006_agent_operation_intent` → `0007_agent_operation_intent_hardening`. SQLite uses online migrations; PostgreSQL uses explicitly reviewed offline SQL only (online PG migrations are disabled and `migrations/env.py` refuses the real `cards.db`). Startup never auto-migrates: SQLite bootstraps its DDL; PostgreSQL runs a read-only preflight requiring the baseline tables and exact head revision.
- Agent Runner C1–C8 implemented contracts and persistence live in `app/agent_runner.py` and `app/agent_runs/` (migrations `0004_agent_runs` through `0007_agent_operation_intent_hardening`): disabled-by-default Runner boundary and approval model, claim/lease/fencing persistence, non-executable Worker selection/claim, prototype in-process Worker trust and isolation policy validation, execution lifecycle contract/persistence, operation-intent/reconciliation contract/persistence, and prototype in-process Worker credential admission. `AgentRunner` remains disabled by default and refuses every execution request (even when `AGENT_RUNNER_ENABLED=true`, because no executor exists). Worker credential admission is a prototype/in-process verification boundary; no real Worker credentials or production trust anchor exist. Real Worker execution, container isolation, worktree creation, Git delivery and PR creation are NOT implemented; there is no Agent Runner HTTP route, scheduler, loop or dispatcher. Do not provision real Worker credentials.
- Preserve existing API behavior, response/error contracts, security headers, audit events, and the legacy free-text `assignee` alongside identity-linked `assignee_id`.

## Rules

- Follow the instructor's requirements; do not invent features.
- Work on one approved task at a time.
- Ask for approval before modifying existing code.
- Never commit, push, pull, merge, or switch branches without approval.
- Never delete or reset real application data.
- Never expose API keys or secrets.
- Keep changes minimal and preserve existing API behavior.
- Use isolated test databases and run the relevant tests.
- Explain changed files and test results concisely.
- Prefer focused file reads to reduce token usage.

## Tests and validation

- Python suite (isolated temporary SQLite database per test; never touches real `cards.db`):
  `python -m pytest tests -v`
- Coverage:
  `python -m coverage run --source=app -m pytest tests -v` then `python -m coverage report -m`
- Frontend pure-logic tests (Node.js 24 in CI):
  `node --test scripts/frontend-logic.test.mjs`
- Opt-in live PostgreSQL tests (`tests/test_postgres_live*.py`, 24 tests) run only when `DATABASE_ALLOW_POSTGRES_IN_TESTS=1` and `CARDS_POSTGRES_TEST_URL` points at the disposable `cards_api_test` database; ordinary runs and CI skip them.
- Manual operator scripts under `scripts/` are excluded from pytest by `pytest.ini`; several call live APIs, load models or run OCR, so do not run them without the required keys/tools and approval.

## Database and safety rules

- Never delete, reset, overwrite or point tests/migrations at the real `cards.db` or real application data; use isolated temporary databases.
- Never commit, print or expose `.env`, API keys, bearer tokens, password hashes, bootstrap credentials or other secrets. Real `.env` files are gitignored; use `.env.example` only as a template.
- Do not add automatic startup migrations for old SQLite databases. PostgreSQL schemas must be prepared by an explicitly reviewed offline SQL/Alembic workflow (with operator approval) to the current head (`0007_agent_operation_intent_hardening`); `python -m app.data_migration` is explicit operator tooling that refuses the real `cards.db` and requires an empty target at head.
- Keep schema/migration changes minimal and reviewed; do not modify an existing revision, and do not run migrations or deploy without approval.
