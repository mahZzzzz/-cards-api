# ADR 0001: Router / Service / Repository refactor

- **Status:** Accepted, partially implemented (see the Update below; the
  PostgreSQL/Alembic phase text is the original plan, kept as a historical
  record)
- **Date:** 2026-12-10
- **Scope:** Cards API (FastAPI + SQLite)
- **Implementation steps completed:** shared state extraction, Cards
  repository, Cards service, Cards router. PostgreSQL/Alembic work is
  planned only.

## Update (2026-12-15, feature/postgresql-alembic)

Parts of the text below describe the state at authoring time and have since
been superseded. They are kept unchanged as the planning record; this Update
states today's reality:

- **Source-of-truth reversal (Batch D1–D5).** The sections below that say
  reads are served from `app/state.py` and that the cache keeps the
  single-worker constraint are historical. All card, comment, assistant and
  PRD reads and writes now go through the database (`app/cards/service.py`,
  `app/cards/repository.py`, `app/main.py`); `app/state.py` is a
  write-through compatibility mirror that no production decision path reads.
  Future-cleanup item 3 (the cache/read-path decision) is therefore decided
  in favour of database-backed reads; only the physical removal of the
  mirror and aliases remains open.
- **PostgreSQL/Alembic Phases 1–3 below were implemented** on this branch:
  validated `DATABASE_URL` with SQLite default and fail-fast, the dialect
  seam (`app/sql.py`), the connection adapter (`app/postgres_adapter.py`),
  the Alembic baseline `0001_initial`, the read-only startup preflight, and
  the `python -m app.data_migration` command. `sqlalchemy`, `alembic` and
  `psycopg[binary]` are now pinned in `requirements.txt`, so the line above
  about nothing being installed is historical.
- **Live verification:** the runtime path was verified against a disposable
  `cards_api_test` rehearsal database by the opt-in
  `tests/test_postgres_live*` suites (24 tests, skipped in ordinary runs and
  CI). Rehearsal results are not production-cutover evidence.
- **Phase 4 correction:** its instruction to “Run `alembic upgrade head`
  before starting the API” is not executable as written: online PostgreSQL
  Alembic migrations are intentionally disabled in `migrations/env.py`.
  Today the schema is prepared by generating offline SQL
  (`alembic -x db_url=postgresql+psycopg://user@host/database upgrade head
  --sql`), reviewing it, and applying it with `psql` — see
  `docs/sqlite-to-postgres-data-migration.md`.
- **Phases 4–6 (cutover, rollback, CI PostgreSQL job) are not approved or
  performed.** SQLite remains the default and production database.

## Context

The application started as a layered monolith in which `app/main.py` held the
app factory, middleware, every route, the Cards workflow rules, the in-memory
cache mutation, and calls into a single `database.py` module that mixed
connection handling, schema creation, feature SQL, authentication storage and
rate-limit storage.

That layout had three practical problems:

1. A small change to card rules required editing the same file as route
   declarations, PRD preview, the assistant and authentication wiring.
2. Persistence details (SQL, counters, transaction boundaries) were called
   directly from route bodies, so business rules could not be exercised
   without HTTP plumbing.
3. Tests reached into module-level state and SQL helpers, making any move
   risky without an explicit compatibility step.

The refactor had to preserve every route, schema, authorization rule and
response detail while SQLite remained the production database, and had to be
deliverable one feature at a time.

## Decision

Adopt a **vertical, per-feature** Router → Service → Repository structure,
introduced incrementally, with no dependency-injection container, no generic
base classes and no new runtime dependencies.

- **Router** — HTTP transport: paths, methods, response models, status codes,
  authentication/authorization dependencies, audit events, and mapping of
  domain errors to HTTP errors.
- **Service** — business rules and orchestration: validation beyond Pydantic,
  workflow transitions, ordering of persistence versus cache mutation.
- **Repository** — feature SQL and counter updates against SQLite.
- **State** — an explicitly temporary, single-process in-memory read cache.

Cards was chosen first because it is the core feature and because comment,
PRD and assistant behaviour depends on its state; extracting it first gives
the later slices a stable boundary to build on.

## Implemented architecture

```
app/main.py
  ├── app factory, env validation, middleware, CORS, lifespan
  ├── module-level app + include_router(auth_router, cards_router)
  ├── /cards/{card_id}/comments routes (Comments, not yet extracted)
  ├── /prd/preview and /assistant/chat routes
  ├── AI quota enforcement helper
  └── compatibility aliases over app.state

app/cards/router.py      → app/cards/service.py → app/cards/repository.py → database.py
                                 │
                                 └→ app/state.py (cache + counters)

app/auth.py              → database.py
app/state.py             → database.py, app/models.py
app/cards/repository.py  → database.py
database.py              → sqlite3 only (no app imports at module load)
```

Dependency direction is strictly downward:

- `app/cards/router.py` imports `app.auth`, `app.models`,
  `app.security_logging` and `app.cards.service`. It does **not** import
  `app.main`.
- `app/cards/service.py` imports `app.state`, `app.cards.repository` and
  `app.models`. It does **not** import FastAPI, `HTTPException`, routers or
  `app.main`.
- `app/cards/repository.py` imports `database` only. Every function calls
  `database.get_connection()` at call time, so `database.DB_PATH`
  monkeypatching in tests keeps working.
- `database.py` owns the connection factory and schema. It never imports
  `app.cards.*` at module load; the compatibility wrappers import the
  repository lazily inside the function body.
- `app/state.py` is a side store, not a layer. Only the service mutates the
  Cards portion of it; the remaining comment routes in `main.py` still mutate
  the comment portion.

### Layer responsibilities

| Path | Responsibility | Notable constraints |
|---|---|---|
| `app/cards/router.py` | Five `/cards` endpoints; auth dependencies; audit events; domain-error mapping | Must not import `app.main`; must not contain business rules |
| `app/cards/service.py` | Create/list/get/update/delete rules; status transitions; same-status no-op; null-field checks; persist-before-cache ordering | No HTTP imports; raises `CardNotFound`, `IllegalTransition`, `NullFieldError` |
| `app/cards/repository.py` | Card/comment INSERT, UPSERT, SELECT, cascade DELETE; counter bump/read | Uses `database.get_connection()`, `database.bump_counter()`, `database.CARD_COUNTER` / `COMMENT_COUNTER` |
| `app/state.py` | In-memory `cards`, `comments`, `next_card_id`, `next_comment_id`; `reload()` hydration from SQLite | Single process only; authoritative counters; `_CardsDict.clear()` also clears comments and resets the comment counter |
| `database.py` | `DB_PATH`, `get_connection()`, schema initialisation, counter seeding, users/sessions/login attempts/AI quotas, compatibility wrappers | One connection per operation; SQLite-specific SQL; no ORM |
| `app/main.py` | App factory, middleware, lifespan, remaining feature routes, include-router wiring, compatibility aliases | Feature routers are included on the module-level `app`, not inside `create_app()` |
| `app/auth.py` | Password hashing, bearer tokens, login/logout, role dependency, bootstrap admin | Pre-existing `APIRouter`; no service/repository split |
| `app/models.py` | Pydantic request/response contracts, `CardStatus`, `ALLOWED_TRANSITIONS`, text validation | Shared by routers and services |
| `app/security_logging.py` | Structured, bounded audit events | Route/method captured from the request scope |

### HTTP contract preservation

The Cards extraction kept:

- paths and methods: `POST/GET /cards`, `GET/DELETE/PATCH /cards/{card_id}`;
- `response_model` and `status_code` values (201, 200, 204);
- custom `responses` metadata (404, 409, 422 descriptions);
- dependencies: `get_current_user` on all five, `require_admin` on DELETE;
- exact detail strings: `Card not found`, `Illegal card status transition`,
  `Status cannot be null`, `Title cannot be null`, `Description cannot be null`;
- audit events `card.deleted` and `card.delete.not_found` with `card_id`;
- OpenAPI metadata, including operation IDs (`create_card_cards_post`, ...),
  verified by `tests/test_cards_router.py`.

### In-memory state and ID continuity

SQLite is the source of truth, but reads are served from `app/state.py`.
Startup (`initialize_storage()` in `app/main.py`) creates the schema,
bootstraps the first admin and calls `state.reload()`, which hydrates cards
and comments and loads the persisted counters.

Card and comment IDs are assigned monotonically and are never reused.
`repository.create_card()` / `create_comment()` insert the row and raise the
`counters` value in the same transaction; the service increments the matching
`app.state` counter only after the write succeeds. Deleting never rewinds
either counter.

The cache is explicitly **temporary** and assumes a single API process. It
exists because the current routes and the assistant read the board from
memory and because the previous implementation behaved that way; removing it
is a separate, later change.

### Compatibility layer

`app/main.py` still exposes:

- `cards` and `comments` bound to the same objects as `app.state`;
- `card_comments`, `comment_store`, `comments_store` aliases;
- `next_card_id` / `next_comment_id` mirrors;
- `reload_storage_from_db()`, which delegates to `state.reload()` and
  refreshes the mirrors.

These exist for existing callers and tests (`tests/conftest.py`,
`test_cards.py`, `test_persistence.py`, `test_comments_assignment.py`,
`test_blank_text_validation.py`). The mirrors are not a second source of
truth: `app.state` owns the counters, the mirrors are refreshed on reload and
by the comment route still defined in `main.py`.

`database.py` keeps backward-compatible wrappers (`create_card`,
`save_card`, `load_cards`, `create_comment`, `load_comments`, `delete_card`,
`get_next_ids`) that delegate lazily to `app.cards.repository`. The public
`bump_counter` / `get_counter` aliases let the repository use counter helpers
without importing private names.

### Why the other features are not refactored yet

- **Comments** — the comment routes still live in `main.py`, although their
  SQL already sits in the repository. Extracting them immediately would add a
  second slice while the Cards boundary was still settling, and card deletion
  cascades into cached comments, so the two features need a coordinated
  router/service split.
- **Auth** — it is already isolated in `app/auth.py` behind its own
  `APIRouter` and security-sensitive dependencies. Moving it would add risk
  without improving the Cards design.
- **PRD and Assistant** — both are AI features with external process
  boundaries, threadpool work, quota enforcement and their own service
  modules (`prd_service.py`, `assistant_service.py`). They read the Cards
  cache and are best extracted after the cache/read-path decision, not before.
- **Quotas and rate limiting** — still in `database.py` and `main.py`
  (`_enforce_ai_quota`), because they are cross-cutting and not part of the
  Cards slice.

## Trade-offs and limitations

- The in-memory cache duplicates database rows and limits the API to one
  process. Multiple workers would diverge; a write that succeeds in SQLite
  but crashes before the cache update would leave that process stale until
  restart.
- Counters exist in both the `counters` table and `app.state`. This is
  deliberate for ID continuity, but it is a transitional duplication.
- `database.py` still mixes the connection factory, schema creation,
  authentication storage and quota storage. Only feature SQL was moved.
- The repository is a set of functions, not classes or an abstract interface;
  swapping to PostgreSQL will touch each function rather than one adapter.
- The compatibility wrappers and aliases add indirection. They are kept only
  while existing callers and tests depend on them.
- SQLite-specific constructs remain: `PRAGMA foreign_keys`, `BEGIN IMMEDIATE`,
  `rowid` pruning, TEXT timestamps, and a `counters` table.
- The service layer raises domain exceptions; the router owns the mapping.
  This keeps HTTP out of the service but means new endpoints must translate
  the same exceptions.

## Future cleanup (planned)

1. Extract Comments into `app/comments/{router,service,repository}.py`; move
   comment SQL out of `app/cards/repository.py`, move comment counter updates
   out of `main.py`, and keep the card-delete cascade explicit across the two
   repositories or in a small coordinating service.
2. Extract PRD and Assistant routes into their own feature slices; keep quota
   enforcement as a shared dependency or small service.
3. Decide the cache's fate: either remove it and read through the repository,
   or formalise a store object with an injectable data source for tests.
4. Delete the `database.py` compatibility wrappers and the `main.py` aliases,
   updating the three reset-fixture call sites, then remove the counter
   mirrors.
5. Only then start the PostgreSQL/Alembic migration below.

## PostgreSQL and Alembic migration strategy (planned at authoring time — see the Update above for what has since been implemented)

No PostgreSQL server, SQLAlchemy, Alembic or new dependency is installed by
this ADR. The strategy below is the agreed direction for a later change.

### Phase 1 — Preparation without behaviour change

- Add `sqlalchemy`, `alembic` and a PostgreSQL driver at that time.
- Introduce a `DATABASE_URL` setting with SQLite as the default for local and
  test runs. Keep `database.py` as the only connection factory until the
  engine is injectable.
- Add an Alembic baseline revision that reproduces the current schema exactly
  (`cards`, `comments`, `counters`, `users`, `sessions`, `login_attempts`,
  `ai_usage`, indexes and role check). Use batch rendering while SQLite
  remains a supported test dialect.
- Treat `database.initialize_database()` as legacy bootstrap only; migrations
  become the schema authority.

### Phase 2 — Dialect parity in the repositories

Port the SQLite-specific pieces deliberately:

- `PRAGMA foreign_keys` → PostgreSQL enforces foreign keys; no per-connection
  pragma.
- `BEGIN IMMEDIATE` in `consume_ai_quotas` → `SELECT ... FOR UPDATE` or an
  advisory lock inside a normal transaction.
- `rowid`-based pruning in the quota and login-attempt cleanup → delete by
  primary key or a CTE with `LIMIT`.
- `ON CONFLICT ... DO UPDATE` is already PostgreSQL-compatible.
- TEXT ISO timestamps (`sessions.expires_at`, `login_attempts.*`,
  `users.created_at`) → `timestamptz`, with parsing updated where values are
  compared or returned.
- `counters` → identity columns or sequences; `next_card_id` /
  `next_comment_id` become sequence values.
- Card status and comment foreign keys keep their current constraints.

### Phase 3 — Data migration with preservation guarantees

- Take a verified backup of `cards.db` before any write.
- Run a one-off, idempotent migration script that preserves primary keys and
  inserts in dependency order: `users` → `sessions` → `cards` → `comments` →
  `login_attempts` → `ai_usage`.
- Copy the `counters` values into the new sequences / identity start points
  so card and comment IDs continue exactly where SQLite stopped, and deleted
  IDs stay unused.
- Verify row counts per table, foreign-key orphans (must be zero), counter
  continuity for the next insert, and a sample of card/comment content before
  switching traffic.
- Keep the SQLite file read-only after cutover as the rollback source.

### Phase 4 — Transactions and cutover

- Run the migration inside a transaction per table group, with the whole
  dataset in one transaction where volume permits.
- Put the API in maintenance/read-only mode during the final copy (or accept
  a short write freeze); do not dual-write in the first version.
- Deploy the previous application version first with the new `DATABASE_URL`
  support but no schema changes, then cut over.
- Run `alembic upgrade head` before starting the API; startup fails if the
  schema revision does not match.

### Phase 5 — Rollback

- Schema rollback uses Alembic `downgrade` for structural changes only.
- Data rollback restores the pre-migration SQLite snapshot and redeploys the
  previous app version; there is no automatic reverse data migration in v1.
- Document that any writes made after cutover are lost on rollback, and define
  a forward-fix path for production data.
- Keep migration scripts and the Alembic revision history in version control.

### Phase 6 — Test isolation

- Unit/API tests keep running on SQLite through a temporary `DB_PATH` (today's
  `tests/conftest.py` pattern) until the engine is injected.
- Add a CI job with a PostgreSQL service container that runs
  `alembic upgrade head` and the repository/integration tests against it.
- On PostgreSQL, isolate each test with a transaction rollback or truncation of
  the application tables, and keep the same fixtures for both dialects.
- Add cross-dialect contract tests for counter continuity, cascade delete,
  quota consumption, and login lockouts before declaring the migration done.

## Consequences

- Cards now has clear, testable boundaries and the HTTP contract is pinned by
  OpenAPI tests.
- The rest of the application still uses the legacy monolith layout, so the
  codebase is intentionally in a mixed state; the remaining slices are
  incremental follow-ups, not a rewrite.
- SQLite remains the production database and no ORM is in use until the
  migration phases above are explicitly scheduled.
