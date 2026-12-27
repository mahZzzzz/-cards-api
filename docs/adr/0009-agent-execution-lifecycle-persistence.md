# ADR 0009: Agent execution lifecycle persistence contract (C5a)

- **Status:** Design proposal and failing-first test contract only. **No
  lifecycle persistence module, repository, schema, migration, counter,
  endpoint, worker, queue, dispatcher, executor, configuration, or frontend
  change is implemented by C5a.** `AGENT_RUNNER_ENABLED` remains
  default-disabled and `AgentRunner.request_execution` still refuses every
  call.
- **Date:** 2026-12-27
- **Branch:** `feature/agent-runner` (expected HEAD `d117df6`)
- **Scope:** Specify the additive relational persistence contract for the C4
  deterministic execution lifecycle (`app/agent_runs/lifecycle.py`) and add a
  focused failing-first contract test file for the separately approved C5b
  persistence implementation. C5a modifies no application code, schema,
  migration, API, frontend, CI, or configuration.
- **Related:** `docs/adr/0002-agent-runner-contract.md`,
  `docs/adr/0004-agent-runner-requirements-traceability.md`,
  `docs/adr/0005-agent-run-persistence-claim.md`,
  `docs/adr/0006-agent-worker-selection-claim.md`,
  `docs/adr/0007-agent-worker-trust-isolation.md`,
  `docs/adr/0008-agent-execution-lifecycle-contract.md`,
  `app/agent_runs/lifecycle.py`, `app/agent_runs/service.py`,
  `app/agent_runs/repository.py`, `app/agent_runs/trust.py`,
  `app/agent_runs/isolation.py`, `database.py`, `app/sql.py`,
  `app/data_migration/spec.py`, `migrations/versions/0004_agent_runs.py`,
  `tests/test_agent_execution_lifecycle_contract.py`,
  `tests/test_agent_run_persistence.py` (existing),
  `tests/test_agent_execution_lifecycle_persistence.py` (new).

## 1. Context, boundaries, and non-goals

C1d persists the atomic claim row (`agent_runs`) with `claim_state`
(`claimed` / `expired` / `released`), a monotonic `fencing_token`, lease
timestamps, global idempotency key, and sanitized claim audit rows
(`agent_run_events`). C2b/C3b add worker selection, fake-authority trust
primitives, and isolation policy. C4b implements the pure, non-executable
ten-state lifecycle contract in `app/agent_runs/lifecycle.py`:

`claimed → preparing → prepared → running → testing → delivery_pending →
delivered | failed | cancelled | timed_out`.

C5a connects that contract to durable storage by design only. The database is
already authoritative for claim rows and cards; this proposal adds one
canonical lifecycle row and one append-only sanitized transition audit log per
run. The C4 state machine remains authoritative for legality; persistence does
not invent new lifecycle states or transitions.

Explicit prohibitions in C5a:

- No changes to `app/`, `frontend/`, `database.py`, existing tests,
  `migrations/`, `scripts/`, `.github/`, configuration, `.env`, or real
  `cards.db` / PostgreSQL data. No new runtime dependency.
- No worker loop, scheduler, queue, outbox dispatcher, subprocess, shell,
  Docker/container, worktree, Git command, network call, LLM call, credential
  issuance/storage beyond the existing in-process prototype authority, or real
  agent/worker accounts.
- No changes to the five existing card statuses
  (`spec`/`ready`/`in_progress`/`review`/`done`), card endpoints, role rules,
  or existing claim/recovery behavior. Card status transitions remain
  untouched by lifecycle persistence; a card remains outside the run's write
  authority.
- Leave the untracked `web/` directory and any existing stash untouched. No
  commit, push, merge, branch change, or deployment.

### 1.1 Separation of the three state spaces

| State space | Owner | Values | Lifecycle persistence behavior |
|---|---|---|---|
| Claim state | C1d `agent_runs.claim_state` | `claimed`, `expired`, `released` | Read and revalidated inside the transaction; never rewritten by lifecycle transitions |
| Card workflow status | Existing cards workflow | `spec`, `ready`, `in_progress`, `review`, `done` | Read and revalidated (`ready`, assigned to the run's agent) for worker transitions; never written |
| Execution lifecycle state | C4 contract persisted by C5b | ten C4 states listed above | Written only through the CAS/audit functions in this ADR |

Recovery closes the lifecycle record and records recovery timestamps/audit
only. Stale-claim expiry/release remains C1d recovery with its existing
fencing and one-active-claim-per-card index; C5b never creates a replacement
run, never transfers ownership, and never updates `agent_runs.claim_state` or
card status.

## 2. Proposed additive relational schema (C5b only)

One new Alembic revision, proposed `0005_agent_lifecycle_persistence`, would
revise `0004_agent_runs`. It adds only two tables and their indexes/FKs. All
identifiers use the existing SQLite/Alembic pattern `INTEGER` on SQLite and
`BIGINT` on PostgreSQL (`BIG_INTEGER = BigInteger().with_variant(Integer,
"sqlite")`); timestamps are non-negative Unix-epoch integer seconds.
`TRANSITION`/sequence ordering uses the natural per-run key so no new global
counter is required; existing counters and claim allocation are untouched.

### 2.1 `agent_run_lifecycle` — one current canonical row per run

| Column | SQLite / PostgreSQL type | Constraints / meaning |
|---|---|---|
| `run_id` | INTEGER / BIGINT | `PRIMARY KEY` (one lifecycle per run); `NOT NULL REFERENCES agent_runs(id)` (default restrict) |
| `card_id` | INTEGER / BIGINT | `NOT NULL REFERENCES cards(id)`; copied from authoritative run/card transactionally, never trusted from caller |
| `agent_id` | INTEGER / BIGINT | `NOT NULL REFERENCES users(id)`; assigned agent identity, not a coordinator authority |
| `worker_id` | TEXT | `NOT NULL CHECK(length(worker_id) BETWEEN 1 AND 128)`; bounded non-secret Worker identity label (never a credential or secret) |
| `fencing_token` | INTEGER / BIGINT | `NOT NULL CHECK(fencing_token > 0)`; C1d fencing counter snapshot used to reject stale workers; not a Worker credential |
| `state` | TEXT | `NOT NULL CHECK(state IN (ten C4 states))`; starts at `claimed` |
| `transition_seq` | INTEGER / BIGINT | `NOT NULL DEFAULT 0 CHECK(transition_seq >= 0)`; monotonic per-run version, `0` at creation and incremented by exactly one per committed state-changing transition; CAS version |
| `last_transition_id` | TEXT | `NULL` or bounded printable transition ID (`CHECK(length(...) BETWEEN 1 AND 128)`); updated to the winning transition ID |
| `last_reason` | TEXT | `NULL` or fixed allow-listed reason code (`CHECK(length(...) BETWEEN 1 AND 128)`); never free text |
| `requires_reconciliation` | INTEGER | `NOT NULL DEFAULT 0 CHECK(requires_reconciliation IN (0, 1))`; set for ambiguously dispatched external effects or recovery with a started delivery effect; blocks all further automatic transitions |
| `recovery_required_at` | INTEGER / BIGINT | `NULL CHECK(... >= 0)`; timestamp the interrupted/ambiguous recovery condition was recorded |
| `recovered_at` | INTEGER / BIGINT | `NULL CHECK(... >= 0)`; timestamp explicit audit recovery closed the interrupted run; `CHECK(recovered_at IS NULL OR recovery_required_at IS NOT NULL)` |
| `created_at` | INTEGER / BIGINT | `NOT NULL CHECK(... >= 0)` |
| `updated_at` | INTEGER / BIGINT | `NOT NULL CHECK(... >= 0)` |

There is no prompt, instruction, card title/description/content, command,
script, diff, stdout/stderr, output, raw credential, credential hash, token
secret, or arbitrary JSON payload column. Card/agent eligibility is checked
from the authoritative rows inside the transaction; copied IDs are for
traceability/audit joins only. Identity/role/card-status drift is rejected at
the next boundary rather than changing the stored lifecycle silently.

### 2.2 `agent_run_lifecycle_transitions` — append-only sanitized transition/audit log

One row is appended for each committed creation or transition; failed,
rejected, rolled-back, or replayed requests append nothing. There is no
update/delete service API; retention/archival is an explicit open operator
decision (no assumption of unbounded retention and no automatic pruning in
C5b). Because the C4 graph is acyclic and terminal states have no outgoing
transitions, each run has at most seven rows (creation plus at most six state
changes), so per-run audit growth is inherently bounded as well as each text
field being length-bounded.

| Column | SQLite / PostgreSQL type | Constraints / meaning |
|---|---|---|
| `run_id` | INTEGER / BIGINT | `NOT NULL REFERENCES agent_run_lifecycle(run_id)`; PK part 1 |
| `transition_seq` | INTEGER / BIGINT | `NOT NULL CHECK(transition_seq >= 0)`; PK part 2; `0` creation row, then monotonically `previous + 1` matching lifecycle version |
| `transition_id` | TEXT | `NULL` only for creation row; otherwise bounded printable ID (`CHECK(... IS NULL OR length BETWEEN 1 AND 128)`); idempotency key scoped to run, never a secret |
| `from_state` | TEXT | `NULL` only for creation row; otherwise one of the ten C4 states |
| `to_state` | TEXT | `NOT NULL CHECK(... IN (ten C4 states))` |
| `reason` | TEXT | `NULL` or fixed closed reason code (`CHECK(length(...) BETWEEN 1 AND 128)`); no free text |
| `event` | TEXT | `NOT NULL CHECK(event IN ('agent_run.lifecycle.created', 'agent_run.lifecycle.transitioned', 'agent_run.lifecycle.recovered', 'agent_run.lifecycle.reconciliation_required'))` |
| `actor_kind` | TEXT | `NOT NULL CHECK(actor_kind IN ('worker', 'human', 'recovery'))`; fixed actor category, no credential data |
| `actor_id` | INTEGER / BIGINT | `NULL` or `REFERENCES users(id)`; only for authenticated human cancellation actor |
| `worker_id` | TEXT | `NULL` or bounded `CHECK(length(...) BETWEEN 1 AND 128)` Worker identity label; never a Worker credential/token |
| `requires_reconciliation` | INTEGER | `NOT NULL DEFAULT 0 CHECK(requires_reconciliation IN (0, 1))`; mirrors whether this transition requires reconciliation |
| `created_at` | INTEGER / BIGINT | `NOT NULL CHECK(... >= 0)` |

Constraints/indexes:

- `PRIMARY KEY (run_id, transition_seq)` — one row per run/version, total
  order, and no duplicate sequence.
- `CREATE UNIQUE INDEX ux_agent_run_lifecycle_transitions_idempotency ON
  agent_run_lifecycle_transitions(run_id, transition_id) WHERE transition_id IS
  NOT NULL;` — partial unique index supported by both SQLite and PostgreSQL,
  enforcing at most one committed row per `(run_id, transition_id)`.
- `UNIQUE (run_id)` on `agent_run_lifecycle` via its primary key enforces one
  canonical lifecycle per run.
- Foreign keys above use default restrict behavior; no cascading deletion of
  lifecycle history. Card/run deletion with history remains an explicit
  library/operator decision (CARDS delete behavior is not changed in C5b).

### 2.3 Migration and bootstrap parity

C5b must add the revision and mirror `database.initialize_database()` SQLite
DDL byte/structure-equivalently to the migrated SQLite schema, following
`0004_agent_runs` conventions:

- Fresh SQLite bootstrap and `alembic upgrade head` on a disposable temporary
  SQLite database must have identical columns, checks, foreign keys, PKs, and
  partial unique index shape for both new tables (pinned by tests).
- PostgreSQL receives reviewed offline SQL only; online PostgreSQL migrations
  remain disabled. DDL uses `BIG_INTEGER` and the partial index `WHERE`
  predicate rendered for both dialects; no SQLite-only pragmas/`rowid` syntax.
- Existing revisions/tables/rows/counters are untouched. Downgrade drops only
  the new index/tables; no lifecycle data is silently migrated from card or
  claim state.
- C5b updates migration/bootstrap parity metadata (`tests/test_alembic_schema.py`
  `APP_TABLES`/`HEAD_REVISION`, `app/data_migration/spec.py`
  `EXPECTED_ALEMBIC_REVISION`, and corresponding tests) as required; C5a does
  not edit those existing files.

## 3. Proposed module contract (`app.agent_runs.lifecycle_persistence`, C5b only)

Public constants/records/errors (non-I/O records; storage functions own all
SQL/transaction I/O):

- `LIFECYCLE_TABLE = "agent_run_lifecycle"`,
  `LIFECYCLE_TRANSITION_TABLE = "agent_run_lifecycle_transitions"`.
- Event constants: `LIFECYCLE_EVENT_CREATED = "agent_run.lifecycle.created"`,
  `LIFECYCLE_EVENT_TRANSITIONED = "agent_run.lifecycle.transitioned"`,
  `LIFECYCLE_EVENT_RECOVERED = "agent_run.lifecycle.recovered"`,
  `LIFECYCLE_EVENT_RECONCILIATION_REQUIRED = "agent_run.lifecycle.reconciliation_required"`.
- Fixed reason-code allow-list (`LIFECYCLE_REASON_CODES`, closed set, e.g.
  `preparation_planned`, `manual_cancellation`, `worker_interrupted`,
  `worker_failed`, `worker_timeout`, `delivery_complete`, `existing_pr_reused`,
  `no_changes`, `tests_failed`, `partial_changes`, `branch_exists`,
  `pull_request_conflict`, `push_failed`, `pull_request_failed`,
  `delivery_outcome_ambiguous`); any other caller reason (including free text
  or card/command/prompt-like strings) is rejected as `invalid_request` and
  never stored. `reason` is `None` or one of these codes only. A committed
  transition with reason `delivery_outcome_ambiguous` or
  `pull_request_conflict` sets `requires_reconciliation=1` and
  `recovery_required_at=now` while leaving `recovered_at=NULL`; explicit
  recovery sets both recovery timestamps.
- Frozen `RunLifecycleState` fields: `run_id`, `card_id`, `agent_id`,
  `worker_id`, `fencing_token`, `state`, `transition_seq`,
  `last_transition_id`, `last_reason`, `requires_reconciliation`,
  `recovery_required_at`, `recovered_at`, `created_at`, `updated_at`.
- Frozen `LifecycleTransitionResult(record: RunLifecycleState, applied: bool,
  replayed: bool)`: fresh commit has `applied=True, replayed=False`;
  idempotent retry has `applied=False, replayed=True` and the unchanged
  committed record.
- Frozen `LifecycleTransitionEvent` mirroring the audit row fields.
- Fixed-reason persistence errors: `RunLifecyclePersistenceError` base with
  `.reason`; `RunLifecycleAlreadyExistsError` (`lifecycle_exists`),
  `RunLifecycleNotFoundError` (`lifecycle_not_found`),
  `RunLifecycleVersionConflictError` (`lifecycle_version_conflict`),
  `RunLifecycleIdempotencyConflictError` (`transition_id_conflict`),
  `RunLifecycleReconciliationRequiredError` (`reconciliation_required`), and
  sanitized `RunLifecyclePersistenceError` translation for unexpected DB
  failures (`persistence_failure`, no raw SQL/exception echo; raised by the
  base class with that default reason). Credential/claim/card/transition/
  policy failures reuse the existing C4 `lifecycle.RunLifecycle*` error
  hierarchy and fixed reasons.

Functions:

- `create_run_lifecycle_state(*, run_id, authority, credential, now) ->
  RunLifecycleState` — verifies a `run.prepare` Worker credential matching the
  stored claim worker context, active claim/fence/lease, Ready card assignment,
  and agent-role user; inserts the lifecycle at `claimed` with
  `transition_seq=0` and a creation audit row (`transition_id=NULL`,
  `event=agent_run.lifecycle.created`, `actor_kind='worker'`, worker label).
  Duplicate creation fails closed with `lifecycle_exists` and no overwrite.
- `get_run_lifecycle_state(run_id) -> RunLifecycleState | None` and
  `list_lifecycle_transition_events(run_id) -> tuple[LifecycleTransitionEvent,
  ...]` — authoritative read-back after restart.
- `apply_preparation_plan(*, run_id, plan, expected_transition_seq,
  transition_id, authority, credential, now) -> LifecycleTransitionResult` —
  accepts a C4 `RunPreparationPlan` returned by the pure planner, verifies its
  record/isolation spec identities match the persisted run/lifecycle and the
  authoritative claim/card/agent boundary, and atomically persists the
  `claimed → preparing` transition with fixed reason `preparation_planned`
  (bare `apply_run_lifecycle_transition` to `preparing` remains refused with
  `preparation_plan_required`).
- `apply_run_lifecycle_transition(*, run_id, target_state,
  expected_transition_seq, transition_id, reason=None, authority, credential,
  now) -> LifecycleTransitionResult` — worker-authorized deterministic
  transition using C4 legality/scope rules and full boundary revalidation.
  `target_state='cancelled'` remains refused with
  `cancellation_authority_required`; `target_state='preparing'` requires the
  preparation-plan API.
- `cancel_run_lifecycle_state(*, run_id, actor, expected_transition_seq,
  transition_id, now, delivery_effect_started=False,
  reason='manual_cancellation') -> LifecycleTransitionResult` — authenticated
  human `admin`/`member` authority only; non-terminal lifecycle, no
  ambiguity/started delivery effect; records fixed `manual_cancellation`
  reason, `actor_kind='human'`, `actor_id`.
- `recover_interrupted_lifecycle(*, run_id, expected_transition_seq,
  transition_id, authority, credential, now, target_state='failed',
  reason='worker_interrupted', delivery_effect_started=False) ->
  LifecycleTransitionResult` — requires `run.cleanup` Worker credential
  matching the lifecycle worker/fence, active claim, and expired lease
  (`now >= lease_expires_at`); target only `failed` or `timed_out`; records
  `recovery_required_at=now`, `recovered_at=now`, and fixed reason; if
  `delivery_effect_started` is true, reason is forced to
  `delivery_outcome_ambiguous`, `requires_reconciliation=True`, and audit
  event is `agent_run.lifecycle.reconciliation_required`. Never creates or
  resumes a run, never modifies card status/claim state, never replays an
  external effect.

## 4. Transactional CAS, validation, and idempotency rules

Every mutating function executes in one database transaction and takes a write
lock before reading state used for the decision:

- **SQLite:** `database._begin_sqlite_write(connection)` /
  `repository.begin_write(connection)` issues `BEGIN IMMEDIATE` before any
  read-modify-write; foreign keys are enabled on the connection. Any error
  rolls back state, transition audit row, and sequence change together.
- **PostgreSQL:** explicit transaction with row locks in a fixed order
  (`cards` → `agent_runs` → `agent_run_lifecycle` → `users` as needed) using
  `SELECT ... FOR UPDATE`, followed by a conditional CAS `UPDATE` and unique
  constraints as backstops. No SQLite-only SQL is emitted offline; backend
  detection uses the existing `app/sql.py` seam.

Inside that single transaction, in order:

1. **Credential/scope revalidation:** call existing trust/isolation/C4
   authorization semantics (`run.prepare` for creation/preparation/preparing→
   prepared, `run.execute` for later worker transitions/failures,
   `run.cleanup` for recovery). Caller-supplied role/mapping/raw token/stale
   snapshots are never trusted; only the verified sealed principal and
   authoritative DB rows are used. Human cancel revalidates the human
   principal role/ID instead of a Worker credential.
2. **Authoritative load and boundary revalidation:** lock/read
   `agent_runs`, `cards`, and `users` and compare identities to the persisted
   lifecycle. Reject with the existing fixed C4 reasons:
   `claim_not_active`, `stale_fencing_token`, `lease_expired`,
   `card_not_found`, `card_not_ready`, `card_assignment_missing`,
   `card_assignment_mismatch`, `agent_identity_invalid`, and credential trust
   reasons (`insufficient_scope`, `invalid_credential`, expired/revoked/etc.).
   C4 `transition_run_lifecycle`/`cancel_run_lifecycle`/
   `recover_interrupted_run` validation determines state-transition legality.
3. **Idempotency-first lookup:** look up `(run_id, transition_id)` in
   `agent_run_lifecycle_transitions`. If found and its `to_state` equals the
   requested target (and the operation is the same transition kind), return
   the current committed record unchanged with `applied=False, replayed=True`
   and append nothing — even if `expected_transition_seq` is the old version
   or the state is now terminal. If the same `transition_id` is reused for a
   different target, fail closed with `transition_id_conflict` and append
   nothing. A new `transition_id` for a same-state/terminal target fails via
   C4 legality (`invalid_transition`/`terminal_state`).
4. **Reconciliation lock:** if the persisted lifecycle has
   `requires_reconciliation=1`, every new transition, cancellation, or
   recovery fails closed with `reconciliation_required` and no write; only an
   explicit future approved reconciliation workflow may resolve it (not
   implemented in C5b).
5. **CAS version check:** require `expected_transition_seq ==
   lifecycle.transition_seq`; otherwise fail with
   `lifecycle_version_conflict` and no write/audit. This distinguishes a
   stale competing request from an exact idempotent retry. The conditional
   `UPDATE ... WHERE run_id=? AND transition_seq=? AND fencing_token=? AND
   state=?` must affect exactly one row; insertion of the audit row and update
   are in the same transaction, and `(run_id, transition_seq)` plus the
   partial idempotency unique index prevent duplicate events/sequences even
   under races. Two competing transitions at the same expected version have
   exactly one winner; the loser sees the version conflict (or state/terminal
   rejection after re-read) and writes nothing.
6. **Atomic write:** update lifecycle row (`state`, `transition_seq = old + 1`,
   `last_transition_id`, `last_reason`, `requires_reconciliation`,
   recovery timestamps as applicable, `updated_at=now`) and append the single
   sanitized audit row with the new sequence/event/reason/actor fields, then
   commit. Any failure (constraint, lock/CAS mismatch, audit insert, injected
   error) rolls back both writes; no partial state or orphan audit row exists.

## 5. Crash/restart, recovery, and external-effect gaps

### 5.1 Commit and restart behavior

The database transaction is the single durability boundary. After a process
restart, all decision-making reads back the committed lifecycle row and audit
log from the configured database; there are no in-memory lifecycle caches or
silent state reconstruction from card/claim rows. A crash before commit leaves
the previous state and audit intact; a retry with the same `transition_id`
applies once. A crash after commit but before sending the response causes the
client to retry; idempotency returns the exact committed record with
`replayed=True` and no second audit row/state increment.

### 5.2 Crash recovery and stale workers

A crashed worker's claim remains in `agent_runs` until lease expiry and cannot
be taken over by another worker. `recover_interrupted_lifecycle` requires
trusted `run.cleanup` authority, matching fence, active claim, expired lease,
and explicit audit; it only closes the lifecycle (`failed`/`timed_out`) and
does not create a replacement run, resume work, or replay delivery. Stale
fencing tokens, expired leases, inactive claims, reassigned cards, changed
card statuses, and agent-role drift fail closed at every boundary. Recovery
timestamps pin when the interruption condition was recognized
(`recovery_required_at`) and when recovery closed it (`recovered_at`).
Recovery never transfers card/run ownership or rewrites claim/card state.

### 5.3 Durable operation intent/outbox evaluation (not built in C5b)

No external execution exists in C5b, but DB transactions alone can never
provide exactly-once execution of a non-transactional external effect (Git
push/PR, container start, LLM call, workspace operation). The three crash
windows are:

1. **After intent commit, before dispatch:** the lifecycle may say
   `delivery_pending`/`running` while nothing external started; an automatic
   retry could be safe only if a durable claim proves dispatch never began.
2. **After dispatch, before acknowledgement/response:** the side effect may
   have happened while the DB has no success/failure result (or the response
   was lost). The outcome is unknown/ambiguous and must not be auto-assumed
   succeeded, failed, or retried.
3. **After side-effect completion, before ACK commit:** outcome is again
   unknown from the database perspective even if the external system may have
   succeeded; re-dispatch risks duplicate PRs/commits/containers.

Evaluation: a durable intent/outbox record is **required before any phase
that actually dispatches external effects**; it is deliberately not part of
C5b's minimal schema because C5b builds no dispatcher/worker. The recommended
future additive contract (separately approved schema/phase) is one
`agent_run_operation_intents` row per allow-listed operation with bounded
operation kind/sequence, run/lifecycle linkage, fence, state
`intent_recorded → dispatch_claimed → acknowledged | outcome_unknown/
reconciliation_required → reconciled`, and unique idempotency key. Dispatching
must persist `dispatch_claimed` before the external call under the CAS/fence
transaction; after any crash/restart, any intent in `dispatch_claimed` or
unknown state becomes `reconciliation_required` and is **never automatically
re-dispatched**. An explicit, audited operator/human reconciliation decision
(not automatic) records the observed outcome. C5b instead records
ambiguous/started-delivery transitions as terminal `failed` with
`reason=delivery_outcome_ambiguous` and `requires_reconciliation=1`, which
blocks automatic follow-up transitions. No exactly-once external guarantee is
claimed from DB transactions alone.

## 6. Audit safety, bounds, and retention

- Only identifiers, states, fixed event/outcome/reason codes, actor category/
  human ID, bounded worker label, timestamps, sequence, bounded transition ID,
  and reconciliation flag may be persisted in the two new tables.
- Raw Worker credentials/opaque secrets/credential hashes are never stored;
  only the existing prototype `worker_id` label is stored and the credential
  lives in memory only. `fencing_token` is the C1d monotonic counter, not a
  bearer credential.
- No card title/description/acceptance text, prompts, model instructions,
  tool commands, generated commands/paths, stdout/stderr, diffs, raw agent
  output, exception text, or arbitrary metadata are stored. Free-text reasons
  and oversized/control-character transition IDs are rejected before write;
  errors/logs carry fixed codes only and never echo supplied secret payloads.
- All text fields have DB `CHECK` length bounds (worker ID/transition ID/
  reason/`last_*` ≤128 where applicable) and fixed closed-set checks for
  states/events/actor kinds/booleans; no unbounded JSON/blob columns.
- Audit rows are append-only (no update/delete public operations). Per-run row
  count is bounded by the C4 acyclic state machine (≤7 including creation);
  cross-run retention/purge/archival is not assumed and remains an explicit
  open operator/security decision before production deployment.
- Failure/rejection attempts do not persist raw payloads; security logging,
  if added in C5b, must reuse fixed sanitized `cards.security` event/reason
  codes and never include credentials/card content/free text.

## 7. C5b implementation scope and acceptance criteria

**Approved-safe C5b work (no external executor):**

1. Add the `0005_agent_lifecycle_persistence` Alembic revision (offline
   PostgreSQL-compatible DDL), matching `database.initialize_database()`
   bootstrap DDL/indexes, with downgrade dropping only the new index/tables.
   Update only the migration/bootstrap parity metadata/tests required by the
   new revision; do not modify existing revisions or bootstrap behavior for
   existing tables.
2. Add `app/agent_runs/lifecycle_persistence.py` (and, only if needed, a
   minimal repository helper module) implementing the constants, records,
   errors, transactional CAS/idempotency/audit/recovery/cancellation functions
   in §3–§4, reusing `lifecycle.py` legality and `trust`/`isolation`
   revalidation. No card/API/frontend/config/schema changes beyond the new
   tables/migration; no worker/executor/queue/dispatcher/container/Git/
   network/LLM/credential issuance or real accounts.
3. Keep `AGENT_RUNNER_ENABLED` default-disabled, `AgentRunner.request_execution`
   refusing all calls, and `worker.resolve_worker_principal` fail-closed.
4. Focused tests `tests/test_agent_execution_lifecycle_persistence.py` pass
   against disposable temporary SQLite databases and fake `.test` identities;
   all existing C1a–C4b tests, concurrency, authorization, migration, and
   offline PostgreSQL tests stay green. Existing C1d/C2b/C3b/C4 behavior and
   contracts remain unchanged.

**Acceptance criteria for C5b:**

- Initial creation is one-per-run, atomic with its creation audit row, and
  rejects forged/insufficient credentials, inactive claims, expired leases,
  stale fences, non-ready cards, assignment mismatches, and non-agent users
  with fixed C4 reasons and no writes.
- All C4 legal transitions persist with monotonic versions; invalid/skipped/
  backward/same-state/terminal transitions and bare `preparing` transitions
  fail with fixed C4 reasons and rollback state/audit.
- CAS version mismatch and competing transitions produce at most one winner;
  exact idempotent retries return the unchanged record with `replayed=True`
  and no extra audit/sequence; `transition_id` target conflicts fail with
  `transition_id_conflict` and no writes.
- Stale fencing/lease/claim, card reassignment/status changes, and agent-role
  drift reject before mutation; human-only cancellation and explicit recovery
  enforce C4 authority/ambiguity/timestamps; restart reads committed state and
  continues from its version.
- Ambiguous/started delivery outcomes set `requires_reconciliation=1`, block
  all automatic follow-up transitions with `reconciliation_required`, append
  only the single sanitized audit row, never auto-replay or create a second
  run, and leave card/claim state untouched.
- Audit rows contain only allow-listed bounded fields, no secrets/card text/
  prompts/commands/raw credentials, and failed attempts append nothing.
- Bootstrap vs migrated SQLite schema parity and offline PostgreSQL SQL
  generation both pass for the new tables/indexes; no real `cards.db`,
  `.env`, PostgreSQL, network, Docker/Git/subprocess, or real credentials are
  touched.
- Separate approval is still required for any C5c+ external executor,
  operation-intent/outbox dispatcher, container/Git/LLM/network/credential
  provisioning, production Worker authentication/attestation/revocation, or
  card-workflow/status changes; none are authorized or claimed here.

## 8. C5a failing-first tests

`tests/test_agent_execution_lifecycle_persistence.py` uses only the autouse
isolated temporary SQLite fixture and synthetic `.test` identities/fake
credentials. It lazily imports the proposed
`app.agent_runs.lifecycle_persistence` module behind an explicit
missing-contract assertion (no collection/import errors) and checks schema/
migration parity separately. It covers initial creation, valid/invalid
transitions, CAS/version conflicts, competing transitions, retries/conflicts,
stale fence/expired lease/released claim, card reassignment/status changes,
audit rollback/sanitization/bounds, restart/read-back/recovery timestamps,
ambiguous delivery/no-replay, and bootstrap/migration parity design. Expected
red baseline: every test fails inside the test body with an explicit C5b
not-implemented/missing-table/missing-revision assertion attributable to the
absent C5 persistence implementation.
