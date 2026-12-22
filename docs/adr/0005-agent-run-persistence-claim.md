# ADR 0005: Agent Run persistence and atomic single-winner claim design (C1d-1a)

- **Status:** Design and failing-first test specification only. **No schema,
  migration, repository, endpoint, worker, or execution behavior is
  implemented by C1d-1a.**
- **Date:** 2026-12-22
- **Branch:** `feature/agent-runner` (expected HEAD `3f0c213`)
- **Scope:** Minimal additive Agent Run persistence and claim contract with
  transactional consistency, idempotency, safe recovery, and sanitized audit
  events, plus focused failing-first tests for the C1d-1b implementation phase.
- **Related:** `docs/adr/0002-agent-runner-contract.md`,
  `docs/adr/0003-agent-runner-policy-decision-review.md`,
  `docs/adr/0004-agent-runner-requirements-traceability.md`,
  `app/agent_runner.py`, `app/cards/repository.py`, `app/cards/service.py`,
  `database.py`, `app/sql.py`, `app/security_logging.py`, `migrations/`,
  `tests/test_concurrency_safety.py`,
  `tests/test_agent_run_persistence.py` (new).

## 1. Context and non-goals

C1a established the disabled-by-default `AgentRunner` refusal boundary in
`app/agent_runner.py`. C1b added a pure, in-memory request/approval lifecycle
model in the same module. C1c-1 aligned the policy documentation with the
provided instructor requirement summaries, which make atomic claiming (R12),
idempotency (R14), transactional run records (R13), sanitized traceability
(R15), and safe recovery required design capabilities.

C1d-1a records a concrete, minimal design and writes deterministic failing-first
tests for C1d-1b. It deliberately does **not**:

- add database tables, indexes, counters, or Alembic revisions;
- modify `database.initialize_database()`, `app/agent_runner.py`, card service,
  card repository, card statuses, or any route;
- implement a worker, queue, scheduler, polling loop, container, worktree, Git
  operation, network call, credential, or execution state;
- change the existing five-stage card workflow or silently introduce the
  target six-stage workflow;
- enable `AgentRunner.request_execution`, which continues to refuse
  unconditionally.

The repository uses raw DB-API SQL through `database.get_connection()` and
`app.sql.execute`, with SQLAlchemy/Alembic used only for migrations. It does
not use SQLModel or a runtime ORM. The proposed persistence follows that
existing convention.

## 2. Proposed minimal schema (C1d-1b only)

All timestamps are non-negative Unix-epoch integer seconds, matching
`ai_usage` and the pure C1b model. IDs use the existing `counters` table and
SQLite/Alembic `BIG_INTEGER` pattern (`INTEGER` on SQLite, `BIGINT` on
PostgreSQL).

### 2.1 `agent_runs`

One row is one accepted execution attempt/claim.

| Column | Type | Constraints / meaning |
|---|---|---|
| `id` | `INTEGER` / `BIGINT` | Primary key; monotonic `counters` entry `next_agent_run_id` |
| `card_id` | `INTEGER` / `BIGINT` | `NOT NULL REFERENCES cards(id)` (default restrict) |
| `agent_id` | `INTEGER` / `BIGINT` | `NOT NULL REFERENCES users(id)`; must reference an existing `agent`-role user |
| `requested_by` | `INTEGER` / `BIGINT` | `NOT NULL REFERENCES users(id)`; authenticated requesting actor |
| `idempotency_key` | `TEXT` | `NOT NULL`; non-blank bounded 1–128 printable characters; globally `UNIQUE` |
| `claim_state` | `TEXT` | `NOT NULL DEFAULT 'claimed'`, `CHECK (claim_state IN ('claimed', 'expired', 'released'))` |
| `fencing_token` | `INTEGER` / `BIGINT` | `NOT NULL`; globally monotonic monotone value allocated in the claim transaction |
| `lease_expires_at` | `INTEGER` / `BIGINT` | `NOT NULL`; explicit lease expiry, must be greater than `now` at claim |
| `heartbeat_at` | `INTEGER` / `BIGINT` | `NOT NULL`; initial value `now`; future heartbeat updates |
| `created_at` | `INTEGER` / `BIGINT` | `NOT NULL` |
| `updated_at` | `INTEGER` / `BIGINT` | `NOT NULL` |

Constraints/indexes:

- Unique index/constraint on `idempotency_key`.
- Partial unique index, supported by both SQLite and PostgreSQL:

  ```sql
  CREATE UNIQUE INDEX ux_agent_runs_one_active_card
      ON agent_runs(card_id)
      WHERE claim_state = 'claimed';
  ```

  This enforces **at most one active Run per card** even if application logic
  regresses. `claimed` is a claim reservation state only; it does not start or
  authorize a worker. `expired` and `released` are non-active states. Future
  execution states (`running`, etc.) remain deliberately absent and require a
  separately approved migration/phase.
- No prompt, instruction, command, output, secret, or credential column exists.

Counters (existing `counters` table): `next_agent_run_id`,
`next_agent_run_event_id`, and `agent_run_fencing_token`. Allocation happens
inside the same database transaction as the row write; rollback rolls back
allocation and fencing increments too.

### 2.2 `agent_run_events` (sanitized append-only audit rows)

| Column | Type | Constraints / meaning |
|---|---|---|
| `id` | `INTEGER` / `BIGINT` | Primary key; `next_agent_run_event_id` counter |
| `run_id` | `INTEGER` / `BIGINT` | `NULL` for non-run events; otherwise `REFERENCES agent_runs(id)` |
| `card_id` | `INTEGER` / `BIGINT` | `NOT NULL` (no card content) |
| `agent_id` | `INTEGER` / `BIGINT` | `NOT NULL` |
| `actor_id` | `INTEGER` / `BIGINT` | `NULL` or authenticated actor ID |
| `event` | `TEXT` | Fixed allow-listed event name |
| `outcome` | `TEXT` | `CHECK (outcome IN ('success', 'failure'))` |
| `reason` | `TEXT` | Fixed safe reason code or `NULL` |
| `created_at` | `INTEGER` / `BIGINT` | `NOT NULL` |

Only IDs, fixed event/outcome/reason codes, and timestamps may be stored. Card
title/description/content, prompts, instructions, commands, paths, raw
exception text, credentials, tokens, and the idempotency key are never stored
in audit rows.

### 2.3 Foreign keys and migration notes

- Additive Alembic revision `0004_agent_runs` would follow
  `0003_assignee_identity`; existing revisions must not be edited.
- SQLite bootstrap DDL and Alembic auth SQLite path must remain schema-parity
  identical; PostgreSQL receives reviewed offline SQL only.
- Default FK behavior is restrict/no-action. Existing `DELETE /cards/{id}` does
  not know about runs; deleting a card with run history must not silently
  cascade-delete traceability. Whether it is blocked with a sanitized `409` or
  handled by another approved policy is an explicit open decision before
  production run rows can be deleted by card deletion.
- No migration, DDL, or counter seed is added by C1d-1a.

## 3. Expected C1d-1b service contract

The focused tests target a new service/repository slice rather than an executor:

- `app/agent_runs/service.py` (public contract under test)
- `app/agent_runs/repository.py` (DB-API persistence implementation)
- `app/agent_runs/__init__.py` if needed

No endpoints or worker modules are added. The new modules must not import
process, subprocess, network, Git, credential, or container primitives, and
`app/agent_runner.py` remains unchanged.

### 3.1 Public constants and returned records

- `AGENT_RUN_STATE_CLAIMED = "claimed"`
- `AGENT_RUN_STATE_EXPIRED = "expired"`
- `AGENT_RUN_STATE_RELEASED = "released"`
- Frozen dataclass `AgentRunRecord` fields:
  `run_id`, `card_id`, `agent_id`, `requested_by`, `idempotency_key`,
  `claim_state`, `fencing_token`, `lease_expires_at`, `heartbeat_at`,
  `created_at`, `updated_at`.
- Frozen dataclass `AgentRunClaim` fields: `run: AgentRunRecord`,
  `created: bool` (`True` for a new run, `False` for an idempotent replay).

### 3.2 Functions

```python
claim_agent_run(
    *,
    card_id: int,
    agent_id: int,
    requested_by: int,
    idempotency_key: str,
    now: int,
    lease_expires_at: int,
) -> AgentRunClaim

recover_stale_claim(
    *,
    run_id: int,
    actor_id: int,
    actor_role: str,
    expected_fencing_token: int,
    now: int,
) -> AgentRunRecord

get_agent_run(run_id: int) -> AgentRunRecord | None

list_agent_runs(*, card_id: int | None = None) -> list[AgentRunRecord]
```

### 3.3 Domain errors and safe reason codes

All errors are raised without raw SQL/driver text in public messages.

- `AgentRunError` — base.
- `AgentRunValidationError` — malformed IDs, idempotency key, timestamps, or
  actor shape.
- `AgentRunCardNotFoundError` — card does not exist.
- `AgentRunIneligibleCardError` — card status is not `ready` (reason
  `card_not_ready`).
- `AgentRunAgentIdentityError` — `agent_id` is not an existing `agent`-role
  user.
- `AgentRunNotFoundError` — recovery target run does not exist.
- `AgentRunClaimConflictError` — active claim already exists; carries
  `card_id`, `active_run_id`, and fixed `reason`
  (`active_run_exists`).
- `AgentRunRecoveryRequiredError(AgentRunClaimConflictError)` — active claim
  lease is expired and requires explicit recovery; reason
  `stale_claim_recovery_required`.
- `AgentRunIdempotencyConflictError` — idempotency key belongs to a different
  `(card_id, agent_id, requested_by)` fingerprint; fixed reason
  `idempotency_key_conflict`.
- `AgentRunRecoveryConflictError` — recovery failed compare-and-set or state
  validation; fixed reasons `lease_active`, `fencing_token_mismatch`,
  `claim_not_active`.

### 3.4 Eligibility policy in C1d-1b

Eligibility in this contract is the established baseline gate:
`cards.status == 'ready'` (a human moved the spec to Ready through the normal
card API; agents cannot do `spec -> ready`). Claiming **does not mutate card
status** and does not replace the card workflow/API.

Assignment-scoping (`cards.assignee_id == agent_id`) remains the open D3/P1
product decision. C1d-1b does not enforce an unapproved assignment rule; if
D3 is later approved, it is added as an explicit policy check before the
claim insert without changing the transaction/constraint design. Tests use
Ready cards and do not rely on either assignment policy choice.

## 4. Atomic claim transaction design

`claim_agent_run` runs validation first (no database write on invalid input),
then opens exactly one transaction:

1. Open a write transaction and serialize on the card:
   - **SQLite:** `BEGIN IMMEDIATE` (the existing `database._begin_sqlite_write`
     pattern) so the read-then-write sequence never attempts a lock upgrade.
   - **PostgreSQL:** `SELECT ... FROM cards WHERE id = ? FOR UPDATE` to lock the
     card row for the duration of the transaction; or an equivalent
     conditional/compare-and-set statement plus unique constraints.
2. Read the card row. Missing -> `AgentRunCardNotFoundError`, rollback.
3. Read an existing run by `idempotency_key`.
   - If present and `(card_id, agent_id, requested_by)` matches exactly: return
     the same logical run (`created=False`) without changing state, lease,
     fencing token, timestamps, or card. Append a replay audit event; commit.
     This handles a client timeout after a successful commit, including when
     the card has since moved out of `ready`.
   - If present with a different fingerprint (different card, agent, or
     requester): raise `AgentRunIdempotencyConflictError`, rollback, emit
     sanitized conflict event.
4. Require card `status == 'ready'`; else `AgentRunIneligibleCardError`.
5. Check the active run for the card (`claim_state='claimed'`):
   - active with `now < lease_expires_at` -> `AgentRunClaimConflictError`
     (`active_run_exists`) carrying `active_run_id`;
   - active with `now >= lease_expires_at` -> `AgentRunRecoveryRequiredError`
     (`stale_claim_recovery_required`) carrying `active_run_id`; never
     auto-release or auto-take-over.
6. Allocate `run_id`, monotonic `fencing_token`, and audit event ID inside the
   same transaction from `counters`.
7. Insert the `agent_runs` row (`claim_state='claimed'`, initial
   `heartbeat_at=now`, explicit `lease_expires_at`) and one sanitized
   `agent_runs_events` row (`agent_run.claim.accepted`) in the same
   transaction.
8. Commit. Any error (including unique-constraint backstop races) rolls back
   run row, counter allocation, fencing increment, and audit row together;
   unique races are translated to safe conflicts/replays, never raw `500`.

The partial unique index on active `card_id` and unique `idempotency_key` are
database-level backstops. They ensure exactly one winner even if an
application race slips past the explicit checks.

### 4.1 SQLite concurrency considerations

- SQLite serializes writers. `BEGIN IMMEDIATE` takes the write lock before the
  eligibility/idempotency reads, avoiding deferred-transaction upgrade failures
  and read-then-write races.
- The existing connection timeout waits for a competing writer; failed or
  rejected transactions roll back all writes, including counter increments.
- Partial unique indexes are supported by current SQLite and enforce the
  one-active-run-per-card invariant.

### 4.2 PostgreSQL concurrency considerations

- `SELECT ... FOR UPDATE` on the card row serializes competing claims for the
  same card and serializes against card status updates, which already use the
  same row lock in `app/cards/repository.update_card`.
- A conditional `UPDATE`/insert `ON CONFLICT` approach is also valid for
  Postgres, but must remain a single statement or be protected by row/advisory
  locking so eligibility, active-run check, and insert stay one atomic unit.
- A transaction-scoped advisory lock keyed by card ID is an acceptable
  alternative if row locks are unavailable; it must release on rollback.
- The same partial unique index and unique idempotency constraint exist in
  PostgreSQL; offline SQL must contain no SQLite-only syntax (`rowid`,
  `BEGIN IMMEDIATE`, PRAGMAs).
- No cross-backend locking SQL is emitted to the wrong dialect; the existing
  `backend_for`/`app.sql` seam handles placeholders only.

## 5. Idempotency, crash, retry, and recovery rules

| Scenario | Required behavior |
|---|---|
| Validation failure | No transaction write, no rows, no counter increment; sanitized rejection event. |
| Fail mid-transaction | Full rollback: no run row, no event row, no card change, counter/fencing allocation released. |
| Concurrent claims for one Ready card | Exactly one commit succeeds; other claimers get deterministic conflict (or replay only if they used the exact same key/fingerprint); only one active run exists. |
| Client timeout after commit / lost response | Retry with same idempotency key returns the same run with `created=False`; no second run, no lease/fencing rewrite, no duplicate side effect. Replay works even if card status moved out of Ready. |
| Duplicate webhook/retry with same key | Same replay behavior; key is globally unique and fingerprinted to card+agent+requester. |
| Same key with different card/agent/requester | Rejected as `AgentRunIdempotencyConflictError`; existing run untouched. |
| Competing active claim (different key) | Rejected with conflict identifying `active_run_id`; no card/run mutation. |
| Stale lease (`now >= lease_expires_at`) | Claim is rejected with recovery-required; never auto-expires/steals; no duplicate execution. |
| Explicit stale recovery | `recover_stale_claim` requires state `claimed`, expired lease, matching `expected_fencing_token`, known actor shape, and `now`; transitions `claimed -> expired` by compare-and-set, updates `updated_at`, appends sanitized recovery audit row/event. It never creates a replacement run or executes anything. |
| Retry same key after recovery | Returns the original (expired) run; never resurrects or duplicates it. |
| New claim after recovery | Only after card is still eligible/Ready and an explicit new key: creates a new run ID with a strictly greater fencing token. |
| Recovery with active lease / wrong fence / non-active state | Rejected with `AgentRunRecoveryConflictError`; no write. Future workers must present the current fencing token/lease condition. |
| Future heartbeat/lease renewal | Schema carries `lease_expires_at` and `heartbeat_at`; heartbeat update API and worker behavior are deferred. Future renewals must compare-and-set on fencing token and preserve single active run. |

Fencing tokens are globally monotonic so a stale worker can never overwrite a
newer claim for the same card. No heartbeat updater, lease renewal, worker
process, or takeover loop is implemented in C1d-1b.

## 6. Sanitized audit contract

Committed transitions persist one `agent_run_events` row in the same
transaction as the run mutation and emit one sanitized event through
`app.security_logging.log_security_event` on the existing `cards.security`
logger. Rejected/conflicting attempts have no committed run/event row because
the transaction rolls back, but still emit one sanitized process-log event.

Event names (fixed allow-list):

- `agent_run.claim.accepted` — `success`, run_id/card_id/agent_id/actor_id.
- `agent_run.claim.replayed` — `success`, existing run_id/card_id/agent_id.
- `agent_run.claim.conflict` — `failure`, fixed reason plus safe IDs; includes
  existing `run_id`/`active_run_id` where applicable.
- `agent_run.claim.rejected` — `failure`, fixed reason plus safe IDs.
- `agent_run.claim.recovered` — `success`, run_id/card_id/agent_id/actor_id and
  fixed reason (`stale_lease_expired`).

Allow-listed metadata only: event name, outcome, integer IDs, fixed reason
codes, timestamp. Never card content, prompt/instructions, idempotency key,
commands, paths, environment values, tokens, secrets, raw exceptions, or
stack traces. The tests pin absence of sensitive card/key text in both the
security log payload and persisted event rows.

## 7. Workflow compatibility and open decisions

The five-stage workflow (`spec -> ready -> in_progress -> review -> done`) and
`ALLOWED_TRANSITIONS` are unchanged. Claiming a Ready card creates only a
claim/run record; it never writes `in_progress` or any other card field.

Explicit open decisions before or during later phases:

1. **D1 six-stage/rework mapping:** continue documenting without implementing.
2. **D3/P1 assignment eligibility:** whether `assignee_id == agent_id` is
   required for Runner pickup; C1d-1b stays status-only unless approved.
3. **Card deletion with run history:** FK restrict behavior and API response
   (`409` vs explicit archival) before run rows exist in production.
4. **Recovery/cancellation authority:** who may call explicit stale recovery;
   C1d-1b validates actor shape only and grants no new role policy.
5. **Heartbeat/renewal and lease duration config values:** schema supports
   fields; numeric TTL/policy remains open.
6. **Retention/shipping of persisted audit rows and logs:** propose 90-day
   retention but no policy is approved or implemented now.
7. **Migration availability:** reviewed additive `0004_agent_runs` plus
   SQLite bootstrap/Alembic parity and offline PostgreSQL SQL approvals before
   C1d-1b writes schema.
8. **Optional per-run approval:** still not mandatory; human-approved Ready is
   the eligibility gate. C1b pure model remains unchanged/available.

## 8. C1d-1a test specification and failing-before evidence

New file `tests/test_agent_run_persistence.py` uses only the existing isolated
temporary SQLite fixture (`tests/conftest.py`); it never touches real
`cards.db`, `.env`, PostgreSQL, network, or credentials. It lazily resolves
the expected C1d-1b contract module and fails with an explicit
"not implemented" assertion instead of a collection/import error.

Focused behaviors covered:

- Schema tables/columns, no prompt/secret columns, FKs, unique idempotency,
  partial unique active-card constraint, and database-level active-run
  backstop.
- Accepted claim persists one run tied to Ready card/agent/requester with
  lease, heartbeat, fencing token, audit row, and no card-status mutation.
- Ineligible statuses and missing card, non-agent identity, and malformed
  inputs are rejected with no rows.
- Idempotent replay returns the same logical run (including after card status
  changes) and collisions across card/agent/requester are rejected.
- Concurrent multi-agent claims produce exactly one winner and deterministic
  conflicts; active-card conflict identifies the active run; no duplicate rows.
- Expired lease is never silently taken over; explicit audited recovery uses
  fencing compare-and-set, rejects active lease/wrong fence, and a later new
  claim receives a higher fencing token.
- Forced mid-transaction database failure rolls back run, event, run ID, and
  fencing allocation; sanitized audit events/persisted rows exclude card
  content, prompts, idempotency keys, and secrets.

Command used to capture failing-before evidence:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_agent_run_persistence.py -v
```

Observed C1d-1a failing-before result (against HEAD `3f0c213` with no
persistence implementation):

```text
38 failed, 1 warning in 6.81s
```

Failure classification:

- 3 schema tests failed with explicit `AssertionError: C1d-1b schema is not
  implemented: missing table agent_runs` assertions (both `agent_runs` and
  `agent_run_events` are absent).
- 35 claim/persistence/audit tests failed with explicit `AssertionError:
  C1d-1b persistence/claim contract is not implemented: missing module
  app.agent_runs.service` from the lazy contract proxy in each test body (not
  collection/import or fixture setup errors).
- The single warning is the pre-existing PyMuPDF `fitz` deprecation warning,
  unrelated to this work.

No test failures arise from invalid test SQL, missing fixtures, or data
mistakes. No production implementation is added to turn them green in
C1d-1a.

## 9. Proposed C1d-1b implementation and acceptance criteria

C1d-1b should implement only the additive persistence/claim slice:

1. Add reviewed additive migration `0004_agent_runs` and matching SQLite
   bootstrap DDL/counter seeding; preserve all existing rows/revisions; no
   online PostgreSQL migration.
2. Add `app/agent_runs/repository.py` and `service.py` implementing the
   contract above using raw SQL/database helpers and `BEGIN IMMEDIATE`/row
   locks per backend, with transaction rollback and sanitized audit events.
3. Keep `app/agent_runner.py`, endpoints, card workflow/statuses, frontend,
   configuration, credentials, and execution boundary unchanged; execution
   remains disabled and refused.
4. Make `tests/test_agent_run_persistence.py` pass, keep all existing
   C1a/C1b, concurrency, authorization, schema/migration, and PostgreSQL
   offline tests green, and add schema/migration parity coverage in the
   existing migration test pattern.
5. Do not add any worker, heartbeat loop, container, worktree, Git/network
   operation, or credential provisioning. Recovery is an explicit function
   only.

C1d-1b acceptance: atomic one-winner claim on isolated SQLite with
PostgreSQL-compatible SQL/locking design, idempotent replay/collision
semantics, exactly one active run per card enforced by constraint, full
rollback on failure, explicit audited fence-checked stale recovery, sanitized
audit rows/events, and all existing safety boundaries preserved.
