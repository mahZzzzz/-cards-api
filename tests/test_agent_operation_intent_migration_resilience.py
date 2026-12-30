"""C7c-1 migration 0007 resilience, preservation, and rollback validation.

Every test uses disposable temporary SQLite files only. No real ``cards.db``,
PostgreSQL connection, subprocess, network, Docker, Git command, or Agent/LLM
execution is touched.

Fault injection replaces deterministic SQL statements or migration helpers on
the in-process Alembic-loaded 0007 module. No implementation file is modified,
and no timing or sleep-based behavior is used.
"""

from __future__ import annotations

import io
import re
import sqlite3
from pathlib import Path

import pytest
import sqlalchemy
from sqlalchemy import event

import alembic.util as alembic_util
from alembic import command
from alembic.config import Config

import database
from app.agent_runs import operation_intent as intents


ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS = ROOT / "migrations"

LEGACY_REVISION = "0006_agent_operation_intent"
HARDENING_REVISION = "0007_agent_operation_intent_hardening"

INTENT_TABLE = intents.INTENT_TABLE
AUDIT_TABLE = intents.AUDIT_TABLE

REASON_CODES = tuple(sorted(intents.REASON_CODES))

HARDENING_CONSTRAINTS = (
    "ck_agent_run_operation_intents_fingerprint_sha256",
    "ck_agent_run_operation_intents_reconciliation_reason",
    "ck_agent_run_operation_intent_events_reason",
)

HARDENING_SQLITE_CHECKS = (
    "request_fingerprint NOT GLOB '*[^0-9a-f]*'",
    "reconciliation_reason IS NULL OR reconciliation_reason IN (",
    "reason IS NULL OR reason IN (",
)

SENSITIVE_SENTINELS = (
    "SYNTHETIC_PASSWORD_HASH_SENTINEL_ONE",
    "SYNTHETIC_PASSWORD_HASH_SENTINEL_TWO",
    "SYNTHETIC_METADATA_SECRET_SENTINEL",
    "SYNTHETIC_EXTERNAL_OPERATION_SECRET_SENTINEL",
    "SYNTHETIC_SECOND_SECRET_SENTINEL",
    "SYNTHETIC_AUDIT_SECRET_SENTINEL",
)

INVALID_REASON_SENTINEL = (
    "SYNTHETIC_REASON_SECRET operator free text not a closed reason"
)
INVALID_FINGERPRINT_SENTINEL = (
    "SYNTHETICFP_" + ("Z" * (64 - len("SYNTHETICFP_")))
)
INVALID_AUDIT_REASON_SENTINEL = (
    "SYNTHETIC_AUDIT_REASON_SECRET operator free text not a closed reason"
)

SNAPSHOT_ORDERS = {
    "users": "id",
    "cards": "id",
    "comments": "id",
    "sessions": "token_hash",
    "login_attempts": "attempt_key",
    "ai_usage": "user_id, route",
    "counters": "name",
    "agent_runs": "id",
    "agent_run_events": "id",
    "agent_run_lifecycle": "run_id",
    "agent_run_lifecycle_transitions": "run_id, transition_seq",
    INTENT_TABLE: "operation_id",
    AUDIT_TABLE: "operation_id, event_seq",
}

BAD_OPERATION_ID = "op-zzzz-invalid"
BAD_AUDIT_OPERATION_ID = "op-zzzz-invalid-audit"


# ---------------------------------------------------------------------------
# Alembic and SQLite helpers
# ---------------------------------------------------------------------------


def _alembic_config(db_path: Path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return config


def _offline_postgres_config() -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option(
        "sqlalchemy.url",
        "postgresql+psycopg://user@localhost/cards",
    )
    config.output_buffer = io.StringIO()
    return config


def _upgrade(db_path: Path, revision: str = "head") -> None:
    command.upgrade(_alembic_config(db_path), revision)


def _downgrade(db_path: Path, revision: str) -> None:
    command.downgrade(_alembic_config(db_path), revision)


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    return connection


def _current_revision(db_path: Path) -> str | None:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()
        return row[0] if row is not None else None
    except sqlite3.OperationalError:
        return None
    finally:
        connection.close()


def _snapshot_rows(db_path: Path) -> dict[str, list[tuple]]:
    connection = sqlite3.connect(str(db_path))
    try:
        snapshot = {}
        for table, order_by in SNAPSHOT_ORDERS.items():
            rows = connection.execute(
                f"SELECT * FROM {table} ORDER BY {order_by}"
            ).fetchall()
            snapshot[table] = [tuple(row) for row in rows]
        return snapshot
    finally:
        connection.close()


def _snapshot_schema(db_path: Path) -> list[tuple]:
    connection = sqlite3.connect(str(db_path))
    try:
        return connection.execute(
            """
            SELECT type, name, tbl_name, sql
            FROM sqlite_master
            WHERE name NOT LIKE 'sqlite_%'
            ORDER BY type, name
            """
        ).fetchall()
    finally:
        connection.close()


def _table_names(db_path: Path) -> list[str]:
    connection = sqlite3.connect(str(db_path))
    try:
        return [
            row[0]
            for row in connection.execute(
                """
                SELECT name
                FROM sqlite_master
                WHERE type = 'table'
                  AND name NOT LIKE 'sqlite_%'
                  AND name != 'alembic_version'
                ORDER BY name
                """
            ).fetchall()
        ]
    finally:
        connection.close()


def _indexes(db_path: Path, table: str) -> dict[str, tuple]:
    connection = sqlite3.connect(str(db_path))
    try:
        result = {}
        for row in connection.execute(f'PRAGMA index_list("{table}")').fetchall():
            name = row[1]
            columns = tuple(
                info[2]
                for info in connection.execute(
                    f'PRAGMA index_info("{name}")'
                ).fetchall()
            )
            result[name] = (
                int(row[2]),
                row[3],
                int(row[4]),
                columns,
            )
        return result
    finally:
        connection.close()


def _table_sql(db_path: Path, table: str) -> str:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            """
            SELECT sql FROM sqlite_master
            WHERE type = 'table' AND name = ?
            """,
            (table,),
        ).fetchone()
        return row[0] if row and row[0] else ""
    finally:
        connection.close()


def _table_signature(db_path: Path, table: str) -> dict:
    connection = sqlite3.connect(str(db_path))
    try:
        columns = [
            tuple(row)
            for row in connection.execute(
                f'PRAGMA table_info("{table}")'
            ).fetchall()
        ]
        foreign_keys = sorted(
            tuple(row)
            for row in connection.execute(
                f'PRAGMA foreign_key_list("{table}")'
            ).fetchall()
        )
        indexes = []
        for row in connection.execute(
            f'PRAGMA index_list("{table}")'
        ).fetchall():
            columns_for_index = tuple(
                info[2]
                for info in connection.execute(
                    f'PRAGMA index_info("{row[1]}")'
                ).fetchall()
            )
            indexes.append((tuple(row[1:6]), columns_for_index))
        sql_row = connection.execute(
            """
            SELECT sql FROM sqlite_master
            WHERE type = 'table' AND name = ?
            """,
            (table,),
        ).fetchone()
        checks = []
        if sql_row and sql_row[0]:
            checks = sorted(
                re.sub(r"\s+", " ", match).strip().casefold()
                for match in re.findall(
                    r"CHECK\s*\((.*?)\)",
                    sql_row[0],
                    flags=re.IGNORECASE | re.DOTALL,
                )
            )
        return {
            "columns": columns,
            "foreign_keys": foreign_keys,
            "indexes": sorted(indexes),
            "checks": checks,
        }
    finally:
        connection.close()


def _full_schema_signature(db_path: Path) -> dict[str, dict]:
    return {
        table: _table_signature(db_path, table)
        for table in _table_names(db_path)
    }


def _quoted_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _check_sqlite_check_semantics(db_path: Path, table: str) -> None:
    sql = _table_sql(db_path, table)
    normalized = re.sub(r"\s+", " ", sql)
    if table == INTENT_TABLE:
        assert "request_fingerprint NOT GLOB '*[^0-9a-f]*'" in normalized
        assert "reconciliation_reason IS NULL OR reconciliation_reason IN (" in normalized
        assert "CHECK (length(request_fingerprint) = 64)" in normalized
        assert (
            "CHECK (reconciliation_reason IS NULL OR "
            "length(reconciliation_reason) BETWEEN 1 AND 128)"
        ) in normalized
    else:
        assert "reason IS NULL OR reason IN (" in normalized
        assert (
            "CHECK (reason IS NULL OR length(reason) BETWEEN 1 AND 128)"
        ) in normalized


def _assert_cycle_invariants(
    db_path: Path,
    *,
    expected_revision: str | None,
    allow_invalid_foreign_keys: bool = False,
) -> None:
    if expected_revision is not None:
        assert _current_revision(db_path) == expected_revision

    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        if not allow_invalid_foreign_keys:
            assert connection.execute(
                "PRAGMA foreign_key_check"
            ).fetchall() == []
        assert connection.execute("PRAGMA integrity_check").fetchall() == [
            ("ok",)
        ]

        leftover_objects = connection.execute(
            """
            SELECT type, name
            FROM sqlite_master
            WHERE name LIKE '%__c7_rebuild%'
            """
        ).fetchall()
        assert leftover_objects == []

        intent_count, distinct_count = connection.execute(
            f"""
            SELECT COUNT(*), COUNT(DISTINCT operation_id)
            FROM {INTENT_TABLE}
            """
        ).fetchone()
        assert intent_count == distinct_count

        if not allow_invalid_foreign_keys:
            orphan_count = connection.execute(
                f"""
                SELECT COUNT(*)
                FROM {AUDIT_TABLE} AS audit
                LEFT JOIN {INTENT_TABLE} AS intents
                  ON intents.operation_id = audit.operation_id
                WHERE intents.operation_id IS NULL
                """
            ).fetchone()[0]
            assert orphan_count == 0
    finally:
        connection.close()


def _assert_no_sensitive_values(message: str) -> None:
    folded = message.casefold()
    for sentinel in SENSITIVE_SENTINELS:
        assert sentinel.casefold() not in folded
    for sentinel in (
        INVALID_REASON_SENTINEL,
        INVALID_FINGERPRINT_SENTINEL,
        INVALID_AUDIT_REASON_SENTINEL,
    ):
        assert sentinel.casefold() not in folded
    assert "synthetic" not in folded


# ---------------------------------------------------------------------------
# Realistic synthetic data
# ---------------------------------------------------------------------------


def _insert_base_rows(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        INSERT INTO users (id, username, password_hash, role, created_at)
        VALUES
            (1, 'operator-one',
             'SYNTHETIC_PASSWORD_HASH_SENTINEL_ONE', 'admin',
             '2026-01-01T00:00:00+00:00'),
            (2, 'agent-one',
             'SYNTHETIC_PASSWORD_HASH_SENTINEL_TWO', 'agent',
             '2026-01-01T00:00:00+00:00')
        """
    )
    connection.execute(
        """
        INSERT INTO cards (id, title, description, status, assignee, assignee_id)
        VALUES
            (1, 'Synthetic card one', 'First card', 'ready',
             'legacy-assignee', 1),
            (2, 'Synthetic card two', 'Second card', 'spec', NULL, NULL)
        """
    )
    connection.execute(
        """
        INSERT INTO comments (id, card_id, author, text)
        VALUES
            (1, 1, 'operator-one', 'Synthetic comment one'),
            (2, 2, 'operator-one', 'Synthetic comment two')
        """
    )
    connection.execute(
        """
        INSERT INTO sessions (token_hash, user_id, expires_at)
        VALUES
            ('synthetic-session-hash-not-a-token', 1,
             '2099-01-01T00:00:00+00:00')
        """
    )
    connection.execute(
        """
        INSERT INTO login_attempts (
            attempt_key, failed_count, window_started_at, locked_until
        )
        VALUES (
            'synthetic-login-key', 2, '2026-01-01T00:00:00+00:00', NULL
        )
        """
    )
    connection.execute(
        """
        INSERT INTO ai_usage (
            user_id, route, window_started_at, request_count
        )
        VALUES (1, '/assistant/chat', 1000, 3)
        """
    )
    connection.execute(
        """
        INSERT INTO counters (name, value)
        VALUES
            ('next_card_id', 10),
            ('next_comment_id', 10),
            ('next_agent_run_id', 10),
            ('next_agent_run_event_id', 10),
            ('agent_run_fencing_token', 20)
        """
    )


def _insert_agent_runs(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        INSERT INTO agent_runs (
            id, card_id, agent_id, requested_by, idempotency_key,
            claim_state, fencing_token, lease_expires_at, heartbeat_at,
            created_at, updated_at
        )
        VALUES
            (1, 1, 2, 1, 'run-key-one', 'claimed', 11,
             5000, 1000, 1000, 1100),
            (2, 2, 2, 1, 'run-key-two', 'expired', 12,
             4000, 900, 900, 1200)
        """
    )
    connection.execute(
        """
        INSERT INTO agent_run_events (
            id, run_id, card_id, agent_id, actor_id, event, outcome,
            reason, created_at
        )
        VALUES
            (1, 1, 1, 2, 1, 'agent_run.claim.accepted', 'success',
             NULL, 1000),
            (2, 2, 2, 2, NULL, 'agent_run.claim.recovered', 'success',
             'synthetic_recovered', 1200)
        """
    )
    connection.execute(
        """
        INSERT INTO agent_run_lifecycle (
            run_id, card_id, agent_id, worker_id, fencing_token, state,
            transition_seq, last_transition_id, last_reason,
            requires_reconciliation, recovery_required_at, recovered_at,
            created_at, updated_at
        )
        VALUES
            (1, 1, 2, 'worker-alpha', 11, 'running',
             2, 'life-transition-1', 'synthetic_lifecycle_reason',
             0, NULL, NULL, 1000, 1200),
            (2, 2, 2, 'worker-beta', 12, 'failed',
             1, NULL, NULL,
             1, 1300, NULL, 900, 1300)
        """
    )
    connection.execute(
        """
        INSERT INTO agent_run_lifecycle_transitions (
            run_id, transition_seq, transition_id, from_state, to_state,
            reason, event, actor_kind, actor_id, worker_id,
            requires_reconciliation, created_at
        )
        VALUES
            (1, 1, NULL, NULL, 'claimed', 'synthetic_start',
             'agent_run.lifecycle.created', 'worker', NULL,
             'worker-alpha', 0, 1000),
            (1, 2, 'life-transition-1', 'claimed', 'running',
             'synthetic_running', 'agent_run.lifecycle.transitioned',
             'worker', NULL, 'worker-alpha', 0, 1100),
            (2, 1, 'life-transition-2', 'claimed', 'failed',
             'synthetic_failed',
             'agent_run.lifecycle.reconciliation_required',
             'recovery', 1, NULL, 1, 1300)
        """
    )


def _insert_intent(connection: sqlite3.Connection, **overrides):
    values = {
        "operation_id": "op-legacy-1",
        "run_id": 1,
        "operation_type": "prepare_isolation",
        "idempotency_key": "legacy-key-1",
        "fingerprint_version": "sha256-v1",
        "request_fingerprint": "a" * 64,
        "worker_id": "worker-alpha",
        "fencing_token": 11,
        "lifecycle_version": 2,
        "state": "recorded_not_dispatched",
        "version": 1,
        "external_operation_id": None,
        "reconciliation_reason": None,
        "reconciliation_metadata": "{}",
        "dispatch_started_at": None,
        "completed_at": None,
        "created_at": 1000,
        "updated_at": 1000,
    }
    values.update(overrides)
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    connection.execute(
        f"INSERT INTO {INTENT_TABLE} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )
    return values


def _insert_audit(connection: sqlite3.Connection, **overrides):
    values = {
        "operation_id": "op-legacy-1",
        "event_seq": 1,
        "event_id": None,
        "event": "agent_operation.intent.created",
        "from_state": None,
        "to_state": "recorded_not_dispatched",
        "reason": "intent_created",
        "actor_kind": "worker",
        "actor_id": None,
        "worker_id": "worker-alpha",
        "fencing_token": 11,
        "lifecycle_version": 2,
        "version": 1,
        "external_operation_id": None,
        "metadata": "{}",
        "created_at": 1000,
    }
    values.update(overrides)
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    connection.execute(
        f"INSERT INTO {AUDIT_TABLE} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )
    return values


def _seed_operation_rows(connection: sqlite3.Connection) -> None:
    _insert_intent(
        connection,
        operation_id="op-legacy-1",
        run_id=1,
        operation_type="prepare_isolation",
        idempotency_key="legacy-key-1",
        request_fingerprint="a" * 64,
        worker_id="worker-alpha",
        fencing_token=11,
        lifecycle_version=2,
        state="requires_reconciliation",
        version=2,
        external_operation_id="ext-op-legacy-1",
        reconciliation_reason="response_lost",
        reconciliation_metadata=(
            '{"note":"SYNTHETIC_METADATA_SECRET_SENTINEL"}'
        ),
        dispatch_started_at=1010,
        completed_at=None,
        created_at=1010,
        updated_at=1110,
    )
    _insert_intent(
        connection,
        operation_id="op-legacy-2",
        run_id=1,
        operation_type="run_tests",
        idempotency_key="legacy-key-2",
        request_fingerprint="0123456789abcdef" * 4,
        worker_id="worker-alpha",
        fencing_token=11,
        lifecycle_version=2,
        state="recorded_not_dispatched",
        version=1,
        reconciliation_reason=None,
        dispatch_started_at=None,
        completed_at=None,
        created_at=1020,
        updated_at=1020,
    )
    _insert_intent(
        connection,
        operation_id="op-legacy-3",
        run_id=2,
        operation_type="push_branch",
        idempotency_key="legacy-key-3",
        request_fingerprint="b" * 64,
        worker_id="worker-beta",
        fencing_token=12,
        lifecycle_version=1,
        state="requires_reconciliation",
        version=2,
        external_operation_id=(
            "SYNTHETIC_EXTERNAL_OPERATION_SECRET_SENTINEL"
        ),
        reconciliation_reason="reconciliation_required",
        reconciliation_metadata=(
            '{"note":"SYNTHETIC_SECOND_SECRET_SENTINEL"}'
        ),
        dispatch_started_at=1020,
        completed_at=None,
        created_at=1020,
        updated_at=1120,
    )
    _insert_intent(
        connection,
        operation_id="op-legacy-4",
        run_id=2,
        operation_type="commit_branch",
        idempotency_key="legacy-key-4",
        request_fingerprint="c" * 64,
        worker_id="worker-beta",
        fencing_token=12,
        lifecycle_version=1,
        state="confirmed_failed",
        version=2,
        external_operation_id="ext-op-legacy-4",
        reconciliation_reason="provider_ack_failed",
        dispatch_started_at=1030,
        completed_at=1040,
        created_at=1030,
        updated_at=1040,
    )

    _insert_audit(
        connection,
        operation_id="op-legacy-1",
        event_seq=1,
        event_id=None,
        event="agent_operation.intent.created",
        from_state=None,
        to_state="recorded_not_dispatched",
        reason="intent_created",
        actor_kind="worker",
        actor_id=None,
        worker_id="worker-alpha",
        fencing_token=11,
        lifecycle_version=2,
        version=1,
        metadata="{}",
        created_at=1010,
    )
    _insert_audit(
        connection,
        operation_id="op-legacy-1",
        event_seq=2,
        event_id="legacy-event-transition-1",
        event="agent_operation.reconciliation.required",
        from_state="side_effect_may_have_started",
        to_state="requires_reconciliation",
        reason="reconciliation_required",
        actor_kind="recovery",
        actor_id=None,
        worker_id=None,
        fencing_token=11,
        lifecycle_version=2,
        version=2,
        metadata=(
            '{"note":"SYNTHETIC_AUDIT_SECRET_SENTINEL"}'
        ),
        created_at=1100,
    )
    _insert_audit(
        connection,
        operation_id="op-legacy-1",
        event_seq=3,
        event_id="legacy-event-reconciled-1",
        event="agent_operation.reconciled",
        from_state="requires_reconciliation",
        to_state="confirmed_failed",
        reason="human_review_rejected",
        actor_kind="human",
        actor_id=1,
        worker_id=None,
        fencing_token=None,
        lifecycle_version=None,
        version=2,
        metadata="{}",
        created_at=1110,
    )
    _insert_audit(
        connection,
        operation_id="op-legacy-2",
        event_seq=1,
        event_id=None,
        event="agent_operation.intent.created",
        from_state=None,
        to_state="recorded_not_dispatched",
        reason="intent_created",
        actor_kind="worker",
        actor_id=None,
        worker_id="worker-alpha",
        fencing_token=11,
        lifecycle_version=2,
        version=1,
        metadata="{}",
        created_at=1020,
    )
    _insert_audit(
        connection,
        operation_id="op-legacy-3",
        event_seq=1,
        event_id=None,
        event="agent_operation.intent.created",
        from_state=None,
        to_state="recorded_not_dispatched",
        reason="intent_created",
        actor_kind="worker",
        actor_id=None,
        worker_id="worker-beta",
        fencing_token=12,
        lifecycle_version=1,
        version=1,
        metadata="{}",
        created_at=1020,
    )
    _insert_audit(
        connection,
        operation_id="op-legacy-4",
        event_seq=1,
        event_id="legacy-event-4-1",
        event="agent_operation.outcome.recorded",
        from_state="side_effect_may_have_started",
        to_state="confirmed_failed",
        reason=None,
        actor_kind="worker",
        actor_id=None,
        worker_id="worker-beta",
        fencing_token=12,
        lifecycle_version=1,
        version=2,
        metadata="{}",
        created_at=1040,
    )


def _seed_realistic_dataset(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            _insert_base_rows(connection)
            _insert_agent_runs(connection)
            _seed_operation_rows(connection)
    finally:
        connection.close()


def _seed_legacy_database(db_path: Path) -> None:
    _upgrade(db_path, LEGACY_REVISION)
    _seed_realistic_dataset(db_path)


# ---------------------------------------------------------------------------
# Deterministic migration hooks
# ---------------------------------------------------------------------------


def _install_0007_patch(monkeypatch, mutate) -> None:
    original_load = alembic_util.load_python_file

    def load_python_file(dir_, filename):
        module = original_load(dir_, filename)
        if getattr(module, "revision", None) == HARDENING_REVISION:
            mutate(module)
        return module

    monkeypatch.setattr(alembic_util, "load_python_file", load_python_file)


def _record_rebuild_statements(monkeypatch) -> list[bool]:
    calls: list[bool] = []

    def mutate(module):
        original = module._sqlite_rebuild_statements

        def recording(*, hardened):
            calls.append(hardened)
            return original(hardened=hardened)

        module._sqlite_rebuild_statements = recording

    _install_0007_patch(monkeypatch, mutate)
    return calls


def _install_fk_enforcement_hook(monkeypatch) -> list[tuple[str, int]]:
    observations: list[tuple[str, int]] = []
    original_create_engine = sqlalchemy.create_engine

    def create_engine_with_foreign_keys(*args, **kwargs):
        engine = original_create_engine(*args, **kwargs)

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys = ON")
            finally:
                cursor.close()

        return engine

    monkeypatch.setattr(
        sqlalchemy,
        "create_engine",
        create_engine_with_foreign_keys,
    )

    def mutate(module):
        original = module._run_sqlite_rebuild

        def observed(*, upgrading):
            raw = module.op.get_bind().connection.dbapi_connection
            cursor = raw.cursor()
            try:
                before = int(
                    cursor.execute("PRAGMA foreign_keys").fetchone()[0]
                )
            finally:
                cursor.close()
            observations.append(("before", before))
            try:
                return original(upgrading=upgrading)
            finally:
                cursor = raw.cursor()
                try:
                    after = int(
                        cursor.execute("PRAGMA foreign_keys").fetchone()[0]
                    )
                finally:
                    cursor.close()
                observations.append(("after", after))

        module._run_sqlite_rebuild = observed

    _install_0007_patch(monkeypatch, mutate)
    return observations


def _fail_copy_statement(statement: str) -> str:
    prefix, select_sql = statement.split(" SELECT ", 1)
    return (
        f"{prefix} SELECT {select_sql} "
        f"UNION ALL SELECT {select_sql}"
    )


def _install_copy_failure(monkeypatch, table: str) -> None:
    def mutate(module):
        original = module._sqlite_rebuild_statements

        def failing(*, hardened):
            statements = list(original(hardened=hardened))
            statement_index = 2 if table == INTENT_TABLE else 3
            statements[statement_index] = _fail_copy_statement(
                statements[statement_index]
            )
            return tuple(statements)

        module._sqlite_rebuild_statements = failing

    _install_0007_patch(monkeypatch, mutate)


def _install_index_failure(monkeypatch, table: str) -> None:
    def mutate(module):
        original = module._sqlite_rebuild_statements

        def failing(*, hardened):
            statements = list(original(hardened=hardened))
            if table == INTENT_TABLE:
                statement_index = 8
                statements[statement_index] = statements[
                    statement_index
                ].replace(
                    "ON agent_run_operation_intents"
                    "(run_id, idempotency_key)",
                    "ON agent_run_operation_intents(state)",
                )
            else:
                statement_index = 9
                statements[statement_index] = statements[
                    statement_index
                ].replace(
                    "ON agent_run_operation_intent_events"
                    "(operation_id, event_id)",
                    "ON agent_run_operation_intent_events(operation_id)",
                )
            return tuple(statements)

        module._sqlite_rebuild_statements = failing

    _install_0007_patch(monkeypatch, mutate)


def _install_row_count_validation_failure(monkeypatch) -> None:
    def mutate(module):
        original = module._sqlite_row_counts
        calls = {"count": 0}

        def failing(cursor):
            result = original(cursor)
            calls["count"] += 1
            if calls["count"] == 2:
                return (result[0] + 1, result[1])
            return result

        module._sqlite_row_counts = failing

    _install_0007_patch(monkeypatch, mutate)


def _install_foreign_key_validation_failure(monkeypatch) -> None:
    def mutate(module):
        original_statements = module._sqlite_rebuild_statements
        original_counts = module._sqlite_row_counts
        first_counts: dict[str, tuple[int, int]] = {}

        def failing_statements(*, hardened):
            statements = list(original_statements(hardened=hardened))
            audit_columns = ", ".join(module._AUDIT_COLUMNS)
            orphan_insert = (
                f"INSERT INTO {module._TEMP_AUDIT_TABLE} "
                f"({audit_columns}) VALUES ("
                "'op-orphan-integrity', 999, NULL, "
                "'agent_operation.intent.created', NULL, "
                "'recorded_not_dispatched', 'intent_created', "
                "'worker', NULL, 'inject-worker', 1, 0, 1, NULL, '{}', 1)"
            )
            statements.insert(4, orphan_insert)
            return tuple(statements)

        def masked_counts(cursor):
            result = original_counts(cursor)
            if "before" not in first_counts:
                first_counts["before"] = result
            return first_counts["before"]

        module._sqlite_rebuild_statements = failing_statements
        module._sqlite_row_counts = masked_counts

    _install_0007_patch(monkeypatch, mutate)


# ---------------------------------------------------------------------------
# Legacy invalid data injection
# ---------------------------------------------------------------------------


def _inject_invalid_legacy_row(db_path: Path, kind: str) -> tuple[str, str, int]:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            if kind == "reconciliation_reason":
                _insert_intent(
                    connection,
                    operation_id=BAD_OPERATION_ID,
                    idempotency_key="invalid-key-reason",
                    request_fingerprint="d" * 64,
                    reconciliation_reason=INVALID_REASON_SENTINEL,
                )
                rows = connection.execute(
                    f"""
                    SELECT operation_id FROM {INTENT_TABLE}
                    ORDER BY operation_id
                    """
                ).fetchall()
                ordinal = [
                    row[0] for row in rows
                ].index(BAD_OPERATION_ID) + 1
                return (INTENT_TABLE, "reconciliation_reason", ordinal)

            if kind == "request_fingerprint":
                _insert_intent(
                    connection,
                    operation_id=BAD_OPERATION_ID,
                    idempotency_key="invalid-key-fingerprint",
                    request_fingerprint=INVALID_FINGERPRINT_SENTINEL,
                )
                rows = connection.execute(
                    f"""
                    SELECT operation_id FROM {INTENT_TABLE}
                    ORDER BY operation_id
                    """
                ).fetchall()
                ordinal = [
                    row[0] for row in rows
                ].index(BAD_OPERATION_ID) + 1
                return (INTENT_TABLE, "request_fingerprint", ordinal)

            if kind == "audit_reason":
                _insert_intent(
                    connection,
                    operation_id=BAD_AUDIT_OPERATION_ID,
                    idempotency_key="invalid-key-audit-reason",
                    request_fingerprint="e" * 64,
                )
                _insert_audit(
                    connection,
                    operation_id=BAD_AUDIT_OPERATION_ID,
                    event_seq=1,
                    event_id=None,
                    reason=INVALID_AUDIT_REASON_SENTINEL,
                )
                rows = connection.execute(
                    f"""
                    SELECT operation_id, event_seq FROM {AUDIT_TABLE}
                    ORDER BY operation_id, event_seq
                    """
                ).fetchall()
                ordinal = [
                    (row[0], row[1]) for row in rows
                ].index((BAD_AUDIT_OPERATION_ID, 1)) + 1
                return (AUDIT_TABLE, "reason", ordinal)

            raise AssertionError(f"unknown invalid legacy kind {kind!r}")
    finally:
        connection.close()


def _inject_foreign_key_violation(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        with connection:
            _insert_audit(
                connection,
                operation_id="op-missing-parent-sentinel",
                event_seq=1,
                event_id=None,
                reason="intent_created",
                actor_kind="worker",
                actor_id=None,
                worker_id="orphan-worker",
                fencing_token=1,
                lifecycle_version=0,
                version=1,
                metadata='{"note":"SYNTHETIC_AUDIT_SECRET_SENTINEL"}',
                created_at=1000,
            )
    finally:
        connection.close()


def _inject_multiple_foreign_key_violations(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        with connection:
            _insert_intent(
                connection,
                operation_id="op-probe-missing-run",
                idempotency_key="probe-missing-run",
                run_id=999_999,
                request_fingerprint="d" * 64,
            )
            _insert_audit(
                connection,
                operation_id="op-aaa-missing-parent",
                event_seq=1,
                event_id=None,
                reason="intent_created",
                metadata='{"note":"SYNTHETIC_AUDIT_SECRET_SENTINEL"}',
            )
            _insert_audit(
                connection,
                operation_id="op-zzz-missing-parent",
                event_seq=1,
                event_id=None,
                reason="intent_created",
                metadata=(
                    '{"note":"SYNTHETIC_EXTERNAL_OPERATION_SECRET_SENTINEL"}'
                ),
            )
    finally:
        connection.close()


def _create_probe_composite_foreign_key(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        with connection:
            connection.execute(
                """
                CREATE TABLE probe_composite_parent (
                    part_a INTEGER NOT NULL,
                    part_b TEXT NOT NULL,
                    label TEXT,
                    PRIMARY KEY (part_a, part_b)
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE probe_composite_child (
                    code TEXT PRIMARY KEY,
                    parent_a INTEGER,
                    parent_b TEXT,
                    note TEXT,
                    FOREIGN KEY (parent_a, parent_b)
                        REFERENCES probe_composite_parent(part_a, part_b)
                )
                """
            )
            connection.execute(
                """
                INSERT INTO probe_composite_parent (part_a, part_b, label)
                VALUES (1, 'alpha', 'PROBE_PARENT_SECRET_VALUE')
                """
            )
            # Hidden rowids are 1, 2, 3; primary-key order is a, m, z.
            connection.execute(
                """
                INSERT INTO probe_composite_child
                    (code, parent_a, parent_b, note)
                VALUES
                    ('z-valid', 1, 'alpha', 'PROBE_VALID_CHILD_SECRET'),
                    ('a-invalid', 999,
                     'PROBE_PARENT_SECRET_VALUE',
                     'PROBE_CHILD_SECRET_ONE'),
                    ('m-invalid', 888,
                     'PROBE_PARENT_SECRET_TWO',
                     'PROBE_CHILD_SECRET_TWO')
                """
            )
    finally:
        connection.close()


def _create_probe_unresolvable_foreign_key_metadata(
    db_path: Path,
) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = OFF")
        with connection:
            connection.execute(
                """
                CREATE TABLE probe_parent_simple (
                    id INTEGER PRIMARY KEY,
                    label TEXT
                )
                """
            )
            connection.execute(
                """
                CREATE TABLE probe_no_pk_child (
                    parent_id INTEGER REFERENCES probe_parent_simple(id),
                    note TEXT
                )
                """
            )
            connection.execute(
                """
                INSERT INTO probe_no_pk_child (parent_id, note)
                VALUES (424242, 'PROBE_NO_PK_SECRET_VALUE')
                """
            )
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Upgrade and data preservation
# ---------------------------------------------------------------------------


def test_upgrade_0006_to_0007_preserves_realistic_rows_and_indexes(
    tmp_path,
):
    db_path = tmp_path / "upgrade-preserves.db"
    _seed_legacy_database(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    before_signatures = {
        table: _table_signature(db_path, table)
        for table in _table_names(db_path)
        if table not in (INTENT_TABLE, AUDIT_TABLE)
    }

    _upgrade(db_path, "head")

    assert _current_revision(db_path) == HARDENING_REVISION
    assert _snapshot_rows(db_path) == before_rows

    for table, signature in before_signatures.items():
        assert _table_signature(db_path, table) == signature, (
            f"Unrelated table {table} was modified by migration 0007"
        )
    assert _table_names(db_path) == sorted(SNAPSHOT_ORDERS)

    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

        # Existing lifecycle and Agent Run associations remain joinable.
        joined = connection.execute(
            f"""
            SELECT intents.operation_id, lifecycle.run_id,
                   lifecycle.worker_id, lifecycle.state,
                   runs.id, runs.idempotency_key
            FROM {INTENT_TABLE} AS intents
            JOIN agent_run_lifecycle AS lifecycle
              ON lifecycle.run_id = intents.run_id
            JOIN agent_runs AS runs
              ON runs.id = lifecycle.run_id
            ORDER BY intents.operation_id
            """
        ).fetchall()
        assert len(joined) == 4
        assert joined[0] == (
            "op-legacy-1",
            1,
            "worker-alpha",
            "running",
            1,
            "run-key-one",
        )
        assert joined[3] == (
            "op-legacy-4",
            2,
            "worker-beta",
            "failed",
            2,
            "run-key-two",
        )

        # Existing unique and partial unique indexes remain present.
        intent_indexes = _indexes(db_path, INTENT_TABLE)
        audit_indexes = _indexes(db_path, AUDIT_TABLE)
        assert intent_indexes["ux_agent_run_operation_intents_idempotency"] == (
            1,
            "c",
            0,
            ("run_id", "idempotency_key"),
        )
        assert audit_indexes[
            "ux_agent_run_operation_intent_events_event_id"
        ] == (1, "c", 1, ("operation_id", "event_id"))

        # Unique idempotency behavior is unchanged across runs and operations.
        with connection:
            _insert_intent(
                connection,
                operation_id="op-reused-key-other-run",
                run_id=2,
                idempotency_key="legacy-key-1",
                request_fingerprint="f" * 64,
            )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="op-duplicate-idempotency",
                    run_id=1,
                    idempotency_key="legacy-key-1",
                    request_fingerprint="f" * 64,
                )

        # Partial unique event_id behavior still allows multiple NULLs.
        with connection:
            _insert_audit(
                connection,
                operation_id="op-legacy-2",
                event_seq=2,
                event_id=None,
                event="agent_operation.dispatch.started",
                from_state="recorded_not_dispatched",
                to_state="side_effect_may_have_started",
                reason="dispatch_started",
                created_at=1025,
            )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(
                    connection,
                    operation_id="op-legacy-1",
                    event_seq=90,
                    event_id="legacy-event-transition-1",
                )

        # Foreign keys remain enforced after the rebuild.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="op-bad-run-fk",
                    idempotency_key="bad-run-fk",
                    run_id=999_999,
                    request_fingerprint="f" * 64,
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(connection, operation_id="missing-parent")
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(
                    connection,
                    operation_id="op-legacy-1",
                    event_seq=91,
                    event_id="bad-actor",
                    actor_id=999_999,
                )

        # Existing non-hardening checks remain enforced.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="op-bad-state",
                    idempotency_key="bad-state",
                    state="unexpected_state",
                    request_fingerprint="f" * 64,
                )
    finally:
        connection.close()

    assert before_schema != _snapshot_schema(db_path)
    _check_sqlite_check_semantics(db_path, INTENT_TABLE)
    _check_sqlite_check_semantics(db_path, AUDIT_TABLE)
    _assert_cycle_invariants(
        db_path, expected_revision=HARDENING_REVISION
    )


def test_post_upgrade_accepts_all_reason_codes_nulls_and_rejects_invalid_values(
    tmp_path,
):
    db_path = tmp_path / "post-upgrade-contract.db"
    _seed_legacy_database(db_path)
    _upgrade(db_path, "head")

    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            for index, code in enumerate(REASON_CODES, start=1):
                _insert_intent(
                    connection,
                    operation_id=f"op-code-{index:02d}",
                    idempotency_key=f"key-code-{index:02d}",
                    request_fingerprint=f"{index:064x}",
                    reconciliation_reason=code,
                )
                _insert_audit(
                    connection,
                    operation_id=f"op-code-{index:02d}",
                    event_seq=1,
                    event_id=f"event-code-{index:02d}",
                    reason=code,
                )

        # NULL remains explicitly valid on both hardened reason columns.
        with connection:
            _insert_intent(
                connection,
                operation_id="op-null-reason",
                idempotency_key="key-null-reason",
                request_fingerprint="f" * 64,
                reconciliation_reason=None,
            )
            _insert_audit(
                connection,
                operation_id="op-null-reason",
                event_seq=1,
                event_id=None,
                reason=None,
            )

        invalid_reasons = (
            INVALID_REASON_SENTINEL,
            "INTENT_CREATED",
            "intent_created ",
            " intent_created",
            "response_lost_v2",
        )
        for index, reason in enumerate(invalid_reasons):
            with pytest.raises(sqlite3.IntegrityError):
                with connection:
                    _insert_intent(
                        connection,
                        operation_id=f"op-bad-reason-{index}",
                        idempotency_key=f"key-bad-reason-{index}",
                        request_fingerprint="f" * 64,
                        reconciliation_reason=reason,
                    )
            with pytest.raises(sqlite3.IntegrityError):
                with connection:
                    _insert_audit(
                        connection,
                        operation_id="op-legacy-1",
                        event_seq=200 + index,
                        event_id=f"bad-reason-{index}",
                        reason=reason,
                    )

        invalid_fingerprints = (
            INVALID_FINGERPRINT_SENTINEL,
            "A" * 64,
            "a" * 63 + "F",
            "z" * 64,
            " " * 63 + "a",
            "a" * 63 + "\n",
            "\u00e9" * 64,
            "a" * 63,
            "a" * 65,
        )
        for index, fingerprint in enumerate(invalid_fingerprints):
            with pytest.raises(sqlite3.IntegrityError):
                with connection:
                    _insert_intent(
                        connection,
                        operation_id=f"op-bad-fp-{index}",
                        idempotency_key=f"key-bad-fp-{index}",
                        request_fingerprint=fingerprint,
                    )

        # Updates also enforce the hardened checks without mutating rows.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                connection.execute(
                    f"""
                    UPDATE {INTENT_TABLE}
                    SET reconciliation_reason = ?
                    WHERE operation_id = 'op-legacy-1'
                    """,
                    (INVALID_REASON_SENTINEL,),
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                connection.execute(
                    f"""
                    UPDATE {INTENT_TABLE}
                    SET request_fingerprint = ?
                    WHERE operation_id = 'op-legacy-1'
                    """,
                    ("A" * 64,),
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                connection.execute(
                    f"""
                    UPDATE {AUDIT_TABLE}
                    SET reason = ?
                    WHERE operation_id = 'op-legacy-1' AND event_seq = 1
                    """,
                    (INVALID_AUDIT_REASON_SENTINEL,),
                )
    finally:
        connection.close()

    _assert_cycle_invariants(
        db_path, expected_revision=HARDENING_REVISION
    )


# ---------------------------------------------------------------------------
# Invalid legacy data must abort before DDL
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param("reconciliation_reason", id="reconciliation-reason"),
        pytest.param("request_fingerprint", id="request-fingerprint"),
        pytest.param("audit_reason", id="audit-reason"),
    ],
)
def test_invalid_legacy_row_fails_before_ddl_without_losing_schema_or_data(
    tmp_path,
    monkeypatch,
    kind,
):
    db_path = tmp_path / f"invalid-legacy-{kind}.db"
    _seed_legacy_database(db_path)
    expected_table, expected_column, expected_ordinal = (
        _inject_invalid_legacy_row(db_path, kind)
    )

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    build_calls = _record_rebuild_statements(monkeypatch)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    folded = message.casefold()
    assert expected_table.casefold() in folded
    assert expected_column.casefold() in folded
    assert f"row {expected_ordinal}" in folded
    _assert_no_sensitive_values(message)
    assert build_calls == [], (
        "Pre-flight failure must abort before any rebuild DDL statement"
    )

    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    assert _indexes(db_path, INTENT_TABLE)[
        "ux_agent_run_operation_intents_idempotency"
    ] == (1, "c", 0, ("run_id", "idempotency_key"))
    assert _indexes(db_path, AUDIT_TABLE)[
        "ux_agent_run_operation_intent_events_event_id"
    ] == (1, "c", 1, ("operation_id", "event_id"))
    assert "NOT GLOB" not in _table_sql(db_path, INTENT_TABLE)
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )


def test_preexisting_foreign_key_violation_fails_before_ddl(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "invalid-legacy-fk.db"
    _seed_legacy_database(db_path)
    _inject_foreign_key_violation(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    build_calls = _record_rebuild_statements(monkeypatch)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    folded = message.casefold()
    assert "foreign-key" in folded or "foreign key" in folded
    _assert_no_sensitive_values(message)
    assert build_calls == []
    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    assert "NOT GLOB" not in _table_sql(db_path, INTENT_TABLE)
    _assert_cycle_invariants(
        db_path,
        expected_revision=LEGACY_REVISION,
        allow_invalid_foreign_keys=True,
    )


def test_preexisting_foreign_key_violation_error_identifies_table_column_and_row_ordinal(
    tmp_path,
):
    """ADR 0011 section 4.2 requires sanitized violation identifiers."""

    db_path = tmp_path / "invalid-legacy-fk-diagnostic.db"
    _seed_legacy_database(db_path)
    _inject_foreign_key_violation(db_path)

    connection = sqlite3.connect(str(db_path))
    try:
        rows = connection.execute(
            f"""
            SELECT operation_id, event_seq FROM {AUDIT_TABLE}
            ORDER BY operation_id, event_seq
            """
        ).fetchall()
    finally:
        connection.close()
    expected_ordinal = [
        (row[0], row[1]) for row in rows
    ].index(("op-missing-parent-sentinel", 1)) + 1

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    folded = message.casefold()
    assert AUDIT_TABLE.casefold() in folded
    assert "operation_id" in folded
    assert f"{AUDIT_TABLE}.operation_id row {expected_ordinal}" in folded
    _assert_no_sensitive_values(message)
    assert _current_revision(db_path) == LEGACY_REVISION


def test_multiple_foreign_key_violations_report_deterministically_without_values(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "multiple-fk-violations.db"
    _seed_legacy_database(db_path)
    _inject_multiple_foreign_key_violations(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    build_calls = _record_rebuild_statements(monkeypatch)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    expected_diagnostics = "; ".join(
        (
            f"{AUDIT_TABLE}.operation_id row 1",
            f"{AUDIT_TABLE}.operation_id row 8",
            f"{INTENT_TABLE}.run_id row 5",
        )
    )
    assert f"violations: {expected_diagnostics}" in message
    assert message.count("row ") == 3
    for forbidden in (
        "op-aaa-missing-parent",
        "op-zzz-missing-parent",
        "op-probe-missing-run",
        "999999",
        "SYNTHETIC_AUDIT_SECRET_SENTINEL",
        "SYNTHETIC_EXTERNAL_OPERATION_SECRET_SENTINEL",
    ):
        assert forbidden not in message
    _assert_no_sensitive_values(message)
    assert build_calls == []
    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    _assert_cycle_invariants(
        db_path,
        expected_revision=LEGACY_REVISION,
        allow_invalid_foreign_keys=True,
    )


def test_composite_foreign_key_violations_use_ordered_columns_and_primary_key_ordinal(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "composite-fk-diagnostic.db"
    _upgrade(db_path, LEGACY_REVISION)
    _create_probe_composite_foreign_key(db_path)

    connection = sqlite3.connect(str(db_path))
    try:
        before_parent_rows = connection.execute(
            "SELECT * FROM probe_composite_parent ORDER BY part_a, part_b"
        ).fetchall()
        before_child_rows = connection.execute(
            "SELECT * FROM probe_composite_child ORDER BY code"
        ).fetchall()
    finally:
        connection.close()
    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    build_calls = _record_rebuild_statements(monkeypatch)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    expected_diagnostics = "; ".join(
        (
            "probe_composite_child.(parent_a, parent_b) row 1",
            "probe_composite_child.(parent_a, parent_b) row 2",
        )
    )
    assert f"violations: {expected_diagnostics}" in message
    assert "row 3" not in message
    assert "rowid" not in message.casefold()
    for forbidden in (
        "PROBE_PARENT_SECRET_VALUE",
        "PROBE_PARENT_SECRET_TWO",
        "PROBE_CHILD_SECRET_ONE",
        "PROBE_CHILD_SECRET_TWO",
        "PROBE_VALID_CHILD_SECRET",
        "999",
        "888",
    ):
        assert forbidden not in message
    _assert_no_sensitive_values(message)
    assert build_calls == []
    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema

    connection = sqlite3.connect(str(db_path))
    try:
        assert connection.execute(
            "SELECT * FROM probe_composite_parent ORDER BY part_a, part_b"
        ).fetchall() == before_parent_rows
        assert connection.execute(
            "SELECT * FROM probe_composite_child ORDER BY code"
        ).fetchall() == before_child_rows
    finally:
        connection.close()
    _assert_cycle_invariants(
        db_path,
        expected_revision=LEGACY_REVISION,
        allow_invalid_foreign_keys=True,
    )


def test_unresolvable_foreign_key_metadata_fails_closed_generic(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "unresolvable-fk-metadata.db"
    _upgrade(db_path, LEGACY_REVISION)
    _create_probe_unresolvable_foreign_key_metadata(db_path)

    connection = sqlite3.connect(str(db_path))
    try:
        before_probe_rows = connection.execute(
            "SELECT * FROM probe_no_pk_child ORDER BY parent_id"
        ).fetchall()
    finally:
        connection.close()
    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    build_calls = _record_rebuild_statements(monkeypatch)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    assert message == (
        "Agent operation-intent schema hardening blocked; existing "
        "foreign-key violations were found; no rows were modified"
    )
    folded = message.casefold()
    assert "probe_no_pk_child" not in folded
    assert "parent_id" not in folded
    assert "row " not in folded
    assert "rowid" not in folded
    assert "PROBE_NO_PK_SECRET_VALUE" not in message
    assert "424242" not in message
    _assert_no_sensitive_values(message)
    assert build_calls == []
    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema

    connection = sqlite3.connect(str(db_path))
    try:
        assert connection.execute(
            "SELECT * FROM probe_no_pk_child ORDER BY parent_id"
        ).fetchall() == before_probe_rows
    finally:
        connection.close()
    _assert_cycle_invariants(
        db_path,
        expected_revision=LEGACY_REVISION,
        allow_invalid_foreign_keys=True,
    )


def test_unexpected_foreign_key_metadata_error_is_sanitized_and_rolled_back(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "fk-metadata-exception.db"
    _seed_legacy_database(db_path)
    _inject_foreign_key_violation(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    build_calls = _record_rebuild_statements(monkeypatch)

    def mutate(module):
        def failing(*_args, **_kwargs):
            raise RuntimeError(
                "PROBE_METADATA_SECRET_VALUE 424242"
            )

        module._sqlite_primary_key_columns = failing

    _install_0007_patch(monkeypatch, mutate)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    assert message == (
        "Agent operation-intent schema hardening blocked; existing "
        "foreign-key violations were found; no rows were modified"
    )
    assert "PROBE_METADATA_SECRET_VALUE" not in message
    assert "424242" not in message
    _assert_no_sensitive_values(message)
    assert build_calls == []
    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    _assert_cycle_invariants(
        db_path,
        expected_revision=LEGACY_REVISION,
        allow_invalid_foreign_keys=True,
    )


# ---------------------------------------------------------------------------
# Deterministic fault injection and complete rollback
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "table",
    [
        pytest.param(INTENT_TABLE, id="intent-copy"),
        pytest.param(AUDIT_TABLE, id="audit-copy"),
    ],
)
def test_failure_during_row_copy_rolls_back_completely(
    tmp_path,
    monkeypatch,
    table,
):
    db_path = tmp_path / f"copy-failure-{table}.db"
    _seed_legacy_database(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    _install_copy_failure(monkeypatch, table)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")
    _assert_no_sensitive_values(str(excinfo.value))

    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    assert "NOT GLOB" not in _table_sql(db_path, INTENT_TABLE)
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )


@pytest.mark.parametrize(
    "table",
    [
        pytest.param(INTENT_TABLE, id="intent-idempotency-index"),
        pytest.param(AUDIT_TABLE, id="audit-partial-index"),
    ],
)
def test_failure_during_index_recreation_rolls_back_completely(
    tmp_path,
    monkeypatch,
    table,
):
    db_path = tmp_path / f"index-failure-{table}.db"
    _seed_legacy_database(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    _install_index_failure(monkeypatch, table)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")
    _assert_no_sensitive_values(str(excinfo.value))

    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    assert _indexes(db_path, INTENT_TABLE)[
        "ux_agent_run_operation_intents_idempotency"
    ] == (1, "c", 0, ("run_id", "idempotency_key"))
    assert _indexes(db_path, AUDIT_TABLE)[
        "ux_agent_run_operation_intent_events_event_id"
    ] == (1, "c", 1, ("operation_id", "event_id"))
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )


def test_row_count_validation_failure_rolls_back_completely(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "row-count-validation-failure.db"
    _seed_legacy_database(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    _install_row_count_validation_failure(monkeypatch)

    with pytest.raises(Exception, match="row-count verification") as excinfo:
        _upgrade(db_path, "head")
    _assert_no_sensitive_values(str(excinfo.value))

    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    assert "NOT GLOB" not in _table_sql(db_path, INTENT_TABLE)
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )


def test_foreign_key_validation_failure_rolls_back_completely(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "fk-validation-failure.db"
    _seed_legacy_database(db_path)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    _install_foreign_key_validation_failure(monkeypatch)

    with pytest.raises(
        Exception, match="foreign-key verification"
    ) as excinfo:
        _upgrade(db_path, "head")
    _assert_no_sensitive_values(str(excinfo.value))

    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    assert "NOT GLOB" not in _table_sql(db_path, INTENT_TABLE)
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )


def test_upgrade_restores_enabled_foreign_key_enforcement(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "fk-restored-success.db"
    _seed_legacy_database(db_path)
    observations = _install_fk_enforcement_hook(monkeypatch)

    _upgrade(db_path, "head")

    assert observations == [("before", 1), ("after", 1)]
    assert _current_revision(db_path) == HARDENING_REVISION
    _assert_cycle_invariants(
        db_path, expected_revision=HARDENING_REVISION
    )


def test_failed_upgrade_restores_enabled_foreign_key_enforcement(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "fk-restored-failure.db"
    _seed_legacy_database(db_path)
    observations: list[tuple[str, int]] = []

    def combine_faults(module):
        # Reuse the copy-failure hook on the same in-process module.
        original_run = module._run_sqlite_rebuild

        def observed(*, upgrading):
            raw = module.op.get_bind().connection.dbapi_connection
            cursor = raw.cursor()
            try:
                before = int(
                    cursor.execute("PRAGMA foreign_keys").fetchone()[0]
                )
            finally:
                cursor.close()
            observations.append(("before", before))
            try:
                return original_run(upgrading=upgrading)
            finally:
                cursor = raw.cursor()
                try:
                    after = int(
                        cursor.execute("PRAGMA foreign_keys").fetchone()[0]
                    )
                finally:
                    cursor.close()
                observations.append(("after", after))

        original_statements = module._sqlite_rebuild_statements

        def failing_statements(*, hardened):
            statements = list(
                original_statements(hardened=hardened)
            )
            statements[2] = _fail_copy_statement(statements[2])
            return tuple(statements)

        module._run_sqlite_rebuild = observed
        module._sqlite_rebuild_statements = failing_statements

    # Install the engine hook with a no-op module mutation, then install the
    # combined failure observation for 0007.
    original_create_engine = sqlalchemy.create_engine

    def create_engine_with_foreign_keys(*args, **kwargs):
        engine = original_create_engine(*args, **kwargs)

        @event.listens_for(engine, "connect")
        def enable_foreign_keys(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys = ON")
            finally:
                cursor.close()

        return engine

    monkeypatch.setattr(
        sqlalchemy,
        "create_engine",
        create_engine_with_foreign_keys,
    )
    _install_0007_patch(monkeypatch, combine_faults)

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)

    with pytest.raises(Exception):
        _upgrade(db_path, "head")

    assert observations == [("before", 1), ("after", 1)]
    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )


# ---------------------------------------------------------------------------
# Downgrade and re-upgrade
# ---------------------------------------------------------------------------


def test_downgrade_and_reupgrade_preserve_data_and_restore_schema(
    tmp_path,
):
    db_path = tmp_path / "downgrade-reupgrade.db"
    pristine = tmp_path / "pristine-0006.db"
    _upgrade(pristine, LEGACY_REVISION)

    _seed_legacy_database(db_path)
    _upgrade(db_path, "head")
    hardened_rows = _snapshot_rows(db_path)
    hardened_schema = _full_schema_signature(db_path)

    _downgrade(db_path, LEGACY_REVISION)

    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == hardened_rows
    assert _full_schema_signature(db_path) == _full_schema_signature(
        pristine
    )
    assert "NOT GLOB" not in _table_sql(db_path, INTENT_TABLE)
    assert "reason IS NULL OR reason IN (" not in _table_sql(
        db_path, AUDIT_TABLE
    )
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )

    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        # Foreign keys and unique/partial indexes remain functional after
        # downgrade.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="op-downgrade-bad-fk",
                    idempotency_key="downgrade-bad-fk",
                    run_id=999_999,
                    request_fingerprint="f" * 64,
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="op-downgrade-dup-key",
                    run_id=1,
                    idempotency_key="legacy-key-1",
                    request_fingerprint="f" * 64,
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(
                    connection,
                    operation_id="op-legacy-1",
                    event_seq=99,
                    event_id="legacy-event-transition-1",
                )

        # The 0006 schema is permissive again, so a new valid 0006 row can be
        # introduced and must survive re-upgrade.
        with connection:
            _insert_intent(
                connection,
                operation_id="op-added-in-0006",
                run_id=2,
                idempotency_key="added-in-0006",
                request_fingerprint="f" * 64,
                reconciliation_reason="human_review_confirmed",
            )
        rows_before_reupgrade = _snapshot_rows(db_path)
    finally:
        connection.close()

    _upgrade(db_path, "head")

    assert _current_revision(db_path) == HARDENING_REVISION
    assert _snapshot_rows(db_path) == rows_before_reupgrade
    assert _full_schema_signature(db_path) == hardened_schema
    _assert_cycle_invariants(
        db_path, expected_revision=HARDENING_REVISION
    )


@pytest.mark.parametrize(
    "kind",
    [
        pytest.param("reconciliation_reason", id="reconciliation-reason"),
        pytest.param("request_fingerprint", id="request-fingerprint"),
        pytest.param("audit_reason", id="audit-reason"),
    ],
)
def test_invalid_data_added_after_downgrade_fails_safe_on_reupgrade(
    tmp_path,
    monkeypatch,
    kind,
):
    db_path = tmp_path / f"reupgrade-invalid-{kind}.db"
    _seed_legacy_database(db_path)
    _upgrade(db_path, "head")
    _downgrade(db_path, LEGACY_REVISION)

    expected_table, expected_column, expected_ordinal = (
        _inject_invalid_legacy_row(db_path, kind)
    )

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)
    build_calls = _record_rebuild_statements(monkeypatch)

    with pytest.raises(Exception) as excinfo:
        _upgrade(db_path, "head")

    message = str(excinfo.value)
    folded = message.casefold()
    assert expected_table.casefold() in folded
    assert expected_column.casefold() in folded
    assert f"row {expected_ordinal}" in folded
    _assert_no_sensitive_values(message)
    assert build_calls == []
    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows
    assert _snapshot_schema(db_path) == before_schema
    assert "NOT GLOB" not in _table_sql(db_path, INTENT_TABLE)
    _assert_cycle_invariants(
        db_path, expected_revision=LEGACY_REVISION
    )


# ---------------------------------------------------------------------------
# Schema parity and PostgreSQL offline SQL
# ---------------------------------------------------------------------------


def test_bootstrap_schema_matches_alembic_head_0007(
    tmp_path,
    monkeypatch,
):
    bootstrap = tmp_path / "bootstrap.db"
    migrated = tmp_path / "migrated.db"

    monkeypatch.setattr(database, "DB_PATH", bootstrap)
    database.initialize_database()
    _upgrade(migrated, "head")

    assert _current_revision(migrated) == HARDENING_REVISION
    assert _full_schema_signature(bootstrap) == _full_schema_signature(
        migrated
    )
    _assert_cycle_invariants(
        bootstrap, expected_revision=None
    )
    _assert_cycle_invariants(
        migrated, expected_revision=HARDENING_REVISION
    )
    _check_sqlite_check_semantics(bootstrap, INTENT_TABLE)
    _check_sqlite_check_semantics(migrated, INTENT_TABLE)
    _check_sqlite_check_semantics(bootstrap, AUDIT_TABLE)
    _check_sqlite_check_semantics(migrated, AUDIT_TABLE)


def test_postgresql_offline_upgrade_contains_exact_additive_constraints():
    config = _offline_postgres_config()
    command.upgrade(
        config,
        f"{LEGACY_REVISION}:{HARDENING_REVISION}",
        sql=True,
    )
    sql = config.output_buffer.getvalue()
    normalized = re.sub(r"\s+", " ", sql)
    folded = normalized.casefold()

    added = re.findall(
        r"ALTER TABLE (\w+) ADD CONSTRAINT (\w+) CHECK [^;]*? NOT VALID",
        normalized,
        flags=re.IGNORECASE,
    )
    assert len(added) == 3
    assert {name for _, name in added} == set(
        HARDENING_CONSTRAINTS
    )
    assert {
        (table, name) for table, name in added
    } == {
        (INTENT_TABLE, HARDENING_CONSTRAINTS[0]),
        (INTENT_TABLE, HARDENING_CONSTRAINTS[1]),
        (AUDIT_TABLE, HARDENING_CONSTRAINTS[2]),
    }

    validated = re.findall(
        r"ALTER TABLE (\w+) VALIDATE CONSTRAINT (\w+)",
        normalized,
        flags=re.IGNORECASE,
    )
    assert len(validated) == 3
    assert {name for _, name in validated} == set(
        HARDENING_CONSTRAINTS
    )

    assert normalized.count("DO $$") == 3
    assert (
        "request_fingerprint ~ '^[0-9a-f]{64}$'" in normalized
    )
    for code in REASON_CODES:
        assert f"'{code}'" in normalized

    assert "glob" not in folded
    assert "pragma" not in folded
    assert "rowid" not in folded
    assert "begin immediate" not in folded
    assert "__c7_rebuild" not in folded
    assert "create table" not in folded
    assert "drop table" not in folded
    assert "insert into" not in folded
    assert "delete from" not in folded
    assert not re.search(
        r"\bupdate\b(?!\s+alembic_version\b)",
        folded,
    )
    assert (
        "UPDATE alembic_version SET version_num="
        "'0007_agent_operation_intent_hardening'"
    ) in sql


def test_postgresql_offline_downgrade_drops_only_the_three_constraints():
    config = _offline_postgres_config()
    command.downgrade(
        config,
        f"{HARDENING_REVISION}:{LEGACY_REVISION}",
        sql=True,
    )
    sql = config.output_buffer.getvalue()
    normalized = re.sub(r"\s+", " ", sql)
    folded = normalized.casefold()

    dropped = re.findall(
        r"ALTER TABLE (\w+) DROP CONSTRAINT (\w+)",
        normalized,
        flags=re.IGNORECASE,
    )
    assert len(dropped) == 3
    assert {
        (table, name) for table, name in dropped
    } == {
        (AUDIT_TABLE, HARDENING_CONSTRAINTS[2]),
        (INTENT_TABLE, HARDENING_CONSTRAINTS[1]),
        (INTENT_TABLE, HARDENING_CONSTRAINTS[0]),
    }

    assert "add constraint" not in folded
    assert "validate constraint" not in folded
    assert "create table" not in folded
    assert "drop table" not in folded
    assert "insert into" not in folded
    assert "delete from" not in folded
    assert not re.search(
        r"\bupdate\b(?!\s+alembic_version\b)",
        folded,
    )
    assert "glob" not in folded
    assert "pragma" not in folded
    assert "rowid" not in folded
    assert "begin immediate" not in folded
    assert (
        "UPDATE alembic_version SET version_num="
        "'0006_agent_operation_intent'"
    ) in sql
