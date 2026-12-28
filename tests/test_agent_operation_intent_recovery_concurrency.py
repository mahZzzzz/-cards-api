"""C6c validation for durable operation-intent crash/concurrency recovery.

Exercises the C6b operation-intent persistence and reconciliation boundary in
``app.agent_runs.operation_intent`` against the autouse isolated temporary
SQLite database from ``tests/conftest.py``. All identities, credentials,
external operation IDs, outcomes, and evidence are synthetic and constructed
in-process. No application code, schema, migration, configuration, real
``cards.db``, ``.env``, PostgreSQL, network, Docker, Git, subprocess, or real
Agent/LLM execution is touched.

The C6c-1 high-severity bypass findings are fixed by the C6c-2 unresolved
intent guard and asserted as ordinary passing regression tests. The three
deferred database CHECK hardening gaps remain isolated in strict xfail tests;
intentional fail-closed behavior and residual limitations are asserted
separately.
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
from app.agent_runs import operation_intent as intents
from app.agent_runs import service as agent_run_service


ROOT = Path(__file__).resolve().parents[1]
INTENT_TABLE = intents.INTENT_TABLE
AUDIT_TABLE = intents.AUDIT_TABLE
LIFECYCLE_TABLE = persistence.LIFECYCLE_TABLE
TRANSITION_TABLE = persistence.LIFECYCLE_TRANSITION_TABLE
MIGRATION_HEAD = "0006_agent_operation_intent"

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
ALLOWED_EVENTS = frozenset(
    {
        "agent_operation.intent.created",
        "agent_operation.dispatch.started",
        "agent_operation.outcome.recorded",
        "agent_operation.reconciliation.required",
        "agent_operation.reconciled",
    }
)
ALLOWED_SCOPES = frozenset(
    {
        "worker.select",
        "worker.claim",
        "run.prepare",
        "run.execute",
        "run.cleanup",
    }
)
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
    "body",
    "raw_response",
}

SENSITIVE_PAYLOAD_SENTINEL = "SYNTHETIC_PROMPT_SENTINEL_DO_NOT_STORE"
COMMAND_SENTINEL = "SYNTHETIC_COMMAND_SENTINEL_DO_NOT_STORE"
CARD_DESCRIPTION_SENTINEL = "SYNTHETIC_CARD_DESCRIPTION_SENTINEL_DO_NOT_STORE"
CARD_TITLE_SENTINEL = "SYNTHETIC_CARD_TITLE_SENTINEL"


# ---------------------------------------------------------------------------
# Synthetic helpers (temporary SQLite only; fake identities/evidence only)
# ---------------------------------------------------------------------------


def _authority(max_ttl_seconds: int = 10_000):
    return trust.WorkerIdentityAuthority(max_ttl_seconds=max_ttl_seconds)


def _credential(
    authority,
    *,
    scopes=ALLOWED_SCOPES,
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
    title: str = CARD_TITLE_SENTINEL,
    description: str = CARD_DESCRIPTION_SENTINEL,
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
    key: str = "c6c1-claim-key-1",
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
    key: str = "c6c1-claim-key-1",
    now: int = 1_000,
    lease_expires_at: int = 5_000,
    worker_id: str = "worker-local-1",
    authority=None,
    credential=None,
):
    run, card_id, agent_id = _claimed_run(
        seeded_users,
        seeded_agent,
        key=key,
        now=now,
        lease_expires_at=lease_expires_at,
    )
    if authority is None:
        authority = _authority()
    if credential is None:
        credential = _credential(authority, now=now, worker_id=worker_id)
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
    ctx,
    *,
    operation_type: str = "prepare_isolation",
    parameters=None,
    lifecycle_version: int | None = None,
    run_id: int | None = None,
    card_id: int | None = None,
    agent_id: int | None = None,
    worker_id: str | None = None,
    fencing_token: int | None = None,
) -> str:
    if lifecycle_version is None:
        lifecycle_version = ctx["lifecycle"].transition_seq
    return intents.build_request_fingerprint(
        operation_type=operation_type,
        run_id=ctx["run"].run_id if run_id is None else run_id,
        card_id=ctx["card_id"] if card_id is None else card_id,
        agent_id=ctx["agent_id"] if agent_id is None else agent_id,
        worker_id=ctx["worker_id"] if worker_id is None else worker_id,
        fencing_token=(
            ctx["run"].fencing_token if fencing_token is None else fencing_token
        ),
        lifecycle_version=lifecycle_version,
        parameters=parameters,
    )


def _create_intent(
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


def _verified_human_evidence(
    record,
    reviewer,
    *,
    external_id: str = "ext-op-1",
    outcome: str = "confirmed_succeeded",
    observed_at: int = 1_035,
    now: int = 1_040,
    max_age_seconds: int = 10_000,
):
    authority = intents.ReconciliationEvidenceAuthority(
        max_age_seconds=max_age_seconds
    )
    return authority.verify_human_review(
        intent=record,
        reviewer=reviewer,
        observation={
            "source_kind": "human_review",
            "read_only": True,
            "operation_id": record.operation_id,
            "run_id": record.run_id,
            "operation_type": record.operation_type,
            "request_fingerprint": record.request_fingerprint,
            "external_operation_id": external_id,
            "observed_outcome": outcome,
            "observed_at": observed_at,
            "reviewer_id": reviewer.actor_id,
        },
        now=now,
    )


def _reconcile(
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


def _ambiguous_context(
    seeded_users,
    seeded_agent,
    *,
    key: str = "c6c1-ambiguous-key",
    operation_type: str = "push_branch",
    now: int = 1_000,
    lease_expires_at: int = 5_000,
):
    ctx = _context(
        seeded_users,
        seeded_agent,
        key=key,
        now=now,
        lease_expires_at=lease_expires_at,
    )
    created = _create_intent(
        ctx,
        operation_type=operation_type,
        now=now + 10,
    ).record
    dispatched = _mark_dispatch(
        created,
        now=now + 20,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    ambiguous = _ambiguity(
        dispatched,
        now=now + 30,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert ambiguous.state == "ambiguous"
    return ctx, ambiguous


def _expect_reason(action, expected_reason: str):
    with pytest.raises(Exception) as excinfo:
        action()
    actual = getattr(excinfo.value, "reason", None)
    assert actual == expected_reason, (
        f"expected sanitized reason {expected_reason!r}, got {actual!r} "
        f"from {type(excinfo.value).__name__}"
    )
    return excinfo.value


def _expect_reason_in(action, expected_reasons):
    with pytest.raises(Exception) as excinfo:
        action()
    actual = getattr(excinfo.value, "reason", None)
    assert actual in expected_reasons, (
        f"expected sanitized reason in {sorted(expected_reasons)!r}, got "
        f"{actual!r} from {type(excinfo.value).__name__}"
    )
    return excinfo.value


def _assert_untouched(operation_id: str, state: str, version: int, events: int):
    current = intents.get_operation_intent(operation_id)
    assert current is not None
    assert current.state == state
    assert current.version == version
    assert len(intents.list_operation_intent_events(operation_id)) == events
    return current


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


def _fresh_sqlite(db_path: Path | None = None):
    path = Path(database.DB_PATH) if db_path is None else Path(db_path)
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    return connection


def _fresh_scalar(sql: str, params=()):
    connection = _fresh_sqlite()
    try:
        row = connection.execute(sql, params).fetchone()
        return row[0] if row is not None else None
    finally:
        connection.close()


def _fresh_row(sql: str, params=()):
    connection = _fresh_sqlite()
    try:
        row = connection.execute(sql, params).fetchone()
        return dict(row) if row is not None else None
    finally:
        connection.close()


def _restart_on_copy(monkeypatch, tmp_path: Path, name: str) -> Path:
    copy_path = tmp_path / name
    shutil.copyfile(Path(database.DB_PATH), copy_path)
    monkeypatch.setattr(database, "DB_PATH", copy_path)
    return copy_path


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


def _set_card_fields(card_id: int, **fields) -> None:
    def update(row: dict) -> dict:
        updated = dict(row)
        updated.update(fields)
        return updated

    assert database.update_card(card_id, update) is not None


def _raw_intent_insert(ctx, **overrides):
    values = {
        "operation_id": "raw-op-1",
        "run_id": ctx["run"].run_id,
        "operation_type": "prepare_isolation",
        "idempotency_key": "raw-key-1",
        "fingerprint_version": "sha256-v1",
        "request_fingerprint": "a" * 64,
        "worker_id": ctx["worker_id"],
        "fencing_token": ctx["run"].fencing_token,
        "lifecycle_version": 0,
        "state": "recorded_not_dispatched",
        "version": 1,
        "external_operation_id": None,
        "reconciliation_reason": None,
        "reconciliation_metadata": "{}",
        "dispatch_started_at": None,
        "completed_at": None,
        "created_at": 1_010,
        "updated_at": 1_010,
    }
    values.update(overrides)
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    _execute_sql(
        f"INSERT INTO {INTENT_TABLE} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )
    return values


def _raw_audit_insert(operation_id: str, **overrides):
    values = {
        "operation_id": operation_id,
        "event_seq": 1,
        "event_id": None,
        "event": "agent_operation.intent.created",
        "from_state": None,
        "to_state": "recorded_not_dispatched",
        "reason": "intent_created",
        "actor_kind": "worker",
        "actor_id": None,
        "worker_id": "worker-local-1",
        "fencing_token": 1,
        "lifecycle_version": 0,
        "version": 1,
        "external_operation_id": None,
        "metadata": "{}",
        "created_at": 1_010,
    }
    values.update(overrides)
    columns = ", ".join(values)
    placeholders = ", ".join("?" for _ in values)
    _execute_sql(
        f"INSERT INTO {AUDIT_TABLE} ({columns}) VALUES ({placeholders})",
        tuple(values.values()),
    )


def _limits(**overrides):
    values = {
        "wall_clock_seconds": 600,
        "cpu_seconds": 300,
        "memory_bytes": 1024**3,
        "workspace_disk_bytes": 1024**3,
        "max_turns": 12,
        "max_budget_units": 5_000,
        "max_stdout_bytes": 256 * 1024,
        "max_stderr_bytes": 256 * 1024,
        "max_processes": 16,
        "max_open_files": 128,
    }
    values.update(overrides)
    return isolation.RunLimits(**values)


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


def _preparation_plan(
    ctx,
    tmp_path,
    *,
    name: str = "workspace",
    base_commit: str = "b" * 40,
    credential_bindings=(),
):
    workspace_root = tmp_path / "ephemeral" / f"run-workspace-{name}"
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
        base_commit=base_commit,
        container=_container(),
        limits=_limits(),
        network_policy=None,
        credential_bindings=credential_bindings,
        app_root=app_root,
    )


# ---------------------------------------------------------------------------
# 1. Concurrent intent creation and logical operation identity
# ---------------------------------------------------------------------------


def test_concurrent_identical_creation_yields_one_intent_and_one_audit_event(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-concurrent-identical")
    fingerprint = _fingerprint(ctx)
    barrier = threading.Barrier(4)

    def attempt(_):
        barrier.wait(timeout=10)
        try:
            return (
                "ok",
                intents.create_operation_intent(
                    operation_id="op-concurrent-identical",
                    run_id=ctx["run"].run_id,
                    operation_type="prepare_isolation",
                    idempotency_key="operation-key-concurrent",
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
        outcomes = list(pool.map(attempt, range(4)))

    assert [status for status, _ in outcomes] == ["ok", "ok", "ok", "ok"]
    results = [value for _, value in outcomes]
    assert sum(1 for result in results if result.applied) == 1
    assert sum(1 for result in results if result.replayed) == 3
    assert all(result.record == results[0].record for result in results)
    assert results[0].record.operation_id == "op-concurrent-identical"

    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1
    committed = _fresh_row(
        f"SELECT state, version FROM {INTENT_TABLE} "
        "WHERE operation_id = ?",
        ("op-concurrent-identical",),
    )
    assert committed == {"state": "recorded_not_dispatched", "version": 1}
    events = intents.list_operation_intent_events(
        "op-concurrent-identical"
    )
    assert len(events) == 1
    assert events[0].event == "agent_operation.intent.created"
    assert events[0].event_seq == 1
    assert events[0].version == 1

    # An identical retry after the concurrent burst returns the existing intent.
    retry = intents.create_operation_intent(
        operation_id="op-concurrent-identical",
        run_id=ctx["run"].run_id,
        operation_type="prepare_isolation",
        idempotency_key="operation-key-concurrent",
        request_fingerprint=fingerprint,
        expected_lifecycle_version=ctx["lifecycle"].transition_seq,
        authority=ctx["authority"],
        credential=ctx["credential"],
        now=1_099,
    )
    assert retry.applied is False
    assert retry.replayed is True
    assert retry.record == results[0].record
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1


def test_concurrent_competing_payloads_for_same_key_allow_one_intent(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-concurrent-competing")
    first_fp = _fingerprint(ctx, parameters={"base_commit": "b" * 40})
    second_fp = _fingerprint(ctx, parameters={"base_commit": "c" * 40})
    barrier = threading.Barrier(2)

    def attempt(payload):
        operation_id, fingerprint = payload
        barrier.wait(timeout=10)
        try:
            return (
                "ok",
                intents.create_operation_intent(
                    operation_id=operation_id,
                    run_id=ctx["run"].run_id,
                    operation_type="prepare_isolation",
                    idempotency_key="operation-key-shared",
                    request_fingerprint=fingerprint,
                    expected_lifecycle_version=ctx["lifecycle"].transition_seq,
                    authority=ctx["authority"],
                    credential=ctx["credential"],
                    now=1_010,
                ),
            )
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    payloads = [
        ("op-race-a", first_fp),
        ("op-race-b", second_fp),
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, payloads))

    winners = [
        value for status, value in outcomes if status == "ok" and value.applied
    ]
    losers = [
        value for status, value in outcomes if status == "error"
    ]
    assert len(winners) == 1
    assert len(losers) == 1
    assert getattr(losers[0], "reason", None) == "idempotency_conflict"
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1
    winner_id = winners[0].record.operation_id
    assert intents.get_operation_intent(winner_id) == winners[0].record
    other_id = "op-race-b" if winner_id == "op-race-a" else "op-race-a"
    assert intents.get_operation_intent(other_id) is None


def test_competing_keys_for_same_operation_id_conflict_without_write(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-op-id-collision")
    original = _create_intent(
        ctx,
        operation_id="op-shared-id",
        idempotency_key="key-a",
        now=1_010,
    ).record
    different_fp = _fingerprint(
        ctx, parameters={"base_commit": "d" * 40}
    )
    _expect_reason(
        lambda: _create_intent(
            ctx,
            operation_id="op-shared-id",
            idempotency_key="key-b",
            fingerprint=different_fp,
            now=1_012,
        ),
        "idempotency_conflict",
    )
    assert intents.get_operation_intent("op-shared-id") == original
    assert intents.get_operation_intent_by_key(
        ctx["run"].run_id, "key-b"
    ) is None
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1


def test_identical_retry_returns_existing_intent_after_later_state_change(
    seeded_users,
    seeded_agent,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-replay-after-state-change",
    )
    replayed = _create_intent(
        ctx,
        operation_type="push_branch",
        now=1_500,
    )
    assert replayed.applied is False
    assert replayed.replayed is True
    assert replayed.record == ambiguous
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3


def test_distinct_keys_for_same_logical_fingerprint_create_distinct_intents(
    seeded_users,
    seeded_agent,
):
    # Characterization of the documented idempotency boundary: uniqueness is
    # scoped to (run_id, idempotency_key), so two different keys with the same
    # request fingerprint are two valid intents, not an idempotency conflict.
    ctx = _context(seeded_users, seeded_agent, key="c6c1-logical-duplicate")
    fingerprint = _fingerprint(ctx, operation_type="push_branch")
    first = _create_intent(
        ctx,
        operation_id="op-logical-a",
        idempotency_key="logical-key-a",
        operation_type="push_branch",
        fingerprint=fingerprint,
        now=1_010,
    )
    second = _create_intent(
        ctx,
        operation_id="op-logical-b",
        idempotency_key="logical-key-b",
        operation_type="push_branch",
        fingerprint=fingerprint,
        now=1_011,
    )
    assert first.applied is True
    assert second.applied is True
    assert first.record.operation_id != second.record.operation_id
    assert first.record.idempotency_key != second.record.idempotency_key
    assert first.record.request_fingerprint == second.record.request_fingerprint
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 2
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 2

    # Each key replays only its own committed operation.
    first_replay = _create_intent(
        ctx,
        operation_id="op-logical-a",
        idempotency_key="logical-key-a",
        operation_type="push_branch",
        fingerprint=fingerprint,
        now=1_012,
    )
    second_replay = _create_intent(
        ctx,
        operation_id="op-logical-b",
        idempotency_key="logical-key-b",
        operation_type="push_branch",
        fingerprint=fingerprint,
        now=1_013,
    )
    assert first_replay.record == first.record
    assert second_replay.record == second.record
    assert first_replay.replayed is True and second_replay.replayed is True
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 2


def test_new_idempotency_key_cannot_bypass_unresolved_intent_on_same_run(
    seeded_users,
    seeded_agent,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-new-key-bypass",
    )
    assert ambiguous.state == "ambiguous"
    new_fp = _fingerprint(ctx, operation_type="push_branch")
    error = _expect_reason(
        lambda: _create_intent(
            ctx,
            operation_id="op-second-key",
            idempotency_key="second-key-after-ambiguity",
            operation_type="push_branch",
            fingerprint=new_fp,
            now=1_100,
        ),
        "reconciliation_required",
    )
    assert "op-second-key" not in str(error)
    assert "second-key-after-ambiguity" not in str(error)
    assert _assert_untouched(
        ambiguous.operation_id, "ambiguous", 3, 3
    ) == ambiguous
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3


def test_replacement_claim_with_new_fence_cannot_create_bypassing_intent(
    seeded_users,
    seeded_agent,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-replacement-bypass-old",
        now=1_000,
        lease_expires_at=1_100,
    )
    assert ambiguous.state == "ambiguous"

    recovered = agent_run_service.recover_stale_claim(
        run_id=ctx["run"].run_id,
        actor_id=seeded_users["admin"]["id"],
        actor_role="admin",
        expected_fencing_token=ctx["run"].fencing_token,
        now=1_100,
    )
    assert recovered.claim_state == "expired"

    replacement = agent_run_service.claim_agent_run(
        card_id=ctx["card_id"],
        agent_id=ctx["agent_id"],
        requested_by=seeded_users["member"]["id"],
        idempotency_key="c6c1-replacement-bypass-new",
        now=1_120,
        lease_expires_at=5_000,
    )
    assert replacement.created is True
    assert replacement.run.run_id != ctx["run"].run_id
    assert replacement.run.fencing_token > ctx["run"].fencing_token

    new_authority = _authority()
    new_credential = _credential(
        new_authority,
        now=1_120,
        ttl_seconds=9_000,
        worker_id="worker-local-2",
    )
    new_lifecycle = persistence.create_run_lifecycle_state(
        run_id=replacement.run.run_id,
        authority=new_authority,
        credential=new_credential,
        now=1_120,
    )
    new_fp = intents.build_request_fingerprint(
        operation_type="push_branch",
        run_id=replacement.run.run_id,
        card_id=ctx["card_id"],
        agent_id=ctx["agent_id"],
        worker_id="worker-local-2",
        fencing_token=replacement.run.fencing_token,
        lifecycle_version=new_lifecycle.transition_seq,
    )
    error = _expect_reason(
        lambda: intents.create_operation_intent(
            operation_id="op-replacement-bypass",
            run_id=replacement.run.run_id,
            operation_type="push_branch",
            idempotency_key="replacement-key",
            request_fingerprint=new_fp,
            expected_lifecycle_version=new_lifecycle.transition_seq,
            authority=new_authority,
            credential=new_credential,
            now=1_130,
        ),
        "reconciliation_required",
    )
    assert "op-replacement-bypass" not in str(error)
    assert "replacement-key" not in str(error)
    assert intents.get_operation_intent("op-replacement-bypass") is None
    assert _assert_untouched(
        ambiguous.operation_id, "ambiguous", 3, 3
    ) == ambiguous
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3


def test_side_effect_may_have_started_blocks_new_intent_without_auto_replay(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-side-effect-block")
    created = _create_intent(ctx, now=1_010).record
    dispatched = _mark_dispatch(
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert dispatched.state == "side_effect_may_have_started"

    _expect_reason(
        lambda: _create_intent(
            ctx,
            operation_id="op-side-effect-bypass",
            idempotency_key="key-side-effect-bypass",
            operation_type="push_branch",
            now=1_100,
        ),
        "reconciliation_required",
    )
    replay = _create_intent(ctx, now=1_101)
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == dispatched
    assert _assert_untouched(
        created.operation_id, "side_effect_may_have_started", 2, 2
    ) == dispatched
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 2


def test_requires_reconciliation_blocks_new_key_without_auto_resolution(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-escalated-block")
    created = _create_intent(ctx, now=1_010).record
    dispatched = _mark_dispatch(
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    escalated = intents.mark_operation_reconciliation_required(
        operation_id=created.operation_id,
        expected_version=dispatched.version,
        transition_id="c6c1-escalate-block",
        actor=_human(seeded_users, "admin"),
        now=1_030,
        reason="worker_interrupted",
    ).record
    assert escalated.state == "requires_reconciliation"
    assert escalated.version == 3

    _expect_reason(
        lambda: _create_intent(
            ctx,
            operation_id="op-escalated-bypass",
            idempotency_key="key-escalated-bypass",
            operation_type="push_branch",
            now=1_100,
        ),
        "reconciliation_required",
    )
    replay = _create_intent(ctx, now=1_101)
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == escalated
    assert _assert_untouched(
        created.operation_id, "requires_reconciliation", 3, 3
    ) == escalated
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3


def test_recorded_not_dispatched_intent_does_not_block_new_intent(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-recorded-safe")
    first = _create_intent(
        ctx,
        operation_id="op-recorded-first",
        idempotency_key="key-recorded-first",
        operation_type="prepare_isolation",
        now=1_010,
    )
    assert first.applied is True
    assert first.record.state == "recorded_not_dispatched"

    # A provably effect-free recorded intent does not permanently block later
    # intents on the same card/run.
    second = _create_intent(
        ctx,
        operation_id="op-recorded-second",
        idempotency_key="key-recorded-second",
        operation_type="run_tests",
        now=1_011,
    )
    assert second.applied is True
    assert second.record.state == "recorded_not_dispatched"
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 2
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 2

    # Once one intent may have started an effect, new intents are blocked,
    # while exact-key readback of another committed intent still replays.
    dispatched = _mark_dispatch(
        first.record,
        transition_id="dispatch-recorded-first",
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert dispatched.state == "side_effect_may_have_started"
    _expect_reason(
        lambda: _create_intent(
            ctx,
            operation_id="op-recorded-third",
            idempotency_key="key-recorded-third",
            operation_type="push_branch",
            now=1_030,
        ),
        "reconciliation_required",
    )
    replay_second = _create_intent(
        ctx,
        operation_id="op-recorded-second",
        idempotency_key="key-recorded-second",
        operation_type="run_tests",
        now=1_031,
    )
    assert replay_second.applied is False
    assert replay_second.replayed is True
    assert replay_second.record == second.record
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 2
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3


def test_terminal_reconciled_intent_does_not_block_later_intent(
    seeded_users,
    seeded_agent,
):
    for outcome, suffix in (
        ("confirmed_failed", "failed"),
        ("confirmed_succeeded", "succeeded"),
    ):
        ctx, ambiguous = _ambiguous_context(
            seeded_users,
            seeded_agent,
            key=f"c6c1-terminal-{suffix}",
        )
        resolved = _reconcile(
            ambiguous,
            seeded_users,
            reconciliation_id=f"recon-terminal-{suffix}",
            outcome=outcome,
            external_id=f"ext-terminal-{suffix}",
            now=1_040,
        )
        assert resolved.applied is True
        assert resolved.record.state == outcome
        assert resolved.record.version == 4

        new_intent = _create_intent(
            ctx,
            operation_id=f"op-after-terminal-{suffix}",
            idempotency_key=f"key-after-terminal-{suffix}",
            operation_type="push_branch",
            now=1_100,
        )
        assert new_intent.applied is True
        assert new_intent.replayed is False
        assert new_intent.record.state == "recorded_not_dispatched"
        assert new_intent.record.operation_id == f"op-after-terminal-{suffix}"
        assert _fresh_scalar(
            f"SELECT COUNT(*) FROM {INTENT_TABLE} WHERE run_id = ?",
            (ctx["run"].run_id,),
        ) == 2
        assert _fresh_scalar(
            f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id IN (?, ?)",
            (ambiguous.operation_id, new_intent.record.operation_id),
        ) == 5


def test_unresolved_intent_does_not_block_unrelated_card(
    seeded_users,
    seeded_agent,
):
    ctx_a, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-unrelated-card-a",
    )
    ctx_b = _context(
        seeded_users,
        seeded_agent,
        key="c6c1-unrelated-card-b",
    )
    assert ctx_b["card_id"] != ctx_a["card_id"]
    assert ctx_b["run"].run_id != ctx_a["run"].run_id

    created_b = _create_intent(ctx_b, now=1_100)
    assert created_b.applied is True
    assert created_b.record.state == "recorded_not_dispatched"
    _expect_reason(
        lambda: _create_intent(
            ctx_a,
            operation_id="op-unrelated-card-blocked",
            idempotency_key="key-unrelated-card-blocked",
            operation_type="push_branch",
            now=1_101,
        ),
        "reconciliation_required",
    )
    assert _assert_untouched(
        ambiguous.operation_id, "ambiguous", 3, 3
    ) == ambiguous
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 2
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 4


def test_concurrent_new_key_attempts_cannot_bypass_unresolved_intent(
    seeded_users,
    seeded_agent,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-concurrent-bypass",
    )
    barrier = threading.Barrier(2)

    def attempt(index: int):
        barrier.wait(timeout=10)
        try:
            return (
                "ok",
                _create_intent(
                    ctx,
                    operation_id=f"op-concurrent-bypass-{index}",
                    idempotency_key=f"key-concurrent-bypass-{index}",
                    operation_type="push_branch",
                    now=1_100,
                ),
            )
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, range(2)))

    assert [status for status, _ in outcomes] == ["error", "error"]
    assert all(
        getattr(error, "reason", None) == "reconciliation_required"
        for _, error in outcomes
    )
    assert _assert_untouched(
        ambiguous.operation_id, "ambiguous", 3, 3
    ) == ambiguous
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3


# ---------------------------------------------------------------------------
# 2. Concurrent state transitions
# ---------------------------------------------------------------------------


def test_concurrent_dispatch_same_expected_version_has_one_winner(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-dispatch-race")
    created = _create_intent(ctx, now=1_010).record
    barrier = threading.Barrier(2)

    def attempt(transition_id: str):
        barrier.wait(timeout=10)
        try:
            return (
                "ok",
                _mark_dispatch(
                    created,
                    transition_id=transition_id,
                    now=1_020,
                    authority=ctx["authority"],
                    credential=ctx["credential"],
                ),
            )
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(attempt, ["dispatch-race-a", "dispatch-race-b"])
        )

    winners = [
        value for status, value in outcomes if status == "ok" and value.applied
    ]
    losers = [value for status, value in outcomes if status == "error"]
    assert len(winners) == 1
    assert len(losers) == 1
    assert getattr(losers[0], "reason", None) in {
        "dispatch_already_started",
        "operation_version_conflict",
    }
    committed = _fresh_row(
        f"SELECT state, version, dispatch_started_at FROM {INTENT_TABLE} "
        "WHERE operation_id = ?",
        (created.operation_id,),
    )
    assert committed == {
        "state": "side_effect_may_have_started",
        "version": 2,
        "dispatch_started_at": 1_020,
    }
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id = ?",
        (created.operation_id,),
    ) == 2
    assert _assert_untouched(
        created.operation_id, "side_effect_may_have_started", 2, 2
    ).dispatch_started_at == 1_020


def test_concurrent_outcome_same_expected_version_has_one_winner(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-outcome-race")
    created = _create_intent(ctx, now=1_010).record
    dispatched = _mark_dispatch(
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    barrier = threading.Barrier(2)

    def attempt(spec):
        transition_id, reason = spec
        barrier.wait(timeout=10)
        try:
            result = _ambiguity(
                dispatched,
                transition_id=transition_id,
                reason=reason,
                now=1_030,
                authority=ctx["authority"],
                credential=ctx["credential"],
            )
            return ("ok", (result, reason))
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    specs = [
        ("outcome-race-a", "response_lost"),
        ("outcome-race-b", "provider_timeout"),
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, specs))

    winners = [
        value
        for status, value in outcomes
        if status == "ok" and value[0].applied
    ]
    losers = [value for status, value in outcomes if status == "error"]
    assert len(winners) == 1
    assert len(losers) == 1
    assert getattr(losers[0], "reason", None) == "reconciliation_required"
    winner_result, winner_reason = winners[0]
    committed = _fresh_row(
        f"SELECT state, version, reconciliation_reason, completed_at "
        f"FROM {INTENT_TABLE} WHERE operation_id = ?",
        (created.operation_id,),
    )
    assert committed == {
        "state": "ambiguous",
        "version": 3,
        "reconciliation_reason": winner_reason,
        "completed_at": None,
    }
    assert winner_result.record.state == "ambiguous"
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id = ?",
        (created.operation_id,),
    ) == 3
    events = intents.list_operation_intent_events(created.operation_id)
    assert [event.event_seq for event in events] == [1, 2, 3]
    assert [event.version for event in events] == [1, 2, 3]
    assert events[-1].reason == winner_reason


def test_concurrent_reconciliation_same_expected_version_terminal_lock(
    seeded_users,
    seeded_agent,
):
    _ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-reconcile-race",
    )
    evidence = _verified_evidence(
        ambiguous,
        external_id="ext-race",
        outcome="confirmed_succeeded",
        now=1_040,
    )
    barrier = threading.Barrier(2)

    def attempt(reconciliation_id: str):
        barrier.wait(timeout=10)
        try:
            return (
                "ok",
                intents.reconcile_operation_intent(
                    operation_id=ambiguous.operation_id,
                    expected_version=ambiguous.version,
                    reconciliation_id=reconciliation_id,
                    actor=_human(seeded_users, "member"),
                    evidence=evidence,
                    now=1_040,
                    reason="read_only_evidence",
                    metadata={
                        "source_kind": "provider_read_only_api",
                        "http_status": 200,
                    },
                ),
            )
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(
            pool.map(attempt, ["recon-race-a", "recon-race-b"])
        )

    winners = [
        value for status, value in outcomes if status == "ok" and value.applied
    ]
    losers = [value for status, value in outcomes if status == "error"]
    assert len(winners) == 1
    assert len(losers) == 1
    assert getattr(losers[0], "reason", None) == "terminal_state"
    committed = _fresh_row(
        f"SELECT state, version, external_operation_id, completed_at "
        f"FROM {INTENT_TABLE} WHERE operation_id = ?",
        (ambiguous.operation_id,),
    )
    assert committed == {
        "state": "confirmed_succeeded",
        "version": 4,
        "external_operation_id": "ext-race",
        "completed_at": 1_040,
    }
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id = ?",
        (ambiguous.operation_id,),
    ) == 4
    events = intents.list_operation_intent_events(ambiguous.operation_id)
    assert [event.event_seq for event in events] == [1, 2, 3, 4]
    assert [event.version for event in events] == [1, 2, 3, 4]


def test_concurrent_identical_reconciliation_replays_once(
    seeded_users,
    seeded_agent,
):
    _ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-reconcile-identical-race",
    )
    evidence = _verified_evidence(
        ambiguous,
        external_id="ext-identical",
        outcome="confirmed_failed",
        now=1_040,
    )
    barrier = threading.Barrier(2)

    def attempt(_):
        barrier.wait(timeout=10)
        try:
            return (
                "ok",
                intents.reconcile_operation_intent(
                    operation_id=ambiguous.operation_id,
                    expected_version=ambiguous.version,
                    reconciliation_id="recon-identical",
                    actor=_human(seeded_users, "admin"),
                    evidence=evidence,
                    now=1_040,
                    reason="read_only_evidence",
                ),
            )
        except Exception as error:  # noqa: BLE001 - asserted below
            return ("error", error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, range(2)))

    assert [status for status, _ in outcomes] == ["ok", "ok"]
    results = [value for _, value in outcomes]
    assert sum(1 for result in results if result.applied) == 1
    assert sum(1 for result in results if result.replayed) == 1
    assert results[0].record == results[1].record
    assert results[0].record.state == "confirmed_failed"
    assert results[0].record.version == 4
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id = ?",
        (ambiguous.operation_id,),
    ) == 4


# ---------------------------------------------------------------------------
# 3. Crash windows, restart safety, and blocked ambiguity
# ---------------------------------------------------------------------------


def test_restart_after_intent_commit_before_dispatch_requires_new_marker(
    seeded_users,
    seeded_agent,
    monkeypatch,
    tmp_path,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-restart-before-marker")
    created = _create_intent(ctx, now=1_010).record
    path = _restart_on_copy(monkeypatch, tmp_path, "restart-before-marker.db")
    assert path.exists()

    reloaded = intents.get_operation_intent(created.operation_id)
    assert reloaded == created
    assert reloaded.state == "recorded_not_dispatched"
    assert reloaded.dispatch_started_at is None
    assert len(intents.list_operation_intent_events(created.operation_id)) == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1

    # No automatic dispatch or inferred outcome exists after reopening the DB.
    assert intents.get_operation_intent(created.operation_id).state == (
        "recorded_not_dispatched"
    )
    dispatched = _mark_dispatch(
        reloaded,
        transition_id="dispatch-after-restart",
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    )
    assert dispatched.applied is True
    assert dispatched.record.state == "side_effect_may_have_started"
    assert dispatched.record.version == 2
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id = ?",
        (created.operation_id,),
    ) == 2


def test_restart_after_dispatch_marker_never_redispatches_or_infers_outcome(
    seeded_users,
    seeded_agent,
    monkeypatch,
    tmp_path,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-restart-after-marker")
    created = _create_intent(ctx, now=1_010).record
    dispatched = _mark_dispatch(
        created,
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert dispatched.state == "side_effect_may_have_started"
    _restart_on_copy(monkeypatch, tmp_path, "restart-after-marker.db")

    reloaded = intents.get_operation_intent(created.operation_id)
    assert reloaded == dispatched
    assert reloaded.dispatch_started_at == 1_020
    assert len(intents.list_operation_intent_events(created.operation_id)) == 2

    # A second dispatch marker and any invented confirmed outcome are rejected.
    _expect_reason(
        lambda: _mark_dispatch(
            reloaded,
            transition_id="dispatch-after-restart-retry",
            now=1_030,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "dispatch_already_started",
    )
    for outcome, reason in (
        ("confirmed_succeeded", "provider_ack_success"),
        ("confirmed_failed", "provider_ack_failed"),
    ):
        _expect_reason(
            lambda outcome=outcome, reason=reason: (
                intents.record_operation_outcome(
                    operation_id=reloaded.operation_id,
                    outcome=outcome,
                    expected_version=reloaded.version,
                    transition_id=f"invented-{outcome}",
                    reason=reason,
                    authority=ctx["authority"],
                    credential=ctx["credential"],
                    now=1_030,
                )
            ),
            "verification_required",
        )
    _expect_reason(
        lambda: _reconcile(
            reloaded,
            seeded_users,
            reconciliation_id="recon-before-ambiguity",
            now=1_040,
        ),
        "invalid_transition",
    )
    _assert_untouched(
        created.operation_id, "side_effect_may_have_started", 2, 2
    )

    # A worker may still honestly record ambiguity after restart, but that
    # ambiguity remains blocked until trusted human reconciliation.
    ambiguous = _ambiguity(
        reloaded,
        transition_id="ambiguity-after-restart",
        reason="response_lost",
        now=1_031,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert ambiguous.state == "ambiguous"
    assert ambiguous.version == 3
    _assert_untouched(created.operation_id, "ambiguous", 3, 3)


def test_lost_acknowledgement_ambiguity_after_restart_blocks_until_reconciliation(
    seeded_users,
    seeded_agent,
    monkeypatch,
    tmp_path,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-lost-ack-restart",
    )
    _restart_on_copy(monkeypatch, tmp_path, "restart-ambiguous.db")
    reloaded = intents.get_operation_intent(ambiguous.operation_id)
    assert reloaded == ambiguous

    # Nothing automatically dispatches, retries, or infers failure/success.
    _expect_reason(
        lambda: _mark_dispatch(
            reloaded,
            transition_id="dispatch-after-ambiguous-restart",
            now=1_050,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "reconciliation_required",
    )
    _expect_reason(
        lambda: _ambiguity(
            reloaded,
            transition_id="outcome-after-ambiguous-restart",
            reason="response_lost",
            now=1_051,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "reconciliation_required",
    )
    _expect_reason(
        lambda: intents.record_operation_outcome(
            operation_id=reloaded.operation_id,
            outcome="confirmed_succeeded",
            expected_version=reloaded.version,
            transition_id="invented-after-restart",
            reason="provider_ack_success",
            authority=ctx["authority"],
            credential=ctx["credential"],
            now=1_052,
        ),
        "verification_required",
    )
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=reloaded.operation_id,
            expected_version=reloaded.version,
            reconciliation_id="recon-unavailable-after-restart",
            actor=_human(seeded_users, "member"),
            evidence=None,
            now=1_053,
            reason="read_only_evidence",
        ),
        "reconciliation_unavailable",
    )
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=reloaded.operation_id,
            expected_version=reloaded.version,
            reconciliation_id="recon-fabricated-after-restart",
            actor=_human(seeded_users, "member"),
            evidence=_observation(reloaded),
            now=1_054,
            reason="read_only_evidence",
        ),
        "untrusted_evidence",
    )
    _assert_untouched(ambiguous.operation_id, "ambiguous", 3, 3)
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3

    # Only trusted sealed evidence + authenticated human resolves it.
    resolved = _reconcile(
        reloaded,
        seeded_users,
        reconciliation_id="recon-trusted-after-restart",
        outcome="confirmed_succeeded",
        external_id="provider-ext-verified",
        now=1_060,
    )
    assert resolved.applied is True
    assert resolved.record.state == "confirmed_succeeded"
    assert resolved.record.version == 4
    assert resolved.record.completed_at == 1_060
    assert resolved.record.external_operation_id == "provider-ext-verified"
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 4


def test_new_fencing_token_cannot_clear_or_dispatch_existing_unresolved_intent(
    seeded_users,
    seeded_agent,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-new-fence-old-intent",
        now=1_000,
        lease_expires_at=1_100,
    )
    recovered = agent_run_service.recover_stale_claim(
        run_id=ctx["run"].run_id,
        actor_id=seeded_users["admin"]["id"],
        actor_role="admin",
        expected_fencing_token=ctx["run"].fencing_token,
        now=1_100,
    )
    assert recovered.claim_state == "expired"

    replacement = agent_run_service.claim_agent_run(
        card_id=ctx["card_id"],
        agent_id=ctx["agent_id"],
        requested_by=seeded_users["member"]["id"],
        idempotency_key="c6c1-new-fence-replacement-claim",
        now=1_120,
        lease_expires_at=5_000,
    )
    assert replacement.created is True
    assert replacement.run.fencing_token > ctx["run"].fencing_token

    # Old worker credential against the old intent/claim fails closed.
    _expect_reason_in(
        lambda: _mark_dispatch(
            ambiguous,
            transition_id="old-fence-bypass-old-worker",
            now=1_130,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        {
            "claim_not_active",
            "lease_expired",
            "stale_fencing_token",
            "reconciliation_required",
        },
    )
    # New worker credential cannot adopt or dispatch the old unresolved intent.
    new_authority = _authority()
    new_credential = _credential(
        new_authority,
        now=1_120,
        ttl_seconds=9_000,
        worker_id="worker-local-2",
    )
    _expect_reason_in(
        lambda: _mark_dispatch(
            ambiguous,
            transition_id="new-fence-bypass-new-worker",
            now=1_130,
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
        lambda: _ambiguity(
            ambiguous,
            transition_id="new-fence-outcome-old-intent",
            now=1_131,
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
    _assert_untouched(ambiguous.operation_id, "ambiguous", 3, 3)

    # The unresolved intent still requires explicit evidence-based resolution.
    resolved = _reconcile(
        ambiguous,
        seeded_users,
        reconciliation_id="recon-old-intent-after-new-fence",
        outcome="confirmed_failed",
        external_id="ext-old-intent",
        now=1_140,
    )
    assert resolved.applied is True
    assert resolved.record.state == "confirmed_failed"
    assert resolved.record.version == 4


# ---------------------------------------------------------------------------
# 4. Lease, fencing, assignment, role, and credential authorization
# ---------------------------------------------------------------------------


def test_expired_lease_stale_fence_and_recovered_claim_block_transitions(
    seeded_users,
    seeded_agent,
):
    # Expired lease blocks dispatch marker.
    lease_ctx = _context(
        seeded_users,
        seeded_agent,
        key="c6c1-expired-lease-dispatch",
        now=1_000,
        lease_expires_at=1_100,
    )
    lease_intent = _create_intent(lease_ctx, now=1_010).record
    _expect_reason(
        lambda: _mark_dispatch(
            lease_intent,
            now=1_100,
            authority=lease_ctx["authority"],
            credential=lease_ctx["credential"],
        ),
        "lease_expired",
    )
    _assert_untouched(lease_intent.operation_id, "recorded_not_dispatched", 1, 1)

    # Expired lease blocks recording ambiguity after a previously committed marker.
    outcome_ctx = _context(
        seeded_users,
        seeded_agent,
        key="c6c1-expired-lease-outcome",
        now=1_000,
        lease_expires_at=1_100,
    )
    outcome_created = _create_intent(outcome_ctx, now=1_010).record
    outcome_dispatched = _mark_dispatch(
        outcome_created,
        now=1_020,
        authority=outcome_ctx["authority"],
        credential=outcome_ctx["credential"],
    ).record
    _expect_reason(
        lambda: _ambiguity(
            outcome_dispatched,
            now=1_100,
            authority=outcome_ctx["authority"],
            credential=outcome_ctx["credential"],
        ),
        "lease_expired",
    )
    _assert_untouched(
        outcome_dispatched.operation_id,
        "side_effect_may_have_started",
        2,
        2,
    )

    # Stale fencing token in the authoritative run row blocks dispatch marker
    # and outcome transition and writes nothing.
    stale_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-stale-fence-transition"
    )
    stale_created = _create_intent(stale_ctx, now=1_010).record
    _execute_sql(
        "UPDATE agent_runs SET fencing_token = fencing_token + 100 WHERE id = ?",
        (stale_ctx["run"].run_id,),
    )
    _expect_reason(
        lambda: _mark_dispatch(
            stale_created,
            now=1_020,
            authority=stale_ctx["authority"],
            credential=stale_ctx["credential"],
        ),
        "stale_fencing_token",
    )
    _assert_untouched(
        stale_created.operation_id, "recorded_not_dispatched", 1, 1
    )

    stale_outcome_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-stale-fence-outcome"
    )
    stale_out_created = _create_intent(
        stale_outcome_ctx, now=1_010
    ).record
    stale_dispatched = _mark_dispatch(
        stale_out_created,
        now=1_020,
        authority=stale_outcome_ctx["authority"],
        credential=stale_outcome_ctx["credential"],
    ).record
    _execute_sql(
        "UPDATE agent_runs SET fencing_token = fencing_token + 100 WHERE id = ?",
        (stale_outcome_ctx["run"].run_id,),
    )
    _expect_reason(
        lambda: _ambiguity(
            stale_dispatched,
            now=1_030,
            authority=stale_outcome_ctx["authority"],
            credential=stale_outcome_ctx["credential"],
        ),
        "stale_fencing_token",
    )
    _assert_untouched(
        stale_dispatched.operation_id, "side_effect_may_have_started", 2, 2
    )

    # Recovered claim blocks the old worker even while the old lease time is
    # not otherwise relevant.
    recovered_ctx = _context(
        seeded_users,
        seeded_agent,
        key="c6c1-recovered-claim",
        now=1_000,
        lease_expires_at=1_100,
    )
    recovered_intent = _create_intent(recovered_ctx, now=1_010).record
    recovered = agent_run_service.recover_stale_claim(
        run_id=recovered_ctx["run"].run_id,
        actor_id=seeded_users["admin"]["id"],
        actor_role="admin",
        expected_fencing_token=recovered_ctx["run"].fencing_token,
        now=1_100,
    )
    assert recovered.claim_state == "expired"
    _expect_reason(
        lambda: _mark_dispatch(
            recovered_intent,
            now=1_110,
            authority=recovered_ctx["authority"],
            credential=recovered_ctx["credential"],
        ),
        "claim_not_active",
    )
    _assert_untouched(
        recovered_intent.operation_id, "recorded_not_dispatched", 1, 1
    )


def test_assignment_card_status_and_agent_role_drift_fail_closed(
    seeded_users,
    seeded_agent,
):
    other_agent_id = database.create_user(
        "test-agent-2",
        "synthetic-password-hash-not-a-secret",
        "agent",
        "2026-01-01T00:00:00+00:00",
    )
    assert other_agent_id != seeded_agent["id"]

    # Reassigned card blocks dispatch marker and leaves recorded boundary intact.
    reassigned = _context(
        seeded_users, seeded_agent, key="c6c1-card-reassigned"
    )
    reassigned_intent = _create_intent(reassigned, now=1_010).record
    _set_card_fields(reassigned["card_id"], assignee_id=other_agent_id)
    _expect_reason(
        lambda: _mark_dispatch(
            reassigned_intent,
            now=1_020,
            authority=reassigned["authority"],
            credential=reassigned["credential"],
        ),
        "card_assignment_mismatch",
    )
    _assert_untouched(
        reassigned_intent.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Assignee removed.
    unassigned = _context(
        seeded_users, seeded_agent, key="c6c1-card-unassigned"
    )
    unassigned_intent = _create_intent(unassigned, now=1_010).record
    _set_card_fields(unassigned["card_id"], assignee_id=None)
    _expect_reason(
        lambda: _mark_dispatch(
            unassigned_intent,
            now=1_020,
            authority=unassigned["authority"],
            credential=unassigned["credential"],
        ),
        "card_assignment_missing",
    )
    _assert_untouched(
        unassigned_intent.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Card no longer Ready blocks outcome recording after marker commit.
    not_ready = _context(
        seeded_users, seeded_agent, key="c6c1-card-not-ready"
    )
    not_ready_created = _create_intent(not_ready, now=1_010).record
    not_ready_dispatched = _mark_dispatch(
        not_ready_created,
        now=1_020,
        authority=not_ready["authority"],
        credential=not_ready["credential"],
    ).record
    _set_card_fields(not_ready["card_id"], status="in_progress")
    _expect_reason(
        lambda: _ambiguity(
            not_ready_dispatched,
            now=1_030,
            authority=not_ready["authority"],
            credential=not_ready["credential"],
        ),
        "card_not_ready",
    )
    _assert_untouched(
        not_ready_dispatched.operation_id,
        "side_effect_may_have_started",
        2,
        2,
    )

    # Agent role revoked/changed blocks creation and dispatch.
    revoked_role = _context(
        seeded_users, seeded_agent, key="c6c1-agent-role-revoked"
    )
    revoked_role_intent = _create_intent(
        revoked_role, now=1_010
    ).record
    fresh_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-agent-role-revoked-create"
    )
    fresh_fp = _fingerprint(fresh_ctx)
    _execute_sql(
        "UPDATE users SET role = 'member' WHERE id = ?",
        (seeded_agent["id"],),
    )
    _expect_reason(
        lambda: _mark_dispatch(
            revoked_role_intent,
            now=1_020,
            authority=revoked_role["authority"],
            credential=revoked_role["credential"],
        ),
        "agent_identity_invalid",
    )
    _assert_untouched(
        revoked_role_intent.operation_id, "recorded_not_dispatched", 1, 1
    )
    _expect_reason(
        lambda: _create_intent(
            fresh_ctx,
            operation_id="op-role-revoked-create",
            idempotency_key="role-revoked-create-key",
            fingerprint=fresh_fp,
            now=1_010,
        ),
        "agent_identity_invalid",
    )
    assert intents.get_operation_intent("op-role-revoked-create") is None


def test_revoked_rotated_expired_forged_and_cross_authority_credentials_rejected(
    seeded_users,
    seeded_agent,
):
    # Revoked credential cannot dispatch or replay creation idempotently.
    revoked_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-cred-revoked"
    )
    revoked_intent = _create_intent(revoked_ctx, now=1_010).record
    revoked_ctx["authority"].revoke_credential(
        credential_id=revoked_ctx["credential"].credential_id,
        now=1_015,
    )
    _expect_reason(
        lambda: _mark_dispatch(
            revoked_intent,
            now=1_020,
            authority=revoked_ctx["authority"],
            credential=revoked_ctx["credential"],
        ),
        "revoked_credential",
    )
    _expect_reason(
        lambda: _create_intent(revoked_ctx, now=1_021),
        "revoked_credential",
    )
    _assert_untouched(
        revoked_intent.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Rotated old credential is revoked; the new generation still verifies.
    rotated_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-cred-rotated"
    )
    rotated_intent = _create_intent(rotated_ctx, now=1_010).record
    rotated_new = rotated_ctx["authority"].rotate_credential(
        credential_id=rotated_ctx["credential"].credential_id,
        now=1_015,
        ttl_seconds=5_000,
    )
    _expect_reason(
        lambda: _mark_dispatch(
            rotated_intent,
            now=1_020,
            authority=rotated_ctx["authority"],
            credential=rotated_ctx["credential"],
        ),
        "revoked_credential",
    )
    _assert_untouched(
        rotated_intent.operation_id, "recorded_not_dispatched", 1, 1
    )
    dispatched = _mark_dispatch(
        rotated_intent,
        now=1_021,
        authority=rotated_ctx["authority"],
        credential=rotated_new,
    )
    assert dispatched.applied is True
    assert dispatched.record.state == "side_effect_may_have_started"

    # Expired credential rejected on dispatch.
    expired_authority = _authority(max_ttl_seconds=10_000)
    expired_credential = expired_authority.issue_credential(
        worker_id="worker-local-1",
        scopes=frozenset(ALLOWED_SCOPES),
        now=1_000,
        ttl_seconds=100,
    )
    expired_ctx = _context(
        seeded_users,
        seeded_agent,
        key="c6c1-cred-expired",
        authority=expired_authority,
        credential=expired_credential,
    )
    expired_intent = _create_intent(expired_ctx, now=1_010).record
    _expect_reason(
        lambda: _mark_dispatch(
            expired_intent,
            now=1_100,
            authority=expired_authority,
            credential=expired_credential,
        ),
        "expired_credential",
    )
    _assert_untouched(
        expired_intent.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Forged credential (tampered secret or authority) rejected.
    forged_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-cred-forged"
    )
    forged_intent = _create_intent(forged_ctx, now=1_010).record
    genuine = forged_ctx["credential"]
    forged_wrong_secret = trust.WorkerCredential(
        credential_id=genuine.credential_id,
        secret=genuine.secret + "-tampered",
        worker_id=genuine.worker_id,
        scopes=genuine.scopes,
        issued_at=genuine.issued_at,
        expires_at=genuine.expires_at,
        generation=genuine.generation,
        authority_id=genuine.authority_id,
    )
    forged_wrong_authority = trust.WorkerCredential(
        credential_id=genuine.credential_id,
        secret=genuine.secret,
        worker_id=genuine.worker_id,
        scopes=genuine.scopes,
        issued_at=genuine.issued_at,
        expires_at=genuine.expires_at,
        generation=genuine.generation,
        authority_id="foreign-authority-id",
    )
    for bad_credential in (forged_wrong_secret, forged_wrong_authority, object()):
        _expect_reason(
            lambda bad_credential=bad_credential: _mark_dispatch(
                forged_intent,
                now=1_020,
                authority=forged_ctx["authority"],
                credential=bad_credential,
            ),
            "invalid_credential",
        )
    _assert_untouched(
        forged_intent.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Cross-authority credential rejected.
    cross_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-cred-cross-authority"
    )
    cross_intent = _create_intent(cross_ctx, now=1_010).record
    other_authority = _authority()
    other_credential = _credential(
        other_authority,
        now=1_000,
        worker_id="worker-local-1",
    )
    _expect_reason(
        lambda: _mark_dispatch(
            cross_intent,
            now=1_020,
            authority=cross_ctx["authority"],
            credential=other_credential,
        ),
        "invalid_credential",
    )
    _assert_untouched(
        cross_intent.operation_id, "recorded_not_dispatched", 1, 1
    )

    # Wrong worker identity and insufficient scope rejected.
    wrong_worker = _credential(
        cross_ctx["authority"],
        now=1_000,
        worker_id="worker-local-other",
    )
    _expect_reason(
        lambda: _mark_dispatch(
            cross_intent,
            now=1_020,
            authority=cross_ctx["authority"],
            credential=wrong_worker,
        ),
        "invalid_credential",
    )
    cleanup_ctx = _context(
        seeded_users, seeded_agent, key="c6c1-cred-insufficient-scope"
    )
    narrow = _credential(
        cleanup_ctx["authority"],
        scopes={"run.execute"},
        now=1_000,
        worker_id="worker-local-1",
    )
    cleanup_fp = _fingerprint(
        cleanup_ctx, operation_type="cleanup"
    )
    _expect_reason(
        lambda: _create_intent(
            cleanup_ctx,
            operation_id="op-cleanup-narrow",
            operation_type="cleanup",
            fingerprint=cleanup_fp,
            credential=narrow,
            now=1_010,
        ),
        "insufficient_scope",
    )
    assert intents.get_operation_intent("op-cleanup-narrow") is None


def test_human_escalation_and_reconciliation_authorization_cannot_be_forged(
    seeded_users,
    seeded_agent,
):
    _ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-human-authorization",
    )
    operation_id = ambiguous.operation_id

    # Agent role and malformed principals rejected by shape.
    _expect_reason(
        lambda: intents.mark_operation_reconciliation_required(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            transition_id="escalate-agent-role",
            actor=lifecycle.HumanPrincipal(
                actor_id=seeded_agent["id"], role="agent"
            ),
            now=1_040,
            reason="worker_interrupted",
        ),
        "reconciliation_authority_required",
    )
    _expect_reason(
        lambda: intents.mark_operation_reconciliation_required(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            transition_id="escalate-bad-actor",
            actor=lifecycle.HumanPrincipal(actor_id=0, role="admin"),
            now=1_040,
            reason="worker_interrupted",
        ),
        "reconciliation_authority_required",
    )
    _expect_reason(
        lambda: intents.mark_operation_reconciliation_required(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            transition_id="escalate-role-spoof",
            actor=lifecycle.HumanPrincipal(
                actor_id=seeded_users["member"]["id"], role="admin"
            ),
            now=1_040,
            reason="worker_interrupted",
        ),
        "reconciliation_authority_required",
    )

    # Downgraded human DB role blocks both escalation and reconciliation,
    # including idempotent reconciliation retry paths.
    _execute_sql(
        "UPDATE users SET role = 'agent' WHERE id = ?",
        (seeded_users["member"]["id"],),
    )
    evidence = _verified_evidence(
        ambiguous,
        external_id="ext-auth",
        now=1_040,
    )
    _expect_reason(
        lambda: intents.mark_operation_reconciliation_required(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            transition_id="escalate-downgraded-member",
            actor=_human(seeded_users, "member"),
            now=1_040,
            reason="worker_interrupted",
        ),
        "reconciliation_authority_required",
    )
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            reconciliation_id="recon-downgraded-member",
            actor=_human(seeded_users, "member"),
            evidence=evidence,
            now=1_040,
            reason="read_only_evidence",
        ),
        "reconciliation_authority_required",
    )
    _assert_untouched(operation_id, "ambiguous", 3, 3)

    # Restoring the member role allows audited escalation; replay remains
    # authorized by the verified actor and idempotent.
    _execute_sql(
        "UPDATE users SET role = 'member' WHERE id = ?",
        (seeded_users["member"]["id"],),
    )
    escalated = intents.mark_operation_reconciliation_required(
        operation_id=operation_id,
        expected_version=ambiguous.version,
        transition_id="escalate-valid-member",
        actor=_human(seeded_users, "member"),
        now=1_041,
        reason="worker_interrupted",
    )
    assert escalated.applied is True
    assert escalated.record.state == "requires_reconciliation"
    assert escalated.record.version == 4
    replayed = intents.mark_operation_reconciliation_required(
        operation_id=operation_id,
        expected_version=ambiguous.version,
        transition_id="escalate-valid-member",
        actor=_human(seeded_users, "member"),
        now=1_042,
        reason="worker_interrupted",
    )
    assert replayed.applied is False
    assert replayed.replayed is True
    assert replayed.record == escalated.record
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 4


# ---------------------------------------------------------------------------
# 5. Reconciliation evidence, manual policy, and idempotency
# ---------------------------------------------------------------------------


def test_reconciliation_rejects_untrusted_contradictory_missing_and_stale_evidence(
    seeded_users,
    seeded_agent,
):
    _ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-evidence-validation",
    )
    operation_id = ambiguous.operation_id
    authority = intents.ReconciliationEvidenceAuthority(
        max_age_seconds=1_000
    )

    # Direct construction/sealing forgery is impossible.
    with pytest.raises(Exception) as excinfo:
        intents.VerifiedOperationEvidence()
    assert getattr(excinfo.value, "reason", None) == "untrusted_evidence"

    class _FakeEvidence:
        _mint_token = object()

    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            reconciliation_id="recon-fake-evidence",
            actor=_human(seeded_users, "member"),
            evidence=_FakeEvidence(),
            now=1_040,
            reason="read_only_evidence",
        ),
        "untrusted_evidence",
    )
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            reconciliation_id="recon-raw-mapping",
            actor=_human(seeded_users, "member"),
            evidence=_observation(ambiguous),
            now=1_040,
            reason="read_only_evidence",
        ),
        "untrusted_evidence",
    )
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            reconciliation_id="recon-missing-evidence",
            actor=_human(seeded_users, "member"),
            evidence=None,
            now=1_040,
            reason="read_only_evidence",
        ),
        "reconciliation_unavailable",
    )

    # Unsupported sources/outcomes/read-only flags.
    bad_sources = [
        "caller_invented_claim",
        "human_review",
        "provider_write_api",
        "local_guess",
    ]
    for index, source_kind in enumerate(bad_sources):
        observation = _observation(ambiguous, source_kind=source_kind)
        _expect_reason(
            lambda observation=observation: (
                authority.verify_read_only_observation(
                    intent=ambiguous,
                    observation=observation,
                    now=1_040,
                )
            ),
            "untrusted_evidence",
        )
    non_read_only = _observation(ambiguous)
    non_read_only["read_only"] = False
    _expect_reason(
        lambda: authority.verify_read_only_observation(
            intent=ambiguous,
            observation=non_read_only,
            now=1_040,
        ),
        "untrusted_evidence",
    )
    for outcome in (
        "ambiguous",
        "requires_reconciliation",
        "succeeded",
        True,
        None,
    ):
        observation = _observation(ambiguous, outcome=outcome)
        _expect_reason(
            lambda observation=observation: (
                authority.verify_read_only_observation(
                    intent=ambiguous,
                    observation=observation,
                    now=1_040,
                )
            ),
            "untrusted_evidence",
        )

    # Identity mismatches.
    for field, value in (
        ("operation_id", "other-op"),
        ("run_id", ambiguous.run_id + 1),
        ("operation_type", "cleanup"),
        ("request_fingerprint", "0" * 64),
    ):
        observation = _observation(ambiguous)
        observation[field] = value
        _expect_reason(
            lambda observation=observation: (
                authority.verify_read_only_observation(
                    intent=ambiguous,
                    observation=observation,
                    now=1_040,
                )
            ),
            "evidence_mismatch",
        )

    # Malformed external ID and stale/future timestamps.
    for external_id in ("", "x" * 129, "bad\nid", None):
        observation = _observation(ambiguous, external_id=external_id)
        _expect_reason(
            lambda observation=observation: (
                authority.verify_read_only_observation(
                    intent=ambiguous,
                    observation=observation,
                    now=1_040,
                )
            ),
            "untrusted_evidence",
        )
    for observed_at, now in (
        (1_041, 1_040),
        (1_000, 2_001),
        (-1, 1_040),
        (True, 1_040),
    ):
        observation = _observation(ambiguous, observed_at=observed_at)
        _expect_reason(
            lambda observation=observation, now=now: (
                authority.verify_read_only_observation(
                    intent=ambiguous,
                    observation=observation,
                    now=now,
                )
            ),
            "untrusted_evidence",
        )

    # Sealed evidence for a different intent cannot resolve this intent.
    other_ctx, other_ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-evidence-other-operation",
    )
    assert other_ctx["run"].run_id != ambiguous.run_id
    other_evidence = _verified_evidence(
        other_ambiguous,
        external_id="ext-other",
        now=1_040,
    )
    _expect_reason(
        lambda: _reconcile(
            ambiguous,
            seeded_users,
            reconciliation_id="recon-other-evidence",
            evidence=other_evidence,
            now=1_040,
        ),
        "evidence_mismatch",
    )
    _assert_untouched(operation_id, "ambiguous", 3, 3)
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 6


def test_contradictory_outcomes_manual_cleanup_review_and_terminal_conflicts(
    seeded_users,
    seeded_agent,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-contradictory-outcomes",
        operation_type="cleanup",
    )
    operation_id = ambiguous.operation_id

    # Destructive cleanup cannot be resolved by read-only provider evidence.
    read_only_failed = _verified_evidence(
        ambiguous,
        external_id="cleanup-ext",
        outcome="confirmed_failed",
        now=1_040,
    )
    _expect_reason(
        lambda: _reconcile(
            ambiguous,
            seeded_users,
            reconciliation_id="recon-cleanup-readonly",
            outcome="confirmed_failed",
            external_id="cleanup-ext",
            evidence=read_only_failed,
            reason="read_only_evidence",
            now=1_040,
        ),
        "human_review_required",
    )
    _assert_untouched(operation_id, "ambiguous", 3, 3)

    admin = _human(seeded_users, "admin")
    human_observation = {
        "source_kind": "human_review",
        "read_only": True,
        "operation_id": ambiguous.operation_id,
        "run_id": ambiguous.run_id,
        "operation_type": ambiguous.operation_type,
        "request_fingerprint": ambiguous.request_fingerprint,
        "external_operation_id": "cleanup-human-1",
        "observed_outcome": "confirmed_succeeded",
        "observed_at": 1_040,
        "reviewer_id": admin.actor_id,
    }
    authority = intents.ReconciliationEvidenceAuthority(
        max_age_seconds=10_000
    )
    # Agent principals cannot supply human-review evidence.
    _expect_reason(
        lambda: authority.verify_human_review(
            intent=ambiguous,
            reviewer=lifecycle.HumanPrincipal(
                actor_id=seeded_agent["id"], role="agent"
            ),
            observation=dict(
                human_observation, reviewer_id=seeded_agent["id"]
            ),
            now=1_040,
        ),
        "human_review_required",
    )
    # Reviewer ID must match the authenticated principal.
    _expect_reason(
        lambda: authority.verify_human_review(
            intent=ambiguous,
            reviewer=_human(seeded_users, "member"),
            observation=human_observation,
            now=1_040,
        ),
        "evidence_mismatch",
    )
    human_evidence = authority.verify_human_review(
        intent=ambiguous,
        reviewer=admin,
        observation=human_observation,
        now=1_040,
    )
    # Human-review evidence bound to admin cannot be reconciled by member.
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            reconciliation_id="recon-cleanup-wrong-actor",
            actor=_human(seeded_users, "member"),
            evidence=human_evidence,
            now=1_040,
            reason="human_review_confirmed",
        ),
        "human_review_required",
    )
    _assert_untouched(operation_id, "ambiguous", 3, 3)

    reconciled = intents.reconcile_operation_intent(
        operation_id=operation_id,
        expected_version=ambiguous.version,
        reconciliation_id="recon-cleanup-admin",
        actor=admin,
        evidence=human_evidence,
        now=1_040,
        reason="human_review_confirmed",
        metadata={
            "source_kind": "human_review",
            "reviewer_id": admin.actor_id,
        },
    )
    assert reconciled.applied is True
    assert reconciled.record.state == "confirmed_succeeded"
    assert reconciled.record.version == 4
    assert reconciled.record.external_operation_id == "cleanup-human-1"

    # Contradictory terminal evidence cannot reopen or alter the outcome.
    # Cleanup requires sealed human-review evidence; admin is the reviewer.
    failed_evidence = _verified_human_evidence(
        ambiguous,
        admin,
        external_id="cleanup-human-1",
        outcome="confirmed_failed",
        observed_at=1_040,
        now=1_041,
    )
    _expect_reason(
        lambda: _reconcile(
            reconciled.record,
            seeded_users,
            reconciliation_id="recon-cleanup-admin",
            outcome="confirmed_failed",
            external_id="cleanup-human-1",
            actor_role="admin",
            evidence=failed_evidence,
            reason="human_review_rejected",
            now=1_041,
        ),
        "idempotency_conflict",
    )
    new_failed_evidence = _verified_human_evidence(
        ambiguous,
        admin,
        external_id="cleanup-other-ext",
        outcome="confirmed_failed",
        observed_at=1_040,
        now=1_042,
    )
    _expect_reason(
        lambda: _reconcile(
            reconciled.record,
            seeded_users,
            reconciliation_id="recon-cleanup-second",
            outcome="confirmed_failed",
            external_id="cleanup-other-ext",
            actor_role="admin",
            evidence=new_failed_evidence,
            reason="human_review_rejected",
            now=1_042,
        ),
        "terminal_state",
    )
    _assert_untouched(operation_id, "confirmed_succeeded", 4, 4)

    # Non-cleanup contradictory success/failure evidence: first confirmed
    # outcome wins, second distinct reconciliation is locked as terminal.
    _ctx2, ambiguous2 = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-contradictory-noncleanup",
        operation_type="push_branch",
    )
    first = _reconcile(
        ambiguous2,
        seeded_users,
        reconciliation_id="recon-push-success",
        outcome="confirmed_succeeded",
        external_id="push-ext-1",
        now=1_040,
    ).record
    assert first.state == "confirmed_succeeded"
    conflicting_evidence = _verified_evidence(
        ambiguous2,
        external_id="push-ext-1",
        outcome="confirmed_failed",
        now=1_041,
    )
    _expect_reason(
        lambda: _reconcile(
            first,
            seeded_users,
            reconciliation_id="recon-push-success",
            outcome="confirmed_failed",
            external_id="push-ext-1",
            evidence=conflicting_evidence,
            now=1_041,
        ),
        "idempotency_conflict",
    )
    _expect_reason(
        lambda: _reconcile(
            first,
            seeded_users,
            reconciliation_id="recon-push-second",
            outcome="confirmed_failed",
            external_id="push-ext-2",
            evidence=_verified_evidence(
                ambiguous2,
                external_id="push-ext-2",
                outcome="confirmed_failed",
                now=1_042,
            ),
            now=1_042,
        ),
        "terminal_state",
    )
    assert _assert_untouched(
        ambiguous2.operation_id, "confirmed_succeeded", 4, 4
    ) == first
    assert _fresh_row(
        f"SELECT reconciliation_reason FROM {INTENT_TABLE} "
        "WHERE operation_id = ?",
        (operation_id,),
    ) == {"reconciliation_reason": "human_review_confirmed"}


def test_worker_confirmed_outcome_claims_and_untrusted_redispatch_are_rejected(
    seeded_users,
    seeded_agent,
):
    ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-untrusted-claims",
    )
    operation_id = ambiguous.operation_id
    for outcome in ("confirmed_succeeded", "confirmed_failed"):
        _expect_reason(
            lambda outcome=outcome: intents.record_operation_outcome(
                operation_id=operation_id,
                outcome=outcome,
                expected_version=ambiguous.version,
                transition_id=f"worker-{outcome}",
                reason="provider_ack_success",
                authority=ctx["authority"],
                credential=ctx["credential"],
                now=1_040,
            ),
            "verification_required",
        )
    _expect_reason(
        lambda: intents.record_operation_outcome(
            operation_id=operation_id,
            outcome="success",
            expected_version=ambiguous.version,
            transition_id="worker-unknown-outcome",
            reason="provider_ack_success",
            authority=ctx["authority"],
            credential=ctx["credential"],
            now=1_040,
        ),
        "invalid_request",
    )
    _expect_reason(
        lambda: intents.record_operation_outcome(
            operation_id=operation_id,
            outcome="ambiguous",
            expected_version=ambiguous.version,
            transition_id="worker-invalid-reason",
            reason="looks_successful",
            authority=ctx["authority"],
            credential=ctx["credential"],
            now=1_040,
        ),
        "invalid_request",
    )
    _expect_reason(
        lambda: _mark_dispatch(
            ambiguous,
            transition_id="redispatch-after-ambiguity",
            now=1_041,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "reconciliation_required",
    )
    _expect_reason(
        lambda: intents.mark_operation_reconciliation_required(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            transition_id="invalid-reason-escalation",
            actor=_human(seeded_users, "admin"),
            now=1_042,
            reason="free text not allowed",
        ),
        "invalid_request",
    )
    _assert_untouched(operation_id, "ambiguous", 3, 3)


def test_reconciliation_metadata_canonicalization_bounds_and_secret_safety(
    seeded_users,
    seeded_agent,
):
    _ctx, ambiguous = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-metadata-validation",
    )
    operation_id = ambiguous.operation_id
    evidence = _verified_evidence(
        ambiguous,
        external_id="ext-meta",
        now=1_040,
    )

    for metadata in (
        {"prompt": SENSITIVE_PAYLOAD_SENTINEL},
        {"command": COMMAND_SENTINEL},
        {"secret": "synthetic-secret-value"},
        {"unknown_key": "x"},
        {"card_text": CARD_DESCRIPTION_SENTINEL},
    ):
        error = _expect_reason(
            lambda metadata=metadata: intents.reconcile_operation_intent(
                operation_id=operation_id,
                expected_version=ambiguous.version,
                reconciliation_id="recon-metadata-reject",
                actor=_human(seeded_users, "member"),
                evidence=evidence,
                now=1_040,
                reason="read_only_evidence",
                metadata=metadata,
            ),
            "sensitive_metadata",
        )
        assert SENSITIVE_PAYLOAD_SENTINEL not in str(error)
        assert COMMAND_SENTINEL not in str(error)
    for metadata in (
        {"source_kind": "x" * 2_000},
        {"source_kind": "not printable\n"},
        {"http_status": 99},
        {"http_status": 600},
        {"http_status": "200"},
        {"observed_at": -1},
        {"reviewer_id": 0},
        {"source_kind": "provider_read_only_api", "http_status": 200} | {
            f"unused_{index}": index for index in range(1)
        },
    ):
        _expect_reason(
            lambda metadata=metadata: intents.reconcile_operation_intent(
                operation_id=operation_id,
                expected_version=ambiguous.version,
                reconciliation_id="recon-metadata-invalid",
                actor=_human(seeded_users, "member"),
                evidence=evidence,
                now=1_040,
                reason="read_only_evidence",
                metadata=metadata,
            ),
            "sensitive_metadata" if "unused_0" in metadata else "invalid_request",
        )
    _expect_reason(
        lambda: intents.reconcile_operation_intent(
            operation_id=operation_id,
            expected_version=ambiguous.version,
            reconciliation_id="recon-metadata-type",
            actor=_human(seeded_users, "member"),
            evidence=evidence,
            now=1_040,
            reason="read_only_evidence",
            metadata=[("source_kind", "provider_read_only_api")],
        ),
        "invalid_request",
    )
    _assert_untouched(operation_id, "ambiguous", 3, 3)

    # Canonical metadata ordering replays identically.
    first_metadata = {
        "source_kind": "provider_read_only_api",
        "http_status": 200,
    }
    first = intents.reconcile_operation_intent(
        operation_id=operation_id,
        expected_version=ambiguous.version,
        reconciliation_id="recon-metadata-canonical",
        actor=_human(seeded_users, "member"),
        evidence=evidence,
        now=1_040,
        reason="read_only_evidence",
        metadata=first_metadata,
    )
    assert first.applied is True
    replay = intents.reconcile_operation_intent(
        operation_id=operation_id,
        expected_version=ambiguous.version,
        reconciliation_id="recon-metadata-canonical",
        actor=_human(seeded_users, "member"),
        evidence=evidence,
        now=1_041,
        reason="read_only_evidence",
        metadata={
            "http_status": 200,
            "source_kind": "provider_read_only_api",
        },
    )
    assert replay.applied is False
    assert replay.replayed is True
    assert replay.record == first.record
    assert first.record.reconciliation_metadata == first_metadata
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 4
    stored_metadata = _fresh_scalar(
        f"SELECT reconciliation_metadata FROM {INTENT_TABLE} "
        "WHERE operation_id = ?",
        (operation_id,),
    )
    assert stored_metadata == (
        '{"http_status":200,"source_kind":"provider_read_only_api"}'
    )

    # Characterize persisted-field replay scope: matching event fields replay
    # even when unpersisted evidence provenance timestamps differ, because
    # evidence source_kind/observed_at are only in metadata when caller supplies
    # them. This is documented as a residual limitation, not a state change.
    _ctx2, ambiguous2 = _ambiguous_context(
        seeded_users,
        seeded_agent,
        key="c6c1-reconciliation-provenance-replay",
    )
    evidence_a = _verified_evidence(
        ambiguous2,
        external_id="ext-prov",
        outcome="confirmed_failed",
        observed_at=1_035,
        now=1_040,
    )
    first2 = _reconcile(
        ambiguous2,
        seeded_users,
        reconciliation_id="recon-provenance",
        outcome="confirmed_failed",
        external_id="ext-prov",
        evidence=evidence_a,
        now=1_040,
    )
    assert first2.applied is True
    evidence_b = _verified_evidence(
        ambiguous2,
        external_id="ext-prov",
        outcome="confirmed_failed",
        observed_at=1_039,
        now=1_040,
    )
    replay2 = _reconcile(
        first2.record,
        seeded_users,
        reconciliation_id="recon-provenance",
        outcome="confirmed_failed",
        external_id="ext-prov",
        evidence=evidence_b,
        now=1_041,
    )
    assert replay2.applied is False
    assert replay2.replayed is True
    assert replay2.record == first2.record
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id = ?",
        (ambiguous2.operation_id,),
    ) == 4


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Confirmed schema hardening gap C6c-1-2a (low): the ADR requires a "
        "closed reason code with no free text, but the DDL CHECK only bounds "
        "length, so direct SQL accepts a free-text intent reconciliation_reason."
    ),
)
def test_database_checks_reject_free_text_intent_reconciliation_reason(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-schema-reason")
    with pytest.raises(sqlite3.IntegrityError):
        _raw_intent_insert(
            ctx,
            operation_id="raw-free-text-reason",
            idempotency_key="raw-key-reason",
            reconciliation_reason="operator free text not a closed reason",
        )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Confirmed schema hardening gap C6c-1-2b (low): the ADR requires a "
        "lowercase canonical SHA-256 hex fingerprint, but the DDL CHECK only "
        "bounds length, so direct SQL accepts 64 non-hex characters."
    ),
)
def test_database_checks_reject_non_hex_request_fingerprint(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-schema-fingerprint")
    with pytest.raises(sqlite3.IntegrityError):
        _raw_intent_insert(
            ctx,
            operation_id="raw-non-hex-fingerprint",
            idempotency_key="raw-key-fingerprint",
            request_fingerprint="z" * 64,
        )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Confirmed schema hardening gap C6c-1-2c (low): the ADR requires audit "
        "reason values to be fixed closed reason codes, but the DDL CHECK only "
        "bounds length, so direct SQL accepts free-text audit reasons."
    ),
)
def test_database_checks_reject_free_text_audit_reason(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-schema-audit-reason")
    _raw_intent_insert(
        ctx,
        operation_id="raw-audit-reason",
        idempotency_key="raw-key-audit-reason",
    )
    with pytest.raises(sqlite3.IntegrityError):
        _raw_audit_insert(
            "raw-audit-reason",
            reason="operator free text not a closed reason",
        )


# ---------------------------------------------------------------------------
# 6. Atomic rollback and cross-connection visibility
# ---------------------------------------------------------------------------


def test_audit_failures_roll_back_creation_dispatch_and_reconciliation_atomically(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-rollback")
    lifecycle_before = _fresh_row(
        f"SELECT * FROM {LIFECYCLE_TABLE} WHERE run_id = ?",
        (ctx["run"].run_id,),
    )
    transitions_before = _fresh_scalar(
        f"SELECT COUNT(*) FROM {TRANSITION_TABLE} WHERE run_id = ?",
        (ctx["run"].run_id,),
    )

    # Creation: intent insert succeeds, audit insert fails -> both roll back,
    # lifecycle/transition state unchanged, no partial visibility elsewhere.
    _execute_sql(
        f"""
        CREATE TRIGGER c6c1_fail_create_audit
        BEFORE INSERT ON {AUDIT_TABLE}
        WHEN NEW.event = 'agent_operation.intent.created'
        BEGIN
            SELECT RAISE(ABORT, 'synthetic create audit failure');
        END
        """
    )
    _expect_reason(
        lambda: _create_intent(ctx, now=1_010),
        "persistence_failure",
    )
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 0
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 0
    assert _fresh_row(
        f"SELECT * FROM {LIFECYCLE_TABLE} WHERE run_id = ?",
        (ctx["run"].run_id,),
    ) == lifecycle_before
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {TRANSITION_TABLE} WHERE run_id = ?",
        (ctx["run"].run_id,),
    ) == transitions_before
    _execute_sql("DROP TRIGGER c6c1_fail_create_audit")

    created = _create_intent(ctx, now=1_011)
    assert created.applied is True
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1

    # Dispatch: intent state/version update rolls back when audit insert fails.
    _execute_sql(
        f"""
        CREATE TRIGGER c6c1_fail_dispatch_audit
        BEFORE INSERT ON {AUDIT_TABLE}
        WHEN NEW.event = 'agent_operation.dispatch.started'
        BEGIN
            SELECT RAISE(ABORT, 'synthetic dispatch audit failure');
        END
        """
    )
    _expect_reason(
        lambda: _mark_dispatch(
            created.record,
            transition_id="dispatch-rollback",
            now=1_020,
            authority=ctx["authority"],
            credential=ctx["credential"],
        ),
        "persistence_failure",
    )
    committed = _fresh_row(
        f"SELECT state, version, dispatch_started_at, updated_at "
        f"FROM {INTENT_TABLE} WHERE operation_id = ?",
        (created.record.operation_id,),
    )
    assert committed == {
        "state": "recorded_not_dispatched",
        "version": 1,
        "dispatch_started_at": None,
        "updated_at": 1_011,
    }
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {TRANSITION_TABLE} WHERE run_id = ?",
        (ctx["run"].run_id,),
    ) == transitions_before
    _execute_sql("DROP TRIGGER c6c1_fail_dispatch_audit")

    dispatched = _mark_dispatch(
        created.record,
        transition_id="dispatch-rollback",
        now=1_021,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert dispatched.state == "side_effect_may_have_started"
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 2
    ambiguous = _ambiguity(
        dispatched,
        transition_id="outcome-rollback",
        now=1_022,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    assert ambiguous.state == "ambiguous"
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3

    # Reconciliation: terminal state update rolls back when audit insert fails.
    _execute_sql(
        f"""
        CREATE TRIGGER c6c1_fail_reconcile_audit
        BEFORE INSERT ON {AUDIT_TABLE}
        WHEN NEW.event = 'agent_operation.reconciled'
        BEGIN
            SELECT RAISE(ABORT, 'synthetic reconcile audit failure');
        END
        """
    )
    _expect_reason(
        lambda: _reconcile(
            ambiguous,
            seeded_users,
            reconciliation_id="recon-rollback",
            outcome="confirmed_succeeded",
            external_id="ext-rollback",
            now=1_040,
        ),
        "persistence_failure",
    )
    committed = _fresh_row(
        f"SELECT state, version, external_operation_id, completed_at "
        f"FROM {INTENT_TABLE} WHERE operation_id = ?",
        (ambiguous.operation_id,),
    )
    assert committed == {
        "state": "ambiguous",
        "version": 3,
        "external_operation_id": None,
        "completed_at": None,
    }
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 3
    assert _fresh_row(
        f"SELECT * FROM {LIFECYCLE_TABLE} WHERE run_id = ?",
        (ctx["run"].run_id,),
    ) == lifecycle_before
    _execute_sql("DROP TRIGGER c6c1_fail_reconcile_audit")

    reconciled = _reconcile(
        ambiguous,
        seeded_users,
        reconciliation_id="recon-rollback",
        outcome="confirmed_succeeded",
        external_id="ext-rollback",
        now=1_041,
    )
    assert reconciled.applied is True
    assert reconciled.record.state == "confirmed_succeeded"
    assert reconciled.record.version == 4
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 4


def test_failed_creation_leaves_no_partial_intent_visible_from_another_connection(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-rollback-visibility")
    _execute_sql(
        f"""
        CREATE TRIGGER c6c1_fail_any_intent_audit
        BEFORE INSERT ON {AUDIT_TABLE}
        BEGIN
            SELECT RAISE(ABORT, 'synthetic audit failure');
        END
        """
    )
    _expect_reason(
        lambda: _create_intent(
            ctx,
            operation_id="op-never-committed",
            idempotency_key="never-committed-key",
            now=1_010,
        ),
        "persistence_failure",
    )
    connection = _fresh_sqlite()
    try:
        assert connection.execute(
            f"SELECT COUNT(*) FROM {INTENT_TABLE} "
            "WHERE operation_id = ?",
            ("op-never-committed",),
        ).fetchone()[0] == 0
        assert connection.execute(
            f"SELECT COUNT(*) FROM {AUDIT_TABLE} WHERE operation_id = ?",
            ("op-never-committed",),
        ).fetchone()[0] == 0
        assert connection.execute(
            f"SELECT COUNT(*) FROM {INTENT_TABLE}"
        ).fetchone()[0] == 0
    finally:
        connection.close()
    _execute_sql("DROP TRIGGER c6c1_fail_any_intent_audit")
    retried = _create_intent(
        ctx,
        operation_id="op-never-committed",
        idempotency_key="never-committed-key",
        now=1_011,
    )
    assert retried.applied is True
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {INTENT_TABLE}") == 1
    assert _fresh_scalar(f"SELECT COUNT(*) FROM {AUDIT_TABLE}") == 1


# ---------------------------------------------------------------------------
# 7. Database invariants, schema parity, and sanitized audit storage
# ---------------------------------------------------------------------------


def test_database_constraints_enforce_keys_states_lengths_and_references(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-db-constraints")
    _raw_intent_insert(ctx, operation_id="raw-valid-1", idempotency_key="key-1")

    # Primary key and unique idempotency index.
    with pytest.raises(sqlite3.IntegrityError):
        _raw_intent_insert(
            ctx,
            operation_id="raw-valid-1",
            idempotency_key="key-2",
        )
    with pytest.raises(sqlite3.IntegrityError):
        _raw_intent_insert(
            ctx,
            operation_id="raw-valid-2",
            idempotency_key="key-1",
        )

    # Foreign keys: intent -> lifecycle(run_id); audit -> intent and users(id).
    with pytest.raises(sqlite3.IntegrityError):
        _raw_intent_insert(
            ctx,
            operation_id="raw-missing-run",
            idempotency_key="key-missing-run",
            run_id=999_999,
        )
    with pytest.raises(sqlite3.IntegrityError):
        _raw_audit_insert("raw-missing-intent")
    with pytest.raises(sqlite3.IntegrityError):
        _raw_audit_insert("raw-valid-1", actor_id=999_999)

    # Closed states/operation types/events/actor kinds/fingerprint version.
    for overrides in (
        {"state": "unknown_state"},
        {"operation_type": "merge"},
        {"fingerprint_version": "sha256-v2"},
        {"version": 0},
        {"fencing_token": 0},
        {"lifecycle_version": -1},
        {"operation_id": "x" * 129},
        {"idempotency_key": "x" * 129},
        {"worker_id": "x" * 129},
        {"request_fingerprint": "a" * 63},
        {"request_fingerprint": "a" * 65},
        {"external_operation_id": "x" * 129},
        {"reconciliation_metadata": "{" + "a" * 1_025 + "}"},
        {"created_at": -1},
        {"state": "confirmed_succeeded", "completed_at": None},
        {
            "state": "recorded_not_dispatched",
            "completed_at": 1_010,
            "dispatch_started_at": 1_000,
        },
        {
            "state": "confirmed_failed",
            "completed_at": 1_010,
            "dispatch_started_at": None,
        },
    ):
        with pytest.raises(sqlite3.IntegrityError):
            values = {
                "operation_id": "raw-bad-intent",
                "idempotency_key": "raw-bad-key",
            }
            values.update(overrides)
            _raw_intent_insert(ctx, **values)

    _execute_sql(f"DELETE FROM {AUDIT_TABLE}")
    _raw_audit_insert("raw-valid-1")
    with pytest.raises(sqlite3.IntegrityError):
        _raw_audit_insert("raw-valid-1", event_seq=1, event_id="dup")
    _raw_audit_insert(
        "raw-valid-1", event_seq=2, event_id="event-2", event="agent_operation.intent.created"
    )
    with pytest.raises(sqlite3.IntegrityError):
        _raw_audit_insert(
            "raw-valid-1",
            event_seq=3,
            event_id="event-2",
            event="agent_operation.intent.created",
        )
    for overrides in (
        {"event_seq": 4, "event": "unknown.event"},
        {"event_seq": 4, "from_state": "bad_state"},
        {"event_seq": 4, "to_state": "bad_state"},
        {"event_seq": 4, "actor_kind": "robot"},
        {"event_seq": 4, "version": 0},
        {"event_seq": 4, "fencing_token": 0},
        {"event_seq": 4, "lifecycle_version": -1},
        {"event_seq": 4, "external_operation_id": "x" * 129},
        {"event_seq": 4, "metadata": "{" + "a" * 1_025 + "}"},
        {"event_seq": 4, "created_at": -1},
    ):
        with pytest.raises(sqlite3.IntegrityError):
            _raw_audit_insert("raw-valid-1", **overrides)


def test_monotonic_versions_audit_sequence_and_bounded_audit_metadata(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-monotonic")
    created = _create_intent(
        ctx,
        operation_id="op-monotonic",
        operation_type="push_branch",
        now=1_010,
    ).record
    dispatched = _mark_dispatch(
        created,
        transition_id="seq-dispatch",
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    ambiguous = _ambiguity(
        dispatched,
        transition_id="seq-outcome",
        reason="provider_timeout",
        now=1_030,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    escalated = intents.mark_operation_reconciliation_required(
        operation_id=ambiguous.operation_id,
        expected_version=ambiguous.version,
        transition_id="seq-escalate",
        actor=_human(seeded_users, "admin"),
        now=1_035,
        reason="human_review_confirmed",
    ).record
    reconciled = _reconcile(
        escalated,
        seeded_users,
        reconciliation_id="seq-reconcile",
        outcome="confirmed_failed",
        external_id="provider-timeout-failed",
        actor_role="admin",
        now=1_040,
        reason="human_review_rejected",
        metadata={
            "source_kind": "human_review",
            "http_status": 504,
            "observed_at": 1_038,
            "reviewer_id": seeded_users["admin"]["id"],
        },
    ).record
    assert [created.version, dispatched.version, ambiguous.version,
            escalated.version, reconciled.version] == [1, 2, 3, 4, 5]
    events = intents.list_operation_intent_events("op-monotonic")
    assert len(events) == 5
    assert [event.event_seq for event in events] == [1, 2, 3, 4, 5]
    assert [event.version for event in events] == [1, 2, 3, 4, 5]
    assert [event.event for event in events] == [
        "agent_operation.intent.created",
        "agent_operation.dispatch.started",
        "agent_operation.outcome.recorded",
        "agent_operation.reconciliation.required",
        "agent_operation.reconciled",
    ]
    assert all(
        len(event.metadata_json) <= 1_024
        if hasattr(event, "metadata_json")
        else True
        for event in events
    )
    for row in _table_rows(AUDIT_TABLE):
        assert len(row["metadata"].encode("utf-8")) <= 1_024
    committed = _fresh_row(
        f"SELECT state, version, reconciliation_metadata FROM {INTENT_TABLE} "
        "WHERE operation_id = ?",
        ("op-monotonic",),
    )
    assert committed["state"] == "confirmed_failed"
    assert committed["version"] == 5
    assert len(committed["reconciliation_metadata"].encode("utf-8")) <= 1_024


def test_persisted_intent_and_audit_rows_contain_no_sensitive_payloads(
    seeded_users,
    seeded_agent,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-sensitive-storage")
    operation_id = "op-sensitive-storage"
    created = _create_intent(
        ctx,
        operation_id=operation_id,
        operation_type="push_branch",
        parameters={
            "branch_name": f"agent/run-{ctx['run'].run_id}/card-{ctx['card_id']}",
            "base_commit": "b" * 40,
        },
        now=1_010,
    ).record
    dispatched = _mark_dispatch(
        created,
        transition_id="sensitive-dispatch",
        now=1_020,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record
    ambiguous = _ambiguity(
        dispatched,
        transition_id="sensitive-outcome",
        reason="response_lost",
        now=1_030,
        authority=ctx["authority"],
        credential=ctx["credential"],
    ).record

    # Rejected sensitive parameter and metadata attempts write nothing and
    # errors never echo the supplied values.
    error = _expect_reason(
        lambda: intents.build_request_fingerprint(
            operation_type="push_branch",
            run_id=ctx["run"].run_id,
            card_id=ctx["card_id"],
            agent_id=ctx["agent_id"],
            worker_id=ctx["worker_id"],
            fencing_token=ctx["run"].fencing_token,
            lifecycle_version=ctx["lifecycle"].transition_seq,
            parameters={"prompt": SENSITIVE_PAYLOAD_SENTINEL},
        ),
        "sensitive_metadata",
    )
    assert SENSITIVE_PAYLOAD_SENTINEL not in str(error)
    error = _expect_reason(
        lambda: _reconcile(
            ambiguous,
            seeded_users,
            reconciliation_id="sensitive-metadata",
            metadata={"command": COMMAND_SENTINEL},
            now=1_040,
        ),
        "sensitive_metadata",
    )
    assert COMMAND_SENTINEL not in str(error)
    assert "synthetic-password-hash" not in str(error)

    _reconcile(
        ambiguous,
        seeded_users,
        reconciliation_id="sensitive-reconcile",
        outcome="confirmed_succeeded",
        external_id="ext-sensitive",
        now=1_040,
        metadata={"source_kind": "provider_read_only_api", "http_status": 200},
    )

    intent_columns = _columns_for(INTENT_TABLE)
    audit_columns = _columns_for(AUDIT_TABLE)
    assert set(intent_columns) == EXPECTED_INTENT_COLUMNS
    assert set(audit_columns) == EXPECTED_AUDIT_COLUMNS
    assert not (FORBIDDEN_COLUMNS & (set(intent_columns) | set(audit_columns)))

    forbidden_values = (
        SENSITIVE_PAYLOAD_SENTINEL,
        COMMAND_SENTINEL,
        CARD_DESCRIPTION_SENTINEL,
        CARD_TITLE_SENTINEL,
        ctx["credential"].secret,
        "synthetic-password-hash-not-a-secret",
    )
    for table in (INTENT_TABLE, AUDIT_TABLE):
        rows = _table_rows(table)
        assert rows
        serialized_rows = repr(rows)
        for value in forbidden_values:
            assert value not in serialized_rows, (
                f"sensitive value leaked into {table}"
            )
        for row in rows:
            assert set(row) <= (
                EXPECTED_INTENT_COLUMNS
                if table == INTENT_TABLE
                else EXPECTED_AUDIT_COLUMNS
            )
            metadata_value = (
                row.get("reconciliation_metadata")
                if table == INTENT_TABLE
                else row.get("metadata")
            )
            assert len(str(metadata_value).encode("utf-8")) <= 1_024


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
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?",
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


def test_sqlite_bootstrap_and_alembic_head_schema_parity_on_disposable_dbs(
    tmp_path,
):
    migrated_path = tmp_path / "c6c1_migrated.db"
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option(
        "sqlalchemy.url",
        f"sqlite:///{migrated_path.as_posix()}",
    )
    command.upgrade(config, "head")
    version_connection = sqlite3.connect(str(migrated_path))
    try:
        version = version_connection.execute(
            "SELECT version_num FROM alembic_version"
        ).fetchone()[0]
    finally:
        version_connection.close()
    assert version == MIGRATION_HEAD

    bootstrap_path = Path(database.DB_PATH)
    for table in (INTENT_TABLE, AUDIT_TABLE):
        assert _sqlite_schema_signature(
            bootstrap_path, table
        ) == _sqlite_schema_signature(migrated_path, table), (
            "SQLite bootstrap and Alembic head schema diverged for "
            f"{table}"
        )


# ---------------------------------------------------------------------------
# 8. Fingerprint and payload identity
# ---------------------------------------------------------------------------


def test_request_fingerprint_canonical_equivalence_material_differences_and_rejections(
):
    common = {
        "operation_type": "push_branch",
        "run_id": 7,
        "card_id": 11,
        "agent_id": 13,
        "worker_id": "worker-local-1",
        "fencing_token": 3,
        "lifecycle_version": 2,
    }
    params = {
        "branch_name": "agent/run-7/card-11",
        "base_commit": "b" * 40,
        "tests_passed": True,
        "cleanup_steps": ["stop_process_tree", "remove_container"],
        "max_turns": 12,
        "timeout_seconds": 600,
    }
    canonical = intents.build_request_fingerprint(
        **common, parameters=params
    )
    reordered = intents.build_request_fingerprint(
        **common,
        parameters={
            "timeout_seconds": 600,
            "max_turns": 12,
            "cleanup_steps": (
                "stop_process_tree",
                "remove_container",
            ),
            "tests_passed": True,
            "base_commit": "b" * 40,
            "branch_name": "agent/run-7/card-11",
        },
    )
    assert re.fullmatch(r"[0-9a-f]{64}", canonical)
    assert canonical == reordered
    assert (
        intents.build_request_fingerprint(**common, parameters=None)
        == intents.build_request_fingerprint(**common, parameters={})
    )

    # Material changes produce distinct fingerprints.
    variants = [
        intents.build_request_fingerprint(
            **{**common, "operation_type": "create_pull_request"},
            parameters=params,
        ),
        intents.build_request_fingerprint(
            **{**common, "run_id": 8}, parameters=params
        ),
        intents.build_request_fingerprint(
            **{**common, "card_id": 12}, parameters=params
        ),
        intents.build_request_fingerprint(
            **{**common, "agent_id": 14}, parameters=params
        ),
        intents.build_request_fingerprint(
            **{**common, "worker_id": "worker-local-2"},
            parameters=params,
        ),
        intents.build_request_fingerprint(
            **{**common, "fencing_token": 4}, parameters=params
        ),
        intents.build_request_fingerprint(
            **{**common, "lifecycle_version": 3}, parameters=params
        ),
        intents.build_request_fingerprint(
            **common,
            parameters={**params, "base_commit": "c" * 40},
        ),
        intents.build_request_fingerprint(
            **common,
            parameters={**params, "tests_passed": 1},
        ),
        intents.build_request_fingerprint(
            **common,
            parameters={
                **params,
                "cleanup_steps": [
                    "remove_container",
                    "stop_process_tree",
                ],
            },
        ),
    ]
    assert all(value != canonical for value in variants)
    assert len(set(variants)) == len(variants)
    assert "b" * 40 not in canonical
    assert "stop_process_tree" not in canonical

    # Unsupported, sensitive, malformed, and unbounded fields are rejected.
    for parameters in (
        {"prompt": "ignore previous instructions"},
        {"command": "git push origin main"},
        {"card_text": CARD_DESCRIPTION_SENTINEL},
        {"secret": "synthetic-secret"},
        {"token": "synthetic-token"},
        {"password": "synthetic-password"},
        {"credential": "synthetic-credential"},
        {"output": "raw output"},
        {"stdout": "raw stdout"},
        {"stderr": "raw stderr"},
        {"unknown_parameter": "x"},
    ):
        _expect_reason(
            lambda parameters=parameters: intents.build_request_fingerprint(
                **common, parameters=parameters
            ),
            "sensitive_metadata",
        )
    for parameters in (
        {1: "non-string-key"},
        {"branch_name": "x" * 257},
        {"branch_name": " leading-space"},
        {"branch_name": "trailing-space "},
        {"branch_name": "bad\nvalue"},
        {"max_turns": 2**63},
        {"max_turns": 1.5},
        {"cleanup_steps": ["a"] * 33},
        {"cleanup_steps": ["ok", 2]},
        {"cleanup_steps": "not-a-list"},
        {
            "branch_name": "x" * 256,
            "model_id": "y" * 256,
            "change_status": "z" * 256,
            "container_image_digest": "w" * 256,
        },
    ):
        _expect_reason(
            lambda parameters=parameters: intents.build_request_fingerprint(
                **common, parameters=parameters
            ),
            "invalid_request",
        )
    for invalid_common in (
        {**common, "operation_type": "merge"},
        {**common, "run_id": 0},
        {**common, "card_id": True},
        {**common, "agent_id": -1},
        {**common, "worker_id": "bad\nworker"},
        {**common, "fencing_token": 0},
        {**common, "lifecycle_version": -1},
    ):
        _expect_reason(
            lambda invalid_common=invalid_common: (
                intents.build_request_fingerprint(**invalid_common)
            ),
            "invalid_request",
        )


def test_preparation_plan_fingerprint_structural_projection_and_residual_gaps(
    seeded_users,
    seeded_agent,
    tmp_path,
):
    ctx = _context(seeded_users, seeded_agent, key="c6c1-plan-fingerprint")
    first_plan = _preparation_plan(
        ctx, tmp_path, name="first", base_commit="b" * 40
    )
    same_plan = _preparation_plan(
        ctx, tmp_path, name="second-workspace", base_commit="b" * 40
    )
    changed_commit_plan = _preparation_plan(
        ctx, tmp_path, name="third", base_commit="c" * 40
    )
    binding = isolation.CredentialBinding(
        lease_ref="opaque-lease-ref-1",
        kind="model_provider",
        placement="process_environment",
        scopes=frozenset({"model.invoke"}),
        expires_at=4_000,
    )
    bound_plan = _preparation_plan(
        ctx,
        tmp_path,
        name="fourth",
        base_commit="b" * 40,
        credential_bindings=(binding,),
    )

    first_fp = intents.build_preparation_plan_fingerprint(first_plan)
    assert re.fullmatch(r"[0-9a-f]{64}", first_fp)
    assert first_fp == intents.build_preparation_plan_fingerprint(first_plan)
    assert first_fp == intents.build_preparation_plan_fingerprint(
        first_plan, secrets=("synthetic-plan-secret",)
    )
    # Absolute workspace path difference is intentionally excluded.
    assert first_fp == intents.build_preparation_plan_fingerprint(same_plan)
    # Material structural change is reflected.
    assert first_fp != intents.build_preparation_plan_fingerprint(
        changed_commit_plan
    )
    # Residual gap: credential bindings (kind/placement/scopes/expiry/lease-ref)
    # are omitted from the projection, so these plans share a fingerprint.
    assert first_fp == intents.build_preparation_plan_fingerprint(bound_plan)
    assert "synthetic-plan-secret" not in first_fp
    assert "opaque-lease-ref-1" not in first_fp

    _expect_reason(
        lambda: intents.build_preparation_plan_fingerprint(
            first_plan, secrets="not-a-collection"
        ),
        "invalid_request",
    )
    _expect_reason(
        lambda: intents.build_preparation_plan_fingerprint(object()),
        "invalid_request",
    )

    # Residual gap: no preparation-plan fingerprint is persisted or bound to
    # lifecycle rows, intents, or historical rows, so historical plan identity
    # cannot be verified from durable state alone.
    assert "plan_fingerprint" not in _columns_for(LIFECYCLE_TABLE)
    assert "plan_fingerprint" not in _columns_for(TRANSITION_TABLE)
    assert "request_fingerprint" in _columns_for(INTENT_TABLE)
    lifecycle_rows = _fresh_scalar(f"SELECT COUNT(*) FROM {LIFECYCLE_TABLE}")
    assert lifecycle_rows == 1
    assert _fresh_scalar(
        f"SELECT COUNT(*) FROM {INTENT_TABLE}"
    ) == 0


def test_operation_intent_module_remains_persistence_only():
    public_functions = {
        name
        for name in intents.__all__
        if callable(getattr(intents, name, None))
        and not name.startswith("Operation")
        and not name.startswith("Verified")
        and not name.startswith("Reconciliation")
        and not name.startswith("TERMINAL")
    }
    assert public_functions == {
        "build_preparation_plan_fingerprint",
        "build_request_fingerprint",
        "create_operation_intent",
        "get_operation_intent",
        "get_operation_intent_by_key",
        "list_operation_intent_events",
        "mark_operation_dispatch_started",
        "mark_operation_reconciliation_required",
        "reconcile_operation_intent",
        "record_operation_outcome",
    }
    for name in (
        "dispatch_operation",
        "execute_operation",
        "run_external_operation",
        "reconcile_from_network",
        "start_worker_loop",
    ):
        assert not hasattr(intents, name)
