"""C5c-1 focused validation for Agent lifecycle persistence hardening.

Exercises concurrency, idempotency, fencing/lease safety, crash/restart
recovery, and audit/schema invariants of
``app.agent_runs.lifecycle_persistence`` using only the autouse isolated
temporary SQLite database from ``tests/conftest.py``, separate real DB-API
connections, deterministic ``threading.Barrier`` contention, synthetic
identities, and in-process fake Worker credentials. No application code,
schema, migration, configuration, real ``cards.db``, ``.env``, PostgreSQL,
network, Docker, Git, subprocess, or real Agent/LLM execution is touched.
"""

from __future__ import annotations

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
MIGRATION_REVISION = "0005_agent_lifecycle_persistence"
HEAD_REVISION = "0007_agent_operation_intent_hardening"

LIFECYCLE_TABLE = persistence.LIFECYCLE_TABLE
TRANSITION_TABLE = persistence.LIFECYCLE_TRANSITION_TABLE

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

ALLOWED_LIFECYCLE_STATES = frozenset(lifecycle.RUN_LIFECYCLE_STATES)
ALLOWED_EVENTS = frozenset(
    {
        persistence.LIFECYCLE_EVENT_CREATED,
        persistence.LIFECYCLE_EVENT_RECOVERED,
        persistence.LIFECYCLE_EVENT_RECONCILIATION_REQUIRED,
        persistence.LIFECYCLE_EVENT_TRANSITIONED,
    }
)
ALLOWED_REASONS = frozenset(persistence.LIFECYCLE_REASON_CODES)
ALLOWED_ACTOR_KINDS = frozenset({"worker", "human", "recovery"})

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


# ---------------------------------------------------------------------------
# Synthetic helpers (temporary SQLite only; fake identities only)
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
    key: str = "c5c1-claim-key-1",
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


def _workspace(tmp_path, run_id: int):
    root = tmp_path / "ephemeral" / f"run-workspace-{run_id}"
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
        workspace_root=_workspace(tmp_path, run.run_id),
        branch_name=f"agent/run-{run.run_id}/card-{card_id}",
        base_commit="b" * 40,
        container=_container(),
        limits=_limits(),
        network_policy=None,
        credential_bindings=(),
        app_root=_app_root(tmp_path),
    )


def _create_preparing(
    tmp_path,
    run,
    card_id: int,
    agent_id: int,
    authority,
    credential,
    *,
    transition_id: str = "prep-1",
    now: int = 1_000,
):
    persistence.create_run_lifecycle_state(
        run_id=run.run_id,
        authority=authority,
        credential=credential,
        now=now,
    )
    plan = _build_preparation_plan(
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
        now=now + 10,
    )
    result = persistence.apply_preparation_plan(
        run_id=run.run_id,
        plan=plan,
        expected_transition_seq=0,
        transition_id=transition_id,
        authority=authority,
        credential=credential,
        now=now + 10,
    )
    assert result.applied is True
    assert result.replayed is False
    assert result.record.state == "preparing"
    assert result.record.transition_seq == 1
    return result.record


def _preparing_run(
    seeded_users,
    seeded_agent,
    tmp_path,
    *,
    key: str,
    title: str = "Ready card",
    description: str = "Human-approved synthetic description",
    now: int = 1_000,
    lease_expires_at: int = 5_000,
    transition_id: str = "prep-1",
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key=key,
        now=now,
        lease_expires_at=lease_expires_at,
        title=title,
        description=description,
    )
    authority = _authority()
    credential = _credential(authority, now=now)
    record = _create_preparing(
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
        transition_id=transition_id,
        now=now,
    )
    return run, card_id, agent_id, authority, credential, record


def _apply(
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
    return persistence.apply_run_lifecycle_transition(
        run_id=run_id,
        target_state=target_state,
        expected_transition_seq=expected_transition_seq,
        transition_id=transition_id,
        reason=reason,
        authority=authority,
        credential=credential,
        now=now,
    )


def _cancel(
    run_id: int,
    actor,
    *,
    expected_transition_seq: int,
    transition_id: str,
    now: int,
    delivery_effect_started: bool = False,
):
    return persistence.cancel_run_lifecycle_state(
        run_id=run_id,
        actor=actor,
        expected_transition_seq=expected_transition_seq,
        transition_id=transition_id,
        now=now,
        delivery_effect_started=delivery_effect_started,
    )


def _recover(
    run_id: int,
    *,
    expected_transition_seq: int,
    transition_id: str,
    authority,
    credential,
    now: int,
    target_state: str = "failed",
    reason: str = "worker_interrupted",
    delivery_effect_started: bool = False,
):
    return persistence.recover_interrupted_lifecycle(
        run_id=run_id,
        expected_transition_seq=expected_transition_seq,
        transition_id=transition_id,
        authority=authority,
        credential=credential,
        now=now,
        target_state=target_state,
        reason=reason,
        delivery_effect_started=delivery_effect_started,
    )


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


def _rows(sql: str, params=()) -> list[dict]:
    connection = database.get_connection()
    try:
        return [dict(row) for row in connection.execute(sql, params).fetchall()]
    finally:
        connection.close()


def _all_table_rows(table: str) -> list[dict]:
    return _rows(f"SELECT * FROM {table} ORDER BY 1, 2")


def _set_card_fields(card_id: int, **fields) -> None:
    def update(row: dict) -> dict:
        updated = dict(row)
        updated.update(fields)
        return updated

    assert database.update_card(card_id, update) is not None


def _columns_for(table: str) -> set[str]:
    connection = database.get_connection()
    try:
        return {
            row[1]
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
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
        for row in connection.execute(f"PRAGMA index_list({table})").fetchall():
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


def _expect_integrity_error(sql: str, params=(), *, label: str = "") -> None:
    connection = database.get_connection()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(sql, params)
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
        for row in connection.execute(f'PRAGMA index_list("{table}")').fetchall():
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


# ---------------------------------------------------------------------------
# Concurrency: one winner, deterministic rejection, no lost/duplicate writes
# ---------------------------------------------------------------------------


def test_concurrent_identical_retries_commit_once_and_replay_on_distinct_connections(
    seeded_users,
    seeded_agent,
    tmp_path,
    monkeypatch,
):
    run, _card_id, _agent_id, authority, credential, preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-concurrent-identical",
    )
    assert preparing.transition_seq == 1

    opened: list[tuple[int, object]] = []
    opened_lock = threading.Lock()
    real_get_connection = database.get_connection

    def tracking_get_connection():
        connection = real_get_connection()
        with opened_lock:
            opened.append((threading.get_ident(), connection))
        return connection

    monkeypatch.setattr(database, "get_connection", tracking_get_connection)

    barrier = threading.Barrier(2)

    def attempt(label: str):
        thread_id = threading.get_ident()
        barrier.wait(timeout=10)
        result = _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="same-retry",
            authority=authority,
            credential=credential,
            now=1_020,
        )
        return label, thread_id, result

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(attempt, "worker-a"),
            pool.submit(attempt, "worker-b"),
        ]
        outcomes = [future.result(timeout=20) for future in futures]

    assert {outcome[2].applied for outcome in outcomes} == {True, False}
    assert {outcome[2].replayed for outcome in outcomes} == {False, True}
    committed = [outcome[2].record for outcome in outcomes if outcome[2].applied][0]
    replayed = [outcome[2].record for outcome in outcomes if outcome[2].replayed][0]
    assert committed == replayed
    assert committed.state == "prepared"
    assert committed.transition_seq == 2
    assert committed.last_transition_id == "same-retry"

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert [event.transition_seq for event in events] == [0, 1, 2]
    assert events[-1].transition_id == "same-retry"
    assert events[-1].event == persistence.LIFECYCLE_EVENT_TRANSITIONED
    assert _scalar(
        "SELECT COUNT(*) FROM agent_run_lifecycle_transitions WHERE run_id = ?",
        (run.run_id,),
    ) == 3
    assert _scalar(
        "SELECT COUNT(*) FROM agent_run_lifecycle WHERE run_id = ?",
        (run.run_id,),
    ) == 1

    worker_thread_ids = {outcome[1] for outcome in outcomes}
    recorded = [
        (thread_id, connection)
        for thread_id, connection in opened
        if thread_id in worker_thread_ids
    ]
    assert {thread_id for thread_id, _ in recorded} == worker_thread_ids
    assert len({id(connection) for _, connection in recorded}) == len(recorded)
    assert len(recorded) >= 2

    first_reader = database.get_connection()
    second_reader = database.get_connection()
    try:
        assert first_reader is not second_reader
        for reader in (first_reader, second_reader):
            row = reader.execute(
                """
                SELECT state, transition_seq, last_transition_id
                FROM agent_run_lifecycle
                WHERE run_id = ?
                """,
                (run.run_id,),
            ).fetchone()
            assert tuple(row) == ("prepared", 2, "same-retry")
            event_count = reader.execute(
                """
                SELECT COUNT(*)
                FROM agent_run_lifecycle_transitions
                WHERE run_id = ?
                """,
                (run.run_id,),
            ).fetchone()[0]
            assert event_count == 3
    finally:
        first_reader.close()
        second_reader.close()

    assert persistence.get_run_lifecycle_state(run.run_id) == committed


def test_concurrent_same_expected_version_transitions_allow_one_winner_without_partial_audit(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, _agent_id, authority, credential, preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-concurrent-cas",
    )
    assert preparing.transition_seq == 1

    with pytest.raises(persistence.RunLifecycleVersionConflictError) as stale:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=0,
            transition_id="stale-before-race",
            authority=authority,
            credential=credential,
            now=1_015,
        )
    assert stale.value.reason == "lifecycle_version_conflict"
    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2

    barrier = threading.Barrier(2)

    def attempt(transition_id: str):
        barrier.wait(timeout=10)
        try:
            result = _apply(
                run.run_id,
                "failed",
                expected_transition_seq=1,
                transition_id=transition_id,
                reason="worker_failed",
                authority=authority,
                credential=credential,
                now=1_020,
            )
            return ("applied", result)
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("rejected", error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(attempt, "race-a"),
            pool.submit(attempt, "race-b"),
        ]
        outcomes = [future.result(timeout=20) for future in futures]

    winners = [outcome[1] for outcome in outcomes if outcome[0] == "applied"]
    rejections = [outcome[1] for outcome in outcomes if outcome[0] == "rejected"]
    assert len(winners) == 1
    assert len(rejections) == 1
    winner = winners[0]
    rejection = rejections[0]
    assert winner.applied is True
    assert winner.replayed is False
    assert winner.record.state == "failed"
    assert winner.record.transition_seq == 2
    assert winner.record.last_transition_id in {"race-a", "race-b"}
    assert isinstance(rejection, lifecycle.RunLifecycleTransitionError)
    assert rejection.reason == "terminal_state"

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events) == 3
    assert [event.transition_seq for event in events] == [0, 1, 2]
    assert events[-1].transition_id == winner.record.last_transition_id
    loser_id = (
        "race-b" if winner.record.last_transition_id == "race-a" else "race-a"
    )
    assert all(event.transition_id != loser_id for event in events)
    assert all(
        event.transition_id != "stale-before-race" for event in events
    )

    raw_rows = _all_table_rows(LIFECYCLE_TABLE)
    assert len(raw_rows) == 1
    assert raw_rows[0]["state"] == "failed"
    assert raw_rows[0]["transition_seq"] == 2
    assert raw_rows[0]["last_transition_id"] == winner.record.last_transition_id

    third_reader = database.get_connection()
    try:
        lifecycle_row = third_reader.execute(
            """
            SELECT state, transition_seq, last_transition_id
            FROM agent_run_lifecycle
            WHERE run_id = ?
            """,
            (run.run_id,),
        ).fetchone()
        transition_rows = third_reader.execute(
            """
            SELECT transition_seq, transition_id
            FROM agent_run_lifecycle_transitions
            WHERE run_id = ?
            ORDER BY transition_seq
            """,
            (run.run_id,),
        ).fetchall()
    finally:
        third_reader.close()
    assert tuple(lifecycle_row) == (
        "failed",
        2,
        winner.record.last_transition_id,
    )
    assert [tuple(row) for row in transition_rows] == [
        (0, None),
        (1, "prep-1"),
        (2, winner.record.last_transition_id),
    ]
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1
    assert database.get_card(card_id)["status"] == "ready"
    assert _scalar(
        "SELECT claim_state FROM agent_runs WHERE id = ?",
        (run.run_id,),
    ) == "claimed"


# ---------------------------------------------------------------------------
# Idempotency semantics and documented gaps
# ---------------------------------------------------------------------------


def test_exact_retry_returns_committed_record_and_rejects_target_or_kind_conflicts(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, _card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-idempotency",
    )
    first = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="idempotent-1",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert first.applied is True
    assert first.replayed is False
    assert first.record.transition_seq == 2
    events_before = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events_before) == 3

    # Even a stale expected version and a later timestamp replay the committed
    # current record without touching the row or appending audit.
    replay = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="idempotent-1",
        authority=authority,
        credential=credential,
        now=6_000,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == first.record
    assert persistence.get_run_lifecycle_state(run.run_id) == first.record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_before

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as target:
        _apply(
            run.run_id,
            "failed",
            expected_transition_seq=2,
            transition_id="idempotent-1",
            reason="worker_failed",
            authority=authority,
            credential=credential,
            now=1_030,
        )
    assert target.value.reason == "transition_id_conflict"

    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )
    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as kind:
        _cancel(
            run.run_id,
            member_actor,
            expected_transition_seq=2,
            transition_id="idempotent-1",
            now=1_035,
        )
    assert kind.value.reason == "transition_id_conflict"

    assert persistence.get_run_lifecycle_state(run.run_id) == first.record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_before


def test_retry_after_later_state_changes_follows_current_record_contract(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, _card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-idempotency-later",
    )
    first = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="first-transition",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    second = _apply(
        run.run_id,
        "running",
        expected_transition_seq=2,
        transition_id="second-transition",
        authority=authority,
        credential=credential,
        now=1_030,
    )
    terminal = _apply(
        run.run_id,
        "failed",
        expected_transition_seq=3,
        transition_id="terminal-transition",
        reason="worker_failed",
        authority=authority,
        credential=credential,
        now=1_040,
    )
    assert first.applied is True
    assert second.applied is True
    assert terminal.applied is True
    assert terminal.record.state == "failed"
    assert terminal.record.transition_seq == 4
    events_before = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events_before) == 5

    # Replaying an older transition returns the current committed record (not
    # the historical snapshot), with no sequence increment or audit append.
    replay = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="first-transition",
        authority=authority,
        credential=credential,
        now=1_050,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == terminal.record
    assert replay.record != first.record
    assert persistence.get_run_lifecycle_state(run.run_id) == terminal.record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_before

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as conflict:
        _apply(
            run.run_id,
            "timed_out",
            expected_transition_seq=4,
            transition_id="first-transition",
            reason="worker_timeout",
            authority=authority,
            credential=credential,
            now=1_060,
        )
    assert conflict.value.reason == "transition_id_conflict"
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 5


def test_same_transition_id_with_different_reason_payload_is_rejected(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, _card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-idempotency-payload",
    )
    first = _apply(
        run.run_id,
        "failed",
        expected_transition_seq=1,
        transition_id="payload-bound-transition",
        reason="worker_failed",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert first.applied is True
    assert first.record.last_reason == "worker_failed"
    events_before = persistence.list_lifecycle_transition_events(run.run_id)

    replay = _apply(
        run.run_id,
        "failed",
        expected_transition_seq=1,
        transition_id="payload-bound-transition",
        reason="worker_failed",
        authority=authority,
        credential=credential,
        now=1_022,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == first.record

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as conflict:
        _apply(
            run.run_id,
            "failed",
            expected_transition_seq=1,
            transition_id="payload-bound-transition",
            reason="worker_timeout",
            authority=authority,
            credential=credential,
            now=1_025,
        )
    assert conflict.value.reason == "transition_id_conflict"
    assert persistence.get_run_lifecycle_state(run.run_id) == first.record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_before


def test_cancellation_replay_binds_original_actor_and_rejects_other_actor(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, _card_id, _agent_id, _authority_value, _credential_value, _preparing = (
        _preparing_run(
            seeded_users,
            seeded_agent,
            tmp_path,
            key="c5c2-cancel-actor",
        )
    )
    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )
    admin_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["admin"]["id"],
        role="admin",
    )
    assert member_actor.actor_id != admin_actor.actor_id

    cancelled = _cancel(
        run.run_id,
        member_actor,
        expected_transition_seq=1,
        transition_id="cancel-actor-bound",
        now=1_100,
    )
    assert cancelled.applied is True
    record = cancelled.record
    events_before = persistence.list_lifecycle_transition_events(run.run_id)

    replay = _cancel(
        run.run_id,
        member_actor,
        expected_transition_seq=1,
        transition_id="cancel-actor-bound",
        now=1_150,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_before

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as conflict:
        _cancel(
            run.run_id,
            admin_actor,
            expected_transition_seq=1,
            transition_id="cancel-actor-bound",
            now=1_160,
        )
    assert conflict.value.reason == "transition_id_conflict"
    assert persistence.get_run_lifecycle_state(run.run_id) == record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_before


def test_recovery_replay_binds_reason_target_and_delivery_effect_flag(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, _card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c2-recovery-payload",
    )
    recovered = _recover(
        run.run_id,
        expected_transition_seq=1,
        transition_id="recovery-payload-bound",
        authority=authority,
        credential=credential,
        now=5_000,
        target_state="failed",
        reason="worker_interrupted",
    )
    assert recovered.applied is True
    record = recovered.record
    events_before = persistence.list_lifecycle_transition_events(run.run_id)

    replay = _recover(
        run.run_id,
        expected_transition_seq=1,
        transition_id="recovery-payload-bound",
        authority=authority,
        credential=credential,
        now=5_050,
        target_state="failed",
        reason="worker_interrupted",
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == record

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as reason_conflict:
        _recover(
            run.run_id,
            expected_transition_seq=1,
            transition_id="recovery-payload-bound",
            authority=authority,
            credential=credential,
            now=5_060,
            target_state="failed",
            reason="worker_timeout",
        )
    assert reason_conflict.value.reason == "transition_id_conflict"

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as target_conflict:
        _recover(
            run.run_id,
            expected_transition_seq=1,
            transition_id="recovery-payload-bound",
            authority=authority,
            credential=credential,
            now=5_070,
            target_state="timed_out",
            reason="worker_interrupted",
        )
    assert target_conflict.value.reason == "transition_id_conflict"

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as effect_conflict:
        _recover(
            run.run_id,
            expected_transition_seq=1,
            transition_id="recovery-payload-bound",
            authority=authority,
            credential=credential,
            now=5_080,
            target_state="failed",
            reason="worker_interrupted",
            delivery_effect_started=True,
        )
    assert effect_conflict.value.reason == "transition_id_conflict"
    assert persistence.get_run_lifecycle_state(run.run_id) == record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_before


def test_exact_retries_after_restart_and_later_transitions_remain_idempotent(
    seeded_users,
    seeded_agent,
    tmp_path,
    monkeypatch,
):
    prep_run, prep_card_id, prep_agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5c2-restart-prep",
    )
    authority = _authority()
    credential = _credential(authority, now=1_000)
    persistence.create_run_lifecycle_state(
        run_id=prep_run.run_id,
        authority=authority,
        credential=credential,
        now=1_000,
    )
    plan = _build_preparation_plan(
        tmp_path,
        prep_run,
        prep_card_id,
        prep_agent_id,
        authority,
        credential,
        now=1_010,
    )
    prep = persistence.apply_preparation_plan(
        run_id=prep_run.run_id,
        plan=plan,
        expected_transition_seq=0,
        transition_id="restart-prep",
        authority=authority,
        credential=credential,
        now=1_010,
    )
    assert prep.applied is True
    prepared = _apply(
        prep_run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="restart-prepared",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert prepared.applied is True
    prepared_record = prepared.record
    prep_events = persistence.list_lifecycle_transition_events(prep_run.run_id)

    cancel_run, _c2, _a2, _auth2, _cred2, _prep2 = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c2-restart-cancel",
    )
    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )
    cancelled = _cancel(
        cancel_run.run_id,
        member_actor,
        expected_transition_seq=1,
        transition_id="restart-cancel",
        now=1_100,
    )
    assert cancelled.applied is True
    cancel_record = cancelled.record
    cancel_events = persistence.list_lifecycle_transition_events(cancel_run.run_id)

    recover_run, _c3, _a3, auth3, cred3, _prep3 = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c2-restart-recover",
    )
    recovered = _recover(
        recover_run.run_id,
        expected_transition_seq=1,
        transition_id="restart-recover",
        authority=auth3,
        credential=cred3,
        now=5_000,
        target_state="timed_out",
        reason="worker_timeout",
    )
    assert recovered.applied is True
    recover_record = recovered.record
    recover_events = persistence.list_lifecycle_transition_events(recover_run.run_id)

    original_path = Path(database.DB_PATH)
    restarted_path = tmp_path / "c5c2-restarted.db"
    shutil.copy2(original_path, restarted_path)
    monkeypatch.setattr(database, "DB_PATH", restarted_path)

    restarted_authority = _authority()
    restarted_credential = _credential(
        restarted_authority,
        worker_id="worker-local-1",
        now=1_000,
    )

    prep_replay = persistence.apply_preparation_plan(
        run_id=prep_run.run_id,
        plan=plan,
        expected_transition_seq=0,
        transition_id="restart-prep",
        authority=restarted_authority,
        credential=restarted_credential,
        now=6_000,
    )
    assert prep_replay.applied is False
    assert prep_replay.replayed is True
    assert prep_replay.record == prepared_record
    assert persistence.list_lifecycle_transition_events(prep_run.run_id) == prep_events

    cancel_replay = _cancel(
        cancel_run.run_id,
        member_actor,
        expected_transition_seq=1,
        transition_id="restart-cancel",
        now=6_000,
    )
    assert cancel_replay.applied is False
    assert cancel_replay.replayed is True
    assert cancel_replay.record == cancel_record
    assert persistence.list_lifecycle_transition_events(cancel_run.run_id) == cancel_events

    recover_replay = _recover(
        recover_run.run_id,
        expected_transition_seq=1,
        transition_id="restart-recover",
        authority=restarted_authority,
        credential=restarted_credential,
        now=6_000,
        target_state="timed_out",
        reason="worker_timeout",
    )
    assert recover_replay.applied is False
    assert recover_replay.replayed is True
    assert recover_replay.record == recover_record
    assert persistence.list_lifecycle_transition_events(recover_run.run_id) == recover_events

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as cancel_conflict:
        _cancel(
            cancel_run.run_id,
            lifecycle.HumanPrincipal(
                actor_id=seeded_users["admin"]["id"],
                role="admin",
            ),
            expected_transition_seq=1,
            transition_id="restart-cancel",
            now=6_010,
        )
    assert cancel_conflict.value.reason == "transition_id_conflict"

    with pytest.raises(persistence.RunLifecycleIdempotencyConflictError) as recover_conflict:
        _recover(
            recover_run.run_id,
            expected_transition_seq=1,
            transition_id="restart-recover",
            authority=restarted_authority,
            credential=restarted_credential,
            now=6_010,
            target_state="timed_out",
            reason="worker_failed",
        )
    assert recover_conflict.value.reason == "transition_id_conflict"
    assert persistence.get_run_lifecycle_state(cancel_run.run_id) == cancel_record
    assert persistence.get_run_lifecycle_state(recover_run.run_id) == recover_record


def test_transition_ids_are_scoped_per_run(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    first_run, _card_a, _agent_a, authority_a, credential_a, _prep_a = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-scope-a",
    )
    second_run, _card_b, _agent_b, authority_b, credential_b, _prep_b = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-scope-b",
    )

    first = _apply(
        first_run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="shared-transition-id",
        authority=authority_a,
        credential=credential_a,
        now=1_020,
    )
    second = _apply(
        second_run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="shared-transition-id",
        authority=authority_b,
        credential=credential_b,
        now=1_020,
    )
    assert first.applied is True
    assert second.applied is True
    assert first.record.transition_seq == 2
    assert second.record.transition_seq == 2
    assert len(persistence.list_lifecycle_transition_events(first_run.run_id)) == 3
    assert len(persistence.list_lifecycle_transition_events(second_run.run_id)) == 3
    assert _scalar(
        """
        SELECT COUNT(*)
        FROM agent_run_lifecycle_transitions
        WHERE transition_id = ?
        """,
        ("shared-transition-id",),
    ) == 2


# ---------------------------------------------------------------------------
# Fencing, lease, claim recovery, card/agent drift, Worker credentials
# ---------------------------------------------------------------------------


def test_expired_lease_stale_fence_inactive_and_recovered_claims_block_old_worker(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    expired_run, _c1, _a1, auth1, cred1, expired_prep = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-fence-expired",
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as expired:
        _apply(
            expired_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="expired-lease-write",
            authority=auth1,
            credential=cred1,
            now=5_000,
        )
    assert expired.value.reason == "lease_expired"
    assert persistence.get_run_lifecycle_state(expired_run.run_id) == expired_prep
    assert len(
        persistence.list_lifecycle_transition_events(expired_run.run_id)
    ) == 2

    stale_run, _c2, _a2, auth2, cred2, stale_prep = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-fence-stale",
    )
    _execute_sql(
        """
        UPDATE agent_runs
        SET fencing_token = fencing_token + 100
        WHERE id = ?
        """,
        (stale_run.run_id,),
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as stale_fence:
        _apply(
            stale_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="stale-fence-write",
            authority=auth2,
            credential=cred2,
            now=1_020,
        )
    assert stale_fence.value.reason == "stale_fencing_token"
    assert persistence.get_run_lifecycle_state(stale_run.run_id) == stale_prep
    assert len(
        persistence.list_lifecycle_transition_events(stale_run.run_id)
    ) == 2

    released_run, _c3, _a3, auth3, cred3, released_prep = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-fence-released",
    )
    _execute_sql(
        "UPDATE agent_runs SET claim_state = 'released' WHERE id = ?",
        (released_run.run_id,),
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as inactive:
        _apply(
            released_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="released-claim-write",
            authority=auth3,
            credential=cred3,
            now=1_020,
        )
    assert inactive.value.reason == "claim_not_active"
    assert persistence.get_run_lifecycle_state(released_run.run_id) == released_prep
    assert len(
        persistence.list_lifecycle_transition_events(released_run.run_id)
    ) == 2

    recovered_run, recovered_card, recovered_agent, auth4, cred4, recovered_prep = (
        _preparing_run(
            seeded_users,
            seeded_agent,
            tmp_path,
            key="c5c1-fence-c1d-recovered",
        )
    )
    recovered_claim = agent_run_service.recover_stale_claim(
        run_id=recovered_run.run_id,
        actor_id=seeded_users["admin"]["id"],
        actor_role="admin",
        expected_fencing_token=recovered_run.fencing_token,
        now=5_000,
    )
    assert recovered_claim.claim_state == "expired"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as old_worker:
        _apply(
            recovered_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="old-worker-after-c1d-recovery",
            authority=auth4,
            credential=cred4,
            now=5_010,
        )
    assert old_worker.value.reason == "claim_not_active"
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as old_recovery:
        _recover(
            recovered_run.run_id,
            expected_transition_seq=1,
            transition_id="old-worker-recovery-after-c1d",
            authority=auth4,
            credential=cred4,
            now=5_010,
        )
    assert old_recovery.value.reason == "claim_not_active"
    assert persistence.get_run_lifecycle_state(recovered_run.run_id) == recovered_prep
    assert len(
        persistence.list_lifecycle_transition_events(recovered_run.run_id)
    ) == 2

    replacement = agent_run_service.claim_agent_run(
        card_id=recovered_card,
        agent_id=recovered_agent,
        requested_by=seeded_users["member"]["id"],
        idempotency_key="c5c1-replacement-claim",
        now=5_010,
        lease_expires_at=9_000,
    )
    assert replacement.created is True
    assert replacement.run.run_id != recovered_run.run_id
    assert replacement.run.fencing_token > recovered_run.fencing_token

    # A fresh claim on the same card does not reopen or transfer the old run's
    # lifecycle to the old Worker.
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as still_blocked:
        _apply(
            recovered_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="old-worker-after-replacement",
            authority=auth4,
            credential=cred4,
            now=5_020,
        )
    assert still_blocked.value.reason == "claim_not_active"
    assert persistence.get_run_lifecycle_state(recovered_run.run_id) == recovered_prep
    assert len(
        persistence.list_lifecycle_transition_events(recovered_run.run_id)
    ) == 2


def test_reassignment_card_departure_deleted_and_non_agent_assignees_fail_closed(
    seeded_users,
    seeded_agent,
    test_password_hash,
    tmp_path,
):
    ready_run, ready_card, _a1, auth1, cred1, ready_prep = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-drift-ready",
    )
    _set_card_fields(ready_card, status="in_progress")
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as not_ready:
        _apply(
            ready_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="drift-not-ready",
            authority=auth1,
            credential=cred1,
            now=1_020,
        )
    assert not_ready.value.reason == "card_not_ready"
    assert persistence.get_run_lifecycle_state(ready_run.run_id) == ready_prep
    assert len(persistence.list_lifecycle_transition_events(ready_run.run_id)) == 2

    missing_run, missing_card, _a2, auth2, cred2, missing_prep = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-drift-missing",
    )
    _set_card_fields(missing_card, assignee_id=None)
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as missing:
        _apply(
            missing_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="drift-missing",
            authority=auth2,
            credential=cred2,
            now=1_020,
        )
    assert missing.value.reason == "card_assignment_missing"
    assert persistence.get_run_lifecycle_state(missing_run.run_id) == missing_prep

    mismatch_run, mismatch_card, _a3, auth3, cred3, mismatch_prep = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-drift-mismatch",
    )
    _set_card_fields(
        mismatch_card,
        assignee_id=seeded_users["member"]["id"],
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as mismatch:
        _apply(
            mismatch_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="drift-mismatch",
            authority=auth3,
            credential=cred3,
            now=1_020,
        )
    assert mismatch.value.reason == "card_assignment_mismatch"
    assert persistence.get_run_lifecycle_state(mismatch_run.run_id) == mismatch_prep

    deleted_agent_id = database.create_user(
        "test-agent-c5c1-deleted",
        test_password_hash,
        "agent",
        "2026-01-01T00:00:00+00:00",
    )
    deleted_agent = {"id": deleted_agent_id}
    deleted_run, _dc, _da, auth4, cred4, deleted_prep = _preparing_run(
        seeded_users,
        deleted_agent,
        tmp_path,
        key="c5c1-drift-deleted",
    )
    raw = sqlite3.connect(str(database.DB_PATH))
    try:
        raw.execute("PRAGMA foreign_keys = OFF")
        raw.execute("DELETE FROM users WHERE id = ?", (deleted_agent_id,))
        raw.commit()
    finally:
        raw.close()
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as deleted:
        _apply(
            deleted_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="drift-deleted-agent",
            authority=auth4,
            credential=cred4,
            now=1_020,
        )
    assert deleted.value.reason == "agent_identity_invalid"
    assert persistence.get_run_lifecycle_state(deleted_run.run_id) == deleted_prep

    non_agent_id = database.create_user(
        "test-agent-c5c1-role-changed",
        test_password_hash,
        "agent",
        "2026-01-01T00:00:00+00:00",
    )
    non_agent = {"id": non_agent_id}
    non_agent_run, _nc, _na, auth5, cred5, non_agent_prep = _preparing_run(
        seeded_users,
        non_agent,
        tmp_path,
        key="c5c1-drift-non-agent",
    )
    _execute_sql(
        "UPDATE users SET role = 'member' WHERE id = ?",
        (non_agent_id,),
    )
    with pytest.raises(lifecycle.RunLifecyclePolicyError) as invalid_agent:
        _apply(
            non_agent_run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="drift-role-changed",
            authority=auth5,
            credential=cred5,
            now=1_020,
        )
    assert invalid_agent.value.reason == "agent_identity_invalid"
    assert (
        persistence.get_run_lifecycle_state(non_agent_run.run_id)
        == non_agent_prep
    )
    for run_id in (
        ready_run.run_id,
        missing_run.run_id,
        mismatch_run.run_id,
        deleted_run.run_id,
        non_agent_run.run_id,
    ):
        assert len(persistence.list_lifecycle_transition_events(run_id)) == 2


def test_revoked_rotated_expired_cross_authority_and_wrong_scope_credentials_rejected(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, _card_id, _agent_id, authority, original_credential, preparing = (
        _preparing_run(
            seeded_users,
            seeded_agent,
            tmp_path,
            key="c5c1-credentials",
        )
    )
    assert preparing.transition_seq == 1

    wrong_scope = _credential(authority, scopes={"run.execute"})
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as scope_error:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-wrong-scope",
            authority=authority,
            credential=wrong_scope,
            now=1_020,
        )
    assert scope_error.value.reason == "insufficient_scope"

    wrong_worker = _credential(authority, worker_id="worker-local-other")
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as worker_error:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-wrong-worker",
            authority=authority,
            credential=wrong_worker,
            now=1_020,
        )
    assert worker_error.value.reason == "invalid_credential"

    revoked = _credential(authority)
    authority.revoke_credential(credential_id=revoked.credential_id, now=1_050)
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as revoked_error:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-revoked",
            authority=authority,
            credential=revoked,
            now=1_060,
        )
    assert revoked_error.value.reason == "revoked_credential"

    rotate_source = _credential(authority)
    rotated = authority.rotate_credential(
        credential_id=rotate_source.credential_id,
        now=1_050,
        ttl_seconds=9_000,
    )
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as old_rotated:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-rotated-old",
            authority=authority,
            credential=rotate_source,
            now=1_060,
        )
    assert old_rotated.value.reason == "revoked_credential"

    short_lived = _credential(authority, now=1_000, ttl_seconds=10)
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as expired_error:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-expired",
            authority=authority,
            credential=short_lived,
            now=1_010,
        )
    assert expired_error.value.reason == "expired_credential"

    foreign_authority = _authority()
    foreign_credential = _credential(foreign_authority)
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as foreign_error:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-foreign",
            authority=authority,
            credential=foreign_credential,
            now=1_020,
        )
    assert foreign_error.value.reason == "invalid_credential"
    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as foreign_reverse:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-foreign-reverse",
            authority=foreign_authority,
            credential=original_credential,
            now=1_020,
        )
    assert foreign_reverse.value.reason == "invalid_credential"

    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as forged:
        _apply(
            run.run_id,
            "prepared",
            expected_transition_seq=1,
            transition_id="cred-forged",
            authority=authority,
            credential={"secret": "not-a-credential"},
            now=1_020,
        )
    assert forged.value.reason == "invalid_credential"

    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2

    succeeded = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="cred-rotated-new",
        authority=authority,
        credential=rotated,
        now=1_070,
    )
    assert succeeded.applied is True
    assert succeeded.replayed is False
    assert succeeded.record.state == "prepared"
    assert succeeded.record.transition_seq == 2


# ---------------------------------------------------------------------------
# Crash/restart recovery, rollback, idempotent readback, ambiguity
# ---------------------------------------------------------------------------


def test_uncommitted_transition_crash_leaves_no_partial_state_and_id_is_reusable(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, _card_id, _agent_id, authority, credential, preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-crash-before-commit",
    )
    assert preparing.transition_seq == 1

    raw = sqlite3.connect(str(database.DB_PATH))
    try:
        raw.execute("BEGIN IMMEDIATE")
        raw.execute(
            """
            UPDATE agent_run_lifecycle
            SET state = 'prepared',
                transition_seq = 2,
                last_transition_id = 'crash-uncommitted',
                last_reason = NULL,
                updated_at = 1020
            WHERE run_id = ?
            """,
            (run.run_id,),
        )
        raw.execute(
            """
            INSERT INTO agent_run_lifecycle_transitions (
                run_id, transition_seq, transition_id, from_state, to_state,
                reason, event, actor_kind, actor_id, worker_id,
                requires_reconciliation, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run.run_id,
                2,
                "crash-uncommitted",
                "preparing",
                "prepared",
                None,
                persistence.LIFECYCLE_EVENT_TRANSITIONED,
                "worker",
                None,
                "worker-local-1",
                0,
                1020,
            ),
        )

        # While the writer transaction is uncommitted, a separate real
        # connection sees only the prior committed row and audit log.
        observer = database.get_connection()
        try:
            observed = observer.execute(
                """
                SELECT state, transition_seq, last_transition_id
                FROM agent_run_lifecycle
                WHERE run_id = ?
                """,
                (run.run_id,),
            ).fetchone()
            observed_events = observer.execute(
                """
                SELECT COUNT(*)
                FROM agent_run_lifecycle_transitions
                WHERE run_id = ?
                """,
                (run.run_id,),
            ).fetchone()[0]
        finally:
            observer.close()
        assert tuple(observed) == ("preparing", 1, "prep-1")
        assert observed_events == 2
        assert persistence.get_run_lifecycle_state(run.run_id) == preparing
        assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2

        # Rollback/close simulates a crash before COMMIT.
        raw.rollback()
    finally:
        raw.close()

    assert persistence.get_run_lifecycle_state(run.run_id) == preparing
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2
    assert _scalar(
        """
        SELECT COUNT(*)
        FROM agent_run_lifecycle_transitions
        WHERE transition_id = 'crash-uncommitted'
        """,
    ) == 0

    retried = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="crash-uncommitted",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert retried.applied is True
    assert retried.replayed is False
    assert retried.record.state == "prepared"
    assert retried.record.transition_seq == 2
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3


def test_crash_after_commit_before_response_restarts_and_replays_safely(
    seeded_users,
    seeded_agent,
    tmp_path,
    monkeypatch,
):
    run, _card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-crash-after-commit",
    )
    committed = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="commit-before-response",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert committed.applied is True
    assert committed.record.transition_seq == 2
    events_committed = persistence.list_lifecycle_transition_events(run.run_id)
    assert len(events_committed) == 3

    # Simulate a process restart against the persisted database file.
    original_path = Path(database.DB_PATH)
    restarted_path = tmp_path / "c5c1-restarted.db"
    shutil.copy2(original_path, restarted_path)
    monkeypatch.setattr(database, "DB_PATH", restarted_path)

    restarted_authority = _authority()
    restarted_credential = _credential(restarted_authority, worker_id="worker-local-1")

    fetched = persistence.get_run_lifecycle_state(run.run_id)
    assert fetched == committed.record
    assert fetched.state == "prepared"
    assert fetched.transition_seq == 2
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_committed

    replay = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="commit-before-response",
        authority=restarted_authority,
        credential=restarted_credential,
        now=6_000,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == committed.record
    assert persistence.get_run_lifecycle_state(run.run_id) == committed.record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events_committed

    continued = _apply(
        run.run_id,
        "running",
        expected_transition_seq=2,
        transition_id="after-restart",
        authority=restarted_authority,
        credential=restarted_credential,
        now=1_030,
    )
    assert continued.applied is True
    assert continued.record.state == "running"
    assert continued.record.transition_seq == 3
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 4


def test_audit_insert_failure_rolls_back_creation_and_preparation_atomically(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5c1-audit-rollback",
    )
    authority = _authority()
    credential = _credential(authority)

    _execute_sql(
        f"""
        CREATE TRIGGER c5c1_fail_creation_audit
        BEFORE INSERT ON agent_run_lifecycle_transitions
        WHEN NEW.run_id = {run.run_id}
          AND NEW.event = '{persistence.LIFECYCLE_EVENT_CREATED}'
        BEGIN
            SELECT RAISE(ABORT, 'forced creation audit failure');
        END
        """
    )
    try:
        with pytest.raises(persistence.RunLifecyclePersistenceError) as creation:
            persistence.create_run_lifecycle_state(
                run_id=run.run_id,
                authority=authority,
                credential=credential,
                now=1_000,
            )
        assert creation.value.reason == "persistence_failure"
    finally:
        _execute_sql("DROP TRIGGER IF EXISTS c5c1_fail_creation_audit")

    assert persistence.get_run_lifecycle_state(run.run_id) is None
    assert _scalar("SELECT COUNT(*) FROM agent_run_lifecycle") == 0
    assert _scalar("SELECT COUNT(*) FROM agent_run_lifecycle_transitions") == 0

    created = persistence.create_run_lifecycle_state(
        run_id=run.run_id,
        authority=authority,
        credential=credential,
        now=1_000,
    )
    assert created.state == "claimed"
    assert created.transition_seq == 0
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 1
    plan = _build_preparation_plan(
        tmp_path,
        run,
        card_id,
        agent_id,
        authority,
        credential,
        now=1_010,
    )

    _execute_sql(
        """
        CREATE TRIGGER c5c1_fail_preparation_audit
        BEFORE INSERT ON agent_run_lifecycle_transitions
        WHEN NEW.transition_id = 'audit-fail-prep'
        BEGIN
            SELECT RAISE(ABORT, 'forced preparation audit failure');
        END
        """
    )
    try:
        with pytest.raises(persistence.RunLifecyclePersistenceError) as preparation:
            persistence.apply_preparation_plan(
                run_id=run.run_id,
                plan=plan,
                expected_transition_seq=0,
                transition_id="audit-fail-prep",
                authority=authority,
                credential=credential,
                now=1_010,
            )
        assert preparation.value.reason == "persistence_failure"
    finally:
        _execute_sql("DROP TRIGGER IF EXISTS c5c1_fail_preparation_audit")

    assert persistence.get_run_lifecycle_state(run.run_id) == created
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 1
    assert _scalar(
        """
        SELECT COUNT(*)
        FROM agent_run_lifecycle_transitions
        WHERE transition_id = 'audit-fail-prep'
        """,
    ) == 0

    retried = persistence.apply_preparation_plan(
        run_id=run.run_id,
        plan=plan,
        expected_transition_seq=0,
        transition_id="audit-fail-prep",
        authority=authority,
        credential=credential,
        now=1_015,
    )
    assert retried.applied is True
    assert retried.replayed is False
    assert retried.record.state == "preparing"
    assert retried.record.transition_seq == 1
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 2


def test_ambiguous_external_outcome_blocks_followups_cancel_and_recovery(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-ambiguous-path",
    )
    transitions = [
        ("prepared", 1, "path-prepared", None, 1_020),
        ("running", 2, "path-running", None, 1_030),
        ("testing", 3, "path-testing", None, 1_040),
        ("delivery_pending", 4, "path-delivery-pending", None, 1_050),
    ]
    for target, expected_seq, transition_id, reason, now in transitions:
        result = _apply(
            run.run_id,
            target,
            expected_transition_seq=expected_seq,
            transition_id=transition_id,
            reason=reason,
            authority=authority,
            credential=credential,
            now=now,
        )
        assert result.applied is True
        assert result.record.transition_seq == expected_seq + 1

    ambiguous = _apply(
        run.run_id,
        "failed",
        expected_transition_seq=5,
        transition_id="path-ambiguous",
        reason="delivery_outcome_ambiguous",
        authority=authority,
        credential=credential,
        now=1_060,
    )
    assert ambiguous.applied is True
    record = ambiguous.record
    assert record.state == "failed"
    assert record.transition_seq == 6
    assert record.last_reason == "delivery_outcome_ambiguous"
    assert record.requires_reconciliation is True
    assert record.recovery_required_at == 1_060
    assert record.recovered_at is None

    events = persistence.list_lifecycle_transition_events(run.run_id)
    assert [event.transition_seq for event in events] == list(range(7))
    assert [event.to_state for event in events] == [
        "claimed",
        "preparing",
        "prepared",
        "running",
        "testing",
        "delivery_pending",
        "failed",
    ]
    assert events[-1].event == persistence.LIFECYCLE_EVENT_RECONCILIATION_REQUIRED
    assert events[-1].requires_reconciliation is True
    assert events[-1].reason == "delivery_outcome_ambiguous"

    with pytest.raises(persistence.RunLifecycleReconciliationRequiredError) as auto:
        _apply(
            run.run_id,
            "timed_out",
            expected_transition_seq=6,
            transition_id="auto-retry-after-ambiguous",
            reason="worker_timeout",
            authority=authority,
            credential=credential,
            now=1_070,
        )
    assert auto.value.reason == "reconciliation_required"

    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )
    with pytest.raises(persistence.RunLifecycleReconciliationRequiredError) as cancel:
        _cancel(
            run.run_id,
            member_actor,
            expected_transition_seq=6,
            transition_id="cancel-after-ambiguous",
            now=1_080,
        )
    assert cancel.value.reason == "reconciliation_required"

    with pytest.raises(persistence.RunLifecycleReconciliationRequiredError) as recovery:
        _recover(
            run.run_id,
            expected_transition_seq=6,
            transition_id="recover-after-ambiguous",
            authority=authority,
            credential=credential,
            now=6_000,
        )
    assert recovery.value.reason == "reconciliation_required"

    replay = _apply(
        run.run_id,
        "failed",
        expected_transition_seq=5,
        transition_id="path-ambiguous",
        reason="delivery_outcome_ambiguous",
        authority=authority,
        credential=credential,
        now=7_000,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == record

    assert persistence.get_run_lifecycle_state(run.run_id) == record
    assert persistence.list_lifecycle_transition_events(run.run_id) == events
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1
    assert database.get_card(card_id)["status"] == "ready"
    assert _scalar(
        "SELECT claim_state FROM agent_runs WHERE id = ?",
        (run.run_id,),
    ) == "claimed"


def test_recovery_with_started_delivery_effect_requires_reconciliation(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    run, card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-ambiguous-recovery",
    )
    recovered = _recover(
        run.run_id,
        expected_transition_seq=1,
        transition_id="recovery-with-effect",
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
    assert events[-1].event == persistence.LIFECYCLE_EVENT_RECONCILIATION_REQUIRED
    assert events[-1].actor_kind == "recovery"
    assert events[-1].requires_reconciliation is True

    with pytest.raises(persistence.RunLifecycleReconciliationRequiredError):
        _apply(
            run.run_id,
            "timed_out",
            expected_transition_seq=2,
            transition_id="after-ambiguous-recovery-worker",
            reason="worker_timeout",
            authority=authority,
            credential=credential,
            now=5_100,
        )
    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )
    with pytest.raises(persistence.RunLifecycleReconciliationRequiredError):
        _cancel(
            run.run_id,
            member_actor,
            expected_transition_seq=2,
            transition_id="after-ambiguous-recovery-cancel",
            now=5_110,
        )
    with pytest.raises(persistence.RunLifecycleReconciliationRequiredError):
        _recover(
            run.run_id,
            expected_transition_seq=2,
            transition_id="after-ambiguous-recovery-recover",
            authority=authority,
            credential=credential,
            now=5_120,
            target_state="timed_out",
        )

    replay = _recover(
        run.run_id,
        expected_transition_seq=1,
        transition_id="recovery-with-effect",
        authority=authority,
        credential=credential,
        now=5_150,
        reason="worker_interrupted",
        delivery_effect_started=True,
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == record
    assert persistence.get_run_lifecycle_state(run.run_id) == record
    assert len(persistence.list_lifecycle_transition_events(run.run_id)) == 3
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1
    assert database.get_card(card_id)["status"] == "ready"
    assert _scalar(
        "SELECT claim_state FROM agent_runs WHERE id = ?",
        (run.run_id,),
    ) == "claimed"


# ---------------------------------------------------------------------------
# Audit/schema invariants and bootstrap/Alembic migration parity
# ---------------------------------------------------------------------------


def test_schema_enforces_bounded_fixed_columns_constraints_and_referential_integrity(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    assert _columns_for(LIFECYCLE_TABLE) == EXPECTED_LIFECYCLE_COLUMNS
    assert _columns_for(TRANSITION_TABLE) == EXPECTED_TRANSITION_COLUMNS
    assert not (
        FORBIDDEN_COLUMNS
        & (EXPECTED_LIFECYCLE_COLUMNS | EXPECTED_TRANSITION_COLUMNS)
    )
    assert _pk_columns(LIFECYCLE_TABLE) == ["run_id"]
    assert _pk_columns(TRANSITION_TABLE) == ["run_id", "transition_seq"]
    assert ("run_id", "agent_runs", "id") in _foreign_keys(LIFECYCLE_TABLE)
    assert ("card_id", "cards", "id") in _foreign_keys(LIFECYCLE_TABLE)
    assert ("agent_id", "users", "id") in _foreign_keys(LIFECYCLE_TABLE)
    assert ("run_id", LIFECYCLE_TABLE, "run_id") in _foreign_keys(
        TRANSITION_TABLE
    )
    assert ("actor_id", "users", "id") in _foreign_keys(TRANSITION_TABLE)
    assert (
        ("run_id", "transition_id"),
        True,
        True,
    ) in _index_shapes(TRANSITION_TABLE)

    run, _card_id, _agent_id, _authority_value, _credential_value, _preparing = (
        _preparing_run(
            seeded_users,
            seeded_agent,
            tmp_path,
            key="c5c1-schema-existing",
        )
    )
    second_run, second_card, second_agent = _claimed_run(
        seeded_users,
        seeded_agent,
        key="c5c1-schema-probe",
    )

    lifecycle_sql = f"""
        INSERT INTO {LIFECYCLE_TABLE} (
            run_id, card_id, agent_id, worker_id, fencing_token, state,
            transition_seq, last_transition_id, last_reason,
            requires_reconciliation, recovery_required_at, recovered_at,
            created_at, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    base_lifecycle = {
        "run_id": second_run.run_id,
        "card_id": second_card,
        "agent_id": second_agent,
        "worker_id": "worker-local-1",
        "fencing_token": 1,
        "state": "claimed",
        "transition_seq": 0,
        "last_transition_id": None,
        "last_reason": None,
        "requires_reconciliation": 0,
        "recovery_required_at": None,
        "recovered_at": None,
        "created_at": 1_000,
        "updated_at": 1_000,
    }
    lifecycle_order = (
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
    )
    lifecycle_invalid_cases = [
        ("duplicate lifecycle run_id", {"run_id": run.run_id}),
        ("unknown state", {"state": "paused"}),
        ("non-positive fencing_token", {"fencing_token": 0}),
        ("empty worker_id", {"worker_id": ""}),
        ("oversized worker_id", {"worker_id": "w" * 129}),
        ("negative transition_seq", {"transition_seq": -1}),
        ("oversized last_transition_id", {"last_transition_id": "t" * 129}),
        ("oversized last_reason", {"last_reason": "r" * 129}),
        ("invalid requires_reconciliation", {"requires_reconciliation": 2}),
        ("negative recovery_required_at", {"recovery_required_at": -1}),
        (
            "recovered_at without recovery_required_at",
            {"recovered_at": 1_000},
        ),
        ("negative created_at", {"created_at": -1}),
        ("negative updated_at", {"updated_at": -1}),
        (
            "missing run foreign key",
            {"run_id": 999_999, "card_id": second_card},
        ),
        (
            "missing card foreign key",
            {"card_id": 999_999},
        ),
        (
            "missing agent foreign key",
            {"agent_id": 999_999},
        ),
    ]
    for label, overrides in lifecycle_invalid_cases:
        values = dict(base_lifecycle)
        values.update(overrides)
        _expect_integrity_error(
            lifecycle_sql,
            tuple(values[name] for name in lifecycle_order),
            label=label,
        )

    transition_sql = f"""
        INSERT INTO {TRANSITION_TABLE} (
            run_id, transition_seq, transition_id, from_state, to_state,
            reason, event, actor_kind, actor_id, worker_id,
            requires_reconciliation, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """
    base_transition = {
        "run_id": run.run_id,
        "transition_seq": 2,
        "transition_id": "schema-probe",
        "from_state": "preparing",
        "to_state": "prepared",
        "reason": None,
        "event": persistence.LIFECYCLE_EVENT_TRANSITIONED,
        "actor_kind": "worker",
        "actor_id": None,
        "worker_id": "worker-local-1",
        "requires_reconciliation": 0,
        "created_at": 1_020,
    }
    transition_order = (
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
    )
    transition_invalid_cases = [
        ("duplicate transition_seq", {"transition_seq": 0, "transition_id": None}),
        (
            "duplicate idempotency id",
            {"transition_seq": 99, "transition_id": "prep-1"},
        ),
        ("negative transition_seq", {"transition_seq": -1}),
        ("oversized transition_id", {"transition_id": "t" * 129}),
        ("invalid from_state", {"from_state": "bogus"}),
        ("invalid to_state", {"to_state": "bogus"}),
        ("oversized reason", {"reason": "r" * 129}),
        ("invalid event", {"event": "agent_run.lifecycle.bogus"}),
        ("invalid actor_kind", {"actor_kind": "system"}),
        ("oversized transition worker_id", {"worker_id": "w" * 129}),
        ("invalid requires_reconciliation", {"requires_reconciliation": 2}),
        ("negative created_at", {"created_at": -1}),
        ("missing lifecycle foreign key", {"run_id": 999_999}),
        ("missing actor foreign key", {"actor_id": 999_999}),
    ]
    for label, overrides in transition_invalid_cases:
        values = dict(base_transition)
        values.update(overrides)
        _expect_integrity_error(
            transition_sql,
            tuple(values[name] for name in transition_order),
            label=label,
        )

    # The valid probe inserts both succeed to prove the failures above were
    # caused only by the mutated constraint value.
    connection = database.get_connection()
    try:
        with connection:
            connection.execute(
                lifecycle_sql,
                tuple(base_lifecycle[name] for name in lifecycle_order),
            )
            connection.execute(
                transition_sql,
                tuple(base_transition[name] for name in transition_order),
            )
    finally:
        connection.close()


def test_persisted_audit_metadata_is_bounded_secret_free_and_monotonic(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    title_marker = "C5C1-SECRET-CARD-TITLE-MARKER"
    description_marker = "C5C1-SECRET-CARD-DESCRIPTION-MARKER"
    run, _card_id, _agent_id, authority, credential, _preparing = _preparing_run(
        seeded_users,
        seeded_agent,
        tmp_path,
        key="c5c1-audit-metadata",
        title=title_marker,
        description=description_marker,
    )
    prepared = _apply(
        run.run_id,
        "prepared",
        expected_transition_seq=1,
        transition_id="audit-metadata-prep",
        authority=authority,
        credential=credential,
        now=1_020,
    )
    assert prepared.applied is True
    member_actor = lifecycle.HumanPrincipal(
        actor_id=seeded_users["member"]["id"],
        role="member",
    )

    with pytest.raises(lifecycle.RunLifecycleValidationError) as free_text:
        _apply(
            run.run_id,
            "failed",
            expected_transition_seq=2,
            transition_id="audit-free-text",
            reason="PROMPT COMMAND SECRET FREE TEXT MARKER",
            authority=authority,
            credential=credential,
            now=1_030,
        )
    assert free_text.value.reason == "invalid_request"
    assert "PROMPT COMMAND SECRET FREE TEXT MARKER" not in str(free_text.value)

    with pytest.raises(lifecycle.RunLifecycleValidationError) as too_long:
        _apply(
            run.run_id,
            "failed",
            expected_transition_seq=2,
            transition_id="x" * 129,
            reason="worker_failed",
            authority=authority,
            credential=credential,
            now=1_030,
        )
    assert too_long.value.reason == "invalid_request"

    with pytest.raises(lifecycle.RunLifecycleValidationError) as control:
        _apply(
            run.run_id,
            "failed",
            expected_transition_seq=2,
            transition_id="bad\ncontrol",
            reason="worker_failed",
            authority=authority,
            credential=credential,
            now=1_030,
        )
    assert control.value.reason == "invalid_request"

    cancelled = _cancel(
        run.run_id,
        member_actor,
        expected_transition_seq=2,
        transition_id="audit-human-cancel",
        now=1_040,
    )
    assert cancelled.applied is True
    assert cancelled.record.state == "cancelled"
    assert cancelled.record.transition_seq == 3

    lifecycle_rows = _all_table_rows(LIFECYCLE_TABLE)
    transition_rows = _all_table_rows(TRANSITION_TABLE)
    assert len(lifecycle_rows) == 1
    assert len(transition_rows) == 4
    serialized = repr((lifecycle_rows, transition_rows))
    for marker in (title_marker, description_marker, credential.secret):
        assert marker not in serialized
    assert "prompt" not in serialized.casefold()
    assert "command" not in serialized.casefold()

    lifecycle_row = lifecycle_rows[0]
    assert lifecycle_row["worker_id"] == "worker-local-1"
    assert 1 <= len(lifecycle_row["worker_id"]) <= 128
    assert lifecycle_row["state"] in ALLOWED_LIFECYCLE_STATES
    assert lifecycle_row["transition_seq"] == 3
    assert lifecycle_row["last_transition_id"] == "audit-human-cancel"
    assert lifecycle_row["last_reason"] == "manual_cancellation"
    assert lifecycle_row["requires_reconciliation"] in (0, 1)
    assert lifecycle_row["created_at"] == 1_000
    assert lifecycle_row["updated_at"] == 1_040

    expected_from = [None, "claimed", "preparing", "prepared"]
    expected_to = ["claimed", "preparing", "prepared", "cancelled"]
    expected_events = [
        persistence.LIFECYCLE_EVENT_CREATED,
        persistence.LIFECYCLE_EVENT_TRANSITIONED,
        persistence.LIFECYCLE_EVENT_TRANSITIONED,
        persistence.LIFECYCLE_EVENT_TRANSITIONED,
    ]
    assert [row["transition_seq"] for row in transition_rows] == [0, 1, 2, 3]
    for index, row in enumerate(transition_rows):
        assert row["from_state"] == expected_from[index]
        assert row["to_state"] == expected_to[index]
        assert row["event"] == expected_events[index]
        assert row["to_state"] in ALLOWED_LIFECYCLE_STATES
        assert row["from_state"] is None or row["from_state"] in ALLOWED_LIFECYCLE_STATES
        assert row["event"] in ALLOWED_EVENTS
        assert row["reason"] is None or row["reason"] in ALLOWED_REASONS
        assert row["actor_kind"] in ALLOWED_ACTOR_KINDS
        assert row["transition_id"] is None or (
            1 <= len(row["transition_id"]) <= 128
        )
        assert row["worker_id"] is None or 1 <= len(row["worker_id"]) <= 128
        assert row["requires_reconciliation"] in (0, 1)
        assert row["created_at"] >= 0
        if row["from_state"] is not None:
            assert row["from_state"] == transition_rows[index - 1]["to_state"]
    assert transition_rows[-1]["actor_kind"] == "human"
    assert transition_rows[-1]["actor_id"] == seeded_users["member"]["id"]
    assert transition_rows[-1]["reason"] == "manual_cancellation"


def test_sqlite_bootstrap_and_alembic_migrated_schemas_match_on_disposable_dbs(
    tmp_path,
    monkeypatch,
):
    bootstrap_path = tmp_path / "c5c1-bootstrap.db"
    migrated_path = tmp_path / "c5c1-migrated.db"
    real_cards_db = (ROOT / "cards.db").resolve()
    assert bootstrap_path.resolve() != real_cards_db
    assert migrated_path.resolve() != real_cards_db

    monkeypatch.setattr(database, "DB_PATH", bootstrap_path)
    database.initialize_database()

    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{migrated_path.as_posix()}",
    )
    command.upgrade(config, "head")

    for table in (LIFECYCLE_TABLE, TRANSITION_TABLE):
        bootstrap_signature = _sqlite_schema_signature(bootstrap_path, table)
        migrated_signature = _sqlite_schema_signature(migrated_path, table)
        assert bootstrap_signature["columns"]
        assert bootstrap_signature == migrated_signature

    connection = sqlite3.connect(str(migrated_path))
    try:
        revision = connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()[0]
    finally:
        connection.close()
    assert revision == HEAD_REVISION

    connection = sqlite3.connect(str(bootstrap_path))
    try:
        bootstrap_tables = {
            row[0]
            for row in connection.execute(
                """
                SELECT name FROM sqlite_master
                WHERE type = 'table' AND name IN (?, ?)
                """,
                (LIFECYCLE_TABLE, TRANSITION_TABLE),
            ).fetchall()
        }
    finally:
        connection.close()
    assert bootstrap_tables == {LIFECYCLE_TABLE, TRANSITION_TABLE}
