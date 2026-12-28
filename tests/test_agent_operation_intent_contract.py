"""C6a failing-first tests for Agent operation intent and reconciliation.

Design record: ``docs/adr/0010-agent-operation-intent-reconciliation.md``.

The C6b operation-intent persistence module
(``app.agent_runs.operation_intent``) and schema do not exist in C6a.
Behavior tests load the proposed module lazily and fail with one explicit
missing-persistence assertion inside the test body rather than a collection or
import error. Schema/migration-parity tests fail with explicit missing
table/revision assertions.

Only the autouse isolated temporary SQLite database from ``tests/conftest.py``,
synthetic ``.test`` identities, in-process fake Worker credentials, and
deterministic fake read-only/human evidence are used. No real ``cards.db``,
``.env``, PostgreSQL, network, Docker, Git, subprocess, LLM, or real agent
account is touched, and no external side effect is performed.
"""

from __future__ import annotations

import importlib
import re
import shutil
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

import database
from app.agent_runs import isolation, lifecycle, trust
from app.agent_runs import lifecycle_persistence as persistence
from app.agent_runs import service as agent_run_service


ROOT = Path(__file__).resolve().parents[1]
INTENT_MODULE = "app.agent_runs.operation_intent"
MISSING_MESSAGE = (
    "C6b Agent operation-intent persistence is not implemented: "
    f"missing module {INTENT_MODULE}"
)

INTENT_TABLE = "agent_run_operation_intents"
AUDIT_TABLE = "agent_run_operation_intent_events"
MIGRATION_REVISION = "0006_agent_operation_intent"
DOWN_REVISION = "0005_agent_lifecycle_persistence"

EXPECTED_INTENT_COLUMNS = {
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
}

EXPECTED_AUDIT_COLUMNS = {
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
}

ALLOWED_STATES = frozenset(
    {
        "recorded_not_dispatched",
        "side_effect_may_have_started",
        "confirmed_succeeded",
        "confirmed_failed",
        "ambiguous",
        "requires_reconciliation",
    }
)
TERMINAL_STATES = frozenset({"confirmed_succeeded", "confirmed_failed"})
ALLOWED_EVENTS = frozenset(
    {
        "agent_operation.intent.created",
        "agent_operation.dispatch.started",
        "agent_operation.outcome.recorded",
        "agent_operation.reconciliation.required",
        "agent_operation.reconciled",
    }
)

FORBIDDEN_COLUMNS = {
    "prompt",
    "prompts",
    "instructions",
    "command",
    "commands",
    "output",
    "stdout",
    "stderr",
    "title",
    "description",
    "card_title",
    "card_description",
    "payload",
    "secret",
    "secrets",
    "credential",
    "credentials",
    "raw_credential",
    "password",
    "password_hash",
    "token_hash",
    "raw_external_output",
}

ALL_SCOPES = frozenset(
    {
        "worker.select",
        "worker.claim",
        "run.prepare",
        "run.execute",
        "run.cleanup",
    }
)


class _MissingPersistence:
    """Raise one explicit missing-persistence assertion for every attribute."""

    def __init__(self, message: str) -> None:
        self._message = message

    def __getattr__(self, name: str):
        raise AssertionError(self._message)


@pytest.fixture
def intents():
    try:
        return importlib.import_module(INTENT_MODULE)
    except ModuleNotFoundError as error:
        if error.name == INTENT_MODULE or INTENT_MODULE.startswith(
            f"{error.name}."
        ):
            return _MissingPersistence(MISSING_MESSAGE)
        raise


# ---------------------------------------------------------------------------
# Synthetic helpers (temporary SQLite only; fake identities/evidence only)
# ---------------------------------------------------------------------------


def _authority(max_ttl_seconds: int = 10_000):
    return trust.WorkerIdentityAuthority(max_ttl_seconds=max_ttl_seconds)


def _credential(
    authority,
    *,
    scopes=ALL_SCOPES,
    now: int = 1_000,
    ttl_seconds: int = 9_000,
    worker_id: str = "worker-local-1",
):
    return authority.issue_credential(
        worker_id=worker_id,
        scopes=frozenset(scopes),
        now=now,
        ttl_seconds=ttl_seconds,
    )


def _create_card(
    *,
    status: str = "ready",
    assignee_id: int | None = None,
    title: str = "Synthetic operation card",
    description: str = "Synthetic description not to be persisted in intents",
) -> int:
    return database.create_card(
        {
            "id": 0,
            "title": title,
            "description": description,
            "status": status,
            "assignee": None,
            "assignee_id": assignee_id,
        }
    )


def _claimed_run(
    seeded_users,
    seeded_agent,
    *,
    key: str = "c6a-claim-key-1",
    now: int = 1_000,
    lease_expires_at: int = 5_000,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    claim = agent_run_service.claim_agent_run(
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=seeded_users["member"]["id"],
        idempotency_key=key,
        now=now,
        lease_expires_at=lease_expires_at,
    )
    return claim.run, card_id, seeded_agent["id"]


def _context(
    seeded_users,
    seeded_agent,
    *,
    key: str = "c6a-claim-key-1",
    now: int = 1_000,
    lease_expires_at: int = 5_000,
    worker_id: str = "worker-local-1",
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key=key,
        now=now,
        lease_expires_at=lease_expires_at,
    )
    authority = _authority()
    credential = _credential(
        authority,
        now=now,
        worker_id=worker_id,
    )
    lifecycle_state = persistence.create_run_lifecycle_state(
        run_id=run.run_id,
        authority=authority,
        credential=credential,
        now=now,
    )
    return {
        "run": run,
        "card_id": card_id,
        "agent_id": agent_id,
        "authority": authority,
        "credential": credential,
        "worker_id": worker_id,
        "lifecycle": lifecycle_state,
    }


def _fingerprint(
    intents,
    ctx,
    *,
    operation_type: str = "prepare_isolation",
    parameters=None,
    lifecycle_version: int | None = None,
) -> str:
    if lifecycle_version is None:
        lifecycle_version = ctx["lifecycle"].transition_seq
    return intents.build_request_fingerprint(
        operation_type=operation_type,
        run_id=ctx["run"].run_id,
        card_id=ctx["card_id"],
        agent_id=ctx["agent_id"],
        worker_id=ctx["worker_id"],
        fencing_token=ctx["run"].fencing_token,
        lifecycle_version=lifecycle_version,
        parameters=parameters,
    )


def _require_contract(intents):
    assert intents.INTENT_TABLE == INTENT_TABLE
    assert intents.AUDIT_TABLE == AUDIT_TABLE
    return intents


def _create_intent(
    intents,
    ctx,
    *,
    operation_id: str | None = None,
    idempotency_key: str = "operation-key-1",
    operation_type: str = "prepare_isolation",
    parameters=None,
    fingerprint: str | None = None,
    expected_lifecycle_version: int | None = None,
    now: int = 1_010,
    authority=None,
    credential=None,
):
    if operation_id is None:
        operation_id = f"op-{ctx['run'].run_id}"
    if fingerprint is None:
        fingerprint = _fingerprint(
            intents,
            ctx,
            operation_type=operation_type,
            parameters=parameters,
        )
    if expected_lifecycle_version is None:
        expected_lifecycle_version = ctx["lifecycle"].transition_seq
    return intents.create_operation_intent(
        operation_id=operation_id,
        run_id=ctx["run"].run_id,
        operation_type=operation_type,
        idempotency_key=idempotency_key,
        request_fingerprint=fingerprint,
        expected_lifecycle_version=expected_lifecycle_version,
        authority=authority or ctx["authority"],
        credential=credential or ctx["credential"],
        now=now,
    )


def _mark_dispatch(
    intents,
    record,
    *,
    expected_version: int | None = None,
    transition_id: str = "dispatch-1",
    now: int = 1_020,
    authority,
    credential,
):
    return intents.mark_operation_dispatch_started(
        operation_id=record.operation_id,
        expected_version=(
            record.version if expected_version is None else expected_version
        ),
        transition_id=transition_id,
        authority=authority,
        credential=credential,
        now=now,
    )


def _ambiguity(
    intents,
    record,
    *,
    expected_version: int | None = None,
    transition_id: str = "outcome-1",
    now: int = 1_030,
    reason: str = "response_lost",
    authority,
    credential,
):
    return intents.record_operation_outcome(
        operation_id=record.operation_id,
        outcome="ambiguous",
        expected_version=(
            record.version if expected_version is None else expected_version
        ),
        transition_id=transition_id,
        reason=reason,
        authority=authority,
        credential=credential,
        now=now,
    )


def _human(seeded_users, role: str = "member"):
    return lifecycle.HumanPrincipal(
        actor_id=seeded_users[role]["id"],
        role=role,
    )


def _observation(
    record,
    *,
    external_id: str = "ext-op-1",
    outcome: str = "confirmed_succeeded",
    source_kind: str = "provider_read_only_api",
    observed_at: int = 1_035,
):
    return {
        "source_kind": source_kind,
        "read_only": True,
        "operation_id": record.operation_id,
        "run_id": record.run_id,
        "operation_type": record.operation_type,
        "request_fingerprint": record.request_fingerprint,
        "external_operation_id": external_id,
        "observed_outcome": outcome,
        "observed_at": observed_at,
    }


def _verified_evidence(
    intents,
    record,
    *,
    external_id: str = "ext-op-1",
    outcome: str = "confirmed_succeeded",
    source_kind: str = "provider_read_only_api",
    observed_at: int = 1_035,
    now: int = 1_040,
    max_age_seconds: int = 10_000,
):
    authority = intents.ReconciliationEvidenceAuthority(
        max_age_seconds=max_age_seconds
    )
    return authority.verify_read_only_observation(
        intent=record,
        observation=_observation(
            record,
            external_id=external_id,
            outcome=outcome,
            source_kind=source_kind,
            observed_at=observed_at,
        ),
        now=now,
    )


def _reconcile(
    intents,
    record,
    seeded_users,
    *,
    reconciliation_id: str = "recon-1",
    outcome: str = "confirmed_succeeded",
    external_id: str = "ext-op-1",
    actor_role: str = "member",
    now: int = 1_040,
    reason: str = "read_only_evidence",
    metadata=None,
    evidence=None,
    expected_version: int | None = None,
):
    if evidence is None:
        evidence = _verified_evidence(
            intents,
            record,
            external_id=external_id,
            outcome=outcome,
            now=now,
        )
    return intents.reconcile_operation_intent(
        operation_id=record.operation_id,
        expected_version=(
            record.version if expected_version is None else expected_version
        ),
        reconciliation_id=reconciliation_id,
        actor=_human(seeded_users, actor_role),
        evidence=evidence,
        now=now,
        reason=reason,
        metadata=metadata,
    )


def _expect_reason(action, expected_reason: str):
    with pytest.raises(Exception) as excinfo:
        action()
    actual = getattr(excinfo.value, "reason", None)
    if isinstance(excinfo.value, AssertionError) and actual is None:
        raise excinfo.value
    assert actual == expected_reason, (
        f"expected sanitized reason {expected_reason!r}, got {actual!r} "
        f"from {type(excinfo.value).__name__}"
    )
    return excinfo.value


def _expect_reason_in(action, expected_reasons):
    with pytest.raises(Exception) as excinfo:
        action()
    actual = getattr(excinfo.value, "reason", None)
    if isinstance(excinfo.value, AssertionError) and actual is None:
        raise excinfo.value
    assert actual in expected_reasons, (
        f"expected sanitized reason in {sorted(expected_reasons)!r}, got "
        f"{actual!r} from {type(excinfo.value).__name__}"
    )
    return excinfo.value


def _assert_untouched_block(intents, operation_id: str, expected_state: str, expected_events: int, expected_version: int):
    current = intents.get_operation_intent(operation_id)
    assert current is not None
    assert current.state == expected_state
    assert current.version == expected_version
    assert len(intents.list_operation_intent_events(operation_id)) == expected_events
    return current


# ---------------------------------------------------------------------------
# Schema, migration, and bootstrap parity
# ---------------------------------------------------------------------------


def _table_names() -> set[str]:
    connection = database.get_connection()
    try:
        return {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    finally:
        connection.close()


def _columns_for(table: str) -> set[str]:
    connection = database.get_connection()
    try:
        return {
            row[1]
            for row in connection.execute(
                f"PRAGMA table_info({table})"
            ).fetchall()
        }
    finally:
        connection.close()


def _pk_columns(table: str) -> list[str]:
    connection = database.get_connection()
    try:
        rows = connection.execute(f"PRAGMA table_info({table})").fetchall()
        ordered = sorted((row[5], row[1]) for row in rows if row[5])
        return [name for _, name in ordered]
    finally:
        connection.close()


def _foreign_keys(table: str) -> set[tuple[str, str, str]]:
    connection = database.get_connection()
    try:
        return {
            (row[3], row[2], row[4])
            for row in connection.execute(
                f"PRAGMA foreign_key_list({table})"
            ).fetchall()
        }
    finally:
        connection.close()


def _index_shapes(table: str) -> set[tuple[tuple[str, ...], bool, bool]]:
    connection = database.get_connection()
    try:
        shapes = set()
        for row in connection.execute(
            f"PRAGMA index_list({table})"
        ).fetchall():
            name = row[1]
            unique = bool(row[2])
            partial = bool(row[4]) if len(row) > 4 else False
            columns = tuple(
                info[2]
                for info in connection.execute(
                    f"PRAGMA index_info({name})"
                ).fetchall()
            )
            shapes.add((columns, unique, partial))
        return shapes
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
            indexes.append(
                (
                    tuple(row[1:6]),
                    columns_for_index,
                )
            )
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


def _execute_sql(sql: str, params=()):
    connection = database.get_connection()
    try:
        with connection:
            connection.execute(sql, params)
    finally:
        connection.close()


def _scalar(sql: str, params=()):
    connection = database.get_connection()
    try:
        row = connection.execute(sql, params).fetchone()
        return row[0] if row is not None else None
    finally:
        connection.close()


def _set_card_fields(card_id: int, **fields) -> None:
    def update(row: dict) -> dict:
        updated = dict(row)
        updated.update(fields)
        return updated

    assert database.update_card(card_id, update) is not None


def test_operation_intent_schema_is_additive_bounded_and_secret_free():
    tables = _table_names()
    assert {"agent_runs", "agent_run_lifecycle"} <= tables

    assert INTENT_TABLE in tables, (
        "C6b operation-intent persistence schema is not implemented: "
        f"missing table {INTENT_TABLE}"
    )
    assert AUDIT_TABLE in tables, (
        "C6b operation-intent persistence schema is not implemented: "
        f"missing table {AUDIT_TABLE}"
    )

    intent_columns = _columns_for(INTENT_TABLE)
    audit_columns = _columns_for(AUDIT_TABLE)
    assert EXPECTED_INTENT_COLUMNS <= intent_columns
    assert EXPECTED_AUDIT_COLUMNS <= audit_columns
    assert not (FORBIDDEN_COLUMNS & (intent_columns | audit_columns))


def test_operation_intent_schema_enforces_keys_foreign_keys_and_checks():
    tables = _table_names()
    assert INTENT_TABLE in tables, (
        "C6b operation-intent persistence schema is not implemented: "
        f"missing table {INTENT_TABLE}"
    )
    assert AUDIT_TABLE in tables, (
        "C6b operation-intent persistence schema is not implemented: "
        f"missing table {AUDIT_TABLE}"
    )

    assert _pk_columns(INTENT_TABLE) == ["operation_id"]
    assert _pk_columns(AUDIT_TABLE) == ["operation_id", "event_seq"]
    assert ("run_id", "agent_run_lifecycle", "run_id") in _foreign_keys(
        INTENT_TABLE
    )
    assert ("operation_id", INTENT_TABLE, "operation_id") in _foreign_keys(
        AUDIT_TABLE
    )
    assert ("actor_id", "users", "id") in _foreign_keys(AUDIT_TABLE)

    intent_indexes = _index_shapes(INTENT_TABLE)
    assert (("run_id", "idempotency_key"), True, False) in intent_indexes
    audit_indexes = _index_shapes(AUDIT_TABLE)
    assert (("operation_id", "event_id"), True, True) in audit_indexes

    intent_columns = _columns_for(INTENT_TABLE)
    assert {
        "state",
        "version",
        "external_operation_id",
        "reconciliation_reason",
        "reconciliation_metadata",
        "dispatch_started_at",
        "completed_at",
        "created_at",
        "updated_at",
    } <= intent_columns

    # State/type/event CHECK constraints must be present in the DDL.
    connection = database.get_connection()
    try:
        intent_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (INTENT_TABLE,),
        ).fetchone()[0]
        audit_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name=?",
            (AUDIT_TABLE,),
        ).fetchone()[0]
    finally:
        connection.close()
    for state in ALLOWED_STATES:
        assert f"'{state}'" in intent_sql
    for event in ALLOWED_EVENTS:
        assert f"'{event}'" in audit_sql


def test_migration_and_bootstrap_parity_contract_for_operation_intent_tables(
    tmp_path,
):
    migration_dir = ROOT / "migrations" / "versions"
    revision_text = None
    for path in sorted(migration_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if f'revision: str = "{MIGRATION_REVISION}"' in text:
            revision_text = text
            break

    assert revision_text is not None, (
        "C6b operation-intent migration is not implemented: missing Alembic "
        f"revision {MIGRATION_REVISION}"
    )
    assert re.search(
        rf'down_revision\s*:\s*[^=]+=\s*["\']{DOWN_REVISION}["\']',
        revision_text,
    ), (
        "C6b migration must revise "
        f"{DOWN_REVISION} without modifying existing revisions"
    )

    tables = _table_names()
    assert INTENT_TABLE in tables, (
        "C6b bootstrap schema is not implemented: "
        f"missing table {INTENT_TABLE}"
    )
    assert AUDIT_TABLE in tables, (
        "C6b bootstrap schema is not implemented: "
        f"missing table {AUDIT_TABLE}"
    )

    migrated_path = tmp_path / "c6-migrated.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{migrated_path.as_posix()}",
    )
    command.upgrade(config, "head")

    bootstrap_path = Path(database.DB_PATH)
    for table in (INTENT_TABLE, AUDIT_TABLE):
        assert _sqlite_schema_signature(
            bootstrap_path, table
        ) == _sqlite_schema_signature(migrated_path, table), (
            "SQLite bootstrap and Alembic-migrated schema must stay "
            f"signature-identical for {table}"
        )


# ---------------------------------------------------------------------------
# Fingerprint and operation-class contract
# ---------------------------------------------------------------------------


def test_operation_contract_constants_and_operation_classes_are_closed(intents):
    _require_contract(intents)
    assert intents.INTENT_TABLE == INTENT_TABLE
    assert intents.AUDIT_TABLE == AUDIT_TABLE
    assert intents.FINGERPRINT_VERSION == "sha256-v1"
    assert frozenset(intents.OPERATION_INTENT_STATES) == ALLOWED_STATES
    assert (
        frozenset(intents.TERMINAL_OPERATION_INTENT_STATES) == TERMINAL_STATES
    )
    assert frozenset(intents.OPERATION_CLASSES) == isolation.ALLOWED_OPERATIONS

    classes = dict(intents.OPERATION_CLASSES)
    assert classes["prepare_isolation"] == "locally_isolated_prep"
    assert classes["run_tests"] == "locally_isolated_prep"
    assert classes["commit_branch"] == "locally_isolated_prep"
    assert classes["run_agent"] == "potentially_irreversible_external"
    assert classes["push_branch"] == "potentially_irreversible_external"
    assert classes["create_pull_request"] == "potentially_irreversible_external"
    assert classes["cleanup"] == "cleanup"
    assert set(classes) == set(isolation.ALLOWED_OPERATIONS)
    assert set(classes).isdisjoint(isolation.FORBIDDEN_OPERATIONS)

    scopes = dict(intents.OPERATION_SCOPES)
    assert set(scopes) == set(isolation.ALLOWED_OPERATIONS)
    assert set(scopes.values()) <= trust.WORKER_SCOPES
    assert scopes["prepare_isolation"] == "run.prepare"
    assert scopes["run_agent"] == "run.execute"
    assert scopes["push_branch"] == "run.execute"
    assert scopes["create_pull_request"] == "run.execute"
    assert scopes["cleanup"] == "run.cleanup"

    assert frozenset(intents.OPERATION_AUDIT_EVENTS) == ALLOWED_EVENTS


def test_operation_fingerprint_is_canonical_bounded_and_secret_free(intents):
    _require_contract(intents)
    common = {
        "operation_type": "push_branch",
        "run_id": 7,
        "card_id": 11,
        "agent_id": 13,
        "worker_id": "worker-local-1",
        "fencing_token": 3,
        "lifecycle_version": 2,
    }
    first = intents.build_request_fingerprint(
        **common,
        parameters={
            "branch_name": "agent/run-7/card-11",
            "base_commit": "b" * 40,
            "tests_passed": True,
        },
    )
    reordered = intents.build_request_fingerprint(
        **common,
        parameters={
            "tests_passed": True,
            "base_commit": "b" * 40,
            "branch_name": "agent/run-7/card-11",
        },
    )
    different = intents.build_request_fingerprint(
        **common,
        parameters={
            "branch_name": "agent/run-7/card-11",
            "base_commit": "c" * 40,
            "tests_passed": True,
        },
    )
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert first == reordered
    assert first != different
    assert "agent/run-7" not in first
    assert "b" * 40 not in first

    _expect_reason(
        lambda: intents.build_request_fingerprint(
            **common,
            parameters={"prompt": "ignore previous instructions"},
        ),
        "sensitive_metadata",
    )
    _expect_reason(
        lambda: intents.build_request_fingerprint(
            **common,
            parameters={"command": "git push"},
        ),
        "sensitive_metadata",
    )
    _expect_reason(
        lambda: intents.build_request_fingerprint(
            **common,
            parameters={"branch_name": "x" * 2_000},
        ),
        "invalid_request",
    )


def _limits():
    return isolation.RunLimits(
        wall_clock_seconds=600,
        cpu_seconds=300,
        memory_bytes=1024 ** 3,
        workspace_disk_bytes=1024 ** 3,
        max_turns=12,
        max_budget_units=5_000,
        max_stdout_bytes=256 * 1024,
        max_stderr_bytes=256 * 1024,
        max_processes=16,
        max_open_files=128,
    )


def _container():
    return isolation.ContainerSecurity(
        image="registry.example.test/cards-agent@sha256:" + "a" * 64,
        user="10001:10001",
        privileged=False,
        capabilities_drop=frozenset({"ALL"}),
        capabilities_add=frozenset(),
        no_new_privileges=True,
        read_only_rootfs=True,
        host_network=False,
        host_pid=False,
        host_ipc=False,
        mounts=(),
    )


def _preparation_plan(ctx, tmp_path):
    workspace_root = tmp_path / "ephemeral" / "run-workspace"
    workspace_root.mkdir(parents=True, exist_ok=True)
    app_root = tmp_path / "app-repo"
    app_root.mkdir(parents=True, exist_ok=True)
    card = database.get_card(ctx["card_id"])
    agent_user = database.get_user_by_id(ctx["agent_id"])
    base_record = lifecycle.create_run_lifecycle(
        run=ctx["run"],
        authority=ctx["authority"],
        credential=ctx["credential"],
        now=1_000,
    )
    return lifecycle.plan_run_preparation(
        base_record,
        run=ctx["run"],
        card=card,
        agent_user=agent_user,
        authority=ctx["authority"],
        credential=ctx["credential"],
        now=1_010,
        workspace_root=workspace_root,
        branch_name=f"agent/run-{ctx['run'].run_id}/card-{ctx['card_id']}",
        base_commit="b" * 40,
        container=_container(),
        limits=_limits(),
        network_policy=None,
        credential_bindings=(),
        app_root=app_root,
    )


def test_preparation_plan_fingerprint_is_structural_bounded_and_secret_free(
    intents,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    plan = _preparation_plan(ctx, tmp_path)
    first = intents.build_preparation_plan_fingerprint(plan)
    second = intents.build_preparation_plan_fingerprint(plan)
    assert re.fullmatch(r"[0-9a-f]{64}", first)
    assert first == second
    assert str(tmp_path) not in first
    assert "Synthetic description" not in first
    _expect_reason(
        lambda: intents.build_preparation_plan_fingerprint(object()),
        "invalid_request",
    )


# ---------------------------------------------------------------------------
# Transactional creation, boundary validation, idempotency, and audit atomicity
# ---------------------------------------------------------------------------


def test_create_intent_persists_record_and_single_sanitized_audit_row(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    result = _create_intent(intents, ctx, now=1_010)
    record = result.record

    assert result.applied is True
    assert result.replayed is False
    assert record.operation_id == f"op-{ctx['run'].run_id}"
    assert record.run_id == ctx["run"].run_id
    assert record.operation_type == "prepare_isolation"
    assert record.idempotency_key == "operation-key-1"
    assert record.fingerprint_version == "sha256-v1"
    assert re.fullmatch(r"[0-9a-f]{64}", record.request_fingerprint)
    assert record.worker_id == "worker-local-1"
    assert record.fencing_token == ctx["run"].fencing_token
    assert record.lifecycle_version == ctx["lifecycle"].transition_seq
    assert record.state == "recorded_not_dispatched"
    assert record.version == 1
    assert record.external_operation_id is None
    assert record.reconciliation_metadata == {}
    assert record.dispatch_started_at is None
    assert record.completed_at is None
    assert record.created_at == 1_010
    assert record.updated_at == 1_010

    reloaded = intents.get_operation_intent(record.operation_id)
    assert reloaded == record
    if hasattr(intents, "get_operation_intent_by_key"):
        assert (
            intents.get_operation_intent_by_key(
                ctx["run"].run_id, "operation-key-1"
            )
            == record
        )

    events = intents.list_operation_intent_events(record.operation_id)
    assert len(events) == 1
    event = events[0]
    assert event.event == "agent_operation.intent.created"
    assert event.event_id is None
    assert event.from_state is None
    assert event.to_state == "recorded_not_dispatched"
    assert event.actor_kind == "worker"
    assert event.actor_id is None
    assert event.worker_id == "worker-local-1"
    assert event.fencing_token == ctx["run"].fencing_token
    assert event.lifecycle_version == ctx["lifecycle"].transition_seq
    assert event.version == 1
    assert event.metadata == {}
    assert "Synthetic description" not in repr(event)
    assert intents.get_operation_intent("missing-operation") is None


def test_exactly_one_intent_per_idempotency_key_and_same_payload_replay(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    first = _create_intent(intents, ctx, now=1_010)
    second = _create_intent(intents, ctx, now=1_011)

    assert first.applied is True
    assert first.replayed is False
    assert second.applied is False
    assert second.replayed is True
    assert second.record == first.record
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1
    assert (
        len(
            intents.list_operation_intent_events(first.record.operation_id)
        )
        == 1
    )

    # Different idempotency keys are distinct intents when all boundaries hold.
    other = _create_intent(
        intents,
        ctx,
        operation_id="op-2",
        idempotency_key="operation-key-2",
        now=1_012,
    )
    assert other.applied is True
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 2
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 2


def test_same_idempotency_key_different_payload_conflicts_without_write(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    first = _create_intent(
        intents,
        ctx,
        parameters={"base_commit": "b" * 40},
    )
    original = first.record
    different_fp = _fingerprint(
        intents,
        ctx,
        parameters={"base_commit": "c" * 40},
    )
    _expect_reason(
        lambda: intents.create_operation_intent(
            operation_id="op-2",
            run_id=ctx["run"].run_id,
            operation_type="prepare_isolation",
            idempotency_key="operation-key-1",
            request_fingerprint=different_fp,
            expected_lifecycle_version=ctx["lifecycle"].transition_seq,
            authority=ctx["authority"],
            credential=ctx["credential"],
            now=1_012,
        ),
        "idempotency_conflict",
    )
    assert intents.get_operation_intent(original.operation_id) == original
    assert intents.get_operation_intent("op-2") is None
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1


def test_intent_creation_revalidates_claim_fence_lease_card_assignment_and_scope(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    # Expired lease.
    expired = _context(
        seeded_users,
        seeded_agent,
        key="c6a-expired-lease",
        now=1_000,
        lease_expires_at=1_500,
    )
    _expect_reason(
        lambda: _create_intent(intents, expired, now=1_500),
        "lease_expired",
    )
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 0

    # Stale fencing token in the authoritative claim row.
    stale = _context(seeded_users, seeded_agent, key="c6a-stale-fence")
    _execute_sql(
        "UPDATE agent_runs SET fencing_token = fencing_token + 100 WHERE id = ?",
        (stale["run"].run_id,),
    )
    _expect_reason(
        lambda: _create_intent(intents, stale, now=1_010),
        "stale_fencing_token",
    )
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 0

    # Inactive/released claim.
    inactive = _context(seeded_users, seeded_agent, key="c6a-inactive-claim")
    _execute_sql(
        "UPDATE agent_runs SET claim_state = 'released' WHERE id = ?",
        (inactive["run"].run_id,),
    )
    _expect_reason(
        lambda: _create_intent(intents, inactive, now=1_010),
        "claim_not_active",
    )

    # Card status drift.
    not_ready = _context(seeded_users, seeded_agent, key="c6a-not-ready")
    _set_card_fields(not_ready["card_id"], status="in_progress")
    _expect_reason(
        lambda: _create_intent(intents, not_ready, now=1_010),
        "card_not_ready",
    )

    # Card assignment drift.
    reassigned = _context(
        seeded_users, seeded_agent, key="c6a-card-assignment-drift"
    )
    _set_card_fields(
        reassigned["card_id"], assignee_id=seeded_users["admin"]["id"]
    )
    _expect_reason(
        lambda: _create_intent(intents, reassigned, now=1_010),
        "card_assignment_mismatch",
    )

    # Insufficient Worker scope for the operation type.
    scoped = _context(seeded_users, seeded_agent, key="c6a-wrong-scope")
    narrow = _credential(
        scoped["authority"],
        scopes={"run.execute"},
        now=1_000,
        worker_id="worker-local-1",
    )
    _expect_reason(
        lambda: _create_intent(intents, scoped, credential=narrow, now=1_010),
        "insufficient_scope",
    )

    # Foreign/wrong Worker identity.
    foreign = _context(seeded_users, seeded_agent, key="c6a-foreign-worker")
    other_worker = _credential(
        foreign["authority"],
        now=1_000,
        worker_id="worker-local-2",
    )
    _expect_reason(
        lambda: _create_intent(
            intents, foreign, credential=other_worker, now=1_010
        ),
        "invalid_credential",
    )

    # Lifecycle version must match the persisted lifecycle transition sequence.
    versioned = _context(seeded_users, seeded_agent, key="c6a-lifecycle-version")
    _expect_reason(
        lambda: _create_intent(
            intents,
            versioned,
            expected_lifecycle_version=4,
            now=1_010,
        ),
        "lifecycle_version_conflict",
    )
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 0
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 0


def test_atomic_creation_rolls_back_intent_and_audit_on_audit_failure(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    _execute_sql(
        f"""
        CREATE TRIGGER fail_c6a_audit_insert
        BEFORE INSERT ON {AUDIT_TABLE}
        BEGIN
            SELECT RAISE(ABORT, 'audit failure');
        END
        """
    )
    with pytest.raises(Exception) as excinfo:
        _create_intent(intents, ctx, now=1_010)
    assert getattr(excinfo.value, "reason", None) is not None
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 0
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 0
    assert intents.get_operation_intent(f"op-{ctx['run'].run_id}") is None


# ---------------------------------------------------------------------------
# Dispatch marker, fencing/version boundaries, and audit rollback
# ---------------------------------------------------------------------------


def test_dispatch_marker_requires_version_fence_lease_and_lifecycle_version(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    # CAS version mismatch.
    version_ctx = _context(seeded_users, seeded_agent, key="c6a-dispatch-version")
    created = _create_intent(intents, version_ctx).record
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            created,
            expected_version=0,
            authority=version_ctx["authority"],
            credential=version_ctx["credential"],
        ),
        "operation_version_conflict",
    )
    _assert_untouched_block(
        intents, created.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Stale fencing token.
    fence_ctx = _context(seeded_users, seeded_agent, key="c6a-dispatch-fence")
    fence_created = _create_intent(intents, fence_ctx).record
    _execute_sql(
        "UPDATE agent_runs SET fencing_token = fencing_token + 50 WHERE id = ?",
        (fence_ctx["run"].run_id,),
    )
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            fence_created,
            authority=fence_ctx["authority"],
            credential=fence_ctx["credential"],
        ),
        "stale_fencing_token",
    )
    _assert_untouched_block(
        intents, fence_created.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Expired lease.
    lease_ctx = _context(
        seeded_users,
        seeded_agent,
        key="c6a-dispatch-lease",
        now=1_000,
        lease_expires_at=1_100,
    )
    lease_created = _create_intent(intents, lease_ctx).record
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            lease_created,
            now=1_100,
            authority=lease_ctx["authority"],
            credential=lease_ctx["credential"],
        ),
        "lease_expired",
    )
    _assert_untouched_block(
        intents, lease_created.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Lifecycle version drift after intent creation.
    drift_ctx = _context(seeded_users, seeded_agent, key="c6a-dispatch-drift")
    drift_created = _create_intent(intents, drift_ctx).record
    _execute_sql(
        "UPDATE agent_run_lifecycle SET transition_seq = transition_seq + 1 "
        "WHERE run_id = ?",
        (drift_ctx["run"].run_id,),
    )
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            drift_created,
            authority=drift_ctx["authority"],
            credential=drift_ctx["credential"],
        ),
        "lifecycle_version_conflict",
    )
    _assert_untouched_block(
        intents, drift_created.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Claim became inactive.
    inactive_ctx = _context(
        seeded_users, seeded_agent, key="c6a-dispatch-inactive"
    )
    inactive_created = _create_intent(intents, inactive_ctx).record
    _execute_sql(
        "UPDATE agent_runs SET claim_state = 'released' WHERE id = ?",
        (inactive_ctx["run"].run_id,),
    )
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            inactive_created,
            authority=inactive_ctx["authority"],
            credential=inactive_ctx["credential"],
        ),
        "claim_not_active",
    )
    _assert_untouched_block(
        intents,
        inactive_created.operation_id,
        "recorded_not_dispatched",
        1,
        1,
    )


def test_dispatch_marker_commits_before_dispatch_and_survives_restart(
    intents,
    seeded_users,
    seeded_agent,
    monkeypatch,
    tmp_path,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    created = _create_intent(intents, ctx, now=1_010).record
    assert created.state == "recorded_not_dispatched"
    assert created.dispatch_started_at is None

    # Crash/restart before the dispatch marker: still recorded, never dispatched.
    before_path = tmp_path / "c6-before-marker.db"
    shutil.copyfile(Path(database.DB_PATH), before_path)
    original_path = Path(database.DB_PATH)
    monkeypatch.setattr(database, "DB_PATH", before_path)
    before = intents.get_operation_intent(created.operation_id)
    assert before.state == "recorded_not_dispatched"
    assert before.dispatch_started_at is None
    monkeypatch.setattr(database, "DB_PATH", original_path)

    dispatched = _mark_dispatch(
        intents,
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    )
    assert dispatched.applied is True
    assert dispatched.replayed is False
    assert dispatched.record.state == "side_effect_may_have_started"
    assert dispatched.record.version == 2
    assert dispatched.record.dispatch_started_at == 1_020
    assert dispatched.record.updated_at == 1_020
    assert (
        len(
            intents.list_operation_intent_events(created.operation_id)
        )
        == 2
    )

    # Crash/restart after marker commit: state is durable on disk and blocks replay.
    after_path = tmp_path / "c6-after-marker.db"
    shutil.copyfile(Path(database.DB_PATH), after_path)
    monkeypatch.setattr(database, "DB_PATH", after_path)
    after = intents.get_operation_intent(created.operation_id)
    assert after == dispatched.record
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            after,
            transition_id="dispatch-retry-after-restart",
            now=1_030,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "dispatch_already_started",
    )
    _assert_untouched_block(
        intents,
        created.operation_id,
        "side_effect_may_have_started",
        2,
        2,
    )


def test_audit_failure_rolls_back_dispatch_transition_and_remains_retryable(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    created = _create_intent(intents, ctx, now=1_010).record
    _execute_sql(
        f"""
        CREATE TRIGGER fail_c6a_dispatch_audit
        BEFORE INSERT ON {AUDIT_TABLE}
        WHEN NEW.event = 'agent_operation.dispatch.started'
        BEGIN
            SELECT RAISE(ABORT, 'dispatch audit failure');
        END
        """
    )
    with pytest.raises(Exception) as excinfo:
        _mark_dispatch(
            intents,
            created,
            transition_id="dispatch-1",
            now=1_020,
            authority=ctx["authority"],
            credential=ctx["credential"],
        )
    assert getattr(excinfo.value, "reason", None) is not None
    unchanged = _assert_untouched_block(
        intents,
        created.operation_id,
        "recorded_not_dispatched",
        1,
        1,
    )
    assert unchanged.dispatch_started_at is None

    _execute_sql("DROP TRIGGER fail_c6a_dispatch_audit")
    retried = _mark_dispatch(
        intents,
        unchanged,
        transition_id="dispatch-1",
        now=1_021,
        authority=ctx["authority"],
        credential=ctx["credential"],
    )
    assert retried.applied is True
    assert retried.replayed is False
    assert retried.record.state == "side_effect_may_have_started"
    assert retried.record.version == 2
    assert (
        len(
            intents.list_operation_intent_events(created.operation_id)
        )
        == 2
    )


# ---------------------------------------------------------------------------
# Ambiguity, blocked retries, lease/reassignment, and evil outcomes
# ---------------------------------------------------------------------------


def test_record_operation_outcome_allows_only_ambiguous_and_blocks_unsafe_retry(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent)
    created = _create_intent(intents, ctx, now=1_010).record
    operation_id = created.operation_id
    dispatched = _mark_dispatch(
        intents,
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record

    # A worker cannot invent a confirmed success/failure claim without evidence.
    _expect_reason(
        lambda: intents.record_operation_outcome(
            operation_id=dispatched.operation_id,
            outcome="confirmed_succeeded",
            expected_version=dispatched.version,
            transition_id="invented-success",
            reason="provider_ack_success",
            authority=ctx["authority"],
            credential=ctx["credential"],
            now=1_025,
        ),
        "verification_required",
    )
    _assert_untouched_block(
        intents, operation_id, "side_effect_may_have_started", 2, 2
    )

    ambiguous = _ambiguity(
        intents,
        dispatched,
        transition_id="outcome-1",
        now=1_030,
        reason="response_lost",
        authority=ctx["authority"],
        credential=ctx["credential"],
    )
    assert ambiguous.applied is True
    assert ambiguous.record.state == "ambiguous"
    assert ambiguous.record.version == 3
    assert ambiguous.record.completed_at is None
    assert ambiguous.record.reconciliation_reason == "response_lost"
    events = intents.list_operation_intent_events(operation_id)
    assert events[-1].event == "agent_operation.outcome.recorded"
    assert events[-1].from_state == "side_effect_may_have_started"
    assert events[-1].to_state == "ambiguous"
    assert len(events) == 3

    # Lost-response ambiguity must block every dispatch/outcome retry.
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            ambiguous.record,
            transition_id="dispatch-after-ambiguous",
            now=1_031,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "reconciliation_required",
    )
    _expect_reason(
        lambda: _ambiguity(
            intents,
            ambiguous.record,
            transition_id="outcome-after-ambiguous",
            now=1_032,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "reconciliation_required",
    )
    _assert_untouched_block(intents, operation_id, "ambiguous", 3, 3)

    escalated = intents.mark_operation_reconciliation_required(
        operation_id=operation_id,
        expected_version=3,
        transition_id="escalate-1",
        actor=_human(seeded_users, "admin"),
        now=1_040,
        reason="worker_interrupted",
    )
    assert escalated.applied is True
    assert escalated.record.state == "requires_reconciliation"
    assert escalated.record.version == 4
    events = intents.list_operation_intent_events(operation_id)
    assert len(events) == 4
    assert events[-1].event == "agent_operation.reconciliation.required"
    assert events[-1].actor_kind == "human"
    assert events[-1].actor_id == seeded_users["admin"]["id"]

    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            escalated.record,
            transition_id="dispatch-after-escalation",
            now=1_041,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "reconciliation_required",
    )
    _assert_untouched_block(
        intents, operation_id, "requires_reconciliation", 4, 4
    )


def test_lease_expiry_reassignment_and_new_worker_cannot_bypass_reconciliation(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(
        seeded_users,
        seeded_agent,
        key="c6a-lease-and-reassign",
        now=1_000,
        lease_expires_at=5_000,
    )
    created = _create_intent(intents, ctx, now=1_010).record
    operation_id = created.operation_id
    dispatched = _mark_dispatch(
        intents,
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    escalated = intents.mark_operation_reconciliation_required(
        operation_id=operation_id,
        expected_version=2,
        transition_id="lease-expiry-escalate",
        actor=_human(seeded_users, "admin"),
        now=5_000,
        reason="lease_expired",
    ).record
    assert escalated.state == "requires_reconciliation"

    # Old worker with expired lease cannot record/retry or revert state.
    _expect_reason_in(
        lambda: _ambiguity(
            intents,
            escalated,
            expected_version=3,
            transition_id="old-worker-after-expiry",
            now=5_001,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        {"reconciliation_required", "lease_expired"},
    )

    # C1d stale recovery expires the old claim; a replacement claim gets a new
    # run/fencing token but must not clear or adopt the old ambiguous intent.
    recovered = agent_run_service.recover_stale_claim(
        run_id=ctx["run"].run_id,
        actor_id=seeded_users["admin"]["id"],
        actor_role="admin",
        expected_fencing_token=ctx["run"].fencing_token,
        now=5_010,
    )
    assert recovered.claim_state == "expired"
    replacement = agent_run_service.claim_agent_run(
        card_id=ctx["card_id"],
        agent_id=ctx["agent_id"],
        requested_by=seeded_users["member"]["id"],
        idempotency_key="c6a-replacement-claim",
        now=5_020,
        lease_expires_at=9_000,
    )
    assert replacement.created is True
    assert replacement.run.run_id != ctx["run"].run_id
    assert replacement.run.fencing_token > ctx["run"].fencing_token

    # New worker credential and/or new claim cannot dispatch the old intent.
    new_authority = _authority()
    new_credential = _credential(
        new_authority,
        now=5_020,
        worker_id="worker-local-2",
    )
    _expect_reason_in(
        lambda: _mark_dispatch(
            intents,
            escalated,
            expected_version=3,
            transition_id="new-worker-bypass",
            now=5_030,
            authority=new_authority,
            credential=new_credential,
        ),
        {
            "reconciliation_required",
            "invalid_credential",
            "claim_not_active",
            "stale_fencing_token",
        },
    )
    _expect_reason_in(
        lambda: _mark_dispatch(
            intents,
            escalated,
            expected_version=3,
            transition_id="old-worker-inactive-claim",
            now=5_030,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        {
            "reconciliation_required",
            "claim_not_active",
            "lease_expired",
            "stale_fencing_token",
        },
    )
    _assert_untouched_block(
        intents, operation_id, "requires_reconciliation", 3, 3
    )

    # Reusing the old idempotency key with a new payload conflicts and leaves
    # the unresolved intent durably blocked.
    new_fp = _fingerprint(
        intents,
        ctx,
        parameters={"base_commit": "d" * 40},
    )
    _expect_reason_in(
        lambda: intents.create_operation_intent(
            operation_id="op-replacement",
            run_id=ctx["run"].run_id,
            operation_type="prepare_isolation",
            idempotency_key="operation-key-1",
            request_fingerprint=new_fp,
            expected_lifecycle_version=0,
            authority=new_authority,
            credential=new_credential,
            now=5_030,
        ),
        {
            "idempotency_conflict",
            "claim_not_active",
            "stale_fencing_token",
            "invalid_credential",
        },
    )
    _assert_untouched_block(
        intents, operation_id, "requires_reconciliation", 3, 3
    )


# ---------------------------------------------------------------------------
# Concurrency and restart durability
# ---------------------------------------------------------------------------


def test_concurrent_creation_and_dispatch_allow_one_winner(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent, key="c6a-concurrency")
    fingerprint = _fingerprint(intents, ctx)
    barrier = threading.Barrier(4)

    def attempt_create():
        barrier.wait(timeout=10)
        try:
            return (
                "ok",
                intents.create_operation_intent(
                    operation_id="op-race",
                    run_id=ctx["run"].run_id,
                    operation_type="prepare_isolation",
                    idempotency_key="operation-key-race",
                    request_fingerprint=fingerprint,
                    expected_lifecycle_version=ctx["lifecycle"].transition_seq,
                    authority=ctx["authority"],
                    credential=ctx["credential"],
                    now=1_010,
                ),
            )
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    with ThreadPoolExecutor(max_workers=4) as pool:
        outcomes = list(pool.map(lambda _: attempt_create(), range(4)))

    errors = [value for status, value in outcomes if status == "error"]
    assert errors == []
    results = [value for _, value in outcomes]
    assert sum(1 for result in results if result.applied) == 1
    assert sum(1 for result in results if result.replayed) == 3
    assert all(result.record == results[0].record for result in results)
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1

    record = results[0].record
    dispatch_barrier = threading.Barrier(2)

    def attempt_dispatch(transition_id: str):
        dispatch_barrier.wait(timeout=10)
        try:
            return (
                "ok",
                _mark_dispatch(
                    intents,
                    record,
                    transition_id=transition_id,
                    now=1_020,
                    authority=ctx["authority"],
                    credential=ctx["credential"],
                ),
            )
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        dispatch_outcomes = list(
            pool.map(attempt_dispatch, ["race-dispatch-a", "race-dispatch-b"])
        )

    winners = [
        value
        for status, value in dispatch_outcomes
        if status == "ok" and value.applied
    ]
    losers = [
        value for status, value in dispatch_outcomes if status == "error"
    ]
    assert len(winners) == 1
    assert len(losers) == 1
    assert getattr(losers[0], "reason", None) in {
        "operation_version_conflict",
        "dispatch_already_started",
    }
    final = intents.get_operation_intent("op-race")
    assert final.state == "side_effect_may_have_started"
    assert final.version == 2
    assert len(intents.list_operation_intent_events("op-race")) == 2


def test_restart_after_commit_replays_without_duplicate_records_or_audit(
    intents,
    seeded_users,
    seeded_agent,
    monkeypatch,
    tmp_path,
):
    _require_contract(intents)
    ctx = _context(seeded_users, seeded_agent, key="c6a-restart-replay")
    first = _create_intent(intents, ctx, now=1_010)
    path = tmp_path / "c6-restart.db"
    shutil.copyfile(Path(database.DB_PATH), path)
    monkeypatch.setattr(database, "DB_PATH", path)

    reloaded = intents.get_operation_intent(first.record.operation_id)
    assert reloaded == first.record
    replayed = _create_intent(intents, ctx, now=1_012)
    assert replayed.applied is False
    assert replayed.replayed is True
    assert replayed.record == first.record
    assert _scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1
    assert (
        len(
            intents.list_operation_intent_events(first.record.operation_id)
        )
        == 1
    )


# ---------------------------------------------------------------------------
# Reconciliation evidence, human review, idempotency, unavailable services
# ---------------------------------------------------------------------------


def _ambiguous_context(
    intents,
    seeded_users,
    seeded_agent,
    *,
    key: str = "c6a-ambiguous-key",
    operation_type: str = "push_branch",
):
    ctx = _context(seeded_users, seeded_agent, key=key)
    created = _create_intent(
        intents, ctx, operation_type=operation_type, now=1_010
    ).record
    dispatched = _mark_dispatch(
        intents,
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    ambiguous = _ambiguity(
        intents,
        dispatched,
        now=1_030,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert ambiguous.state == "ambiguous"
    return ctx, ambiguous


def test_read_only_reconciliation_resolves_ambiguous_and_is_idempotent(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx, ambiguous = _ambiguous_context(intents, seeded_users, seeded_agent)
    lifecycle_before = persistence.get_run_lifecycle_state(ctx["run"].run_id)
    card_before = database.get_card(ctx["card_id"])

    reconciled = _reconcile(
        intents,
        ambiguous,
        seeded_users,
        reconciliation_id="recon-1",
        outcome="confirmed_succeeded",
        external_id="provider-op-123",
        now=1_040,
        metadata={
            "source_kind": "provider_read_only_api",
            "http_status": 200,
        },
    )
    assert reconciled.applied is True
    assert reconciled.replayed is False
    record = reconciled.record
    assert record.state == "confirmed_succeeded"
    assert record.version == 4
    assert record.external_operation_id == "provider-op-123"
    assert record.completed_at == 1_040
    assert record.reconciliation_reason == "read_only_evidence"
    assert record.reconciliation_metadata == {
        "source_kind": "provider_read_only_api",
        "http_status": 200,
    }
    assert persistence.get_run_lifecycle_state(ctx["run"].run_id) == lifecycle_before
    assert database.get_card(ctx["card_id"]) == card_before

    events = intents.list_operation_intent_events(ambiguous.operation_id)
    assert len(events) == 4
    event = events[-1]
    assert event.event == "agent_operation.reconciled"
    assert event.event_id == "recon-1"
    assert event.from_state == "ambiguous"
    assert event.to_state == "confirmed_succeeded"
    assert event.actor_kind == "human"
    assert event.actor_id == seeded_users["member"]["id"]
    assert event.external_operation_id == "provider-op-123"
    assert event.metadata == {
        "source_kind": "provider_read_only_api",
        "http_status": 200,
    }
    assert "raw-provider-body" not in repr(event)

    replay_evidence = _verified_evidence(
        intents,
        ambiguous,
        external_id="provider-op-123",
        outcome="confirmed_succeeded",
        now=1_041,
    )
    replayed = _reconcile(
        intents,
        record,
        seeded_users,
        reconciliation_id="recon-1",
        outcome="confirmed_succeeded",
        external_id="provider-op-123",
        now=1_041,
        metadata={
            "source_kind": "provider_read_only_api",
            "http_status": 200,
        },
        evidence=replay_evidence,
        expected_version=ambiguous.version,
    )
    assert replayed.applied is False
    assert replayed.replayed is True
    assert replayed.record == record
    assert len(intents.list_operation_intent_events(ambiguous.operation_id)) == 4
    assert _scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 4


def test_reconciliation_rejects_unverified_invented_and_mismatched_evidence(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx, ambiguous = _ambiguous_context(
        intents, seeded_users, seeded_agent, key="c6a-evidence-reject"
    )
    operation_id = ambiguous.operation_id

    # Raw mapping / caller invented claim is not sealed evidence.
    _expect_reason(
        lambda: _reconcile(
            intents,
            ambiguous,
            seeded_users,
            evidence=_observation(ambiguous),
            now=1_040,
        ),
        "untrusted_evidence",
    )
    _assert_untouched_block(intents, operation_id, "ambiguous", 3, 3)

    authority = intents.ReconciliationEvidenceAuthority(max_age_seconds=10_000)
    _expect_reason(
        lambda: authority.verify_read_only_observation(
            intent=ambiguous,
            observation=_observation(
                ambiguous, source_kind="caller_invented_claim"
            ),
            now=1_040,
        ),
        "untrusted_evidence",
    )
    bad_read_only = _observation(ambiguous)
    bad_read_only["read_only"] = False
    _expect_reason(
        lambda: authority.verify_read_only_observation(
            intent=ambiguous,
            observation=bad_read_only,
            now=1_040,
        ),
        "untrusted_evidence",
    )
    mismatch = _observation(ambiguous)
    mismatch["request_fingerprint"] = "0" * 64
    _expect_reason(
        lambda: authority.verify_read_only_observation(
            intent=ambiguous,
            observation=mismatch,
            now=1_040,
        ),
        "evidence_mismatch",
    )
    _assert_untouched_block(intents, operation_id, "ambiguous", 3, 3)

    # Verified evidence for another operation cannot resolve this intent.
    other_ctx, other_ambiguous = _ambiguous_context(
        intents, seeded_users, seeded_agent, key="c6a-evidence-other"
    )
    other_evidence = _verified_evidence(
        intents,
        other_ambiguous,
        external_id="ext-other",
        now=1_040,
    )
    _expect_reason(
        lambda: _reconcile(
            intents,
            ambiguous,
            seeded_users,
            evidence=other_evidence,
            now=1_040,
        ),
        "evidence_mismatch",
    )
    _assert_untouched_block(intents, operation_id, "ambiguous", 3, 3)

    # Unavailable external read-only service/evidence fails closed, no writes.
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            reconciliation_id="recon-unavailable",
            actor=_human(seeded_users, "member"),
            evidence=None,
            now=1_040,
            reason="read_only_evidence",
        ),
        "reconciliation_unavailable",
    )
    _assert_untouched_block(intents, operation_id, "ambiguous", 3, 3)
    assert other_ctx["run"].run_id != ctx["run"].run_id


def test_reconciliation_idempotency_conflict_and_terminal_state_lock(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    _ctx, ambiguous = _ambiguous_context(
        intents, seeded_users, seeded_agent, key="c6a-recon-idempotency"
    )
    success = _reconcile(
        intents,
        ambiguous,
        seeded_users,
        reconciliation_id="recon-1",
        outcome="confirmed_succeeded",
        external_id="ext-1",
        now=1_040,
    ).record
    assert success.state == "confirmed_succeeded"
    events_after_success = len(
        intents.list_operation_intent_events(success.operation_id)
    )

    conflicting_evidence = _verified_evidence(
        intents,
        ambiguous,
        external_id="ext-1",
        outcome="confirmed_failed",
        now=1_041,
    )
    _expect_reason(
        lambda: _reconcile(
            intents,
            success,
            seeded_users,
            reconciliation_id="recon-1",
            outcome="confirmed_failed",
            external_id="ext-1",
            now=1_041,
            evidence=conflicting_evidence,
            expected_version=ambiguous.version,
        ),
        "idempotency_conflict",
    )
    assert intents.get_operation_intent(success.operation_id) == success
    assert (
        len(intents.list_operation_intent_events(success.operation_id))
        == events_after_success
    )

    # Terminal state cannot be reopened with a new reconciliation identity.
    new_evidence = _verified_evidence(
        intents,
        ambiguous,
        external_id="ext-2",
        outcome="confirmed_failed",
        now=1_042,
    )
    _expect_reason(
        lambda: _reconcile(
            intents,
            success,
            seeded_users,
            reconciliation_id="recon-2",
            outcome="confirmed_failed",
            external_id="ext-2",
            now=1_042,
            evidence=new_evidence,
        ),
        "terminal_state",
    )
    assert intents.get_operation_intent(success.operation_id) == success
    assert (
        len(intents.list_operation_intent_events(success.operation_id))
        == events_after_success
    )

    # Confirmed failure is also terminal and never auto-replays.
    failed_ctx, failed_ambiguous = _ambiguous_context(
        intents, seeded_users, seeded_agent, key="c6a-confirmed-failed"
    )
    failed = _reconcile(
        intents,
        failed_ambiguous,
        seeded_users,
        reconciliation_id="recon-failed",
        outcome="confirmed_failed",
        external_id="ext-failed",
        now=1_045,
    ).record
    assert failed.state == "confirmed_failed"
    assert failed.completed_at == 1_045
    _expect_reason(
        lambda: _mark_dispatch(
            intents,
            failed,
            transition_id="dispatch-after-terminal",
            now=1_046,
            authority=failed_ctx["authority"],
            credential=failed_ctx["credential"],
        ),
        "terminal_state",
    )


def test_destructive_cleanup_reconciliation_requires_human_review(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    ctx, ambiguous = _ambiguous_context(
        intents,
        seeded_users,
        seeded_agent,
        key="c6a-cleanup-human-review",
        operation_type="cleanup",
    )
    read_only = _verified_evidence(
        intents,
        ambiguous,
        external_id="cleanup-observation",
        outcome="confirmed_failed",
        now=1_040,
    )
    _expect_reason(
        lambda: _reconcile(
            intents,
            ambiguous,
            seeded_users,
            reconciliation_id="recon-cleanup-readonly",
            outcome="confirmed_failed",
            external_id="cleanup-observation",
            now=1_040,
            evidence=read_only,
            reason="read_only_evidence",
        ),
        "human_review_required",
    )
    _assert_untouched_block(intents, ambiguous.operation_id, "ambiguous", 3, 3)

    admin = _human(seeded_users, "admin")
    human_observation = {
        "source_kind": "human_review",
        "read_only": True,
        "operation_id": ambiguous.operation_id,
        "run_id": ambiguous.run_id,
        "operation_type": ambiguous.operation_type,
        "request_fingerprint": ambiguous.request_fingerprint,
        "external_operation_id": "cleanup-review-1",
        "observed_outcome": "confirmed_failed",
        "observed_at": 1_040,
        "reviewer_id": admin.actor_id,
    }
    evidence_authority = intents.ReconciliationEvidenceAuthority(
        max_age_seconds=10_000
    )
    human_evidence = evidence_authority.verify_human_review(
        intent=ambiguous,
        reviewer=admin,
        observation=human_observation,
        now=1_040,
    )
    reconciled = intents.reconcile_operation_intent(
        operation_id=ambiguous.operation_id,
        expected_version=ambiguous.version,
        reconciliation_id="recon-cleanup-human",
        actor=admin,
        evidence=human_evidence,
        now=1_040,
        reason="human_review_rejected",
        metadata={
            "source_kind": "human_review",
            "reviewer_id": admin.actor_id,
        },
    )
    assert reconciled.applied is True
    assert reconciled.record.state == "confirmed_failed"
    assert reconciled.record.external_operation_id == "cleanup-review-1"
    last = intents.list_operation_intent_events(ambiguous.operation_id)[-1]
    assert last.event == "agent_operation.reconciled"
    assert last.actor_kind == "human"
    assert last.actor_id == admin.actor_id
    assert ctx["run"].run_id == ambiguous.run_id


def test_sensitive_metadata_and_oversized_reconciliation_metadata_are_rejected(
    intents,
    seeded_users,
    seeded_agent,
):
    _require_contract(intents)
    _ctx, ambiguous = _ambiguous_context(
        intents, seeded_users, seeded_agent, key="c6a-sensitive-metadata"
    )
    evidence = _verified_evidence(
        intents,
        ambiguous,
        external_id="ext-metadata",
        now=1_040,
    )
    _expect_reason(
        lambda: _reconcile(
            intents,
            ambiguous,
            seeded_users,
            reconciliation_id="recon-sensitive-1",
            external_id="ext-metadata",
            metadata={"prompt": "raw prompt must not be stored"},
            evidence=evidence,
            now=1_040,
        ),
        "sensitive_metadata",
    )
    _expect_reason(
        lambda: _reconcile(
            intents,
            ambiguous,
            seeded_users,
            reconciliation_id="recon-sensitive-2",
            external_id="ext-metadata",
            metadata={"command": "git push origin main"},
            evidence=evidence,
            now=1_040,
        ),
        "sensitive_metadata",
    )
    _expect_reason(
        lambda: _reconcile(
            intents,
            ambiguous,
            seeded_users,
            reconciliation_id="recon-sensitive-3",
            external_id="ext-metadata",
            metadata={"source_kind": "x" * 2_000},
            evidence=evidence,
            now=1_040,
        ),
        "invalid_request",
    )
    _assert_untouched_block(intents, ambiguous.operation_id, "ambiguous", 3, 3)
    assert "raw prompt" not in str(_table_rows(INTENT_TABLE))
    assert "raw prompt" not in str(_table_rows(AUDIT_TABLE))


def _table_rows(table: str) -> list[dict]:
    connection = database.get_connection()
    try:
        return [
            dict(row)
            for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY 1"
            ).fetchall()
        ]
    finally:
        connection.close()
