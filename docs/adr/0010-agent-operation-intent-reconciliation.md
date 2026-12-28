# ADR 0010: Agent operation intent and reconciliation contract (C6a)

- **Status:** Design proposal and failing-first contract tests only. **No
  operation-intent persistence module, schema, migration, dispatcher, executor,
  reconciliation endpoint, Worker/LLM/Git/container/network call, frontend,
  configuration, or production behavior is implemented by C6a.**
  `AGENT_RUNNER_ENABLED` remains default-disabled and
  `AgentRunner.request_execution` still refuses every call.
- **Date:** 2026-12-28
- **Branch:** `feature/agent-runner` (expected HEAD `55100dd`)
- **Scope:** Specify the additive durable operation-intent and reconciliation
  contract required before any later phase may dispatch an external or
  irreversible agent effect, plus focused failing-first tests for the separately
  approved C6b persistence implementation. C6a modifies no application code,
  schema, migration, API, frontend, CI, or configuration.
- **Related:** `docs/adr/0005-agent-run-persistence-claim.md`,
  `docs/adr/0007-agent-worker-trust-isolation.md`,
  `docs/adr/0008-agent-execution-lifecycle-contract.md`,
  `docs/adr/0009-agent-execution-lifecycle-persistence.md`,
  `app/agent_runs/lifecycle.py`, `app/agent_runs/lifecycle_persistence.py`,
  `app/agent_runs/isolation.py`, `app/agent_runs/trust.py`, `database.py`,
  `migrations/`, `tests/test_agent_execution_lifecycle_persistence.py`,
  `tests/test_agent_lifecycle_recovery_concurrency.py`,
  `tests/test_agent_operation_intent_contract.py` (new).

## 1. Context and non-goals

C5b persists the deterministic execution lifecycle and blocks automatic
follow-up transitions after an ambiguous delivery, but it intentionally does
not dispatch any external effect. A database transaction cannot make a
non-transactional external effect exactly-once. Without a durable pre-dispatch
marker, a process crash or lost response cannot distinguish "the external
effect never began" from "the external effect happened and the acknowledgement
was lost." Automatically replaying in that gap can duplicate a Git push, pull
request, container mutation, or billed model call.

C6a defines the missing durable operation-intent boundary and the explicit
reconciliation policy for those gaps. It is a persistence and policy design,
not an execution design:

- No Git command, push, pull request, container, worktree, subprocess, network
  request, LLM call, OCR call, or real Agent/Worker is started or authorized.
- No reconciliation code performs network I/O. Read-only external evidence is
  supplied by a future approved adapter or human review and verified by the
  trusted composition boundary.
- No operation is dispatched automatically by C6b. C6b only persists intents,
  state transitions, and reconciliation outcomes.
- Existing card, claim, lifecycle, API, security-header, audit, and legacy
  `assignee` behavior is unchanged.
- No real `cards.db`, `.env`, credentials, PostgreSQL instance, or production
  data is read or modified by the contract tests or C6b tests.

## 2. Core invariants

1. **Unique operation identity:** every durable operation intent has a globally
   unique bounded `operation_id`. Idempotency is additionally enforced by
   `(run_id, idempotency_key)`; replay of the same key and payload returns the
   existing record and never creates a second intent or second creation audit
   row. Same key with a different payload/operation type fails closed.
2. **Exactly one transaction per change:** intent creation or transition, its
   lifecycle association, and its append-only sanitized audit event commit or
   roll back together. A failed audit insert, constraint, CAS mismatch, or
   boundary check leaves no partial state and no orphan audit row.
3. **Commit before dispatch:** before an external side effect may begin, a
   worker must commit the durable transition to
   `side_effect_may_have_started`. The marker must be durably committed and
   readable from a new connection before the dispatcher invokes the effect.
4. **Conservative ambiguity:** a lost response, timeout, crash after the
   dispatch marker, interrupted worker, or unverifiable result is never
   assumed to be success or failure and is never automatically replayed.
5. **Reconciliation is explicit and evidence-based:** only a sealed evidence
   object validated from a read-only external observation or an authenticated
   human review can resolve an ambiguous or reconciliation-required intent.
   Caller-invented success strings/booleans, raw request fields, and unverified
   external claims are rejected.
6. **No bypass by takeover:** a new Worker, a fresh fencing token, a replacement
   run, lease expiry/reassignment, or a retry with a new idempotency key cannot
   clear or bypass an unresolved intent. Only the audited reconciliation path
   can resolve it.
7. **Minimal sanitized persistence:** no raw commands, scripts, prompts, model
   instructions, card text/title/description, diffs, stdout/stderr, raw model
   output, secrets, tokens, credentials, credential hashes, or sensitive
   external payloads are stored, logged, or returned in errors.

## 3. Operation-intent state model

The persisted state set is closed and explicit:

| State | Meaning | Terminal? |
|---|---|---|
| `recorded_not_dispatched` | Durable intent committed; no external side effect has been authorized to start. | No |
| `side_effect_may_have_started` | The pre-dispatch marker committed. From this point the external effect may have started or completed even if no acknowledgement exists. | No |
| `confirmed_succeeded` | Trusted evidence or a trusted provider result confirms the operation took effect as intended. | Yes |
| `confirmed_failed` | Trusted evidence or a trusted provider result confirms the operation definitely did not take effect (or was rejected without effect). | Yes |
| `ambiguous` | The outcome is unknown: response lost, timeout, connection loss, or interrupted dispatch after the marker. It never implies success or failure and blocks all dispatch/replay attempts. | No |
| `requires_reconciliation` | A durable escalation blocks the run/intent and requires explicit reconciliation, read-only verification, and/or human review before resolution. It does not itself assert success or failure. | No |

Rules:

- Terminal states are exactly `confirmed_succeeded` and `confirmed_failed`.
  Neither can be reopened. A new distinct operation requires a new operation
  ID/idempotency key.
- `ambiguous` and `requires_reconciliation` are distinct: `ambiguous` records
  the unknown outcome itself; `requires_reconciliation` records the explicit
  policy lock that must be resolved through the reconciliation workflow.
- Allowed transitions are:
  - creation -> `recorded_not_dispatched`;
  - `recorded_not_dispatched` -> `side_effect_may_have_started` (dispatch
    marker) or -> `confirmed_failed` only for an explicit cancelled-before-
    dispatch audit (no external effect);
  - `side_effect_may_have_started` -> `confirmed_succeeded` /
    `confirmed_failed` only via trusted evidence; -> `ambiguous` on unknown
    outcome; -> `requires_reconciliation` on interruption/escalation;
  - `ambiguous` -> `requires_reconciliation` (explicit escalation); or
    -> `confirmed_succeeded` / `confirmed_failed` via trusted reconciliation;
  - `requires_reconciliation` -> `confirmed_succeeded` / `confirmed_failed`
    via trusted reconciliation only.
- Any transition out of a terminal state, any skipped/backward transition,
  any second dispatch marker, or any automatic replay of an ambiguous intent is
  rejected with a fixed reason and no write.
- Every intent has a monotonically increasing `version` (starting at 1) used
  for compare-and-set updates, independent of the lifecycle version.

## 4. Operation classes, allowed operations, and scopes

The operation type set is exactly the existing isolation allow-list. No new
operation type is introduced by C6b:

| Operation type | Class | Required Worker scope | External-effect risk | Retry rule |
|---|---|---|---|---|
| `prepare_isolation` | `locally_isolated_prep` | `run.prepare` | Local isolated preparation; no remote effect in C4 contract. | Retry only after confirmed failure or while `recorded_not_dispatched`; never after marker/ambiguity. |
| `run_tests` | `locally_isolated_prep` | `run.execute` | Local isolated test execution. | Same as local prep; no retry after marker/ambiguity. |
| `commit_branch` | `locally_isolated_prep` | `run.execute` | Local branch commit in isolated workspace. | Same as local prep; cleanup remains explicit. |
| `run_agent` | `potentially_irreversible_external` | `run.execute` | Billed model/provider invocation and untrusted output. | Fail closed after marker/ambiguity; never auto-retry; reconcile before any continuation. |
| `push_branch` | `potentially_irreversible_external` | `run.execute` | Remote Git mutation visible outside the isolated workspace. | Fail closed after marker/ambiguity; never auto-retry; reconcile read-only (or new human-approved operation with new key). |
| `create_pull_request` | `potentially_irreversible_external` | `run.execute` | External PR creation/notification. | Fail closed after marker/ambiguity; never auto-retry; reconcile using verified external operation ID. |
| `cleanup` | `cleanup` | `run.cleanup` | Cleanup may be partially applied and can be destructive; outcome may be ambiguous. | Fail closed after marker/ambiguity; never auto-retry as a blind replay; human review required for destructive reconciliation. |

Common fail-closed retry rule: after `side_effect_may_have_started`, no
automatic replay is allowed for **any** class. A provider's support for an
idempotency token is never assumed; even if a provider advertises one, the
intent layer does not rely on it to permit auto-replay. Only a new explicit
intent/approval after confirmed failure or a trusted reconciliation outcome may
authorize a future operation. Forbidden operations, arbitrary operation
names, and scopes outside the existing `WorkerIdentityAuthority` allow-list
are rejected before any write.

## 5. Request fingerprint and preparation-plan identity limitation

### 5.1 Problem with the current preparation plan

The C4 `RunPreparationPlan` is a pure in-memory object containing a
`RunLifecycleRecord`, an isolation spec, and a cleanup contract. C5b verifies
selected fields against persisted rows, but it does not store a canonical
request identity for a plan. Python object equality/repr, dataclass defaults,
absolute temp paths, mutable container handles, and credential lease refs are
not durable request identity. Hashing the entire serialized plan would either
capture non-durable fields or risk hashing secrets/raw configuration.

C6a therefore **does not claim full immutable identity** for every non-durable
field in a preparation plan. It proposes a bounded, non-secret
`sha256-v1` fingerprint over an allow-listed projection of stable semantic
fields only.

### 5.2 Fingerprint generation and validation

- Canonical encoding: a versioned domain string (`agent-operation-intent:` or
  `agent-preparation-plan:`), sorted-key compact JSON of only allow-listed
  scalar/list fields, UTF-8, SHA-256, lowercase 64-hex digest. No random salt,
  no timestamp, no dict insertion-order dependence, no Python repr.
- `build_request_fingerprint(operation_type, run_id, card_id, agent_id,
  worker_id, fencing_token, lifecycle_version, parameters)` includes the
  operation type, stable run/card/agent/worker IDs, claim fencing token,
  lifecycle version, and an optional allow-listed parameter map (for example
  branch name, full base commit hash, change status, tests-passed boolean,
  container image digest, model ID, bounded budget/timeout integers, or
  ordered cleanup-step names). It excludes secret values and rejects unknown
  or sensitive parameter keys (`prompt`, `command`, `card_text`, `secret`,
  `token`, `password`, `credential`, `output`, `stdout`, `stderr`, etc.).
- The serialized canonical input is bounded (at most 1024 bytes per intent
  fingerprint parameters) and every string/scalar has a fixed length bound.
  Only the 64-hex digest is persisted; raw parameters/plans are never stored.
- `build_preparation_plan_fingerprint(plan)` hashes only a bounded structural
  projection: plan schema version, record IDs/fence/state/transition sequence,
  normalized non-secret isolation limits/security booleans/image digest and
  declarative mount shape, and cleanup-step names/counts. Absolute host paths,
  credential plaintext/lease refs, arbitrary object identities, timestamps,
  and raw task/card/model output are excluded or represented only by bounded
  structural descriptors.
- Validation on replay compares the stored canonical fingerprint. Equal
  fingerprints plus same operation identity are idempotent replay; same
  idempotency key with a different fingerprint/operation type is a conflict.
  A fingerprint is a collision-resistant request-identity check, not an
  authorization token and never substitutes for credential, claim, fence,
  lease, card, or lifecycle revalidation.

### 5.3 Migration need and what waits for C6b

Existing C5b lifecycle rows have no persisted preparation fingerprint and no
operation-intent association. C6b must not invent or backfill fingerprints for
historical rows from transient plans. The additive migration can add the new
intent/audit tables and, only if approved in C6b, nullable fingerprint metadata
on new lifecycle preparation records; legacy rows must be explicitly treated
as legacy/unverifiable and require a new approved plan rather than a fabricated
identity. Actual **storing/verifying** the preparation fingerprint at the
lifecycle persistence boundary, and any lifecycle-to-intent orchestration, waits
for C6b or a later explicitly approved phase; C6a implements neither.

## 6. Proposed schema (C6b implementation, additive migration only)

New additive tables, with SQLite bootstrap DDL mirrored structurally by Alembic
revision `0006_agent_operation_intent` revising
`0005_agent_lifecycle_persistence`:

### 6.1 `agent_run_operation_intents`

| Column | SQLite / PostgreSQL type | Constraints / meaning |
|---|---|---|
| `operation_id` | TEXT | `PRIMARY KEY`; bounded printable 1..128; globally unique. |
| `run_id` | INTEGER / BIGINT | `NOT NULL REFERENCES agent_run_lifecycle(run_id)`; durable lifecycle association. |
| `operation_type` | TEXT | `NOT NULL CHECK(... IN (seven allowed operation types))`. |
| `idempotency_key` | TEXT | `NOT NULL CHECK(length BETWEEN 1 AND 128)`; caller-scoped idempotency identifier, not a secret. |
| `fingerprint_version` | TEXT | `NOT NULL DEFAULT 'sha256-v1' CHECK(... = 'sha256-v1')`. |
| `request_fingerprint` | TEXT | `NOT NULL CHECK(length = 64)`; lowercase canonical SHA-256 hex. |
| `worker_id` | TEXT | `NOT NULL CHECK(length BETWEEN 1 AND 128)`; label only, never credential. |
| `fencing_token` | INTEGER / BIGINT | `NOT NULL CHECK(fencing_token > 0)`; C1d claim fencing token. |
| `lifecycle_version` | INTEGER / BIGINT | `NOT NULL CHECK(lifecycle_version >= 0)`; C5b lifecycle `transition_seq` at creation/boundary. |
| `state` | TEXT | `NOT NULL CHECK(state IN (six states above))`. |
| `version` | INTEGER / BIGINT | `NOT NULL DEFAULT 1 CHECK(version >= 1)`; CAS version. |
| `external_operation_id` | TEXT | `NULL` or verified external operation ID, bounded 1..128; set only by trusted reconciliation evidence. |
| `reconciliation_reason` | TEXT | `NULL` or fixed closed reason code 1..128; no free text. |
| `reconciliation_metadata` | TEXT | `NOT NULL DEFAULT '{}' CHECK(length <= 1024)`; canonical JSON of an allow-listed, sanitized bounded mapping. |
| `dispatch_started_at` | INTEGER / BIGINT | `NULL` or `>= 0`; set when dispatch marker commits. |
| `completed_at` | INTEGER / BIGINT | `NULL` or `>= 0`; set only for terminal states. |
| `created_at` | INTEGER / BIGINT | `NOT NULL CHECK(created_at >= 0)`. |
| `updated_at` | INTEGER / BIGINT | `NOT NULL CHECK(updated_at >= 0)`. |

Constraints/indexes: named unique index
`ux_agent_run_operation_intents_idempotency` on `(run_id, idempotency_key)`;
`CHECK(completed_at IS NULL OR dispatch_started_at IS NOT NULL)` and terminal
state/completed timestamp consistency; no prompt, question, raw card, command,
output, secret, token, credential, password, or arbitrary payload columns.
SQLite `INTEGER` columns render `BIGINT` in PostgreSQL offline SQL (matching
0004/0005 conventions).

### 6.2 `agent_run_operation_intent_events` (append-only sanitized audit)

| Column | SQLite / PostgreSQL type | Constraints / meaning |
|---|---|---|
| `operation_id` | TEXT | `NOT NULL REFERENCES agent_run_operation_intents(operation_id)`; PK part 1. |
| `event_seq` | INTEGER / BIGINT | `NOT NULL CHECK(event_seq >= 1)`; PK part 2; monotonically `previous + 1` matching intent `version`. |
| `event_id` | TEXT | `NULL` for creation, otherwise bounded printable transition/reconciliation ID 1..128. |
| `event` | TEXT | `NOT NULL CHECK(event IN ('agent_operation.intent.created', 'agent_operation.dispatch.started', 'agent_operation.outcome.recorded', 'agent_operation.reconciliation.required', 'agent_operation.reconciled'))`. |
| `from_state` | TEXT | `NULL` only for creation, otherwise one of the six states. |
| `to_state` | TEXT | `NOT NULL` one of the six states. |
| `reason` | TEXT | `NULL` or fixed closed reason code 1..128; never free text. |
| `actor_kind` | TEXT | `NOT NULL CHECK(actor_kind IN ('worker', 'human', 'recovery'))`. |
| `actor_id` | INTEGER / BIGINT | `NULL` or `REFERENCES users(id)`; only authenticated human actor. |
| `worker_id` | TEXT | `NULL` or bounded 1..128 label. |
| `fencing_token` | INTEGER / BIGINT | `NULL` or `> 0`. |
| `lifecycle_version` | INTEGER / BIGINT | `NULL` or `>= 0`. |
| `version` | INTEGER / BIGINT | `NOT NULL CHECK(version >= 1)`; intent version after this event. |
| `external_operation_id` | TEXT | `NULL` or bounded 1..128; only on trusted reconciled events. |
| `metadata` | TEXT | `NOT NULL DEFAULT '{}' CHECK(length <= 1024)`; sanitized allow-listed JSON only. |
| `created_at` | INTEGER / BIGINT | `NOT NULL CHECK(created_at >= 0)`. |

Constraints/indexes: `PRIMARY KEY(operation_id, event_seq)`; partial unique
index `ux_agent_run_operation_intent_events_event_id` on
`(operation_id, event_id) WHERE event_id IS NOT NULL`; no update/delete
service API. Application code only inserts rows; PostgreSQL deployments should
grant only `INSERT`/`SELECT` on this table to the runtime role. Retention is an
explicit operator decision; no automatic pruning or unbounded JSON blob is
introduced.

## 7. Transactional creation and transition rules

Every mutating function opens one write transaction and takes the write lock
before reading decision state:

- **SQLite:** `repository.begin_write(connection)` / existing
  `database._begin_sqlite_write` uses `BEGIN IMMEDIATE`, avoiding deferred
  write-upgrade races. Foreign keys remain enabled.
- **PostgreSQL:** explicit transaction, fixed lock order
  `cards -> agent_runs -> agent_run_lifecycle -> agent_run_operation_intents ->
  agent_run_operation_intent_events` (plus `users` where needed), using
  `SELECT ... FOR UPDATE`, conditional `UPDATE ... WHERE operation_id=? AND
  version=? AND state=? AND fencing_token=?`, and unique constraints as
  backstops. No SQLite-only SQL is emitted in offline PostgreSQL DDL.
- **One transaction:** intent state/version update + audit event append commit
  or roll back together. An injected/failed audit insert (for example a
  temporary SQLite trigger raising on audit insert) must roll back the intent
  row/update; no partial state or duplicate event can remain.

Inside the transaction:

1. Validate bounded IDs, operation type, fingerprint format, metadata, timestamps,
   and closed reason/event sets before SQL writes. Reject sensitive/oversized
   metadata/parameters before write and never echo supplied secret values in
   errors/logs.
2. Verify the Worker credential through `trust.WorkerIdentityAuthority`
   semantics and required operation scope; verify the sealed principal's
   `worker_id` matches the intent/lifecycle/claim worker. Reject forged,
   expired, revoked, rotated, wrong-authority, or insufficient-scope
   credentials. Never trust caller role strings or raw tokens.
3. Lock/read the authoritative lifecycle, `agent_runs` claim, `cards` row, and
   agent user. Require an existing lifecycle, matching run/card/agent identity,
   `claim_state='claimed'`, matching nonzero fencing token, live lease
   (`now < lease_expires_at`), card status `ready`, identity-linked assignee
   matching the agent, and agent user role `agent`. Fail with fixed existing
   C4-style reasons (`claim_not_active`, `stale_fencing_token`, `lease_expired`,
   `card_not_found`, `card_not_ready`, `card_assignment_missing`,
   `card_assignment_mismatch`, `agent_identity_invalid`) and no write.
4. Require `expected_lifecycle_version` and stored `lifecycle_version` to match
   the current lifecycle `transition_seq` (or the explicit allowed stale/
   terminal policy for that transition). Lifecycle version drift fails closed
   with no write.
5. Idempotency lookup precedes mutation: for creation, lookup by unique
   `(run_id, idempotency_key)` and `operation_id`; for transitions/reconciliation,
   lookup by `(operation_id, event_id)`. Exact replay with matching operation
   type/fingerprint/payload/outcome returns the unchanged current committed
   record (`applied=False, replayed=True`) and appends nothing, even after a
   restart or later state changes. Reusing the key/event ID with a different
   payload/outcome/actor fails with a fixed conflict reason and writes nothing.
6. Check `expected_version == record.version` for CAS. A mismatch fails with
   `operation_version_conflict` and no write. Competing transitions at the same
   expected version have exactly one winner; unique primary keys, partial
   idempotency indexes, and conditional `UPDATE` affected-row checks prevent
   duplicates.
7. Enforce the state-transition table. Any reconciliation-required/ambiguous
   block prevents dispatch/replay; no new Worker or fresh fencing token can
   clear it. Apply the conditional update, increment `version`/append sequence,
   and insert the single sanitized audit row, then commit.

## 8. Dispatch crash windows and reconciliation policy

### 8.1 Crash windows (design truth)

1. **Commit-before-dispatch window:** after intent creation or marker commit
   but before the external call, the system may crash. The marker
   `side_effect_may_have_started` is durable, so after restart the intent is
   treated conservatively as possibly dispatched; no automatic dispatch occurs.
   If the crash occurs before the marker transaction commits, the row remains
   `recorded_not_dispatched` and an exact key/payload retry may replay the
   recorded intent; a new dispatch marker is still required before any effect.
2. **External-effect-before-acknowledgement window:** the external push/PR/LLM
   call may succeed or partially apply while the process crashes or the
   response is lost before the DB outcome transition. The durable marker proves
   only that dispatch was allowed, not that it happened. The result must be
   recorded as `ambiguous`/`requires_reconciliation`, never as confirmed
   success/failure or auto-replayed.
3. **After external completion before ACK commit:** this is the same unknown
   window from the database perspective. A fresh process/new Worker must not
   infer success from lifecycle state or retry; it must reconcile using
   read-only evidence/human review.

DB transactions can guarantee atomic local state/audit changes, never
exactly-once external side effects. No exactly-once claim is made.

### 8.2 Reconciliation workflow (no network calls here)

- Reconciliation starts only from `ambiguous` or `requires_reconciliation`.
  It requires an authenticated human `admin`/`member` actor verified against
  the database (both role and ID), an expected CAS version, a unique
  `reconciliation_id`, and a sealed `VerifiedOperationEvidence` object.
- Evidence is produced by an explicitly trusted read-only verification boundary
  (`ReconciliationEvidenceAuthority`) from a read-only query result or
  human review. The verifier checks read-only provenance, exact operation ID,
  run ID, operation type, request fingerprint, observed outcome
  (`confirmed_succeeded` or `confirmed_failed`), bounded timestamps, and bounded
  non-secret external operation ID. No raw external response body is persisted.
- Verified external operation ID association: the observed ID is accepted only
  when the sealed evidence binds it to the exact intent's run/operation ID/type/
  fingerprint. It is stored in both the intent and reconciled audit event only
  after evidence verification. An arbitrary caller string or mismatched ID is
  rejected as untrusted evidence.
- Caller-invented success claims (plain mappings, booleans, arbitrary
  `success=True`, wrong source kinds, raw provider payloads, mismatched IDs,
  reused evidence for another operation, or direct construction of sealed
  evidence) are rejected. The normal worker outcome API may only record
  `ambiguous`; it cannot mark confirmed success/failure without trusted
  evidence.
- Destructive/cleanup operations and unresolved ambiguity require human review
  in addition to read-only evidence: a `cleanup` operation (or ambiguous
  destructive class) cannot be resolved with a provider-only observation; it
  requires a sealed human-review evidence object from an authenticated
  admin/member reviewer distinct from the agent/Worker, with the reviewer ID
  bound into the evidence and audit event.
- Reconciliation is idempotent and audited: same operation/reconciliation ID
  with the same sealed evidence returns the committed record with
  `replayed=True` and appends no duplicate event; same ID with different
  outcome/external ID/metadata conflicts and writes nothing. Confirmed
  reconciliation never mutates lifecycle/card state, never dispatches, and
  never starts a retry; any follow-up requires an explicit new approved
  operation/intent.
- Unavailable external services: if no verified read-only observation is
  available (verifier raises/returns unavailable, timeout, empty observation, or
  no trusted source), reconciliation fails closed with
  `reconciliation_unavailable`, leaves the intent blocked/unchanged, appends no
  success/failure event, and never guesses. An operator may explicitly escalate
  to `requires_reconciliation` if not already there; retries remain blocked.
- An intent in `ambiguous` or `requires_reconciliation` also blocks any
  lifecycle/Worker path that would replay the operation, even if a new claim
  receives a larger fencing token or another run appears for the same card.
  Resolution is only through this evidence/human path.

## 9. Proposed module contract (`app.agent_runs.operation_intent`, C6b only)

Public constants:

- `INTENT_TABLE = "agent_run_operation_intents"`,
  `AUDIT_TABLE = "agent_run_operation_intent_events"`.
- State constants/`OPERATION_INTENT_STATES` for the six states above;
  `TERMINAL_OPERATION_INTENT_STATES` for the two terminal states.
- Event constants/`OPERATION_AUDIT_EVENTS` for the five closed event strings
  above.
- `OPERATION_CLASSES`, `OPERATION_SCOPES`, closed `REASON_CODES`
  (`intent_created`, `dispatch_started`, `provider_ack_success`,
  `provider_ack_failed`, `response_lost`, `provider_timeout`,
  `connection_lost`, `worker_interrupted`, `lease_expired`,
  `reconciliation_required`, `reconciliation_unavailable`,
  `read_only_evidence`, `human_review_confirmed`, `human_review_rejected`,
  `cancelled_before_dispatch`, `untrusted_evidence`),
  `FINGERPRINT_VERSION = "sha256-v1"`, bounded parameter key allow-lists, and
  reconciliation metadata allow-list
  `{"source_kind", "http_status", "observed_at", "reviewer_id"}`. Metadata is
  canonical JSON <= 1024 bytes; sensitive/unknown keys (for example `prompt`,
  `command`, `card_text`, `secret`, `token`, `password`, `credential`,
  `output`, `stdout`, `stderr`) fail with reason `sensitive_metadata`, and
  oversized/ill-typed values fail with `invalid_request`; nothing is written
  on rejection.

Public frozen records/results:

- `OperationIntentRecord` mirroring all intent columns (with decoded bounded
  reconciliation metadata mapping).
- `OperationIntentResult(record, applied, replayed)`.
- `OperationIntentAuditEvent` mirroring audit columns.
- Sealed `VerifiedOperationEvidence` (direct construction forbidden; minted
  only by the evidence authority). `ReconciliationEvidenceAuthority(
  max_age_seconds)` performs pure deterministic validation with no I/O:
  - `verify_read_only_observation(*, intent, observation, now)` accepts only a
    mapping with `read_only=True`, `source_kind` in
    `{"provider_read_only_api", "git_remote_ref_query"}`, exact
    `operation_id`/`run_id`/`operation_type`/`request_fingerprint` matching the
    intent, bounded non-empty `external_operation_id`, `observed_outcome` in
    `{"confirmed_succeeded", "confirmed_failed"}`, and non-future/bounded-age
    `observed_at`. Invented sources or non-read-only observations fail with
    `untrusted_evidence`; mismatched identity fields fail with
    `evidence_mismatch`.
  - `verify_human_review(*, intent, reviewer, observation, now)` requires a
    `lifecycle.HumanPrincipal` with role `admin`/`member`, `source_kind =
    "human_review"`, `read_only=True`, matching `reviewer_id == reviewer.actor_id`,
    and the same exact identity/outcome/external-ID/timestamp checks.

Fixed sanitized errors (base `.reason`): `OperationIntentValidationError`
(`invalid_request`), `OperationIntentAuthorizationError`,
`OperationIntentPolicyError` (including `dispatch_already_started`,
`terminal_state`, card/claim/lease/fence reasons),
`OperationIntentPersistenceError` (`persistence_failure`),
`OperationIntentConflictError` (`idempotency_conflict`),
`OperationIntentNotFoundError` (`operation_not_found`),
`OperationIntentVersionConflictError` (`operation_version_conflict` for CAS
version drift; `lifecycle_version_conflict` for lifecycle version drift),
`OperationIntentReconciliationRequiredError` (`reconciliation_required`),
`OperationIntentMetadataError` (`sensitive_metadata`),
`OperationIntentEvidenceError` (`untrusted_evidence`, `evidence_mismatch`,
`verification_required`, `human_review_required`,
`reconciliation_unavailable`), and translation of unexpected DB failures to
`OperationIntentPersistenceError` with no SQL/exception echo. Worker boundary
failures reuse the existing C4/trust reason codes (`insufficient_scope`,
`invalid_credential`, `claim_not_active`, `stale_fencing_token`,
`lease_expired`, `card_not_ready`, `card_assignment_mismatch`, etc.).

Functions:

- `build_request_fingerprint(*, operation_type, run_id, card_id, agent_id,
  worker_id, fencing_token, lifecycle_version, parameters=None) -> str` and
  `build_preparation_plan_fingerprint(plan, *, secrets=()) -> str`.
- `create_operation_intent(*, operation_id, run_id, operation_type,
  idempotency_key, request_fingerprint, expected_lifecycle_version, authority,
  credential, now) -> OperationIntentResult`.
- `get_operation_intent(operation_id) -> OperationIntentRecord | None`;
  `list_operation_intent_events(operation_id) -> tuple[OperationIntentAuditEvent,
  ...]`.
- `mark_operation_dispatch_started(*, operation_id, expected_version,
  transition_id, authority, credential, now) -> OperationIntentResult`.
- `record_operation_outcome(*, operation_id, outcome, expected_version,
  transition_id, reason, authority, credential, now) ->
  OperationIntentResult` (only `ambiguous` permitted here; confirmed outcomes
  are rejected with `verification_required` and require trusted evidence;
  recording ambiguity stores the closed reason and sets `reconciliation_reason`,
  while leaving `completed_at` null).
- `mark_operation_reconciliation_required(*, operation_id, expected_version,
  transition_id, actor, now, reason) -> OperationIntentResult` (human authority;
  moves `side_effect_may_have_started`/`ambiguous` to explicit review lock).
- `reconcile_operation_intent(*, operation_id, expected_version,
  reconciliation_id, actor, evidence, now, reason, metadata=None) ->
  OperationIntentResult` (sealed evidence only, human actor, read-only/human
  review policy, idempotent, audited).

## 10. SQLite/PostgreSQL correctness and migration parity

- SQLite and PostgreSQL share unique constraints, foreign keys, state/type
  checks, bounded text checks, and partial unique event-id indexes. SQLite uses
  online `BEGIN IMMEDIATE`; PostgreSQL uses row locks and conditional CAS
  updates. Concurrency tests use separate real SQLite connections/threads with
  deterministic barriers; no PostgreSQL or real database is used in C6a/C6b
  default tests.
- C6b adds `0006_agent_operation_intent` revising
  `0005_agent_lifecycle_persistence` (never editing existing revisions),
  mirroring `database.initialize_database()` SQLite bootstrap DDL/indexes
  signature-identically. Offline PostgreSQL SQL must render `BIGINT` and partial
  index predicates without SQLite-only syntax.
- C6b updates existing migration/bootstrap parity metadata required by the new
  revision: `database.POSTGRES_BASELINE_REVISION`/`POSTGRES_REQUIRED_TABLES`,
  `app/data_migration/spec.py` head constant (and its pinning tests),
  `tests/test_alembic_schema.py` `APP_TABLES`/`HEAD_REVISION`, and focused
  migration tests. Existing revisions/tables/rows/counters remain untouched;
  downgrade drops only the new index/tables. No production migration/deploy is
  authorized by C6a.

## 11. Narrow C6b implementation plan and acceptance criteria

**C6b approved scope (only after separate approval):**

1. Add `migrations/versions/0006_agent_operation_intent.py`, additive
   operation-intent/audit tables/indexes with offline PostgreSQL-compatible
   DDL and downgrade dropping only new objects.
2. Update `database.py` SQLite bootstrap DDL, `POSTGRES_BASELINE_REVISION`,
   `POSTGRES_REQUIRED_TABLES`, and migration/data-migration/schema parity
   metadata/tests required by the new head. No change to existing tables.
3. Add `app/agent_runs/operation_intent.py` implementing §3–§9: constants,
   sealed evidence authority, canonical fingerprint helpers, atomic CAS
   create/mark/outcome/escalate/reconcile operations, idempotency, audit, and
   sanitized errors. Reuse existing trust/isolation/lifecycle claim/card/role
   checks; do not modify `AgentRunner` refusal or add execution orchestration.
4. No Git/Docker/network/subprocess/LLM/container/Worker/queue/dispatcher/API/
   frontend/config changes and no real credentials/accounts. No external
   side effects or network calls in the module/tests.
5. `tests/test_agent_operation_intent_contract.py` passes against disposable
   temporary SQLite databases and deterministic fake evidence; all existing
   tests remain green.

**Acceptance criteria:**

- Schema is additive, bounded, credential/card/prompt/command/output-free;
  unique `(run_id, idempotency_key)`, unique `operation_id`, FKs to lifecycle
  and users, state/type/check constraints, partial unique event-id index, and
  bootstrap-vs-migrated SQLite schema signature parity all pass.
- Creation commits intent + lifecycle association + single creation audit row
  in one transaction; exact key/payload replay returns unchanged record with no
  extra row/audit; same key/different fingerprint conflicts; concurrent
  creations yield one row.
- All worker transitions revalidate Worker credential/scope, active claim,
  fencing token/lease, lifecycle version, card status/assignee, and agent role
  inside the transaction; stale versions/fences/leases/reassignment fail with
  fixed reasons and no writes.
- Dispatch marker commit-before-dispatch and restart durability work; crash
  before marker leaves `recorded_not_dispatched`; crash/lost response after
  marker yields `ambiguous`/`requires_reconciliation`; ambiguous/unknown never
  auto-replays and blocks new Workers/fencing tokens.
- Reconciliation only accepts sealed trusted read-only/human evidence, binds
  verified external operation IDs to exact intent identity, rejects invented/
  untrusted/mismatched claims, requires human review for destructive cleanup,
  fails closed without writes when external services/evidence are unavailable,
  and is idempotent/audited/conflict-safe.
- Sensitive/oversized metadata and raw payload fields are rejected and absent
  from schema/audit; audit failure rolls back intent updates; `git diff --check`
  is clean and triple-backtick/shell/test checks use only isolated temp SQLite.

## 12. C6a failing-first tests

`tests/test_agent_operation_intent_contract.py` uses only the autouse isolated
temporary SQLite fixture from `tests/conftest.py`, synthetic `.test` identities,
fake in-process credentials/evidence, separate connections/threads, and no
network/external effects. It lazily imports the proposed
`app.agent_runs.operation_intent` module behind an explicit missing-contract
proxy so every behavior test fails inside its test body with a C6b
not-implemented assertion rather than a collection/import error. Schema and
migration-parity tests fail with explicit missing table/revision assertions.
Expected red baseline: all tests fail solely because C6 operation-intent
persistence/schema functionality does not yet exist; no fixture, import,
security, or synthetic-setup failure is accepted as a valid baseline.
