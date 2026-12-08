# Architecture & Security Review — Cards Board

Project: FastAPI + SQLite Cards Board with Board Assistant, PRD preview, and a
vanilla-JS frontend.

**Document status:** revised against the current tree after milestones M-1
through M-12. Everything labelled *Implemented* below exists in the code cited.
Anything labelled *Proposed* is a recommendation and is **not** implemented.
`spec.md` is the behaviour contract and was not changed by this review.

**Basis:** `app/main.py`, `app/auth.py`, `app/security_logging.py`,
`app/models.py`, `database.py`, `importer.py`, `prd_service.py`,
`assistant_service.py`, `llm.py`, `embeddings.py`, `schemas.py`,
`frontend/app.js`, `frontend/index.html`, `scripts/`, `requirements.txt`,
`pytest.ini`, `tests/conftest.py`, `.github/workflows/tests.yml`,
`README.md`, `.gitignore`.

**Legends.** Status: *Implemented* (control present and exercised by tests),
*Partial* (control present with a known limitation), *Open* (no control).
Evidence: *Confirmed* (read during this review), *Unverified* (could not be
checked without network access).

---

## 1. Executive summary

The system is a layered monolith: a FastAPI HTTP layer, Pydantic request/response
models, function-style service modules, and a SQLite store fronted by an
in-memory cache. Authentication, role-based authorization, scrypt password
hashing, opaque bearer-token sessions, login lockouts, per-user AI quotas,
structured security audit events, security headers, environment separation and
CI dependency auditing are all implemented.

The material residual risks are: authorization is role-only with no per-card
ownership; transport is plain HTTP and SQLite is unencrypted on the local disk;
the in-memory cache and ID counters assume a single API process; and audit
events are emitted but not shipped, retained or alerted on.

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

- **Password hashing — Implemented.** `hashlib.scrypt` with N=2^17, r=8, p=1,
  16-byte random salt, 32-byte output, explicit 256 MiB `maxmem`
  (`app/auth.py:19-78`). Stored as a self-describing
  `scrypt$N$r$p$salt$hash` string. Verification uses the parameters stored with
  the hash and `hmac.compare_digest` (`110-141`); malformed or excessive
  parameters are rejected (`81-107`).
- **Legacy hash upgrade — Implemented.** `_password_hash_needs_rehash` upgrades
  weaker stored parameters after a successful login only; failures never
  rewrite the hash (`144-161`, `404-415`).
- **Timing parity — Implemented.** Unknown usernames still perform a scrypt
  verification against a dummy hash (`164-165`, `377-383`).
- **Sessions — Implemented.** Opaque 32-byte URL-safe tokens; only the SHA-256
  hex digest is stored (`168-183`, `database.py:408-453`). TTL 8 hours
  (`app/auth.py:32`). Expired sessions are deleted when presented
  (`283-293`) and purged at login (`418`).
- **Logout revocation — Implemented.** `POST /auth/logout` deletes the session
  row for the presented token (`436-456`).
- **Login — Implemented.** `POST /auth/login` returns the token plus username
  and role (`354-433`, `app/models.py:96-105`). Failure returns a generic
  `401` with `WWW-Authenticate: Bearer` (`186-191`).
- **Login rate limiting — Implemented.** 5 failures per 15-minute window
  triggers a 15-minute lockout, keyed by SHA-256 of client address plus
  normalized username so one account cannot be locked out globally
  (`34-38`, `206-216`, `354-402`, `database.py:486-596`). `X-Forwarded-For` is
  deliberately ignored because no trusted proxy is configured (`207-211`).
  Rate-limit rows are expired and capped at 10 000 (`database.py:11-12`,
  `568-594`).
- **Bootstrap admin — Implemented.** First admin comes from
  `BOOTSTRAP_ADMIN_USERNAME` / `BOOTSTRAP_ADMIN_PASSWORD`; startup raises
  instead of falling back to defaults (`327-351`).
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
**Residual risk:** there is no per-card ownership, tenancy or per-card ACL, so
any authenticated member can read, patch and comment on every card. This is a
deliberate scope choice, not an oversight, but it must be stated in the review.

---

## 8. Input validation and resource limits

Implemented server-side validation (`app/models.py`):

| Field | Rule |
|---|---|
| card `title` | 1–100 chars, must contain a visible character (`51-64`) |
| card `description` | ≤1000 chars (`52-53`, `68-69`) |
| `assignee` | ≤100 chars, string or null, no blank/whitespace-only (`41-48`, `54`, `71`) |
| `status` | five-value enum plus explicit transition table (`6-21`) |
| comment `text` | 1–5000 chars, visible character required (`108-125`) |
| comment `author` | not accepted from clients; derived from the session (`416-434`) |
| login `username`/`password` | 1–100 / 1–200 chars (`96-98`) |
| assistant `message` | ≤4000 chars, non-blank after strip (`app/main.py:574-596`) |

Blank/invisible text is rejected via Unicode category checks, including
zero-width characters (`app/models.py:24-38`).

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
Values are control-character stripped and length-bounded (64 chars, 8 metadata
fields) to prevent log injection (`21-25`, `78-85`); raw request targets are
never logged (`28-37`); actor usernames are omitted for authenticated events
(`55-60`).

Events currently emitted: `auth.token.rejected` (missing, invalid, malformed,
expired), `auth.login.failed`, `auth.login.rate_limited`,
`auth.login.succeeded`, `auth.logout`, `authz.denied`, `card.deleted`,
`card.delete.not_found`.

**Error handling — Implemented.** Consistent codes: `401` with
`WWW-Authenticate`, `403` for insufficient role, `409` for illegal
transitions, `422` for validation and null status/title/description, `400` for
invalid PDF, `413` for size/page/text limits, `429` with `Retry-After` for
login and AI quotas, `503` for OCR unavailability and assistant failure.
Responses never include stack traces or secrets.

**Gaps.** The assistant handler catches `Exception` and returns a generic `503`
without logging the exception (`app/main.py:622-629`), so those failures are
invisible to operators. Card and comment create/update are not audited. Events
are written to the process log only — no shipping, retention, or alerting, and
no correlation ID.

---

## 10. Transport, headers and CORS

- Security headers on all responses: `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`
  (`app/main.py:85-89`, `142-155`).
- Production additionally sets `Content-Security-Policy: default-src 'none';
  frame-ancestors 'none'`, which is safe because the API serves JSON and
  disables Swagger there (`91-95`, `149-153`).
- CORS allows only `http://localhost:3000`, `http://localhost:5500` and
  `http://127.0.0.1:5500`, with `allow_credentials=False` and an explicit
  method/header allow-list (`157-167`).
- No HSTS, because TLS is not implemented.

---

## 11. Dependencies and supply chain

- `requirements.txt` pins every listed package, including transitive ones, with
  `==` and no hashes; there is no lock file and no separation of runtime and
  development dependencies.
- CI runs the suite with coverage under Python 3.12
  (`.github/workflows/tests.yml:24-32`) and a separate `dependency-audit` job
  installs and runs `pip-audit -r requirements.txt` (`34-52`).
- Workflow permissions are restricted to `contents: read` (`8-9`).
- PyMuPDF and the external Tesseract binary are the highest-risk parsers;
  mitigation is the size/page/text caps and the OCR subprocess timeout.
- SRI is not applicable while the frontend loads only same-origin local assets.

*Open:* hash-pinned lock file, SBOM generation, and a documented update cadence
for the audit job.

---

## 12. Security review — OWASP Top 10 mapping (mapping unverified)

**Verification status: unverified.** No network access was available during this
revision, so category names, IDs and ordering could not be checked against
official OWASP material. The comparison below is organised by *risk theme*
rather than asserting 2021 numbering. Treat the identifier column as a
placeholder until it is confirmed against owasp.org; do not cite it as an
authoritative 2025 mapping.

| ID (unverified) | Theme | Status | Notes |
|---|---|---|---|
| A01 | Access control | **Partial** | Auth required on all data routes; admin-only delete; no per-card ownership (§7) |
| A02 | Cryptographic failures | **Partial** | scrypt passwords, SHA-256 token digests, salted, constant-time compare; plain HTTP and unencrypted SQLite remain |
| A03 | Injection | **Partial** | SQL fully parameterized; frontend uses `textContent`/`replaceChildren` with one `innerHTML` clear-only sink (`frontend/app.js:148`); prompt injection still open |
| A04 | Insecure design / resource abuse | **Partial** | Message, comment, assignee and PDF limits plus per-user quotas; quotas are per-process-safe but single-host only |
| A05 | Security misconfiguration | **Partial** | Headers, CSP in production, `APP_ENV` fail-fast, docs disabled in production; dev `--reload` and missing HSTS remain |
| A06 | Vulnerable components | **Partial** | `pip-audit` in CI; no hash-pinned lock file |
| A07 | Authentication failures | **Partial** | Login, lockout, hashing, expiry, revocation implemented; no MFA, rotation or account management |
| A08 | Integrity failures | **Partial** | PDF type/size/page/text checks, OCR timeout, CI pins; no dependency hashes |
| A09 | Logging and monitoring | **Partial** | Structured audit events implemented; no shipping, alerting or retention, and assistant failures are unlogged |
| A10 | SSRF | **Implemented (not applicable)** | No user-supplied URL is fetched; LLM base URL is fixed (`llm.py:21`); PRD bytes go to a fixed temp filename |

### 12.1 Prompt injection (still open)

Card titles/descriptions and extracted PDF text are sent to the model.
Prompts instruct the model to treat that content as untrusted data, but this is
advisory only. Impact is bounded by server-side revalidation and the mandatory
Confirm/Cancel step: proposals are never persisted automatically, and on tool
budget exhaustion no proposal is returned.

---

## 13. Residual risks (verified)

1. **Role-only authorization.** No card ownership; any member can modify any
   card. Highest-impact remaining design gap.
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
6. **Operational logging.** Audit events are not collected, retained or
   alerted on; assistant `503`s lose the exception; login and quota events have
   no correlation ID.
7. **Account lifecycle.** No self-service password change or reset, no MFA, no
   session inventory; a leaked token is valid for up to 8 hours unless logout
   is called.
8. **Bootstrap secret handling.** The first admin password arrives via
   environment variables; there is no forced rotation or minimum-strength check
   beyond presence.
9. **Dependency drift.** Pins exist but no hashes or SBOM; audit results are not
   gated to block merges explicitly.

---

## 14. Architecture decision inventory

**Implemented decisions** (observed in code; none is recorded in a formal ADR
file).

| ID | Decision | Consequence |
|---|---|---|
| AD-01 | Layered monolith with function-style modules, no DI container | Small codebase, easy to read; module-level state is implicit coupling |
| AD-02 | SQLite as the single store, file-based, no ORM | Zero-ops persistence; limited concurrency and no migrations framework |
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

**Proposed decisions** (recommendations only — not approved, not implemented).

| ID | Proposal | Rationale |
|---|---|---|
| ADR-P1 | Document single-worker deployment explicitly, or move reads and ID allocation into SQLite | Removes §5 correctness cliff |
| ADR-P2 | Add card ownership or workspace scoping | Closes the main authorization gap |
| ADR-P3 | Add TLS termination plus a documented trusted-proxy contract if the API leaves localhost | Protects tokens in transit; enables log/spoofing correctness |
| ADR-P4 | Add token rotation or a shorter TTL with refresh | Limits leaked-token lifetime |
| ADR-P5 | Log assistant exceptions with `logger.exception` and audit card/comment mutations | Closes A09 gaps |
| ADR-P6 | Introduce hash-pinned lock file and SBOM beside `pip-audit` | Reproducible, verifiable builds |
| ADR-P7 | Add a formal `docs/adr/` directory with numbered records | Makes the inventory above reviewable history |

---

## 15. Quality attributes

**Security.** Confidentiality and integrity controls are now layered:
authentication at the edge, RBAC on destructive routes, bounded inputs,
per-user quotas, safe logging, and generic error bodies. Weakest links are
transport, at-rest encryption and ownership granularity. Availability is
protected against accidental cost overrun by quotas and PDF caps, not against
determined flooding (login lockout is per key, not global).

**Maintainability.** Modules have clear single responsibilities and Pydantic
models act as the contract, but the layering is conventional rather than
enforced: route handlers call `database` directly, cache state is global, and
there is no schema-migration tool — `initialize_database` only creates missing
tables. Tests are organized by feature and share an isolated-database fixture,
which keeps them fast and independent.

**Reliability.** Persistence is write-through and transactional for deletes,
and counters are seeded defensively. Failure modes are explicit (`413`, `422`,
`503`, `429`). The design assumes one process, one host and one SQLite writer;
there is no retry or backoff around LLM/OCR calls beyond model fallback in
`llm.py`, and an unexpected assistant error is invisible to operators.

---

## 16. Future options (not implemented)

- **PostgreSQL migration: NOT implemented.** The system stores data in SQLite
  via `database.py`. A move to PostgreSQL remains a future option and would
  require a migration path for cards, comments, counters, users, sessions,
  login attempts and AI usage. No migration script, dual-write path or
  versioned schema tooling exists in the repository today.
- Per-card ownership or multi-tenant scoping.
- Token rotation, shorter TTLs, MFA, account lifecycle endpoints.
- Log shipping, retention policy and alerting on `auth.*` and `authz.denied`.
- Hash-pinned lock file, SBOM and scheduled dependency auditing.
- Optional: serve the frontend from the API so response headers and CSP cover
  it, rather than relying on the host.

---

## 17. Verification notes

- No application code, tests, `spec.md` or dependency files were modified in
  producing this document.
- Statements marked *Confirmed* were read in the files cited above; behaviour
  also has test coverage in `tests/test_auth.py`,
  `tests/test_security_audit_log.py`, `tests/test_security_headers.py`,
  `tests/test_ai_limits.py`, `tests/test_prd_preview.py` and
  `tests/test_persistence.py`.
- The OWASP identifiers in §12 are unverified and must be reconciled with the
  official OWASP Top 10:2025 publication before being cited.
