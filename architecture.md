# Architecture & Security Review — Cards Board

Project: FastAPI + SQLite (default backend; opt-in PostgreSQL via
`DATABASE_URL`) Cards Board with Board Assistant, PRD preview, and a
vanilla-JS frontend.

**Document status:** revised against the current tree after milestones M-1
through M-12, the instructor findings N-1 through N-4, the N-7 documentation
alignment, the PostgreSQL/Alembic preparation and Batch D1–D5 work on
`feature/postgresql-alembic`, the M-13 Build A catch-all exception handler,
and the Agent Runner C1–C8 contract/persistence work on
`feature/agent-runner` (Alembic head `0007_agent_operation_intent_hardening`).
Cards now follows the Router → Service →
Repository structure recorded in
`docs/adr/0001-router-service-repository.md`; Comments, PRD and Assistant are
only partly extracted. PostgreSQL preparation is implemented as described in
§4 and §16; the runtime path and Batch D behaviour were verified live by the
opt-in `tests/test_postgres_live*` suites against a disposable rehearsal
database, but online PostgreSQL Alembic migrations remain disabled, no
production data migration has been performed, and production cutover is
**not** approved or complete. Production PostgreSQL preparation requires
explicitly reviewed offline SQL and operator approval. The Agent Runner has
implemented contracts and additive persistence (migrations `0004_agent_runs`
through `0007_agent_operation_intent_hardening`) but no execution runtime:
`AgentRunner` remains disabled by default and real Worker execution,
container isolation, worktree creation, Git delivery and PR creation are
**not** implemented (§22). The six product policies
reviewed in N-7 are recorded as confirmed in `spec.md` and in §7 and §14
below. Everything labelled *Implemented* below exists in the code cited.
Anything labelled *Proposed* or *planned* is a recommendation and is **not**
implemented. `spec.md` remains the behaviour contract; the N-7 alignment
changed its decision record, not its behavioural rules.

**Basis:** `app/main.py`, `app/cards/router.py`, `app/cards/service.py`,
`app/cards/repository.py`, `app/state.py`, `app/sql.py`,
`app/postgres_adapter.py`, `app/data_migration/`, `app/auth.py`,
`app/security_logging.py`, `app/models.py`, `database.py`, `migrations/`,
`alembic.ini`, `app/agent_runner.py`, `app/agent_runs/`, `importer.py`,
`prd_service.py`, `assistant_service.py`, `llm.py`, `embeddings.py`,
`schemas.py`, `frontend/app.js`, `frontend/index.html`, `scripts/`,
`requirements.txt`, `pytest.ini`, `tests/`, `.github/workflows/tests.yml`,
`docs/adr/0001-router-service-repository.md`, `docs/adr/0002-*` through
`docs/adr/0012-*`, `docs/sqlite-to-postgres-data-migration.md`, `README.md`,
`.gitignore`.

**Legends.** Status: *Implemented* (control present in code and exercised by a
named test), *Partial* (control present with a known limitation), *Open* (no
control). Evidence: *Confirmed* (read in the cited file during this review).
References are given by function or symbol name, because line numbers drift with
every fix; a green test suite is never by itself evidence of complete coverage.

---

## 1. Executive summary

The system is a layered monolith with one extracted vertical slice. Cards uses
the Router → Service → Repository structure from ADR 0001
(`app/cards/router.py`, `service.py`, `repository.py`); authentication,
comments, PRD preview and the assistant keep the earlier function-style layout.
Pydantic request/response models define contracts. The configured database —
SQLite by default, PostgreSQL when `DATABASE_URL` selects it — is the source
of truth for every card, comment, assistant and PRD read and write;
`app/state.py` is kept only as a per-process write-through compatibility
mirror that no production path reads for a decision (Batch D1–D5).
Authentication, role-based authorization, scrypt password hashing, opaque
bearer-token sessions, login lockouts, per-user AI quotas, structured security
audit events, security headers, environment separation and CI dependency
auditing are all implemented.

The material residual risks are: authorization is role-only with no per-card
ownership (confirmed by N-7 decision 1); transport is plain HTTP and SQLite is
unencrypted on the local disk; the compatibility cache mirror is still
per-process (freshness only, not correctness); audit events are emitted but
not shipped, retained or alerted on; and PostgreSQL runtime support, while
implemented and verified live against a disposable rehearsal database by the
opt-in suites, has no production migration or cutover — cutover is neither
approved nor performed.

---

## 2. Architecture style and module boundaries

| Module | Responsibility | Key references |
|---|---|---|
| `app/main.py` | App factory, environment selection, middleware, CORS, lifespan, auth/Cards router wiring, remaining comment/PRD/assistant routes, AI quota helper, compatibility aliases | `create_app`, `lifespan`, `initialize_storage`, `reload_storage_from_db`, `_enforce_ai_quota`, `SECURITY_HEADERS` |
| `app/cards/router.py` | Five `/cards` HTTP endpoints; auth dependencies; audit events; domain-error mapping | `router`, `create_card`, `read_card`, `update_card`, `delete_card` |
| `app/cards/service.py` | Card create/list/get/update/delete rules, status transitions, null-field checks, persist-before-cache ordering | `create_card`, `update_card`, `delete_card`, `CardNotFound`, `IllegalTransition`, `NullFieldError` |
| `app/cards/repository.py` | Card/comment SQL, atomic counter allocation, cascade delete | `create_card`, `save_card`, `delete_card`, `database.allocate_counter` |
| `app/state.py` | Per-process write-through compatibility mirror of `cards`/`comments` plus ID mirrors; not read for any production decision (Batch D1–D5); hydration via `reload()` | `cards`, `comments`, `next_card_id`, `next_comment_id`, `reload` |
| `app/sql.py` | Dialect-neutral SQL execution seam; `?` placeholders translated to `%s` for PostgreSQL | `execute`, `translate_placeholders`, `backend_for` |
| `app/postgres_adapter.py` | PostgreSQL DB-API and row adapter, wired into `get_connection` whenever `DATABASE_URL` selects PostgreSQL | `PostgresConnection`, `Row`, `Cursor` |
| `app/data_migration/` | Operator-only, explicitly invoked SQLite → PostgreSQL data copy command | `python -m app.data_migration`, `migrate`, `open_target` |
| `migrations/`, `alembic.ini` | Alembic chain: baseline `0001_initial` + `0002_agent_role` + `0003_assignee_identity` + `0004_agent_runs` + `0005_agent_lifecycle_persistence` + `0006_agent_operation_intent` + `0007_agent_operation_intent_hardening` (current head); SQLite online migrations; PostgreSQL offline SQL only | `migrations/env.py`, `run_migrations_online`, `0001_initial` through `0007_agent_operation_intent_hardening` |
| `app/agent_runner.py` | Disabled-by-default Agent Runner configuration/refusal boundary plus pure C1b request/approval lifecycle; no executor, network client, credential provisioning, worktree/Git, persistence or route | `AgentRunnerConfig`, `parse_agent_runner_config`, `AgentRunner.request_execution`, `AgentRunnerDisabledError`, `AgentRunnerUnavailableError` |
| `app/agent_runs/` | Non-executable Agent Runner contracts and persistence: Run claim/lease/fencing service/repository, Worker selection/claim and prototype credential admission, in-memory trust prototype and isolation policy validation, pure execution lifecycle and its persistence, and operation-intent/reconciliation persistence; no runtime, dispatcher, container, Git or network operation | `service.py`, `repository.py`, `worker.py`, `trust.py`, `isolation.py`, `lifecycle.py`, `lifecycle_persistence.py`, `operation_intent.py` |
| `database.py` | Connection factory and backend selection, schema bootstrap, PostgreSQL startup preflight, auth/session/rate-limit/quota SQL, Cards compatibility wrappers | `DB_PATH`, `parse_database_url`, `get_connection`, `initialize_database`, `preflight_postgres`, `consume_ai_quotas` |
| `app/auth.py` | Password hashing, token issue/verify, login/logout/me, role dependency, bootstrap admin | 19-38, 55-165, 168-183, 234-324, 327-351, 354-456 |
| `app/models.py` | Pydantic contracts, status enum, transition table, agent-forbidden transition set, assignment exclusivity, text validation | 6-21, 51-84, 96-138 |
| `app/security_logging.py` | Structured, bounded audit events | 1-94 |
| `importer.py` | PDF page/text extraction, OCR via Tesseract, processing limits | 10-12, 55-70, 88-137, 140-220 |
| `prd_service.py` | PRD text → validated `Breakdown` proposals | 26-56 |
| `assistant_service.py` | Read-only board tools, proposal construction, tool budget | tool loop and proposal paths |
| `llm.py` | Groq/OpenAI clients, model fallback, structured completion, attempt logging | 16-36, 39-60 |
| `embeddings.py`, `schemas.py` | Similarity search for PRD dedup; response schemas | — |
| `frontend/ui-logic.js`, `frontend/app.js`, `frontend/index.html` | Static vanilla-JS SPA: auth screen, board, confirm/cancel proposal UI; `ui-logic.js` holds the tested pure identity/session helpers (`CardsUi`) used by `app.js` | `CardsUi`, `hydrateIdentity`, `readSession`, `apiFetch` |
| `scripts/` | Manual operator checks (`check_*.py`), outside the automated suite, plus the Node front-end logic test (`frontend-logic.test.mjs`) run via `node --test`; each Python script is inert on import and guarded by `if __name__ == "__main__"` | `README.md` — Manual Checks |

**Layering.** Cards is the only extracted vertical slice:
`app/cards/router.py` (HTTP transport) → `app/cards/service.py` (workflow
rules) → `app/cards/repository.py` (feature SQL and atomic counter
allocation) → `database.py` (connection factory and schema). `ADR 0001`
records its responsibilities and the strictly downward import direction; only
that slice is covered so far. Comment routes still live in `app/main.py` but
call comment SQL in `app/cards/repository.py`; auth, PRD and assistant keep
their earlier function-style layout (`app/auth.py`, `prd_service.py`,
`assistant_service.py`) and call `database.py` directly where needed. There is
no dependency-injection container. Cards reads come from the repository's
persisted rows (`app/cards/service.py`, Batch D1); `app/state.py` and the
compatibility aliases it feeds in `app/main.py` are write-through mirrors that
no production decision path reads (Batch D5).

**Frontend boundary.** The frontend is a separate static app that was not moved
into the API. It targets `http://127.0.0.1:8000` (`frontend/app.js:2`), keeps
the bearer token in `sessionStorage` (`19-47`) and sends
`Authorization: Bearer …` on authenticated calls (`107`, `1220`). Because
credentials are header-based rather than cookies, classic CSRF does not apply;
CORS exists only to constrain which browser origins may call the API.

---

## 3. Runtime and deployment context

- `APP_ENV` is validated at startup and fails fast on unknown values
  (`app/main.py:get_environment`); supported values are `development`, `test`,
  `production`.
- Swagger/Redoc/OpenAPI are disabled in production (`_docs_settings`).
- The documented local command is `uvicorn app.main:app --reload`
  (`README.md`), which binds to `127.0.0.1` by default.
- Startup creates the schema, bootstraps the first admin and hydrates the cache
  (`lifespan` → `initialize_storage` → `database.initialize_database`,
  `ensure_bootstrap_admin`, `reload_storage_from_db`). Alembic is
  operator-invoked and is not run at startup; when PostgreSQL is selected,
  startup instead runs the read-only preflight described in §4.

---

## 4. Data storage and persistence

SQLite is the default runtime database: `cards.db` next to the application
(`database.DB_PATH`), optionally overridden by a `sqlite:` `DATABASE_URL`.
When `DATABASE_URL` explicitly selects PostgreSQL, `get_connection` serves
that backend through `app/postgres_adapter` instead (see below); today the
deployed application runs on SQLite.
Tables: `cards`, `comments`, `counters`, `users`, `sessions`,
`login_attempts`, `ai_usage`, plus the Agent Runner tables `agent_runs`,
`agent_run_events`, `agent_run_lifecycle`,
`agent_run_lifecycle_transitions`, `agent_run_operation_intents` and
`agent_run_operation_intent_events` (`initialize_database`). Foreign keys are
enabled per SQLite connection (`_configure_connection`); `comments.card_id`
references `cards.id`. Card and comment IDs are allocated from the persisted
`counters`
table inside the inserting transaction (`database.allocate_counter` used by
`app/cards/repository.py`), so deleted IDs are never reused and a failed
insert rolls the allocation back (`spec.md`); counters self-heal from the
maximum stored ID on startup (`_seed_counter`).

Card deletes remove comments and the card in one transaction
(`app/cards/repository.delete_card`), and the service persists before mutating
the cache (`service.update_card`, `service.delete_card`; the comment route in
`app/main.py` follows the same order).

Tests use an autouse fixture that repoints `database.DB_PATH` at a temporary
file, re-initializes the schema and reloads the cache, so the real `cards.db`
is never touched (`tests/conftest.py`).

**PostgreSQL runtime — selectable and rehearsal-verified, cutover not
started.**
The repository contains the preparation work described in §16, with SQLite
still the default and production database:

- `database.parse_database_url` accepts `sqlite`, `postgres`, `postgresql` and
  `postgresql+psycopg` URLs, defaults to SQLite when `DATABASE_URL` is unset or
  blank, and raises on invalid or unsupported values instead of silently
  falling back (`DatabaseConfigurationError`).
- `database.get_connection` opens SQLite by default. When `DATABASE_URL`
  explicitly selects PostgreSQL it lazily imports the pinned `psycopg` driver
  and returns `app/postgres_adapter.PostgresConnection`, which normalises
  `postgres://`/`postgresql+psycopg://` URLs and provides the same DB-API/row,
  commit/rollback and close surface as the SQLite path. A missing driver raises
  `PostgresBackendUnavailable`; connection failures are wrapped without echoing
  the URL. During pytest, PostgreSQL still requires
  `DATABASE_ALLOW_POSTGRES_IN_TESTS`, so ordinary runs stay on isolated SQLite.
- `app/sql.py` is the single execution seam: SQLite is passed through
  unchanged, while PostgreSQL receives `%s` placeholders and escaped `%`
  characters.
- PostgreSQL receives no SQLite `PRAGMA` statements. `initialize_database`
  never creates PostgreSQL tables: when PostgreSQL is selected it runs
  `preflight_postgres`, a read-only startup check that opens one connection,
  verifies the required application tables (13: the seven baseline tables plus
  the six Agent Runner tables, via `to_regclass`, so `search_path` visibility
  matches the application's unqualified queries) and that `alembic_version`
  contains exactly the application's head revision
  (`0007_agent_operation_intent_hardening`, the current head), then closes
  it. Missing tables, a missing or empty revision, an unexpected revision and
  inspection failures raise `PostgresPreflightError` without echoing the URL
  or credentials; connection and driver failures keep their existing error
  behaviour. Schema changes remain an explicit Alembic operation.
- The Alembic baseline `0001_initial` reproduces the legacy seven-table schema
  for SQLite online migrations and for PostgreSQL offline SQL generation.
  The `0002_agent_role` revision (December 2026, Batch A) widens the
  `users.role` CHECK to accept the `agent` account role — a table rebuild on
  SQLite, a named-constraint swap on PostgreSQL — and preserves all rows.
  The `0003_assignee_identity` revision (Batch B) adds nullable
  `cards.assignee_id` with a foreign key to `users.id` (inline
  `ADD COLUMN ... REFERENCES` on SQLite, named constraint on PostgreSQL),
  preserving all existing card rows and their free-text assignees.
  The `0004_agent_runs` revision (C1d-1b) adds the additive `agent_runs` and
  `agent_run_events` tables for the non-executable claim/lease/fencing
  contract, with a partial unique index enforcing at most one active run per
  card and no prompt/command/output/credential columns.
  The `0005_agent_lifecycle_persistence` revision (C5b) adds the additive
  `agent_run_lifecycle` and append-only `agent_run_lifecycle_transitions`
  tables for the pure C4 lifecycle contract.
  The `0006_agent_operation_intent` revision (C6b) adds the additive
  `agent_run_operation_intents` and `agent_run_operation_intent_events`
  tables for durable operation-intent and reconciliation records.
  The `0007_agent_operation_intent_hardening` revision (C7b) closes three
  database CHECK gaps on those operation-intent tables: the allowed
  reconciliation-reason values and 64-lowercase-hex request fingerprint;
  SQLite rebuilds the two tables in one transaction preserving all rows,
  while PostgreSQL offline SQL adds and validates named CHECK constraints.
  `migrations/env.py` refuses the project's real `cards.db`, and online
  PostgreSQL migrations remain disabled; production PostgreSQL preparation
  requires explicitly reviewed offline SQL applied to the current head
  `0007_agent_operation_intent_hardening` with operator approval.
- PostgreSQL-specific SQL branches exist for `RETURNING id` on user inserts,
  advisory-lock quota serialization and composite-key quota pruning. They are
  exercised offline with fakes in the ordinary run, and against a real server
  by the opt-in live modules below.
- `python -m app.data_migration` is an explicitly invoked SQLite → PostgreSQL
  copy command with a read-only source, empty-target checks, one transaction,
  counter/ID continuity and verification. Its automated coverage is offline
  against a fake target; it was exercised against a live server once in the
  manual rehearsal import, and has no automated live-server test. It never
  runs during startup and refuses the real `cards.db`; see
  `docs/sqlite-to-postgres-data-migration.md`.
- Opt-in live integration modules (`tests/test_postgres_live*.py`, 24 tests)
  drive real psycopg connections: repository-level persistence, the full
  FastAPI stack over HTTP against PostgreSQL, row-lock cross-worker races,
  and the read-only preflight. They run only when
  `DATABASE_ALLOW_POSTGRES_IN_TESTS=1` and `CARDS_POSTGRES_TEST_URL` name the
  disposable `cards_api_test` database; ordinary pytest runs and CI skip them.

Runtime connectivity is implemented and was verified live against a
disposable rehearsal PostgreSQL database through those opt-in modules. What
remains incomplete for production: online PostgreSQL Alembic migrations are
still disabled (the schema comes from reviewed offline SQL), the migration
CLI has no automated live-server test, CI runs no PostgreSQL job, and a
production data migration or cutover has not been approved or performed.
SQLite remains the default and the only backend exercised by an ordinary
automated run.

---

## 5. Cache / write-through behaviour and the single-worker limitation

- Reads are database-backed: the Cards service reads persisted rows
  (`app/cards/service.py`), the comment routes read through
  `database.get_card`/`database.list_comments`, and the AI Assistant and PRD
  Preview routes build their board context with
  `app/cards/repository.list_cards()` on the threadpool (Batch D5), so every
  worker answers from committed state. The module-level dictionaries `cards`
  and `comments` in `app/state.py`, re-exported by `app/main.py` as
  compatibility aliases, are no longer read for any decision.
- Writes go to SQLite first and then to the cache; the Cards service owns its
  mutations (`app/cards/service.py`), while the comment routes in
  `app/main.py` still update `app/state.py` directly. Startup calls
  `state.reload()` through `reload_storage_from_db()`.
- `state.next_card_id` / `state.next_comment_id` are process-local mirrors
  exposed for payload compatibility. The authoritative allocation happens in
  the `counters` table inside the insert transaction
  (`database.allocate_counter`); the service and the comment route advance the
  mirrors only after the write succeeds.

**Limitation.** The cache is still a per-process mirror, and there is no cache
invalidation or cross-process cache lock. Since Batch D5
no production path reads it for a decision — all reads, validations and writes
go through the configured database — so a mutation made in one worker being
invisible to the other affects only mirror freshness for the compatibility
aliases, not API behaviour. The counter collision risk is addressed: allocation
is atomic in SQLite (`RETURNING`, or increment-and-read under `BEGIN IMMEDIATE`
on older SQLite) and on PostgreSQL via row-locked UPSERTs, but the per-process
counter mirrors can lag other workers until retired. AI-quota accounting is separately serialized in one
`BEGIN IMMEDIATE` transaction on SQLite (`consume_ai_quotas`), login failures
use an atomic UPSERT (`record_login_failure`), and the PostgreSQL path
uses `pg_advisory_xact_lock` instead.

**Compatibility layer.** `database.py` keeps wrappers (`create_card`,
`save_card`, `load_cards`, `create_comment`, `load_comments`, `delete_card`,
`get_next_ids`) that import and delegate to `app/cards/repository.py` lazily, so
`database.DB_PATH` monkeypatching keeps working. `app/main.py` exposes `cards`
and `comments` bound to the same objects as `app/state.py`, the
`card_comments`/`comment_store`/`comments_store` aliases, and the
`next_card_id`/`next_comment_id` mirrors. These are compatibility surfaces, not
a second source of truth; `app/state.py` owns the cache and mirrors.

*Proposed (not implemented):* retire the write-through mirror and the
compatibility aliases now that every read path is database-backed. ADR 0001
keeps the cache as an explicitly temporary step and defers its removal; that
cleanup remains open.

---

## 6. Authentication and token sessions

- **Password hashing — Implemented.** `hashlib.scrypt` with `SCRYPT_N` = 2^17,
  `SCRYPT_R` = 8, `SCRYPT_P` = 1, a `SALT_BYTES` = 16 random salt,
  `SCRYPT_DKLEN` = 32 output and an explicit `SCRYPT_MAXMEM` of 256 MiB
  (`app/auth.py:hash_password`). Stored as a self-describing
  `scrypt$N$r$p$salt$hash` string. `verify_password` uses the parameters stored
  with the hash and `hmac.compare_digest`; `_parse_stored_hash` rejects
  malformed or excessive parameters instead of attempting the derivation.
- **Legacy hash upgrade — Implemented.** `_password_hash_needs_rehash` upgrades
  weaker stored parameters after a successful login only; failed logins never
  rewrite the hash, and a stronger stored hash is never downgraded
  (`app/auth.py:login`).
- **Timing parity — Implemented.** Unknown usernames still perform a scrypt
  verification against `DUMMY_PASSWORD_HASH` (`app/auth.py:login`).
- **Sessions — Implemented.** Opaque `secrets.token_urlsafe(TOKEN_BYTES)`
  tokens; only the `hash_token` SHA-256 hex digest is stored
  (`app/auth.py:issue_token`, `database.create_session`). TTL is
  `TOKEN_TTL_SECONDS` = 8 hours. Expired sessions are deleted when presented
  (`get_current_user`) and purged at login (`database.delete_expired_sessions`).
- **Logout revocation — Implemented.** `POST /auth/logout` deletes the session
  row for the presented token (`app/auth.py:logout`).
- **Login — Implemented.** `POST /auth/login` returns the token plus username
  and role (`app/auth.py:login`, `app/models.py:TokenResponse`). Failure returns
  a generic `401` with `WWW-Authenticate: Bearer` (`app/auth.py:_unauthorized`).
- **Login rate limiting — Partial.** Two independent counters share one SQLite
  window mechanism (`database.record_login_failure`,
  `database.get_login_attempt`). `_login_attempt_key` bounds a single
  (client address, normalized username) pair to `MAX_FAILED_LOGINS` = 5 failures
  per `LOGIN_WINDOW_SECONDS` = 15 minutes with a `LOGIN_LOCKOUT_SECONDS` = 15
  minute lockout, and the N-3 `_ip_attempt_key` bucket bounds one client address
  to `MAX_FAILED_LOGINS_PER_IP` = 20 failures in the same window across **all**
  usernames, so rotating usernames can no longer spray indefinitely. Both are
  checked in `login` before any password verification, so a blocked client costs
  no scrypt work; the response is `429` with `Retry-After` taken from the binding
  (latest) expiry. Key material is scope-prefixed (`_attempt_key`) so an
  all-whitespace username cannot collide with the per-IP bucket. Client address
  comes only from `_client_ip`, i.e. the ASGI peer; `X-Forwarded-For` and
  `X-Real-IP` are never read because no trusted-proxy contract is configured.
  Rate-limit rows are expired and capped at `LOGIN_ATTEMPT_MAX_ROWS` = 10 000.
  *Residual:* both buckets are keyed per host (username/IP) and their state
  lives in the shared database, so every worker of one deployment sees the
  same counts; the row cap evicts the oldest windows under a wide spray, and
  behind an unconfigured reverse proxy every user shares the proxy's single
  bucket.
- **Successful-login reset — Implemented.** `login` clears only the
  (IP, username) counter via `database.clear_login_failures`; the aggregate
  per-IP counter deliberately survives so a valid login cannot launder an
  ongoing spray.
- **Bootstrap admin — Implemented.** First admin comes from
  `BOOTSTRAP_ADMIN_USERNAME` / `BOOTSTRAP_ADMIN_PASSWORD`; `ensure_bootstrap_admin`
  raises `RuntimeError` at startup instead of falling back to defaults, and
  since N-3 it also rejects a password shorter than
  `MIN_BOOTSTRAP_ADMIN_PASSWORD_LENGTH` = 15 characters. The message names the
  variable and the required minimum, never the value, and no user row is created
  on either failure path.
- **Authorization dependency — Implemented.** `get_current_user` resolves
  bearer credentials to `{id, username, role}` (`234-299`).

*Not implemented:* registration/account management endpoints, password change
or reset, MFA, refresh tokens, idle timeout, per-session listing, and
server-side token rotation.

---

## 7. Authorization

Every card, comment, PRD and assistant route requires authentication, except
`GET /` and `GET /health` (`app/main.py:root`, `health_check`).

- `require_admin` guards `DELETE /cards/{card_id}` and returns `403` with an
  `authz.denied` audit event (`app/auth.py:require_admin`,
  `app/cards/router.delete_card`).
- All other routes accept any authenticated role (`get_current_user`).

**Decision:** coarse role-based access control (RBAC) only. The board is
single-tenant and shared, so `admin` versus `member` is the whole model.
Confirmed by N-7 decisions 1 and 2: card access is board-wide for members,
`assignee` is descriptive, no per-card owner or ACL exists, and only `admin`
may delete.
**Residual risk (accepted):** there is no per-card ownership, tenancy or
per-card ACL, so any authenticated member can read, patch and comment on every
card. This is a confirmed product policy rather than an unresolved defect, but
it remains a least-privilege and attribution limitation and must stay stated in
the review.

---

## 8. Input validation and resource limits

Implemented server-side validation (`app/models.py`):

| Field | Rule |
|---|---|
| card `title` | 1–100 chars, must contain a visible character (`CardCreate.validate_title`) |
| card `description` | ≤1000 chars (`CardCreate`, `CardUpdate`) |
| `assignee` | ≤100 chars, string or null, no blank/whitespace-only (`_validate_assignee`) |
| `status` | five-value enum plus explicit transition table (`CardStatus`, `ALLOWED_TRANSITIONS`) |
| comment `text` | 1–5000 chars, visible character required (`CommentCreate.validate_text`) |
| comment `author` | not accepted from clients; derived from the session (`app/main.py:create_comment`) |
| login `username`/`password` | 1–100 / 1–200 chars (`LoginRequest`) |
| assistant `message` | ≤4000 chars, non-blank after strip (`AssistantMessage`, `app/main.py:assistant_chat`) |

Blank and invisible-only text is rejected by `_has_meaningful_text`, which
ignores whitespace, control characters, combining marks and the `Cf` zero-width
formatters (ZWSP, ZWNJ, ZWJ, soft hyphen, word joiner) and, since N-4, also
excludes the visually empty code points in `_INVISIBLE_TEXT_CHARS` — U+3164
HANGUL FILLER, U+FFA0 HALFWIDTH HANGUL FILLER (both `Lo`, default-ignorable) and
U+2800 BRAILLE PATTERN BLANK (`So`). The check only inspects the value: accepted
text is stored and returned byte-identical, so Persian letters, diacritics,
emoji, real Braille symbols and ZWNJ inside words survive untouched
(`tests/test_blank_text_validation.py`).

The assistant's board search normalizes **for comparison only**:
`assistant_service._normalize_for_search` folds `ك`/`ي` to the Persian forms,
treats ZWNJ and ZWSP as ordinary separators and collapses whitespace runs
(`_PERSIAN_SEARCH_VARIANTS`), and `search_cards_tool` applies it to the query and
to both `title` and `description`. Nothing is stripped, folded or rewritten in
stored or returned cards (`tests/test_persian_search.py`).

Resource limits:

- PDF upload capped at 10 MB with a bounded read (`app/main.py:preview_prd`),
  `.pdf` extension check and `%PDF-` magic-byte check.
- Page limits: 50 pages text, 20 pages OCR (`importer.py:10-11`); page count is
  checked before rendering (`app/main.py:preview_prd`).
- Extracted text capped at 50 000 characters (`importer.py:12`, `81-85`;
  defence-in-depth re-check in `prd_service.py:50-56`).
- Encrypted PDFs rejected (`importer.py:107-108`).
- Tesseract invoked with a fixed argument list, no shell, 120-second timeout
  (`importer.py:169-201`).
- Inquiry limits: assistant 10 requests/60 s, PRD preview 5/hour, OCR preview
  3/hour (`app/main.py:ASSISTANT_RATE_LIMIT`, `PRD_RATE_LIMIT`,
  `PRD_OCR_RATE_LIMIT`). OCR charges both quotas atomically in
  `app/main.py:preview_prd`.
- Quota state lives in `ai_usage`, is checked and incremented in one
  transaction that rolls back on rejection (`consume_ai_quotas`), and is capped
  at 10 000 rows (`AI_USAGE_MAX_ROWS`).

---

## 9. Audit logging and error handling

**Audit logging — Implemented.** `app/security_logging.py` emits one JSON
payload per event through the `cards.security` logger: timestamp, event,
outcome, actor ID, method, matched route template, status and client address.
`_clean` strips control characters and bounds length (`MAX_FIELD_LENGTH` = 64,
`MAX_METADATA_FIELDS` = 8) to prevent log injection; `_route_template` logs the
matched template and never the raw request target; actor usernames are omitted
for authenticated events. Since N-1 the logger is configured during application
startup by `configure_security_logging()`, called from the FastAPI `lifespan`
handler in `app/main.py`, so INFO events are emitted even when the root logger
stays at WARNING and repeated startups do not install duplicate handlers.

Events currently emitted: `auth.token.rejected` (reasons `missing_credentials`,
`invalid_token`, `malformed_session`, `expired_token`), `auth.login.failed`,
`auth.login.rate_limited` (reasons `account_locked` and, since N-3,
`ip_rate_limited`), `auth.login.succeeded`, `auth.logout`, `authz.denied`,
`card.deleted`, `card.delete.not_found`, since N-2 the AI availability events
`ai.prd.unavailable` and `ai.assistant.unavailable`, since M-13 Build B the
unexpected-PRD-failure event `ai.prd.unexpected_failure`, since M-13 Build A
the request-boundary event `request.unhandled_error`, and since M-13 Build C the
card mutation events: one `card.created` per successful `POST /cards`, one
`card.updated` per successful `PATCH /cards/{card_id}` and one `comment.created`
per successful `POST /cards/{card_id}/comments`. The update event carries
`fields_changed` (field names only) and marks a real move with
`status_changed: true` plus `from_status`/`to_status`, so a transition stays a
single event instead of a duplicate update-plus-move record. Since the Build C
follow-up the status pre-image is captured by the service inside the same
locked transaction that writes the card, so `from_status`/`status_changed`
describe the actually committed transition even when an independent connection
commits a competing update. Mutation events
are emitted only after the write commits, on success paths only, and record
only the actor ID (never a username), IDs, status enum strings and field
names; card content and comment text never enter an audit payload.

**Error handling — Partial.** Codes are consistent: `401` with
`WWW-Authenticate`, `403` for insufficient role, `409` for illegal transitions,
`413` for size/page/text limits, `422` for validation and null
status/title/description, `400` for invalid PDF, `429` with `Retry-After` for
login and AI quotas, `503` for OCR unavailability, PRD model failure and
assistant failure. N-2 added the two generic `503` bodies, and
`llm.chat_completion`/`llm.structured_completion` now record only
`type(error).__name__` per model, so provider exception text (which can carry
request identifiers or key fragments) never reaches a client or the log.
Responses still never include stack traces. Since M-13 Build A a catch-all
`Exception` handler (`app/main.py:create_app`, registered on every
`create_app` build) closes the unhandled-exception path: the client receives
one fixed generic JSON 500 (`INTERNAL_ERROR_DETAIL`), the full traceback goes
to the internal `app.main` logger, and exactly one sanitized
`request.unhandled_error` audit event records the exception's type name.

**Gaps.** The three `/prd/preview` handlers that returned `detail=str(error)`
— the `pdf_page_count` `ValueError`, `PdfLimitError` and the breakdown
`ValueError` path — are closed since M-13 Build B: each returns only an
allow-listed explicitly specified validation message, a limit message rebuilt
from the two established templates, or a fixed safe fallback; an unexpected
fall-back logs its traceback internally and emits exactly one
`ai.prd.unexpected_failure` audit event carrying only the exception type name.
The former catch-all gap is closed by M-13 Build A: a `KeyError` for a missing
`GROQ_API_KEY` on `/prd/preview` (which catches only `PdfLimitError`,
`OcrUnavailableError`, `ValueError` and `RuntimeError`) or a SQLite
`OperationalError` now answers through the `Exception` handler in
`app/main.py:create_app`, so it is a fixed generic JSON 500 carrying the
security headers and one `request.unhandled_error` audit event instead of a
bare Starlette response. `reload_storage_from_db` has no guard against an
unparseable stored row, so a corrupt row still fails startup outside the
request boundary. Outside the catch-all handler and the M-13 Build B
unexpected-PRD fall-back, no path logs a traceback (`logger.exception` appears
only in those two places), and `app/auth.py:login` swallows rehash failures with
a bare `except Exception`. AI quota `429` rejections and
the failed card-update/comment paths (`404`, `409`, `422`) are not audited
(the success events `card.created`, `card.updated` — status transitions
included — and `comment.created` are, since M-13 Build C). Logging is not monitoring:
events go only to the process log, with no shipping, retention policy, alert
rule or correlation ID.

---

## 10. Transport, headers and CORS

- Security headers `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`
  and `Referrer-Policy: no-referrer` are applied by the `add_security_headers`
  middleware from the `SECURITY_HEADERS` map (`app/main.py:create_app`).
- Production additionally sets `Content-Security-Policy: default-src 'none';
  frame-ancestors 'none'` (`PRODUCTION_CONTENT_SECURITY_POLICY`), which is safe
  because the API serves JSON and `get_environment`/`_docs_settings` disable
  Swagger, ReDoc and the OpenAPI schema there.
- CORS allows only `http://localhost:3000`, `http://localhost:5500` and
  `http://127.0.0.1:5500`, with `allow_credentials=False` and an explicit
  method/header allow-list (`app/main.py:create_app`).
- No HSTS, because TLS is not implemented. Headers are attached after
  `call_next`, so a response generated outside the middleware stack never
  passes through them: the M-13 Build A catch-all handler therefore attaches
  `SECURITY_HEADERS` (plus the production CSP) directly on its generic 500
  (`app/main.py:_unhandled_error_headers`), because Starlette renders that
  response after the middleware has already unwound with the exception. The
  suite proves header presence on `HTTPException` responses
  (`tests/test_security_headers.py::test_production_error_responses_carry_security_headers`)
  and on unhandled-exception 500s
  (`tests/test_unhandled_exception_handling.py`).

---

## 11. Dependencies and supply chain

- `requirements.txt` pins every listed package, including many transitive ones,
  with `==` and **no hashes**; there is no lock file and no separation of
  runtime and development/test dependencies, and the deep ML stack
  (`sentence-transformers`, `instructor`, `groq`, `openai`, PyMuPDF) is installed
  for the API even though only the PRD/assistant paths use it.
- CI (`.github/workflows/tests.yml`) has a `test` job running the suite with
  coverage under Python 3.12, a `frontend-test` job running
  `node --test scripts/frontend-logic.test.mjs` under Node.js 24 (no npm
  dependencies), and a separate `dependency-audit` job that installs
  `pip-audit` and runs `pip-audit -r requirements.txt`. Workflow permissions are
  restricted to `contents: read`.
- **A nightly audit is not supply-chain protection.** `pip-audit` reports known
  advisories at one moment; it does not pin hashes, verify what the venv
  actually contains, sign or attest artifacts, or run on a schedule. None of
  the CI jobs is documented as a required status check.
- The workflow itself references `actions/checkout@v6`,
  `actions/setup-python@v6` and `actions/setup-node@v6` by mutable major tag
  rather than commit SHA.
- Runtime pulls material the repository does not pin or verify: the
  sentence-transformer model weights downloaded on first use in
  `embeddings.py`, and the external Tesseract binary invoked by `importer.py`.
- PyMuPDF and Tesseract are the highest-risk parsers; the mitigation is the
  size/page/text caps in `app/main.py:preview_prd` plus the fixed,
  no-shell `subprocess` call with a timeout in `importer.py`.
- SRI is not applicable while the frontend loads only same-origin local assets
  and has no third-party scripts.
- `pytest.ini` (`testpaths`, `norecursedirs`) keeps the operator checks under
  `scripts/` out of every automated run, since several of them make live API,
  OCR or model-loading calls (N-4).

*Open:* hash-pinned lock file and SBOM, SHA-pinned Actions, pinned/verified model
revision and Tesseract install, scheduled (and merge-gating) audit, and a
documented dependency update cadence.

---

## 12. Security review — OWASP Top 10:2025 mapping

**Basis.** Category IDs, exact names and ordering below are the official
OWASP Top 10:2025 set (A01–A10), which was verified independently against
<https://top10.owasp.org/2025/> outside this working session; no network access
was used from this machine, so the list is cited rather than re-fetched. Statuses
require both code and a named test, and no row is marked *Implemented* merely
because the suite is green.

| ID and official category | Project-specific risk | Current mitigation | Status | Code / test evidence | Residual risk |
|---|---|---|---|---|---|
| **A01 Broken Access Control** | Single shared board: any authenticated member can read, patch and comment on every card; a missing dependency on a future route exposes writes | `get_current_user` on every data route, `require_admin` on `DELETE /cards/{id}`, the Batch D agent role gate inside the single card-update transaction (`spec → ready` and `review → done` denied to `agent` with one `authz.denied` event), comment author taken from the session (client `author` ignored), 401 evaluated before 403, header auth with no cookies | **Partial** | `app/auth.py:require_admin`, `app/cards/service.py:_validated_update`, `app/cards/router.py:update_card`, `app/main.py` route dependencies, `app/models.py:CommentCreate`; `tests/test_auth.py::test_member_cannot_delete_card`, `::test_invalid_token_takes_precedence_over_role_check`, `::test_comment_author_cannot_be_spoofed_by_member`, `tests/test_security_audit_log.py::test_authorization_denial_is_audited_once`, `tests/test_agent_authorization.py` | No card ownership, tenancy or per-card ACL (§7, ADR-P2; accepted by N-7 decision 1); agents keep member-level field-edit scope (open ownership decision, §19); protection depends on each new route remembering its dependency; no per-resource test coverage |
| **A02 Security Misconfiguration** | Development defaults reaching production, exposed docs, over-wide CORS, undefined proxy trust | `get_environment` fails fast on unknown `APP_ENV`, `_docs_settings` removes Swagger/ReDoc/OpenAPI in production, `SECURITY_HEADERS` plus production CSP, explicit localhost CORS allow-list with `allow_credentials=False`, `.env`/`cards.db`/`sample_prds/` gitignored, CI `contents: read`, `pytest.ini` collection isolation | **Partial** | `app/main.py:get_environment`, `create_app`, `.gitignore`, `.github/workflows/tests.yml`, `pytest.ini`; `tests/test_security_headers.py`, `tests/test_repo_hygiene.py` | No TLS/HSTS in the application; HTTPS, HSTS and frontend headers must be supplied by the reverse proxy/host (README, §13); `APP_ENV` defaults to *development*; single-worker deployment and `--reload` are prose-only local-development guidance; no trusted-proxy contract; no secret-scanning job |
| **A03 Software Supply Chain Failures** | Transitive drift or typosquatting, a heavy unpinned-by-structure ML stack, runtime-downloaded model weights and an external Tesseract binary, mutable Action tags | Exact `==` pins in `requirements.txt` (including many transitive packages); separate `dependency-audit` CI job running `pip-audit`; parser and OCR cost caps | **Partial** | `requirements.txt`, `.github/workflows/tests.yml` (`dependency-audit` job), `embeddings.py`, `importer.py` | No hash-pinned lock file, SBOM or VEX; audit is not merge-gating and not scheduled; Actions pinned by major tag, not SHA; Hugging Face model revision and Tesseract binary are neither pinned nor verified; no runtime integrity monitoring |
| **A04 Cryptographic Failures** | Credential and session exposure in transit and at rest; legacy weaker stored password hashes; long-lived bearer tokens | `hash_password` scrypt with `SCRYPT_N` 2^17/r 8/p 1, 16-byte salt, 32-byte digest, explicit `SCRYPT_MAXMEM`; `verify_password` constant-time compare using stored parameters; `_parse_stored_hash` rejects malformed rows; `_password_hash_needs_rehash` upgrades without downgrading; opaque tokens with only `hash_token` digests stored | **Partial** | `app/auth.py`; `database.py` users/sessions; `tests/test_auth.py::test_new_hashes_use_hardened_parameters`, `::test_legacy_hash_still_verifies`, `::test_login_does_not_downgrade_stronger_hash`, `::test_login_stores_only_token_hash` | Plain HTTP puts bearer tokens on the wire; SQLite is unencrypted; token lookup is an unsalted SHA-256 (acceptable for 256-bit random values but unrotated) |
| **A05 Injection** | SQL injection, command injection, XSS in the static SPA, prompt injection through card text and extracted PDF content | User-influenced SQL values use bound parameters (`?`, translated to `%s` by `app.sql.execute`); remaining f-string SQL interpolates internal table/column identifiers in `database._seed_counter` and the operator-only `app.data_migration` tooling, never request input; `importer.py` invokes Tesseract with a fixed argument list, no shell and a timeout; uploads and OCR page images use per-request `tempfile.TemporaryDirectory()` directories; frontend builds DOM with `textContent`/`replaceChildren` (single clear-only `innerHTML` sink); SSRF is not applicable because no user URL is fetched | **Partial** | `database.py`, `importer.py`, `app/main.py:preview_prd`, `frontend/app.js`; `tests/test_cards.py` | Prompt injection remains advisory-only (§12.1); the `_seed_counter` and data-migration f-string identifier interpolation is limited to internal schema/table constants and must not be extended to request data; Pydantic bodies echo submitted text; no output encoding if the API ever serves HTML |
| **A06 Insecure Design** | Abuse economics: expensive AI/OCR work, destructive operations without lifecycle controls, coarse roles, weak input validation | `_enforce_ai_quota` rejects before any expensive work; PDF size/page/text caps; `AssistantMessage` ≤4000 chars; AI may only propose, and proposals are revalidated server-side and need explicit confirmation; tool budget enforced; blank/invisible-only text rejected by `_has_meaningful_text` (N-4) | **Partial** | `app/main.py:_enforce_ai_quota`, `database.py:consume_ai_quotas`, `assistant_service.py`, `app/models.py:_has_meaningful_text`; `tests/test_ai_limits.py`, `tests/test_prd_preview.py`, `tests/test_assistant.py`, `tests/test_blank_text_validation.py` | Design still assumes one tenant, one process and one host; no account lifecycle (registration, reset, MFA); admin `DELETE` is unthrottled; quotas are fixed-window, per-host and subject to the 10 000-row eviction cap |
| **A07 Authentication Failures** | Password spraying and brute force, credential stuffing, session hijack, weak first-admin secret | Per (IP, username) limit of 5 failures/15 min with a 15-min lockout, plus the N-3 aggregate 20 failures/15 min per IP across all usernames; both checked before verification; `429` with `Retry-After`; `_client_ip` ignores `X-Forwarded-For`/`X-Real-IP`; `DUMMY_PASSWORD_HASH` timing parity; generic `401` + `WWW-Authenticate`; `TOKEN_TTL_SECONDS` and logout revocation; bootstrap admin fail-fast with a 15-character minimum | **Partial** | `app/auth.py:_login_attempt_key`, `_ip_attempt_key`, `login`, `ensure_bootstrap_admin`; `tests/test_auth.py::test_n3_rotating_usernames_trigger_aggregate_ip_lockout`, `::test_n3_aggregate_lockout_expires_after_window`, `::test_n3_per_ip_username_limit_and_success_unchanged`, `::test_n3_forwarded_headers_cannot_bypass_ip_lockout`, `::test_n3_application_startup_fails_on_short_bootstrap_password` | No MFA, password rotation or self-service reset; tokens live 8 h unless revoked; buckets are keyed on the TCP peer, so behind an unconfigured proxy all users share one limit; `LOGIN_ATTEMPT_MAX_ROWS` eviction can drop entries under a wide spray; no backoff or CAPTCHA; the bootstrap policy checks length only — no composition, breach-list or rotation rule |
| **A08 Software or Data Integrity Failures** | Unverified code, models or input mutating the board; silent row corruption; CI tampering | Model output must validate against `Breakdown`/proposal Pydantic models; proposals are never auto-persisted and fail closed on budget exhaustion; `%PDF-` magic-byte, extension, size and page checks; `_parse_stored_hash` refuses malformed hashes; `delete_card` and counters are transactional; CI limited to `contents: read` | **Partial** | `schemas.py`, `assistant_service.py`, `app/main.py:preview_prd`, `app/auth.py:_parse_stored_hash`, `database.py:delete_card`, `_seed_counter`; `tests/test_assistant.py::test_llm_failure_returns_503_without_writes`, `tests/test_persistence.py` | No signature or hash verification of dependencies, model weights or the Tesseract binary; no artifact provenance/attestation; startup only runs `initialize_database` — on PostgreSQL the read-only `preflight_postgres` verifies connectivity, the required tables and the application's head revision (`0007_agent_operation_intent_hardening`), but SQLite has no schema-revision or startup integrity check and the Alembic baseline stays operator-invoked; no documented backup/restore |
| **A09 Security Logging and Alerting Failures** | Attacks invisible to operators, log injection, secrets in logs, no alert path | `configure_security_logging` wires the dedicated `cards.security` logger during `lifespan` (N-1); `log_security_event` emits bounded, control-char-stripped JSON; authenticated actors are identified by ID only, while failed/rate-limited logins include the submitted username as bounded metadata; secrets and raw request targets are excluded; events cover token rejection, login failed/rate-limited/succeeded, logout, `authz.denied`, card deletion, both audited AI `503` paths (`ai.prd.unavailable`, `ai.assistant.unavailable`), unexpected PRD fall-back failures via `ai.prd.unexpected_failure` since M-13 Build B, every unhandled request failure via `request.unhandled_error` since M-13 Build A, and every successful card creation, update (with `status_changed`/`from_status`/`to_status` marking real moves) and comment creation via `card.created`, `card.updated` and `comment.created` since M-13 Build C | **Partial** | `app/security_logging.py`, `app/main.py` lifespan, `app/auth.py`, `app/main.py:preview_prd`, `assistant_service`, `app/cards/router.py:create_card`, `update_card`, `app/main.py:create_comment`; `tests/test_security_audit_log.py::test_lifespan_configures_security_logger_at_info`, `::test_audit_events_never_contain_secrets`, `::test_untrusted_username_is_sanitized_and_bounded`, `::test_login_rate_limit_is_audited`, `::test_card_creation_is_audited_once`, `::test_card_status_transition_is_audited_within_one_event`, `::test_comment_creation_is_audited_once_without_text`, `::test_card_mutations_are_audited_once_as_deployed`, `tests/test_prd_preview.py::test_prd_model_failure_is_logged_once_without_details`, `tests/test_prd_preview_error_sanitization.py::test_unexpected_breakdown_failure_is_audited_exactly_once`, `tests/test_auth.py::test_n3_login_never_leaks_secrets`, `tests/test_unhandled_exception_handling.py::test_unhandled_exception_emits_exactly_one_sanitized_audit_event` | Logging is not alerting: no shipping, retention policy, alert threshold or correlation ID; AI `429` quota rejections and the failed card-update/comment paths (`404`/`409`/`422`) are unaudited; outside the M-13 Build A catch-all and the M-13 Build B unexpected-PRD fall-back no traceback is recorded (`logger.exception` appears only in those two places); `login` swallows rehash failures silently |
| **A10 Mishandling of Exceptional Conditions** | Error bodies leaking internals, inconsistent codes, crash paths, state left inconsistent by a failure | N-2 resolved the AI paths: `assistant_chat` catches `Exception` and `prd` catches model `RuntimeError`, both returning a generic `503` plus a sanitized audit event; `llm.py` keeps only `type(error).__name__`; OCR unavailability maps to `503`; `consume_ai_quotas` rolls back so a rejected request consumes nothing; deletions are transactional; since M-13 Build A a catch-all `Exception` handler in `app/main.py:create_app` answers every remaining unexpected failure (a SQLite `OperationalError`, a missing-`GROQ_API_KEY` `KeyError`) with a fixed generic JSON 500 carrying the security headers, logging the traceback internally and emitting exactly one `request.unhandled_error` audit event; since M-13 Build B the three `preview_prd` `detail=str(error)` handlers return only an allow-listed explicitly specified message (`PRD_VALIDATION_DETAILS`), a limit message rebuilt from the two fixed templates, or a safe fallback (`PRD_INVALID_PDF_DETAIL`, `PRD_LIMIT_ERROR_DETAIL`, `PRD_PROCESSING_ERROR_DETAIL`), an unexpected fall-back logging one traceback and exactly one type-name-only `ai.prd.unexpected_failure` event | **Partial** | `app/main.py:assistant_chat`, `preview_prd`, `app/main.py:create_app` handler, `llm.py:chat_completion`, `structured_completion`, `database.py:consume_ai_quotas`; `tests/test_assistant.py::test_llm_does_not_log_raw_provider_exception_text`, `tests/test_prd_preview.py::test_prd_model_failure_returns_generic_503`, `::test_ocr_unavailable_503_detail_is_unchanged`, `tests/test_ai_limits.py`, `tests/test_unhandled_exception_handling.py`, `tests/test_prd_preview_error_sanitization.py` | Still open: `reload_storage_from_db` can fail startup on a corrupt row; no retry/backoff for transient provider or database errors |

**Mapping changes from the previous revision.** The old table used 2021-era
themes and wrong identifiers: "Cryptographic failures" was listed as A02 (now
A04), "Injection" as A03 (now A05), "Security misconfiguration" as A05 (now A02),
"Insecure design / resource abuse" as A04 (now A06 Insecure Design), "Vulnerable
components" as A06 (a 2021 label, now split into A03 Software Supply Chain
Failures and A08 Software or Data Integrity Failures), "Integrity failures" as
A08, and "Logging and monitoring" as A09 with the 2025 name being Security
Logging and Alerting Failures. A10 was "SSRF — implemented (not applicable)";
SSRF is not a 2025 category, so that finding is preserved under A05 and A10 now
covers Mishandling of Exceptional Conditions. Access control is renamed Broken
Access Control and authentication keeps A07 as Authentication Failures.

### 12.1 Prompt injection (still open)

Tracked under **A05 Injection** (untrusted data reaching the model) and **A06
Insecure Design** (the confirmation gate that bounds the impact). No status in
§12 may be raised above *Partial* while this remains advisory-only.

Card titles/descriptions and extracted PDF text are sent to the model.
Prompts instruct the model to treat that content as untrusted data, but this is
advisory only. Impact is bounded by server-side revalidation and the mandatory
Confirm/Cancel step: proposals are never persisted automatically, and on tool
budget exhaustion no proposal is returned.

---

## 13. Residual risks (verified)

1. **Role-only authorization (accepted, N-7 decision 1).** No card ownership;
   any member can modify any card. This is a confirmed product policy, not an
   unresolved implementation defect; the residual risk is lack of least
   privilege and per-card attribution.
2. **Plain HTTP and local SQLite.** Token and card data travel unencrypted;
   `cards.db` is unencrypted at rest. No TLS termination, no reverse-proxy
   configuration, no proxy-header trust model.
3. **Frontend hardening belongs to the host.** The static frontend is not served
   by the API, so API headers and CSP do not protect it. Any production host
   must supply its own CSP, HSTS and cache policy.
4. **Per-process compatibility mirror.** See §5. Since Batch D5 multi-worker
   deployments answer from the database, so reads no longer serve stale data;
   what remains per-process is the write-through mirror behind the
   compatibility aliases and its counter mirrors (freshness only). ID
   allocation is atomic in both backends.
5. **Quota locality.** AI quotas are correct per SQLite transaction on one host;
   they are not distributed, and the row cap evicts the oldest windows first.
6. **Operational logging.** Audit events are configured at startup and
   sanitized, and since M-13 Build A every unhandled request failure logs its
   traceback internally and emits one `request.unhandled_error` event, but
   events are not collected, retained or alerted on, no other path records a
   traceback, and login, AI and card events carry no correlation ID.
7. **Account lifecycle.** No self-service password change or reset, no MFA, no
   session inventory; a leaked token is valid for up to 8 hours unless logout
   is called.
8. **Bootstrap secret handling.** The first admin password still arrives via an
   environment variable. Since N-3 startup refuses a value shorter than 15
   characters and never echoes it, but there is no forced rotation, composition
   or breach-list rule, and no way to change it without direct database access.
9. **Dependency drift.** Pins exist but no hashes, lock file or SBOM; audit
   results are not gated to block merges explicitly; the Actions are referenced
   by mutable major tags; model weights and the Tesseract binary are neither
   pinned nor verified.
10. **Exception handling.** Closed by M-13 Build A and B. The catch-all
    handler in `app/main.py:create_app` sanitizes every unhandled failure:
    fixed generic JSON 500 with the security headers, an internal traceback
    and one `request.unhandled_error` audit event. Since M-13 Build B the
    three `/prd/preview` handlers no longer echo `str(error)`: they return an
    allow-listed explicitly specified validation message, a limit message
    rebuilt from the two fixed templates, or a safe fixed fallback, and an
    unexpected fall-back logs its traceback internally and emits exactly one
    type-name-only `ai.prd.unexpected_failure` event.
11. **PostgreSQL cutover not performed.** Configuration, the opt-in psycopg
    connection path, dialect-compatible SQL, the Alembic baseline, concurrency
    SQL branches, the read-only startup preflight (`preflight_postgres`), the
    database-authoritative read/write paths (Batch D1–D5) and the migration
    command all exist. The opt-in `tests/test_postgres_live*` suites —
    including full FastAPI-over-HTTP-against-PostgreSQL tests — were verified
    live against a disposable `cards_api_test` rehearsal database, so runtime
    connectivity is proven. What remains unverified or undone for production:
    online PostgreSQL Alembic migrations are still disabled, the
    `app.data_migration` command has no automated live-server test, there is
    no OS-process restart or production-scale verification, and no production
    data migration or cutover has been approved or performed. Rehearsal
    success is not evidence of production cutover readiness. SQLite remains
    the default and production database.

---

## 14. Architecture decision inventory

**Implemented decisions** (observed in code; ADR 0001 records the Cards slice
and its PostgreSQL direction, while the remaining decisions below have no
separate ADR file).

| ID | Decision | Consequence |
|---|---|---|
| AD-01 | Layered monolith with function-style modules; Cards extracted to a per-feature Router → Service → Repository slice; no DI container | Clear Cards boundaries; the rest of the code keeps the legacy layout (ADR 0001) |
| AD-02 | SQLite as the default runtime store, file-based, no ORM; the Alembic baseline `0001_initial` owns the PostgreSQL schema history (the SQLite startup path still bootstraps its own DDL and does not stamp revisions); startup only calls `initialize_database`, which bootstraps SQLite and runs a read-only preflight on PostgreSQL | Zero-ops persistence; limited concurrency; PostgreSQL connectivity exists but schema changes and startup data setup are never automatic, and an unavailable or non-baseline PostgreSQL schema now fails startup |
| AD-03 | In-memory cache kept write-through as a compatibility mirror; since Batch D1–D5 no production decision path reads it | API behaviour is correct across workers; the mirror itself stays per-process and awaits retirement (§5) |
| AD-04 | Persisted ID counters with atomic in-transaction allocation, no reuse | Stable IDs across restarts, deletes and concurrent writers; cache mirrors remain per-process |
| AD-05 | Opaque server-side sessions rather than JWT | Immediate revocation via logout; a DB lookup per request |
| AD-06 | stdlib `scrypt` instead of a password-hashing library | No extra dependency; parameters maintained by hand |
| AD-07 | Coarse RBAC (`admin`/`member`, plus an `agent` account role added in December 2026 whose approval/completion moves are denied server-side — see §18), shared board | Simple model; no per-card ownership; the agent gate covers `spec → ready` and `review → done` only — field-edit and assignment scope remains an open instructor decision (§18–§19) |
| AD-08 | Per-user fixed-window quotas in SQLite | Survives restarts; not distributed |
| AD-09 | Structured `cards.security` logger, safe metadata only | Auditable auth events; no shipping/alerting |
| AD-10 | AI output restricted to validated proposals requiring confirmation | Model cannot mutate state directly |
| AD-11 | PDF processing bounded by size, pages, characters and OCR timeout | Bounds parser cost; Tesseract still an external dependency |
| AD-12 | Frontend kept as a separate static client using header auth | No CSRF surface; host must supply its own headers |
| AD-13 | Cards vertical slice with domain errors in the service and HTTP mapping in the router | Testable rules and pinned OpenAPI contract; new endpoints must repeat the mapping (ADR 0001) |
| AD-14 | PostgreSQL prepared behind explicit seams: validated `DATABASE_URL`, an opted-in psycopg connection path, dialect-neutral SQL, Alembic baseline, data-migration tooling; the runtime path was verified live by opt-in suites against a disposable rehearsal database | SQLite remains the default; no production cutover has been approved or performed, online Alembic migrations stay disabled, and the migration command has no automated live-server test |
| AD-15 | Agent Runner C1–C8 contract and persistence layer behind additive migrations `0004_agent_runs` through `0007_agent_operation_intent_hardening`; `AgentRunner` remains default-disabled and Worker admission is an in-process prototype (ADR 0002–0012) | Adds claim, lifecycle, operation-intent and sanitized audit persistence plus pure policy/validation contracts; no execution runtime, container isolation, worktree/Git delivery, PR creation, production trust anchor or real Worker credentials exist (§22) |

**Confirmed product decisions (N-7).** These are approved baseline policies,
not proposals, and each matches the running code cited. Where a later
instructor instruction amended a decision, the row carries an explicit
*Post-N7 amendment* note instead of a silent rewrite.

| ID | Confirmed policy | Where enforced |
|---|---|---|
| N7-1 | `assignee` is descriptive free text; cards record no creator or owner; editing is board-wide. *Post-N7 amendment (Batch B):* the instructor's week-5 next step ("make the assignee a user or agent ID") added a mutually-exclusive `assignee_id` identity reference alongside the preserved free-text `assignee`; the no-creator/no-owner/no-ACL half stands, and no independent-review rule was added for humans | `app/models.py:CardCreate`/`CardUpdate` (exclusivity validator), the `cards` schema in `database.initialize_database` and `0003_assignee_identity`, `app/cards/service.update_card` |
| N7-2 | `member` may create, read, update, move, assign, and comment; only `admin` deletes. *Post-N7 amendment (Batch D):* the new `agent` account role is denied `spec → ready` and `review → done`; human permissions unchanged | `app/auth.py:get_current_user`/`require_admin`, route dependencies in `app/cards/router.py` and `app/main.py`, `app/models.py:AGENT_FORBIDDEN_TRANSITIONS`, `app/cards/service.py:_validated_update` |
| N7-3 | One-way workflow; backward and post-`done` transitions remain forbidden | `app/models.py:ALLOWED_TRANSITIONS`, `app/cards/service.update_card`, `assistant_service.py:_build_move_card_proposal` |
| N7-4 | Bootstrap admin from environment; members created only by an operator; no public registration | `app/auth.py:ensure_bootstrap_admin`, `database.create_user`, README onboarding procedure |
| N7-5 | PRD preview saves nothing; drafts are selected and confirmed with "Add selected"; no pre-save editing; later edits use `PATCH` | `app/main.py:preview_prd`, `frontend/app.js` PRD handlers, `app/cards/router.update_card` |
| N7-6 | Assistant answers are read-only; proposals need explicit confirmation through normal authorized endpoints | `assistant_service.py:answer_board_request`, `app/main.py:assistant_chat`, `frontend/app.js:renderProposal`/`submitProposal` |

**Proposed decisions** (recommendations only — not approved, not implemented).

| ID | Proposal | Rationale |
|---|---|---|
| ADR-P1 | Document single-worker deployment explicitly, or replace cache-backed reads with database-backed reads | Removes §5 correctness cliff; ADR 0001 keeps the cache temporary, so the cleanup is still open |
| ADR-P2 | Add card ownership or workspace scoping | **Declined by N-7 decision 1**; revisit only with instructor approval |
| ADR-P3 | Add TLS termination plus a documented trusted-proxy contract if the API leaves localhost | Protects tokens in transit; enables log/spoofing correctness |
| ADR-P4 | Add token rotation or a shorter TTL with refresh | Limits leaked-token lifetime |
| ADR-P5 | Log assistant exceptions with `logger.exception` and audit card/comment mutations | Mutation audit closed by M-13 Build C (`card.created`, `card.updated`, `comment.created`); assistant tracebacks and the AI `429` audit remain open parts of the A09/A10 gaps in §12 |
| ADR-P6 | Introduce hash-pinned lock file and SBOM beside `pip-audit` | Reproducible, verifiable builds |
| ADR-P7 | Extend `docs/adr/` beyond ADR 0001 to the remaining feature slices and the PostgreSQL cutover | ADR 0001 now exists; the other slices and the cutover still have no record |

---

## 15. Quality attributes

**Security.** Confidentiality and integrity controls are now layered:
authentication at the edge, RBAC on destructive routes, bounded inputs
(including visually empty characters since N-4), per-user quotas, safe logging
configured at startup since N-1, and generic error bodies for the AI paths since
N-2. Weakest links are transport, at-rest encryption and ownership granularity.
Availability is protected against accidental cost overrun by quotas and PDF caps,
and against credential guessing by two login buckets — the per-(IP, username)
limit plus the N-3 aggregate per-IP limit — but both are per-host, so flooding a
single-worker instance or a widely shared NAT address is still not addressed.

**Maintainability.** Modules have clear single responsibilities and Pydantic
models act as the contract. Cards now has an explicit Router → Service →
Repository boundary with downward-only imports (ADR 0001), but that layering is
enforced by convention and tests rather than by a container: the comment,
PRD and assistant routes still call `database` directly, cache state is global,
and startup still calls `initialize_database` rather than running migrations.
Alembic provides a SQLite baseline and offline PostgreSQL SQL, the SQL execution
seam is dialect-aware, PostgreSQL connectivity has an explicit psycopg path,
and an offline-tested data-migration command exists, but there is no automatic
migration or cutover. Tests are
organized by feature and share an isolated-database fixture, which keeps them
fast and independent; manual operator checks live under `scripts/` and are
excluded from collection (§11).

**Reliability.** Persistence is write-through and transactional for deletes,
ID allocation is atomic inside the insert transaction, and counters are seeded
defensively. Failure modes are explicit (`413`, `422`, `503`, `429`), and
unexpected assistant or PRD model failures now produce a generic `503` with an
audit event instead of a raw `500`, though without a recorded traceback. The
cache still assumes one process; SQLite serializes writers, but there is no
cross-process invalidation, retry or backoff around LLM/OCR calls beyond model
fallback in `llm.py`. An unhandled exception no longer leaves operators with
only Starlette's generic response: the M-13 Build A catch-all records the
traceback in the internal log, emits one audit event and returns the fixed
sanitized 500.

---

## 16. Future options (not implemented)

- **PostgreSQL runtime: implemented and rehearsal-verified; production cutover
  NOT approved or performed.** The
  completed preparation is configuration (`DATABASE_URL` parsing with SQLite
  default and fail-fast validation), dialect-neutral SQL execution, an opt-in
  psycopg connection/row adapter (`app/sql.py`, `app/postgres_adapter.py`), the
  Alembic baseline `0001_initial` with SQLite online migrations and PostgreSQL
  offline DDL only, a read-only PostgreSQL startup preflight
  (`database.preflight_postgres`) that refuses to boot against a database
  without the required tables or the application's head revision
  (`0007_agent_operation_intent_hardening`), concurrency
  safeguards (atomic counter allocation,
  quota/login UPSERTs, SQLite `BEGIN IMMEDIATE`, PostgreSQL advisory-lock and
  composite-key branches), and the
  `python -m app.data_migration` tooling. The runtime path has been verified
  live against the disposable `cards_api_test` rehearsal database by the
  opt-in `tests/test_postgres_live*` suites (24 tests, skipped in ordinary
  runs and in CI). What a production cutover still requires before it can be
  approved or performed: a decision on enabling online Alembic PostgreSQL
  migrations or accepting the reviewed offline-SQL workflow, an automated or
  formally recorded live run of the data-migration command against a
  production-sized backup, pooling/timeout and capacity decisions for the
  per-operation connection model, a documented backup/restore and
  rollback-after-activation plan, and a rehearsed maintenance window.
  Rehearsal results are not cutover evidence. SQLite remains the default and
  the database the deployed application runs on. See
  `docs/adr/0001-router-service-repository.md`
  for the strategy and `docs/sqlite-to-postgres-data-migration.md` for the
  procedure, guarantees, rollback and remaining cutover steps.
- Per-card ownership or multi-tenant scoping (declined by N-7 decision 1;
  revisit only with instructor approval).
- Token rotation, shorter TTLs, MFA, account lifecycle endpoints.
- Log shipping, retention policy and alerting on `auth.*` and `authz.denied`.
- Hash-pinned lock file, SBOM and scheduled dependency auditing.
- Optional: serve the frontend from the API so response headers and CSP cover
  it, rather than relying on the host.

---

## 17. Verification notes

- Sections §1–§16 are analysis. The N-7 alignment updated `spec.md`,
  `README.md`, and this file only; no application code, test, dependency, or
  configuration file was modified.
- Statements marked *Confirmed* were read in the cited files. Behaviour is
  exercised by `tests/test_auth.py`, `tests/test_security_audit_log.py`,
  `tests/test_security_headers.py`, `tests/test_unhandled_exception_handling.py`,
  `tests/test_ai_limits.py`,
  `tests/test_prd_preview.py`, `tests/test_persistence.py`,
  `tests/test_assistant.py`, `tests/test_cards.py`,
  `tests/test_cards_router.py`, `tests/test_cards_service.py`,
  `tests/test_cards_repository.py`, `tests/test_state_extraction.py`,
  `tests/test_comments_assignment.py`, `tests/test_blank_text_validation.py`,
  `tests/test_persian_search.py`, `tests/test_repo_hygiene.py`,
  `tests/test_database_config.py`, `tests/test_sql_execution.py`,
  `tests/test_postgres_adapter.py`, `tests/test_postgres_sql_compat.py`,
  `tests/test_postgres_preflight.py`, `tests/test_postgres_live_preflight.py`,
  `tests/test_alembic_schema.py`, `tests/test_alembic_postgres.py`,
  `tests/test_agent_role.py`, `tests/test_agent_authorization.py`,
  `tests/test_assignee_identity.py`, `tests/test_my_cards.py`,
  `tests/test_concurrency_safety.py` and `tests/test_data_migration.py`. An
  earlier revision recorded a `pytest tests` run of 359 passed after the N-3
  and N-4 fixes; this documentation update did not run the suite, so that figure
  is historical and is not treated as evidence for the newer
  PostgreSQL/Alembic tests.
- §12 now uses the official OWASP Top 10:2025 category IDs, names and order.
  Those identifiers were verified independently against the published 2025 list
  outside this session; this revision did not itself access the OWASP site, and
  the earlier "mapping unverified" caveat is withdrawn accordingly.
- Code citations are given by symbol (`module:function` or constant name) rather
  than line number, because the N-1 to N-4 fixes moved line ranges in
  `app/auth.py`, `app/models.py`, `app/main.py`, `assistant_service.py` and
  `architecture.md` itself. Line ranges in §2 to §5 and §10 that predate those
  fixes should be read as approximate.
- N-7 replaced `spec.md`'s open product decisions with six confirmed policies,
  documented bootstrap and operator-managed member onboarding in `README.md`,
  and recorded the policies in §7, §12 (A01), §13, §14, and §16. No endpoints,
  roles, ownership fields, or workflow transitions were added. Because the
  change is documentation-only, no test run is implied by it.
- The prior revision aligned §1–§16 with ADR 0001 and the PostgreSQL/Alembic
  preparation commits; at that time it was documentation-only. This pass
  additionally corrects the PostgreSQL preflight remediation strings in
  `database.py` (which previously recommended `python -m alembic upgrade head`
  for PostgreSQL although online PostgreSQL migrations are disabled), the
  historical-cache wording in `app/state.py`, `app/cards/service.py`, and
  `app/main.py`, and the stale implementation-status claims across
  `README.md`, `architecture.md`, `spec.md`, `TEST_PLAN.md`, `AGENTS.md`,
  `docs/sqlite-to-postgres-data-migration.md`, and ADR 0001.
- No SQL statement, transaction boundary, repository behaviour, API contract,
  validation rule, security control, database schema, migration, dependency,
  `.env`, or runtime `DATABASE_URL` was changed; no online PostgreSQL migration
  was enabled and no cutover was performed. The preflight change is message
  text only, so the existing preflight tests still drive it. Focused
  verification run: `pytest` on the preflight, backend-config, SQL, adapter,
  Alembic, data-migration, live-guard, Batch D1–D5, cross-worker, concurrency,
  event-loop and Cards service/repository modules → 320 passed, 24 skipped
  (the 24 are the opt-in live PostgreSQL modules, skipped without a
  `cards_api_test` server), 0 failed. Rehearsal and local results are not
  treated as production-cutover evidence.
- M-13 Build A added the catch-all `Exception` handler in
  `app/main.py:create_app`, registered on every `create_app` build: a fixed
  generic JSON 500 (`INTERNAL_ERROR_DETAIL`), the security headers attached in
  the handler (`app/main.py:_unhandled_error_headers`) because Starlette renders
  that response outside the middleware stack, one `request.unhandled_error`
  audit event carrying only the exception's type name, and an internal
  `logger.exception` traceback on the `app.main` logger. It changed no endpoint,
  status code, response detail, validation rule, schema, dependency or
  configuration; every previously handled error path (401/403/404/409/413/422/
  429/503) is untouched. The new `tests/test_unhandled_exception_handling.py`
  (8 tests) reproduced the pre-fix failure modes — verified red against the
  committed tree (bare header-less 500, zero audit events, no logged traceback)
  and green after the fix. Focused regression run (security headers, security
  audit log, PRD preview, assistant, AI limits, auth, cards API/router/service,
  comments/assignment, event loop, repo hygiene): 253 passed, 0 failed. Full
  default suite: 827 passed, 24 skipped (the opt-in live PostgreSQL modules),
  0 failed. Of the follow-ups, the three `preview_prd` `detail=str(error)`
  leaks are closed by M-13 Build B below; the `reload_storage_from_db` guard
  and the AI quota `429` audit remain open, while Build C has since closed the
  mutation-audit part of that follow-up (see the M-13 Build C bullet below).
- M-13 Build B sanitized the three `detail=str(error)`
  handlers in `app/main.py:preview_prd`: the `pdf_page_count` `ValueError`
  (400) and breakdown `ValueError` (422) paths only echo a message when it is
  an explicitly specified string from the new `PRD_VALIDATION_DETAILS`
  allow-list, the `PdfLimitError` (413) path only rebuilds its message from
  the two fixed page/text-limit templates, and any other exception text —
  including `pydantic.ValidationError` field paths — is replaced by
  `PRD_INVALID_PDF_DETAIL`, `PRD_LIMIT_ERROR_DETAIL` or
  `PRD_PROCESSING_ERROR_DETAIL`. Each such unexpected fall-back reuses the
  Build A conventions: an internal `logger.exception` traceback on
  `app.main` and exactly one `ai.prd.unexpected_failure` audit event carrying
  only `type(error).__name__`; because the handler raises an
  `HTTPException`, the catch-all stays silent and nothing is double-audited.
  No status code, no established error string, no quota accounting, no
  duplicate detection and no success-path behavior changed. The only contract
  change is that invalid generated drafts (422) no longer disclose raw
  pydantic validation text, so the `cards.0` assertion in
  `tests/test_prd_preview.py::test_invalid_generated_drafts_return_422`
  became a sanitized-detail assertion. The new
  `tests/test_prd_preview_error_sanitization.py` (17 tests) proved the leaks
  red against the committed tree (the same DB path, SQL statement and key
  fragment appeared in the 400, 413 and 422 bodies) and is green after the
  fix. Focused runs: sanitization + PRD preview + unhandled exceptions 40
  passed; AI limits, security headers, security audit log, event loop,
  DB-backed AI context, auth and assistant 142 passed; 0 failed in both.
  Full default suite: 844 passed, 24 skipped (the opt-in live PostgreSQL
  modules), 0 failed.
- M-13 Build C completed the card mutation audit logging.
  `app/cards/router.py:create_card` now emits exactly one `card.created` event
  per successful `POST /cards`, `app/cards/router.py:update_card` one
  `card.updated` event per successful `PATCH /cards/{card_id}` — with
  `fields_changed` (names only) and, on a real transition, `status_changed:
  true` plus `from_status`/`to_status`, so a move is recorded once and never
  duplicated as an update plus a separate move event — and
  `app/main.py:create_comment` one `comment.created` event per successfully
  persisted comment. Each event carries the authenticated actor ID (usernames
  stay out), the action, the matched route template, the status and the
  relevant card ID (plus the comment ID), and is emitted only after the write
  committed, so failures keep being audited solely by their existing paths and
  nothing is double-audited. Titles, descriptions, assignees, comment text,
  tokens and passwords never enter an audit payload. The locked transaction in
  the service/repository is the sole authority on both the write and the
  audited status pre-image (see the follow-up bullet below), and an absent
  card still answers the
  existing 404 through the unchanged path. No endpoint, status code, response
  body, validation rule, authorization dependency, SQL statement, transaction
  boundary, schema, migration, dependency or configuration changed. The seven
  new tests in `tests/test_security_audit_log.py` proved the gap red against
  the committed tree (six failed with zero mutation events; the negative
  404-comment guard passed) and are green after the fix. Focused runs: the
  security audit log suite 21 passed; cards API/router/service,
  comments/assignment, DB-backed comments/card writes, state extraction,
  unhandled exceptions, auth, security headers 199 passed; AI limits, PRD
  preview, PRD sanitization, assistant, blank text, event loop, cross-worker,
  concurrency, persistence, repo hygiene 242 passed; 0 failed in all three.
  Full default suite: 851 passed, 24 skipped (the opt-in live PostgreSQL
  modules), 0 failed. Still open from the original Build C follow-up: the AI
  quota `429` audit, failed-mutation audit events, and the
  `reload_storage_from_db` guard.
- M-13 Build C follow-up (this revision) closed a stale-read risk in the
  Build C audit metadata. The update handler had pre-read the persisted status
  through a separate `SELECT` outside the `BEGIN IMMEDIATE` write transaction,
  so an independent connection committing `spec -> ready` between that read
  and the update could leave the response and the database correct while the
  `card.updated` event (a) attributed the other worker's transition to this
  actor, recording `status_changed: true` for a request whose own write was a
  committed no-op, or (b) named a stale `from_status` for the transition it
  actually committed. `app/cards/service.py:update_card` now takes an optional
  keyword-only `previous_values` mapping filled by the existing transform
  inside the same locked transaction, and
  `app/cards/router.py:update_card` no longer pre-reads the card at all,
  deriving `status_changed`/`from_status` from that in-transaction pre-image:
  one fewer `SELECT` per audited PATCH, with API behavior, status codes, error
  paths, event shape, transaction semantics and authorization dependencies
  unchanged. The two new regression tests in
  `tests/test_security_audit_log.py` drive a repository-level competing commit
  between the request's read point and its update transaction and proved both
  mislabels red against the pre-fix tree (a fabricated `spec -> ready` event
  for a no-op write, and a stale `spec` source for a committed `ready ->
  in_progress` move), then went green. Focused runs: security audit log, cards
  service/router/API and DB-backed card writes 97 passed; cross-worker,
  concurrency, comments/assignment, state extraction, unhandled exceptions and
  auth 114 passed; 0 failed in both.

---

## 18. Agent role and authorization (Batch A foundation + Batch D enforcement)

- **What was added (Batch A).** An `agent` account role, requested by the 9 December
  2026 review ("Add agent accounts (a role that cannot approve or move to
  `done`), make the assignee a user or agent ID, and add a `?assignee=`
  filter for 'My cards'"). Batch A introduced the role across the schema and
  validation layers: the SQLite bootstrap DDL CHECK
  (`database.initialize_database`), a new Alembic revision
  `0002_agent_role` on top of the untouched `0001_initial` baseline
  (copy/swap/rename table rebuild on SQLite, named `users_role_check`
  drop-and-re-add on PostgreSQL), the `USER_ROLES`/`validate_row` layer of
  `app/data_migration.spec`, and the two revision constants that the
  drift-guard tests pin to the head (`database.POSTGRES_BASELINE_REVISION`,
  `spec.EXPECTED_ALEMBIC_REVISION`).
- **What Batch D enforces.** `app/models.py:AGENT_FORBIDDEN_TRANSITIONS`
  names the two denied pairs — `(spec, ready)` (a human approves the spec)
  and `(review, done)` (the builder never validates). The service applies
  it inside the same locked transaction that validates the transition
  (`app/cards/service.py:_validated_update`, reached only via
  `update_card(actor=...)` from `app/cards/router.py:update_card`), so the
  decision uses the committed status, a rejection rolls the whole UPDATE
  back, mixed-field PATCHes are denied atomically, and there is exactly
  one card-write path for any client (direct PATCH or the assistant
  confirmation alike). The router maps the new `ForbiddenTransition`
  domain error to `403` with the fixed detail string and emits one
  `authz.denied` event (`reason=agent_forbidden_transition`, actor ID,
  card ID and the two enum values only), never a `card.updated` success
  event. `404`/`409`/`422`/`401` precedence is unchanged: skipped and
  backward moves stay `409` for agents; current-status no-ops stay `200`.
  `ready → in_progress` and `in_progress → review` remain agent-permitted
  (the doing-work moves). Human roles keep the full N7-2 surface; Batch D
  imposes no independent-approval rule on humans.
- **Remaining limits (after Batches B, C and E1–E4, still open).** Agents still
  have the member-level surface on everything else — field edits, assignment
  of any card (by name or by `assignee_id` since §19), comments,
  assistant, PRD preview — because the agent-touches-only-its-own-cards
  policy remains an open instructor decision. The board UI role handling,
  My Cards toggle, identity-assignment controls and agent-aware Next Stage
  visibility are delivered in Batches E1–E4 (§21), pending a browser
  acceptance pass. **Safety gate stands: no real agent accounts provisioned
  and no agent credentials issued outside isolated tests until the identity
  bundle is reviewed and a browser acceptance pass is recorded.**
- **Compatibility.** The revision is additive and rewrites no rows: user
  IDs, usernames, scrypt hashes, roles, sessions, tokens, cards, comments
  and legacy free-text assignees survive `upgrade → downgrade → upgrade`
  (pinned by `tests/test_agent_role.py`). A SQLite database created before
  Batch A keeps the two-role CHECK until an operator runs the reviewed
  `0002_agent_role` upgrade (and, for card reads, the `0003_assignee_identity`
  upgrade); the Agent Runner chain `0004_agent_runs` through
  `0007_agent_operation_intent_hardening` adds the claim, lifecycle and
  operation-intent tables. Startup never migrates. The downgrade fails
  while any `agent` row exists, which is the intended fail-closed
  behavior. A PostgreSQL target must be prepared through the current head
  `0007_agent_operation_intent_hardening` (reviewed offline SQL with operator
  approval) before this build will boot or accept a data migration against it;
  no production cutover is implied.
- **Evidence.** `tests/test_agent_role.py` and
  `tests/test_agent_authorization.py` were each written failing-first and
  then made green (Batch D red proof: an agent PATCH `spec → ready`
  answered `200` and logged a successful `card.updated` event; after the
  fix it answers `403` with exactly one `authz.denied` event). The OpenAPI
  contract test pins the new `PATCH` `403` response description.

---

## 19. Identity-linked assignment (Batch B)

- **What was added.** Alembic revision `0003_assignee_identity` (revising
  `0002_agent_role`; no earlier revision edited) adds nullable
  `cards.assignee_id INTEGER REFERENCES users(id)`: a raw
  `ALTER TABLE ... ADD COLUMN ... REFERENCES` statement on SQLite (SQLite
  cannot add a table-level FK afterwards; the statement mirrors the
  bootstrap DDL byte-for-shape so the parity signature test holds) and a
  named `cards_assignee_id_fkey` constraint on PostgreSQL (offline SQL
  only; online PG migrations stay disabled). Both revision constants move
  to the new head (`POSTGRES_BASELINE_REVISION`,
  `EXPECTED_ALEMBIC_REVISION`); the preflight therefore requires PG
  targets prepared through head before this build boots — databases from
  before Batch B lack the column the runtime reads, so the operator
  upgrade to head is mandatory, not optional.
- **API surface.** `assignee_id` is additive on
  `CardCreate`/`CardUpdate`/`CardRead`; the legacy `assignee` free-text
  field, its validation, and its stored values are untouched. Exclusivity
  is model-enforced (both non-null → 422) and service-normalized
  (setting one clears the other; each explicit null clears its own).
  Non-positive ids are 422 via the field constraint. Unknown ids answer
  the fixed 422 detail; inside the locked write transaction the foreign
  key is the authority, and the repository translates a race-time FK
  violation into the same sanitized domain error (never a 500) while the
  transaction rolls back, leaving the card exactly as it was.
- **What stayed stable.** The Board Assistant and PRD duplicate-check
  context rows are explicitly projected to the five keys
  (`repository.list_cards_for_ai_context`) so no internal identifier
  enters a model prompt and the AI input contract does not drift with the
  card schema. The M-13 audit path is unchanged: `fields_changed` may now
  list the `assignee_id` key name (never a value), and the in-transaction
  pre-image capture is preserved. Batch D enforcement is unaffected: the
  role gate still runs inside the same transaction, and agent-denied
  transitions remain 403.
- **Data preservation.** Upgrade, downgrade-to-0002, and re-upgrade keep
  every card row, legacy `assignee` text, user, session, counter, and
  comment value (pinned by `tests/test_assignee_identity.py` against
  disposable databases). Dangling references cannot exist: the FK refuses
  both unknown ids and deletion of a referenced user while rows point at
  it (fail-closed), which the operator docs note as a
  user-lifecycle constraint (no user-delete endpoint exists).
- **Unresolved decisions (not invented here).** Whether an agent may edit
  or move only cards assigned to it; whether a human assignee or the
  admin must confirm moving `in_progress → review`; `/users` visibility and
  a username-based assignment picker (the E3 controls accept a typed account
  ID or the verified "Assign to me" identity; a directory-backed picker stays
  unbuilt). The `?assignee=` filter and `/auth/me` were delivered in Batch C
  (§20); frontend identity assignment controls were delivered in E3 (§21).
  These remaining items stay instructor decisions per the December report's
  open questions.

---

## 20. My Cards filter and current-user identity (Batch C)

- **What was added.** Two backend capabilities, no schema change:
  - `GET /cards?assignee=<id>` — an optional positive-integer query
    parameter (`fastapi.Query(default=None, ge=1)`) that filters by the
    Batch B `cards.assignee_id` column. The repository adds
    `list_cards_by_assignee(assignee_id)` (a dialect-neutral `?`-placeholder
    `SELECT ... WHERE assignee_id = ? ORDER BY id`), reached through
    `service.list_cards(assignee_id=...)`; `None` keeps the original
    unfiltered query path untouched. The filter matches the identity
    reference only — it never matches the legacy free-text `assignee` — and
    unknown ids return `200 []` (a listing, not an existence probe, so there
    is no account-enumeration signal and no 404). Non-integer, zero,
    negative, or empty values produce the standard FastAPI 422. Any
    signed-in user may query any id: the shared board has no per-user ACL
    (N7-1/N7-2 stand; no agent-ownership policy was invented here).
  - `GET /auth/me` — returns the caller's `{id, username, role}` from the
    `MeResponse` model. The values come only from the existing
    `get_current_user` session join; the route takes no identity input and
    ignores any client-supplied `id`/`username`/`role` parameters, so a
    token cannot claim a different identity. It is narrower than the
    still-unapproved `GET /users`: it exposes only the calling session.
- **Contracts preserved.** `POST /auth/login` response keys are unchanged;
  the OpenAPI document gained exactly the optional `assignee` query
  parameter and the `/auth/me` operation (+`MeResponse` schema), asserted in
  `tests/test_my_cards.py`; the cards OpenAPI method-set pin in
  `tests/test_cards_router.py` still holds (the new parameter is a query
  field, not a method). `test_auth.py` `PROTECTED_REQUESTS` now includes
  `GET /auth/me`, so its 401-with-`WWW-Authenticate` behavior is locked.
  Batch B assignment validation and Batch D agent transition denials are
  re-pinned by `tests/test_my_cards.py` and stay green.
- **What was deliberately NOT done here.** No database change or Alembic
  revision, no `GET /users`, no frontend "My Cards" toggle or role-aware
  assignment picker (delivered later in Batches E1–E4, §21), no agent
  ownership/assignment-scoping rule, and no new
  status or human approval change. PostgreSQL compatibility is proven only
  through the dialect-neutral `?`-placeholder translation (pinned without a
  live server); the filtered read reaches PostgreSQL through
  `app.sql.execute` exactly like the existing card queries.

---

## 21. Frontend identity integration (Batches E1–E4)

- **Scope.** E1–E4 change only the vanilla-JS board UI: E1 represents the
  three backend roles and derives identity from the server; E2 adds the My
  Cards toggle; E3 adds identity-based assignment controls; E4 adds
  agent-aware next-stage visibility mirroring (never replacing) the
  server's Batch D rules. No backend route, schema, migration, or contract
  changed in any E step; a `GET /users` directory/picker remains an open
  decision and is not built.
- **Tested pure layer.** `frontend/ui-logic.js` defines `CardsUi`
  (`normalizeSession`, `sessionIsValid`, `meHydrationNeeded`,
  `applyMeIdentity`, `sanitizeDetail`, `myCardsRequestPlan`,
  `boardStatusMessage`, `parseAccountId`, `assignmentSavePlan`,
  `assignToMePlan`, `assignmentClearPlan`, `assignmentDisplay`) as DOM-free,
  network-free functions.
  It is loaded before `app.js` as a classic script (attaching the
  `CardsUi` global) and is `require`-able from Node so the built-in test
  runner (`node --test scripts/frontend-logic.test.mjs`) covers it with no
  bundler, `package.json`, framework, or new dependency. The suite was
  written failing-first (module absent) and then made green (56 pass).
- **Role model.** `CardsUi.VALID_ROLES` mirrors the backend
  `users.role` CHECK (`admin`, `member`, `agent`); the old UI hard-rejected
  `agent`, so an agent could not restore a session. Enforcement of the
  Batch D transition rules stays entirely server-side; the UI change only
  lets an agent session load.
- **Authoritative identity.** `readSession` normalizes the stored session
  (a malformed cached `id` is dropped rather than invalidating the session,
  and legacy id-less sessions stay valid). `hydrateIdentity` calls
  `GET /auth/me` after login and when restoring a session that lacks a
  server-derived id, and `applyMeIdentity` lets the server response
  overwrite the cached `username`/`role` while never touching the bearer
  token. No client-supplied value is trusted for identity.
- **Unauthorized handling preserved.** `GET /auth/me` goes through
  `apiFetch`; a `401` triggers the existing `handleUnauthorized` path
  (clear session, show login). On a network/`/auth/me` failure that is not
  a `401`, the stored session is left usable so the board still loads as
  before; the login contract and admin/member behavior are unchanged.
- **Sanitized errors.** The `403` branch of `apiFetch` now surfaces the
  backend's own detail (for example "Agents cannot approve specs or move
  cards to done") instead of a fixed string, passed through
  `CardsUi.sanitizeDetail` which strips control characters and bounds
  length. Displayed only via `alert`/`textContent` (never `innerHTML`), so
  it stays consistent with the A05/XSS convention; nothing new is leaked
  because the detail is already a sanitized API response field.
- **Cache versioning.** `frontend/index.html` loads `ui-logic.js` before
  `app.js`; the version queries now stand at `style.css?v=3`,
  `ui-logic.js?v=5`, `app.js?v=8` after B1.3.
- **Not verified here.** No browser-level execution was run (the December
  review notes the project has zero frontend/e2e tests); E1–E4 correctness
  is established through the Node-tested pure helpers (56 tests) plus
  syntax checks of `ui-logic.js` and `app.js`. A combined browser
  acceptance pass (login as each role, My Cards toggle, assign by ID,
  assign-to-me, remove, invalid id, agent next-stage visibility, expired
  session, offline restore) has not been performed and remains owed
  before the E batch is considered visually verified.
- **E2 (My Cards toggle).** `frontend/index.html` adds an accessible
  checkbox (`label`+`input`, session bar) and a `role=status` /
  `aria-live=polite` line above the board grid (kept outside the CSS grid
  so the five columns are unaffected); `style.css` adds the two matching
  style blocks. `frontend/ui-logic.js` gains two pure, Node-tested
  helpers: `myCardsRequestPlan(session, enabled)` — toggle off yields the
  unchanged `GET /cards`; toggle on yields
  `GET /cards?assignee=<verified id>` or `unavailable`, with the id read
  only from a `normalizeSession`-cleaned session (ids exist there only
  after a successful `/auth/me`, so typed/unverified values can never
  drive the filter) — and `boardStatusMessage(plan, count)` producing
  plain, markup-free status text (count line, distinct empty state,
  explicit sign-in-again error; invalid counts never render NaN).
  `app.js` keeps one in-memory toggle state (default off, never
  persisted, reset on login and logout) and resolves it centrally inside
  `loadCards()`, so all existing refresh call sites keep working filtered
  or unfiltered without changes; when the verified id is unavailable the
  toggle reverts and the honest full board loads under a one-shot visible
  error instead of falsely claiming the filter is active. Cache versions
  bumped (`ui-logic.js?v=2`, `app.js?v=5`).
- **E3 (identity assignment controls).** The details modal gains an
  "Assign by account ID" number input, an "Assign to me" button, and a
  `role="alert"` inline error region (`aria-live="assertive"`); the
  free-text name field and its exact behaviour are retained. All decisions
  live in the Node-tested planners: `assignmentSavePlan` never emits a
  payload carrying both `assignee` and `assignee_id` (both-filled is a
  local conflict message; a dirty-but-invalid id is a local error — the
  UI therefore cannot produce the request the Batch B API rejects with
  422, and relies on the server's switching semantics — setting one
  representation clears the other — rather than reimplementing them),
  `assignToMePlan` accepts only the strict numeric id produced by
  `/auth/me`, and `assignmentClearPlan` nulls only the active
  representation (`assignee_id: null` for identity rows, `assignee: null`
  for legacy rows; identity wins defensively on inconsistent rows).
  `assignmentDisplay` shows identity rows as `Account #N` (+ `(you)` for
  the viewer, + a quoted legacy note on inconsistent rows) — **no username
  is invented**, since no user-directory endpoint exists — and legacy
  rows verbatim, assigned via `textContent` only (XSS convention kept;
  the test suite pins exact-text preservation including Persian). On a
  non-OK PATCH the sanitized server detail (`readApiError` +
  `sanitizeDetail`) is shown inline and the card modal/board are left
  untouched; success refreshes through the E2 filter-aware `loadCards()`
  so a reassignment moves cards in/out of the filtered view correctly.
  No create/edit/comment/PRD/assistant flow was modified; agents keep the
  same server-enforced permissions. Versions bumped
  (`ui-logic.js?v=3`, `app.js?v=6`, `style.css?v=2`).
- **E4 (agent-aware status controls).** `CardsUi.nextStageAction(role,
  status)` returns `{visible, nextStatus, terminal, blocked, message}`
  mirroring the server map plus the Batch D denials: `agent` hides (and is
  guarded against clicking) `spec → ready` and `review → done` while
  keeping `ready → in_progress` and `in_progress → review`; `member`/
  `admin` keep every existing move; `done` and unknown statuses preserve
  the existing "cannot move" behavior for all roles; an unrecognized/
  absent role shows no action. `showCardDetails` applies it per card
  (button `hidden` + explanatory `title`), and the click handler re-runs
  the decision as defense in depth, replacing the old `stages` index
  arithmetic with the helper's `nextStatus`. **Visibility is information,
  never the control**: the backend still answers every forbidden move with
  403, whose sanitized detail is displayed through the E1 `apiFetch`
  path. Blocked messages name only the human approval/completion rule —
  tested never to mention assignment or card ownership, which remains an
  unresolved instructor decision. Versions bumped
  (`ui-logic.js?v=4`, `app.js?v=7`).
- **B1.3 (PRD duplicate hints in preview).** The PRD preview draft cards now
  render the API's advisory `duplicate_matches` as a warning notice
  ("Possible duplicate — review before adding") listing each matched card
  title and similarity score (two decimals, e.g. `0.87`). The pure helper
  `CardsUi.duplicateMatchesView` in `frontend/ui-logic.js` (Node-tested in
  `scripts/frontend-logic.test.mjs`) turns missing/empty/malformed input into
  `null` so nothing is rendered, strips unusable entries, omits a non-finite
  score, and returns only plain strings. `app.js` builds the notice elements
  with `textContent` and `dir="auto"` (never `innerHTML`), preserving Persian
  and English titles. The notice is informational only: drafts are still
  selectable, "Select All", the add confirmation and add-to-board flow are
  unchanged, and no card is auto-unchecked, rejected, or skipped. Versions
  bumped (`ui-logic.js?v=5`, `app.js?v=8`, `style.css?v=3`).

---

## 22. Agent Runner contracts and persistence (C1–C8, non-executable)

The `feature/agent-runner` branch contains the Agent Runner contract and
persistence layer recorded in ADRs 0002–0012. It is **not** an execution
runtime: `AgentRunner` remains disabled by default and every execution request
is refused before side effects.

- **C1 — contract and claim persistence.** `app/agent_runner.py` holds the
  disabled-by-default configuration/refusal boundary (`AGENT_RUNNER_ENABLED`
  unset/blank is disabled, explicit false values keep it disabled, invalid
  values raise `AgentRunnerConfigurationError`, and even `true` raises
  `AgentRunnerUnavailableError` because no executor exists) and the pure C1b
  request/approval lifecycle; every refusal emits one sanitized
  `agent_runner.execution.denied` audit event. C1d adds the non-executable
  Agent Run claim/lease/fencing service and repository
  (`app/agent_runs/service.py`, `repository.py`) backed by migration
  `0004_agent_runs` (`agent_runs`, `agent_run_events`).
- **C2 — Worker selection/claim.** `app/agent_runs/worker.py` implements
  bounded deterministic Ready-card candidate selection and assignment-scoped
  atomic claiming with idempotency and explicit stale-lease recovery. It
  starts no worker loop, scheduler or dispatcher and exposes no route.
- **C3 — trust prototype and isolation policy.** `app/agent_runs/trust.py`
  implements an in-memory prototype `WorkerIdentityAuthority` (issuance,
  verification, expiry, revocation, rotation and sealed
  `trust.WorkerPrincipal`); `app/agent_runs/isolation.py` validates workspace,
  container, network, credential-placement, fencing and cleanup policies.
  These are pure policy/validation boundaries, not production authentication
  or sandbox enforcement.
- **C4–C5 — execution lifecycle contract and persistence.**
  `app/agent_runs/lifecycle.py` defines the deterministic non-executable
  lifecycle state machine, and `app/agent_runs/lifecycle_persistence.py`
  persists it with migration `0005_agent_lifecycle_persistence`
  (`agent_run_lifecycle`, `agent_run_lifecycle_transitions`), optimistic
  concurrency, idempotency and append-only sanitized audit records.
- **C6–C7 — operation intent and schema hardening.**
  `app/agent_runs/operation_intent.py` persists durable operation intents,
  canonical request fingerprints, outcomes and sealed reconciliation evidence
  via migration `0006_agent_operation_intent`
  (`agent_run_operation_intents`, `agent_run_operation_intent_events`).
  Migration `0007_agent_operation_intent_hardening` closes the reason and
  64-hex fingerprint CHECK constraints without rewriting existing rows.
- **C8 — Worker credential admission prototype.** `worker.admit_worker_credential`
  is a pure verification/admission gate that accepts an explicitly supplied
  in-memory `trust.WorkerIdentityAuthority` and credential, requires a known
  Worker scope, optionally binds the expected Worker ID, and returns only a
  sealed `trust.WorkerPrincipal` or a sanitized failure. It is a
  prototype/in-process verification boundary: credentials and authority state
  are in-memory only, `worker.resolve_worker_principal` remains fail-closed,
  and no production trust anchor, credential issuance/provisioning,
  revocation store or Worker authentication service exists.

**Not implemented:** real Worker execution, container/sandbox isolation
enforcement, worktree creation, branch/commit/push Git delivery, pull-request
creation, network enforcement, credential provisioning, Worker loop,
scheduler, dispatcher, heartbeat/renewal runtime, Agent Runner HTTP route and
production trust anchor. No real Worker credentials exist and none may be
provisioned. The five-stage human card workflow, API, frontend and existing
`agent` account role are unchanged by this branch's contract/persistence
work.
