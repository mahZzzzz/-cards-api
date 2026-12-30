# ADR 0011: Agent operation-intent database schema hardening (C7a)

- **Status:** Design proposal and failing-first contract tests only. **No
  application code, bootstrap DDL, Alembic revision, migration logic, API,
  frontend, CI, configuration, or production behavior is changed by C7a.**
  The existing strict xfails in
  `tests/test_agent_operation_intent_recovery_concurrency.py` are intentionally
  left untouched.
- **Date:** 2026-12-30
- **Branch:** `feature/agent-runner` (expected HEAD `0aa8732`)
- **Scope:** Close the three deferred database CHECK gaps identified by C6c-1
  (`docs/adr/0010-c6c1-operation-intent-test-findings.md`) through a separately
  approved C7b additive hardening migration
  `0007_agent_operation_intent_hardening`, revising
  `0006_agent_operation_intent`. C7a delivers only this ADR and the focused
  failing-first tests in
  `tests/test_agent_operation_intent_schema_hardening.py`.
- **Related:** `docs/adr/0010-agent-operation-intent-reconciliation.md`,
  `docs/adr/0010-c6c1-operation-intent-test-findings.md`,
  `app/agent_runs/operation_intent.py`, `database.py`,
  `migrations/versions/0006_agent_operation_intent.py`.

## 1. Confirmed gaps

Service code (`app.agent_runs.operation_intent`) rejects invalid fingerprints
and unknown reason codes in Python before writing. Direct SQL is not covered
by those service checks. The current SQLite bootstrap DDL and the mirrored
Alembic `0006_agent_operation_intent` DDL contain only these checks:

| # | Table / column | Current CHECK | Gap |
|---|---|---|---|
| 1 | `agent_run_operation_intents.reconciliation_reason` | `reconciliation_reason IS NULL OR length(reconciliation_reason) BETWEEN 1 AND 128` | Accepts arbitrary free text within the length bound. |
| 2 | `agent_run_operation_intents.request_fingerprint` | `length(request_fingerprint) = 64` | Accepts uppercase hex, non-hex 64-character text, whitespace, and non-ASCII characters of length 64; authoritative format is lowercase `[0-9a-f]{64}`. |
| 3 | `agent_run_operation_intent_events.reason` | `reason IS NULL OR length(reason) BETWEEN 1 AND 128` | Accepts arbitrary free text within the length bound. |

All three are low-severity defense-in-depth gaps because every current service
write path validates before SQL and fails closed. The schema must nevertheless
enforce the ADR 0010 contract for direct SQL writers. Historical revision
`0006_agent_operation_intent` must not be edited.

## 2. Closed allow-lists derived from service code

The single authoritative reason allow-list is `REASON_CODES` in
`app/agent_runs/operation_intent.py`. No new reason codes, aliases, or separate
schema-only lists are introduced. Both `reconciliation_reason` and audit
`reason` use the same 16-code set:

- `intent_created`
- `dispatch_started`
- `provider_ack_success`
- `provider_ack_failed`
- `response_lost`
- `provider_timeout`
- `connection_lost`
- `worker_interrupted`
- `lease_expired`
- `reconciliation_required`
- `reconciliation_unavailable`
- `read_only_evidence`
- `human_review_confirmed`
- `human_review_rejected`
- `cancelled_before_dispatch`
- `untrusted_evidence`

Both columns remain nullable. `NULL` is valid; every non-`NULL` value must be
one of the 16 exact case-sensitive codes. The existing 1..128 length bound is
retained as well (all 16 codes already satisfy it).

The fingerprint contract is the existing `sha256-v1` canonical form enforced
by `_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")`:

- exactly 64 characters;
- only lowercase ASCII digits `0-9` and letters `a-f`;
- no uppercase, whitespace, non-ASCII, or non-hex characters;
- `NOT NULL` remains unchanged.

## 3. Proposed database enforcement

Existing columns, primary keys, foreign keys, unique/partial indexes, and all
other CHECK constraints stay intact. The three gap-specific CHECKs are replaced
or extended with stronger equivalents; no data columns, defaults, or indexes
change.

### 3.1 SQLite bootstrap and migrated schema

SQLite cannot add a CHECK constraint with `ALTER TABLE`; the hardening
requires a reviewed table rebuild in migration `0007_agent_operation_intent_hardening`.
The rebuilt table DDL and the fresh-bootstrap DDL in
`database.initialize_database()` must remain signature-identical.

Use these SQLite expressions (in addition to keeping the existing length
checks, or as stronger replacements that preserve the same bounds):

- `request_fingerprint`:
  `CHECK (request_fingerprint NOT GLOB '*[^0-9a-f]*')`
  together with existing `CHECK (length(request_fingerprint) = 64)`.
  `GLOB` is case-sensitive and treats the negated character class as any
  character outside lowercase ASCII hex, so uppercase letters, non-hex,
  whitespace, control characters, and non-ASCII characters are rejected.
- `reconciliation_reason`:
  `CHECK (reconciliation_reason IS NULL OR reconciliation_reason IN ('intent_created', ..., 'untrusted_evidence'))`
  using exactly the 16 `REASON_CODES` values.
- audit `reason`:
  `CHECK (reason IS NULL OR reason IN ('intent_created', ..., 'untrusted_evidence'))`
  using the same 16 values.

Keeping the old length checks alongside the new closed-set checks is preferred
so no previously enforced bound is dropped. Check ordering must match between
bootstrap and migration output so schema-signature parity tests stay identical.

### 3.2 PostgreSQL offline SQL

PostgreSQL support remains offline SQL generation only; online PostgreSQL
migrations stay disabled. Migration `0007` branches on dialect and emits
additive, named CHECK constraints rather than rebuilding tables:

- `ck_agent_run_operation_intents_fingerprint_sha256`:
  `CHECK (request_fingerprint ~ '^[0-9a-f]{64}$')`
- `ck_agent_run_operation_intents_reconciliation_reason`:
  `CHECK (reconciliation_reason IS NULL OR reconciliation_reason IN (...16 codes...))`
- `ck_agent_run_operation_intent_events_reason`:
  `CHECK (reason IS NULL OR reason IN (...16 codes...))`

Each constraint is added with `NOT VALID` first, then validated in the same
reviewed migration/transaction with `VALIDATE CONSTRAINT`. Existing rows are
never rewritten or deleted. The operator runs the reviewed offline SQL in a
single transaction with stop-on-error (for example PostgreSQL
`--single-transaction -v ON_ERROR_STOP=1`); a validation failure rolls the
transaction back so the previous schema and rows remain. The offline SQL must
contain no SQLite-only syntax (`GLOB`, `PRAGMA`, `rowid`, `BEGIN IMMEDIATE`),
no table rebuild, and no data `UPDATE`/`DELETE`/`INSERT`.

Downgrade emits `DROP CONSTRAINT` for only the three named constraints; it
drops no tables and touches no rows.

## 4. Migration `0007_agent_operation_intent_hardening` safety design

### 4.1 Revision chain and parity updates required in C7b

- New revision file:
  `migrations/versions/0007_agent_operation_intent_hardening.py`,
  `revision = "0007_agent_operation_intent_hardening"`,
  `down_revision = "0006_agent_operation_intent"`.
- Do not modify `0006_agent_operation_intent.py`.
- Update SQLite bootstrap DDL in `database.py` for both operation-intent
  tables to include the three new checks, and bump
  `POSTGRES_BASELINE_REVISION` to `0007_agent_operation_intent_hardening`.
- Update `app/data_migration/spec.py` `EXPECTED_ALEMBIC_REVISION` to `0007`
  (table/column specs are unchanged).
- Update existing revision-pin expectations required by the new head (for
  example `tests/test_alembic_schema.py`,
  `tests/test_agent_operation_intent_recovery_concurrency.py`,
  `tests/test_agent_lifecycle_recovery_concurrency.py`,
  `tests/test_assignee_identity.py`).
- Convert the three strict xfails in
  `tests/test_agent_operation_intent_recovery_concurrency.py` to ordinary
  passing regression tests by removing their xfail markers; do not change
  their intended assertions.

### 4.2 Pre-flight validation (no destructive migration)

Before any DDL, `0007` runs read-only pre-flight checks on the existing
database for:

1. non-`NULL` `agent_run_operation_intents.reconciliation_reason` values not in
   the 16-code allow-list;
2. `agent_run_operation_intents.request_fingerprint` values not matching
   exactly 64 lowercase ASCII hex characters;
3. non-`NULL` `agent_run_operation_intent_events.reason` values not in the
   16-code allow-list.

It also checks existing foreign-key integrity before a SQLite rebuild. If any
violation exists, the migration must abort **before modifying schema or rows**
and raise a deterministic sanitized error that identifies the table, column,
and 1-based row ordinal (ordered by primary key), for example naming
`agent_run_operation_intents`, `reconciliation_reason`, and `row 1`. Raw stored
values (reasons, fingerprints, metadata, secrets, or payloads) must never
appear in the error message.

Pre-existing invalid rows are never deleted, updated, normalized, truncated,
backfilled, or replaced with fabricated valid fingerprints/reasons. Repairing
such rows is a separate explicit operator decision and is out of scope for the
migration.

### 4.3 SQLite rebuild procedure

When pre-flight passes, migration `0007` rebuilds the two tables inside one
transaction:

- create replacement tables with the same columns, defaults, foreign keys,
  and all previous checks plus the three new checks, in bootstrap parity order;
- copy every row verbatim with `INSERT ... SELECT` (no expression rewriting);
- recreate the primary keys, foreign keys, named unique indexes
  `ux_agent_run_operation_intents_idempotency` and partial
  `ux_agent_run_operation_intent_events_event_id`, and all checks;
- verify row counts and `PRAGMA foreign_key_check` before completing;
- roll back the whole change on any error, leaving the database at revision
  `0006_agent_operation_intent` with schema and rows unchanged.

Foreign-key enforcement must be correctly restored before the migration
finishes; `PRAGMA foreign_keys` must never be left disabled.

Downgrade `0007 -> 0006` uses the same data-preserving rebuild in reverse:
copy all rows verbatim and restore the prior (length-only) checks and indexes.
No rows are dropped or mutated.

### 4.4 Rollback policy

- Valid data is preserved in both upgrade and downgrade; there is no silent
  data loss and no row creation/deletion/rewriting.
- Operators take and verify a consistent backup before applying the migration
  or a rollback.
- Normal operational rollback should use the reviewed Alembic downgrade
  (`0007 -> 0006`) or the corresponding reviewed offline SQL for PostgreSQL,
  with explicit approval. Downgrade restores the previous permissiveness and
  must be understood as removing the new database-level enforcement; service
  validation remains in place.
- If a pre-flight or validation failure occurs, stop. Do not manually delete
  or rewrite rows to force the migration through; restore the backup or handle
  the offending rows through a separately approved data-remediation task.

## 5. Failing-first test coverage (C7a)

`tests/test_agent_operation_intent_schema_hardening.py` uses only the autouse
isolated temporary SQLite database, disposable temporary SQLite files, and
offline Alembic/PostgreSQL SQL rendering. It never touches the real `cards.db`,
opens a PostgreSQL connection, starts a subprocess, uses Docker/network/Git, or
invokes Agent/LLM code.

Coverage:

- closed allow-list pinned to the service `REASON_CODES` set;
- bootstrap direct-SQL rejection of free-text/non-member `reconciliation_reason`
  and audit `reason`, on insert and update;
- bootstrap acceptance of every service reason code and `NULL` on both columns;
- bootstrap direct-SQL rejection of uppercase, mixed-case, non-hex, whitespace,
  non-ASCII, and wrong-length fingerprints, plus acceptance of canonical
  lowercase hex;
- existence of revision `0007_agent_operation_intent_hardening` revising `0006`
  and Alembic head/schema-signature parity with bootstrap;
- migration preservation of all pre-existing rows, foreign keys, lifecycle
  associations, unique/partial indexes, append-only audit history, and new
  post-migration enforcement;
- safe failure on pre-existing invalid rows for each of the three gaps, with
  revision, schema, and rows unchanged and raw values absent from the error;
- downgrade back to `0006` preserving rows and restoring old schema;
- PostgreSQL offline SQL adding and validating exactly the three named
  constraints, with no SQLite-only syntax and no data-destructive statements,
  and rollback dropping only those constraints.

Expected C7a result: the valid-code and allow-list tests pass, while the
enforcement, revision/head, migration, safe-failure, parity, and PostgreSQL
offline tests fail only because the hardening/`0007` revision is not yet
implemented.

## 6. C7b acceptance criteria

C7b is complete only when all of the following hold:

1. Revision `0007_agent_operation_intent_hardening` exists, revises `0006`,
   and is the single Alembic head; `0006` is unchanged.
2. SQLite bootstrap DDL and migrated SQLite schema include all three hardened
   checks and remain signature-identical.
3. `database.POSTGRES_BASELINE_REVISION` and
   `app.data_migration.spec.EXPECTED_ALEMBIC_REVISION` match `0007`.
4. The three strict xfails in
   `test_agent_operation_intent_recovery_concurrency.py` become passing
   non-xfail regression tests, and existing revision-pin tests reflect the new
   head.
5. All tests in
   `tests/test_agent_operation_intent_schema_hardening.py` pass, including
   direct-SQL rejection, valid-value acceptance, migration data/FK/index/audit
   preservation, safe failure without row/schema loss for each gap, downgrade
   preservation, and PostgreSQL offline SQL expectations.
6. Existing schema, migration, data-migration, operation-intent, and lifecycle
   regression suites pass in ordinary isolated SQLite mode; no live PostgreSQL
   or real database is used.
7. No service/API/frontend/config behavior, new reason code, or data-repair
   logic is introduced; no migration deletes or rewrites legacy rows.
