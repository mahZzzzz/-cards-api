"""C1d-1a failing-first tests for Agent Run persistence and atomic claiming.

These tests specify the minimal persistence/claim contract for C1d-1b. They are
deliberately written before any table, migration, repository, or service is
implemented, so the expected red baseline is an explicit "not implemented"
contract failure or a missing-schema assertion -- never an accidental broken
import, invalid SQL, or missing fixture.

Only the isolated temporary SQLite database from ``tests/conftest.py`` is used.
The real ``cards.db``, ``.env``, PostgreSQL, credentials, network, Git, and
worker processes are never touched.
"""

from __future__ import annotations

import importlib
import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

import database


CONTRACT_MODULE = "app.agent_runs.service"
SECURITY_LOGGER = "cards.security"

EXPECTED_AGENT_RUN_COLUMNS = {
    "id",
    "card_id",
    "agent_id",
    "requested_by",
    "idempotency_key",
    "claim_state",
    "fencing_token",
    "lease_expires_at",
    "heartbeat_at",
    "created_at",
    "updated_at",
}

EXPECTED_AGENT_RUN_EVENT_COLUMNS = {
    "id",
    "run_id",
    "card_id",
    "agent_id",
    "actor_id",
    "event",
    "outcome",
    "reason",
    "created_at",
}

FORBIDDEN_CONTENT_COLUMNS = {
    "prompt",
    "instructions",
    "command",
    "commands",
    "output",
    "stdout",
    "stderr",
    "token",
    "secret",
    "credentials",
    "password",
}


class _MissingContract:
    """Proxy that fails each test body with an explicit missing-contract error."""

    def __init__(self, message: str):
        self._message = message

    def __getattr__(self, name: str):
        raise AssertionError(self._message)


@pytest.fixture
def contract():
    """Load the C1d-1b contract lazily with an explicit failing-first message."""

    message = (
        "C1d-1b persistence/claim contract is not implemented: "
        f"missing module {CONTRACT_MODULE}"
    )
    try:
        return importlib.import_module(CONTRACT_MODULE)
    except ModuleNotFoundError as error:
        if error.name == "app.agent_runs" or CONTRACT_MODULE.startswith(
            f"{error.name}."
        ):
            return _MissingContract(message)
        raise


@pytest.fixture
def security_caplog(caplog):
    caplog.set_level(logging.DEBUG, logger=SECURITY_LOGGER)
    return caplog


def _create_card(
    *,
    status: str = "ready",
    assignee_id: int | None = None,
    title: str = "Ready card",
    description: str = "Human-approved description",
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


def _create_agent(username: str = "extra-agent") -> int:
    return database.create_user(
        username,
        "isolated-test-password-hash",
        "agent",
        "2026-01-01T00:00:00+00:00",
    )


def _claim(
    contract,
    *,
    card_id: int,
    agent_id: int,
    requested_by: int,
    idempotency_key: str = "claim-key-1",
    now: int = 1_000,
    lease_expires_at: int = 1_600,
):
    return contract.claim_agent_run(
        card_id=card_id,
        agent_id=agent_id,
        requested_by=requested_by,
        idempotency_key=idempotency_key,
        now=now,
        lease_expires_at=lease_expires_at,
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
            for row in connection.execute(f"PRAGMA table_info({table})").fetchall()
        }
    finally:
        connection.close()


def _rows(table: str, order_by: str = "id") -> list[dict]:
    connection = database.get_connection()
    try:
        return [
            dict(row)
            for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY {order_by}"
            ).fetchall()
        ]
    finally:
        connection.close()


def _security_events(caplog) -> list[dict]:
    return [
        record.security
        for record in caplog.records
        if getattr(record, "security", None) is not None
    ]


# ---------------------------------------------------------------------------
# Schema and constraint contract
# ---------------------------------------------------------------------------


def test_schema_defines_agent_runs_and_events_without_prompt_or_secret_columns():
    tables = _table_names()
    assert "agent_runs" in tables, (
        "C1d-1b schema is not implemented: missing table agent_runs"
    )
    assert "agent_run_events" in tables, (
        "C1d-1b schema is not implemented: missing table agent_run_events"
    )

    run_columns = _columns_for("agent_runs")
    event_columns = _columns_for("agent_run_events")

    assert EXPECTED_AGENT_RUN_COLUMNS <= run_columns
    assert EXPECTED_AGENT_RUN_EVENT_COLUMNS <= event_columns
    assert not (FORBIDDEN_CONTENT_COLUMNS & run_columns)
    assert not (FORBIDDEN_CONTENT_COLUMNS & event_columns)


def test_schema_enforces_unique_idempotency_and_one_active_claim_per_card():
    assert "agent_runs" in _table_names(), (
        "C1d-1b schema is not implemented: missing table agent_runs"
    )

    connection = database.get_connection()
    try:
        indexes = connection.execute("PRAGMA index_list(agent_runs)").fetchall()
        index_shapes = []
        for index in indexes:
            name = index[1]
            is_unique = bool(index[2])
            is_partial = bool(index[4]) if len(index) > 4 else False
            columns = tuple(
                row[2]
                for row in connection.execute(
                    f"PRAGMA index_info({name})"
                ).fetchall()
            )
            index_shapes.append((columns, is_unique, is_partial))
    finally:
        connection.close()

    assert (
        ("idempotency_key",),
        True,
        False,
    ) in index_shapes, "agent_runs.idempotency_key must be globally unique"

    assert any(
        columns == ("card_id",) and is_unique and is_partial
        for columns, is_unique, is_partial in index_shapes
    ), (
        "agent_runs needs a partial unique index on card_id for active "
        "(claimed) runs"
    )


def test_schema_declares_expected_foreign_keys():
    tables = _table_names()
    assert "agent_runs" in tables and "agent_run_events" in tables, (
        "C1d-1b schema is not implemented: missing agent run tables"
    )

    connection = database.get_connection()
    try:
        run_fks = {
            (row[3], row[2], row[4])
            for row in connection.execute(
                "PRAGMA foreign_key_list(agent_runs)"
            ).fetchall()
        }
        event_fks = {
            (row[3], row[2], row[4])
            for row in connection.execute(
                "PRAGMA foreign_key_list(agent_run_events)"
            ).fetchall()
        }
    finally:
        connection.close()

    assert ("card_id", "cards", "id") in run_fks
    assert ("agent_id", "users", "id") in run_fks
    assert ("requested_by", "users", "id") in run_fks
    assert ("run_id", "agent_runs", "id") in event_fks


def test_database_rejects_second_active_claim_for_same_card(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    first = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=seeded_users["member"]["id"],
    ).run

    connection = database.get_connection()
    try:
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO agent_runs (
                    id, card_id, agent_id, requested_by, idempotency_key,
                    claim_state, fencing_token, lease_expires_at, heartbeat_at,
                    created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    first.run_id + 100,
                    card_id,
                    seeded_agent["id"],
                    seeded_users["member"]["id"],
                    "different-active-key",
                    "claimed",
                    999,
                    2_000,
                    1_000,
                    1_000,
                    1_000,
                ),
            )
    finally:
        connection.close()

    assert len(_rows("agent_runs")) == 1


# ---------------------------------------------------------------------------
# Accepted claim and rejection behavior
# ---------------------------------------------------------------------------


def test_accepted_claim_persists_one_run_for_ready_card_and_agent(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    member_id = seeded_users["member"]["id"]

    result = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="accepted-claim-key",
        now=1_000,
        lease_expires_at=1_600,
    )

    assert result.created is True
    run = result.run
    assert run.card_id == card_id
    assert run.agent_id == seeded_agent["id"]
    assert run.requested_by == member_id
    assert run.idempotency_key == "accepted-claim-key"
    assert run.claim_state == "claimed"
    assert run.fencing_token == 1
    assert run.lease_expires_at == 1_600
    assert run.heartbeat_at == 1_000
    assert run.created_at == 1_000
    assert run.updated_at == 1_000

    fetched = contract.get_agent_run(run.run_id)
    assert fetched == run
    assert contract.list_agent_runs(card_id=card_id) == [run]
    assert _rows("agent_runs")[0]["claim_state"] == "claimed"

    # Claiming a Ready card must not mutate the card or its five-stage status.
    card = database.get_card(card_id)
    assert card["status"] == "ready"


@pytest.mark.parametrize("status", ["spec", "in_progress", "review", "done"])
def test_ineligible_card_status_is_rejected_without_persisting(
    contract,
    seeded_users,
    seeded_agent,
    status,
):
    card_id = _create_card(status=status)

    with pytest.raises(contract.AgentRunIneligibleCardError) as error:
        _claim(
            contract,
            card_id=card_id,
            agent_id=seeded_agent["id"],
            requested_by=seeded_users["member"]["id"],
        )

    assert getattr(error.value, "reason", "card_not_ready") == "card_not_ready"
    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []
    assert database.get_card(card_id)["status"] == status


def test_missing_card_is_rejected_without_persisting(
    contract,
    seeded_users,
    seeded_agent,
):
    with pytest.raises(contract.AgentRunCardNotFoundError):
        _claim(
            contract,
            card_id=999,
            agent_id=seeded_agent["id"],
            requested_by=seeded_users["member"]["id"],
        )

    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []


def test_non_agent_identity_cannot_claim(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])

    with pytest.raises(contract.AgentRunAgentIdentityError):
        _claim(
            contract,
            card_id=card_id,
            agent_id=seeded_users["member"]["id"],
            requested_by=seeded_users["admin"]["id"],
        )

    assert _rows("agent_runs") == []


@pytest.mark.parametrize(
    "override",
    [
        {"card_id": 0},
        {"card_id": True},
        {"agent_id": 0},
        {"requested_by": 0},
        {"requested_by": False},
        {"idempotency_key": ""},
        {"idempotency_key": "   "},
        {"idempotency_key": 123},
        {"idempotency_key": "x" * 129},
        {"idempotency_key": "bad\nkey"},
        {"now": -1},
        {"lease_expires_at": 1_000},
        {"lease_expires_at": 999},
    ],
)
def test_claim_validates_ids_key_and_lease_timestamps(
    contract,
    seeded_users,
    seeded_agent,
    override,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    kwargs = {
        "card_id": card_id,
        "agent_id": seeded_agent["id"],
        "requested_by": seeded_users["member"]["id"],
        "idempotency_key": "valid-key",
        "now": 1_000,
        "lease_expires_at": 1_600,
    }
    kwargs.update(override)

    with pytest.raises(contract.AgentRunValidationError):
        contract.claim_agent_run(**kwargs)

    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------


def test_duplicate_idempotency_key_replays_same_run_without_duplicate(
    contract,
    seeded_users,
    seeded_agent,
    security_caplog,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    member_id = seeded_users["member"]["id"]

    first = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="replay-key",
        now=1_000,
        lease_expires_at=1_600,
    )
    security_caplog.clear()

    replay = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="replay-key",
        now=1_100,
        lease_expires_at=1_700,
    )

    assert replay.created is False
    assert replay.run == first.run
    assert len(_rows("agent_runs")) == 1
    assert len(contract.list_agent_runs()) == 1

    replayed = [
        payload
        for payload in _security_events(security_caplog)
        if payload["event"] == "agent_run.claim.replayed"
    ]
    assert len(replayed) == 1
    assert replayed[0]["run_id"] == first.run.run_id
    events = [row["event"] for row in _rows("agent_run_events")]
    assert events == ["agent_run.claim.accepted", "agent_run.claim.replayed"]


def test_idempotent_replay_returns_same_run_after_card_status_changes(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    member_id = seeded_users["member"]["id"]
    first = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="lost-response-key",
    )

    def move_card(row: dict) -> dict:
        updated = dict(row)
        updated["status"] = "in_progress"
        return updated

    assert database.update_card(card_id, move_card) is not None

    replay = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="lost-response-key",
    )

    assert replay.created is False
    assert replay.run == first.run
    assert len(_rows("agent_runs")) == 1


def test_idempotency_key_collision_with_another_card_is_rejected(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    other_card_id = _create_card(assignee_id=seeded_agent["id"])
    member_id = seeded_users["member"]["id"]
    first = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="shared-key",
    )

    with pytest.raises(contract.AgentRunIdempotencyConflictError) as error:
        _claim(
            contract,
            card_id=other_card_id,
            agent_id=seeded_agent["id"],
            requested_by=member_id,
            idempotency_key="shared-key",
        )

    assert getattr(error.value, "reason", "idempotency_key_conflict") == (
        "idempotency_key_conflict"
    )
    assert len(_rows("agent_runs")) == 1
    assert contract.get_agent_run(first.run.run_id).card_id == card_id


def test_idempotency_key_collision_with_another_agent_is_rejected(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    other_agent_id = _create_agent("other-agent")
    member_id = seeded_users["member"]["id"]
    first = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="same-card-key",
    )

    with pytest.raises(contract.AgentRunIdempotencyConflictError):
        _claim(
            contract,
            card_id=card_id,
            agent_id=other_agent_id,
            requested_by=member_id,
            idempotency_key="same-card-key",
        )

    assert len(_rows("agent_runs")) == 1
    assert contract.get_agent_run(first.run.run_id).agent_id == seeded_agent["id"]


def test_idempotency_key_collision_with_another_requester_is_rejected(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    first = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=seeded_users["member"]["id"],
        idempotency_key="same-requester-key",
    )

    with pytest.raises(contract.AgentRunIdempotencyConflictError):
        _claim(
            contract,
            card_id=card_id,
            agent_id=seeded_agent["id"],
            requested_by=seeded_users["admin"]["id"],
            idempotency_key="same-requester-key",
        )

    assert len(_rows("agent_runs")) == 1
    assert contract.get_agent_run(first.run.run_id).requested_by == (
        seeded_users["member"]["id"]
    )


# ---------------------------------------------------------------------------
# Conflicts and concurrent claims
# ---------------------------------------------------------------------------


def test_second_claim_while_active_conflicts_and_identifies_active_run(
    contract,
    seeded_users,
    seeded_agent,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    other_agent_id = _create_agent("competing-agent")
    member_id = seeded_users["member"]["id"]
    active = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="winner-key",
    ).run

    with pytest.raises(contract.AgentRunClaimConflictError) as error:
        _claim(
            contract,
            card_id=card_id,
            agent_id=other_agent_id,
            requested_by=member_id,
            idempotency_key="loser-key",
        )

    assert not isinstance(error.value, contract.AgentRunRecoveryRequiredError)
    assert getattr(error.value, "reason", None) == "active_run_exists"
    assert getattr(error.value, "active_run_id", None) == active.run_id
    assert len(_rows("agent_runs")) == 1
    assert database.get_card(card_id)["status"] == "ready"


def test_concurrent_claims_for_one_ready_card_have_exactly_one_winner(
    contract,
    seeded_users,
):
    card_id = _create_card(assignee_id=None)
    member_id = seeded_users["member"]["id"]
    agent_ids = [
        _create_agent(f"race-agent-{index}") for index in range(6)
    ]

    def attempt(index: int):
        try:
            result = _claim(
                contract,
                card_id=card_id,
                agent_id=agent_ids[index],
                requested_by=member_id,
                idempotency_key=f"race-key-{index}",
                now=1_000,
                lease_expires_at=1_600,
            )
            return ("won", result.run.run_id, result.created)
        except contract.AgentRunClaimConflictError as error:
            return (
                "conflict",
                getattr(error, "reason", None),
                getattr(error, "active_run_id", None),
            )
        except Exception as error:  # pragma: no cover - failure diagnostics
            return ("error", type(error).__name__, str(error))

    with ThreadPoolExecutor(max_workers=len(agent_ids)) as pool:
        outcomes = list(pool.map(attempt, range(len(agent_ids))))

    errors = [outcome for outcome in outcomes if outcome[0] == "error"]
    assert errors == [], f"concurrent claims raised unexpected errors: {errors}"

    winners = [outcome for outcome in outcomes if outcome[0] == "won"]
    conflicts = [outcome for outcome in outcomes if outcome[0] == "conflict"]
    assert len(winners) == 1
    assert len(conflicts) == len(agent_ids) - 1
    assert winners[0][2] is True

    winner_run_id = winners[0][1]
    assert all(
        reason == "active_run_exists" and active_id == winner_run_id
        for _kind, reason, active_id in conflicts
    )

    runs = _rows("agent_runs")
    assert len(runs) == 1
    assert runs[0]["id"] == winner_run_id
    assert runs[0]["claim_state"] == "claimed"
    assert [row["event"] for row in _rows("agent_run_events")] == [
        "agent_run.claim.accepted"
    ]
    assert database.get_card(card_id)["status"] == "ready"


# ---------------------------------------------------------------------------
# Crash, rollback, and explicit recovery
# ---------------------------------------------------------------------------


def test_failed_claim_transaction_rolls_back_run_event_and_counter_allocation(
    contract,
    seeded_users,
    seeded_agent,
):
    getattr(contract, "claim_agent_run")
    card_id = _create_card(assignee_id=seeded_agent["id"])
    member_id = seeded_users["member"]["id"]

    connection = database.get_connection()
    try:
        connection.execute(
            """
            CREATE TRIGGER fail_agent_run_insert
            BEFORE INSERT ON agent_runs
            BEGIN
                SELECT RAISE(ABORT, 'forced test failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    try:
        with pytest.raises(Exception) as error:
            _claim(
                contract,
                card_id=card_id,
                agent_id=seeded_agent["id"],
                requested_by=member_id,
                idempotency_key="rollback-key",
            )
        assert not isinstance(error.value, AssertionError)
    finally:
        connection = database.get_connection()
        try:
            connection.execute("DROP TRIGGER IF EXISTS fail_agent_run_insert")
            connection.commit()
        finally:
            connection.close()

    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []

    retry = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="rollback-key",
    )
    assert retry.created is True
    assert retry.run.run_id == 1
    assert retry.run.fencing_token == 1


def test_expired_lease_is_not_silently_taken_over(
    contract,
    seeded_users,
    seeded_agent,
    security_caplog,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    other_agent_id = _create_agent("stale-contender")
    member_id = seeded_users["member"]["id"]
    stale = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="stale-key",
        now=100,
        lease_expires_at=200,
    ).run
    security_caplog.clear()

    with pytest.raises(contract.AgentRunRecoveryRequiredError) as error:
        _claim(
            contract,
            card_id=card_id,
            agent_id=other_agent_id,
            requested_by=member_id,
            idempotency_key="takeover-key",
            now=200,
            lease_expires_at=300,
        )

    assert getattr(error.value, "reason", None) == (
        "stale_claim_recovery_required"
    )
    assert getattr(error.value, "active_run_id", None) == stale.run_id
    assert len(_rows("agent_runs")) == 1
    stored = contract.get_agent_run(stale.run_id)
    assert stored.claim_state == "claimed"
    assert stored.fencing_token == stale.fencing_token
    assert database.get_card(card_id)["status"] == "ready"

    conflicts = [
        payload
        for payload in _security_events(security_caplog)
        if payload["event"] == "agent_run.claim.conflict"
    ]
    assert len(conflicts) == 1
    assert conflicts[0]["reason"] == "stale_claim_recovery_required"
    assert conflicts[0]["run_id"] == stale.run_id


def test_explicit_stale_recovery_uses_fencing_and_audits_transition(
    contract,
    seeded_users,
    seeded_agent,
    security_caplog,
):
    card_id = _create_card(assignee_id=seeded_agent["id"])
    other_agent_id = _create_agent("post-recovery-agent")
    member_id = seeded_users["member"]["id"]
    admin_id = seeded_users["admin"]["id"]

    claimed = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="recover-key",
        now=100,
        lease_expires_at=200,
    ).run
    assert claimed.fencing_token == 1
    security_caplog.clear()

    with pytest.raises(contract.AgentRunRecoveryConflictError) as active_error:
        contract.recover_stale_claim(
            run_id=claimed.run_id,
            actor_id=admin_id,
            actor_role="admin",
            expected_fencing_token=claimed.fencing_token,
            now=199,
        )
    assert getattr(active_error.value, "reason", None) == "lease_active"
    assert contract.get_agent_run(claimed.run_id).claim_state == "claimed"

    with pytest.raises(contract.AgentRunRecoveryConflictError) as fence_error:
        contract.recover_stale_claim(
            run_id=claimed.run_id,
            actor_id=admin_id,
            actor_role="admin",
            expected_fencing_token=claimed.fencing_token + 50,
            now=200,
        )
    assert getattr(fence_error.value, "reason", None) == (
        "fencing_token_mismatch"
    )
    assert contract.get_agent_run(claimed.run_id).claim_state == "claimed"

    recovered = contract.recover_stale_claim(
        run_id=claimed.run_id,
        actor_id=admin_id,
        actor_role="admin",
        expected_fencing_token=claimed.fencing_token,
        now=200,
    )
    assert recovered.run_id == claimed.run_id
    assert recovered.claim_state == "expired"
    assert recovered.fencing_token == claimed.fencing_token
    assert recovered.lease_expires_at == claimed.lease_expires_at
    assert recovered.updated_at == 200
    assert database.get_card(card_id)["status"] == "ready"

    recovered_events = [
        row
        for row in _rows("agent_run_events")
        if row["event"] == "agent_run.claim.recovered"
    ]
    assert len(recovered_events) == 1
    assert recovered_events[0]["run_id"] == claimed.run_id
    assert recovered_events[0]["actor_id"] == admin_id
    assert recovered_events[0]["outcome"] == "success"
    assert recovered_events[0]["reason"] == "stale_lease_expired"

    logged = [
        payload
        for payload in _security_events(security_caplog)
        if payload["event"] == "agent_run.claim.recovered"
    ]
    assert len(logged) == 1
    assert logged[0]["run_id"] == claimed.run_id
    assert logged[0]["actor_id"] == admin_id
    assert logged[0]["reason"] == "stale_lease_expired"

    replay = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key="recover-key",
        now=210,
        lease_expires_at=260,
    )
    assert replay.created is False
    assert replay.run.run_id == claimed.run_id
    assert replay.run.claim_state == "expired"
    assert len(_rows("agent_runs")) == 1

    next_claim = _claim(
        contract,
        card_id=card_id,
        agent_id=other_agent_id,
        requested_by=member_id,
        idempotency_key="new-after-recovery-key",
        now=250,
        lease_expires_at=350,
    )
    assert next_claim.created is True
    assert next_claim.run.run_id == 2
    assert next_claim.run.fencing_token > claimed.fencing_token
    assert next_claim.run.claim_state == "claimed"

    with pytest.raises(contract.AgentRunRecoveryConflictError) as terminal_error:
        contract.recover_stale_claim(
            run_id=claimed.run_id,
            actor_id=admin_id,
            actor_role="admin",
            expected_fencing_token=claimed.fencing_token,
            now=400,
        )
    assert getattr(terminal_error.value, "reason", None) == "claim_not_active"


def test_recovery_of_unknown_run_is_rejected(
    contract,
    seeded_users,
):
    with pytest.raises(contract.AgentRunNotFoundError):
        contract.recover_stale_claim(
            run_id=999,
            actor_id=seeded_users["admin"]["id"],
            actor_role="admin",
            expected_fencing_token=1,
            now=1_000,
        )

    assert _rows("agent_runs") == []


# ---------------------------------------------------------------------------
# Sanitized audit traceability
# ---------------------------------------------------------------------------


def test_claim_persists_sanitized_audit_and_never_logs_card_content(
    contract,
    seeded_users,
    seeded_agent,
    security_caplog,
):
    secret_title = "SECRET_TITLE_DO_NOT_LOG"
    secret_description = "SECRET_PROMPT_DO_NOT_LOG"
    secret_key = "SECRET_IDEMPOTENCY_KEY_DO_NOT_LOG"
    card_id = _create_card(
        assignee_id=seeded_agent["id"],
        title=secret_title,
        description=secret_description,
    )
    member_id = seeded_users["member"]["id"]
    security_caplog.clear()

    result = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
        idempotency_key=secret_key,
    )

    logged = [
        payload
        for payload in _security_events(security_caplog)
        if payload["event"].startswith("agent_run.")
    ]
    assert len(logged) == 1
    payload = logged[0]
    assert payload["event"] == "agent_run.claim.accepted"
    assert payload["outcome"] == "success"
    assert payload["run_id"] == result.run.run_id
    assert payload["card_id"] == card_id
    assert payload["agent_id"] == seeded_agent["id"]
    assert payload["actor_id"] == member_id

    serialized_payload = json.dumps(payload, sort_keys=True)
    for secret in (secret_title, secret_description, secret_key):
        assert secret not in serialized_payload

    rows = _rows("agent_run_events")
    assert len(rows) == 1
    event_row = rows[0]
    assert event_row["run_id"] == result.run.run_id
    assert event_row["card_id"] == card_id
    assert event_row["agent_id"] == seeded_agent["id"]
    assert event_row["actor_id"] == member_id
    assert event_row["event"] == "agent_run.claim.accepted"
    assert event_row["outcome"] == "success"

    serialized_row = json.dumps(event_row, sort_keys=True)
    for secret in (secret_title, secret_description, secret_key):
        assert secret not in serialized_row


def test_rejected_claim_emits_sanitized_event_and_persists_nothing(
    contract,
    seeded_users,
    seeded_agent,
    security_caplog,
):
    secret = "SECRET_REJECTED_CARD_CONTENT"
    card_id = _create_card(
        status="spec",
        assignee_id=seeded_agent["id"],
        title=secret,
        description=secret,
    )
    security_caplog.clear()

    with pytest.raises(contract.AgentRunIneligibleCardError):
        _claim(
            contract,
            card_id=card_id,
            agent_id=seeded_agent["id"],
            requested_by=seeded_users["member"]["id"],
        )

    rejected = [
        payload
        for payload in _security_events(security_caplog)
        if payload["event"] == "agent_run.claim.rejected"
    ]
    assert len(rejected) == 1
    assert rejected[0]["outcome"] == "failure"
    assert rejected[0]["reason"] == "card_not_ready"
    assert rejected[0]["card_id"] == card_id
    assert rejected[0]["agent_id"] == seeded_agent["id"]
    assert secret not in json.dumps(rejected[0], sort_keys=True)
    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []


def test_active_claim_conflict_emits_sanitized_event_without_duplicate_rows(
    contract,
    seeded_users,
    seeded_agent,
    security_caplog,
):
    secret = "SECRET_CONFLICT_CARD_CONTENT"
    card_id = _create_card(
        assignee_id=seeded_agent["id"],
        title=secret,
        description=secret,
    )
    other_agent_id = _create_agent("audit-conflict-agent")
    member_id = seeded_users["member"]["id"]
    active = _claim(
        contract,
        card_id=card_id,
        agent_id=seeded_agent["id"],
        requested_by=member_id,
    ).run
    security_caplog.clear()

    with pytest.raises(contract.AgentRunClaimConflictError):
        _claim(
            contract,
            card_id=card_id,
            agent_id=other_agent_id,
            requested_by=member_id,
            idempotency_key="audit-conflict-loser",
        )

    conflicts = [
        payload
        for payload in _security_events(security_caplog)
        if payload["event"] == "agent_run.claim.conflict"
    ]
    assert len(conflicts) == 1
    assert conflicts[0]["outcome"] == "failure"
    assert conflicts[0]["reason"] == "active_run_exists"
    assert conflicts[0]["run_id"] == active.run_id
    assert conflicts[0]["card_id"] == card_id
    assert conflicts[0]["agent_id"] == other_agent_id
    assert secret not in json.dumps(conflicts[0], sort_keys=True)
    assert len(_rows("agent_runs")) == 1
    assert len(_rows("agent_run_events")) == 1
