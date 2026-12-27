"""C5a failing-first tests for Agent execution lifecycle persistence.

Design record: ``docs/adr/0009-agent-execution-lifecycle-persistence.md``.

The C5b lifecycle persistence module
(``app.agent_runs.lifecycle_persistence``) and schema do not exist in C5a.
Behavior tests load the proposed module lazily and fail with one explicit
missing-persistence assertion inside each test body rather than a collection
or import error. Schema/migration-parity tests fail with explicit missing
table/revision assertions. Only the autouse isolated temporary SQLite database
from ``tests/conftest.py`` and synthetic ``.test`` identities/credentials are
used. No real ``cards.db``, ``.env``, PostgreSQL, network, Docker, Git,
subprocess, LLM, or real agent accounts are used.
"""

from __future__ import annotations

import importlib
import re
import sqlite3
from pathlib import Path

import pytest

import database
from app.agent_runs import isolation, lifecycle, trust
from app.agent_runs import service as agent_run_service


ROOT = Path(__file__).resolve().parents[1]
PERSISTENCE_MODULE = "app.agent_runs.lifecycle_persistence"
MISSING_MESSAGE = (
    "C5b Agent execution lifecycle persistence is not implemented: "
    f"missing module {PERSISTENCE_MODULE}"
)

LIFECYCLE_TABLE = "agent_run_lifecycle"
TRANSITION_TABLE = "agent_run_lifecycle_transitions"
MIGRATION_REVISION = "0005_agent_lifecycle_persistence"
DOWN_REVISION = "0004_agent_runs"

EXPECTED_LIFECYCLE_COLUMNS = {
    "run_id",
    "card_id",
    "agent_id",
    "worker_id",
    "fencing_token",
    "state",
    "transition_seq",
    "last_transition_id",
    "last_reason",
    "requires_reconciliation",
    "recovery_required_at",
    "recovered_at",
    "created_at",
    "updated_at",
}

EXPECTED_TRANSITION_COLUMNS = {
    "run_id",
    "transition_seq",
    "transition_id",
    "from_state",
    "to_state",
    "reason",
    "event",
    "actor_kind",
    "actor_id",
    "worker_id",
    "requires_reconciliation",
    "created_at",
}

ALLOWED_LIFECYCLE_STATES = frozenset(
    {
        "claimed",
        "preparing",
        "prepared",
        "running",
        "testing",
        "delivery_pending",
        "delivered",
        "failed",
        "cancelled",
        "timed_out",
    }
)

ALLOWED_EVENTS = frozenset(
    {
        "agent_run.lifecycle.created",
        "agent_run.lifecycle.transitioned",
        "agent_run.lifecycle.recovered",
        "agent_run.lifecycle.reconciliation_required",
    }
)

ALLOWED_REASONS = frozenset(
    {
        "preparation_planned",
        "manual_cancellation",
        "worker_interrupted",
        "worker_failed",
        "worker_timeout",
        "delivery_complete",
        "existing_pr_reused",
        "no_changes",
        "tests_failed",
        "partial_changes",
        "branch_exists",
        "pull_request_conflict",
        "push_failed",
        "pull_request_failed",
        "delivery_outcome_ambiguous",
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
def persistence():
    try:
        return importlib.import_module(PERSISTENCE_MODULE)
    except ModuleNotFoundError as error:
        if error.name == PERSISTENCE_MODULE or PERSISTENCE_MODULE.startswith(
            f"{error.name}."
        ):
            return _MissingPersistence(MISSING_MESSAGE)
        raise


# ---------------------------------------------------------------------------
# Synthetic helpers (temporary SQLite only; fake identities only)
# ---------------------------------------------------------------------------


def _authority():
    return trust.WorkerIdentityAuthority(max_ttl_seconds=10_000)


def _credential(
    authority,
    *,
    scopes=ALL_SCOPES,
    now: int = 1_000,
    ttl_seconds: int = 4_500,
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
    title: str = "Ready card",
    description: str = "Human-approved synthetic description",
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
    key: str = "c5a-claim-key-1",
    now: int = 1_000,
    lease_expires_at: int = 5_000,
    title: str = "Ready card",
    description: str = "Human-approved synthetic description",
):
    card_id = _create_card(
        assignee_id=seeded_agent["id"],
        title=title,
        description=description,
    )
    claim = agent_run_service.claim_agent_run(
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=seeded_users["member"]["id"],
        idempotency_key=key,
        now=now,
        lease_expires_at=lease_expires_at,
    )
    return claim.run, card_id, seeded_agent["id"]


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


def _workspace(tmp_path):
    root = tmp_path / "ephemeral" / "run-workspace"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _app_root(tmp_path):
    root = tmp_path / "app-repo"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _build_preparation_plan(
    tmp_path,
    run,
    card_id: int,
    agent_id: int,
    authority,
    credential,
    *,
    now: int = 1_010,
):
    card = database.get_card(card_id)
    agent_user = database.get_user_by_id(agent_id)
    base_record = lifecycle.create_run_lifecycle(
        run=run,
        authority=authority,
        credential=credential,
        now=1_000,
    )
    return lifecycle.plan_run_preparation(
        base_record,
        run=run,
        card=card,
        agent_user=agent_user,
        authority=authority,
        credential=credential,
        now=now,
        workspace_root=_workspace(tmp_path),
        branch_name=f"agent/run-{run.run_id}/card-{card_id}",
        base_commit="b" * 40,
        container=_container(),
        limits=_limits(),
        network_policy=None,
        credential_bindings=(),
        app_root=_app_root(tmp_path),
    )


def _create_lifecycle(
    persistence_contract,
    run_id: int,
    authority,
    credential,
    *,
    now: int = 1_000,
):
    return persistence_contract.create_run_lifecycle_state(
        run_id=run_id,
        authority=authority,
        credential=credential,
        now=now,
    )


def _create_preparing(
    persistence_contract,
    tmp_path,
    run,
    card_id: int,
    agent_id: int,
    authority,
    credential,
    *,
    transition_id: str = "prep-1",
):
    _create_lifecycle(
        persistence_contract,
        run.run_id,
        authority,
        credential,
        now=1_000,
    )
    plan = _build_preparation_plan(
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
        now=1_010,
    )
    result = persistence_contract.apply_preparation_plan(
        run_id=run.run_id,
        plan=plan,
        expected_transition_seq=0,
        transition_id=transition_id,
        authority=authority,
        credential=credential,
        now=1_010,
    )
    assert result.applied is True
    assert result.replayed is False
    return result.record


def _apply(
    persistence_contract,
    run_id: int,
    target_state: str,
    *,
    expected_transition_seq: int,
    transition_id: str,
    authority,
    credential,
    now: int,
    reason=None,
):
    return persistence_contract.apply_run_lifecycle_transition(
        run_id=run_id,
        target_state=target_state,
        expected_transition_seq=expected_transition_seq,
        transition_id=transition_id,
        reason=reason,
        authority=authority,
        credential=credential,
        now=now,
    )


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
        ordered = sorted(
            (row[5], row[1]) for row in rows if row[5]
        )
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


def _table_rows(table: str) -> list[dict]:
    connection = database.get_connection()
    try:
        return [
            dict(row)
            for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY 1, 2"
            ).fetchall()
        ]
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


# ---------------------------------------------------------------------------
# Schema and migration/bootstrap parity design
# ---------------------------------------------------------------------------


def test_lifecycle_schema_is_additive_bounded_and_credential_free():
    tables = _table_names()
    assert {"agent_runs", "agent_run_events"} <= tables
    assert LIFECYCLE_TABLE in tables, (
        "C5b lifecycle persistence schema is not implemented: "
        f"missing table {LIFECYCLE_TABLE}"
    )
    assert TRANSITION_TABLE in tables, (
        "C5b lifecycle persistence schema is not implemented: "
        f"missing table {TRANSITION_TABLE}"
    )

    lifecycle_columns = _columns_for(LIFECYCLE_TABLE)
    transition_columns = _columns_for(TRANSITION_TABLE)

    assert EXPECTED_LIFECYCLE_COLUMNS <= lifecycle_columns
    assert EXPECTED_TRANSITION_COLUMNS <= transition_columns
    assert not (FORBIDDEN_COLUMNS & (lifecycle_columns | transition_columns))


def test_lifecycle_schema_enforces_keys_idempotency_and_recovery_columns():
    tables = _table_names()
    assert LIFECYCLE_TABLE in tables, (
        "C5b lifecycle persistence schema is not implemented: "
        f"missing table {LIFECYCLE_TABLE}"
    )
    assert TRANSITION_TABLE in tables, (
        "C5b lifecycle persistence schema is not implemented: "
        f"missing table {TRANSITION_TABLE}"
    )

    assert _pk_columns(LIFECYCLE_TABLE) == ["run_id"]
    assert _pk_columns(TRANSITION_TABLE) == [
        "run_id",
        "transition_seq",
    ]
    assert ("run_id", "agent_runs", "id") in _foreign_keys(LIFECYCLE_TABLE)
    assert ("card_id", "cards", "id") in _foreign_keys(LIFECYCLE_TABLE)
    assert ("agent_id", "users", "id") in _foreign_keys(LIFECYCLE_TABLE)
    assert ("run_id", LIFECYCLE_TABLE, "run_id") in _foreign_keys(
        TRANSITION_TABLE
    )

    transition_indexes = _index_shapes(TRANSITION_TABLE)
    assert (
        ("run_id", "transition_id"),
        True,
        True,
    ) in transition_indexes, (
        "C5b schema needs a partial unique idempotency index on "
        "(run_id, transition_id) WHERE transition_id IS NOT NULL"
    )

    lifecycle_columns = _columns_for(LIFECYCLE_TABLE)
    assert {
        "transition_seq",
        "requires_reconciliation",
        "recovery_required_at",
        "recovered_at",
    } <= lifecycle_columns


def test_migration_and_bootstrap_parity_contract_for_new_tables(
    tmp_path,
    monkeypatch,
):
    migration_dir = ROOT / "migrations" / "versions"
    revision_text = None
    for path in sorted(migration_dir.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        if f'revision: str = "{MIGRATION_REVISION}"' in text:
            revision_text = text
            break

    assert revision_text is not None, (
        "C5b migration is not implemented: missing Alembic revision "
        f"{MIGRATION_REVISION}"
    )
    assert re.search(
        rf'down_revision\s*:\s*[^=]+=\s*["\']{DOWN_REVISION}["\']',
        revision_text,
    ), (
        "C5b migration must revise "
        f"{DOWN_REVISION} without modifying existing revisions"
    )

    tables = _table_names()
    assert LIFECYCLE_TABLE in tables, (
        "C5b bootstrap schema is not implemented: "
        f"missing table {LIFECYCLE_TABLE}"
    )
    assert TRANSITION_TABLE in tables, (
        "C5b bootstrap schema is not implemented: "
        f"missing table {TRANSITION_TABLE}"
    )

    from alembic import command
    from alembic.config import Config

    migrated_path = tmp_path / "c5-migrated.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{migrated_path.as_posix()}",
    )
    command.upgrade(config, "head")

    bootstrap_path = Path(database.DB_PATH)
    for table in (LIFECYCLE_TABLE, TRANSITION_TABLE):
        assert _sqlite_schema_signature(
            bootstrap_path, table
        ) == _sqlite_schema_signature(migrated_path, table), (
            "SQLite bootstrap and Alembic-migrated schema must stay "
            f"signature-identical for {table}"
        )


# ---------------------------------------------------------------------------
# Initial creation and boundary revalidation
# ---------------------------------------------------------------------------


def test_create_lifecycle_persists_initial_claimed_state_and_single_audit_row(
    persistence,
    seeded_users,
    seeded_agent,
):
    run, _card_id, _agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-create-key",
    )
    authority = _authority()
    credential = _credential(authority)

    created = _create_lifecycle(
        persistence,
        run.run_id,
        authority,
        credential,
        now=1_000,
    )

    assert created.run_id == run.run_id
    assert created.card_id == run.card_id
    assert created.agent_id == run.agent_id
    assert created.worker_id == "worker-local-1"
    assert created.fencing_token == run.fencing_token
    assert created.state == "claimed"
    assert created.transition_seq == 0
    assert created.last_transition_id is None
    assert created.last_reason is None
    assert created.requires_reconciliation is False
    assert created.recovery_required_at is None
    assert created.recovered_at is None
    assert created.created_at == 1_000
    assert created.updated_at == 1_000

    fetched = persistence.get_run_lifecycle_state(run.run_id)
    assert fetched == created

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events) == 1
    creation_event = events[0]
    assert creation_event.run_id == run.run_id
    assert creation_event.transition_seq == 0
    assert creation_event.transition_id is None
    assert creation_event.from_state is None
    assert creation_event.to_state == "claimed"
    assert creation_event.reason is None
    assert creation_event.event == "agent_run.lifecycle.created"
    assert creation_event.actor_kind == "worker"
    assert creation_event.actor_id is None
    assert creation_event.worker_id == "worker-local-1"
    assert creation_event.requires_reconciliation is False
    assert creation_event.created_at == 1_000

    with pytest.raises(persistence.RunLifecycleAlreadyExistsError) as duplicate:
        _create_lifecycle(
            persistence,
            run.run_id,
            authority,
            credential,
            now=1_005,
        )
    assert duplicate.value.reason == "lifecycle_exists"
    assert persistence.get_run_lifecycle_state(run.run_id) == created
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 1


def test_initial_creation_fails_closed_on_scope_expired_lease_and_card_changes(
    persistence,
    seeded_users,
    seeded_agent,
):
    run, card_id, _agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-create-reject-key",
    )
    authority = _authority()

    wrong_scope = _credential(authority, scopes={"run.execute"})
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as scope:
        _create_lifecycle(
            persistence,
            run.run_id,
            authority,
            wrong_scope,
            now=1_000,
        )
    assert scope.value.reason == "insufficient_scope"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as expired:
        _create_lifecycle(
            persistence,
            run.run_id,
            authority,
            _credential(authority),
            now=5_000,
        )
    assert expired.value.reason == "lease_expired"

    assert persistence.get_run_lifecycle_state(run.run_id) is None

    _set_card_fields(card_id, status="in_progress")
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as not_ready:
        _create_lifecycle(
            persistence,
            run.run_id,
            authority,
            _credential(authority),
            now=1_000,
        )
    assert not_ready.value.reason == "card_not_ready"
    assert persistence.get_run_lifecycle_state(run.run_id) is None


# ---------------------------------------------------------------------------
# Transitions, CAS/versioning, competing requests, and idempotency
# ---------------------------------------------------------------------------


def test_valid_lifecycle_path_persists_monotonic_sequence_without_mutating_claim_or_card(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-valid-path-key",
    )
    authority = _authority()
    credential = _credential(authority)

    created = _create_lifecycle(
        persistence,
        run.run_id,
        authority,
        credential,
        now=1_000,
    )
    assert created.state == "claimed"
    assert created.transition_seq == 0

    plan = _build_preparation_plan(
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
        now=1_010,
    )
    preparing = persistence.apply_preparation_plan(
        run_id=run.run_id,
        plan=plan,
        expected_transition_seq=0,
        transition_id="prep-1",
        authority=authority,
        credential=credential,
        now=1_010,
    )
    assert preparing.record.state == "preparing"
    assert preparing.record.transition_seq == 1
    assert preparing.record.last_transition_id == "prep-1"
    assert preparing.record.last_reason == "preparation_planned"

    steps = (
        ("prepared", 1, "t-prepared", 1_020, None),
        ("running", 2, "t-running", 1_030, None),
        ("testing", 3, "t-testing", 1_040, None),
        ("delivery_pending", 4, "t-delivery-pending", 1_050, None),
        ("delivered", 5, "t-delivered", 1_060, "delivery_complete"),
    )
    current = preparing.record
    for target, expected_seq, transition_id, now, reason in steps:
        result = _apply(
            persistence,
            run.run_id,
            target,
            expected_transition_seq=expected_seq,
            transition_id=transition_id,
            authority=authority,
            credential=credential,
            now=now,
            reason=reason,
        )
        assert result.applied is True
        assert result.replayed is False
        current = result.record
        assert current.state == target
        assert current.transition_seq == expected_seq + 1
        assert current.last_transition_id == transition_id

    assert current.state == "delivered"
    assert current.transition_seq == 6
    assert current.requires_reconciliation is False

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert [event.transition_seq for event in events] == list(range(7))
    assert [event.transition_id for event in events] == [
        None,
        "prep-1",
        "t-prepared",
        "t-running",
        "t-testing",
        "t-delivery-pending",
        "t-delivered",
    ]
    assert [event.to_state for event in events] == [
        "claimed",
        "preparing",
        "prepared",
        "running",
        "testing",
        "delivery_pending",
        "delivered",
    ]

    assert database.get_card(card_id)["status"] == "ready"
    assert database.get_card(card_id)["assignee_id"] == agent_id
    assert _scalar(
        "SELECT claim_state FROM agent_runs WHERE id = ?",
        (run.run_id,),
    ) == "claimed"
    assert _scalar(
        "SELECT fencing_token FROM agent_runs WHERE id = ?",
        (run.run_id,),
    ) == run.fencing_token
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1
    assert _scalar(
        "SELECT COUNT(*) FROM agent_run_events WHERE run_id = ?",
        (run.run_id,),
    ) == 1


def test_invalid_preparation_skip_same_state_and_terminal_transitions_are_atomic(
    persistence,
    seeded_users,
    seeded_agent,
):
    run, _card_id, _agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-invalid-transitions-key",
    )
    authority = _authority()
    credential = _credential(authority)
    _create_lifecycle(
        persistence,
        run.run_id,
        authority,
        credential,
        now=1_000,
    )

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as prep:
        _apply(
            persistence,
            run.run_id,
            "preparing",
            expected_transition_seq=0,
            transition_id="bad-prep",
            authority=authority,
            credential=credential,
            now=1_010,
        )
    assert prep.value.reason == "preparation_plan_required"

    with pytest.raises(lifecycle.RunLifecycleTransitionError) as skipped:
        _apply(
            persistence,
            run.run_id,
            "running",
            expected_transition_seq=0,
            transition_id="bad-skip",
            authority=authority,
            credential=credential,
            now=1_010,
        )
    assert skipped.value.reason == "invalid_transition"

    with pytest.raises(lifecycle.RunLifecycleTransitionError) as same:
        _apply(
            persistence,
            run.run_id,
            "claimed",
            expected_transition_seq=0,
            transition_id="bad-same-state",
            authority=authority,
            credential=credential,
            now=1_010,
        )
    assert same.value.reason == "invalid_transition"

    unchanged = persistence.get_run_lifecycle_state(run.run_id)
    assert unchanged.state == "claimed"
    assert unchanged.transition_seq == 0
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 1

    failed = _apply(
        persistence,
        run.run_id,
        "failed",
        expected_transition_seq=0,
        transition_id="to-failed",
        authority=authority,
        credential=credential,
        now=1_100,
        reason="worker_failed",
    )
    assert failed.applied is True
    assert failed.record.state == "failed"
    assert failed.record.transition_seq == 1

    with pytest.raises(lifecycle.RunLifecycleTransitionError) as reopen:
        _apply(
            persistence,
            run.run_id,
            "timed_out",
            expected_transition_seq=1,
            transition_id="reopen-terminal",
            authority=authority,
            credential=credential,
            now=1_110,
        )
    assert reopen.value.reason == "terminal_state"
    terminal = persistence.get_run_lifecycle_state(run.run_id)
    assert terminal.state == "failed"
    assert terminal.transition_seq == 1
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2


def test_cas_version_conflict_and_competing_transitions_allow_one_winner(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-cas-key",
    )
    authority = _authority()
    credential = _credential(authority)
    preparing = _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )
    assert preparing.state == "preparing"
    assert preparing.transition_seq == 1

    with pytest.raises(persistence.RunLifecycleVersionConflictError) as stale:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=0,
            transition_id="stale-version",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert stale.value.reason == "lifecycle_version_conflict"
    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2

    winner = _apply(
        persistence,
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="winner",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert winner.applied is True
    assert winner.record.state == "prepared"
    assert winner.record.transition_seq == 2

    with pytest.raises(persistence.RunLifecycleVersionConflictError) as loser:
        _apply(
            persistence,
            run.run_id,
            "failed",
            expected_transition_seq=1,
            transition_id="loser",
            authority=authority,
            credential=credential,
            now=1_030,
            reason="worker_failed",
        )
    assert loser.value.reason == "lifecycle_version_conflict"

    assert persistence.get_run_lifecycle_state(run.run_id) == winner.record
    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events) == 3
    assert events[-1].transition_id == "winner"
    assert events[-1].transition_seq == 2


def test_idempotent_retry_returns_unchanged_record_and_target_conflict_is_rejected(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-idempotent-key",
    )
    authority = _authority()
    credential = _credential(authority)
    _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )

    first = _apply(
        persistence,
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="retry-id",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert first.applied is True
    assert first.replayed is False
    assert first.record.transition_seq == 2

    replay = _apply(
        persistence,
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="retry-id",
        authority=authority,
        credential=credential,
        now=1_025,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == first.record
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3

    with pytest.raises(
        persistence.RunLifecycleIdempotencyConflictError
    ) as conflict:
        _apply(
            persistence,
            run.run_id,
            "failed",
            expected_transition_seq=2,
            transition_id="retry-id",
            authority=authority,
            credential=credential,
            now=1_030,
            reason="worker_failed",
        )
    assert conflict.value.reason == "transition_id_conflict"
    assert persistence.get_run_lifecycle_state(run.run_id) == first.record
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3


# ---------------------------------------------------------------------------
# Stale fencing/lease, reassignment, and card-status changes
# ---------------------------------------------------------------------------


def test_stale_fencing_expired_lease_released_claim_and_missing_scope_rejected(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-boundary-key",
    )
    authority = _authority()
    credential = _credential(authority)
    preparing = _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )
    before = len(persistence.list_lifecycle_transition_events(run.run_id))

    execute_only = _credential(authority, scopes={"run.execute"})
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as scope:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="missing-scope",
            authority=authority,
            credential=execute_only,
            now=1_020,
        )
    assert scope.value.reason == "insufficient_scope"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as expired:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="expired-lease",
            authority=authority,
            credential=credential,
            now=5_000,
        )
    assert expired.value.reason == "lease_expired"

    _execute_sql(
        "UPDATE agent_runs SET claim_state = 'released' WHERE id = ?",
        (run.run_id,),
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as inactive:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="released-claim",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert inactive.value.reason == "claim_not_active"

    _execute_sql(
        """
        UPDATE agent_runs
        SET claim_state = 'claimed', fencing_token = ?
        WHERE id = ?
        """,
        (run.fencing_token + 100, run.run_id),
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as stale_fence:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="stale-fence",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert stale_fence.value.reason == "stale_fencing_token"

    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert (
        len(persistence.list_lifecycle_transition_events(run.run_id)) == before
    )


def test_reassignment_and_card_status_changes_fail_closed_before_write(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-reassign-key",
    )
    authority = _authority()
    credential = _credential(authority)
    preparing = _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )
    before = len(persistence.list_lifecycle_transition_events(run.run_id))

    _set_card_fields(card_id, status="in_progress")
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as status_changed:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="card-status-changed",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert status_changed.value.reason == "card_not_ready"

    _set_card_fields(card_id, status="ready", assignee_id=None)
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as missing:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="assignment-missing",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert missing.value.reason == "card_assignment_missing"

    _set_card_fields(
        card_id,
        assignee_id=seeded_users["member"]["id"],
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as mismatch:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="assignment-mismatch",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert mismatch.value.reason == "card_assignment_mismatch"

    _set_card_fields(card_id, assignee_id=agent_id)
    _execute_sql(
        "UPDATE users SET role = 'member' WHERE id = ?",
        (agent_id,),
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as bad_agent:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="agent-role-changed",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert bad_agent.value.reason == "agent_identity_invalid"

    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert (
        len(persistence.list_lifecycle_transition_events(run.run_id)) == before
    )


# ---------------------------------------------------------------------------
# Human cancellation, ambiguity/reconciliation, recovery/restart
# ---------------------------------------------------------------------------


def test_human_cancellation_requires_human_authority_and_is_idempotent(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-cancel-key",
    )
    authority = _authority()
    credential = _credential(authority)
    _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )

    bad_actor = lifecycle.HumanPrincipal(actor_id=agent_id, role="agent")
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as refused:
        persistence.cancel_run_lifecycle_state(
            run_id=run.run_id,
            actor=bad_actor,
            expected_transition_seq=1,
            transition_id="cancel-bad-actor",
            now=1_100,
        )
    assert refused.value.reason == "cancellation_authority_required"

    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as ambiguous:
        persistence.cancel_run_lifecycle_state(
            run_id=run.run_id,
            actor=member_actor,
            expected_transition_seq=1,
            transition_id="cancel-after-dispatch",
            now=1_100,
            delivery_effect_started=True,
        )
    assert ambiguous.value.reason == "delivery_outcome_ambiguous"
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2

    cancelled = persistence.cancel_run_lifecycle_state(
        run_id=run.run_id,
        actor=member_actor,
        expected_transition_seq=1,
        transition_id="cancel-1",
        now=1_100,
    )
    assert cancelled.applied is True
    assert cancelled.record.state == "cancelled"
    assert cancelled.record.transition_seq == 2
    assert cancelled.record.last_reason == "manual_cancellation"

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events) == 3
    assert events[-1].event == "agent_run.lifecycle.transitioned"
    assert events[-1].actor_kind == "human"
    assert events[-1].actor_id == seeded_users["member"]["id"]
    assert events[-1].reason == "manual_cancellation"

    replay = persistence.cancel_run_lifecycle_state(
        run_id=run.run_id,
        actor=member_actor,
        expected_transition_seq=1,
        transition_id="cancel-1",
        now=1_150,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == cancelled.record
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3

    with pytest.raises(lifecycle.RunLifecycleTransitionError) as terminal:
        _apply(
            persistence,
            run.run_id,
            "failed",
            expected_transition_seq=2,
            transition_id="after-cancel",
            authority=authority,
            credential=credential,
            now=1_160,
            reason="worker_failed",
        )
    assert terminal.value.reason == "terminal_state"


def test_ambiguous_external_outcome_requires_reconciliation_and_never_auto_replays(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-ambiguous-key",
    )
    authority = _authority()
    credential = _credential(authority)
    _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )

    ambiguous = _apply(
        persistence,
        run.run_id,
        "failed",
        expected_transition_seq=1,
        transition_id="ambiguous-1",
        authority=authority,
        credential=credential,
        now=1_020,
        reason="delivery_outcome_ambiguous",
    )
    assert ambiguous.applied is True
    record = ambiguous.record
    assert record.state == "failed"
    assert record.transition_seq == 2
    assert record.last_reason == "delivery_outcome_ambiguous"
    assert record.requires_reconciliation is True
    assert record.recovery_required_at == 1_020
    assert record.recovered_at is None

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events) == 3
    assert events[-1].event == "agent_run.lifecycle.reconciliation_required"
    assert events[-1].reason == "delivery_outcome_ambiguous"
    assert events[-1].requires_reconciliation is True
    assert events[-1].actor_kind == "worker"
    assert events[-1].worker_id == "worker-local-1"

    with pytest.raises(
        persistence.RunLifecycleReconciliationRequiredError
    ) as blocked:
        _apply(
            persistence,
            run.run_id,
            "timed_out",
            expected_transition_seq=2,
            transition_id="auto-retry-1",
            authority=authority,
            credential=credential,
            now=1_030,
            reason="worker_timeout",
        )
    assert blocked.value.reason == "reconciliation_required"

    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )
    with pytest.raises(
        persistence.RunLifecycleReconciliationRequiredError
    ) as cancel_blocked:
        persistence.cancel_run_lifecycle_state(
            run_id=run.run_id,
            actor=member_actor,
            expected_transition_seq=2,
            transition_id="cancel-ambiguous",
            now=1_035,
        )
    assert cancel_blocked.value.reason == "reconciliation_required"

    replay = _apply(
        persistence,
        run.run_id,
        "failed",
        expected_transition_seq=1,
        transition_id="ambiguous-1",
        authority=authority,
        credential=credential,
        now=1_040,
        reason="delivery_outcome_ambiguous",
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == ambiguous.record

    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1
    assert database.get_card(card_id)["status"] == "ready"


def test_recovery_requires_cleanup_scope_expired_lease_and_fence_with_timestamps(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-recovery-key",
    )
    authority = _authority()
    credential = _credential(authority)
    preparing = _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )
    assert preparing.transition_seq == 1

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as active:
        persistence.recover_interrupted_lifecycle(
            run_id=run.run_id,
            expected_transition_seq=1,
            transition_id="recover-too-early",
            authority=authority,
            credential=credential,
            now=4_000,
        )
    assert active.value.reason == "lease_active"

    no_cleanup = _credential(
        authority,
        scopes={"run.prepare", "run.execute"},
    )
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as scope:
        persistence.recover_interrupted_lifecycle(
            run_id=run.run_id,
            expected_transition_seq=1,
            transition_id="recover-no-scope",
            authority=authority,
            credential=no_cleanup,
            now=5_000,
        )
    assert scope.value.reason == "insufficient_scope"

    other_worker = _credential(
        authority,
        worker_id="worker-local-2",
    )
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as foreign:
        persistence.recover_interrupted_lifecycle(
            run_id=run.run_id,
            expected_transition_seq=1,
            transition_id="recover-other-worker",
            authority=authority,
            credential=other_worker,
            now=5_000,
        )
    assert foreign.value.reason == "invalid_credential"
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2

    recovered = persistence.recover_interrupted_lifecycle(
        run_id=run.run_id,
        expected_transition_seq=1,
        transition_id="recover-1",
        authority=authority,
        credential=credential,
        now=5_000,
        reason="worker_interrupted",
    )
    assert recovered.applied is True
    record = recovered.record
    assert record.state == "failed"
    assert record.transition_seq == 2
    assert record.last_reason == "worker_interrupted"
    assert record.requires_reconciliation is False
    assert record.recovery_required_at == 5_000
    assert record.recovered_at == 5_000

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events) == 3
    assert events[-1].event == "agent_run.lifecycle.recovered"
    assert events[-1].actor_kind == "recovery"
    assert events[-1].reason == "worker_interrupted"

    replay = persistence.recover_interrupted_lifecycle(
        run_id=run.run_id,
        expected_transition_seq=1,
        transition_id="recover-1",
        authority=authority,
        credential=credential,
        now=5_100,
        reason="worker_interrupted",
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == recovered.record

    with pytest.raises(lifecycle.RunLifecycleTransitionError) as terminal:
        _apply(
            persistence,
            run.run_id,
            "timed_out",
            expected_transition_seq=2,
            transition_id="after-recovery",
            authority=authority,
            credential=credential,
            now=5_200,
            reason="worker_timeout",
        )
    assert terminal.value.reason == "terminal_state"
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3

    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1
    assert _scalar(
        "SELECT claim_state FROM agent_runs WHERE id = ?",
        (run.run_id,),
    ) == "claimed"
    assert database.get_card(card_id)["status"] == "ready"


def test_recovery_with_started_delivery_effect_is_ambiguous_and_non_replayable(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-recovery-ambiguous-key",
    )
    authority = _authority()
    credential = _credential(authority)
    _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )

    recovered = persistence.recover_interrupted_lifecycle(
        run_id=run.run_id,
        expected_transition_seq=1,
        transition_id="recover-ambiguous",
        authority=authority,
        credential=credential,
        now=5_000,
        reason="worker_interrupted",
        delivery_effect_started=True,
    )
    assert recovered.applied is True
    record = recovered.record
    assert record.state == "failed"
    assert record.transition_seq == 2
    assert record.last_reason == "delivery_outcome_ambiguous"
    assert record.requires_reconciliation is True
    assert record.recovery_required_at == 5_000
    assert record.recovered_at == 5_000

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events) == 3
    assert events[-1].event == "agent_run.lifecycle.reconciliation_required"
    assert events[-1].actor_kind == "recovery"
    assert events[-1].reason == "delivery_outcome_ambiguous"
    assert events[-1].requires_reconciliation is True

    with pytest.raises(
        persistence.RunLifecycleReconciliationRequiredError
    ) as blocked:
        _apply(
            persistence,
            run.run_id,
            "timed_out",
            expected_transition_seq=2,
            transition_id="replay-after-recovery",
            authority=authority,
            credential=credential,
            now=5_100,
            reason="worker_timeout",
        )
    assert blocked.value.reason == "reconciliation_required"

    replay = persistence.recover_interrupted_lifecycle(
        run_id=run.run_id,
        expected_transition_seq=1,
        transition_id="recover-ambiguous",
        authority=authority,
        credential=credential,
        now=5_150,
        reason="worker_interrupted",
        delivery_effect_started=True,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == recovered.record
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1


def test_restart_reads_committed_state_and_continues_from_cas_version(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-restart-key",
    )
    authority = _authority()
    credential = _credential(authority)
    _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )
    committed = _apply(
        persistence,
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="persist-1",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert committed.record.state == "prepared"
    assert committed.record.transition_seq == 2

    # A fresh connection/read path sees only the committed database state.
    assert _scalar(
        "SELECT state FROM agent_run_lifecycle WHERE run_id = ?",
        (run.run_id,),
    ) == "prepared"
    assert _scalar(
        "SELECT transition_seq FROM agent_run_lifecycle WHERE run_id = ?",
        (run.run_id,),
    ) == 2
    fetched = persistence.get_run_lifecycle_state(run.run_id)
    assert fetched == committed.record
    assert fetched.last_transition_id == "persist-1"
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3

    continued = _apply(
        persistence,
        run.run_id,
        "running",
        expected_transition_seq=2,
        transition_id="after-restart",
        authority=authority,
        credential=credential,
        now=1_030,
    )
    assert continued.applied is True
    assert continued.record.state == "running"
    assert continued.record.transition_seq == 3
    assert continued.record.last_transition_id == "after-restart"


# ---------------------------------------------------------------------------
# Audit bounds/sanitization and rollback atomicity
# ---------------------------------------------------------------------------


def test_audit_rows_are_sanitized_bounded_and_written_only_on_commit(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    title_marker = "TOP-SECRET-CARD-TITLE-MARKER"
    description_marker = "SYNTHETIC-CARD-DESCRIPTION-MARKER"
    reason_marker = "TOP-SECRET-PROMPT-COMMAND-MARKER"
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-audit-key",
        title=title_marker,
        description=description_marker,
    )
    authority = _authority()
    credential = _credential(authority)
    preparing = _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )
    before_events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(before_events) == 2

    with pytest.raises(lifecycle.RunLifecycleValidationError) as free_text:
        _apply(
            persistence,
            run.run_id,
            "failed",
            expected_transition_seq=1,
            transition_id="free-text-reason",
            authority=authority,
            credential=credential,
            now=1_020,
            reason=reason_marker,
        )
    assert free_text.value.reason == "invalid_request"
    assert reason_marker not in str(free_text.value)

    with pytest.raises(lifecycle.RunLifecycleValidationError) as too_long:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="x" * 129,
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert too_long.value.reason == "invalid_request"

    with pytest.raises(lifecycle.RunLifecycleValidationError) as control:
        _apply(
            persistence,
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="bad\nid",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert control.value.reason == "invalid_request"

    with pytest.raises(lifecycle.RunLifecycleValidationError) as target:
        _apply(
            persistence,
            run.run_id,
            title_marker,
            expected_transition_seq=1,
            transition_id="invalid-target",
            authority=authority,
            credential=credential,
            now=1_020,
        )
    assert target.value.reason == "invalid_request"
    assert title_marker not in str(target.value)

    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert (
        len(persistence.list_lifecycle_transition_events(run.run_id)) == 2
    )

    valid = _apply(
        persistence,
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="valid-audit-1",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert valid.applied is True
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3

    lifecycle_rows = _table_rows(LIFECYCLE_TABLE)
    transition_rows = _table_rows(TRANSITION_TABLE)
    assert len(lifecycle_rows) == 1
    assert len(transition_rows) == 3

    serialized = repr((lifecycle_rows, transition_rows))
    for marker in (title_marker, description_marker, reason_marker):
        assert marker not in serialized
    assert "prompt" not in serialized.casefold()
    assert "command" not in serialized.casefold()

    for row in transition_rows:
        assert row["event"] in ALLOWED_EVENTS
        assert row["to_state"] in ALLOWED_LIFECYCLE_STATES
        assert row["from_state"] is None or (
            row["from_state"] in ALLOWED_LIFECYCLE_STATES
        )
        assert row["reason"] is None or row["reason"] in ALLOWED_REASONS
        assert row["actor_kind"] in {"worker", "human", "recovery"}
        assert row["transition_id"] is None or (
            1 <= len(row["transition_id"]) <= 128
        )
        assert row["worker_id"] is None or len(row["worker_id"]) <= 128
        assert row["requires_reconciliation"] in (0, 1)
    assert len(lifecycle_rows[0]["last_reason"] or "") <= 128


def test_audit_insert_failure_rolls_back_state_and_sequence_atomically(
    persistence,
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5a-rollback-key",
    )
    authority = _authority()
    credential = _credential(authority)
    preparing = _create_preparing(
        persistence,
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
    )
    before = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(before) == 2

    _execute_sql(
        """
        CREATE TRIGGER c5a_force_audit_failure
        BEFORE INSERT ON agent_run_lifecycle_transitions
        WHEN NEW.transition_id = 'force-audit-failure'
        BEGIN
            SELECT RAISE(ABORT, 'forced audit failure');
        END
        """
    )
    try:
        with pytest.raises(persistence.RunLifecyclePersistenceError) as failed:
            _apply(
                persistence,
                run.run_id,
                "prepared",
                expected_transition_seq=1,
                transition_id="force-audit-failure",
                authority=authority,
                credential=credential,
                now=1_020,
            )
        assert failed.value.reason == "persistence_failure"
    finally:
        _execute_sql("DROP TRIGGER IF EXISTS c5a_force_audit_failure")

    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2

    # The failed attempt wrote nothing, so the same transition ID can commit.
    retried = _apply(
        persistence,
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="force-audit-failure",
        authority=authority,
        credential=credential,
        now=1_025,
    )
    assert retried.applied is True
    assert retried.replayed is False
    assert retried.record.state == "prepared"
    assert retried.record.transition_seq == 2
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3
