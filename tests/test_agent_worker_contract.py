"""C2a failing-first tests for the Agent Worker selection/claiming contract.

These tests describe the non-executable C2a Worker contract in
``docs/adr/0006-agent-worker-selection-claim.md``. They are written before
``app/agent_runs/worker.py`` exists, so every test is expected to fail with an
explicit "not implemented" contract assertion rather than an accidental broken
import, missing fixture, or invalid SQL.

Only the isolated temporary SQLite database from ``tests/conftest.py`` is used.
The real ``cards.db``, ``.env``, PostgreSQL, credentials, network, Git, and any
worker process are never touched.
"""

from __future__ import annotations

import ast
import importlib
import inspect
from concurrent.futures import ThreadPoolExecutor

import pytest

import database


CONTRACT_MODULE = "app.agent_runs.worker"
MISSING_MESSAGE = (
    "C2a Agent Worker selection/claiming contract is not implemented: "
    f"missing module {CONTRACT_MODULE}"
)

FORBIDDEN_EXECUTION_IMPORTS = frozenset(
    {
        "asyncio",
        "concurrent",
        "git",
        "http",
        "httpx",
        "multiprocessing",
        "requests",
        "signal",
        "socket",
        "subprocess",
        "threading",
        "time",
        "urllib",
    }
)


class _MissingWorkerContract:
    """Fail each test body with one explicit missing-contract assertion."""

    def __getattr__(self, name: str):
        raise AssertionError(MISSING_MESSAGE)


@pytest.fixture
def worker_contract():
    """Load the proposed Worker contract lazily with an explicit red failure."""

    try:
        return importlib.import_module(CONTRACT_MODULE)
    except ModuleNotFoundError as error:
        if error.name == "app.agent_runs.worker" or CONTRACT_MODULE.startswith(
            f"{error.name}."
        ):
            return _MissingWorkerContract()
        raise


def _create_card(
    *,
    status: str = "ready",
    assignee_id: int | None = None,
    assignee: str | None = None,
    title: str = "Worker card",
    description: str = "Human-approved work",
) -> int:
    return database.create_card(
        {
            "id": 0,
            "title": title,
            "description": description,
            "status": status,
            "assignee": assignee,
            "assignee_id": assignee_id,
        }
    )


def _create_agent(username: str) -> int:
    return database.create_user(
        username,
        "isolated-test-password-hash",
        "agent",
        "2026-01-01T00:00:00+00:00",
    )


def _rows(table: str) -> list[dict]:
    connection = database.get_connection()
    try:
        return [
            dict(row)
            for row in connection.execute(
                f"SELECT * FROM {table} ORDER BY id"
            ).fetchall()
        ]
    finally:
        connection.close()


def _scalar(sql: str) -> int:
    connection = database.get_connection()
    try:
        return connection.execute(sql).fetchone()[0]
    finally:
        connection.close()


def _worker(contract, worker_id: str = "isolated-worker"):
    return contract.WorkerPrincipal(worker_id=worker_id)


# ---------------------------------------------------------------------------
# Read-only candidate selection contract
# ---------------------------------------------------------------------------


def test_select_ready_candidates_filters_and_orders_by_card_id(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    selector = _worker(worker_contract, "selector-worker")
    agent_two = _create_agent("selector-agent-two")
    member_id = seeded_users["member"]["id"]
    agent_id = seeded_agent["id"]

    first = _create_card(assignee_id=agent_id)
    second = _create_card(assignee_id=agent_two)
    third = _create_card(assignee_id=agent_id)
    _create_card(status="spec", assignee_id=agent_id)
    _create_card(assignee_id=None, assignee="legacy-text-only")
    _create_card(assignee_id=member_id)
    _create_card(status="in_progress", assignee_id=agent_id)

    initial = worker_contract.select_ready_candidates(
        worker=selector,
        limit=10,
    )
    assert [
        (candidate.card_id, candidate.agent_id) for candidate in initial
    ] == [
        (first, agent_id),
        (second, agent_two),
        (third, agent_id),
    ]
    assert initial == sorted(initial, key=lambda candidate: candidate.card_id)

    claimed = worker_contract.claim_worker_card(
        worker=selector,
        card_id=third,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="selection-active-claim",
        now=1_000,
        lease_expires_at=1_600,
    )
    assert claimed.created is True

    after_claim = worker_contract.select_ready_candidates(
        worker=selector,
        limit=10,
    )
    assert [
        (candidate.card_id, candidate.agent_id) for candidate in after_claim
    ] == [
        (first, agent_id),
        (second, agent_two),
    ]
    assert database.get_card(first)["status"] == "ready"
    assert len(_rows("agent_runs")) == 1


def test_candidate_selection_is_bounded_and_rejects_invalid_limits(
    worker_contract,
    seeded_agent,
):
    selector = _worker(worker_contract, "bounded-selector")
    agent_id = seeded_agent["id"]
    cards = [
        _create_card(assignee_id=agent_id, title=f"Bounded card {index}")
        for index in range(3)
    ]

    default_limit = worker_contract.DEFAULT_CANDIDATE_LIMIT
    maximum_limit = worker_contract.MAX_CANDIDATE_LIMIT
    assert 1 <= default_limit <= maximum_limit

    default_batch = worker_contract.select_ready_candidates(worker=selector)
    assert len(default_batch) <= default_limit
    assert [candidate.card_id for candidate in default_batch] == cards[
        : len(default_batch)
    ]

    limited = worker_contract.select_ready_candidates(
        worker=selector,
        limit=2,
    )
    assert [candidate.card_id for candidate in limited] == cards[:2]

    for invalid_limit in (0, -1, True, maximum_limit + 1):
        with pytest.raises(worker_contract.AgentWorkerValidationError):
            worker_contract.select_ready_candidates(
                worker=selector,
                limit=invalid_limit,
            )

    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []


def test_empty_eligible_queue_returns_empty_batch_without_writes(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    selector = _worker(worker_contract, "empty-queue-worker")
    _create_card(status="spec", assignee_id=seeded_agent["id"])
    _create_card(assignee_id=None, assignee="legacy-only")
    _create_card(assignee_id=seeded_users["member"]["id"])

    assert (
        worker_contract.select_ready_candidates(worker=selector, limit=10)
        == []
    )
    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []


def test_concurrent_selection_is_read_only_and_deterministic(
    worker_contract,
    seeded_agent,
):
    agent_id = seeded_agent["id"]
    cards = [
        _create_card(assignee_id=agent_id, title=f"Stable card {index}")
        for index in range(3)
    ]
    workers = [
        _worker(worker_contract, f"reader-{index}") for index in range(4)
    ]

    def select(index: int):
        return [
            (candidate.card_id, candidate.agent_id)
            for candidate in worker_contract.select_ready_candidates(
                worker=workers[index],
                limit=3,
            )
        ]

    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        outcomes = list(pool.map(select, range(len(workers))))

    expected = [(card_id, agent_id) for card_id in cards]
    assert outcomes == [expected for _ in workers]
    assert _rows("agent_runs") == []


# ---------------------------------------------------------------------------
# Worker identity and safe refusal boundary
# ---------------------------------------------------------------------------


def test_worker_identity_fails_closed_and_rejects_impersonation(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)
    users_before = _scalar("SELECT COUNT(*) FROM users")
    sessions_before = _scalar("SELECT COUNT(*) FROM sessions")

    forged_identities = (
        None,
        "raw-agent-token",
        {"id": agent_id, "username": "test-agent", "role": "agent"},
        {"id": member_id, "username": "test-member", "role": "member"},
        {"id": seeded_users["admin"]["id"], "role": "admin"},
        {"id": agent_id, "role": "worker"},
        agent_id,
    )

    for credential in forged_identities:
        with pytest.raises(
            worker_contract.AgentWorkerIdentityUnavailableError
        ) as error:
            worker_contract.resolve_worker_principal(credential=credential)
        assert getattr(error.value, "reason", None) == (
            "worker_identity_unavailable"
        )

    for forged_worker in forged_identities[1:]:
        with pytest.raises(
            worker_contract.AgentWorkerAuthorizationError
        ) as select_error:
            worker_contract.select_ready_candidates(
                worker=forged_worker,
                limit=5,
            )
        assert getattr(select_error.value, "reason", None) == (
            "worker_forbidden"
        )

        with pytest.raises(
            worker_contract.AgentWorkerAuthorizationError
        ) as claim_error:
            worker_contract.claim_worker_card(
                worker=forged_worker,
                card_id=card_id,
                agent_id=agent_id,
                requested_by=member_id,
                idempotency_key="forged-worker-key",
                now=1_000,
                lease_expires_at=1_600,
            )
        assert getattr(claim_error.value, "reason", None) == (
            "worker_forbidden"
        )

    assert _scalar("SELECT COUNT(*) FROM users") == users_before
    assert _scalar("SELECT COUNT(*) FROM sessions") == sessions_before
    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []
    assert database.get_card(card_id)["status"] == "ready"


# ---------------------------------------------------------------------------
# Atomic worker claim, assignment revalidation, and duplicates
# ---------------------------------------------------------------------------


def test_worker_claim_persists_run_and_replays_lost_response(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    worker = _worker(worker_contract, "claim-worker")
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)

    first = worker_contract.claim_worker_card(
        worker=worker,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="worker-claim-key",
        now=1_000,
        lease_expires_at=1_600,
    )

    assert first.created is True
    run = first.run
    assert run.card_id == card_id
    assert run.agent_id == agent_id
    assert run.requested_by == member_id
    assert run.idempotency_key == "worker-claim-key"
    assert run.claim_state == "claimed"
    assert run.lease_expires_at == 1_600
    assert run.heartbeat_at == 1_000
    assert run.created_at == 1_000
    assert run.updated_at == 1_000
    assert run.fencing_token > 0
    assert database.get_card(card_id)["status"] == "ready"

    replay = worker_contract.claim_worker_card(
        worker=worker,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="worker-claim-key",
        now=1_100,
        lease_expires_at=1_700,
    )

    assert replay.created is False
    assert replay.run == first.run
    assert len(_rows("agent_runs")) == 1
    assert [row["claim_state"] for row in _rows("agent_runs")] == ["claimed"]


def test_competing_worker_claim_identifies_active_run_without_duplicate(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    first_worker = _worker(worker_contract, "first-worker")
    second_worker = _worker(worker_contract, "second-worker")
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)

    winner = worker_contract.claim_worker_card(
        worker=first_worker,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="first-worker-key",
        now=1_000,
        lease_expires_at=1_600,
    )

    with pytest.raises(
        worker_contract.AgentWorkerClaimConflictError
    ) as error:
        worker_contract.claim_worker_card(
            worker=second_worker,
            card_id=card_id,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="second-worker-key",
            now=1_000,
            lease_expires_at=1_600,
        )

    assert not isinstance(
        error.value,
        worker_contract.AgentWorkerRecoveryRequiredError,
    )
    assert getattr(error.value, "reason", None) == "active_run_exists"
    assert getattr(error.value, "active_run_id", None) == winner.run.run_id
    assert len(_rows("agent_runs")) == 1
    assert database.get_card(card_id)["status"] == "ready"


def test_claim_revalidates_assignment_changed_after_selection(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    worker = _worker(worker_contract, "revalidation-worker")
    original_agent = seeded_agent["id"]
    new_agent = _create_agent("reassigned-agent")
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=original_agent)

    candidates = worker_contract.select_ready_candidates(
        worker=worker,
        limit=5,
    )
    assert [
        (candidate.card_id, candidate.agent_id) for candidate in candidates
    ] == [(card_id, original_agent)]

    def reassign(row: dict) -> dict:
        updated = dict(row)
        updated["assignee"] = None
        updated["assignee_id"] = new_agent
        return updated

    assert database.update_card(card_id, reassign) is not None

    with pytest.raises(
        worker_contract.AgentWorkerCardEligibilityError
    ) as error:
        worker_contract.claim_worker_card(
            worker=worker,
            card_id=card_id,
            agent_id=original_agent,
            requested_by=member_id,
            idempotency_key="stale-selection-key",
            now=1_000,
            lease_expires_at=1_600,
        )

    assert getattr(error.value, "reason", None) == (
        "card_assignment_mismatch"
    )
    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []
    assert database.get_card(card_id)["assignee_id"] == new_agent

    refreshed = worker_contract.select_ready_candidates(
        worker=worker,
        limit=5,
    )
    assert [
        (candidate.card_id, candidate.agent_id) for candidate in refreshed
    ] == [(card_id, new_agent)]

    accepted = worker_contract.claim_worker_card(
        worker=worker,
        card_id=card_id,
        agent_id=new_agent,
        requested_by=member_id,
        idempotency_key="fresh-selection-key",
        now=1_000,
        lease_expires_at=1_600,
    )
    assert accepted.created is True
    assert accepted.run.agent_id == new_agent


@pytest.mark.parametrize(
    ("assignee_id", "claimant_id", "expected_reason"),
    [
        (None, "seeded_agent", "card_assignment_missing"),
        ("member", "member", "agent_identity_invalid"),
    ],
)
def test_claim_rejects_missing_assignment_or_non_agent_assignee(
    worker_contract,
    seeded_users,
    seeded_agent,
    assignee_id,
    claimant_id,
    expected_reason,
):
    worker = _worker(worker_contract, "eligibility-worker")
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]

    resolved_assignee_id = (
        agent_id if assignee_id == "seeded_agent" else member_id
        if assignee_id == "member"
        else assignee_id
    )
    resolved_claimant_id = (
        agent_id if claimant_id == "seeded_agent" else member_id
    )
    card_id = _create_card(
        assignee_id=resolved_assignee_id,
        assignee="legacy-text" if assignee_id is None else None,
    )

    with pytest.raises(
        worker_contract.AgentWorkerCardEligibilityError
    ) as error:
        worker_contract.claim_worker_card(
            worker=worker,
            card_id=card_id,
            agent_id=resolved_claimant_id,
            requested_by=member_id,
            idempotency_key="ineligible-worker-key",
            now=1_000,
            lease_expires_at=1_600,
        )

    assert getattr(error.value, "reason", None) == expected_reason
    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []
    assert database.get_card(card_id)["status"] == "ready"


def test_concurrent_worker_claims_produce_exactly_one_winner(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)
    workers = [
        _worker(worker_contract, f"race-worker-{index}") for index in range(6)
    ]

    def attempt(index: int):
        try:
            result = worker_contract.claim_worker_card(
                worker=workers[index],
                card_id=card_id,
                agent_id=agent_id,
                requested_by=member_id,
                idempotency_key=f"race-worker-key-{index}",
                now=1_000,
                lease_expires_at=1_600,
            )
            return ("won", result.run.run_id, result.created)
        except worker_contract.AgentWorkerClaimConflictError as error:
            return (
                "conflict",
                getattr(error, "reason", None),
                getattr(error, "active_run_id", None),
            )
        except Exception as error:  # pragma: no cover - failure diagnostics
            return ("error", type(error).__name__, str(error))

    with ThreadPoolExecutor(max_workers=len(workers)) as pool:
        outcomes = list(pool.map(attempt, range(len(workers))))

    errors = [outcome for outcome in outcomes if outcome[0] == "error"]
    assert errors == [], f"concurrent worker claims raised: {errors}"

    winners = [outcome for outcome in outcomes if outcome[0] == "won"]
    conflicts = [outcome for outcome in outcomes if outcome[0] == "conflict"]
    assert len(winners) == 1
    assert winners[0][2] is True
    assert len(conflicts) == len(workers) - 1

    winner_run_id = winners[0][1]
    assert all(
        reason == "active_run_exists" and active_run_id == winner_run_id
        for _kind, reason, active_run_id in conflicts
    )

    runs = _rows("agent_runs")
    assert len(runs) == 1
    assert runs[0]["id"] == winner_run_id
    assert runs[0]["claim_state"] == "claimed"
    assert database.get_card(card_id)["status"] == "ready"
    assert (
        worker_contract.select_ready_candidates(
            worker=workers[0],
            limit=5,
        )
        == []
    )


def test_expired_claim_is_never_auto_taken_over(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    first_worker = _worker(worker_contract, "stale-owner")
    next_worker = _worker(worker_contract, "stale-contender")
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)

    stale = worker_contract.claim_worker_card(
        worker=first_worker,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="stale-worker-key",
        now=100,
        lease_expires_at=200,
    )

    assert (
        worker_contract.select_ready_candidates(
            worker=next_worker,
            limit=5,
        )
        == []
    )

    with pytest.raises(
        worker_contract.AgentWorkerRecoveryRequiredError
    ) as error:
        worker_contract.claim_worker_card(
            worker=next_worker,
            card_id=card_id,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="stale-takeover-key",
            now=200,
            lease_expires_at=300,
        )

    assert getattr(error.value, "reason", None) == (
        "stale_claim_recovery_required"
    )
    assert getattr(error.value, "active_run_id", None) == (
        stale.run.run_id
    )
    runs = _rows("agent_runs")
    assert len(runs) == 1
    assert runs[0]["claim_state"] == "claimed"
    assert runs[0]["fencing_token"] == stale.run.fencing_token
    assert database.get_card(card_id)["status"] == "ready"


def test_worker_claim_transaction_failure_rolls_back_all_writes(
    worker_contract,
    seeded_users,
    seeded_agent,
):
    worker = _worker(worker_contract, "rollback-worker")
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)

    connection = database.get_connection()
    try:
        connection.execute(
            """
            CREATE TRIGGER fail_worker_claim_insert
            BEFORE INSERT ON agent_runs
            BEGIN
                SELECT RAISE(ABORT, 'forced worker claim failure');
            END
            """
        )
        connection.commit()
    finally:
        connection.close()

    try:
        with pytest.raises(Exception) as error:
            worker_contract.claim_worker_card(
                worker=worker,
                card_id=card_id,
                agent_id=agent_id,
                requested_by=member_id,
                idempotency_key="rollback-worker-key",
                now=1_000,
                lease_expires_at=1_600,
            )
        assert not isinstance(error.value, AssertionError)
    finally:
        connection = database.get_connection()
        try:
            connection.execute(
                "DROP TRIGGER IF EXISTS fail_worker_claim_insert"
            )
            connection.commit()
        finally:
            connection.close()

    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []

    retry = worker_contract.claim_worker_card(
        worker=worker,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="rollback-worker-key",
        now=1_000,
        lease_expires_at=1_600,
    )
    assert retry.created is True
    assert retry.run.run_id == 1
    assert retry.run.fencing_token == 1


def test_worker_contract_module_has_no_execution_or_polling_imports(
    worker_contract,
):
    module_name = worker_contract.__name__
    assert module_name == CONTRACT_MODULE

    tree = ast.parse(inspect.getsource(worker_contract))
    imported_roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".")[0])

    assert imported_roots.isdisjoint(FORBIDDEN_EXECUTION_IMPORTS), (
        "Worker contract must remain non-executable; forbidden imports: "
        f"{sorted(imported_roots & FORBIDDEN_EXECUTION_IMPORTS)}"
    )
