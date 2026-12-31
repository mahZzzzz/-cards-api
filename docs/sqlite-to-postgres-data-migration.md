# SQLite to PostgreSQL data migration

- **Status:** Step 6.4 tool implemented; its automated coverage is offline
  (fake target), and it was exercised against a live server once during the
  manual rehearsal import of a verified SQLite backup into the disposable
  `cards_api_test` rehearsal database.
- **Runtime PostgreSQL:** selectable via `DATABASE_URL` in
  `database.get_connection()` and verified live by the opt-in
  `tests/test_postgres_live*` suites; **not** the default backend — SQLite
  remains the runtime and production database.
- **Production readiness:** not claimed. Online Alembic migrations remain
  disabled; production PostgreSQL preparation requires explicitly reviewed
  offline SQL and operator approval. This command has no automated live-server
  test, and no production cutover has been approved or performed.

## What this migration copies

The command copies every persisted application table into a fresh PostgreSQL
schema created by the Alembic chain: baseline `0001_initial`,
`0002_agent_role` widening `users.role` to accept `agent`,
`0003_assignee_identity` adding the `cards.assignee_id` user FK,
`0004_agent_runs` adding Agent Run claim/audit tables,
`0005_agent_lifecycle_persistence` adding lifecycle/transition tables,
`0006_agent_operation_intent` adding operation-intent/audit tables, and
`0007_agent_operation_intent_hardening` closing reason and fingerprint CHECK
constraints (current head):

| Table | Preserved data |
|---|---|
| `users` | IDs, usernames, scrypt password hashes, roles, `created_at` |
| `sessions` | token hashes, user IDs, expiry timestamps |
| `cards` | IDs, titles, descriptions, statuses, free-text assignees, and `assignee_id` references |
| `comments` | IDs, card IDs, authors, text |
| `agent_runs` | IDs, card/agent/requester references, idempotency keys, claim states, fencing tokens, lease/heartbeat/created/updated timestamps |
| `agent_run_events` | run/card/agent/actor IDs, event/outcome/reason codes, timestamps (sanitized audit rows) |
| `agent_run_lifecycle` | run/card/agent/worker references, lifecycle state, transition sequence, recovery flags and timestamps |
| `agent_run_lifecycle_transitions` | transition sequences/IDs, from/to states, reason/event codes, actor/worker references, timestamps |
| `agent_run_operation_intents` | operation IDs/types, request fingerprints, run/worker/fencing/lifecycle references, state/version, reconciliation metadata, timestamps |
| `agent_run_operation_intent_events` | operation/event sequences, state transitions, reason/event codes, actor/worker references, metadata, timestamps |
| `counters` | `next_card_id`, `next_comment_id` and any other counter rows |
| `login_attempts` | attempt keys, failure counts, windows, lock timestamps |
| `ai_usage` | user IDs, routes, quota windows, request counts |

It preserves primary keys, foreign-key relationships, ISO-8601 text
timestamps, password hashes and quota windows. It does not transform
timestamps, rehash passwords, rotate sessions or reset counters.

## Prerequisites

1. **A verified source backup.** Never point `--source` at the live
   `cards.db`. The command refuses the project's real `cards.db` by path and
   opens every accepted source with SQLite `mode=ro` plus `PRAGMA query_only`.
2. **An empty PostgreSQL target** prepared by the Alembic chain through the
   application's head revision. The
   command checks `alembic_version` is exactly
   `0007_agent_operation_intent_hardening`, checks every
   table and column, and refuses any target table containing rows.
3. **The psycopg driver** when a real target is used. It is pinned in
   `requirements.txt` (`psycopg[binary]==3.3.10`), so installing the project
   dependencies is enough. The offline `--dry-run` mode does not import it.
4. **A maintenance window.** The migration takes an `EXCLUSIVE` table lock and
   must not race application writes.
5. **A rollback plan.** Store the source backup, the target database backup and
   the command output with the deployment record.

### Preparing the target schema

Online PostgreSQL Alembic migrations are still blocked by
`migrations/env.py`. Production PostgreSQL preparation therefore requires
explicitly reviewed offline SQL and operator approval: generate the DDL
offline, review the complete chain through the current head, and apply it with
`psql`:

```bash
alembic -x db_url=postgresql+psycopg://user@host/cards upgrade head --sql
# Review the SQL, then apply it to the empty target with psql.
```

Verify the target reports `0007_agent_operation_intent_hardening` (the current
head) before migrating.

## Commands

The command is never imported or executed during application startup.

### 1. Offline dry run (no target connection)

```bash
python -m app.data_migration \
  --source /path/to/verified-cards-backup.db \
  --target-url postgresql://user@host/cards \
  --dry-run
```

This validates the source schema, row types, relationships and counters, and
prints row counts, counters and planned sequence values. It does not require
`psycopg`, a server or a password. The target URL is syntax-checked and
redacted; target preflight is skipped.

### 2. Dry run with target preflight

```bash
python -m app.data_migration \
  --source /path/to/verified-cards-backup.db \
  --target-url postgresql://user@host/cards \
  --dry-run --check-target
```

Adds read-only checks of the target Alembic revision, schema and emptiness.
Requires `psycopg` and reachable PostgreSQL.

### 3. Migration

```bash
python -m app.data_migration \
  --source /path/to/verified-cards-backup.db \
  --target-url postgresql://user@host/cards
```

Run this only after the dry run is clean and writes are stopped. On success it
prints `Migration committed.` and a secret-free summary.

## Safety guarantees

- **Read-only source.** `mode=ro`, `PRAGMA query_only`, a read transaction and
  a path guard for the project's `cards.db`. The source file is never written;
  a test compares the file bytes before and after a migration.
- **Explicit invocation only.** Nothing in `app.main`, `database.py` or the
  Alembic environment imports the migration package.
- **No accidental overwrite or duplicate import.** Every application table in
  the target must contain zero rows. The check runs during preflight and again
  inside the write transaction after the lock is taken.
- **One transaction.** All inserts, sequence adjustments and verification run
  inside one PostgreSQL transaction. Any insert, duplicate-key, verification or
  commit failure triggers `ROLLBACK`; a failed run cannot leave partial rows.
- **Consistent snapshot.** The source is copied inside one SQLite read
  transaction and fully validated before the target is touched.
- **Dependency order.** Inserts follow `users` → `sessions` → `cards` →
  `comments` → `agent_runs` → `agent_run_events` → `agent_run_lifecycle` →
  `agent_run_lifecycle_transitions` → `agent_run_operation_intents` →
  `agent_run_operation_intent_events` → `counters` → `login_attempts` →
  `ai_usage`.
- **Counter and ID continuity.** Source counters must be at least
  `MAX(id) + 1`; otherwise the command refuses instead of guessing. Counter
  rows are copied verbatim, and the `cards`, `comments` and `users` serial
  sequences are advanced with `setval(..., false)` so they continue after the
  highest stored IDs.
- **Verification before commit.** Row counts, deterministic content/ID
  fingerprints, foreign-key relationships and counters are checked on the
  target. A mismatch aborts the transaction.
- **No secret output.** Reports contain only table names, counts and numeric
  counters. URL passwords and query parameters are redacted. Driver messages
  are reduced to their exception type so unique-violation detail (for example a
  token hash) is not logged.
- **No live calls.** Tests use temporary SQLite files and an in-memory fake
  target; no server, network request or paid API is contacted.

## Automatic verification

The command verifies, in one transaction:

1. every table's row count matches the source;
2. a deterministic SHA-256 fingerprint of every row and primary key matches the
   source (content, IDs, timestamps, hashes and quota data);
3. `comments.card_id`, `sessions.user_id` and `ai_usage.user_id` have no
   orphans;
4. the target `counters` rows equal the source counters and pass the
   `MAX(id) + 1` rule;
5. after all data checks pass, the serial sequences are advanced before
   commit.

## Manual verification queries

Run these after a committed migration and before cutover. They do not display
password hashes or token hashes.

```sql
SELECT 'users' AS table_name, COUNT(*) FROM users
UNION ALL SELECT 'sessions', COUNT(*) FROM sessions
UNION ALL SELECT 'cards', COUNT(*) FROM cards
UNION ALL SELECT 'comments', COUNT(*) FROM comments
UNION ALL SELECT 'agent_runs', COUNT(*) FROM agent_runs
UNION ALL SELECT 'agent_run_events', COUNT(*) FROM agent_run_events
UNION ALL SELECT 'agent_run_lifecycle', COUNT(*) FROM agent_run_lifecycle
UNION ALL SELECT 'agent_run_lifecycle_transitions', COUNT(*) FROM agent_run_lifecycle_transitions
UNION ALL SELECT 'agent_run_operation_intents', COUNT(*) FROM agent_run_operation_intents
UNION ALL SELECT 'agent_run_operation_intent_events', COUNT(*) FROM agent_run_operation_intent_events
UNION ALL SELECT 'counters', COUNT(*) FROM counters
UNION ALL SELECT 'login_attempts', COUNT(*) FROM login_attempts
UNION ALL SELECT 'ai_usage', COUNT(*) FROM ai_usage;

SELECT COUNT(*) AS orphan_comments
FROM comments c LEFT JOIN cards d ON d.id = c.card_id
WHERE d.id IS NULL;

SELECT COUNT(*) AS orphan_sessions
FROM sessions s LEFT JOIN users u ON u.id = s.user_id
WHERE u.id IS NULL;

SELECT COUNT(*) AS orphan_ai_usage
FROM ai_usage a LEFT JOIN users u ON u.id = a.user_id
WHERE u.id IS NULL;

SELECT COUNT(*) AS orphan_agent_runs
FROM agent_runs r
LEFT JOIN cards c ON c.id = r.card_id
LEFT JOIN users a ON a.id = r.agent_id
LEFT JOIN users q ON q.id = r.requested_by
WHERE c.id IS NULL OR a.id IS NULL OR q.id IS NULL;

SELECT COUNT(*) AS orphan_agent_run_events
FROM agent_run_events e LEFT JOIN agent_runs r ON r.id = e.run_id
WHERE e.run_id IS NOT NULL AND r.id IS NULL;

SELECT * FROM counters ORDER BY name;

SELECT
  (SELECT COALESCE(MAX(id), 0) FROM cards)    AS max_card_id,
  (SELECT value FROM counters WHERE name = 'next_card_id') AS next_card_id,
  (SELECT COALESCE(MAX(id), 0) FROM comments) AS max_comment_id,
  (SELECT value FROM counters WHERE name = 'next_comment_id') AS next_comment_id;

SELECT pg_get_serial_sequence('cards', 'id');
SELECT pg_get_serial_sequence('comments', 'id');
SELECT pg_get_serial_sequence('users', 'id');
```

Compare the counts and `counters` values with the dry-run report. The next
allocated card/comment ID must not be lower than the highest existing ID.

## Rollback

- **Failed run:** the transaction rolls back automatically. The target remains
  empty and the command can be rerun after fixing the cause.
- **Committed run:** there is no automatic reverse data migration. Recreate the
  target schema from Alembic and restore the target from its pre-migration
  backup. The read-only SQLite source remains untouched as the authoritative
  rollback source.
- **After cutover:** writes made in PostgreSQL after cutover are lost if you
  roll back to SQLite. Define a forward-fix path before cutover.
- **Schema rollback:** `alembic downgrade base` drops the application tables,
  but online PostgreSQL downgrades are blocked in this step. Apply reviewed
  offline SQL instead.

## Limitations and remaining cutover steps

- **Rehearsal is not production readiness.** The engine's plan, validation,
  transaction orchestration, adapter SQL shape and rollback logic are covered
  offline against a fake target; the real psycopg adapter, `LOCK TABLE`,
  `setval` and end-to-end import were exercised manually against the
  disposable rehearsal database, and the runtime application path
  (`database.get_connection`, preflight, repository/API behaviour,
  cross-worker races) is verified by the opt-in `tests/test_postgres_live*`
  suites against that same disposable database. None of this proves a
  production cutover: there is no automated live-server test of this
  command, no production-sized rehearsal, no pooling/timeout or
  `max_connections` capacity decision, and no documented backup/restore or
  post-activation rollback procedure. A production cutover additionally
  requires the approvals listed in architecture.md §16.
- **Online PostgreSQL Alembic migrations remain disabled.** The target schema
  must be created from explicitly reviewed offline SQL with operator approval
  for now.
- **Empty target only.** There is no merge, upsert, delta or partial import.
  Re-running after a committed migration is refused by the emptiness check.
- **In-memory staging.** All source rows are held in memory for validation and
  fingerprinting. Very large databases need a streaming/batched version.
- **Single long transaction.** The `EXCLUSIVE` lock blocks writes for the
  duration. The migration role needs lock privileges.
- **Strict integrity.** Orphaned `ai_usage` rows (which have no declared foreign
  key) are rejected, as are unexpected tables or columns. Clean the source or
  extend the specification deliberately.
- **TEXT timestamps stay TEXT.** This step does not convert timestamps to
  `timestamptz`; authentication and session code still parse ISO strings.
- **Sessions are copied as-is.** They remain valid until their stored expiry
  if the token-hash algorithm is unchanged.
- **Sequences are defensive.** The application allocates card/comment IDs from
  the `counters` table, not from the serial defaults; the sequences are advanced
  so an accidental default insert does not immediately collide. PostgreSQL
  `setval` is non-transactional: a run that fails after `setval` may leave an
  advanced sequence with no rows, and the next successful run resets it.

## Tests

`tests/test_data_migration.py` covers success, dry run, secret redaction,
source immutability, the real-`cards.db` guard, schema and revision mismatches,
non-empty targets, duplicate/insert/verification rollback, lock-time
concurrency, orphan rows, inconsistent or missing counters, unexpected schema
elements, invalid role/status/type values, CLI behaviour, fake-psycopg SQL
shape, and Alembic-head parity. No run of `tests/test_data_migration.py`
opens PostgreSQL or the real `cards.db`; live PostgreSQL coverage exists only
in the separately gated `tests/test_postgres_live*` modules, and none of them
targets the real `cards.db`.
