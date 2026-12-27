"""Transactional Agent execution lifecycle persistence (C5b).

Implements the durable lifecycle state and append-only sanitized transition
audit log described in ``docs/adr/0009-agent-execution-lifecycle-persistence.md``.
The C4 pure state machine in :mod:`app.agent_runs.lifecycle` remains the
legality authority; this module adds transactional CAS, idempotency,
reconciliation locking, human cancellation, and explicit crash recovery.

No worker loop, dispatcher, queue, container, Git command, subprocess,
network call, LLM call, or execution adapter is started here. Claim state
(``agent_runs.claim_state``) and card workflow status are never mutated by
lifecycle persistence.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import database
from app.agent_runs import isolation, lifecycle, repository, trust
from app.sql import backend_for, execute as execute_sql


LIFECYCLE_TABLE = "agent_run_lifecycle"
LIFECYCLE_TRANSITION_TABLE = "agent_run_lifecycle_transitions"

LIFECYCLE_EVENT_CREATED = "agent_run.lifecycle.created"
LIFECYCLE_EVENT_TRANSITIONED = "agent_run.lifecycle.transitioned"
LIFECYCLE_EVENT_RECOVERED = "agent_run.lifecycle.recovered"
LIFECYCLE_EVENT_RECONCILIATION_REQUIRED = (
    "agent_run.lifecycle.reconciliation_required"
)

LIFECYCLE_REASON_CODES = frozenset(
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

_AMBIGUOUS_REASONS = frozenset(
    {
        "delivery_outcome_ambiguous",
        "pull_request_conflict",
    }
)

_MAX_TEXT_LENGTH = 128

_LIFECYCLE_COLUMNS = (
    "run_id, card_id, agent_id, worker_id, fencing_token, state, "
    "transition_seq, last_transition_id, last_reason, "
    "requires_reconciliation, recovery_required_at, recovered_at, "
    "created_at, updated_at"
)

_TRANSITION_COLUMNS = (
    "run_id, transition_seq, transition_id, from_state, to_state, reason, "
    "event, actor_kind, actor_id, worker_id, requires_reconciliation, "
    "created_at"
)

_RUN_COLUMNS = (
    "id, card_id, agent_id, requested_by, idempotency_key, claim_state, "
    "fencing_token, lease_expires_at, heartbeat_at, created_at, updated_at"
)


class RunLifecyclePersistenceError(Exception):
    """Sanitized persistence failure with a fixed machine-readable reason."""

    reason = "persistence_failure"

    def __init__(self, reason: str | None = None, message: str | None = None):
        resolved = reason or type(self).reason
        super().__init__(message or resolved)
        self.reason = resolved


class RunLifecycleAlreadyExistsError(RunLifecyclePersistenceError):
    """A lifecycle row already exists for this run."""

    reason = "lifecycle_exists"


class RunLifecycleNotFoundError(RunLifecyclePersistenceError):
    """No lifecycle row exists for the requested run."""

    reason = "lifecycle_not_found"


class RunLifecycleVersionConflictError(RunLifecyclePersistenceError):
    """The caller's expected transition sequence is stale."""

    reason = "lifecycle_version_conflict"


class RunLifecycleIdempotencyConflictError(RunLifecyclePersistenceError):
    """The transition ID is already bound to a different transition."""

    reason = "transition_id_conflict"


class RunLifecycleReconciliationRequiredError(RunLifecyclePersistenceError):
    """An ambiguous outcome blocks all automatic follow-up transitions."""

    reason = "reconciliation_required"


@dataclass(frozen=True)
class RunLifecycleState:
    """One persisted canonical lifecycle state row."""

    run_id: int
    card_id: int
    agent_id: int
    worker_id: str
    fencing_token: int
    state: str
    transition_seq: int
    last_transition_id: str | None
    last_reason: str | None
    requires_reconciliation: bool
    recovery_required_at: int | None
    recovered_at: int | None
    created_at: int
    updated_at: int


@dataclass(frozen=True)
class LifecycleTransitionResult:
    """Result of a transition request; replay returns the committed record."""

    record: RunLifecycleState
    applied: bool
    replayed: bool


@dataclass(frozen=True)
class LifecycleTransitionEvent:
    """One append-only sanitized lifecycle transition audit row."""

    run_id: int
    transition_seq: int
    transition_id: str | None
    from_state: str | None
    to_state: str
    reason: str | None
    event: str
    actor_kind: str
    actor_id: int | None
    worker_id: str | None
    requires_reconciliation: bool
    created_at: int


@dataclass(frozen=True)
class _RunContext:
    """Minimal run claim attributes consumed by the C4 boundary checks."""

    run_id: int
    card_id: int
    agent_id: int
    claim_state: str
    fencing_token: int
    lease_expires_at: int


# ---------------------------------------------------------------------------
# Validation helpers (fixed sanitized messages only)
# ---------------------------------------------------------------------------


def _is_positive_int(value) -> bool:
    return type(value) is int and value > 0


def _is_non_negative_int(value) -> bool:
    return type(value) is int and value >= 0


def _is_bounded_printable(value, *, max_length: int = _MAX_TEXT_LENGTH) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= max_length
        and bool(value.strip())
        and value == value.strip()
        and all(character.isprintable() for character in value)
    )


def _validation_error(message: str) -> lifecycle.RunLifecycleValidationError:
    return lifecycle.RunLifecycleValidationError("invalid_request", message)


def _validate_run_id(run_id) -> None:
    if not _is_positive_int(run_id):
        raise _validation_error("run_id must be a positive integer.")


def _validate_now(now) -> None:
    if not _is_non_negative_int(now):
        raise _validation_error("now must be a non-negative integer timestamp.")


def _validate_expected_seq(expected_transition_seq) -> None:
    if not _is_non_negative_int(expected_transition_seq):
        raise _validation_error(
            "expected_transition_seq must be a non-negative integer."
        )


def _validate_transition_id(transition_id) -> None:
    if not _is_bounded_printable(transition_id):
        raise _validation_error(
            "transition_id must be a bounded printable value."
        )


def _validate_target_state(target_state) -> None:
    if (
        not isinstance(target_state, str)
        or target_state not in lifecycle.RUN_LIFECYCLE_STATES
    ):
        raise _validation_error("target_state must be a known lifecycle state.")


def _validate_reason(reason, *, required: bool = False) -> None:
    if reason is None:
        if required:
            raise _validation_error("reason must be a known lifecycle reason.")
        return
    if not isinstance(reason, str) or reason not in LIFECYCLE_REASON_CODES:
        raise _validation_error("reason must be a known lifecycle reason.")


def _verify_worker_credential(
    *,
    authority,
    credential,
    required_scope: str,
    now: int,
) -> trust.WorkerPrincipal:
    """Verify a prototype Worker credential and mint a sealed principal."""

    if type(authority) is not trust.WorkerIdentityAuthority:
        raise lifecycle.RunLifecycleAuthorizationError(
            "invalid_request",
            "A trusted Worker identity authority is required.",
        )
    if required_scope not in trust.WORKER_SCOPES:
        raise _validation_error("required_scope must be a known Worker scope.")
    try:
        principal = authority.verify_credential(
            credential=credential,
            required_scope=required_scope,
            now=now,
        )
    except trust.WorkerTrustError as error:
        raise lifecycle.RunLifecycleAuthorizationError(
            error.reason,
            "Worker credential verification failed.",
        ) from None
    if type(principal) is not trust.WorkerPrincipal:
        raise lifecycle.RunLifecycleAuthorizationError(
            "invalid_credential",
            "Worker credential verification failed.",
        )
    if required_scope not in principal.scopes:
        raise lifecycle.RunLifecycleAuthorizationError(
            "insufficient_scope",
            "Worker credential does not grant the required scope.",
        )
    return principal


def _require_worker_matches(state: RunLifecycleState, principal) -> None:
    if principal.worker_id != state.worker_id:
        raise lifecycle.RunLifecycleAuthorizationError(
            "invalid_credential",
            "Worker credential does not match the lifecycle record.",
        )


# ---------------------------------------------------------------------------
# Row mapping and SQL helpers
# ---------------------------------------------------------------------------


def _state_from_row(row) -> RunLifecycleState:
    data = dict(row)
    return RunLifecycleState(
        run_id=data["run_id"],
        card_id=data["card_id"],
        agent_id=data["agent_id"],
        worker_id=data["worker_id"],
        fencing_token=data["fencing_token"],
        state=data["state"],
        transition_seq=data["transition_seq"],
        last_transition_id=data["last_transition_id"],
        last_reason=data["last_reason"],
        requires_reconciliation=bool(data["requires_reconciliation"]),
        recovery_required_at=data["recovery_required_at"],
        recovered_at=data["recovered_at"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
    )


def _event_from_row(row) -> LifecycleTransitionEvent:
    data = dict(row)
    return LifecycleTransitionEvent(
        run_id=data["run_id"],
        transition_seq=data["transition_seq"],
        transition_id=data["transition_id"],
        from_state=data["from_state"],
        to_state=data["to_state"],
        reason=data["reason"],
        event=data["event"],
        actor_kind=data["actor_kind"],
        actor_id=data["actor_id"],
        worker_id=data["worker_id"],
        requires_reconciliation=bool(data["requires_reconciliation"]),
        created_at=data["created_at"],
    )


def _run_context(row) -> _RunContext:
    return _RunContext(
        run_id=row["id"],
        card_id=row["card_id"],
        agent_id=row["agent_id"],
        claim_state=row["claim_state"],
        fencing_token=row["fencing_token"],
        lease_expires_at=row["lease_expires_at"],
    )


def _to_c4_record(state: RunLifecycleState) -> lifecycle.RunLifecycleRecord:
    return lifecycle.RunLifecycleRecord(
        run_id=state.run_id,
        card_id=state.card_id,
        agent_id=state.agent_id,
        worker_id=state.worker_id,
        fencing_token=state.fencing_token,
        state=state.state,
        transition_seq=state.transition_seq,
        last_transition_id=state.last_transition_id,
        last_reason=state.last_reason,
    )


def _select_lifecycle(connection, run_id: int, *, for_update: bool = False):
    sql = (
        f"SELECT {_LIFECYCLE_COLUMNS} "
        f"FROM {LIFECYCLE_TABLE} WHERE run_id = ?"
    )
    if for_update and backend_for(connection) != database.SQLITE_BACKEND:
        sql += " FOR UPDATE"
    row = execute_sql(connection, sql, (run_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_card_for_update(connection, card_id: int):
    sql = "SELECT id, status, assignee_id FROM cards WHERE id = ?"
    if backend_for(connection) != database.SQLITE_BACKEND:
        sql += " FOR UPDATE"
    row = execute_sql(connection, sql, (card_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_run_for_update(connection, run_id: int):
    sql = f"SELECT {_RUN_COLUMNS} FROM agent_runs WHERE id = ?"
    if backend_for(connection) != database.SQLITE_BACKEND:
        sql += " FOR UPDATE"
    row = execute_sql(connection, sql, (run_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_user_for_update(connection, user_id: int):
    sql = "SELECT id, role FROM users WHERE id = ?"
    if backend_for(connection) != database.SQLITE_BACKEND:
        sql += " FOR UPDATE"
    row = execute_sql(connection, sql, (user_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_transition_by_id(connection, run_id: int, transition_id: str):
    row = execute_sql(
        connection,
        f"""
        SELECT {_TRANSITION_COLUMNS}
        FROM {LIFECYCLE_TRANSITION_TABLE}
        WHERE run_id = ? AND transition_id = ?
        """,
        (run_id, transition_id),
    ).fetchone()
    return dict(row) if row is not None else None


def _validate_card_and_agent(
    state: RunLifecycleState,
    *,
    run: _RunContext | None,
    card,
    agent_user,
) -> None:
    if card is None or card.get("id") != state.card_id:
        raise lifecycle.RunLifecyclePolicyError(
            "card_not_found",
            "The referenced card does not exist.",
        )
    if card.get("status") != "ready":
        raise lifecycle.RunLifecyclePolicyError(
            "card_not_ready",
            "The card is not in the Ready status.",
        )
    assignee_id = card.get("assignee_id")
    if assignee_id is None:
        raise lifecycle.RunLifecyclePolicyError(
            "card_assignment_missing",
            "The card has no identity-linked assignee.",
        )
    if assignee_id != state.agent_id or (
        run is not None and assignee_id != run.agent_id
    ):
        raise lifecycle.RunLifecyclePolicyError(
            "card_assignment_mismatch",
            "The card is assigned to a different agent.",
        )
    if (
        agent_user is None
        or agent_user.get("id") != state.agent_id
        or agent_user.get("role") != "agent"
    ):
        raise lifecycle.RunLifecyclePolicyError(
            "agent_identity_invalid",
            "The assigned agent identity is invalid.",
        )


def _validate_run_identity(state: RunLifecycleState, run) -> None:
    if run is None:
        raise _validation_error("A run claim record is required.")
    if (run.run_id, run.card_id, run.agent_id) != (
        state.run_id,
        state.card_id,
        state.agent_id,
    ):
        raise _validation_error("Run identity does not match the lifecycle record.")


def _validate_active_claim_boundary(
    state: RunLifecycleState,
    *,
    run: _RunContext | None,
    card,
    agent_user,
    now: int,
) -> None:
    _validate_run_identity(state, run)
    try:
        isolation.check_run_fencing(
            run,
            expected_fencing_token=state.fencing_token,
            now=now,
        )
    except isolation.IsolationPolicyError as error:
        raise lifecycle.RunLifecyclePolicyError(error.reason) from None
    _validate_card_and_agent(
        state,
        run=run,
        card=card,
        agent_user=agent_user,
    )


def _validate_recovery_boundary(
    state: RunLifecycleState,
    *,
    run: _RunContext | None,
    card,
    agent_user,
    now: int,
) -> None:
    _validate_run_identity(state, run)
    if run.claim_state != "claimed":
        raise lifecycle.RunLifecyclePolicyError(
            "claim_not_active",
            "The run claim is not active.",
        )
    if (
        type(run.fencing_token) is not int
        or run.fencing_token != state.fencing_token
    ):
        raise lifecycle.RunLifecyclePolicyError(
            "stale_fencing_token",
            "The supplied fencing token is stale.",
        )
    if type(run.lease_expires_at) is not int or run.lease_expires_at <= 0:
        raise lifecycle.RunLifecyclePolicyError(
            "invalid_fencing_context",
            "Run lease context is malformed.",
        )
    if now < run.lease_expires_at:
        raise lifecycle.RunLifecyclePolicyError(
            "lease_active",
            "The run lease is still active; no takeover or recovery is allowed.",
        )
    _validate_card_and_agent(
        state,
        run=run,
        card=card,
        agent_user=agent_user,
    )


def _required_worker_scope(source_state: str, target_state: str) -> str:
    if target_state in (
        lifecycle.RUN_LIFECYCLE_STATE_PREPARING,
        lifecycle.RUN_LIFECYCLE_STATE_PREPARED,
    ):
        return "run.prepare"
    if target_state in (
        lifecycle.RUN_LIFECYCLE_STATE_RUNNING,
        lifecycle.RUN_LIFECYCLE_STATE_TESTING,
        lifecycle.RUN_LIFECYCLE_STATE_DELIVERY_PENDING,
        lifecycle.RUN_LIFECYCLE_STATE_DELIVERED,
    ):
        return "run.execute"
    if source_state in (
        lifecycle.RUN_LIFECYCLE_STATE_CLAIMED,
        lifecycle.RUN_LIFECYCLE_STATE_PREPARING,
        lifecycle.RUN_LIFECYCLE_STATE_PREPARED,
    ):
        return "run.prepare"
    return "run.execute"


def _existing_transition_matches(
    existing,
    *,
    target_state: str,
    kind: str,
    reason: str | None,
    actor_id: int | None,
    worker_id: str | None,
    requires_reconciliation: bool,
) -> bool:
    """Compare durable persisted transition fields with the incoming request.

    Only values reliably stored on the append-only transition row are
    compared. Preparation-plan contents are not persisted and are therefore
    not part of this comparison.
    """
    if existing["to_state"] != target_state:
        return False
    if existing["reason"] != reason:
        return False
    if existing["actor_id"] != actor_id:
        return False
    if existing["worker_id"] != worker_id:
        return False
    if bool(existing["requires_reconciliation"]) != requires_reconciliation:
        return False
    actor_kind = existing["actor_kind"]
    if kind == "preparation":
        return (
            actor_kind == "worker"
            and reason == "preparation_planned"
            and existing["from_state"] == lifecycle.RUN_LIFECYCLE_STATE_CLAIMED
        )
    if kind == "cancel":
        return actor_kind == "human"
    if kind == "recovery":
        return actor_kind == "recovery"
    # Generic worker transition. A preparation-plan row is a distinct
    # operation kind even though both are worker-authorized.
    if kind != "transition" or actor_kind != "worker":
        return False
    if target_state == lifecycle.RUN_LIFECYCLE_STATE_PREPARING:
        return False
    return True


def _update_lifecycle(
    connection,
    *,
    current: RunLifecycleState,
    updated: RunLifecycleState,
) -> None:
    cursor = execute_sql(
        connection,
        f"""
        UPDATE {LIFECYCLE_TABLE}
        SET state = ?,
            transition_seq = ?,
            last_transition_id = ?,
            last_reason = ?,
            requires_reconciliation = ?,
            recovery_required_at = ?,
            recovered_at = ?,
            updated_at = ?
        WHERE run_id = ?
          AND transition_seq = ?
          AND fencing_token = ?
          AND state = ?
        """,
        (
            updated.state,
            updated.transition_seq,
            updated.last_transition_id,
            updated.last_reason,
            1 if updated.requires_reconciliation else 0,
            updated.recovery_required_at,
            updated.recovered_at,
            updated.updated_at,
            current.run_id,
            current.transition_seq,
            current.fencing_token,
            current.state,
        ),
    )
    if cursor.rowcount != 1:
        raise RunLifecycleVersionConflictError()


def _insert_transition(
    connection,
    *,
    run_id: int,
    transition_seq: int,
    transition_id: str | None,
    from_state: str | None,
    to_state: str,
    reason: str | None,
    event: str,
    actor_kind: str,
    actor_id: int | None,
    worker_id: str | None,
    requires_reconciliation: bool,
    created_at: int,
) -> None:
    execute_sql(
        connection,
        f"""
        INSERT INTO {LIFECYCLE_TRANSITION_TABLE} (
            run_id, transition_seq, transition_id, from_state, to_state,
            reason, event, actor_kind, actor_id, worker_id,
            requires_reconciliation, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            transition_seq,
            transition_id,
            from_state,
            to_state,
            reason,
            event,
            actor_kind,
            actor_id,
            worker_id,
            1 if requires_reconciliation else 0,
            created_at,
        ),
    )


def _execute_write(operation):
    connection = database.get_connection()
    try:
        try:
            with connection:
                repository.begin_write(connection)
                return operation(connection)
        except (
            lifecycle.RunLifecycleError,
            RunLifecyclePersistenceError,
        ):
            raise
        except Exception:
            raise RunLifecyclePersistenceError() from None
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Creation and read-back
# ---------------------------------------------------------------------------


def create_run_lifecycle_state(
    *,
    run_id: int,
    authority,
    credential,
    now: int,
) -> RunLifecycleState:
    """Atomically persist the initial ``claimed`` lifecycle and audit row."""

    _validate_run_id(run_id)
    _validate_now(now)

    def operation(connection):
        peek_run = _select_run_for_update(connection, run_id)
        if peek_run is None:
            raise _validation_error("A run claim record is required.")
        card_id = peek_run["card_id"]
        agent_id = peek_run["agent_id"]

        # Fixed lock order: cards -> agent_runs -> lifecycle -> users.
        card = _select_card_for_update(connection, card_id)
        run_row = _select_run_for_update(connection, run_id)
        if run_row is None:
            raise _validation_error("A run claim record is required.")
        existing_row = _select_lifecycle(connection, run_id, for_update=True)
        agent_user = _select_user_for_update(connection, agent_id)

        run = _run_context(run_row)
        created_record = lifecycle.create_run_lifecycle(
            run=run,
            authority=authority,
            credential=credential,
            now=now,
        )
        if existing_row is not None:
            raise RunLifecycleAlreadyExistsError()

        state = RunLifecycleState(
            run_id=created_record.run_id,
            card_id=created_record.card_id,
            agent_id=created_record.agent_id,
            worker_id=created_record.worker_id,
            fencing_token=created_record.fencing_token,
            state=created_record.state,
            transition_seq=created_record.transition_seq,
            last_transition_id=None,
            last_reason=None,
            requires_reconciliation=False,
            recovery_required_at=None,
            recovered_at=None,
            created_at=now,
            updated_at=now,
        )
        _validate_card_and_agent(
            state,
            run=run,
            card=card,
            agent_user=agent_user,
        )

        try:
            execute_sql(
                connection,
                f"""
                INSERT INTO {LIFECYCLE_TABLE} (
                    run_id, card_id, agent_id, worker_id, fencing_token,
                    state, transition_seq, last_transition_id, last_reason,
                    requires_reconciliation, recovery_required_at,
                    recovered_at, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    state.run_id,
                    state.card_id,
                    state.agent_id,
                    state.worker_id,
                    state.fencing_token,
                    state.state,
                    state.transition_seq,
                    state.last_transition_id,
                    state.last_reason,
                    0,
                    state.recovery_required_at,
                    state.recovered_at,
                    state.created_at,
                    state.updated_at,
                ),
            )
        except Exception as error:
            if database._is_unique_violation(error):
                raise RunLifecycleAlreadyExistsError() from None
            raise

        _insert_transition(
            connection,
            run_id=state.run_id,
            transition_seq=0,
            transition_id=None,
            from_state=None,
            to_state=state.state,
            reason=None,
            event=LIFECYCLE_EVENT_CREATED,
            actor_kind="worker",
            actor_id=None,
            worker_id=state.worker_id,
            requires_reconciliation=False,
            created_at=now,
        )
        return state

    return _execute_write(operation)


def get_run_lifecycle_state(run_id: int) -> RunLifecycleState | None:
    """Return the committed lifecycle row, or None when absent."""

    _validate_run_id(run_id)
    connection = database.get_connection()
    try:
        try:
            row = _select_lifecycle(connection, run_id)
        except Exception:
            raise RunLifecyclePersistenceError() from None
    finally:
        connection.close()
    return _state_from_row(row) if row is not None else None


def list_lifecycle_transition_events(
    run_id: int,
) -> tuple[LifecycleTransitionEvent, ...]:
    """Return the append-only lifecycle audit rows ordered by sequence."""

    _validate_run_id(run_id)
    connection = database.get_connection()
    try:
        try:
            rows = execute_sql(
                connection,
                f"""
                SELECT {_TRANSITION_COLUMNS}
                FROM {LIFECYCLE_TRANSITION_TABLE}
                WHERE run_id = ?
                ORDER BY transition_seq ASC
                """,
                (run_id,),
            ).fetchall()
        except Exception:
            raise RunLifecyclePersistenceError() from None
    finally:
        connection.close()
    return tuple(_event_from_row(row) for row in rows)


# ---------------------------------------------------------------------------
# Preparation plan application
# ---------------------------------------------------------------------------


def _validate_plan_identities(plan, state: RunLifecycleState) -> None:
    if type(plan) is not lifecycle.RunPreparationPlan:
        raise _validation_error("A validated RunPreparationPlan is required.")
    plan_record = plan.record
    if type(plan_record) is not lifecycle.RunLifecycleRecord:
        raise _validation_error("Preparation plan record is malformed.")
    if (
        plan_record.run_id != state.run_id
        or plan_record.card_id != state.card_id
        or plan_record.agent_id != state.agent_id
        or plan_record.worker_id != state.worker_id
        or plan_record.fencing_token != state.fencing_token
    ):
        raise _validation_error(
            "Preparation plan does not match the persisted lifecycle."
        )
    spec = plan.isolation_spec
    if type(spec) is not isolation.RunIsolationSpec:
        raise _validation_error("Preparation isolation spec is malformed.")
    if (
        spec.run_id != state.run_id
        or spec.card_id != state.card_id
        or spec.agent_id != state.agent_id
        or spec.worker_id != state.worker_id
        or spec.fencing_token != state.fencing_token
    ):
        raise _validation_error(
            "Preparation isolation spec does not match the persisted lifecycle."
        )
    contract = plan.cleanup_contract
    if type(contract) is not isolation.CleanupContract:
        raise _validation_error("Preparation cleanup contract is malformed.")
    if contract.run_id != state.run_id:
        raise _validation_error(
            "Preparation cleanup contract does not match the persisted lifecycle."
        )


def apply_preparation_plan(
    *,
    run_id: int,
    plan,
    expected_transition_seq: int,
    transition_id: str,
    authority,
    credential,
    now: int,
) -> LifecycleTransitionResult:
    """Atomically persist ``claimed -> preparing`` from a validated plan."""

    _validate_run_id(run_id)
    _validate_expected_seq(expected_transition_seq)
    _validate_transition_id(transition_id)
    _validate_now(now)

    def operation(connection):
        peek = _select_lifecycle(connection, run_id)
        if peek is None:
            raise RunLifecycleNotFoundError()
        card_id = peek["card_id"]
        agent_id = peek["agent_id"]

        card = _select_card_for_update(connection, card_id)
        run_row = _select_run_for_update(connection, run_id)
        lifecycle_row = _select_lifecycle(connection, run_id, for_update=True)
        if lifecycle_row is None:
            raise RunLifecycleNotFoundError()
        agent_user = _select_user_for_update(connection, agent_id)

        state = _state_from_row(lifecycle_row)
        principal = _verify_worker_credential(
            authority=authority,
            credential=credential,
            required_scope="run.prepare",
            now=now,
        )
        _require_worker_matches(state, principal)
        _validate_plan_identities(plan, state)

        existing = _select_transition_by_id(
            connection,
            run_id,
            transition_id,
        )
        if existing is not None:
            if _existing_transition_matches(
                existing,
                target_state=lifecycle.RUN_LIFECYCLE_STATE_PREPARING,
                kind="preparation",
                reason="preparation_planned",
                actor_id=None,
                worker_id=principal.worker_id,
                requires_reconciliation=False,
            ):
                return LifecycleTransitionResult(
                    record=state,
                    applied=False,
                    replayed=True,
                )
            raise RunLifecycleIdempotencyConflictError()

        if state.requires_reconciliation:
            raise RunLifecycleReconciliationRequiredError()

        if state.state in lifecycle.TERMINAL_RUN_LIFECYCLE_STATES:
            raise lifecycle.RunLifecycleTransitionError(
                "terminal_state",
                "Terminal lifecycle records cannot be reopened.",
            )

        run = _run_context(run_row) if run_row is not None else None
        _validate_active_claim_boundary(
            state,
            run=run,
            card=card,
            agent_user=agent_user,
            now=now,
        )

        if state.state != lifecycle.RUN_LIFECYCLE_STATE_CLAIMED:
            raise lifecycle.RunLifecycleTransitionError(
                "invalid_transition",
                "Preparation planning requires a claimed lifecycle record.",
            )
        plan_record = plan.record
        if (
            plan_record.state != lifecycle.RUN_LIFECYCLE_STATE_PREPARING
            or plan_record.transition_seq != state.transition_seq + 1
        ):
            raise _validation_error(
                "Preparation plan does not describe the next transition."
            )

        if expected_transition_seq != state.transition_seq:
            raise RunLifecycleVersionConflictError()

        updated = replace(
            state,
            state=lifecycle.RUN_LIFECYCLE_STATE_PREPARING,
            transition_seq=state.transition_seq + 1,
            last_transition_id=transition_id,
            last_reason="preparation_planned",
            requires_reconciliation=False,
            updated_at=now,
        )
        _update_lifecycle(connection, current=state, updated=updated)
        _insert_transition(
            connection,
            run_id=run_id,
            transition_seq=updated.transition_seq,
            transition_id=transition_id,
            from_state=state.state,
            to_state=updated.state,
            reason="preparation_planned",
            event=LIFECYCLE_EVENT_TRANSITIONED,
            actor_kind="worker",
            actor_id=None,
            worker_id=principal.worker_id,
            requires_reconciliation=False,
            created_at=now,
        )
        return LifecycleTransitionResult(
            record=updated,
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


# ---------------------------------------------------------------------------
# Worker-authorized transitions
# ---------------------------------------------------------------------------


def apply_run_lifecycle_transition(
    *,
    run_id: int,
    target_state: str,
    expected_transition_seq: int,
    transition_id: str,
    reason: str | None = None,
    authority,
    credential,
    now: int,
) -> LifecycleTransitionResult:
    """Persist one C4-valid transition using CAS and idempotent replay."""

    _validate_run_id(run_id)
    _validate_target_state(target_state)
    _validate_expected_seq(expected_transition_seq)
    _validate_transition_id(transition_id)
    _validate_reason(reason)
    _validate_now(now)

    def operation(connection):
        peek = _select_lifecycle(connection, run_id)
        if peek is None:
            raise RunLifecycleNotFoundError()
        card_id = peek["card_id"]
        agent_id = peek["agent_id"]

        card = _select_card_for_update(connection, card_id)
        run_row = _select_run_for_update(connection, run_id)
        lifecycle_row = _select_lifecycle(connection, run_id, for_update=True)
        if lifecycle_row is None:
            raise RunLifecycleNotFoundError()
        agent_user = _select_user_for_update(connection, agent_id)

        state = _state_from_row(lifecycle_row)
        principal = _verify_worker_credential(
            authority=authority,
            credential=credential,
            required_scope=_required_worker_scope(state.state, target_state),
            now=now,
        )
        _require_worker_matches(state, principal)

        existing = _select_transition_by_id(
            connection,
            run_id,
            transition_id,
        )
        if existing is not None:
            if _existing_transition_matches(
                existing,
                target_state=target_state,
                kind="transition",
                reason=reason,
                actor_id=None,
                worker_id=principal.worker_id,
                requires_reconciliation=reason in _AMBIGUOUS_REASONS,
            ):
                return LifecycleTransitionResult(
                    record=state,
                    applied=False,
                    replayed=True,
                )
            raise RunLifecycleIdempotencyConflictError()

        if state.requires_reconciliation:
            raise RunLifecycleReconciliationRequiredError()

        # A terminal lifecycle is closed regardless of later lease/card drift;
        # reconciliation (above) remains the only follow-up gate that wins.
        if state.state in lifecycle.TERMINAL_RUN_LIFECYCLE_STATES:
            raise lifecycle.RunLifecycleTransitionError(
                "terminal_state",
                "Terminal lifecycle records cannot be reopened.",
            )

        run = _run_context(run_row) if run_row is not None else None
        _validate_active_claim_boundary(
            state,
            run=run,
            card=card,
            agent_user=agent_user,
            now=now,
        )

        advanced = lifecycle.transition_run_lifecycle(
            _to_c4_record(state),
            target_state,
            run=run,
            card=card,
            agent_user=agent_user,
            authority=authority,
            credential=credential,
            now=now,
            transition_id=transition_id,
            reason=reason,
        )
        if (
            advanced.state != target_state
            or advanced.transition_seq != state.transition_seq + 1
        ):
            raise RunLifecyclePersistenceError()

        if expected_transition_seq != state.transition_seq:
            raise RunLifecycleVersionConflictError()

        requires_reconciliation = reason in _AMBIGUOUS_REASONS
        event = (
            LIFECYCLE_EVENT_RECONCILIATION_REQUIRED
            if requires_reconciliation
            else LIFECYCLE_EVENT_TRANSITIONED
        )
        updated = replace(
            state,
            state=target_state,
            transition_seq=state.transition_seq + 1,
            last_transition_id=transition_id,
            last_reason=reason,
            requires_reconciliation=requires_reconciliation,
            recovery_required_at=(
                now
                if requires_reconciliation
                else state.recovery_required_at
            ),
            recovered_at=(
                None if requires_reconciliation else state.recovered_at
            ),
            updated_at=now,
        )
        _update_lifecycle(connection, current=state, updated=updated)
        _insert_transition(
            connection,
            run_id=run_id,
            transition_seq=updated.transition_seq,
            transition_id=transition_id,
            from_state=state.state,
            to_state=target_state,
            reason=reason,
            event=event,
            actor_kind="worker",
            actor_id=None,
            worker_id=principal.worker_id,
            requires_reconciliation=requires_reconciliation,
            created_at=now,
        )
        return LifecycleTransitionResult(
            record=updated,
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


# ---------------------------------------------------------------------------
# Human cancellation
# ---------------------------------------------------------------------------


def _validate_human_actor(actor) -> None:
    if (
        type(actor) is not lifecycle.HumanPrincipal
        or actor.role not in lifecycle.HUMAN_VALIDATOR_ROLES
        or not _is_positive_int(getattr(actor, "actor_id", None))
    ):
        raise lifecycle.RunLifecycleAuthorizationError(
            "cancellation_authority_required",
            "Manual cancellation requires an admin or member principal.",
        )


def cancel_run_lifecycle_state(
    *,
    run_id: int,
    actor,
    expected_transition_seq: int,
    transition_id: str,
    now: int,
    delivery_effect_started: bool = False,
    reason: str = "manual_cancellation",
) -> LifecycleTransitionResult:
    """Cancel a non-terminal run using authoritative human authority."""

    _validate_run_id(run_id)
    _validate_human_actor(actor)
    _validate_expected_seq(expected_transition_seq)
    _validate_transition_id(transition_id)
    _validate_now(now)
    if type(delivery_effect_started) is not bool:
        raise _validation_error("delivery_effect_started must be boolean.")
    _validate_reason(reason)
    effective_reason = "manual_cancellation"

    def operation(connection):
        peek = _select_lifecycle(connection, run_id)
        if peek is None:
            raise RunLifecycleNotFoundError()
        lifecycle_row = _select_lifecycle(connection, run_id, for_update=True)
        if lifecycle_row is None:
            raise RunLifecycleNotFoundError()
        actor_user = _select_user_for_update(connection, actor.actor_id)

        state = _state_from_row(lifecycle_row)
        if (
            actor_user is None
            or actor_user.get("id") != actor.actor_id
            or actor_user.get("role") != actor.role
            or actor_user.get("role") not in lifecycle.HUMAN_VALIDATOR_ROLES
        ):
            raise lifecycle.RunLifecycleAuthorizationError(
                "cancellation_authority_required",
                "Manual cancellation requires an admin or member principal.",
            )

        existing = _select_transition_by_id(
            connection,
            run_id,
            transition_id,
        )
        if existing is not None:
            if _existing_transition_matches(
                existing,
                target_state=lifecycle.RUN_LIFECYCLE_STATE_CANCELLED,
                kind="cancel",
                reason=effective_reason,
                actor_id=actor.actor_id,
                worker_id=None,
                requires_reconciliation=False,
            ):
                return LifecycleTransitionResult(
                    record=state,
                    applied=False,
                    replayed=True,
                )
            raise RunLifecycleIdempotencyConflictError()

        if state.requires_reconciliation:
            raise RunLifecycleReconciliationRequiredError()

        advanced = lifecycle.cancel_run_lifecycle(
            _to_c4_record(state),
            actor=actor,
            now=now,
            transition_id=transition_id,
            reason=effective_reason,
            delivery_effect_started=delivery_effect_started,
        )
        if (
            advanced.state != lifecycle.RUN_LIFECYCLE_STATE_CANCELLED
            or advanced.transition_seq != state.transition_seq + 1
        ):
            raise RunLifecyclePersistenceError()

        if expected_transition_seq != state.transition_seq:
            raise RunLifecycleVersionConflictError()

        updated = replace(
            state,
            state=lifecycle.RUN_LIFECYCLE_STATE_CANCELLED,
            transition_seq=state.transition_seq + 1,
            last_transition_id=transition_id,
            last_reason=effective_reason,
            requires_reconciliation=False,
            updated_at=now,
        )
        _update_lifecycle(connection, current=state, updated=updated)
        _insert_transition(
            connection,
            run_id=run_id,
            transition_seq=updated.transition_seq,
            transition_id=transition_id,
            from_state=state.state,
            to_state=updated.state,
            reason=effective_reason,
            event=LIFECYCLE_EVENT_TRANSITIONED,
            actor_kind="human",
            actor_id=actor.actor_id,
            worker_id=None,
            requires_reconciliation=False,
            created_at=now,
        )
        return LifecycleTransitionResult(
            record=updated,
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


# ---------------------------------------------------------------------------
# Explicit expired-lease recovery
# ---------------------------------------------------------------------------


def recover_interrupted_lifecycle(
    *,
    run_id: int,
    expected_transition_seq: int,
    transition_id: str,
    authority,
    credential,
    now: int,
    target_state: str = lifecycle.RUN_LIFECYCLE_STATE_FAILED,
    reason: str = "worker_interrupted",
    delivery_effect_started: bool = False,
) -> LifecycleTransitionResult:
    """Explicitly close an interrupted run after lease expiry; never replay."""

    _validate_run_id(run_id)
    _validate_expected_seq(expected_transition_seq)
    _validate_transition_id(transition_id)
    _validate_now(now)
    if target_state not in (
        lifecycle.RUN_LIFECYCLE_STATE_FAILED,
        lifecycle.RUN_LIFECYCLE_STATE_TIMED_OUT,
    ):
        raise _validation_error("Recovery target must be failed or timed_out.")
    if type(delivery_effect_started) is not bool:
        raise _validation_error("delivery_effect_started must be boolean.")
    if reason is None:
        reason = "worker_interrupted"
    _validate_reason(reason, required=True)

    def operation(connection):
        peek = _select_lifecycle(connection, run_id)
        if peek is None:
            raise RunLifecycleNotFoundError()
        card_id = peek["card_id"]
        agent_id = peek["agent_id"]

        card = _select_card_for_update(connection, card_id)
        run_row = _select_run_for_update(connection, run_id)
        lifecycle_row = _select_lifecycle(connection, run_id, for_update=True)
        if lifecycle_row is None:
            raise RunLifecycleNotFoundError()
        agent_user = _select_user_for_update(connection, agent_id)

        state = _state_from_row(lifecycle_row)
        principal = _verify_worker_credential(
            authority=authority,
            credential=credential,
            required_scope="run.cleanup",
            now=now,
        )
        _require_worker_matches(state, principal)

        existing = _select_transition_by_id(
            connection,
            run_id,
            transition_id,
        )
        if existing is not None:
            matching_reason = (
                "delivery_outcome_ambiguous"
                if delivery_effect_started
                else reason
            )
            if _existing_transition_matches(
                existing,
                target_state=target_state,
                kind="recovery",
                reason=matching_reason,
                actor_id=None,
                worker_id=principal.worker_id,
                requires_reconciliation=(
                    delivery_effect_started
                    or matching_reason in _AMBIGUOUS_REASONS
                ),
            ):
                return LifecycleTransitionResult(
                    record=state,
                    applied=False,
                    replayed=True,
                )
            raise RunLifecycleIdempotencyConflictError()

        if state.requires_reconciliation:
            raise RunLifecycleReconciliationRequiredError()

        run = _run_context(run_row) if run_row is not None else None
        _validate_recovery_boundary(
            state,
            run=run,
            card=card,
            agent_user=agent_user,
            now=now,
        )

        advanced = lifecycle.recover_interrupted_run(
            _to_c4_record(state),
            run=run,
            authority=authority,
            credential=credential,
            now=now,
            target_state=target_state,
            reason=reason,
            delivery_effect_started=delivery_effect_started,
            transition_id=transition_id,
        )
        effective_reason = advanced.last_reason
        if (
            advanced.state != target_state
            or advanced.transition_seq != state.transition_seq + 1
        ):
            raise RunLifecyclePersistenceError()

        if expected_transition_seq != state.transition_seq:
            raise RunLifecycleVersionConflictError()

        requires_reconciliation = (
            delivery_effect_started
            or effective_reason in _AMBIGUOUS_REASONS
        )
        event = (
            LIFECYCLE_EVENT_RECONCILIATION_REQUIRED
            if requires_reconciliation
            else LIFECYCLE_EVENT_RECOVERED
        )
        updated = replace(
            state,
            state=target_state,
            transition_seq=state.transition_seq + 1,
            last_transition_id=transition_id,
            last_reason=effective_reason,
            requires_reconciliation=requires_reconciliation,
            recovery_required_at=now,
            recovered_at=now,
            updated_at=now,
        )
        _update_lifecycle(connection, current=state, updated=updated)
        _insert_transition(
            connection,
            run_id=run_id,
            transition_seq=updated.transition_seq,
            transition_id=transition_id,
            from_state=state.state,
            to_state=target_state,
            reason=effective_reason,
            event=event,
            actor_kind="recovery",
            actor_id=None,
            worker_id=principal.worker_id,
            requires_reconciliation=requires_reconciliation,
            created_at=now,
        )
        return LifecycleTransitionResult(
            record=updated,
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


__all__ = [
    "LIFECYCLE_EVENT_CREATED",
    "LIFECYCLE_EVENT_RECONCILIATION_REQUIRED",
    "LIFECYCLE_EVENT_RECOVERED",
    "LIFECYCLE_EVENT_TRANSITIONED",
    "LIFECYCLE_REASON_CODES",
    "LIFECYCLE_TABLE",
    "LIFECYCLE_TRANSITION_TABLE",
    "LifecycleTransitionEvent",
    "LifecycleTransitionResult",
    "RunLifecycleAlreadyExistsError",
    "RunLifecycleIdempotencyConflictError",
    "RunLifecycleNotFoundError",
    "RunLifecyclePersistenceError",
    "RunLifecycleReconciliationRequiredError",
    "RunLifecycleState",
    "RunLifecycleVersionConflictError",
    "apply_preparation_plan",
    "apply_run_lifecycle_transition",
    "cancel_run_lifecycle_state",
    "create_run_lifecycle_state",
    "get_run_lifecycle_state",
    "list_lifecycle_transition_events",
    "recover_interrupted_lifecycle",
]
