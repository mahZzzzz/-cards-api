"""Pure, non-executable Agent execution lifecycle contract (C4b).

Implements the deterministic lifecycle, authorization, isolation-preparation,
Git-delivery-planning, cancellation, recovery, and cleanup policy described in
``docs/adr/0008-agent-execution-lifecycle-contract.md``.

This module performs no I/O and starts no process, worker loop, scheduler,
container, Docker/Git command, subprocess, network call, or credential
provisioning. Execution states are lifecycle-policy states only; they are not
card statuses and are not persisted schema states. ``app.agent_runner`` remains
disabled by default and continues to refuse every execution request.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, replace

from app.agent_runs import isolation, trust


RUN_LIFECYCLE_STATE_CLAIMED = "claimed"
RUN_LIFECYCLE_STATE_PREPARING = "preparing"
RUN_LIFECYCLE_STATE_PREPARED = "prepared"
RUN_LIFECYCLE_STATE_RUNNING = "running"
RUN_LIFECYCLE_STATE_TESTING = "testing"
RUN_LIFECYCLE_STATE_DELIVERY_PENDING = "delivery_pending"
RUN_LIFECYCLE_STATE_DELIVERED = "delivered"
RUN_LIFECYCLE_STATE_FAILED = "failed"
RUN_LIFECYCLE_STATE_CANCELLED = "cancelled"
RUN_LIFECYCLE_STATE_TIMED_OUT = "timed_out"

RUN_LIFECYCLE_STATES = frozenset(
    {
        RUN_LIFECYCLE_STATE_CLAIMED,
        RUN_LIFECYCLE_STATE_PREPARING,
        RUN_LIFECYCLE_STATE_PREPARED,
        RUN_LIFECYCLE_STATE_RUNNING,
        RUN_LIFECYCLE_STATE_TESTING,
        RUN_LIFECYCLE_STATE_DELIVERY_PENDING,
        RUN_LIFECYCLE_STATE_DELIVERED,
        RUN_LIFECYCLE_STATE_FAILED,
        RUN_LIFECYCLE_STATE_CANCELLED,
        RUN_LIFECYCLE_STATE_TIMED_OUT,
    }
)

TERMINAL_RUN_LIFECYCLE_STATES = frozenset(
    {
        RUN_LIFECYCLE_STATE_DELIVERED,
        RUN_LIFECYCLE_STATE_FAILED,
        RUN_LIFECYCLE_STATE_CANCELLED,
        RUN_LIFECYCLE_STATE_TIMED_OUT,
    }
)

NON_TERMINAL_RUN_LIFECYCLE_STATES = frozenset(
    RUN_LIFECYCLE_STATES - TERMINAL_RUN_LIFECYCLE_STATES
)

ALLOWED_RUN_LIFECYCLE_TRANSITIONS = {
    RUN_LIFECYCLE_STATE_CLAIMED: frozenset(
        {
            RUN_LIFECYCLE_STATE_PREPARING,
            RUN_LIFECYCLE_STATE_FAILED,
            RUN_LIFECYCLE_STATE_CANCELLED,
            RUN_LIFECYCLE_STATE_TIMED_OUT,
        }
    ),
    RUN_LIFECYCLE_STATE_PREPARING: frozenset(
        {
            RUN_LIFECYCLE_STATE_PREPARED,
            RUN_LIFECYCLE_STATE_FAILED,
            RUN_LIFECYCLE_STATE_CANCELLED,
            RUN_LIFECYCLE_STATE_TIMED_OUT,
        }
    ),
    RUN_LIFECYCLE_STATE_PREPARED: frozenset(
        {
            RUN_LIFECYCLE_STATE_RUNNING,
            RUN_LIFECYCLE_STATE_FAILED,
            RUN_LIFECYCLE_STATE_CANCELLED,
            RUN_LIFECYCLE_STATE_TIMED_OUT,
        }
    ),
    RUN_LIFECYCLE_STATE_RUNNING: frozenset(
        {
            RUN_LIFECYCLE_STATE_TESTING,
            RUN_LIFECYCLE_STATE_FAILED,
            RUN_LIFECYCLE_STATE_CANCELLED,
            RUN_LIFECYCLE_STATE_TIMED_OUT,
        }
    ),
    RUN_LIFECYCLE_STATE_TESTING: frozenset(
        {
            RUN_LIFECYCLE_STATE_DELIVERY_PENDING,
            RUN_LIFECYCLE_STATE_FAILED,
            RUN_LIFECYCLE_STATE_CANCELLED,
            RUN_LIFECYCLE_STATE_TIMED_OUT,
        }
    ),
    RUN_LIFECYCLE_STATE_DELIVERY_PENDING: frozenset(
        {
            RUN_LIFECYCLE_STATE_DELIVERED,
            RUN_LIFECYCLE_STATE_FAILED,
            RUN_LIFECYCLE_STATE_CANCELLED,
            RUN_LIFECYCLE_STATE_TIMED_OUT,
        }
    ),
    RUN_LIFECYCLE_STATE_DELIVERED: frozenset(),
    RUN_LIFECYCLE_STATE_FAILED: frozenset(),
    RUN_LIFECYCLE_STATE_CANCELLED: frozenset(),
    RUN_LIFECYCLE_STATE_TIMED_OUT: frozenset(),
}

HUMAN_VALIDATOR_ROLES = frozenset({"admin", "member"})

REQUIRED_GIT_DELIVERY_SCOPES = frozenset(
    {"git.push_branch", "git.open_pull_request"}
)

GIT_DELIVERY_OPERATIONS = (
    "commit_branch",
    "push_branch",
    "create_pull_request",
)

_DELIVERY_OUTCOMES = {
    "succeeded": (RUN_LIFECYCLE_STATE_DELIVERED, "delivery_complete", False),
    "no_changes": (RUN_LIFECYCLE_STATE_FAILED, "no_changes", False),
    "tests_failed": (RUN_LIFECYCLE_STATE_FAILED, "tests_failed", False),
    "partial_changes": (RUN_LIFECYCLE_STATE_FAILED, "partial_changes", False),
    "branch_exists": (RUN_LIFECYCLE_STATE_FAILED, "branch_exists", False),
    "pull_request_conflict": (
        RUN_LIFECYCLE_STATE_FAILED,
        "pull_request_conflict",
        True,
    ),
    "push_failed": (RUN_LIFECYCLE_STATE_FAILED, "push_failed", False),
    "pull_request_failed": (
        RUN_LIFECYCLE_STATE_FAILED,
        "pull_request_failed",
        False,
    ),
    "delivery_outcome_ambiguous": (
        RUN_LIFECYCLE_STATE_FAILED,
        "delivery_outcome_ambiguous",
        True,
    ),
    "pull_request_exists_same_run": (
        RUN_LIFECYCLE_STATE_DELIVERED,
        "existing_pr_reused",
        False,
    ),
}

_OPERATION_SCOPES = {
    "prepare_isolation": "run.prepare",
    "run_agent": "run.execute",
    "run_tests": "run.execute",
    "commit_branch": "run.execute",
    "push_branch": "run.execute",
    "create_pull_request": "run.execute",
    "cleanup": "run.cleanup",
}

_MAX_TRANSITION_ID_LENGTH = 128
_MAX_REASON_LENGTH = 128
_BASE_COMMIT_RE = re.compile(r"[0-9a-fA-F]{40}")


class RunLifecycleError(Exception):
    """Base class for sanitized lifecycle-policy failures."""

    def __init__(self, reason: str, message: str | None = None) -> None:
        super().__init__(message or reason)
        self.reason = reason


class RunLifecycleValidationError(RunLifecycleError):
    """Malformed lifecycle input or unknown state/value."""


class RunLifecycleAuthorizationError(RunLifecycleError):
    """Missing, forged, expired, revoked, or insufficient authority."""


class RunLifecyclePolicyError(RunLifecycleError):
    """A lifecycle safety or isolation policy rejected the operation."""


class RunLifecycleTransitionError(RunLifecycleError):
    """A lifecycle state transition is illegal or terminal."""


class RunLifecycleDisabledError(RunLifecycleError):
    """The execution adapter is unavailable and refuses every operation."""


def _is_positive_int(value) -> bool:
    return type(value) is int and value > 0


def _is_non_negative_int(value) -> bool:
    return type(value) is int and value >= 0


def _is_bounded_printable(value, *, max_length: int) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= max_length
        and bool(value.strip())
        and value == value.strip()
        and all(character.isprintable() for character in value)
    )


def _validate_identifier(value, *, field_name: str) -> None:
    if not _is_bounded_printable(
        value,
        max_length=_MAX_TRANSITION_ID_LENGTH,
    ):
        raise RunLifecycleValidationError(
            "invalid_request",
            f"{field_name} must be a bounded printable value.",
        )


def _validate_now(now) -> None:
    if not _is_non_negative_int(now):
        raise RunLifecycleValidationError(
            "invalid_request",
            "now must be a non-negative integer timestamp.",
        )


def _validate_transition_id(transition_id) -> None:
    if transition_id is None:
        return
    _validate_identifier(transition_id, field_name="transition_id")


def _validate_reason(reason) -> None:
    if reason is None:
        return
    if not _is_bounded_printable(reason, max_length=_MAX_REASON_LENGTH):
        raise RunLifecycleValidationError(
            "invalid_request",
            "reason must be a bounded printable value.",
        )


def _require_record(record) -> None:
    if type(record) is not RunLifecycleRecord:
        raise RunLifecycleValidationError(
            "invalid_request",
            "A RunLifecycleRecord is required.",
        )


def _field(obj, name: str, default=None):
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


@dataclass(frozen=True)
class RunLifecycleRecord:
    """Immutable pure lifecycle record for one claimed run."""

    run_id: int
    card_id: int
    agent_id: int
    worker_id: str
    fencing_token: int
    state: str
    transition_seq: int
    last_transition_id: str | None = None
    last_reason: str | None = None

    def __post_init__(self) -> None:
        if not (
            _is_positive_int(self.run_id)
            and _is_positive_int(self.card_id)
            and _is_positive_int(self.agent_id)
            and _is_positive_int(self.fencing_token)
        ):
            raise RunLifecycleValidationError(
                "invalid_request",
                "Lifecycle record identifiers must be positive integers.",
            )
        if not _is_bounded_printable(
            self.worker_id,
            max_length=128,
        ):
            raise RunLifecycleValidationError(
                "invalid_request",
                "worker_id must be a bounded printable string.",
            )
        if self.state not in RUN_LIFECYCLE_STATES:
            raise RunLifecycleValidationError(
                "invalid_request",
                "state must be a known lifecycle state.",
            )
        if not _is_non_negative_int(self.transition_seq):
            raise RunLifecycleValidationError(
                "invalid_request",
                "transition_seq must be a non-negative integer.",
            )
        if self.last_transition_id is not None:
            _validate_identifier(
                self.last_transition_id,
                field_name="last_transition_id",
            )
        if self.last_reason is not None:
            _validate_reason(self.last_reason)


@dataclass(frozen=True)
class TaskInput:
    """Untrusted card-derived task data; never executable instructions."""

    card_title: str
    card_description: str
    acceptance_criteria: tuple[str, ...]
    untrusted_data: bool = True

    def __post_init__(self) -> None:
        if type(self.card_title) is not str or type(self.card_description) is not str:
            raise RunLifecycleValidationError(
                "invalid_request",
                "Task input text fields must be strings.",
            )
        if type(self.acceptance_criteria) is not tuple or not all(
            isinstance(item, str) for item in self.acceptance_criteria
        ):
            raise RunLifecycleValidationError(
                "invalid_request",
                "acceptance_criteria must be a tuple of strings.",
            )
        if self.untrusted_data is not True:
            raise RunLifecycleValidationError(
                "invalid_request",
                "Task input must remain marked as untrusted data.",
            )


@dataclass(frozen=True)
class HumanPrincipal:
    """Authenticated human actor supplied by the trusted composition boundary."""

    actor_id: int
    role: str


@dataclass(frozen=True)
class ReviewerPrincipal:
    """Independent reviewer identity, distinct from agent and worker."""

    reviewer_id: str


@dataclass(frozen=True)
class RunPreparationPlan:
    """Validated preparation plan with the lifecycle advanced to preparing."""

    record: RunLifecycleRecord
    isolation_spec: isolation.RunIsolationSpec
    cleanup_contract: isolation.CleanupContract


@dataclass(frozen=True)
class GitDeliveryPlan:
    """Pure plan for allow-listed host-side Git delivery operations."""

    run_id: int
    card_id: int
    agent_id: int
    worker_id: str
    branch_name: str
    base_commit: str
    operations: tuple[str, ...]
    credential_ref: str
    requires_independent_review: bool
    requires_human_validation: bool
    auto_merge: bool
    card_completion_allowed: bool
    existing_pr_reused: bool


@dataclass(frozen=True)
class DeliveryDecision:
    """Fail-closed classification of one Git delivery response."""

    next_state: str
    reason: str
    replay_allowed: bool
    requires_reconciliation: bool
    merge_allowed: bool
    card_completion_allowed: bool


@dataclass(frozen=True)
class RunCleanupPlan:
    """Ordered cleanup plan with credential refs and sanitized audit metadata."""

    run_id: int
    steps: tuple[str, ...]
    credential_refs: tuple[str, ...]
    audit_metadata: dict[str, object]


# ---------------------------------------------------------------------------
# Trusted Worker verification and claim/card boundary revalidation
# ---------------------------------------------------------------------------


def _verify_worker_credential(
    *,
    authority,
    credential,
    required_scope: str,
    now: int,
) -> trust.WorkerPrincipal:
    if type(authority) is not trust.WorkerIdentityAuthority:
        raise RunLifecycleAuthorizationError(
            "invalid_request",
            "A trusted Worker identity authority is required.",
        )
    if required_scope not in trust.WORKER_SCOPES:
        raise RunLifecycleValidationError(
            "invalid_request",
            "required_scope must be a known Worker scope.",
        )
    try:
        principal = authority.verify_credential(
            credential=credential,
            required_scope=required_scope,
            now=now,
        )
    except trust.WorkerTrustError as error:
        raise RunLifecycleAuthorizationError(
            error.reason,
            "Worker credential verification failed.",
        ) from None
    if type(principal) is not trust.WorkerPrincipal:
        raise RunLifecycleAuthorizationError(
            "invalid_credential",
            "Worker credential verification failed.",
        )
    if required_scope not in principal.scopes:
        raise RunLifecycleAuthorizationError(
            "insufficient_scope",
            "Worker credential does not grant the required scope.",
        )
    return principal


def _require_worker_matches_record(
    record: RunLifecycleRecord,
    principal: trust.WorkerPrincipal,
) -> None:
    if principal.worker_id != record.worker_id:
        raise RunLifecycleAuthorizationError(
            "invalid_credential",
            "Worker credential does not match the lifecycle record.",
        )


def _validate_run_identity(record: RunLifecycleRecord, run) -> None:
    if run is None:
        raise RunLifecycleValidationError(
            "invalid_request",
            "A run claim record is required.",
        )
    identity = (
        getattr(run, "run_id", None),
        getattr(run, "card_id", None),
        getattr(run, "agent_id", None),
    )
    if identity != (record.run_id, record.card_id, record.agent_id):
        raise RunLifecycleValidationError(
            "invalid_request",
            "Run identity does not match the lifecycle record.",
        )


def _check_fencing(
    record: RunLifecycleRecord,
    *,
    run,
    now: int,
) -> None:
    try:
        isolation.check_run_fencing(
            run,
            expected_fencing_token=record.fencing_token,
            now=now,
        )
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None


def _validate_card_and_agent(
    record: RunLifecycleRecord,
    *,
    run,
    card,
    agent_user,
) -> None:
    if card is None:
        raise RunLifecyclePolicyError(
            "card_not_found",
            "The referenced card does not exist.",
        )
    if _field(card, "id") != record.card_id:
        raise RunLifecyclePolicyError(
            "card_not_found",
            "The card identity does not match the run.",
        )
    if _field(card, "status") != "ready":
        raise RunLifecyclePolicyError(
            "card_not_ready",
            "The card is not in the Ready status.",
        )
    assignee_id = _field(card, "assignee_id")
    if assignee_id is None:
        raise RunLifecyclePolicyError(
            "card_assignment_missing",
            "The card has no identity-linked assignee.",
        )
    if assignee_id != run.agent_id or assignee_id != record.agent_id:
        raise RunLifecyclePolicyError(
            "card_assignment_mismatch",
            "The card is assigned to a different agent.",
        )
    if agent_user is None:
        raise RunLifecyclePolicyError(
            "agent_identity_invalid",
            "The assigned agent identity is invalid.",
        )
    if _field(agent_user, "id") != record.agent_id:
        raise RunLifecyclePolicyError(
            "agent_identity_invalid",
            "The assigned agent identity does not match the run.",
        )
    if _field(agent_user, "role") != "agent":
        raise RunLifecyclePolicyError(
            "agent_identity_invalid",
            "The assignee must be an existing agent-role account.",
        )


def _validate_claim_context(
    record: RunLifecycleRecord,
    *,
    run,
    card,
    agent_user,
    now: int,
) -> None:
    _validate_now(now)
    _validate_run_identity(record, run)
    _check_fencing(record, run=run, now=now)
    _validate_card_and_agent(
        record,
        run=run,
        card=card,
        agent_user=agent_user,
    )


def _advance(
    record: RunLifecycleRecord,
    target_state: str,
    *,
    transition_id: str | None,
    reason: str | None,
) -> RunLifecycleRecord:
    if target_state not in ALLOWED_RUN_LIFECYCLE_TRANSITIONS[record.state]:
        raise RunLifecycleTransitionError(
            "invalid_transition",
            "The requested lifecycle transition is not permitted.",
        )
    return replace(
        record,
        state=target_state,
        transition_seq=record.transition_seq + 1,
        last_transition_id=transition_id,
        last_reason=reason,
    )


def _validate_run_branch(
    branch_name,
    record: RunLifecycleRecord,
) -> str:
    try:
        validated = isolation.validate_branch_name(branch_name)
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None
    expected = f"agent/run-{record.run_id}/card-{record.card_id}"
    if validated != expected:
        raise RunLifecyclePolicyError(
            "invalid_branch_name",
            "Branch name must match the exact run/card branch.",
        )
    return validated


# ---------------------------------------------------------------------------
# Lifecycle creation, preparation, transitions, and operation authorization
# ---------------------------------------------------------------------------


def create_run_lifecycle(
    *,
    run,
    authority,
    credential,
    now: int,
) -> RunLifecycleRecord:
    """Verify Worker preparation authority and start a lifecycle at claimed."""

    _validate_now(now)
    principal = _verify_worker_credential(
        authority=authority,
        credential=credential,
        required_scope="run.prepare",
        now=now,
    )
    if run is None:
        raise RunLifecycleValidationError(
            "invalid_request",
            "A run claim record is required.",
        )
    try:
        isolation.check_run_fencing(
            run,
            expected_fencing_token=getattr(run, "fencing_token", None),
            now=now,
        )
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None
    return RunLifecycleRecord(
        run_id=getattr(run, "run_id", None),
        card_id=getattr(run, "card_id", None),
        agent_id=getattr(run, "agent_id", None),
        worker_id=principal.worker_id,
        fencing_token=getattr(run, "fencing_token", None),
        state=RUN_LIFECYCLE_STATE_CLAIMED,
        transition_seq=0,
        last_transition_id=None,
        last_reason=None,
    )


def plan_run_preparation(
    record: RunLifecycleRecord,
    *,
    run,
    card,
    agent_user,
    authority,
    credential,
    now: int,
    workspace_root,
    branch_name,
    base_commit,
    container,
    limits,
    network_policy,
    credential_bindings,
    app_root,
    protected_paths=(),
) -> RunPreparationPlan:
    """Validate C3 isolation policy and advance claimed -> preparing."""

    _require_record(record)
    _validate_now(now)
    principal = _verify_worker_credential(
        authority=authority,
        credential=credential,
        required_scope="run.prepare",
        now=now,
    )
    _require_worker_matches_record(record, principal)
    _validate_claim_context(
        record,
        run=run,
        card=card,
        agent_user=agent_user,
        now=now,
    )
    if record.state in TERMINAL_RUN_LIFECYCLE_STATES:
        raise RunLifecycleTransitionError(
            "terminal_state",
            "Terminal lifecycle records cannot be transitioned.",
        )
    if record.state != RUN_LIFECYCLE_STATE_CLAIMED:
        raise RunLifecycleTransitionError(
            "invalid_transition",
            "Preparation planning requires a claimed lifecycle record.",
        )
    _validate_run_branch(branch_name, record)
    try:
        spec = isolation.build_run_isolation_spec(
            run=run,
            worker=principal,
            expected_fencing_token=record.fencing_token,
            now=now,
            workspace_root=workspace_root,
            branch_name=branch_name,
            base_commit=base_commit,
            container=container,
            limits=limits,
            network_policy=network_policy,
            credential_bindings=credential_bindings,
            app_root=app_root,
            protected_paths=protected_paths,
        )
        cleanup_contract = isolation.build_cleanup_contract(spec)
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None
    if (
        spec.run_id != record.run_id
        or spec.card_id != record.card_id
        or spec.agent_id != record.agent_id
        or spec.worker_id != record.worker_id
        or spec.fencing_token != record.fencing_token
    ):
        raise RunLifecyclePolicyError(
            "invalid_request",
            "Prepared isolation spec does not match the lifecycle record.",
        )
    advanced = _advance(
        record,
        RUN_LIFECYCLE_STATE_PREPARING,
        transition_id=None,
        reason=None,
    )
    return RunPreparationPlan(
        record=advanced,
        isolation_spec=spec,
        cleanup_contract=cleanup_contract,
    )


def _transition_required_scope(source: str, target: str) -> str:
    if target in (
        RUN_LIFECYCLE_STATE_PREPARING,
        RUN_LIFECYCLE_STATE_PREPARED,
    ):
        return "run.prepare"
    if target in (
        RUN_LIFECYCLE_STATE_RUNNING,
        RUN_LIFECYCLE_STATE_TESTING,
        RUN_LIFECYCLE_STATE_DELIVERY_PENDING,
        RUN_LIFECYCLE_STATE_DELIVERED,
    ):
        return "run.execute"
    if source in (
        RUN_LIFECYCLE_STATE_CLAIMED,
        RUN_LIFECYCLE_STATE_PREPARING,
        RUN_LIFECYCLE_STATE_PREPARED,
    ):
        return "run.prepare"
    return "run.execute"


def transition_run_lifecycle(
    record: RunLifecycleRecord,
    target_state: str,
    *,
    run,
    card,
    agent_user,
    authority,
    credential,
    now: int,
    transition_id: str | None = None,
    reason: str | None = None,
) -> RunLifecycleRecord:
    """Worker-authorized deterministic transition with full boundary checks."""

    _require_record(record)
    _validate_now(now)
    if not isinstance(target_state, str) or target_state not in RUN_LIFECYCLE_STATES:
        raise RunLifecycleValidationError(
            "invalid_request",
            "target_state must be a known lifecycle state.",
        )
    _validate_transition_id(transition_id)
    _validate_reason(reason)
    principal = _verify_worker_credential(
        authority=authority,
        credential=credential,
        required_scope=_transition_required_scope(record.state, target_state),
        now=now,
    )
    _require_worker_matches_record(record, principal)
    _validate_claim_context(
        record,
        run=run,
        card=card,
        agent_user=agent_user,
        now=now,
    )
    if (
        target_state != RUN_LIFECYCLE_STATE_CANCELLED
        and transition_id is not None
        and record.last_transition_id == transition_id
    ):
        if record.state == target_state:
            return record
        raise RunLifecycleTransitionError(
            "invalid_transition",
            "transition_id is already bound to a different target.",
        )
    if record.state in TERMINAL_RUN_LIFECYCLE_STATES:
        raise RunLifecycleTransitionError(
            "terminal_state",
            "Terminal lifecycle records cannot be reopened.",
        )
    if target_state == RUN_LIFECYCLE_STATE_CANCELLED:
        raise RunLifecycleAuthorizationError(
            "cancellation_authority_required",
            "Only human cancellation authority may cancel a run.",
        )
    if (
        record.state == RUN_LIFECYCLE_STATE_CLAIMED
        and target_state == RUN_LIFECYCLE_STATE_PREPARING
    ):
        raise RunLifecyclePolicyError(
            "preparation_plan_required",
            "Preparation requires a validated RunPreparationPlan.",
        )
    return _advance(
        record,
        target_state,
        transition_id=transition_id,
        reason=reason,
    )


def authorize_run_lifecycle_operation(
    record: RunLifecycleRecord,
    *,
    operation: str,
    run,
    card,
    agent_user,
    authority,
    credential,
    now: int,
) -> str:
    """Authorize one allow-listed operation with scope, fence, and card checks."""

    _require_record(record)
    _validate_now(now)
    if not isinstance(operation, str) or not operation:
        raise RunLifecyclePolicyError(
            "operation_not_allowed",
            "An explicit operation name is required.",
        )
    if operation in isolation.FORBIDDEN_OPERATIONS:
        raise RunLifecyclePolicyError(
            "operation_forbidden",
            "This operation is forbidden by lifecycle policy.",
        )
    if operation not in isolation.ALLOWED_OPERATIONS:
        raise RunLifecyclePolicyError(
            "operation_not_allowed",
            "This operation is not in the allowed operation set.",
        )
    required_scope = _OPERATION_SCOPES.get(operation)
    if required_scope is None:
        raise RunLifecyclePolicyError(
            "operation_not_allowed",
            "This operation has no approved lifecycle scope.",
        )
    principal = _verify_worker_credential(
        authority=authority,
        credential=credential,
        required_scope=required_scope,
        now=now,
    )
    _require_worker_matches_record(record, principal)
    try:
        isolation.authorize_run_operation(
            operation=operation,
            run=run,
            expected_fencing_token=record.fencing_token,
            now=now,
        )
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None
    _validate_claim_context(
        record,
        run=run,
        card=card,
        agent_user=agent_user,
        now=now,
    )
    return operation


# ---------------------------------------------------------------------------
# Principal separation, untrusted input, and generated path containment
# ---------------------------------------------------------------------------


def authorize_independent_review(
    *,
    reviewer,
    coding_agent_ref,
    coding_worker_id,
) -> ReviewerPrincipal:
    """Reject forged reviewers and self-review by the coding agent/worker."""

    if type(reviewer) is not ReviewerPrincipal or not _is_bounded_printable(
        getattr(reviewer, "reviewer_id", None),
        max_length=128,
    ):
        raise RunLifecycleAuthorizationError(
            "reviewer_required",
            "An independent ReviewerPrincipal is required.",
        )
    if reviewer.reviewer_id in (coding_agent_ref, coding_worker_id):
        raise RunLifecycleAuthorizationError(
            "self_review_forbidden",
            "The reviewer must be distinct from the coding agent and worker.",
        )
    return reviewer


def authorize_human_validation(
    *,
    actor,
    coding_agent_id,
    worker_id,
) -> HumanPrincipal:
    """Require an authenticated human distinct from agent and worker."""

    if (
        type(actor) is not HumanPrincipal
        or actor.role not in HUMAN_VALIDATOR_ROLES
        or not _is_positive_int(getattr(actor, "actor_id", None))
    ):
        raise RunLifecycleAuthorizationError(
            "human_validator_required",
            "Human validation requires an admin or member principal.",
        )
    if actor.actor_id == coding_agent_id or actor.actor_id == worker_id:
        raise RunLifecycleAuthorizationError(
            "self_validation_forbidden",
            "The validator must be distinct from the coding agent and worker.",
        )
    return actor


def create_task_input(card) -> TaskInput:
    """Convert card text into bounded untrusted data with no command fields."""

    if card is None:
        raise RunLifecycleValidationError(
            "invalid_request",
            "A card is required.",
        )
    title = _field(card, "title")
    description = _field(card, "description")
    criteria = _field(card, "acceptance_criteria", ())
    if criteria is None:
        criteria = ()
    if isinstance(criteria, str) or not isinstance(criteria, (list, tuple)):
        raise RunLifecycleValidationError(
            "invalid_request",
            "acceptance_criteria must be a sequence of strings.",
        )
    if not all(isinstance(item, str) for item in criteria):
        raise RunLifecycleValidationError(
            "invalid_request",
            "acceptance_criteria must contain strings only.",
        )
    if not isinstance(title, str) or not isinstance(description, str):
        raise RunLifecycleValidationError(
            "invalid_request",
            "Card title and description must be strings.",
        )
    return TaskInput(
        card_title=title,
        card_description=description,
        acceptance_criteria=tuple(criteria),
        untrusted_data=True,
    )


def validate_generated_file_paths(
    *,
    workspace_root,
    relative_paths,
    protected_paths=(),
) -> tuple:
    """Resolve generated relative paths inside the workspace, fail closed."""

    if isinstance(relative_paths, (str, bytes)):
        raise RunLifecycleValidationError(
            "invalid_request",
            "relative_paths must be a sequence of relative paths.",
        )
    try:
        paths = tuple(relative_paths)
    except TypeError:
        raise RunLifecycleValidationError(
            "invalid_request",
            "relative_paths must be a sequence of relative paths.",
        ) from None
    resolved = []
    for relative_path in paths:
        if not isinstance(relative_path, str):
            raise RunLifecyclePolicyError(
                "workspace_escape",
                "Generated paths must be strings.",
            )
        try:
            candidate = isolation.resolve_workspace_path(
                workspace_root,
                relative_path,
            )
            if protected_paths:
                candidate = isolation.validate_resolved_path(
                    workspace_root,
                    candidate,
                    protected_paths=protected_paths,
                )
        except isolation.IsolationPolicyError as error:
            raise RunLifecyclePolicyError(error.reason) from None
        resolved.append(candidate)
    return tuple(resolved)


# ---------------------------------------------------------------------------
# Human cancellation and explicit crash recovery
# ---------------------------------------------------------------------------


def cancel_run_lifecycle(
    record: RunLifecycleRecord,
    *,
    actor,
    now: int,
    transition_id: str | None = None,
    reason: str = "manual_cancellation",
    delivery_effect_started: bool = False,
) -> RunLifecycleRecord:
    """Cancel a non-terminal run only with explicit human authority."""

    _require_record(record)
    _validate_now(now)
    _validate_transition_id(transition_id)
    _validate_reason(reason)
    if (
        type(actor) is not HumanPrincipal
        or actor.role not in HUMAN_VALIDATOR_ROLES
        or not _is_positive_int(getattr(actor, "actor_id", None))
    ):
        raise RunLifecycleAuthorizationError(
            "cancellation_authority_required",
            "Manual cancellation requires an admin or member principal.",
        )
    if type(delivery_effect_started) is not bool:
        raise RunLifecycleValidationError(
            "invalid_request",
            "delivery_effect_started must be boolean.",
        )
    if transition_id is not None and record.last_transition_id == transition_id:
        if record.state == RUN_LIFECYCLE_STATE_CANCELLED:
            return record
        raise RunLifecycleTransitionError(
            "invalid_transition",
            "transition_id is already bound to a different target.",
        )
    if record.state in TERMINAL_RUN_LIFECYCLE_STATES:
        raise RunLifecycleTransitionError(
            "terminal_state",
            "Terminal lifecycle records cannot be cancelled again.",
        )
    if delivery_effect_started:
        raise RunLifecyclePolicyError(
            "delivery_outcome_ambiguous",
            "A dispatched delivery effect requires reconciliation, not cancel.",
        )
    return _advance(
        record,
        RUN_LIFECYCLE_STATE_CANCELLED,
        transition_id=transition_id,
        reason=reason,
    )


def recover_interrupted_run(
    record: RunLifecycleRecord,
    *,
    run,
    authority,
    credential,
    now: int,
    target_state: str = RUN_LIFECYCLE_STATE_FAILED,
    reason: str = "worker_interrupted",
    delivery_effect_started: bool = False,
    transition_id: str | None = None,
) -> RunLifecycleRecord:
    """Explicitly close a crashed run after lease expiry; never replays."""

    _require_record(record)
    _validate_now(now)
    _validate_transition_id(transition_id)
    _validate_reason(reason)
    if target_state not in (
        RUN_LIFECYCLE_STATE_FAILED,
        RUN_LIFECYCLE_STATE_TIMED_OUT,
    ):
        raise RunLifecycleValidationError(
            "invalid_request",
            "Recovery target must be failed or timed_out.",
        )
    if type(delivery_effect_started) is not bool:
        raise RunLifecycleValidationError(
            "invalid_request",
            "delivery_effect_started must be boolean.",
        )
    principal = _verify_worker_credential(
        authority=authority,
        credential=credential,
        required_scope="run.cleanup",
        now=now,
    )
    _require_worker_matches_record(record, principal)
    _validate_run_identity(record, run)
    if getattr(run, "claim_state", None) != "claimed":
        raise RunLifecyclePolicyError(
            "claim_not_active",
            "The run claim is not active.",
        )
    run_token = getattr(run, "fencing_token", None)
    if type(run_token) is not int or run_token != record.fencing_token:
        raise RunLifecyclePolicyError(
            "stale_fencing_token",
            "The supplied fencing token is stale.",
        )
    lease_expires_at = getattr(run, "lease_expires_at", None)
    if type(lease_expires_at) is not int or lease_expires_at <= 0:
        raise RunLifecyclePolicyError(
            "invalid_fencing_context",
            "Run lease context is malformed.",
        )
    if now < lease_expires_at:
        raise RunLifecyclePolicyError(
            "lease_active",
            "The run lease is still active; no takeover or recovery is allowed.",
        )
    effective_reason = (
        "delivery_outcome_ambiguous"
        if delivery_effect_started
        else reason
    )
    if transition_id is not None and record.last_transition_id == transition_id:
        if record.state == target_state:
            return record
        raise RunLifecycleTransitionError(
            "invalid_transition",
            "transition_id is already bound to a different target.",
        )
    if record.state in TERMINAL_RUN_LIFECYCLE_STATES:
        raise RunLifecycleTransitionError(
            "terminal_state",
            "Terminal lifecycle records cannot be recovered again.",
        )
    if target_state not in ALLOWED_RUN_LIFECYCLE_TRANSITIONS[record.state]:
        raise RunLifecycleTransitionError(
            "invalid_transition",
            "Recovery target is not permitted from this state.",
        )
    return _advance(
        record,
        target_state,
        transition_id=transition_id,
        reason=effective_reason,
    )


# ---------------------------------------------------------------------------
# Pure Git delivery planning and response classification
# ---------------------------------------------------------------------------


def plan_git_delivery(
    record: RunLifecycleRecord,
    *,
    run,
    card,
    agent_user,
    authority,
    credential,
    git_credential,
    now: int,
    branch_name,
    base_commit,
    change_status: str = "changes",
    tests_passed: bool = True,
    branch_exists: bool = False,
    existing_pr: bool = False,
    pr_matches_run: bool = False,
) -> GitDeliveryPlan:
    """Plan allow-listed host-side Git operations without touching Git."""

    _require_record(record)
    _validate_now(now)
    principal = _verify_worker_credential(
        authority=authority,
        credential=credential,
        required_scope="run.execute",
        now=now,
    )
    _require_worker_matches_record(record, principal)
    _validate_claim_context(
        record,
        run=run,
        card=card,
        agent_user=agent_user,
        now=now,
    )
    if record.state in TERMINAL_RUN_LIFECYCLE_STATES:
        raise RunLifecycleTransitionError(
            "terminal_state",
            "Terminal lifecycle records cannot plan delivery.",
        )
    if record.state != RUN_LIFECYCLE_STATE_DELIVERY_PENDING:
        raise RunLifecycleTransitionError(
            "invalid_transition",
            "Git delivery planning requires delivery_pending.",
        )
    _validate_run_branch(branch_name, record)
    if not isinstance(base_commit, str) or not _BASE_COMMIT_RE.fullmatch(
        base_commit
    ):
        raise RunLifecyclePolicyError(
            "invalid_base_commit",
            "base_commit must be a full immutable commit hash.",
        )
    if not isinstance(change_status, str) or change_status not in (
        "changes",
        "no_changes",
        "partial",
    ):
        raise RunLifecycleValidationError(
            "invalid_request",
            "change_status must be changes, no_changes, or partial.",
        )
    for flag_name, flag_value in (
        ("tests_passed", tests_passed),
        ("branch_exists", branch_exists),
        ("existing_pr", existing_pr),
        ("pr_matches_run", pr_matches_run),
    ):
        if type(flag_value) is not bool:
            raise RunLifecycleValidationError(
                "invalid_request",
                f"{flag_name} must be boolean.",
            )
    try:
        bindings = isolation.validate_credential_bindings(
            (git_credential,),
            run=run,
            now=now,
        )
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None
    binding = bindings[0]
    if binding.kind != "git_remote":
        raise RunLifecyclePolicyError(
            "invalid_credential_binding",
            "Git delivery requires a git_remote credential binding.",
        )
    if binding.scopes != REQUIRED_GIT_DELIVERY_SCOPES:
        raise RunLifecyclePolicyError(
            "credential_scope_forbidden",
            "Git credential must grant only the approved delivery scopes.",
        )
    if change_status == "no_changes":
        raise RunLifecyclePolicyError(
            "no_changes",
            "No changes were produced; delivery is refused.",
        )
    if tests_passed is not True:
        raise RunLifecyclePolicyError(
            "tests_failed",
            "Tests failed; delivery is refused.",
        )
    if change_status == "partial":
        raise RunLifecyclePolicyError(
            "partial_changes",
            "Partial changes are not deliverable.",
        )
    if branch_exists:
        raise RunLifecyclePolicyError(
            "branch_exists",
            "The dedicated branch already exists; refusing to overwrite it.",
        )
    existing_pr_reused = False
    operations = GIT_DELIVERY_OPERATIONS
    if existing_pr:
        if not pr_matches_run:
            raise RunLifecyclePolicyError(
                "pull_request_conflict",
                "An unrelated existing pull request conflicts with the run.",
            )
        existing_pr_reused = True
        operations = ()
    return GitDeliveryPlan(
        run_id=record.run_id,
        card_id=record.card_id,
        agent_id=record.agent_id,
        worker_id=record.worker_id,
        branch_name=branch_name,
        base_commit=base_commit,
        operations=operations,
        credential_ref=binding.lease_ref,
        requires_independent_review=True,
        requires_human_validation=True,
        auto_merge=False,
        card_completion_allowed=False,
        existing_pr_reused=existing_pr_reused,
    )


def classify_delivery_response(result: str) -> DeliveryDecision:
    """Classify a closed-set delivery response; never allow replay/merge."""

    if not isinstance(result, str) or result not in _DELIVERY_OUTCOMES:
        raise RunLifecycleValidationError(
            "invalid_request",
            "Unknown delivery response value.",
        )
    next_state, reason, requires_reconciliation = _DELIVERY_OUTCOMES[result]
    return DeliveryDecision(
        next_state=next_state,
        reason=reason,
        replay_allowed=False,
        requires_reconciliation=requires_reconciliation,
        merge_allowed=False,
        card_completion_allowed=False,
    )


# ---------------------------------------------------------------------------
# Ordered cleanup policy and unavailable default adapter
# ---------------------------------------------------------------------------


def build_cleanup_plan(
    record: RunLifecycleRecord,
    *,
    spec,
    reason: str = "completed",
    secrets=(),
) -> RunCleanupPlan:
    """Build ordered, secret-free cleanup metadata for a terminal run."""

    _require_record(record)
    if record.state not in TERMINAL_RUN_LIFECYCLE_STATES:
        raise RunLifecyclePolicyError(
            "run_not_terminal",
            "Cleanup planning requires a terminal lifecycle record.",
        )
    if type(spec) is not isolation.RunIsolationSpec:
        raise RunLifecycleValidationError(
            "invalid_request",
            "A validated RunIsolationSpec is required.",
        )
    if (
        spec.run_id != record.run_id
        or spec.card_id != record.card_id
        or spec.agent_id != record.agent_id
        or spec.fencing_token != record.fencing_token
    ):
        raise RunLifecyclePolicyError(
            "invalid_request",
            "Isolation spec does not match the lifecycle record.",
        )
    if not isinstance(reason, str):
        raise RunLifecycleValidationError(
            "invalid_request",
            "reason must be a string.",
        )
    try:
        contract = isolation.build_cleanup_contract(spec)
        audit_metadata = isolation.sanitize_audit_metadata(
            {
                "event": "agent_run.cleanup.planned",
                "outcome": "planned",
                "run_id": record.run_id,
                "card_id": record.card_id,
                "agent_id": record.agent_id,
                "worker_id": record.worker_id,
                "reason": reason,
            },
            secrets=secrets,
        )
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None
    return RunCleanupPlan(
        run_id=contract.run_id,
        steps=contract.steps,
        credential_refs=contract.credential_refs,
        audit_metadata=audit_metadata,
    )


def verify_cleanup_completed(
    plan: RunCleanupPlan,
    *,
    completed_steps,
    secrets=(),
) -> dict[str, object]:
    """Require the exact ordered cleanup steps and return redacted metadata."""

    if type(plan) is not RunCleanupPlan:
        raise RunLifecycleValidationError(
            "invalid_request",
            "A RunCleanupPlan is required.",
        )
    if isinstance(completed_steps, (str, bytes)):
        completed = None
    else:
        try:
            completed = tuple(completed_steps)
        except TypeError:
            completed = None
    if completed != plan.steps:
        raise RunLifecyclePolicyError(
            "cleanup_incomplete",
            "Cleanup did not complete the exact ordered step sequence.",
        )
    metadata: dict[str, object] = {
        "event": "agent_run.cleanup.completed",
        "outcome": "success",
        "run_id": plan.run_id,
    }
    if isinstance(plan.audit_metadata, Mapping):
        existing_reason = plan.audit_metadata.get("reason")
        if isinstance(existing_reason, str):
            metadata["reason"] = existing_reason
    try:
        return isolation.sanitize_audit_metadata(metadata, secrets=secrets)
    except isolation.IsolationPolicyError as error:
        raise RunLifecyclePolicyError(error.reason) from None


class _UnavailableExecutionAdapter:
    """Default-unavailable adapter; every operation fails before any effect."""

    __slots__ = ()

    @staticmethod
    def _refuse() -> None:
        raise RunLifecycleDisabledError(
            "execution_adapter_unavailable",
            "Execution adapter is unavailable in C4b.",
        )

    def prepare_workspace(self, spec=None, task=None) -> None:
        self._refuse()

    def start_container(self, spec=None, workspace=None, task=None) -> None:
        self._refuse()

    def stop_container(self, container=None, reason=None) -> None:
        self._refuse()

    def run_tests(self, spec=None, container=None) -> None:
        self._refuse()

    def execute_git_operation(
        self,
        operation=None,
        plan=None,
        credential=None,
    ) -> None:
        self._refuse()

    def execute_cleanup(self, spec=None, plan=None) -> None:
        self._refuse()


def default_execution_adapter() -> _UnavailableExecutionAdapter:
    """Return the stateless default adapter that refuses every operation."""

    return _UnavailableExecutionAdapter()


__all__ = [
    "ALLOWED_RUN_LIFECYCLE_TRANSITIONS",
    "DeliveryDecision",
    "GIT_DELIVERY_OPERATIONS",
    "GitDeliveryPlan",
    "HUMAN_VALIDATOR_ROLES",
    "HumanPrincipal",
    "NON_TERMINAL_RUN_LIFECYCLE_STATES",
    "REQUIRED_GIT_DELIVERY_SCOPES",
    "RUN_LIFECYCLE_STATES",
    "RUN_LIFECYCLE_STATE_CANCELLED",
    "RUN_LIFECYCLE_STATE_CLAIMED",
    "RUN_LIFECYCLE_STATE_DELIVERED",
    "RUN_LIFECYCLE_STATE_DELIVERY_PENDING",
    "RUN_LIFECYCLE_STATE_FAILED",
    "RUN_LIFECYCLE_STATE_PREPARED",
    "RUN_LIFECYCLE_STATE_PREPARING",
    "RUN_LIFECYCLE_STATE_RUNNING",
    "RUN_LIFECYCLE_STATE_TESTING",
    "RUN_LIFECYCLE_STATE_TIMED_OUT",
    "ReviewerPrincipal",
    "RunCleanupPlan",
    "RunLifecycleAuthorizationError",
    "RunLifecycleDisabledError",
    "RunLifecycleError",
    "RunLifecyclePolicyError",
    "RunLifecycleRecord",
    "RunLifecycleTransitionError",
    "RunLifecycleValidationError",
    "RunPreparationPlan",
    "TaskInput",
    "TERMINAL_RUN_LIFECYCLE_STATES",
    "authorize_human_validation",
    "authorize_independent_review",
    "authorize_run_lifecycle_operation",
    "build_cleanup_plan",
    "cancel_run_lifecycle",
    "classify_delivery_response",
    "create_run_lifecycle",
    "create_task_input",
    "default_execution_adapter",
    "plan_git_delivery",
    "plan_run_preparation",
    "recover_interrupted_run",
    "transition_run_lifecycle",
    "validate_generated_file_paths",
    "verify_cleanup_completed",
]
