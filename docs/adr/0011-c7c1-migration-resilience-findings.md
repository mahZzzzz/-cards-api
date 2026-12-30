# C7c-1 migration 0007 resilience findings

Status: C7c-1 independent validation is complete and the one confirmed
diagnostic defect (`C7c-1-1`) was fixed by C7c-2. C7c-2 changed only the SQLite
foreign-key pre-flight diagnostic in
`migrations/versions/0007_agent_operation_intent_hardening.py`, added focused
diagnostic coverage in
`tests/test_agent_operation_intent_migration_resilience.py`, and updated this
findings document. No database bootstrap, application, migration 0006, API,
frontend, CI, or configuration file was changed.

## Scope and safety

Focused test file:
`tests/test_agent_operation_intent_migration_resilience.py` (26 collected
tests: the original 22 C7c-1 tests plus 4 focused C7c-2 diagnostic tests).

Every test uses disposable temporary SQLite files under pytest `tmp_path` (or
the isolated test fixture database for imports) with realistic synthetic users,
cards, comments, counters, sessions, agent runs, lifecycle rows, operation
intents, and audit events. No test touches the real `cards.db`, `.env`,
PostgreSQL, credentials, Docker, network, subprocesses, Git delivery commands,
or Agent/LLM execution.

Fault injection is deterministic and in-process. It wraps the in-memory 0007
revision module returned by `alembic.util.load_python_file` to substitute one
SQL statement in `_sqlite_rebuild_statements`, alter one boundary helper
(`_sqlite_row_counts`), replace metadata lookup with a deterministic failure,
or observe `_run_sqlite_rebuild`. No implementation file is edited by a test,
and no timing, sleep, or probabilistic behavior is used.

## Coverage and observed results

### 1. Upgrade `0006 -> 0007` data, schema, and contract preservation — passed

The realistic seed has 2 users, 2 cards, 2 comments, 1 session, 1 login-attempt
row, 1 AI-usage row, 5 counters, 2 agent runs, 2 agent-run events, 2 lifecycle
rows, 3 lifecycle transitions, 4 operation intents, and 6 operation-intent
audit events.

After upgrading to `0007_agent_operation_intent_hardening`:

- every row in every table snapshot is identical, including all intent and
  audit rows, IDs, lifecycle history, payload metadata, and timestamps;
- revision marker is `0007_agent_operation_intent_hardening`;
- all 11 unrelated table signatures are unchanged (columns, foreign keys,
  indexes, checks), and the expected table set is unchanged;
- lifecycle and `agent_runs` joins remain intact for all seeded intents;
- named unique index `ux_agent_run_operation_intents_idempotency` remains
  non-partial unique on `(run_id, idempotency_key)`;
- named partial unique index
  `ux_agent_run_operation_intent_events_event_id` remains unique on
  `(operation_id, event_id)` with `event_id IS NOT NULL`;
- duplicate idempotency key on the same run is rejected; the same key on a
  different run is allowed;
- multiple `NULL` `event_id` values are accepted, and duplicate non-`NULL`
  `event_id` per operation is rejected;
- foreign keys (`run_id`, `operation_id`, `actor_id`) and existing
  non-hardening checks (`state`) remain enforced;
- the three hardened SQLite CHECK expressions are present on both intent and
  audit tables.

Post-upgrade direct-SQL contract checks passed on insert and update:

- all 16 service `REASON_CODES` values are accepted on both
  `reconciliation_reason` and audit `reason`;
- `NULL` remains accepted on both columns;
- arbitrary free text, wrong case, leading/trailing whitespace, and unknown
  suffixes are rejected on both columns;
- malformed fingerprints are rejected for uppercase hex, non-hex, whitespace,
  newline, non-ASCII, wrong length, and sentinel text; canonical lowercase
  64-character hex remains accepted.

### 2. Invalid legacy data fails before DDL — passed after C7c-2

Each of the three gap cases was injected into a disposable `0006` database:
invalid `agent_run_operation_intents.reconciliation_reason`, malformed
`agent_run_operation_intents.request_fingerprint`, and invalid
`agent_run_operation_intent_events.reason`.

For all three cases:

- upgrade aborts before any rebuild statement (`build_calls == []`);
- the error message identifies the exact table, column, and 1-based row
  ordinal ordered by primary key;
- no synthetic reason, fingerprint, metadata, external-operation, audit
  secret, or "synthetic" marker appears in the error;
- revision remains `0006_agent_operation_intent`;
- every table row and the full `sqlite_master` schema are byte-for-byte
  unchanged, including both named indexes and all constraints;
- `PRAGMA foreign_key_check`, `PRAGMA integrity_check`, uniqueness of
  `operation_id`, and audit-parent integrity remain valid.

Pre-existing foreign-key violations (injected on disposable `0006` databases
with foreign-key enforcement disabled only for the injection) also abort
before any rebuild statement, leave revision/schema/rows/indexes unchanged,
and leak no raw values. After the C7c-2 fix, diagnostics identify the affected
table, child column(s), and primary-key-ordered 1-based row ordinal; see the
resolution section below.

### 3. Deterministic fault injection and complete rollback — passed

Injected failures and observed outcomes:

- copy failure for `agent_run_operation_intents` (duplicate PK via injected
  duplicate `INSERT ... SELECT` source): full rollback;
- copy failure for `agent_run_operation_intent_events`: full rollback;
- index recreation failure for the intent idempotency unique index: full
  rollback;
- index recreation failure for the audit partial unique index: full rollback;
- row-count validation failure at the boundary check: raises deterministic
  `row-count verification` error and rolls back;
- post-rebuild foreign-key validation failure (injected orphan audit row while
  masking the pre-check count): raises deterministic `foreign-key verification`
  error and rolls back.

For every failure case, revision returns to `0006_agent_operation_intent`, all
rows and full schema match the pre-upgrade snapshots, no `*__c7_rebuild*`
temporary objects remain, `PRAGMA foreign_key_check` and integrity checks are
clean (except the deliberately injected FK case before pre-flight), and raw
secret sentinels do not appear in the error.

`PRAGMA foreign_keys` was observed as enabled (`1`) immediately before and
immediately after `_run_sqlite_rebuild` on both successful upgrade and injected
copy failure, confirming restoration in both paths.

### 4. Downgrade `0007 -> 0006` and re-upgrade — passed

After `command.downgrade(config, "0006_agent_operation_intent")`:

- revision is `0006_agent_operation_intent`;
- every intent, audit, lifecycle, agent-run, and unrelated row is preserved
  exactly;
- full schema signature matches a pristine database created directly at
  `0006` (columns, foreign keys, indexes, checks; hardening CHECKs absent);
- foreign-key, unique-idempotency, and partial-unique-`event_id` constraints
  remain functional;
- a new valid row can be added under the permissive `0006` schema and survives
  re-upgrade;
- re-upgrade restores the hardened schema signature and preserves all rows.

Invalid legacy data (each of the three gap types) introduced after downgrade
is rejected on re-upgrade before DDL, with revision `0006`, schema, rows, and
indexes untouched and no secret/raw-value leakage.

### 5. Schema parity and PostgreSQL offline SQL — passed

- Fresh `database.initialize_database()` bootstrap schema signature equals the
  migrated Alembic head `0007` signature, including all three hardened checks,
  indexes, foreign keys, and columns.
- Offline PostgreSQL upgrade SQL (rendered to an in-memory buffer only; no
  connection) contains exactly three `ADD CONSTRAINT ... CHECK ... NOT VALID`
  statements and three `VALIDATE CONSTRAINT` statements for the three named
  hardening constraints, includes the canonical regex and all 16 reason codes,
  updates only `alembic_version`, and contains no SQLite-only syntax
  (`glob`, `pragma`, `rowid`, `begin immediate`, `__c7_rebuild`) and no
  table/data-destructive statements.
- Offline PostgreSQL downgrade SQL drops exactly those three named constraints,
  contains no `ADD CONSTRAINT`/`VALIDATE CONSTRAINT` or table/data statements,
  updates only `alembic_version`, and contains no SQLite-only syntax.

## Resolved defect: `C7c-1-1` — sanitized foreign-key pre-flight diagnostics

### Root cause (C7c-1 observation)

ADR 0011 section 4.2 requires that a pre-existing SQLite foreign-key violation
abort the migration before schema or row modification and raise a deterministic
sanitized error identifying the affected table, column, and 1-based row
ordinal ordered by primary key. The C7b implementation checked
`PRAGMA foreign_key_check`, discarded its returned rows, and raised only:

```text
Agent operation-intent schema hardening blocked; existing foreign-key violations were found; no rows were modified
```

Safety behavior was already correct (abort before DDL, no row/schema/revision
change, no raw-value leakage), but the required table/column/ordinal
identifiers were missing. The C7c-1 test
`test_preexisting_foreign_key_violation_error_identifies_table_column_and_row_ordinal`
captured the contract failure.

### C7c-2 minimal fix

Only the SQLite pre-flight path in
`migrations/versions/0007_agent_operation_intent_hardening.py` was changed.
`_run_sqlite_rebuild` now calls
`_sqlite_foreign_key_violation_descriptions(cursor)` before any rebuild DDL
and raises the existing blocked error with deterministic diagnostics:

```text
Agent operation-intent schema hardening blocked; existing foreign-key violations were found; no rows were modified; violations: <table>.<column> row <ordinal>
```

For composite foreign keys, columns are rendered in declared foreign-key
sequence order as `<table>.(<col_a>, <col_b>) row <ordinal>`.

Implementation details:

- Reads `PRAGMA foreign_key_check` rows `(table, rowid, parent, fkid)` and
  uses `fkid` to look up child columns from `PRAGMA foreign_key_list(table)`
  ordered by `seq`.
- Validates all schema identifiers against
  `^[A-Za-z_][A-Za-z0-9_]*$`; only validated schema table/column names and the
  computed ordinal are included in output.
- Derives primary-key columns from `PRAGMA table_info(table)` `pk` positions,
  then computes the 1-based ordinal by reading internal rowids ordered by
  those primary-key columns. Raw rowid values are used only internally for
  matching and are never included in the error message.
- Fails closed with the previous generic sanitized message if metadata is
  unavailable or malformed, including missing tables/primary keys, ambiguous
  `rowid`/`_rowid_`/`oid` alias columns, `WITHOUT ROWID` tables, unsupported
  foreign-key metadata, unresolvable rowids, or unexpected query errors. No
  raw exception text or guessed identifiers are exposed.
- Sorts multiple violations deterministically by `(table, columns, ordinal)`
  and joins diagnostics with `; `.

The pre-flight remains read-only, runs before any rebuild statement, retains
the existing transaction/rollback/finally `PRAGMA foreign_keys` restoration,
and leaves table definitions, constraints, indexes, revision IDs, downgrade,
and PostgreSQL offline SQL unchanged.

### C7c-2 verification evidence

- The previously failing test now passes and asserts the exact diagnostic
  `agent_run_operation_intent_events.operation_id row 7` for the seeded audit
  FK violation.
- New `test_multiple_foreign_key_violations_report_deterministically_without_values`
  injects two orphan audit rows and one invalid intent `run_id`, verifies the
  exact ordered diagnostic list row 1, row 8, and row 5, and confirms stored
  operation IDs, raw FK values, and secret sentinels never appear.
- New `test_composite_foreign_key_violations_use_ordered_columns_and_primary_key_ordinal`
  creates a disposable composite-FK probe where hidden rowids differ from
  primary-key order, verifies
  `probe_composite_child.(parent_a, parent_b) row 1/2`, confirms the valid
  third row is not reported, and confirms no secrets, parent values, raw
  rowids, schema, or data changes.
- New `test_unresolvable_foreign_key_metadata_fails_closed_generic` uses a
  disposable foreign-key child table without a primary key and verifies the
  exact generic sanitized error, no guessed identifiers/ordinal, no secret
  leakage, and no schema/data/revision changes.
- New `test_unexpected_foreign_key_metadata_error_is_sanitized_and_rolled_back`
  forces a metadata helper exception containing a secret sentinel and verifies
  the generic sanitized error, no leaked exception text, and complete rollback.
- All existing preservation, invalid-legacy, rollback, downgrade/re-upgrade,
  parity, and PostgreSQL offline tests remain unchanged in assertion strength
  and pass.

## Validation commands and exact results

Run from `C:\Users\Asus\Desktop\cards-api` using
`.venv\Scripts\python.exe -m pytest`:

- `tests/test_agent_operation_intent_migration_resilience.py`:
  **26 passed**, 1 warning (`fitz` FutureWarning from the environment).
- `tests/test_agent_operation_intent_schema_hardening.py`: **69 passed**,
  1 warning.
- Combined resilience + schema-hardening run: **95 passed**, 1 warning.
- `tests/test_alembic_schema.py` `tests/test_alembic_postgres.py`:
  **24 passed**, 1 warning.
- `tests/test_agent_operation_intent_recovery_concurrency.py`
  `tests/test_agent_operation_intent_contract.py`
  `tests/test_agent_lifecycle_recovery_concurrency.py`: **84 passed**,
  1 warning.
- Full Python suite `tests`: **1397 passed, 24 skipped**, 1 warning in
  180.99s.

`git diff --check` was clean aside from the pre-existing LF/CRLF working-copy
warnings. `git status -sb` showed only the expected C7 changes plus the
pre-existing untracked `web/` directory. No commits, pushes, branch changes,
merges, deployments, or stash modifications were performed.

## Remaining risks and limitations

- The resilience tests validate SQLite schema/data behavior and offline
  PostgreSQL SQL rendering only; they do not execute PostgreSQL DDL or live
  data migration.
- The diagnostic intentionally fails closed with a generic sanitized message
  for unsupported or hand-altered SQLite metadata (for example missing
  primary keys, `WITHOUT ROWID`, ambiguous rowid alias columns, or malformed
  pragma output) rather than guessing a table/column/ordinal.
- No test weakness, skipped scenario, timing dependency, or new defect remains
  in the C7c-1/C7c-2 scope.
