"""Agent Runner contract and disabled-by-default safety boundary (C1a/C1b).

This module is the configuration, request-lifecycle, approval-validation, and
execution-refusal boundary only. It does not implement an executor, shell,
subprocess launcher, worktree/Git lifecycle, network client, credential
provisioning, persistence, endpoint, or background worker. See
``docs/adr/0002-agent-runner-contract.md`` for the contract and the unresolved
product decisions that require approval before any execution is built.

Fail-closed rules enforced here:

- ``AGENT_RUNNER_ENABLED`` unset or blank means disabled;
- an unrecognized value raises ``AgentRunnerConfigurationError`` instead of
  enabling the runner, and the raw value is never echoed;
- constructing or importing this module starts nothing and touches no
  database, credential store, filesystem workspace, or process table;
- a disabled execution request raises ``AgentRunnerDisabledError`` before any
  side effect;
- even when the opt-in flag is truthy, C1a/C1b has no executor, so a request
  raises ``AgentRunnerUnavailableError`` before any side effect;
- C1b's pure lifecycle model has no executable state: an explicit, unexpired,
  human approval record bound to the same request is required before
  ``is_execution_approved`` is true, and even then the C1a refusal boundary
  still refuses to execute anything.

Refusals emit one sanitized ``agent_runner.execution.denied`` audit event
through the existing ``cards.security`` logger (IDs and a fixed reason only).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from typing import Mapping

from app.security_logging import log_security_event


AGENT_RUNNER_ENABLED_ENV = "AGENT_RUNNER_ENABLED"

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})

# Default-disabled when the variable is absent, blank, or explicitly false.
_DEFAULT_ENABLED = False


class AgentRunnerConfigurationError(RuntimeError):
    """The Agent Runner configuration is invalid and cannot be used."""


class AgentRunnerDisabledError(RuntimeError):
    """An execution request was refused because the Agent Runner is disabled."""


class AgentRunnerUnavailableError(RuntimeError):
    """Configuration opted in, but C1a provides no executor to run."""


@dataclass(frozen=True)
class AgentRunnerConfig:
    """Minimal Agent Runner configuration; disabled unless explicitly opted in."""

    enabled: bool = _DEFAULT_ENABLED

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise AgentRunnerConfigurationError(
                "AGENT_RUNNER_ENABLED must be a boolean value."
            )


@dataclass(frozen=True)
class ExecutionRequest:
    """Identifier-only request shape for the C1a refusal boundary.

    No instructions, credentials, paths, or repository details are accepted
    here. A future approved execution phase must define and validate its own
    immutable request contract.
    """

    card_id: int
    agent_id: int
    requested_by: int | None = None


# --------------------------------------------------------------------------
# C1b: pure request lifecycle and approval safety contract
# --------------------------------------------------------------------------
#
# There are deliberately no ``running``, ``succeeded``, or ``failed`` states:
# those belong to a later, separately approved execution phase. A record in
# ``approved`` has only passed the approval gate inside this pure model; it
# never authorizes execution because the C1a AgentRunner boundary still
# refuses every execution request.

EXECUTION_REQUEST_STATE_REQUESTED = "requested"
EXECUTION_REQUEST_STATE_AWAITING_APPROVAL = "awaiting_approval"
EXECUTION_REQUEST_STATE_APPROVED = "approved"
EXECUTION_REQUEST_STATE_REJECTED = "rejected"
EXECUTION_REQUEST_STATE_CANCELLED = "cancelled"
EXECUTION_REQUEST_STATE_EXPIRED = "expired"

EXECUTION_REQUEST_STATES = frozenset(
    {
        EXECUTION_REQUEST_STATE_REQUESTED,
        EXECUTION_REQUEST_STATE_AWAITING_APPROVAL,
        EXECUTION_REQUEST_STATE_APPROVED,
        EXECUTION_REQUEST_STATE_REJECTED,
        EXECUTION_REQUEST_STATE_CANCELLED,
        EXECUTION_REQUEST_STATE_EXPIRED,
    }
)

TERMINAL_EXECUTION_REQUEST_STATES = frozenset(
    {
        EXECUTION_REQUEST_STATE_REJECTED,
        EXECUTION_REQUEST_STATE_CANCELLED,
        EXECUTION_REQUEST_STATE_EXPIRED,
    }
)

ACTOR_ROLES = frozenset({"admin", "member", "agent"})
HUMAN_APPROVER_ROLES = frozenset({"admin", "member"})
APPROVAL_DECISIONS = frozenset({"approved", "rejected"})

ALLOWED_EXECUTION_REQUEST_TRANSITIONS = {
    EXECUTION_REQUEST_STATE_REQUESTED: frozenset(
        {
            EXECUTION_REQUEST_STATE_AWAITING_APPROVAL,
            EXECUTION_REQUEST_STATE_CANCELLED,
            EXECUTION_REQUEST_STATE_EXPIRED,
        }
    ),
    EXECUTION_REQUEST_STATE_AWAITING_APPROVAL: frozenset(
        {
            EXECUTION_REQUEST_STATE_APPROVED,
            EXECUTION_REQUEST_STATE_REJECTED,
            EXECUTION_REQUEST_STATE_CANCELLED,
            EXECUTION_REQUEST_STATE_EXPIRED,
        }
    ),
    EXECUTION_REQUEST_STATE_APPROVED: frozenset(
        {
            EXECUTION_REQUEST_STATE_CANCELLED,
            EXECUTION_REQUEST_STATE_EXPIRED,
        }
    ),
    EXECUTION_REQUEST_STATE_REJECTED: frozenset(),
    EXECUTION_REQUEST_STATE_CANCELLED: frozenset(),
    EXECUTION_REQUEST_STATE_EXPIRED: frozenset(),
}


class ExecutionRequestValidationError(ValueError):
    """Base error for rejected lifecycle/approval model values."""


class InvalidExecutionRequestError(ExecutionRequestValidationError):
    """The execution request or an actor value is malformed."""


class InvalidExecutionTransitionError(ExecutionRequestValidationError):
    """The requested lifecycle transition is not permitted."""


class InvalidApprovalError(ExecutionRequestValidationError):
    """An approval is missing, invalid, expired, or unauthorized."""


def _validate_positive_id(value, field_name, error_type) -> None:
    # bool is an int subclass, so require the exact int type.
    if type(value) is not int or value <= 0:
        raise error_type(f"{field_name} must be a positive integer.")


def _validate_now(now) -> None:
    if type(now) is not int or now < 0:
        raise InvalidExecutionTransitionError(
            "now must be a non-negative integer timestamp."
        )


def _validate_actor(actor_id, actor_role) -> None:
    _validate_positive_id(
        actor_id,
        "actor_id",
        InvalidExecutionRequestError,
    )
    if not isinstance(actor_role, str) or actor_role not in ACTOR_ROLES:
        raise InvalidExecutionRequestError(
            "actor_role must be one of admin, member, or agent."
        )


def _validate_approval_fields(approval) -> None:
    _validate_positive_id(
        getattr(approval, "request_id", None),
        "request_id",
        InvalidApprovalError,
    )
    _validate_positive_id(
        getattr(approval, "approver_id", None),
        "approver_id",
        InvalidApprovalError,
    )
    _validate_positive_id(
        getattr(approval, "expires_at", None),
        "expires_at",
        InvalidApprovalError,
    )

    approver_role = getattr(approval, "approver_role", None)
    if (
        not isinstance(approver_role, str)
        or approver_role not in HUMAN_APPROVER_ROLES
    ):
        raise InvalidApprovalError(
            "Approval requires a human approver role (admin or member)."
        )

    decision = getattr(approval, "decision", None)
    if not isinstance(decision, str) or decision not in APPROVAL_DECISIONS:
        raise InvalidApprovalError(
            "Approval decision must be 'approved' or 'rejected'."
        )


@dataclass(frozen=True)
class ApprovalRecord:
    """Explicit approval decision bound to exactly one execution request.

    The approver must be a human role (``admin`` or ``member``); agents can
    never be recorded as approvers. Whether an independent human (different
    from the requester or builder) is required remains an open instructor
    decision, so this pure model does not invent that rule.
    """

    request_id: int
    approver_id: int
    approver_role: str
    decision: str
    expires_at: int

    def __post_init__(self) -> None:
        _validate_approval_fields(self)


def _validate_request_record_fields(request) -> None:
    _validate_positive_id(
        getattr(request, "request_id", None),
        "request_id",
        InvalidExecutionRequestError,
    )
    _validate_positive_id(
        getattr(request, "card_id", None),
        "card_id",
        InvalidExecutionRequestError,
    )
    _validate_positive_id(
        getattr(request, "agent_id", None),
        "agent_id",
        InvalidExecutionRequestError,
    )
    _validate_positive_id(
        getattr(request, "requested_by", None),
        "requested_by",
        InvalidExecutionRequestError,
    )

    state = getattr(request, "state", None)
    if not isinstance(state, str) or state not in EXECUTION_REQUEST_STATES:
        raise InvalidExecutionRequestError(
            "state must be a known execution request state."
        )

    expires_at = getattr(request, "expires_at", None)
    if expires_at is not None:
        _validate_positive_id(
            expires_at,
            "expires_at",
            InvalidExecutionRequestError,
        )

    approval = getattr(request, "approval", None)

    if approval is not None:
        if not isinstance(approval, ApprovalRecord):
            raise InvalidApprovalError(
                "approval must be an ApprovalRecord."
            )
        _validate_approval_fields(approval)
        if approval.request_id != request.request_id:
            raise InvalidApprovalError(
                "Approval does not belong to this execution request."
            )

    if state in (
        EXECUTION_REQUEST_STATE_REQUESTED,
        EXECUTION_REQUEST_STATE_AWAITING_APPROVAL,
    ):
        if approval is not None:
            raise InvalidApprovalError(
                "An approval record can only be attached when a decision "
                "is recorded."
            )
    elif state == EXECUTION_REQUEST_STATE_APPROVED:
        if approval is None or approval.decision != "approved":
            raise InvalidApprovalError(
                "Approved state requires an explicit approved record."
            )
    elif state == EXECUTION_REQUEST_STATE_REJECTED:
        if approval is None or approval.decision != "rejected":
            raise InvalidApprovalError(
                "Rejected state requires an explicit rejected record."
            )


@dataclass(frozen=True)
class ExecutionRequestRecord:
    """Immutable, pure execution-request lifecycle record (no persistence).

    Times are deterministic non-negative integer timestamps (for example Unix
    epoch seconds) so validation has no clock, I/O, or other side effect.
    Approval is never inferred from a boolean flag: approved/rejected states
    require an explicit :class:`ApprovalRecord` bound to ``request_id``.
    """

    request_id: int
    card_id: int
    agent_id: int
    requested_by: int
    state: str = EXECUTION_REQUEST_STATE_REQUESTED
    expires_at: int | None = None
    approval: ApprovalRecord | None = None

    def __post_init__(self) -> None:
        _validate_request_record_fields(self)


def create_execution_request(
    *,
    request_id: int,
    card_id: int,
    agent_id: int,
    requested_by: int,
    expires_at: int | None = None,
) -> ExecutionRequestRecord:
    """Create a new request in ``requested`` state; it is never approved."""

    return ExecutionRequestRecord(
        request_id=request_id,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=requested_by,
        state=EXECUTION_REQUEST_STATE_REQUESTED,
        expires_at=expires_at,
        approval=None,
    )


def validate_execution_request(
    request: ExecutionRequestRecord,
) -> ExecutionRequestRecord:
    """Validate a lifecycle record without side effects; return it unchanged."""

    if not isinstance(request, ExecutionRequestRecord):
        raise InvalidExecutionRequestError(
            "request must be an ExecutionRequestRecord."
        )

    _validate_request_record_fields(request)
    return request


def _validate_approval_decision(
    request: ExecutionRequestRecord,
    approval: ApprovalRecord | None,
    *,
    actor_id: int,
    actor_role: str,
    now: int,
    expected_decision: str,
) -> None:
    if approval is None:
        raise InvalidApprovalError(
            "An explicit approval record is required."
        )
    if not isinstance(approval, ApprovalRecord):
        raise InvalidApprovalError("approval must be an ApprovalRecord.")

    _validate_approval_fields(approval)

    if approval.request_id != request.request_id:
        raise InvalidApprovalError(
            "Approval does not belong to this execution request."
        )
    if approval.decision != expected_decision:
        raise InvalidApprovalError(
            "Approval decision does not match the requested transition."
        )
    if actor_role not in HUMAN_APPROVER_ROLES:
        raise InvalidApprovalError(
            "Only human roles (admin or member) may record approval "
            "decisions."
        )
    if approval.approver_role != actor_role:
        raise InvalidApprovalError(
            "Approval role must match the authenticated actor role."
        )
    if approval.approver_id != actor_id:
        raise InvalidApprovalError(
            "Approval actor does not match the recorded approver."
        )
    if actor_id == request.agent_id or approval.approver_id == request.agent_id:
        raise InvalidApprovalError(
            "An agent cannot approve its own execution request."
        )
    if now >= approval.expires_at:
        raise InvalidApprovalError("Approval has expired.")


def transition_execution_request(
    request: ExecutionRequestRecord,
    target_state: str,
    *,
    actor_id: int,
    actor_role: str,
    now: int,
    approval: ApprovalRecord | None = None,
) -> ExecutionRequestRecord:
    """Return a new record for one permitted transition, or fail closed.

    Cancellation authority (which requester/assignee/role may cancel) remains
    an open instructor decision; this pure function validates actor identity
    shape and lifecycle legality only and grants no production authorization.
    """

    validate_execution_request(request)
    _validate_now(now)
    _validate_actor(actor_id, actor_role)

    if (
        not isinstance(target_state, str)
        or target_state not in EXECUTION_REQUEST_STATES
    ):
        raise InvalidExecutionTransitionError(
            "target_state must be a known execution request state."
        )

    if request.state in TERMINAL_EXECUTION_REQUEST_STATES:
        raise InvalidExecutionTransitionError(
            "Terminal execution requests cannot be reopened or transitioned."
        )

    if target_state not in ALLOWED_EXECUTION_REQUEST_TRANSITIONS[request.state]:
        raise InvalidExecutionTransitionError(
            f"Transition {request.state} -> {target_state} is not permitted."
        )

    if (
        target_state != EXECUTION_REQUEST_STATE_EXPIRED
        and request.expires_at is not None
        and now >= request.expires_at
    ):
        raise InvalidExecutionTransitionError(
            "Execution request has expired."
        )

    if target_state == EXECUTION_REQUEST_STATE_AWAITING_APPROVAL:
        if approval is not None:
            raise InvalidApprovalError(
                "No approval record is attached before a decision."
            )
        return replace(
            request,
            state=EXECUTION_REQUEST_STATE_AWAITING_APPROVAL,
            approval=None,
        )

    if target_state == EXECUTION_REQUEST_STATE_APPROVED:
        _validate_approval_decision(
            request,
            approval,
            actor_id=actor_id,
            actor_role=actor_role,
            now=now,
            expected_decision="approved",
        )
        return replace(
            request,
            state=EXECUTION_REQUEST_STATE_APPROVED,
            approval=approval,
        )

    if target_state == EXECUTION_REQUEST_STATE_REJECTED:
        _validate_approval_decision(
            request,
            approval,
            actor_id=actor_id,
            actor_role=actor_role,
            now=now,
            expected_decision="rejected",
        )
        return replace(
            request,
            state=EXECUTION_REQUEST_STATE_REJECTED,
            approval=approval,
        )

    if target_state == EXECUTION_REQUEST_STATE_CANCELLED:
        if approval is not None:
            raise InvalidApprovalError(
                "Cancellation does not accept an approval record."
            )
        return replace(
            request,
            state=EXECUTION_REQUEST_STATE_CANCELLED,
        )

    # Remaining permitted target: expired. It must actually be stale.
    if approval is not None:
        raise InvalidApprovalError(
            "Expiry does not accept an approval record."
        )

    if not _is_expired(request, now):
        raise InvalidExecutionTransitionError(
            "Execution request is not expired."
        )

    return replace(request, state=EXECUTION_REQUEST_STATE_EXPIRED)


def _is_expired(request: ExecutionRequestRecord, now: int) -> bool:
    if request.expires_at is not None and now >= request.expires_at:
        return True
    if (
        request.approval is not None
        and now >= request.approval.expires_at
    ):
        return True
    return False


def expire_execution_request(
    request: ExecutionRequestRecord,
    *,
    now: int,
) -> ExecutionRequestRecord:
    """Expire a non-terminal request only once its expiry condition is met."""

    validate_execution_request(request)
    _validate_now(now)

    if request.state in TERMINAL_EXECUTION_REQUEST_STATES:
        raise InvalidExecutionTransitionError(
            "Terminal execution requests cannot be reopened or transitioned."
        )

    if not _is_expired(request, now):
        raise InvalidExecutionTransitionError(
            "Execution request is not expired."
        )

    return replace(request, state=EXECUTION_REQUEST_STATE_EXPIRED)


def is_execution_approved(
    request: ExecutionRequestRecord | None,
    *,
    now: int,
) -> bool:
    """Return True only for an approved record with valid, unexpired approval.

    This is a pure model predicate and **never** means execution is enabled:
    approval cannot bypass ``AGENT_RUNNER_ENABLED`` or the C1a
    ``AgentRunner.request_execution`` refusal boundary. Malformed inputs fail
    closed (return False).
    """

    if not isinstance(request, ExecutionRequestRecord):
        return False
    if type(now) is not int or now < 0:
        return False

    try:
        _validate_request_record_fields(request)
    except (TypeError, ValueError):
        return False

    if request.state != EXECUTION_REQUEST_STATE_APPROVED:
        return False

    approval = request.approval
    if not isinstance(approval, ApprovalRecord):
        return False

    try:
        _validate_approval_fields(approval)
    except (TypeError, ValueError):
        return False

    if approval.request_id != request.request_id:
        return False
    if approval.decision != "approved":
        return False
    if approval.approver_role not in HUMAN_APPROVER_ROLES:
        return False
    if approval.approver_id == request.agent_id:
        return False
    if now >= approval.expires_at:
        return False
    if request.expires_at is not None and now >= request.expires_at:
        return False

    return True


def parse_agent_runner_config(value: str | None) -> AgentRunnerConfig:
    """Validate one raw ``AGENT_RUNNER_ENABLED`` value.

    Unset and blank values keep the runner disabled. Invalid values raise
    ``AgentRunnerConfigurationError`` (fail closed) without echoing the raw
    value.
    """

    if value is None:
        return AgentRunnerConfig()

    if not isinstance(value, str):
        raise AgentRunnerConfigurationError(
            "Invalid AGENT_RUNNER_ENABLED value. Expected true/false "
            "(also 1/0, yes/no, on/off), or leave it unset to keep the "
            "Agent Runner disabled."
        )

    normalized = value.strip().casefold()

    if not normalized:
        return AgentRunnerConfig()

    if normalized in _TRUTHY_VALUES:
        return AgentRunnerConfig(enabled=True)

    if normalized in _FALSY_VALUES:
        return AgentRunnerConfig(enabled=False)

    raise AgentRunnerConfigurationError(
        "Invalid AGENT_RUNNER_ENABLED value. Expected true/false "
        "(also 1/0, yes/no, on/off), or leave it unset to keep the "
        "Agent Runner disabled."
    )


def load_agent_runner_config(
    environ: Mapping[str, str] | None = None,
) -> AgentRunnerConfig:
    """Resolve the runner configuration lazily from the environment."""

    source = os.environ if environ is None else environ
    return parse_agent_runner_config(source.get(AGENT_RUNNER_ENABLED_ENV))


class AgentRunner:
    """Guard boundary only; construction never starts a process or worker."""

    def __init__(self, config: AgentRunnerConfig | None = None) -> None:
        self._config = (
            load_agent_runner_config() if config is None else config
        )

    @property
    def config(self) -> AgentRunnerConfig:
        return self._config

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    @property
    def running(self) -> bool:
        # C1a never spawns or owns a running process/worker.
        return False

    def request_execution(
        self,
        request: ExecutionRequest | ExecutionRequestRecord | None = None,
    ) -> None:
        """Refuse execution before any side effect in this phase.

        Disabled configuration is refused before the request payload is used
        beyond safe integer IDs for audit metadata. A truthy opt-in flag is
        also refused because C1a/C1b contains no executor; both paths fail
        closed. Passing an approved ``ExecutionRequestRecord`` changes
        nothing: approval never bypasses this refusal boundary.
        """

        if not self._config.enabled:
            self._audit_denial("runner_disabled", request)
            raise AgentRunnerDisabledError("Agent Runner is disabled.")

        self._audit_denial("runner_unavailable", request)
        raise AgentRunnerUnavailableError(
            "Agent Runner execution is not available in C1a."
        )

    @staticmethod
    def _audit_denial(
        reason: str,
        request: ExecutionRequest | ExecutionRequestRecord | None,
    ) -> None:
        metadata: dict[str, int] = {}

        if request is not None:
            card_id = getattr(request, "card_id", None)
            agent_id = getattr(request, "agent_id", None)

            if type(card_id) is int:
                metadata["card_id"] = card_id
            if type(agent_id) is int:
                metadata["agent_id"] = agent_id

        log_security_event(
            "agent_runner.execution.denied",
            outcome="failure",
            level=logging.WARNING,
            reason=reason,
            **metadata,
        )
