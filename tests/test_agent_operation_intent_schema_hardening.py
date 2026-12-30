"""C7a failing-first tests for operation-intent database schema hardening.

Design record: ``docs/adr/0011-agent-operation-intent-schema-hardening.md``.

These tests cover the three deferred database CHECK gaps from C6c-1:

1. free-text ``agent_run_operation_intents.reconciliation_reason``;
2. non-canonical ``agent_run_operation_intents.request_fingerprint``;
3. free-text ``agent_run_operation_intent_events.reason``.

Only the autouse isolated temporary SQLite database, disposable SQLite files,
and offline Alembic/PostgreSQL SQL rendering are used. No real ``cards.db``,
PostgreSQL connection, subprocess, network, Docker, Git command, or Agent/LLM
execution is touched. Existing strict xfails are intentionally not modified.
"""

from __future__ import annotations

import io
import re
import sqlite3
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory

import database
from app.agent_runs import operation_intent as intents


ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"
MIGRATIONS = ROOT / "migrations"

INTENT_TABLE = intents.INTENT_TABLE
AUDIT_TABLE = intents.AUDIT_TABLE
LEGACY_REVISION = "0006_agent_operation_intent"
HARDENING_REVISION = "0007_agent_operation_intent_hardening"

EXPECTED_REASON_CODES = frozenset(
    {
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
    }
)

HARDENING_CONSTRAINTS = (
    "ck_agent_run_operation_intents_fingerprint_sha256",
    "ck_agent_run_operation_intents_reconciliation_reason",
    "ck_agent_run_operation_intent_events_reason",
)

INVALID_REASON = "operator free text not a closed reason HARDENING_SENTINEL"
INVALID_FINGERPRINT = "Z" * 64
INVALID_FREE_TEXT_REASONS = (
    pytest.param(INVALID_REASON, id="free-text"),
    pytest.param("INTENT_CREATED", id="uppercase-code"),
    pytest.param("intent_created ", id="trailing-space"),
    pytest.param(" intent_created", id="leading-space"),
    pytest.param("response_lost_v2", id="unknown-code"),
)

INVALID_FINGERPRINTS = (
    pytest.param("A" * 64, id="uppercase-hex"),
    pytest.param("a" * 63 + "F", id="mixed-case-hex"),
    pytest.param("z" * 64, id="non-hex-64"),
    pytest.param("g" + "a" * 63, id="leading-non-hex"),
    pytest.param(" " * 63 + "a", id="space-padded-64"),
    pytest.param("a" * 63 + "\n", id="newline-padded-64"),
    pytest.param("\u00e9" * 64, id="non-ascii-64"),
    pytest.param(" " + "a" * 64, id="leading-whitespace-65"),
    pytest.param("a" * 64 + " ", id="trailing-whitespace-65"),
    pytest.param("a" * 63, id="length-63"),
    pytest.param("a" * 65, id="length-65"),
)

VALID_FINGERPRINTS = (
    pytest.param("0" * 64, id="all-zero"),
    pytest.param("a" * 64, id="all-a"),
    pytest.param("0123456789abcdef" * 4, id="full-hex-alphabet"),
)

REASON_VALUES = [
    pytest.param(code, id=code) for code in sorted(EXPECTED_REASON_CODES)
] + [pytest.param(None, id="NULL")]

SNAPSHOT_ORDERS = {
    "users": "id",
    "cards": "id",
    "agent_runs": "id",
    "agent_run_lifecycle": "run_id",
    INTENT_TABLE: "operation_id",
    AUDIT_TABLE: "operation_id, event_seq",
}


# ---------------------------------------------------------------------------
# Synthetic row helpers (disposable SQLite only)
# ---------------------------------------------------------------------------


def _insert_base_rows(connection):
    connection.execute(
        """
        INSERT INTO users (id, username, password_hash, role, created_at)
        VALUES (1, 'hardening-user', 'synthetic-test-hash', 'admin',
                '2026-01-01T00:00:00+00:00')
        """
    )
    connection.execute(
        """
        INSERT INTO cards (id, title, description, status)
        VALUES (1, 'Synthetic hardening card', 'Synthetic description', 'spec')
        """
    )
    connection.execute(
        """
        INSERT INTO agent_runs (
            id, card_id, agent_id, requested_by, idempotency_key,
            claim_state, fencing_token, lease_expires_at, heartbeat_at,
            created_at, updated_at
        )
        VALUES (
            1, 1, 1, 1, 'hardening-run-key-1',
            'expired', 1, 5000, 1000, 1000, 1000
        )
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
        VALUES (
            1, 1, 1, 'legacy-worker', 1, 'claimed',
            0, NULL, NULL, 0, NULL, NULL, 1000, 1000
        )
        """
    )


def _insert_intent(connection, **overrides):
    values = {
        "operation_id": "op-legacy-1",
        "run_id": 1,
        "operation_type": "prepare_isolation",
        "idempotency_key": "legacy-key-1",
        "fingerprint_version": "sha256-v1",
        "request_fingerprint": "a" * 64,
        "worker_id": "legacy-worker",
        "fencing_token": 1,
        "lifecycle_version": 0,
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


def _insert_audit(connection, **overrides):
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
        "worker_id": "legacy-worker",
        "fencing_token": 1,
        "lifecycle_version": 0,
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


def _bootstrap_connection():
    connection = database.get_connection()
    with connection:
        _insert_base_rows(connection)
    return connection


def _seed_valid_operation_rows(connection):
    _insert_base_rows(connection)
    _insert_intent(
        connection,
        operation_id="op-legacy-1",
        idempotency_key="legacy-key-1",
        state="requires_reconciliation",
        version=2,
        dispatch_started_at=1010,
        reconciliation_reason="response_lost",
        created_at=1010,
        updated_at=1020,
    )
    _insert_intent(
        connection,
        operation_id="op-legacy-2",
        idempotency_key="legacy-key-2",
        state="recorded_not_dispatched",
        version=1,
        reconciliation_reason=None,
        created_at=1020,
        updated_at=1020,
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
        worker_id="legacy-worker",
        fencing_token=1,
        lifecycle_version=0,
        version=1,
        created_at=1010,
    )
    _insert_audit(
        connection,
        operation_id="op-legacy-1",
        event_seq=2,
        event_id="legacy-transition-1",
        event="agent_operation.reconciliation.required",
        from_state="side_effect_may_have_started",
        to_state="requires_reconciliation",
        reason="reconciliation_required",
        actor_kind="recovery",
        actor_id=None,
        worker_id=None,
        fencing_token=1,
        lifecycle_version=0,
        version=2,
        created_at=1020,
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
        worker_id="legacy-worker",
        fencing_token=1,
        lifecycle_version=0,
        version=1,
        created_at=1020,
    )


# ---------------------------------------------------------------------------
# Alembic/temp-schema helpers
# ---------------------------------------------------------------------------


def _alembic_config(db_path: Path) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return config


def _upgrade(db_path: Path, revision: str = "head") -> None:
    command.upgrade(_alembic_config(db_path), revision)


def _downgrade(db_path: Path, revision: str) -> None:
    command.downgrade(_alembic_config(db_path), revision)


def _alembic_head() -> str | None:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    return ScriptDirectory.from_config(config).get_current_head()


def _assert_hardening_head():
    head = _alembic_head()
    assert head == HARDENING_REVISION, (
        "C7b operation-intent schema hardening migration is not implemented: "
        f"expected Alembic head {HARDENING_REVISION!r}, got {head!r}"
    )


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


def _migration_source(revision: str):
    for path in sorted((MIGRATIONS / "versions").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if f'revision: str = "{revision}"' in text:
            return path, text
    return None, None


def _snapshot_rows(db_path: Path):
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        snapshot = {}
        for table, order in SNAPSHOT_ORDERS.items():
            rows = connection.execute(
                f"SELECT * FROM {table} ORDER BY {order}"
            ).fetchall()
            snapshot[table] = [tuple(row) for row in rows]
        return snapshot
    finally:
        connection.close()


def _snapshot_schema(db_path: Path):
    connection = sqlite3.connect(str(db_path))
    try:
        rows = connection.execute(
            """
            SELECT type, name, tbl_name, sql
            FROM sqlite_master
            WHERE name NOT LIKE 'sqlite_%' AND name != 'alembic_version'
            ORDER BY type, name
            """
        ).fetchall()
        return [tuple(row) for row in rows]
    finally:
        connection.close()


def _sqlite_schema_signature(db_path: Path, table: str):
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
            name = row[1]
            columns_for_index = tuple(
                info[2]
                for info in connection.execute(
                    f'PRAGMA index_info("{name}")'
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
            "columns": sorted(columns),
            "foreign_keys": foreign_keys,
            "indexes": sorted(indexes),
            "checks": checks,
        }
    finally:
        connection.close()


def _offline_postgres_config() -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS))
    config.set_main_option(
        "sqlalchemy.url",
        "postgresql+psycopg://user@localhost/cards",
    )
    config.output_buffer = io.StringIO()
    return config


# ---------------------------------------------------------------------------
# Closed allow-list contract
# ---------------------------------------------------------------------------


def test_reason_allow_list_is_derived_from_service_reason_codes():
    assert intents.REASON_CODES == EXPECTED_REASON_CODES, (
        "Schema hardening must use the exact service REASON_CODES allow-list; "
        f"service has {sorted(intents.REASON_CODES)!r}"
    )


# ---------------------------------------------------------------------------
# Bootstrap (fresh SQLite) direct-SQL hardening
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("value", INVALID_FREE_TEXT_REASONS)
def test_bootstrap_reconciliation_reason_rejects_non_members(value):
    connection = _bootstrap_connection()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(connection, reconciliation_reason=value)
    finally:
        connection.close()


def test_bootstrap_update_reconciliation_reason_rejects_free_text():
    connection = _bootstrap_connection()
    try:
        with connection:
            _insert_intent(connection, reconciliation_reason="response_lost")
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                connection.execute(
                    f"""
                    UPDATE {INTENT_TABLE}
                    SET reconciliation_reason = ?
                    WHERE operation_id = 'op-legacy-1'
                    """,
                    (INVALID_REASON,),
                )
        stored = connection.execute(
            f"""
            SELECT reconciliation_reason FROM {INTENT_TABLE}
            WHERE operation_id = 'op-legacy-1'
            """
        ).fetchone()[0]
        assert stored == "response_lost"
    finally:
        connection.close()


@pytest.mark.parametrize("value", REASON_VALUES)
def test_bootstrap_reconciliation_reason_accepts_service_codes_and_null(value):
    connection = _bootstrap_connection()
    try:
        with connection:
            _insert_intent(connection, reconciliation_reason=value)
        stored = connection.execute(
            f"""
            SELECT reconciliation_reason FROM {INTENT_TABLE}
            WHERE operation_id = 'op-legacy-1'
            """
        ).fetchone()[0]
        assert stored == value
    finally:
        connection.close()


@pytest.mark.parametrize("value", INVALID_FINGERPRINTS)
def test_bootstrap_request_fingerprint_rejects_malformed_values(value):
    connection = _bootstrap_connection()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(connection, request_fingerprint=value)
    finally:
        connection.close()


@pytest.mark.parametrize("value", VALID_FINGERPRINTS)
def test_bootstrap_request_fingerprint_accepts_canonical_lowercase_hex(value):
    connection = _bootstrap_connection()
    try:
        with connection:
            _insert_intent(connection, request_fingerprint=value)
        stored = connection.execute(
            f"""
            SELECT request_fingerprint FROM {INTENT_TABLE}
            WHERE operation_id = 'op-legacy-1'
            """
        ).fetchone()[0]
        assert stored == value
    finally:
        connection.close()


@pytest.mark.parametrize("value", INVALID_FREE_TEXT_REASONS)
def test_bootstrap_audit_reason_rejects_non_members(value):
    connection = _bootstrap_connection()
    try:
        with connection:
            _insert_intent(connection)
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(connection, reason=value)
    finally:
        connection.close()


def test_bootstrap_update_audit_reason_rejects_free_text():
    connection = _bootstrap_connection()
    try:
        with connection:
            _insert_intent(connection)
            _insert_audit(connection, reason="intent_created")
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                connection.execute(
                    f"""
                    UPDATE {AUDIT_TABLE}
                    SET reason = ?
                    WHERE operation_id = 'op-legacy-1' AND event_seq = 1
                    """,
                    (INVALID_REASON,),
                )
        stored = connection.execute(
            f"""
            SELECT reason FROM {AUDIT_TABLE}
            WHERE operation_id = 'op-legacy-1' AND event_seq = 1
            """
        ).fetchone()[0]
        assert stored == "intent_created"
    finally:
        connection.close()


@pytest.mark.parametrize("value", REASON_VALUES)
def test_bootstrap_audit_reason_accepts_service_codes_and_null(value):
    connection = _bootstrap_connection()
    try:
        with connection:
            _insert_intent(connection)
            _insert_audit(connection, reason=value)
        stored = connection.execute(
            f"""
            SELECT reason FROM {AUDIT_TABLE}
            WHERE operation_id = 'op-legacy-1' AND event_seq = 1
            """
        ).fetchone()[0]
        assert stored == value
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Revision 0007, SQLite parity, data/index/FK preservation, safe failure
# ---------------------------------------------------------------------------


def test_migration_0007_revises_0006_and_matches_bootstrap_schema(tmp_path):
    path, source = _migration_source(HARDENING_REVISION)
    assert path is not None, (
        "C7b operation-intent schema hardening migration is not implemented: "
        f"missing Alembic revision {HARDENING_REVISION!r}"
    )
    assert re.search(
        rf'down_revision\s*:\s*[^=]+=\s*["\']{LEGACY_REVISION}["\']',
        source,
    ), (
        f"Migration {HARDENING_REVISION} must revise {LEGACY_REVISION} "
        "without modifying the historical 0006 revision"
    )
    _assert_hardening_head()

    migrated = tmp_path / "hardening-migrated.db"
    _upgrade(migrated, "head")
    assert _current_revision(migrated) == HARDENING_REVISION

    bootstrap = Path(database.DB_PATH)
    for table in (INTENT_TABLE, AUDIT_TABLE):
        assert _sqlite_schema_signature(
            bootstrap, table
        ) == _sqlite_schema_signature(migrated, table), (
            "SQLite bootstrap and Alembic-migrated schema must stay "
            f"signature-identical for {table}"
        )


def test_migration_0007_preserves_rows_constraints_indexes_and_audit_history(
    tmp_path,
):
    _assert_hardening_head()
    db_path = tmp_path / "hardening-preserve.db"
    _upgrade(db_path, LEGACY_REVISION)

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            _seed_valid_operation_rows(connection)
    finally:
        connection.close()

    before_rows = _snapshot_rows(db_path)
    _upgrade(db_path, "head")

    assert _current_revision(db_path) == HARDENING_REVISION
    assert _snapshot_rows(db_path) == before_rows, (
        "Migration must copy every existing operation-intent and audit row "
        "verbatim without deleting, rewriting, or fabricating rows"
    )

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")

        objects = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','index')"
            ).fetchall()
        }
        assert {
            "ux_agent_run_operation_intents_idempotency",
            "ux_agent_run_operation_intent_events_event_id",
        } <= objects
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []

        joined = connection.execute(
            f"""
            SELECT lifecycle.run_id, intents.operation_id
            FROM {INTENT_TABLE} AS intents
            JOIN agent_run_lifecycle AS lifecycle
              ON lifecycle.run_id = intents.run_id
            WHERE intents.operation_id = 'op-legacy-1'
            """
        ).fetchone()
        assert joined is not None
        assert joined["run_id"] == 1

        # Existing foreign keys remain enforced.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="bad-fk-run",
                    idempotency_key="bad-fk-run-key",
                    run_id=999_999,
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(connection, operation_id="missing-op")
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(
                    connection,
                    operation_id="op-legacy-1",
                    event_seq=90,
                    event_id="bad-actor-event",
                    actor_id=999_999,
                )

        # Existing unique index on (run_id, idempotency_key) remains enforced.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="duplicate-idempotency",
                    idempotency_key="legacy-key-1",
                )

        # Partial unique index on non-NULL event_id remains enforced, while
        # multiple NULL event_id rows for one operation remain allowed.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(
                    connection,
                    operation_id="op-legacy-1",
                    event_seq=91,
                    event_id="legacy-transition-1",
                )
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
                actor_kind="worker",
                actor_id=None,
                worker_id="legacy-worker",
                fencing_token=1,
                lifecycle_version=0,
                version=2,
                created_at=1030,
            )

        # Other pre-existing checks remain enforced.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="bad-state",
                    idempotency_key="bad-state-key",
                    state="unknown_state",
                )

        # Hardening is active after migration.
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="post-mig-free-text-reason",
                    idempotency_key="post-mig-key-reason",
                    reconciliation_reason=INVALID_REASON,
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_intent(
                    connection,
                    operation_id="post-mig-bad-fingerprint",
                    idempotency_key="post-mig-key-fingerprint",
                    request_fingerprint=INVALID_FINGERPRINT,
                )
        with pytest.raises(sqlite3.IntegrityError):
            with connection:
                _insert_audit(
                    connection,
                    operation_id="op-legacy-1",
                    event_seq=92,
                    event_id="post-mig-audit-reason",
                    reason=INVALID_REASON,
                )
    finally:
        connection.close()


@pytest.mark.parametrize(
    ("kind", "expected_table", "expected_column", "sentinel"),
    [
        pytest.param(
            "reconciliation_reason",
            INTENT_TABLE,
            "reconciliation_reason",
            INVALID_REASON,
            id="reconciliation-reason",
        ),
        pytest.param(
            "request_fingerprint",
            INTENT_TABLE,
            "request_fingerprint",
            INVALID_FINGERPRINT,
            id="request-fingerprint",
        ),
        pytest.param(
            "audit_reason",
            AUDIT_TABLE,
            "reason",
            INVALID_REASON,
            id="audit-reason",
        ),
    ],
)
def test_migration_0007_fails_safely_on_pre_existing_invalid_rows(
    tmp_path,
    kind,
    expected_table,
    expected_column,
    sentinel,
):
    _assert_hardening_head()
    db_path = tmp_path / f"hardening-invalid-{kind}.db"
    _upgrade(db_path, LEGACY_REVISION)

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            _insert_base_rows(connection)
            if kind == "reconciliation_reason":
                _insert_intent(
                    connection,
                    operation_id="op-bad-1",
                    idempotency_key="bad-key-1",
                    reconciliation_reason=INVALID_REASON,
                )
            elif kind == "request_fingerprint":
                _insert_intent(
                    connection,
                    operation_id="op-bad-1",
                    idempotency_key="bad-key-1",
                    request_fingerprint=INVALID_FINGERPRINT,
                )
            else:
                _insert_intent(
                    connection,
                    operation_id="op-bad-1",
                    idempotency_key="bad-key-1",
                )
                _insert_audit(
                    connection,
                    operation_id="op-bad-1",
                    reason=INVALID_REASON,
                )
    finally:
        connection.close()

    before_rows = _snapshot_rows(db_path)
    before_schema = _snapshot_schema(db_path)

    with pytest.raises(Exception) as excinfo:
        command.upgrade(_alembic_config(db_path), "head")

    message = str(excinfo.value)
    folded = message.casefold()
    assert expected_table.casefold() in folded, (
        "Pre-flight failure must identify the violating table, got: "
        f"{message!r}"
    )
    assert expected_column.casefold() in folded, (
        "Pre-flight failure must identify the violating column, got: "
        f"{message!r}"
    )
    assert "row 1" in folded, (
        "Pre-flight failure must identify the 1-based row ordinal, got: "
        f"{message!r}"
    )
    assert sentinel.casefold() not in folded, (
        "Pre-flight failure must not expose raw stored values, got: "
        f"{message!r}"
    )
    assert _current_revision(db_path) == LEGACY_REVISION, (
        "Failed migration must not advance alembic_version"
    )
    assert _snapshot_rows(db_path) == before_rows, (
        "Failed migration must not delete, rewrite, or fabricate rows"
    )
    assert _snapshot_schema(db_path) == before_schema, (
        "Failed migration must not leave partial schema changes"
    )


def test_migration_0007_downgrade_preserves_rows_and_restores_0006_schema(
    tmp_path,
):
    _assert_hardening_head()
    db_path = tmp_path / "hardening-downgrade.db"
    _upgrade(db_path, "head")

    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            _seed_valid_operation_rows(connection)
    finally:
        connection.close()

    before_rows = _snapshot_rows(db_path)
    _downgrade(db_path, LEGACY_REVISION)

    assert _current_revision(db_path) == LEGACY_REVISION
    assert _snapshot_rows(db_path) == before_rows, (
        "Downgrade must preserve every operation-intent and audit row"
    )

    pristine = tmp_path / "pristine-0006.db"
    _upgrade(pristine, LEGACY_REVISION)
    for table in (INTENT_TABLE, AUDIT_TABLE):
        assert _sqlite_schema_signature(
            db_path, table
        ) == _sqlite_schema_signature(pristine, table), (
            f"Downgrade must restore the {LEGACY_REVISION} schema for {table}"
        )


# ---------------------------------------------------------------------------
# PostgreSQL offline SQL expectations (no database connection)
# ---------------------------------------------------------------------------


def test_postgresql_offline_sql_adds_and_validates_hardening_constraints():
    _assert_hardening_head()
    config = _offline_postgres_config()
    command.upgrade(config, "head", sql=True)
    sql = config.output_buffer.getvalue()
    normalized = re.sub(r"\s+", " ", sql)
    folded = normalized.casefold()

    for name in HARDENING_CONSTRAINTS:
        assert re.search(
            rf"ADD CONSTRAINT {name} CHECK .*? NOT VALID",
            normalized,
            flags=re.IGNORECASE,
        ), f"PostgreSQL offline SQL must add {name} with NOT VALID"
        assert re.search(
            rf"VALIDATE CONSTRAINT {name}",
            normalized,
            flags=re.IGNORECASE,
        ), f"PostgreSQL offline SQL must validate {name}"

    assert (
        "request_fingerprint ~ '^[0-9a-f]{64}$'" in normalized
    ), "PostgreSQL fingerprint constraint must enforce lowercase 64-hex"
    for code in sorted(EXPECTED_REASON_CODES):
        assert f"'{code}'" in normalized, (
            f"PostgreSQL offline SQL is missing closed reason code {code!r}"
        )

    assert "glob" not in folded
    assert "pragma" not in folded
    assert "drop table agent_run_operation" not in folded
    assert "insert into agent_run_operation" not in folded
    assert "update agent_run_operation" not in folded
    assert "delete from agent_run_operation" not in folded


def test_postgresql_offline_downgrade_drops_only_hardening_constraints():
    _assert_hardening_head()
    config = _offline_postgres_config()
    command.downgrade(
        config,
        f"{HARDENING_REVISION}:{LEGACY_REVISION}",
        sql=True,
    )
    sql = config.output_buffer.getvalue()
    normalized = re.sub(r"\s+", " ", sql)
    folded = normalized.casefold()

    for name in HARDENING_CONSTRAINTS:
        assert re.search(
            rf"ALTER TABLE \w+ DROP CONSTRAINT {name}",
            normalized,
            flags=re.IGNORECASE,
        ), f"PostgreSQL offline downgrade must drop {name}"

    assert "drop table agent_run_operation" not in folded
    assert "insert into agent_run_operation" not in folded
    assert "update agent_run_operation" not in folded
    assert "delete from agent_run_operation" not in folded
