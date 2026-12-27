# C5c lifecycle persistence hardening: test findings (C5c-1 / C5c-2)

Status: C5c-1 test-first validation established the baseline; C5c-2 applied
targeted transition idempotency hardening in
`app/agent_runs/lifecycle_persistence.py` and the focused C5c test file. No
schema, migration, API, frontend, configuration, CI, or execution behavior was
changed.

## Scope

`tests/test_agent_lifecycle_recovery_concurrency.py` exercises the C5b
persistence contract in `app/agent_runs/lifecycle_persistence.py` against
isolated temporary SQLite databases:

- competing transitions from multiple real DB-API connections, distinct
  connection visibility, exact concurrent retries, CAS/version rejection;
- target/kind/reason/actor/payload idempotency conflicts, exact replay across
  restarts and later state changes, and current-record replay semantics;
- expired lease, stale fence, inactive/recovered claims, card status/assignee
  drift, deleted/changed-role agent users, and revoked/rotated/expired/
  cross-authority/forged Worker credentials;
- uncommitted crash rollback, restart readback, audit-insert rollback,
  ambiguity/reconciliation blocking, and explicit recovery with a started
  delivery effect;
- fixed bounded schema/audit constraints, secret/card-text exclusion, and
  SQLite bootstrap vs Alembic head parity on disposable databases.

All tests use synthetic identities and fake in-process credentials. They do
not touch `cards.db`, `.env`, PostgreSQL, network services, Docker, Git,
subprocesses, or real Agent/LLM execution.

## Findings

### 1. Confirmed defect fixed in C5c-2: idempotency omitted material persisted fields

`_existing_transition_matches` previously checked only `to_state` and broad
operation-kind markers. Reusing a `transition_id` with the same target but a
different fixed reason incorrectly returned `replayed=True`; cancellation
replay ignored the original `actor_id`; recovery replay ignored the original
reason/effective delivery-effect flag. The strict xfail test
`test_same_transition_id_with_different_reason_payload_is_rejected` proved the
generic-transition case.

C5c-2 now compares every material request field that is durably stored on the
append-only transition row:

- Generic worker transition: `to_state`, `reason` (including `NULL`),
  `actor_kind='worker'`, `actor_id IS NULL`, bound `worker_id`, and derived
  `requires_reconciliation`.
- Human cancellation: `to_state='cancelled'`, effective reason
  `manual_cancellation`, `actor_kind='human'`, original `actor_id`,
  `worker_id IS NULL`, and `requires_reconciliation=0`.
- Explicit recovery: `to_state`, effective reason (normalizing
  `delivery_effect_started=True` to `delivery_outcome_ambiguous`),
  `actor_kind='recovery'`, `actor_id IS NULL`, bound `worker_id`, and
  `requires_reconciliation`. This matches exact retries using only values
  actually persisted, without inferring missing historical inputs.
- Preparation plan: `to_state='preparing'`, `from_state='claimed'`, reason
  `preparation_planned`, `actor_kind='worker'`, `actor_id IS NULL`, bound
  `worker_id`, and `requires_reconciliation=0`.

`expected_transition_seq` and `now` remain intentionally outside payload
identity: documented idempotent replay returns the unchanged current committed
record even when the caller retries with a stale version or later timestamp,
and still writes no state, sequence, audit row, lease, or fencing change.
Existing credential verification, claim/card boundaries, CAS, rollback,
authorization, and reconciliation gates remain in place and run fail-closed
before any replay/conflict result.

### 2. Remaining partial-payload identity: preparation-plan contents

The original preparation plan is represented only by durable transition
markers and lifecycle identities; its full contents are not durably persisted.
`RunPreparationPlan` carries a lifecycle record, an isolation spec (workspace,
branch, base commit, container policy, limits, network policy, credential
bindings, app root, protected paths), and a cleanup contract, but
`agent_run_lifecycle_transitions` stores no plan fields or fingerprint. A
same-`transition_id` replay with matching identities and transition markers
therefore cannot prove that a newly supplied plan's non-persisted contents are
identical to the original plan, and C5c-2 does not claim that it does.

If full preparation-plan replay identity is required, add a narrow, separately
reviewed additive schema change (no automatic migration in C5c-2 and no schema
change made here): for example a bounded, non-secret canonical plan fingerprint
column on the transition table for preparation rows, computed and checked at
insert/replay. It must not store raw plans, prompts, card text, credentials, or
other untrusted input in audit records. That future revision would also need
SQLite bootstrap and offline PostgreSQL Alembic parity updates.

Generic worker transitions currently have no material payload beyond target
state and the fixed reason, both now compared. If a future API adds additional
caller-supplied transition evidence, it will need an explicitly persisted
bounded field/fingerprint to participate in replay identity.

### 3. External-effect reconciliation remains an intentional C5b boundary

No Git, container, LLM, or other external operation is implemented or
invoked. The tests confirm that ambiguous outcomes and recovery with a started
delivery effect set `requires_reconciliation=1`, block automatic transitions,
cancellation, and further recovery, and never auto-retry or create a second
run. The durable operation-intent/outbox gap documented in ADR 0009 section
5.3 therefore remains future work before any real executor is enabled.

### 4. Non-agent/disabled identity coverage

The `users` schema has no separate disabled-account flag. Fail-closed identity
coverage is therefore represented by deleted users, role changes away from
`agent`, missing/mismatched card assignees, and stale/revoked credentials.
These reject before any lifecycle or audit write as expected.

### 5. Concurrency scope

The concurrency tests use SQLite `BEGIN IMMEDIATE` serialization with short
transactions and `threading.Barrier` synchronization (no sleeps). They verify
the contract under SQLite contention; live PostgreSQL concurrency remains
covered only by the existing opt-in disposable PostgreSQL tests.

## Result

C5c-2 fixed the confirmed persisted-field idempotency defect: the former strict
xfail for different-reason reuse is now a passing assertion, and focused tests
cover cancellation actor mismatch, recovery reason/target/delivery-effect
mismatch, exact retries after restart and later transitions, and conflicting
retries while preserving the existing concurrent identical-retry test.
Persisted-field idempotency, CAS serialization, credential/fencing/lease
checks, rollback/restart behavior, bounded audit storage, and SQLite/Alembic
schema parity are verified. Preparation-plan content identity remains an
explicitly documented residual limitation requiring a future reviewed
fingerprint/schema change if full plan payload replay proof is required. Under
this documented scope, C5c can be considered complete with that limitation
recorded.
