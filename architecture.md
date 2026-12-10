# Architecture & Security Review — Cards Board

Project: FastAPI + SQLite Cards Board with Board Assistant, PRD preview, and a
vanilla-JS frontend.

**Document status:** revised against the current tree after milestones M-1
through M-12, the instructor findings N-1 through N-4, and the N-7
documentation alignment. The six product policies reviewed in N-7 are recorded
as confirmed in `spec.md` and in §7 and §14 below. Everything labelled
*Implemented* below exists in the code cited. Anything labelled *Proposed* is a
recommendation and is **not** implemented. `spec.md` remains the behaviour
contract; the N-7 alignment changed its decision record, not its behavioural
rules.

**Basis:** `app/main.py`, `app/auth.py`, `app/security_logging.py`,
`app/models.py`, `database.py`, `importer.py`, `prd_service.py`,
`assistant_service.py`, `llm.py`, `embeddings.py`, `schemas.py`,
`frontend/app.js`, `frontend/index.html`, `scripts/`, `requirements.txt`,
`pytest.ini`, `tests/`, `.github/workflows/tests.yml`,
`README.md`, `.gitignore`.

**Legends.** Status: *Implemented* (control present in code and exercised by a
named test), *Partial* (control present with a known limitation), *Open* (no
control). Evidence: *Confirmed* (read in the cited file during this review).
References are given by function or symbol name, because line numbers drift with
every fix; a green test suite is never by itself evidence of complete coverage.

---

## 1. Executive summary

The system is a layered monolith: a FastAPI HTTP layer, Pydantic request/response
models, function-style service modules, and a SQLite store fronted by an
in-memory cache. Authentication, role-based authorization, scrypt password
hashing, opaque bearer-token sessions, login lockouts, per-user AI quotas,
structured security audit events, security headers, environment separation and
CI dependency auditing are all implemented.

The material residual risks are: authorization is role-only with no per-card
ownership (confirmed by N-7 decision 1); transport is plain HTTP and SQLite is
unencrypted on the local disk; the in-memory cache and ID counters assume a
single API process; and audit events are emitted but not shipped, retained or
alerted on.

---

## 2. Architecture style and module boundaries

| Module | Responsibility | Key references |
|---|---|---|
| `app/main.py` | App factory, environment selection, middleware, CORS, routes, quotas | `create_app` 129-169, headers 85-95/142-155, routes 230-631 |
| `app/auth.py` | Password hashing, token issue/verify, login/logout, role dependency, bootstrap admin | 19-38, 55-165, 168-183, 234-324, 327-351, 354-456 |
| `app/models.py` | Pydantic contracts, status enum, transition table, text validation | 6-21, 51-84, 96-138 |
| `app/security_logging.py` | Structured, bounded audit events | 1-94 |
| `database.py` | SQLite schema, card/comment CRUD, users, sessions, login attempts, AI quotas | 6, 78-159, 162-302, 319-405, 408-483, 486-611, 614-716 |
| `importer.py` | PDF page/text extraction, OCR via Tesseract, processing limits | 10-12, 55-70, 88-137, 140-220 |
| `prd_service.py` | PRD text → validated `Breakdown` proposals | 26-56 |
| `assistant_service.py` | Read-only board tools, proposal construction, tool budget | tool loop and proposal paths |
| `llm.py` | Groq/OpenAI clients, model fallback, structured completion, attempt logging | 16-36, 39-60 |
| `embeddings.py`, `schemas.py` | Similarity search for PRD dedup; response schemas | — |
| `frontend/app.js`, `frontend/index.html` | Static SPA: auth screen, board, confirm/cancel proposal UI | `app.js:2`, 19-47, 103-148, 1190-1235 |
| `scripts/` | Manual operator checks (`check_*.py`), outside the automated suite; each is inert on import and guarded by `if __name__ == "__main__"` | `README.md` — Manual Checks |

**Layering.** HTTP routes in `app/main.py` and `app/auth.py` → Pydantic
validation in `app/models.py` → pure service functions (`prd_service.py`,
`assistant_service.py`) → persistence helpers in `database.py`. There is no
repository/service class layer and no dependency-injection container; modules
share module-level state (`cards`, `comments`, counters) rather than a store
object.

**Frontend boundary.** The frontend is a separate static app that was not moved
into the API. It targets `http://127.0.0.1:8000` (`frontend/app.js:2`), keeps
the bearer token in `sessionStorage` (`19-47`) and sends
`Authorization: Bearer …` on authenticated calls (`107`, `1220`). Because
credentials are header-based rather than cookies, classic CSRF does not apply;
CORS exists only to constrain which browser origins may call the API.

---

## 3. Runtime and deployment context

- `APP_ENV` is validated at startup and fails fast on unknown values
  (`app/main.py:98-115`); supported values are `development`, `test`,
  `production`.
- Swagger/Redoc/OpenAPI are disabled in production (`118-126`).
- The documented local command is `uvicorn app.main:app --reload`
  (`README.md`), which binds to `127.0.0.1` by default.
- Startup creates the schema, bootstraps the first admin and hydrates the cache
  (`74-77`, `222-227`).

---

## 4. Data storage and persistence

SQLite database `cards.db` next to the application (`database.py:6`). Tables:
`cards`, `comments`, `counters`, `users`, `sessions`, `login_attempts`,
`ai_usage` (`78-152`). Foreign keys are enabled per connection (`18-22`);
`comments.card_id` references `cards.id`. Card and comment ID counters are
persisted so deleted IDs are never reused (`database.py:25-75`, `162-266`;
`spec.md`); counters self-heal from the maximum stored ID on startup
(`154-157`).

Card deletes remove comments and the card in one transaction
(`database.py:284-302`), and the API persists before mutating the cache
(`app/main.py:320-329`).

Tests use an autouse fixture that repoints `database.DB_PATH` at a temporary
file, re-initializes the schema and reloads the cache, so the real `cards.db`
is never touched (`tests/conftest.py:14-39`).

---

## 5. Cache / write-through behaviour and the single-worker limitation

- Reads are served from module-level dictionaries `cards` and `comments`
  (`app/main.py:178-197`), not from SQLite.
- Writes go to SQLite first and then to the cache; startup calls
  `reload_storage_from_db()` (`200-227`).
- `next_card_id` / `next_comment_id` are process-local globals seeded from the
  `counters` table (`219`).

**Limitation.** Correctness depends on one API process. Two workers would each
hold their own cache and counters; IDs could collide and a mutation made in one
worker would be invisible to the other until restart. There is no cache
invalidation, no cross-process locking around ID allocation, and no
`--workers` guidance in the documentation. Only AI-quota accounting is
transactionally serialized, via `BEGIN IMMEDIATE` (`database.py:630-634`).

*Proposed (not implemented):* either document the single-worker constraint
explicitly, or make reads DB-backed and allocate IDs inside the insert
transaction.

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
  *Residual:* both buckets are per-host and per-process, the row cap evicts the
  oldest windows under a wide spray, and behind an unconfigured reverse proxy
  every user shares the proxy's single bucket.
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
`GET /` and `GET /health` (`app/main.py:230-237`).

- `require_admin` guards `DELETE /cards/{card_id}` and returns `403` with an
  `authz.denied` audit event (`app/auth.py:302-324`, `app/main.py:303`).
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

- PDF upload capped at 10 MB with a bounded read (`app/main.py:472-489`), `.pdf`
  extension check and `%PDF-` magic-byte check (`474-495`).
- Page limits: 50 pages text, 20 pages OCR (`importer.py:10-11`); page count is
  checked before rendering (`app/main.py:501-523`).
- Extracted text capped at 50 000 characters (`importer.py:12`, `81-85`;
  defence-in-depth re-check in `prd_service.py:50-56`).
- Encrypted PDFs rejected (`importer.py:107-108`).
- Tesseract invoked with a fixed argument list, no shell, 120-second timeout
  (`importer.py:169-201`).
- Inquiry limits: assistant 10 requests/60 s, PRD preview 5/hour, OCR preview
  3/hour (`app/main.py:47-51`). OCR charges both quotas atomically (`525-540`).
- Quota state lives in `ai_usage`, is checked and incremented in one
  `BEGIN IMMEDIATE` transaction that rolls back on rejection, and is capped at
  10 000 rows (`database.py:614-716`).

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
`card.deleted`, `card.delete.not_found`, and since N-2 the AI availability
events `ai.prd.unavailable` and `ai.assistant.unavailable`.

**Error handling — Partial.** Codes are consistent: `401` with
`WWW-Authenticate`, `403` for insufficient role, `409` for illegal transitions,
`413` for size/page/text limits, `422` for validation and null
status/title/description, `400` for invalid PDF, `429` with `Retry-After` for
login and AI quotas, `503` for OCR unavailability, PRD model failure and
assistant failure. N-2 added the two generic `503` bodies, and
`llm.chat_completion`/`llm.structured_completion` now record only
`type(error).__name__` per model, so provider exception text (which can carry
request identifiers or key fragments) never reaches a client or the log.
Responses still never include stack traces.

**Gaps.** Three `/prd/preview` handlers in `app/main.py` still return
`detail=str(error)` — the `pdf_page_count` `ValueError`, `PdfLimitError` and the
breakdown `ValueError` path — so parser wording can reach the client. There is
no `@app.exception_handler` or catch-all: a `KeyError` for a missing
`GROQ_API_KEY` on `/prd/preview` (which catches only `PdfLimitError`,
`OcrUnavailableError`, `ValueError` and `RuntimeError`) or a SQLite
`OperationalError` becomes a bare Starlette `500` whose response bypasses the
`add_security_headers` middleware and produces no audit event.
`reload_storage_from_db` has no guard against an unparseable stored row. No
exception is logged with a traceback (`logger.exception` appears nowhere), and
`app/auth.py:login` swallows rehash failures with a bare `except Exception`.
Card create/update, comment creation and AI quota `429`s are not audited.
Logging is not monitoring: events go only to the process log, with no shipping,
retention policy, alert rule or correlation ID.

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
  `call_next`, so a response generated by Starlette for an *unhandled*
  exception unwinds the middleware and carries none of them; the suite proves
  the header presence on `HTTPException` responses
  (`tests/test_security_headers.py::test_production_error_responses_carry_security_headers`).

---

## 11. Dependencies and supply chain

- `requirements.txt` pins every listed package, including many transitive ones,
  with `==` and **no hashes**; there is no lock file and no separation of
  runtime and development/test dependencies, and the deep ML stack
  (`sentence-transformers`, `instructor`, `groq`, `openai`, PyMuPDF) is installed
  for the API even though only the PRD/assistant paths use it.
- CI (`.github/workflows/tests.yml`) has a `test` job running the suite with
  coverage under Python 3.12 and a separate `dependency-audit` job that installs
  `pip-audit` and runs `pip-audit -r requirements.txt`. Workflow permissions are
  restricted to `contents: read`.
- **A nightly audit is not supply-chain protection.** `pip-audit` reports known
  advisories at one moment; it does not pin hashes, verify what the venv
  actually contains, sign or attest artifacts, or run on a schedule. Neither job
  is documented as a required status check.
- The workflow itself references `actions/checkout@v6` and
  `actions/setup-python@v6` by mutable major tag rather than commit SHA.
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
| **A01 Broken Access Control** | Single shared board: any authenticated member can read, patch and comment on every card; a missing dependency on a future route exposes writes | `get_current_user` on every data route, `require_admin` on `DELETE /cards/{id}`, comment author taken from the session (client `author` ignored), 401 evaluated before 403, header auth with no cookies | **Partial** | `app/auth.py:require_admin`, `app/main.py` route dependencies, `app/models.py:CommentCreate`; `tests/test_auth.py::test_member_cannot_delete_card`, `::test_invalid_token_takes_precedence_over_role_check`, `::test_comment_author_cannot_be_spoofed_by_member`, `tests/test_security_audit_log.py::test_authorization_denial_is_audited_once` | No card ownership, tenancy or per-card ACL (§7, ADR-P2; accepted by N-7 decision 1); protection depends on each new route remembering its dependency; no per-resource test coverage |
| **A02 Security Misconfiguration** | Development defaults reaching production, exposed docs, over-wide CORS, undefined proxy trust | `get_environment` fails fast on unknown `APP_ENV`, `_docs_settings` removes Swagger/ReDoc/OpenAPI in production, `SECURITY_HEADERS` plus production CSP, explicit localhost CORS allow-list with `allow_credentials=False`, `.env`/`cards.db`/`sample_prds/` gitignored, CI `contents: read`, `pytest.ini` collection isolation | **Partial** | `app/main.py:get_environment`, `create_app`, `.gitignore`, `.github/workflows/tests.yml`, `pytest.ini`; `tests/test_security_headers.py`, `tests/test_repo_hygiene.py` | No TLS/HSTS; `APP_ENV` defaults to *development*; single-worker and `--reload` guidance is prose only; no trusted-proxy contract; no secret-scanning job |
| **A03 Software Supply Chain Failures** | Transitive drift or typosquatting, a heavy unpinned-by-structure ML stack, runtime-downloaded model weights and an external Tesseract binary, mutable Action tags | Exact `==` pins in `requirements.txt` (including many transitive packages); separate `dependency-audit` CI job running `pip-audit`; parser and OCR cost caps | **Partial** | `requirements.txt`, `.github/workflows/tests.yml` (`dependency-audit` job), `embeddings.py`, `importer.py` | No hash-pinned lock file, SBOM or VEX; audit is not merge-gating and not scheduled; Actions pinned by major tag, not SHA; Hugging Face model revision and Tesseract binary are neither pinned nor verified; no runtime integrity monitoring |
| **A04 Cryptographic Failures** | Credential and session exposure in transit and at rest; weak KDF; downgrade of stored hashes | `hash_password` scrypt with `SCRYPT_N` 2^17/r 8/p 1, 16-byte salt, 32-byte digest, explicit `SCRYPT_MAXMEM`; `verify_password` constant-time compare using stored parameters; `_parse_stored_hash` rejects malformed rows; `_password_hash_needs_rehash` upgrades without downgrading; opaque tokens with only `hash_token` digests stored; N-3 `MIN_BOOTSTRAP_ADMIN_PASSWORD_LENGTH` = 15 | **Partial** | `app/auth.py`; `database.py` users/sessions; `tests/test_auth.py::test_new_hashes_use_hardened_parameters`, `::test_legacy_hash_still_verifies`, `::test_login_does_not_downgrade_stronger_hash`, `::test_login_stores_only_token_hash`, `::test_n3_bootstrap_rejects_short_password_without_creating_user` | Plain HTTP puts bearer tokens on the wire; SQLite is unencrypted; token lookup is an unsalted SHA-256 (acceptable for 256-bit random values but unrotated); the bootstrap policy checks length only — no composition, breach-list or rotation rule |
| **A05 Injection** | SQL injection, command injection, XSS in the static SPA, prompt injection through card text and extracted PDF content | Every statement in `database.py` uses `?` binds; `importer.py` invokes Tesseract with a fixed argument list, no shell and a timeout; uploads are written to one fixed temp filename; frontend builds DOM with `textContent`/`replaceChildren` (single clear-only `innerHTML` sink); N-4 `_INVISIBLE_TEXT_CHARS` rejects filler-only input; SSRF is not applicable because no user URL is fetched | **Partial** | `database.py`, `importer.py`, `app/main.py:preview_prd`, `frontend/app.js`, `app/models.py:_has_meaningful_text`; `tests/test_blank_text_validation.py`, `tests/test_cards.py` | Prompt injection remains advisory-only (§12.1); `database._seed_counter` interpolates a table name through an f-string (internal constants only, but undocumented); Pydantic bodies echo submitted text; no output encoding if the API ever serves HTML |
| **A06 Insecure Design** | Abuse economics: expensive AI/OCR work, destructive operations without lifecycle controls, coarse roles | `_enforce_ai_quota` rejects before any expensive work; PDF size/page/text caps; `AssistantMessage` ≤4000 chars; AI may only propose, and proposals are revalidated server-side and need explicit confirmation; tool budget enforced; N-3 removes free username spraying; N-4 quarantines operator scripts | **Partial** | `app/main.py:_enforce_ai_quota`, `database.py:consume_ai_quotas`, `assistant_service.py`; `tests/test_ai_limits.py`, `tests/test_prd_preview.py`, `tests/test_assistant.py` | Design still assumes one tenant, one process and one host; no account lifecycle (registration, reset, MFA); admin `DELETE` is unthrottled; quotas are fixed-window, per-host and subject to the 10 000-row eviction cap |
| **A07 Authentication Failures** | Password spraying and brute force, credential stuffing, session hijack, weak first-admin secret | Per (IP, username) limit of 5 failures/15 min with a 15-min lockout, plus the N-3 aggregate 20 failures/15 min per IP across all usernames; both checked before verification; `429` with `Retry-After`; `_client_ip` ignores `X-Forwarded-For`/`X-Real-IP`; `DUMMY_PASSWORD_HASH` timing parity; generic `401` + `WWW-Authenticate`; `TOKEN_TTL_SECONDS` and logout revocation; bootstrap admin fail-fast with a 15-character minimum | **Partial** | `app/auth.py:_login_attempt_key`, `_ip_attempt_key`, `login`, `ensure_bootstrap_admin`; `tests/test_auth.py::test_n3_rotating_usernames_trigger_aggregate_ip_lockout`, `::test_n3_aggregate_lockout_expires_after_window`, `::test_n3_per_ip_username_limit_and_success_unchanged`, `::test_n3_forwarded_headers_cannot_bypass_ip_lockout`, `::test_n3_application_startup_fails_on_short_bootstrap_password` | No MFA, password rotation or self-service reset; tokens live 8 h unless revoked; buckets are keyed on the TCP peer, so behind an unconfigured proxy all users share one limit; `LOGIN_ATTEMPT_MAX_ROWS` eviction can drop entries under a wide spray; no backoff or CAPTCHA |
| **A08 Software or Data Integrity Failures** | Unverified code, models or input mutating the board; silent row corruption; CI tampering | Model output must validate against `Breakdown`/proposal Pydantic models; proposals are never auto-persisted and fail closed on budget exhaustion; `%PDF-` magic-byte, extension, size and page checks; `_parse_stored_hash` refuses malformed hashes; `delete_card` and counters are transactional; CI limited to `contents: read` | **Partial** | `schemas.py`, `assistant_service.py`, `app/main.py:preview_prd`, `app/auth.py:_parse_stored_hash`, `database.py:delete_card`, `_seed_counter`; `tests/test_assistant.py::test_llm_failure_returns_503_without_writes`, `tests/test_persistence.py` | No signature or hash verification of dependencies, model weights or the Tesseract binary; no artifact provenance/attestation; `initialize_database` only creates missing tables — no migrations or startup integrity check; no documented backup/restore |
| **A09 Security Logging and Alerting Failures** | Attacks invisible to operators, log injection, secrets in logs, no alert path | `configure_security_logging` wires the dedicated `cards.security` logger during `lifespan` (N-1); `log_security_event` emits bounded, control-char-stripped JSON with actor ID but no usernames, secrets or raw request targets; events cover token rejection, login failed/rate-limited/succeeded, logout, `authz.denied`, card deletion and both AI `503` paths | **Partial** | `app/security_logging.py`, `app/main.py` lifespan, `app/auth.py`, `app/main.py:preview_prd`, `assistant_service`; `tests/test_security_audit_log.py::test_lifespan_configures_security_logger_at_info`, `::test_audit_events_never_contain_secrets`, `::test_login_rate_limit_is_audited`, `tests/test_prd_preview.py::test_prd_model_failure_is_logged_once_without_details`, `tests/test_auth.py::test_n3_login_never_leaks_secrets` | Logging is not alerting: no shipping, retention policy, alert threshold or correlation ID; card create/update, comment creation and AI `429` quota rejections are unaudited; no traceback is ever recorded (`logger.exception` unused); `login` swallows rehash failures silently |
| **A10 Mishandling of Exceptional Conditions** | Error bodies leaking internals, inconsistent codes, crash paths, state left inconsistent by a failure | N-2 resolved the AI paths: `assistant_chat` catches `Exception` and `prd` catches model `RuntimeError`, both returning a generic `503` plus a sanitized audit event; `llm.py` keeps only `type(error).__name__`; OCR unavailability maps to `503`; `consume_ai_quotas` rolls back so a rejected request consumes nothing; deletions are transactional | **Partial** | `app/main.py:assistant_chat`, `preview_prd`, `llm.py:chat_completion`, `structured_completion`, `database.py:consume_ai_quotas`; `tests/test_assistant.py::test_llm_does_not_log_raw_provider_exception_text`, `tests/test_prd_preview.py::test_prd_model_failure_returns_generic_503`, `::test_ocr_unavailable_503_detail_is_unchanged`, `tests/test_ai_limits.py` | Still open: three `detail=str(error)` responses in `preview_prd` can leak parser wording; no `@app.exception_handler` or catch-all, so a missing `GROQ_API_KEY` (`KeyError`) on `/prd/preview` or a SQLite `OperationalError` yields a bare `500` without security headers and without an audit event; `reload_storage_from_db` can fail startup on a corrupt row; no retry/backoff for transient provider or database errors |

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
4. **Single-process cache and counters.** See §5. Multi-worker deployment would
   corrupt ID allocation and serve stale data.
5. **Quota locality.** AI quotas are correct per SQLite transaction on one host;
   they are not distributed, and the row cap evicts the oldest windows first.
6. **Operational logging.** Audit events are configured at startup and
   sanitized, but they are not collected, retained or alerted on, no exception is
   ever logged with a traceback, and login, AI and card events carry no
   correlation ID.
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
10. **Exception handling.** Three `/prd/preview` responses still echo
    `str(error)`, and with no `@app.exception_handler` an unexpected `KeyError`
    or SQLite error becomes a bare `500` without security headers or an audit
    event.

---

## 14. Architecture decision inventory

**Implemented decisions** (observed in code; none is recorded in a formal ADR
file).

| ID | Decision | Consequence |
|---|---|---|
| AD-01 | Layered monolith with function-style modules, no DI container | Small codebase, easy to read; module-level state is implicit coupling |
| AD-02 | SQLite as the single runtime store, file-based, no ORM | Zero-ops persistence; limited concurrency; Alembic now owns the baseline schema, but startup still only creates missing tables |
| AD-03 | In-memory cache with SQLite write-through | Fast reads; single-worker constraint (§5) |
| AD-04 | Persisted ID counters, no reuse | Stable IDs across restarts and deletes |
| AD-05 | Opaque server-side sessions rather than JWT | Immediate revocation via logout; a DB lookup per request |
| AD-06 | stdlib `scrypt` instead of a password-hashing library | No extra dependency; parameters maintained by hand |
| AD-07 | Coarse RBAC (`admin`/`member`), shared board | Simple model; no per-card ownership |
| AD-08 | Per-user fixed-window quotas in SQLite | Survives restarts; not distributed |
| AD-09 | Structured `cards.security` logger, safe metadata only | Auditable auth events; no shipping/alerting |
| AD-10 | AI output restricted to validated proposals requiring confirmation | Model cannot mutate state directly |
| AD-11 | PDF processing bounded by size, pages, characters and OCR timeout | Bounds parser cost; Tesseract still an external dependency |
| AD-12 | Frontend kept as a separate static client using header auth | No CSRF surface; host must supply its own headers |

**Confirmed product decisions (N-7).** These are approved baseline policies,
not proposals, and each matches the running code cited.

| ID | Confirmed policy | Where enforced |
|---|---|---|
| N7-1 | `assignee` is descriptive free text; cards record no creator or owner; editing is board-wide | `app/models.py:CardCreate`/`CardUpdate`, the `cards` schema in `database.initialize_database`, `app/main.py:update_card` |
| N7-2 | `member` may create, read, update, move, assign, and comment; only `admin` deletes | `app/auth.py:get_current_user`/`require_admin`, route dependencies in `app/main.py` |
| N7-3 | One-way workflow; backward and post-`done` transitions remain forbidden | `app/models.py:ALLOWED_TRANSITIONS`, `app/main.py:update_card`, `assistant_service.py:_build_move_card_proposal` |
| N7-4 | Bootstrap admin from environment; members created only by an operator; no public registration | `app/auth.py:ensure_bootstrap_admin`, `database.create_user`, README onboarding procedure |
| N7-5 | PRD preview saves nothing; drafts are selected and confirmed with "Add selected"; no pre-save editing; later edits use `PATCH` | `app/main.py:preview_prd`, `frontend/app.js` PRD handlers, `app/main.py:update_card` |
| N7-6 | Assistant answers are read-only; proposals need explicit confirmation through normal authorized endpoints | `assistant_service.py:answer_board_request`, `app/main.py:assistant_chat`, `frontend/app.js:renderProposal`/`submitProposal` |

**Proposed decisions** (recommendations only — not approved, not implemented).

| ID | Proposal | Rationale |
|---|---|---|
| ADR-P1 | Document single-worker deployment explicitly, or move reads and ID allocation into SQLite | Removes §5 correctness cliff |
| ADR-P2 | Add card ownership or workspace scoping | **Declined by N-7 decision 1**; revisit only with instructor approval |
| ADR-P3 | Add TLS termination plus a documented trusted-proxy contract if the API leaves localhost | Protects tokens in transit; enables log/spoofing correctness |
| ADR-P4 | Add token rotation or a shorter TTL with refresh | Limits leaked-token lifetime |
| ADR-P5 | Log assistant exceptions with `logger.exception` and audit card/comment mutations | Closes the A09 and A10 gaps in §12 |
| ADR-P6 | Introduce hash-pinned lock file and SBOM beside `pip-audit` | Reproducible, verifiable builds |
| ADR-P7 | Add a formal `docs/adr/` directory with numbered records | Makes the inventory above reviewable history |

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
models act as the contract, but the layering is conventional rather than
enforced: route handlers call `database` directly, cache state is global, and
startup still only calls `initialize_database` rather than running migrations.
Alembic provides a baseline and offline PostgreSQL SQL, but no automatic
migration or runtime PostgreSQL path exists. Tests are organized by feature and
share an isolated-database fixture, which keeps them fast and independent;
manual operator checks live under `scripts/` and are excluded from collection
(§11).

**Reliability.** Persistence is write-through and transactional for deletes,
and counters are seeded defensively. Failure modes are explicit (`413`, `422`,
`503`, `429`), and unexpected assistant or PRD model failures now produce a
generic `503` with an audit event instead of a raw `500`, though without a
recorded traceback. The design assumes one process, one host and one SQLite
writer; there is no retry or backoff around LLM/OCR calls beyond model fallback
in `llm.py`, and an unhandled exception still leaves operators with only
Starlette's generic response.

---

## 16. Future options (not implemented)

- **PostgreSQL runtime: NOT implemented.** SQL paths, the Alembic baseline,
  offline PostgreSQL DDL and an explicit read-only SQLite → PostgreSQL data
  migration command exist (Step 6.4). Runtime connections, online PostgreSQL
  Alembic migrations and live-server verification remain disabled, so the
  migration is not production-ready. See
  `docs/sqlite-to-postgres-data-migration.md` for the procedure, guarantees,
  rollback and blockers.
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
  `tests/test_security_headers.py`, `tests/test_ai_limits.py`,
  `tests/test_prd_preview.py`, `tests/test_persistence.py`,
  `tests/test_assistant.py`, `tests/test_cards.py`,
  `tests/test_comments_assignment.py`, `tests/test_blank_text_validation.py`,
  `tests/test_persian_search.py` and `tests/test_repo_hygiene.py`. The last
  observed automated run of `pytest tests` in this working tree, after the N-3
  and N-4 fixes, was 359 passed with no failures or skips; that green result is
  not treated as proof of complete coverage anywhere in §12.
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
