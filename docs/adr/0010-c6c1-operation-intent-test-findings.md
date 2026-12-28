# C6c durable operation-intent recovery/concurrency test findings

Status: C6c-1 test-only validation is complete. C6c-2 applied the minimal
unresolved-intent creation guard in `app/agent_runs/operation_intent.py`,
converted the two high-severity bypass xfails into passing regression tests,
and added coverage for the remaining blocking states and allowed cases. No
other application code, migration, schema, bootstrap, API, frontend, CI, or
configuration file was changed. Three low-severity database CHECK hardening
xfails remain deferred to a separately reviewed migration task.

## Scope and safety

Focused test file:
`tests/test_agent_operation_intent_recovery_concurrency.py` (41 tests).

All tests run against the autouse isolated temporary SQLite database from
`tests/conftest.py`, using separate DB-API connections, deterministic
`threading.Barrier` synchronization, synthetic users/cards/credentials, fake
outcomes, and locally constructed evidence. No test uses the real `cards.db`,
`.env`, PostgreSQL, network, Docker, Git, subprocesses, or real Agent/LLM
execution. No external operation is dispatched.

Coverage includes:

1. Concurrent intent creation, competing payloads for one key, competing keys
   for one operation ID, distinct keys for the same logical fingerprint, exact
   replay after later state changes, and concurrent new-key bypass attempts.
2. Concurrent dispatch, ambiguity outcome, reconciliation, and identical
   reconciliation races with same-version CAS expectations.
3. Restart from a copied SQLite database after intent creation, after the
   dispatch marker, after lost-acknowledgement ambiguity, and after a new
   fencing token/replacement claim.
4. Expired lease, stale fence, recovered/inactive claim, card status/assignee
   drift, agent-role drift, revoked/rotated/expired/forged/wrong-authority/
   wrong-worker/insufficient-scope credentials, and human actor/role checks.
5. Unsealed, missing, stale, future, mismatched, contradictory, wrong-source,
   and worker-invented evidence; cleanup human review; terminal-state locking;
   metadata canonicalization and secret rejection.
6. Injected audit-insert failures for creation, dispatch, and reconciliation,
   cross-connection visibility, and retry after rollback.
7. Primary/foreign/unique constraints, closed state/type/event checks,
   monotonic versions/audit sequence, bounded sanitized storage, and SQLite
   bootstrap vs Alembic head schema parity on disposable databases.
8. Request fingerprint equivalence/difference/bounds/rejections and
   preparation-plan structural projection and residual identity limits.
9. C6c-2 unresolved-intent guard behavior: same-run new key, replacement run
   with a larger fence, `side_effect_may_have_started`,
   `requires_reconciliation`, concurrency, unrelated cards, recorded-only
   intents, exact-key readback, and terminal outcomes.

## C6c-2 resolution of the C6c-1 high-severity bypass defects

### Root cause

`create_operation_intent` only looked up existing rows by the unique
`(run_id, idempotency_key)` pair and by `operation_id`. It never queried for
other unresolved operation intents on the same card or run before inserting.
After an intent became `ambiguous`, a new key and operation ID therefore
inserted a second intent on the same run. After stale-claim recovery and a new
claim with a larger fencing token, the replacement run had a new `run_id` and
key, passed the normal active-claim/card/lifecycle validation, and inserted a
new intent while the original card operation remained unresolved. This
violated ADR 0010 core invariant 6 and section 8.2, which prohibit bypass by a
new idempotency key, replacement run, new Worker, or fresh fencing token.

### Exact protection now enforced

`operation_intent.py` now defines `UNRESOLVED_OPERATION_INTENT_STATES` as:

- `side_effect_may_have_started` (conservative: the external effect may
  already have occurred even before ambiguity is recorded),
- `ambiguous`,
- `requires_reconciliation`.

Inside `create_operation_intent`, within the existing write transaction and
after the existing card/run/lifecycle/intent/user locks and key/operation
lookup, a new helper `_select_blocking_intents_for_card` joins
`agent_run_operation_intents` to `agent_run_lifecycle` and checks for any
intent in those states on the same card. The check runs for every new intent
before insertion. The card row lock already acquired by creation and all
intent transition paths serializes this decision for all runs of the card on
SQLite and PostgreSQL; no schema constraint or migration was required.

If any blocking intent exists, creation fails closed with the deterministic
sanitized error `OperationIntentReconciliationRequiredError` and reason
`reconciliation_required`. The fixed message is
`"An unresolved operation intent blocks new operations for this card."` and
contains no operation ID, key, card data, credential, or external payload. No
intent or audit row is written, and the unresolved intent is not replayed,
reconciled, cancelled, expired, or otherwise modified.

The existing exact-key/exact-operation idempotency lookup and request match
still run before the guard, after worker credential verification and
lifecycle-worker matching. Valid exact-key idempotent readback therefore still
returns the unchanged committed record with `applied=False, replayed=True`,
including while that record is unresolved.

### Scope, allowed cases, and limitations

Blocked for a new intent on a card with any blocking intent:

- same run, new idempotency key and new operation ID;
- same run, same logical request fingerprint under a new key;
- replacement run on the same card after stale-claim recovery, new claim,
  new Worker, and larger fencing token;
- any operation type on the same card while an unresolved effect exists,
  because persisted operation identity cannot prove a different operation on
  the same card is independent of an effect that may already have occurred;
- concurrent new-key attempts racing against the same unresolved card.

Still allowed:

- new intents on a different card (`card_id`), regardless of operation type;
- new intents while existing intents are only `recorded_not_dispatched`,
  because no external effect has been authorized to start;
- new intents after an intent reaches a terminal
  `confirmed_succeeded`/`confirmed_failed` state, because terminal operations
  do not permanently block later independent work;
- exact-key/exact-operation idempotent readback of an existing committed
  intent under the existing authorization contract.

Conservative same-card limitation: blocking is card-scoped across runs and
across operation types because durable state does not carry enough
independence proof to distinguish genuinely unrelated operations on one card
from attempts to bypass the unresolved operation. This is intentionally
conservative and local to the card; unrelated cards are unaffected.

### Evidence the two C6c-1 xfails were resolved

The two strict xfails are now ordinary passing regression tests asserting the
exact `reconciliation_required` reason and sanitized message:

- `test_new_idempotency_key_cannot_bypass_unresolved_intent_on_same_run`
- `test_replacement_claim_with_new_fence_cannot_create_bypassing_intent`

Additional passing C6c-2 regression tests:

- `test_side_effect_may_have_started_blocks_new_intent_without_auto_replay`
- `test_requires_reconciliation_blocks_new_key_without_auto_resolution`
- `test_recorded_not_dispatched_intent_does_not_block_new_intent`
- `test_terminal_reconciled_intent_does_not_block_later_intent`
- `test_unresolved_intent_does_not_block_unrelated_card`
- `test_concurrent_new_key_attempts_cannot_bypass_unresolved_intent`

## Deferred database CHECK limitations (C6c-1-2)

Three strict xfail tests remain, unchanged in intent, and were deliberately
not fixed in C6c-2 because schema hardening requires a separately reviewed
migration and bootstrap/offline PostgreSQL parity update:

- `test_database_checks_reject_free_text_intent_reconciliation_reason`
- `test_database_checks_reject_non_hex_request_fingerprint`
- `test_database_checks_reject_free_text_audit_reason`

The service rejects invalid reason codes and malformed fingerprints in Python
before SQL, and all API paths are fail-closed. However, the SQLite/Alembic DDL
CHECKs only bound length (`length(request_fingerprint) = 64`,
`length(reconciliation_reason) BETWEEN 1 AND 128`,
`length(reason) BETWEEN 1 AND 128`). Direct SQL can therefore persist a
non-hex 64-character fingerprint or free-text reason, contrary to the ADR
schema prose describing lowercase canonical SHA-256 hex and closed reason
codes. No service write path currently reaches this gap. Historical migration
`0006_agent_operation_intent` was not edited.

## Other residual limitations (not classified as defects)

- Idempotency uniqueness is `(run_id, idempotency_key)`. Distinct keys with the
  same request fingerprint create distinct intents while existing intents are
  effect-free `recorded_not_dispatched`; once any intent is unresolved, the
  C6c-2 guard blocks new keys.
- `build_preparation_plan_fingerprint` excludes credential bindings and is not
  persisted/bound to lifecycle rows or historical plans; plan identity cannot be
  proven from durable state alone.
- Reconciliation replay compares the persisted reconciliation event fields
  (target state, reason, actor, external ID, metadata). Differing unpersisted
  evidence provenance timestamps with the same persisted outcome/ID can replay
  unless the caller includes them in metadata; no state change or duplicate
  audit row occurs.
- Concurrency coverage is SQLite `BEGIN IMMEDIATE` only; live PostgreSQL tests
  remain opt-in and were not run.
- There is no dispatcher/executor; restart tests prove durable state and
  fail-closed reconciliation boundaries, not exactly-once external effects.

## Intentional fail-closed behavior verified

- Commit-before-dispatch: marker commit is durable before any effect; restart
  never auto-dispatches, infers success/failure, or replays ambiguity.
- Exact creation/transition retries return the unchanged committed record after
  restart or later state changes; conflicting payloads/actors/keys write
  nothing and leave no extra audit row.
- Worker credentials and authoritative card/claim/lease/fence/role/lifecycle
  checks fail with fixed reasons and no write; human escalation/reconciliation
  requires an authenticated DB-verified admin/member and sealed evidence.
- Confirmed outcomes require trusted evidence; workers may only record
  `ambiguous`; cleanup requires sealed human-review evidence; terminal states
  cannot reopen.
- Audit-insert failures roll back state/version changes atomically; no partial
  intent or orphan audit row is visible from another connection.
- Sensitive payloads, card text, commands, credentials, and secrets do not
  appear in errors, intent rows, or audit rows; persisted JSON is bounded and
  canonicalized; SQLite bootstrap and Alembic head schemas are signature-equal.

## Remaining safety gates before real Worker execution

- A real dispatcher/executor is still absent and must not be enabled until the
  intent, marker, ambiguity, and reconciliation paths are integrated and
  reviewed; `AgentRunner` remains disabled by default and Worker identity stays
  fail-closed.
- Any future execution path must create intents only through the guarded
  creation boundary and must commit the dispatch marker before side effects;
  no alternative creation/dispatch path may bypass the card-scoped unresolved
  guard.
- Trusted read-only external reconciliation adapters and human-review
  operational tooling must be implemented and reviewed; workers cannot infer
  success/failure or auto-retry/auto-reconcile.
- Database CHECK enforcement for closed reasons and lowercase SHA-256
  fingerprints remains deferred to a reviewed additive migration with SQLite
  bootstrap and offline PostgreSQL parity.
- Live PostgreSQL concurrency/recovery validation remains opt-in and has not
  been run; SQLite remains the default backend.
- Operational escalation/observability for blocked cards, approved rollout
  controls, and end-to-end browser/API acceptance remain required before any
  real Worker or external effect is authorized.

## Test results

Focused file after C6c-2:

`38 passed, 3 xfailed` (all three remaining xfails are the strict schema
hardening gaps above; no unexpected xfails).

Relevant regression suites:

`284 passed` across `test_agent_operation_intent_contract.py`,
`test_agent_lifecycle_recovery_concurrency.py`,
`test_agent_execution_lifecycle_contract.py`,
`test_agent_execution_lifecycle_persistence.py`,
`test_agent_worker_contract.py`,
`test_agent_worker_isolation_contract.py`,
`test_agent_run_persistence.py`, `test_alembic_schema.py`,
`test_data_migration.py`, `test_agent_authorization.py`,
`test_agent_role.py`, and `test_security_audit_log.py`.

Full Python suite:

`1299 passed, 24 skipped, 3 xfailed` (the 24 skipped tests are the opt-in live
PostgreSQL tests; the 3 xfailed tests are the deferred schema hardening gaps).

During C6c-1 test authoring, seven initial failures were test setup/expectation
mistakes and were corrected in the test file; none were app defects. C6c-2
introduced no new application changes beyond the operation-intent creation
guard, and no migration, bootstrap, API, frontend, CI, or configuration change.
