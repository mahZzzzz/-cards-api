"""Agent operation-intent database schema hardening (C7b).

Revision ID: 0007_agent_operation_intent_hardening
Revises: 0006_agent_operation_intent
Create Date: 2026-12-30

Closes the three deferred database CHECK gaps documented in
``docs/adr/0011-agent-operation-intent-schema-hardening.md`` and
``docs/adr/0010-c6c1-operation-intent-test-findings.md``:

- ``agent_run_operation_intents.reconciliation_reason`` must be NULL or one
  of the existing 16 service ``REASON_CODES``;
- ``agent_run_operation_intents.request_fingerprint`` must be exactly 64
  lowercase ASCII hexadecimal characters;
- ``agent_run_operation_intent_events.reason`` must be NULL or one of the
  same 16 service ``REASON_CODES``.

SQLite review notes:

- Existing rows are pre-flighted read-only before any DDL. Invalid legacy rows
  abort the migration with a sanitized table/column/row-ordinal error and are
  never deleted, rewritten, normalized, or fabricated.
- SQLite cannot add CHECK constraints with ALTER TABLE, so both tables are
  rebuilt inside one explicit transaction with foreign-key enforcement
  temporarily disabled and verified/restored around the rebuild. All rows,
  primary keys, foreign keys, existing CHECKs, unique/partial indexes, audit
  history, and lifecycle associations are preserved.
- The fresh SQLite bootstrap DDL in ``database.initialize_database()`` mirrors
  this revision so schema-signature parity remains exact.
- Downgrade rebuilds the prior 0006 schema shape while preserving every row;
  it never drops or rewrites data.

PostgreSQL review notes:

- PostgreSQL offline SQL first runs read-only pre-flight DO blocks, then adds
  three named CHECK constraints with ``NOT VALID`` and validates each with
  ``VALIDATE CONSTRAINT`` in the same reviewed transaction. Existing rows are
  never modified.
- Downgrade drops only the three named constraints; it performs no table,
  index, or row changes. Online PostgreSQL migrations remain disabled.
"""

from __future__ import annotations

import re
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_agent_operation_intent_hardening"
down_revision: str | Sequence[str] | None = "0006_agent_operation_intent"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INTENT_TABLE = "agent_run_operation_intents"
AUDIT_TABLE = "agent_run_operation_intent_events"

_REASON_CODES = (
    "intent_created",
    "dispatch_started",
    "provider_ack_success",
    "provider_ack_failed",
    "response_lost",
    "provider_timeout",
    "connection_lost",
    "worker_interrupted",
    "lease_expired",
    "reconciliation_required",
    "reconciliation_unavailable",
    "read_only_evidence",
    "human_review_confirmed",
    "human_review_rejected",
    "cancelled_before_dispatch",
    "untrusted_evidence",
)
_REASON_SET = frozenset(_REASON_CODES)
_REASON_SQL = ", ".join(f"'{code}'" for code in _REASON_CODES)
_HEX_FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
_SAFE_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FOREIGN_KEY_PREFLIGHT_GENERIC_ERROR = (
    "Agent operation-intent schema hardening blocked; existing "
    "foreign-key violations were found; no rows were modified"
)

_CONSTRAINT_FINGERPRINT = "ck_agent_run_operation_intents_fingerprint_sha256"
_CONSTRAINT_INTENT_REASON = "ck_agent_run_operation_intents_reconciliation_reason"
_CONSTRAINT_AUDIT_REASON = "ck_agent_run_operation_intent_events_reason"

_INTENT_INDEX = "ux_agent_run_operation_intents_idempotency"
_AUDIT_EVENT_INDEX = "ux_agent_run_operation_intent_events_event_id"

_INTENT_COLUMNS = (
    "operation_id",
    "run_id",
    "operation_type",
    "idempotency_key",
    "fingerprint_version",
    "request_fingerprint",
    "worker_id",
    "fencing_token",
    "lifecycle_version",
    "state",
    "version",
    "external_operation_id",
    "reconciliation_reason",
    "reconciliation_metadata",
    "dispatch_started_at",
    "completed_at",
    "created_at",
    "updated_at",
)
_AUDIT_COLUMNS = (
    "operation_id",
    "event_seq",
    "event_id",
    "event",
    "from_state",
    "to_state",
    "reason",
    "actor_kind",
    "actor_id",
    "worker_id",
    "fencing_token",
    "lifecycle_version",
    "version",
    "external_operation_id",
    "metadata",
    "created_at",
)

_TEMP_INTENT_TABLE = "agent_run_operation_intents__c7_rebuild"
_TEMP_AUDIT_TABLE = "agent_run_operation_intent_events__c7_rebuild"


def _sqlite_intents_table_sql(table: str, *, hardened: bool) -> str:
    extra_checks = ""
    if hardened:
        extra_checks = f"""
                    CHECK (request_fingerprint NOT GLOB '*[^0-9a-f]*'),
                    CHECK (reconciliation_reason IS NULL OR reconciliation_reason IN ({_REASON_SQL})),
"""
    return f"""
                CREATE TABLE {table} (
                    operation_id TEXT NOT NULL,
                    run_id INTEGER NOT NULL,
                    operation_type TEXT NOT NULL,
                    idempotency_key TEXT NOT NULL,
                    fingerprint_version TEXT NOT NULL DEFAULT 'sha256-v1',
                    request_fingerprint TEXT NOT NULL,
                    worker_id TEXT NOT NULL,
                    fencing_token INTEGER NOT NULL,
                    lifecycle_version INTEGER NOT NULL,
                    state TEXT NOT NULL,
                    version INTEGER NOT NULL DEFAULT 1,
                    external_operation_id TEXT,
                    reconciliation_reason TEXT,
                    reconciliation_metadata TEXT NOT NULL DEFAULT '{{}}',
                    dispatch_started_at INTEGER,
                    completed_at INTEGER,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (operation_id),
                    CHECK (length(operation_id) BETWEEN 1 AND 128),
                    CHECK (operation_type IN ('prepare_isolation', 'run_tests', 'commit_branch', 'run_agent', 'push_branch', 'create_pull_request', 'cleanup')),
                    CHECK (length(idempotency_key) BETWEEN 1 AND 128),
                    CHECK (fingerprint_version = 'sha256-v1'),
                    CHECK (length(request_fingerprint) = 64),
                    CHECK (length(worker_id) BETWEEN 1 AND 128),
                    CHECK (fencing_token > 0),
                    CHECK (lifecycle_version >= 0),
                    CHECK (state IN ('recorded_not_dispatched', 'side_effect_may_have_started', 'confirmed_succeeded', 'confirmed_failed', 'ambiguous', 'requires_reconciliation')),
                    CHECK (version >= 1),
                    CHECK (external_operation_id IS NULL OR length(external_operation_id) BETWEEN 1 AND 128),
                    CHECK (reconciliation_reason IS NULL OR length(reconciliation_reason) BETWEEN 1 AND 128),
                    CHECK (length(reconciliation_metadata) <= 1024),
                    CHECK (dispatch_started_at IS NULL OR dispatch_started_at >= 0),
                    CHECK (completed_at IS NULL OR completed_at >= 0),
                    CHECK (created_at >= 0),
                    CHECK (updated_at >= 0),
                    CHECK (completed_at IS NULL OR dispatch_started_at IS NOT NULL),
                    CHECK ((state IN ('confirmed_succeeded', 'confirmed_failed') AND completed_at IS NOT NULL) OR (state NOT IN ('confirmed_succeeded', 'confirmed_failed') AND completed_at IS NULL)),
                    {extra_checks}FOREIGN KEY (run_id) REFERENCES agent_run_lifecycle(run_id)
                )
            """


def _sqlite_audit_table_sql(table: str, *, hardened: bool) -> str:
    extra_checks = ""
    if hardened:
        extra_checks = f"""
                    CHECK (reason IS NULL OR reason IN ({_REASON_SQL})),
"""
    return f"""
                CREATE TABLE {table} (
                    operation_id TEXT NOT NULL,
                    event_seq INTEGER NOT NULL,
                    event_id TEXT,
                    event TEXT NOT NULL,
                    from_state TEXT,
                    to_state TEXT NOT NULL,
                    reason TEXT,
                    actor_kind TEXT NOT NULL,
                    actor_id INTEGER,
                    worker_id TEXT,
                    fencing_token INTEGER,
                    lifecycle_version INTEGER,
                    version INTEGER NOT NULL,
                    external_operation_id TEXT,
                    metadata TEXT NOT NULL DEFAULT '{{}}',
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (operation_id, event_seq),
                    CHECK (event_seq >= 1),
                    CHECK (event_id IS NULL OR length(event_id) BETWEEN 1 AND 128),
                    CHECK (event IN ('agent_operation.intent.created', 'agent_operation.dispatch.started', 'agent_operation.outcome.recorded', 'agent_operation.reconciliation.required', 'agent_operation.reconciled')),
                    CHECK (from_state IS NULL OR from_state IN ('recorded_not_dispatched', 'side_effect_may_have_started', 'confirmed_succeeded', 'confirmed_failed', 'ambiguous', 'requires_reconciliation')),
                    CHECK (to_state IN ('recorded_not_dispatched', 'side_effect_may_have_started', 'confirmed_succeeded', 'confirmed_failed', 'ambiguous', 'requires_reconciliation')),
                    CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 128),
                    CHECK (actor_kind IN ('worker', 'human', 'recovery')),
                    CHECK (worker_id IS NULL OR length(worker_id) BETWEEN 1 AND 128),
                    CHECK (fencing_token IS NULL OR fencing_token > 0),
                    CHECK (lifecycle_version IS NULL OR lifecycle_version >= 0),
                    CHECK (version >= 1),
                    CHECK (external_operation_id IS NULL OR length(external_operation_id) BETWEEN 1 AND 128),
                    CHECK (length(metadata) <= 1024),
                    CHECK (created_at >= 0),
                    {extra_checks}FOREIGN KEY (operation_id) REFERENCES agent_run_operation_intents(operation_id),
                    FOREIGN KEY (actor_id) REFERENCES users(id)
                )
            """


def _sqlite_rebuild_statements(*, hardened: bool) -> tuple[str, ...]:
    intent_columns = ", ".join(_INTENT_COLUMNS)
    audit_columns = ", ".join(_AUDIT_COLUMNS)
    return (
        _sqlite_intents_table_sql(_TEMP_INTENT_TABLE, hardened=hardened),
        _sqlite_audit_table_sql(_TEMP_AUDIT_TABLE, hardened=hardened),
        f"INSERT INTO {_TEMP_INTENT_TABLE} ({intent_columns}) "
        f"SELECT {intent_columns} FROM {INTENT_TABLE}",
        f"INSERT INTO {_TEMP_AUDIT_TABLE} ({audit_columns}) "
        f"SELECT {audit_columns} FROM {AUDIT_TABLE}",
        f"DROP TABLE {AUDIT_TABLE}",
        f"DROP TABLE {INTENT_TABLE}",
        f"ALTER TABLE {_TEMP_INTENT_TABLE} RENAME TO {INTENT_TABLE}",
        f"ALTER TABLE {_TEMP_AUDIT_TABLE} RENAME TO {AUDIT_TABLE}",
        f"""
            CREATE UNIQUE INDEX {_INTENT_INDEX}
            ON {INTENT_TABLE}(run_id, idempotency_key)
        """,
        f"""
            CREATE UNIQUE INDEX {_AUDIT_EVENT_INDEX}
            ON {AUDIT_TABLE}(operation_id, event_id)
            WHERE event_id IS NOT NULL
        """,
    )


def _sqlite_preflight_violations(cursor) -> list[str]:
    violations: list[str] = []

    cursor.execute(
        f"""
        SELECT operation_id, request_fingerprint, reconciliation_reason
        FROM {INTENT_TABLE}
        ORDER BY operation_id
        """
    )
    for ordinal, (_, fingerprint, reason) in enumerate(
        cursor.fetchall(), start=1
    ):
        if reason is not None and (
            not isinstance(reason, str) or reason not in _REASON_SET
        ):
            violations.append(
                f"{INTENT_TABLE}.reconciliation_reason row {ordinal}"
            )
        if not isinstance(fingerprint, str) or not _HEX_FINGERPRINT_RE.fullmatch(
            fingerprint
        ):
            violations.append(
                f"{INTENT_TABLE}.request_fingerprint row {ordinal}"
            )

    cursor.execute(
        f"""
        SELECT reason
        FROM {AUDIT_TABLE}
        ORDER BY operation_id, event_seq
        """
    )
    for ordinal, (reason,) in enumerate(cursor.fetchall(), start=1):
        if reason is not None and (
            not isinstance(reason, str) or reason not in _REASON_SET
        ):
            violations.append(f"{AUDIT_TABLE}.reason row {ordinal}")

    return violations


def _sqlite_quoted_identifier(identifier: object) -> str:
    if not isinstance(identifier, str) or not _SAFE_IDENTIFIER_RE.fullmatch(
        identifier
    ):
        raise ValueError("unsafe SQLite identifier")
    return f'"{identifier}"'


def _sqlite_primary_key_columns(cursor, table: str) -> tuple[str, ...]:
    quoted_table = _sqlite_quoted_identifier(table)
    rows = cursor.execute(f"PRAGMA table_info({quoted_table})").fetchall()
    if not rows:
        raise ValueError("missing SQLite table metadata")

    primary_key_columns: list[tuple[int, str]] = []
    for row in rows:
        if len(row) < 6:
            raise ValueError("malformed SQLite table metadata")
        column_name = row[1]
        if not isinstance(column_name, str) or not _SAFE_IDENTIFIER_RE.fullmatch(
            column_name
        ):
            raise ValueError("unsafe SQLite column identifier")
        if column_name.casefold() in {"rowid", "_rowid_", "oid"}:
            raise ValueError("ambiguous SQLite rowid alias")
        try:
            primary_key_position = int(row[5])
        except (TypeError, ValueError):
            raise ValueError("malformed SQLite primary-key metadata") from None
        if primary_key_position > 0:
            primary_key_columns.append((primary_key_position, column_name))

    if not primary_key_columns:
        raise ValueError("missing SQLite primary key")
    primary_key_columns.sort(key=lambda item: item[0])
    return tuple(column_name for _, column_name in primary_key_columns)


def _sqlite_foreign_key_columns(
    cursor, table: str
) -> dict[int, tuple[str, ...]]:
    quoted_table = _sqlite_quoted_identifier(table)
    rows = cursor.execute(
        f"PRAGMA foreign_key_list({quoted_table})"
    ).fetchall()
    grouped: dict[int, list[tuple[int, str]]] = {}
    for row in rows:
        if len(row) < 5:
            raise ValueError("malformed SQLite foreign-key metadata")
        foreign_key_id, sequence, _parent, from_column = row[:4]
        if not isinstance(foreign_key_id, int) or not isinstance(sequence, int):
            raise ValueError("malformed SQLite foreign-key metadata")
        if not isinstance(from_column, str) or not _SAFE_IDENTIFIER_RE.fullmatch(
            from_column
        ):
            raise ValueError("unsafe SQLite foreign-key column")
        grouped.setdefault(foreign_key_id, []).append((sequence, from_column))

    result: dict[int, tuple[str, ...]] = {}
    for foreign_key_id, entries in grouped.items():
        entries.sort(key=lambda item: item[0])
        sequences = [sequence for sequence, _ in entries]
        if len(set(sequences)) != len(sequences):
            raise ValueError("duplicate SQLite foreign-key sequence")
        result[foreign_key_id] = tuple(column for _, column in entries)
    return result


def _sqlite_table_ordinals(
    cursor, table: str
) -> dict[object, int]:
    primary_key_columns = _sqlite_primary_key_columns(cursor, table)
    quoted_table = _sqlite_quoted_identifier(table)
    order_by = ", ".join(
        _sqlite_quoted_identifier(column)
        for column in primary_key_columns
    )
    rows = cursor.execute(
        f"SELECT rowid FROM {quoted_table} ORDER BY {order_by}"
    ).fetchall()
    ordinals: dict[object, int] = {}
    for ordinal, row in enumerate(rows, start=1):
        if len(row) != 1:
            raise ValueError("malformed SQLite rowid query")
        rowid = row[0]
        if rowid is None or rowid in ordinals:
            raise ValueError("unstable SQLite rowid ordering")
        ordinals[rowid] = ordinal
    return ordinals


def _sqlite_foreign_key_violation_descriptions(cursor) -> list[str]:
    try:
        raw_violations = cursor.execute("PRAGMA foreign_key_check").fetchall()
        if not raw_violations:
            return []

        foreign_keys_by_table: dict[str, dict[int, tuple[str, ...]]] = {}
        ordinals_by_table: dict[str, dict[object, int]] = {}
        resolved: set[tuple[str, tuple[str, ...], int]] = set()

        for violation in raw_violations:
            if len(violation) != 4:
                raise ValueError("malformed SQLite foreign-key violation")
            table, rowid, _parent, foreign_key_id = violation
            if not isinstance(table, str):
                raise ValueError("malformed SQLite foreign-key table")
            _sqlite_quoted_identifier(table)
            if not isinstance(foreign_key_id, int):
                raise ValueError("malformed SQLite foreign-key identifier")
            if rowid is None:
                raise ValueError("missing SQLite rowid")

            if table not in foreign_keys_by_table:
                foreign_keys_by_table[table] = _sqlite_foreign_key_columns(
                    cursor, table
                )
            columns = foreign_keys_by_table[table].get(foreign_key_id)
            if not columns:
                raise ValueError("missing SQLite foreign-key columns")

            if table not in ordinals_by_table:
                ordinals_by_table[table] = _sqlite_table_ordinals(
                    cursor, table
                )
            ordinal = ordinals_by_table[table].get(rowid)
            if ordinal is None:
                raise ValueError("unresolved SQLite row ordinal")
            resolved.add((table, columns, ordinal))

        descriptions: list[str] = []
        for table, columns, ordinal in sorted(
            resolved, key=lambda item: (item[0], item[1], item[2])
        ):
            if len(columns) == 1:
                column_label = columns[0]
            else:
                column_label = "(" + ", ".join(columns) + ")"
            descriptions.append(
                f"{table}.{column_label} row {ordinal}"
            )
        return descriptions
    except Exception:
        raise RuntimeError(
            _FOREIGN_KEY_PREFLIGHT_GENERIC_ERROR
        ) from None


def _sqlite_row_counts(cursor) -> tuple[int, int]:
    intent_count = cursor.execute(
        f"SELECT COUNT(*) FROM {INTENT_TABLE}"
    ).fetchone()[0]
    audit_count = cursor.execute(
        f"SELECT COUNT(*) FROM {AUDIT_TABLE}"
    ).fetchone()[0]
    return int(intent_count), int(audit_count)


def _run_sqlite_rebuild(*, upgrading: bool) -> None:
    bind = op.get_bind()
    raw = bind.connection.dbapi_connection
    cursor = raw.cursor()
    original_foreign_keys = None
    try:
        original_foreign_keys = int(
            cursor.execute("PRAGMA foreign_keys").fetchone()[0]
        )
        if raw.in_transaction:
            # Alembic's per-migration wrapper may already hold the SQLAlchemy
            # transaction object without an active DBAPI transaction. Commit
            # only a clean boundary before changing connection PRAGMAs.
            raw.commit()
        cursor.execute("PRAGMA foreign_keys = OFF")
        cursor.execute("BEGIN IMMEDIATE")

        if upgrading:
            violations = _sqlite_preflight_violations(cursor)
            if violations:
                raise RuntimeError(
                    "Agent operation-intent schema hardening blocked; "
                    "no rows were modified; violations: "
                    + "; ".join(violations)
                )

        foreign_key_violations = (
            _sqlite_foreign_key_violation_descriptions(cursor)
        )
        if foreign_key_violations:
            raise RuntimeError(
                "Agent operation-intent schema hardening blocked; existing "
                "foreign-key violations were found; no rows were modified; "
                "violations: "
                + "; ".join(foreign_key_violations)
            )

        counts_before = _sqlite_row_counts(cursor)
        for statement in _sqlite_rebuild_statements(hardened=upgrading):
            cursor.execute(statement)

        counts_after = _sqlite_row_counts(cursor)
        if counts_after != counts_before:
            raise RuntimeError(
                "Agent operation-intent schema hardening failed row-count "
                "verification; the transaction was rolled back"
            )
        cursor.execute("PRAGMA foreign_key_check")
        if cursor.fetchall():
            raise RuntimeError(
                "Agent operation-intent schema hardening failed foreign-key "
                "verification; the transaction was rolled back"
            )
        raw.commit()
    except Exception:
        if raw.in_transaction:
            raw.rollback()
        raise
    finally:
        try:
            if original_foreign_keys is not None:
                cursor.execute(
                    f"PRAGMA foreign_keys = {original_foreign_keys}"
                )
        finally:
            cursor.close()


def _postgres_preflight_sql(
    *,
    table: str,
    column: str,
    condition: str,
    order_by: str,
) -> str:
    return f"""
DO $$
DECLARE
    violation_row BIGINT;
BEGIN
    SELECT numbered.ordinal
    INTO violation_row
    FROM (
        SELECT ROW_NUMBER() OVER (ORDER BY {order_by}) AS ordinal,
               {column} AS column_value
        FROM {table}
    ) AS numbered
    WHERE {condition.replace(column, "numbered.column_value")}
    ORDER BY numbered.ordinal
    LIMIT 1;
    IF violation_row IS NOT NULL THEN
        RAISE EXCEPTION USING MESSAGE =
            'Agent operation-intent schema hardening blocked: '
            || '{table}.{column} row '
            || violation_row::text
            || '; no rows were modified';
    END IF;
END
$$"""


def _postgres_preflight_statements() -> tuple[str, ...]:
    reason_condition_intent = (
        "reconciliation_reason IS NOT NULL AND "
        f"reconciliation_reason NOT IN ({_REASON_SQL})"
    )
    reason_condition_audit = (
        "reason IS NOT NULL AND "
        f"reason NOT IN ({_REASON_SQL})"
    )
    return (
        _postgres_preflight_sql(
            table=INTENT_TABLE,
            column="reconciliation_reason",
            condition=reason_condition_intent,
            order_by="operation_id",
        ),
        _postgres_preflight_sql(
            table=INTENT_TABLE,
            column="request_fingerprint",
            condition=(
                "request_fingerprint IS NULL OR "
                "request_fingerprint !~ '^[0-9a-f]{64}$'"
            ),
            order_by="operation_id",
        ),
        _postgres_preflight_sql(
            table=AUDIT_TABLE,
            column="reason",
            condition=reason_condition_audit,
            order_by="operation_id, event_seq",
        ),
    )


def _postgres_upgrade() -> None:
    for statement in _postgres_preflight_statements():
        op.execute(sa.text(statement))
    additions = (
        (
            _CONSTRAINT_FINGERPRINT,
            INTENT_TABLE,
            "request_fingerprint ~ '^[0-9a-f]{64}$'",
        ),
        (
            _CONSTRAINT_INTENT_REASON,
            INTENT_TABLE,
            "reconciliation_reason IS NULL OR "
            f"reconciliation_reason IN ({_REASON_SQL})",
        ),
        (
            _CONSTRAINT_AUDIT_REASON,
            AUDIT_TABLE,
            f"reason IS NULL OR reason IN ({_REASON_SQL})",
        ),
    )
    for name, table, condition in additions:
        op.execute(
            sa.text(
                f"ALTER TABLE {table} ADD CONSTRAINT {name} "
                f"CHECK ({condition}) NOT VALID"
            )
        )
        op.execute(
            sa.text(f"ALTER TABLE {table} VALIDATE CONSTRAINT {name}")
        )


def _postgres_downgrade() -> None:
    for name, table in (
        (_CONSTRAINT_AUDIT_REASON, AUDIT_TABLE),
        (_CONSTRAINT_INTENT_REASON, INTENT_TABLE),
        (_CONSTRAINT_FINGERPRINT, INTENT_TABLE),
    ):
        op.execute(
            sa.text(f"ALTER TABLE {table} DROP CONSTRAINT {name}")
        )


def upgrade() -> None:
    dialect = op.get_context().dialect.name
    if dialect == "sqlite":
        if op.get_context().as_sql:
            for statement in _sqlite_rebuild_statements(hardened=True):
                op.execute(sa.text(statement))
        else:
            _run_sqlite_rebuild(upgrading=True)
    elif dialect == "postgresql":
        _postgres_upgrade()
    else:
        raise RuntimeError(f"Unsupported dialect for 0007: {dialect}")


def downgrade() -> None:
    dialect = op.get_context().dialect.name
    if dialect == "sqlite":
        if op.get_context().as_sql:
            for statement in _sqlite_rebuild_statements(hardened=False):
                op.execute(sa.text(statement))
        else:
            _run_sqlite_rebuild(upgrading=False)
    elif dialect == "postgresql":
        _postgres_downgrade()
    else:
        raise RuntimeError(f"Unsupported dialect for 0007: {dialect}")
