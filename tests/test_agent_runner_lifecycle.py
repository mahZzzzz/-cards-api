"""C1b: Agent Runner request lifecycle and approval safety contract.

Written failing-first against the C1a tree. C1a proved only the
disabled-by-default configuration/refusal boundary. C1b adds a pure,
deterministic request lifecycle state model and an explicit human approval
boundary, with **no** execution path, database model, endpoint, worker,
process, network, Git, or credential side effect.

The model intentionally has no ``running``, ``succeeded``, or ``failed``
states. Those belong to a future, separately approved execution phase. A
valid approval record is never sufficient to execute: the C1a
``AgentRunner.request_execution`` refusal boundary still refuses even when
``AGENT_RUNNER_ENABLED=true``.
"""

import logging
import secrets
import subprocess

import pytest

import database
from app import auth


LOGGER_NAME = "cards.security"
ENABLED_ENV = "AGENT_RUNNER_ENABLED"
EXPECTED_STATES = {
    "requested",
    "awaiting_approval",
    "approved",
    "rejected",
    "cancelled",
    "expired",
}
EXPECTED_TERMINAL = {"rejected", "cancelled", "expired"}


@pytest.fixture(autouse=True)
def security_caplog(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    return caplog


def load_agent_runner():
    """Import the module lazily so red runs fail per test, not at collection."""

    import importlib

    return importlib.import_module("app.agent_runner")


def make_request(
    module,
    *,
    request_id=1,
    card_id=10,
    agent_id=20,
    requested_by=30,
    expires_at=None,
):
    return module.create_execution_request(
        request_id=request_id,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=requested_by,
        expires_at=expires_at,
    )


def make_approval(
    module,
    *,
    request_id=1,
    approver_id=30,
    approver_role="admin",
    decision="approved",
    expires_at=1000,
):
    return module.ApprovalRecord(
        request_id=request_id,
        approver_id=approver_id,
        approver_role=approver_role,
        decision=decision,
        expires_at=expires_at,
    )


def move(module, request, target, **kwargs):
    params = {
        "actor_id": 30,
        "actor_role": "admin",
        "now": 20,
    }
    params.update(kwargs)
    return module.transition_execution_request(request, target, **params)


def build_in_state(module, state):
    """Build a valid record in ``state`` through the public pure API."""

    if state == "expired":
        request = make_request(module, expires_at=50)
        return module.expire_execution_request(request, now=50)

    request = make_request(module)

    if state == "requested":
        return request

    awaiting = move(module, request, "awaiting_approval", now=10)

    if state == "awaiting_approval":
        return awaiting

    if state == "approved":
        approval = make_approval(module, expires_at=1000)
        return move(
            module,
            awaiting,
            "approved",
            now=20,
            approval=approval,
        )

    if state == "rejected":
        approval = make_approval(
            module,
            decision="rejected",
            expires_at=1000,
        )
        return move(
            module,
            awaiting,
            "rejected",
            now=20,
            approval=approval,
        )

    if state == "cancelled":
        return move(
            module,
            request,
            "cancelled",
            actor_id=30,
            actor_role="member",
            now=10,
        )

    raise AssertionError(f"unsupported state {state}")


def install_process_guard(monkeypatch):
    calls = []

    def guard(label):
        def _guard(*args, **kwargs):
            calls.append(label)
            raise AssertionError(f"{label} must not be called")

        return _guard

    for name in ("Popen", "run", "call", "check_call", "check_output"):
        monkeypatch.setattr(subprocess, name, guard(f"subprocess.{name}"))

    return calls


def install_database_and_credential_guard(monkeypatch):
    calls = []

    def guard(label):
        def _guard(*args, **kwargs):
            calls.append(label)
            raise AssertionError(f"{label} must not be called")

        return _guard

    monkeypatch.setattr(
        database,
        "get_connection",
        guard("database.get_connection"),
    )
    monkeypatch.setattr(
        database,
        "create_user",
        guard("database.create_user"),
    )
    monkeypatch.setattr(
        database,
        "create_session",
        guard("database.create_session"),
    )
    monkeypatch.setattr(
        auth,
        "issue_token",
        guard("auth.issue_token"),
    )
    monkeypatch.setattr(
        auth,
        "hash_password",
        guard("auth.hash_password"),
    )
    monkeypatch.setattr(
        secrets,
        "token_urlsafe",
        guard("secrets.token_urlsafe"),
    )
    monkeypatch.setattr(
        secrets,
        "token_bytes",
        guard("secrets.token_bytes"),
    )
    return calls


# --------------------------------------------------------------------------
# State model and permitted transitions
# --------------------------------------------------------------------------


def test_state_model_has_only_non_executable_states():
    agent_runner = load_agent_runner()

    assert agent_runner.EXECUTION_REQUEST_STATES == frozenset(
        EXPECTED_STATES
    )
    assert agent_runner.TERMINAL_EXECUTION_REQUEST_STATES == frozenset(
        EXPECTED_TERMINAL
    )

    for forbidden_state in ("running", "succeeded", "failed"):
        assert forbidden_state not in agent_runner.EXECUTION_REQUEST_STATES


def test_permitted_transition_map_is_explicit_and_minimal():
    agent_runner = load_agent_runner()

    assert agent_runner.ALLOWED_EXECUTION_REQUEST_TRANSITIONS == {
        "requested": frozenset(
            {"awaiting_approval", "cancelled", "expired"}
        ),
        "awaiting_approval": frozenset(
            {"approved", "rejected", "cancelled", "expired"}
        ),
        "approved": frozenset({"cancelled", "expired"}),
        "rejected": frozenset(),
        "cancelled": frozenset(),
        "expired": frozenset(),
    }


def test_new_request_starts_requested_and_is_not_approved_or_executable():
    agent_runner = load_agent_runner()

    request = make_request(agent_runner)

    assert request.state == agent_runner.EXECUTION_REQUEST_STATE_REQUESTED
    assert request.state == "requested"
    assert request.approval is None
    assert make_request(agent_runner) == request
    assert agent_runner.validate_execution_request(request) is request
    assert agent_runner.is_execution_approved(request, now=10) is False
    assert agent_runner.is_execution_approved(None, now=10) is False


def test_request_model_does_not_accept_an_inferred_approved_flag():
    agent_runner = load_agent_runner()

    with pytest.raises(TypeError):
        agent_runner.create_execution_request(
            request_id=1,
            card_id=10,
            agent_id=20,
            requested_by=30,
            approved=True,
        )


def test_awaiting_then_explicit_human_approval_records_approval():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)

    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    assert awaiting.state == "awaiting_approval"
    assert awaiting.approval is None

    approval = make_approval(agent_runner, expires_at=100)
    approved = move(
        agent_runner,
        awaiting,
        "approved",
        now=20,
        approval=approval,
    )

    assert approved.state == "approved"
    assert approved.approval == approval
    assert agent_runner.is_execution_approved(approved, now=20) is True
    assert agent_runner.is_execution_approved(approved, now=99) is True
    assert agent_runner.is_execution_approved(approved, now=100) is False


def test_rejected_execution_request_is_terminal_and_never_approved():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    rejection = make_approval(
        agent_runner,
        approver_role="member",
        decision="rejected",
        expires_at=100,
    )

    rejected = move(
        agent_runner,
        awaiting,
        "rejected",
        actor_role="member",
        now=20,
        approval=rejection,
    )

    assert rejected.state == "rejected"
    assert rejected.approval == rejection
    assert agent_runner.is_execution_approved(rejected, now=20) is False

    with pytest.raises(agent_runner.InvalidExecutionTransitionError):
        move(
            agent_runner,
            rejected,
            "approved",
            now=21,
            approval=make_approval(agent_runner, expires_at=100),
        )


@pytest.mark.parametrize("target", ["running", "succeeded", "failed"])
def test_future_execution_states_are_not_transition_targets(target):
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        move(agent_runner, request, target)


@pytest.mark.parametrize(
    "start_state,target",
    [
        ("requested", "approved"),
        ("requested", "rejected"),
        ("awaiting_approval", "requested"),
        ("approved", "requested"),
        ("approved", "awaiting_approval"),
        ("approved", "approved"),
        ("rejected", "requested"),
        ("rejected", "awaiting_approval"),
        ("rejected", "approved"),
        ("rejected", "cancelled"),
        ("cancelled", "requested"),
        ("cancelled", "approved"),
        ("cancelled", "cancelled"),
        ("expired", "requested"),
        ("expired", "approved"),
        ("expired", "expired"),
    ],
)
def test_unauthorized_or_stale_transitions_are_rejected(start_state, target):
    agent_runner = load_agent_runner()
    request = build_in_state(agent_runner, start_state)

    with pytest.raises(agent_runner.InvalidExecutionTransitionError):
        move(
            agent_runner,
            request,
            target,
            now=30,
            approval=make_approval(agent_runner, expires_at=1000),
        )


# --------------------------------------------------------------------------
# Approval policy: explicit, human, unexpired, bound to one request
# --------------------------------------------------------------------------


def test_missing_approval_record_cannot_approve_a_request():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(agent_runner, awaiting, "approved", now=20, approval=None)

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        agent_runner.ExecutionRequestRecord(
            request_id=1,
            card_id=10,
            agent_id=20,
            requested_by=30,
            state="approved",
            approval=None,
        )


@pytest.mark.parametrize("approver_role", ["agent", "root", "", None])
def test_only_human_roles_can_be_recorded_as_approvers(approver_role):
    agent_runner = load_agent_runner()

    with pytest.raises(agent_runner.InvalidApprovalError):
        make_approval(agent_runner, approver_role=approver_role)


def test_agent_cannot_approve_own_execution_request_even_with_forged_role():
    agent_runner = load_agent_runner()
    request = make_request(
        agent_runner,
        agent_id=7,
        requested_by=7,
    )
    awaiting = move(
        agent_runner,
        request,
        "awaiting_approval",
        actor_id=30,
        actor_role="member",
        now=10,
    )

    # Even an approval record that claims a human role cannot let the
    # target agent identity approve its own execution request.
    forged = make_approval(
        agent_runner,
        approver_id=7,
        approver_role="admin",
        expires_at=1000,
    )

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(
            agent_runner,
            awaiting,
            "approved",
            actor_id=7,
            actor_role="admin",
            now=20,
            approval=forged,
        )


def test_agent_actor_role_cannot_approve_or_escalate_to_admin():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner, agent_id=7, requested_by=30)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    admin_claim = make_approval(
        agent_runner,
        approver_id=40,
        approver_role="admin",
        expires_at=1000,
    )

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(
            agent_runner,
            awaiting,
            "approved",
            actor_id=40,
            actor_role="agent",
            now=20,
            approval=admin_claim,
        )

    # An approval record itself can never carry the agent role as a
    # self-granted approval identity.
    with pytest.raises(agent_runner.InvalidApprovalError):
        make_approval(
            agent_runner,
            approver_id=40,
            approver_role="agent",
            expires_at=1000,
        )


def test_approval_actor_must_match_the_recorded_approver():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    approval = make_approval(
        agent_runner,
        approver_id=30,
        approver_role="admin",
        expires_at=1000,
    )

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(
            agent_runner,
            awaiting,
            "approved",
            actor_id=31,
            actor_role="admin",
            now=20,
            approval=approval,
        )

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(
            agent_runner,
            awaiting,
            "approved",
            actor_id=30,
            actor_role="member",
            now=20,
            approval=approval,
        )


def test_rejected_decision_record_cannot_be_used_to_approve():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    rejection = make_approval(
        agent_runner,
        decision="rejected",
        expires_at=1000,
    )

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(
            agent_runner,
            awaiting,
            "approved",
            now=20,
            approval=rejection,
        )


def test_expired_approval_cannot_transition_or_authorize_execution():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    approval = make_approval(agent_runner, expires_at=100)

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(
            agent_runner,
            awaiting,
            "approved",
            now=100,
            approval=approval,
        )

    approved = move(
        agent_runner,
        awaiting,
        "approved",
        now=99,
        approval=approval,
    )
    assert agent_runner.is_execution_approved(approved, now=99) is True
    assert agent_runner.is_execution_approved(approved, now=100) is False

    expired = agent_runner.expire_execution_request(approved, now=100)
    assert expired.state == "expired"
    assert agent_runner.is_execution_approved(expired, now=99) is False


def test_cross_request_approval_is_rejected():
    agent_runner = load_agent_runner()
    request_one = make_request(agent_runner, request_id=1)
    request_two = make_request(agent_runner, request_id=2)
    awaiting_two = move(
        agent_runner,
        request_two,
        "awaiting_approval",
        now=10,
    )
    approval_for_one = make_approval(
        agent_runner,
        request_id=1,
        expires_at=1000,
    )

    with pytest.raises(agent_runner.InvalidApprovalError):
        move(
            agent_runner,
            awaiting_two,
            "approved",
            now=20,
            approval=approval_for_one,
        )

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        agent_runner.ExecutionRequestRecord(
            request_id=2,
            card_id=10,
            agent_id=20,
            requested_by=30,
            state="approved",
            approval=approval_for_one,
        )

    # Sanity check: the same approval does belong to request one.
    awaiting_one = move(
        agent_runner,
        request_one,
        "awaiting_approval",
        now=10,
    )
    approved_one = move(
        agent_runner,
        awaiting_one,
        "approved",
        now=20,
        approval=approval_for_one,
    )
    assert approved_one.state == "approved"


def test_approval_replay_on_approved_or_cancelled_request_is_rejected():
    agent_runner = load_agent_runner()
    approval = make_approval(agent_runner, expires_at=1000)
    request = make_request(agent_runner)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    approved = move(
        agent_runner,
        awaiting,
        "approved",
        now=20,
        approval=approval,
    )

    with pytest.raises(agent_runner.InvalidExecutionTransitionError):
        move(
            agent_runner,
            approved,
            "approved",
            now=21,
            approval=approval,
        )

    cancelled = move(
        agent_runner,
        approved,
        "cancelled",
        actor_id=30,
        actor_role="member",
        now=22,
    )
    assert cancelled.state == "cancelled"
    assert cancelled.approval == approval
    assert agent_runner.is_execution_approved(cancelled, now=21) is False

    with pytest.raises(agent_runner.InvalidExecutionTransitionError):
        move(
            agent_runner,
            cancelled,
            "approved",
            now=23,
            approval=approval,
        )


# --------------------------------------------------------------------------
# Cancellation, expiry, and terminal-state behavior
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "start_state",
    ["requested", "awaiting_approval", "approved"],
)
def test_non_terminal_requests_can_be_cancelled_with_valid_actor(start_state):
    agent_runner = load_agent_runner()
    request = build_in_state(agent_runner, start_state)

    cancelled = move(
        agent_runner,
        request,
        "cancelled",
        actor_id=30,
        actor_role="member",
        now=30,
    )

    assert cancelled.state == "cancelled"
    assert agent_runner.is_execution_approved(cancelled, now=20) is False

    with pytest.raises(agent_runner.InvalidExecutionTransitionError):
        move(
            agent_runner,
            cancelled,
            "requested",
            actor_id=30,
            actor_role="member",
            now=31,
        )


def test_request_expiry_blocks_ordinary_transitions_and_requires_expiry_transition():
    agent_runner = load_agent_runner()
    request = make_request(agent_runner, expires_at=50)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    approval = make_approval(agent_runner, expires_at=1000)

    with pytest.raises(agent_runner.InvalidExecutionTransitionError):
        move(
            agent_runner,
            awaiting,
            "approved",
            now=50,
            approval=approval,
        )

    with pytest.raises(agent_runner.InvalidExecutionTransitionError):
        agent_runner.expire_execution_request(awaiting, now=49)

    expired = agent_runner.expire_execution_request(awaiting, now=50)
    assert expired.state == "expired"
    assert agent_runner.is_execution_approved(expired, now=50) is False


def test_terminal_requests_cannot_be_expired_or_reopened():
    agent_runner = load_agent_runner()

    for state in ("rejected", "cancelled", "expired"):
        terminal = build_in_state(agent_runner, state)

        with pytest.raises(agent_runner.InvalidExecutionTransitionError):
            agent_runner.expire_execution_request(terminal, now=9999)

        for target in EXPECTED_STATES:
            with pytest.raises(agent_runner.InvalidExecutionTransitionError):
                move(
                    agent_runner,
                    terminal,
                    target,
                    now=9999,
                    approval=make_approval(agent_runner, expires_at=10000),
                )


# --------------------------------------------------------------------------
# Malformed request, actor, and approval identifiers
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field",
    ["request_id", "card_id", "agent_id", "requested_by"],
)
@pytest.mark.parametrize("bad_value", [None, 0, -1, True, "1", 1.0])
def test_request_ids_must_be_positive_integers(field, bad_value):
    agent_runner = load_agent_runner()

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        make_request(agent_runner, **{field: bad_value})


@pytest.mark.parametrize("bad_value", [0, -1, True, "50", 1.5])
def test_request_expiry_must_be_a_positive_integer_when_set(bad_value):
    agent_runner = load_agent_runner()

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        make_request(agent_runner, expires_at=bad_value)


@pytest.mark.parametrize(
    "field",
    ["request_id", "approver_id", "expires_at"],
)
@pytest.mark.parametrize("bad_value", [None, 0, -1, True, "1", 1.0])
def test_approval_ids_and_expiry_must_be_positive_integers(
    field,
    bad_value,
):
    agent_runner = load_agent_runner()

    with pytest.raises(agent_runner.InvalidApprovalError):
        make_approval(agent_runner, **{field: bad_value})


@pytest.mark.parametrize("bad_value", ["pending", "closed", " approved ", "", None])
def test_approval_decision_must_be_approved_or_rejected(bad_value):
    agent_runner = load_agent_runner()

    with pytest.raises(agent_runner.InvalidApprovalError):
        make_approval(agent_runner, decision=bad_value)


@pytest.mark.parametrize("actor_id", [None, 0, -1, True, "30", 1.0])
def test_transition_rejects_missing_or_malformed_actor_id(actor_id):
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        move(
            agent_runner,
            request,
            "awaiting_approval",
            actor_id=actor_id,
        )


@pytest.mark.parametrize(
    "actor_role",
    [None, "", " ", "admin ", "root", "superuser", 1],
)
def test_transition_rejects_malformed_or_unknown_actor_role(actor_role):
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        move(
            agent_runner,
            request,
            "awaiting_approval",
            actor_role=actor_role,
        )


@pytest.mark.parametrize("bad_now", [None, -1, True, "10", 1.5])
def test_transition_rejects_malformed_time(bad_now):
    agent_runner = load_agent_runner()
    request = make_request(agent_runner)

    with pytest.raises(agent_runner.ExecutionRequestValidationError):
        move(
            agent_runner,
            request,
            "awaiting_approval",
            now=bad_now,
        )


def test_validate_execution_request_rejects_missing_or_wrong_type():
    agent_runner = load_agent_runner()

    for invalid in (None, "request", {}, 1, make_request(agent_runner)):
        if isinstance(invalid, agent_runner.ExecutionRequestRecord):
            continue
        with pytest.raises(agent_runner.ExecutionRequestValidationError):
            agent_runner.validate_execution_request(invalid)


def test_is_execution_approved_is_fail_closed_for_malformed_inputs():
    agent_runner = load_agent_runner()

    assert agent_runner.is_execution_approved(None, now=10) is False
    assert agent_runner.is_execution_approved("approved", now=10) is False
    assert (
        agent_runner.is_execution_approved(
            make_request(agent_runner),
            now=10,
        )
        is False
    )


# --------------------------------------------------------------------------
# Approval cannot bypass the C1a disabled/unavailable refusal boundary
# --------------------------------------------------------------------------


def test_approved_request_cannot_bypass_disabled_runner_boundary(
    monkeypatch,
    security_caplog,
):
    monkeypatch.delenv(ENABLED_ENV, raising=False)
    agent_runner = load_agent_runner()
    approved = build_in_state(agent_runner, "approved")
    assert agent_runner.is_execution_approved(approved, now=20) is True

    process_calls = install_process_guard(monkeypatch)
    database_calls = install_database_and_credential_guard(monkeypatch)
    runner = agent_runner.AgentRunner()

    with pytest.raises(agent_runner.AgentRunnerDisabledError):
        runner.request_execution(approved)

    assert runner.running is False
    assert process_calls == []
    assert database_calls == []

    denials = [
        payload
        for payload in (
            record.security
            for record in security_caplog.records
            if getattr(record, "security", None) is not None
        )
        if payload["event"] == "agent_runner.execution.denied"
    ]
    assert len(denials) == 1
    assert denials[0]["reason"] == "runner_disabled"
    assert denials[0]["card_id"] == 10
    assert denials[0]["agent_id"] == 20


def test_approved_request_cannot_bypass_enabled_but_unavailable_boundary(
    monkeypatch,
    security_caplog,
):
    monkeypatch.setenv(ENABLED_ENV, "true")
    agent_runner = load_agent_runner()
    approved = build_in_state(agent_runner, "approved")
    assert agent_runner.is_execution_approved(approved, now=20) is True

    process_calls = install_process_guard(monkeypatch)
    database_calls = install_database_and_credential_guard(monkeypatch)
    runner = agent_runner.AgentRunner()

    with pytest.raises(agent_runner.AgentRunnerUnavailableError):
        runner.request_execution(approved)

    assert runner.running is False
    assert process_calls == []
    assert database_calls == []

    denials = [
        payload
        for payload in (
            record.security
            for record in security_caplog.records
            if getattr(record, "security", None) is not None
        )
        if payload["event"] == "agent_runner.execution.denied"
    ]
    assert len(denials) == 1
    assert denials[0]["reason"] == "runner_unavailable"
    assert denials[0]["card_id"] == 10
    assert denials[0]["agent_id"] == 20


def test_full_lifecycle_validation_is_side_effect_free(monkeypatch):
    agent_runner = load_agent_runner()
    process_calls = install_process_guard(monkeypatch)
    database_calls = install_database_and_credential_guard(monkeypatch)

    request = make_request(agent_runner)
    awaiting = move(agent_runner, request, "awaiting_approval", now=10)
    approval = make_approval(agent_runner, expires_at=100)
    approved = move(
        agent_runner,
        awaiting,
        "approved",
        now=20,
        approval=approval,
    )
    assert agent_runner.is_execution_approved(approved, now=20) is True
    cancelled = move(
        agent_runner,
        approved,
        "cancelled",
        actor_id=30,
        actor_role="member",
        now=30,
    )
    assert cancelled.state == "cancelled"

    assert process_calls == []
    assert database_calls == []
