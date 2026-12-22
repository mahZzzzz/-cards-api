"""Agent Run claim, idempotency, and explicit stale-recovery contract.

This is the minimal non-executable C1d-1b persistence slice described in
``docs/adr/0005-agent-run-persistence-claim.md``. Claiming a Ready card creates
only a claim row and a sanitized audit event; it never mutates the card, starts
a worker, or authorizes execution. ``app.agent_runner`` remains the unchanged
disabled-by-default execution refusal boundary.
"""

from __future__ import annotations

from dataclasses import dataclass

import database
from app.agent_runs import repository
from app.security_logging import log_security_event


AGENT_RUN_STATE_CLAIMED = "claimed"
AGENT_RUN_STATE_EXPIRED = "expired"
AGENT_RUN_STATE_RELEASED = "released"

AGENT_RUN_STATES = frozenset(
    {
        AGENT_RUN_STATE_CLAIMED,
        AGENT_RUN_STATE_EXPIRED,
        AGENT_RUN_STATE_RELEASED,
    }
)

ACTOR_ROLES = frozenset({"admin", "member", "agent"})

_EVENT_ACCEPTED = "agent_run.claim.accepted"
_EVENT_REPLAYED = "agent_run.claim.replayed"
_EVENT_CONFLICT = "agent_run.claim.conflict"
_EVENT_REJECTED = "agent_run.claim.rejected"
_EVENT_RECOVERED = "agent_run.claim.recovered"

_REASON_CARD_NOT_READY = "card_not_ready"
_REASON_CARD_NOT_FOUND = "card_not_found"
_REASON_AGENT_IDENTITY_INVALID = "agent_identity_invalid"
_REASON_INVALID_REQUEST = "invalid_request"
_REASON_PERSISTENCE_FAILURE = "persistence_failure"
_REASON_RUN_NOT_FOUND = "run_not_found"
_REASON_ACTIVE_RUN_EXISTS = "active_run_exists"
_REASON_STALE_RECOVERY_REQUIRED = "stale_claim_recovery_required"
_REASON_IDEMPOTENCY_CONFLICT = "idempotency_key_conflict"
_REASON_LEASE_ACTIVE = "lease_active"
_REASON_FENCING_MISMATCH = "fencing_token_mismatch"
_REASON_CLAIM_NOT_ACTIVE = "claim_not_active"
_REASON_STALE_LEASE_EXPIRED = "stale_lease_expired"


@dataclass(frozen=True)
class AgentRunRecord:
    """One persisted Agent Run claim row."""

    run_id: int
    card_id: int
    agent_id: int
    requested_by: int
    idempotency_key: str
    claim_state: str
    fencing_token: int
    lease_expires_at: int
    heartbeat_at: int
    created_at: int
    updated_at: int


@dataclass(frozen=True)
class AgentRunClaim:
    """Result of a claim request: the run and whether it was newly created."""

    run: AgentRunRecord
    created: bool


class AgentRunError(Exception):
    """Base class for sanitized Agent Run domain errors."""

    reason = "agent_run_error"


class AgentRunValidationError(AgentRunError):
    """Malformed IDs, idempotency key, timestamps, or actor shape."""

    reason = _REASON_INVALID_REQUEST


class AgentRunCardNotFoundError(AgentRunError):
    """The referenced card does not exist."""

    reason = _REASON_CARD_NOT_FOUND


class AgentRunIneligibleCardError(AgentRunError):
    """The referenced card is not in the Ready status."""

    def __init__(
        self,
        message: str = "Card is not eligible for an agent run.",
        *,
        reason: str = _REASON_CARD_NOT_READY,
    ) -> None:
        super().__init__(message)
        self.reason = reason


class AgentRunAgentIdentityError(AgentRunError):
    """The agent_id is not an existing agent-role user."""

    reason = _REASON_AGENT_IDENTITY_INVALID


class AgentRunNotFoundError(AgentRunError):
    """The recovery target run does not exist."""

    reason = _REASON_RUN_NOT_FOUND


class AgentRunClaimConflictError(AgentRunError):
    """An active claim already exists for the card."""

    def __init__(
        self,
        message: str = "An active agent run claim already exists for this card.",
        *,
        card_id: int | None = None,
        active_run_id: int | None = None,
        reason: str = _REASON_ACTIVE_RUN_EXISTS,
    ) -> None:
        super().__init__(message)
        self.card_id = card_id
        self.active_run_id = active_run_id
        self.reason = reason


class AgentRunRecoveryRequiredError(AgentRunClaimConflictError):
    """The active claim lease expired and needs explicit recovery."""

    def __init__(
        self,
        *,
        card_id: int | None = None,
        active_run_id: int | None = None,
        message: str = (
            "The active agent run claim lease has expired and requires "
            "explicit recovery."
        ),
    ) -> None:
        super().__init__(
            message,
            card_id=card_id,
            active_run_id=active_run_id,
            reason=_REASON_STALE_RECOVERY_REQUIRED,
        )


class AgentRunIdempotencyConflictError(AgentRunError):
    """The idempotency key belongs to a different request fingerprint."""

    def __init__(
        self,
        message: str = (
            "The idempotency key is already bound to a different agent run "
            "request."
        ),
        *,
        existing_run_id: int | None = None,
        reason: str = _REASON_IDEMPOTENCY_CONFLICT,
    ) -> None:
        super().__init__(message)
        self.existing_run_id = existing_run_id
        self.reason = reason


class AgentRunRecoveryConflictError(AgentRunError):
    """Recovery failed compare-and-set or state validation."""

    def __init__(
        self,
        message: str = "The agent run claim cannot be recovered.",
        *,
        reason: str,
        run_id: int | None = None,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.run_id = run_id


class _UniqueClaimRace(Exception):
    """Internal marker for a database-level unique constraint backstop."""


def _is_positive_int(value) -> bool:
    return type(value) is int and value > 0


def _is_non_negative_int(value) -> bool:
    return type(value) is int and value >= 0


def _safe_id(value):
    return value if _is_positive_int(value) else None


def _validate_claim_inputs(
    *,
    card_id,
    agent_id,
    requested_by,
    idempotency_key,
    now,
    lease_expires_at,
) -> None:
    if not _is_positive_int(card_id):
        raise AgentRunValidationError("card_id must be a positive integer.")
    if not _is_positive_int(agent_id):
        raise AgentRunValidationError("agent_id must be a positive integer.")
    if not _is_positive_int(requested_by):
        raise AgentRunValidationError(
            "requested_by must be a positive integer."
        )
    if not isinstance(idempotency_key, str):
        raise AgentRunValidationError("idempotency_key must be text.")
    if not 1 <= len(idempotency_key) <= 128:
        raise AgentRunValidationError(
            "idempotency_key must be between 1 and 128 characters."
        )
    if not idempotency_key.strip():
        raise AgentRunValidationError("idempotency_key must not be blank.")
    if any(not character.isprintable() for character in idempotency_key):
        raise AgentRunValidationError(
            "idempotency_key must contain printable characters only."
        )
    if not _is_non_negative_int(now):
        raise AgentRunValidationError("now must be a non-negative integer.")
    if not _is_non_negative_int(lease_expires_at):
        raise AgentRunValidationError(
            "lease_expires_at must be a non-negative integer."
        )
    if lease_expires_at <= now:
        raise AgentRunValidationError(
            "lease_expires_at must be greater than now."
        )


def _validate_recovery_inputs(
    *,
    run_id,
    actor_id,
    actor_role,
    expected_fencing_token,
    now,
) -> None:
    if not _is_positive_int(run_id):
        raise AgentRunValidationError("run_id must be a positive integer.")
    if not _is_positive_int(actor_id):
        raise AgentRunValidationError("actor_id must be a positive integer.")
    if not isinstance(actor_role, str) or actor_role not in ACTOR_ROLES:
        raise AgentRunValidationError("actor_role must be a known role.")
    if not _is_positive_int(expected_fencing_token):
        raise AgentRunValidationError(
            "expected_fencing_token must be a positive integer."
        )
    if not _is_non_negative_int(now):
        raise AgentRunValidationError("now must be a non-negative integer.")


def _record_from_row(row) -> AgentRunRecord:
    data = dict(row)
    return AgentRunRecord(
        run_id=data["id"],
        card_id=data["card_id"],
        agent_id=data["agent_id"],
        requested_by=data["requested_by"],
        idempotency_key=data["idempotency_key"],
        claim_state=data["claim_state"],
        fencing_token=data["fencing_token"],
        lease_expires_at=data["lease_expires_at"],
        heartbeat_at=data["heartbeat_at"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
    )


def _emit(
    event: str,
    *,
    outcome: str,
    reason: str | None = None,
    run_id: int | None = None,
    card_id: int | None = None,
    agent_id: int | None = None,
    actor_id: int | None = None,
) -> None:
    metadata = {}

    if run_id is not None:
        metadata["run_id"] = run_id
    if card_id is not None:
        metadata["card_id"] = card_id
    if agent_id is not None:
        metadata["agent_id"] = agent_id
    if reason is not None:
        metadata["reason"] = reason

    actor = {"id": actor_id} if actor_id is not None else None
    log_security_event(
        event,
        outcome=outcome,
        actor=actor,
        **metadata,
    )


def claim_agent_run(
    *,
    card_id: int,
    agent_id: int,
    requested_by: int,
    idempotency_key: str,
    now: int,
    lease_expires_at: int,
) -> AgentRunClaim:
    """Atomically claim a Ready card for an agent or replay an exact retry.

    Validation happens before any database write. The claim, audit row, run ID,
    event ID, and fencing token share one transaction so a failure rolls all of
    them back. Conflicts and stale leases never mutate the card or run.
    """

    try:
        _validate_claim_inputs(
            card_id=card_id,
            agent_id=agent_id,
            requested_by=requested_by,
            idempotency_key=idempotency_key,
            now=now,
            lease_expires_at=lease_expires_at,
        )
    except AgentRunValidationError:
        _emit(
            _EVENT_REJECTED,
            outcome="failure",
            reason=_REASON_INVALID_REQUEST,
            card_id=_safe_id(card_id),
            agent_id=_safe_id(agent_id),
            actor_id=_safe_id(requested_by),
        )
        raise

    for attempt in (0, 1):
        connection = database.get_connection()

        try:
            try:
                with connection:
                    repository.begin_write(connection)

                    card = repository.select_card_for_update(connection, card_id)
                    if card is None:
                        raise AgentRunCardNotFoundError(
                            "The referenced card does not exist."
                        )

                    existing_row = repository.select_run_by_idempotency_key(
                        connection,
                        idempotency_key,
                    )

                    if existing_row is not None:
                        existing = _record_from_row(existing_row)
                        fingerprint = (
                            existing.card_id,
                            existing.agent_id,
                            existing.requested_by,
                        )

                        if fingerprint != (card_id, agent_id, requested_by):
                            raise AgentRunIdempotencyConflictError(
                                existing_run_id=existing.run_id,
                            )

                        event_id = repository.allocate_event_id(connection)
                        repository.insert_event(
                            connection,
                            event_id=event_id,
                            run_id=existing.run_id,
                            card_id=existing.card_id,
                            agent_id=existing.agent_id,
                            actor_id=requested_by,
                            event=_EVENT_REPLAYED,
                            outcome="success",
                            reason=None,
                            created_at=now,
                        )
                        kind = "replayed"
                        run = existing
                        created = False
                    else:
                        if card["status"] != "ready":
                            raise AgentRunIneligibleCardError()

                        user = repository.select_user(connection, agent_id)
                        if user is None or user["role"] != "agent":
                            raise AgentRunAgentIdentityError(
                                "agent_id must reference an existing agent "
                                "account."
                            )

                        active_row = repository.select_active_run_for_card(
                            connection,
                            card_id,
                        )

                        if active_row is not None:
                            active = _record_from_row(active_row)

                            if now < active.lease_expires_at:
                                raise AgentRunClaimConflictError(
                                    card_id=card_id,
                                    active_run_id=active.run_id,
                                )

                            raise AgentRunRecoveryRequiredError(
                                card_id=card_id,
                                active_run_id=active.run_id,
                            )

                        run_id = repository.allocate_run_id(connection)
                        fencing_token = repository.allocate_fencing_token(
                            connection
                        )
                        event_id = repository.allocate_event_id(connection)

                        try:
                            repository.insert_run(
                                connection,
                                run_id=run_id,
                                card_id=card_id,
                                agent_id=agent_id,
                                requested_by=requested_by,
                                idempotency_key=idempotency_key,
                                claim_state=AGENT_RUN_STATE_CLAIMED,
                                fencing_token=fencing_token,
                                lease_expires_at=lease_expires_at,
                                heartbeat_at=now,
                                created_at=now,
                                updated_at=now,
                            )
                        except Exception as error:
                            if database._is_unique_violation(error):
                                raise _UniqueClaimRace() from error
                            raise

                        repository.insert_event(
                            connection,
                            event_id=event_id,
                            run_id=run_id,
                            card_id=card_id,
                            agent_id=agent_id,
                            actor_id=requested_by,
                            event=_EVENT_ACCEPTED,
                            outcome="success",
                            reason=None,
                            created_at=now,
                        )

                        run = AgentRunRecord(
                            run_id=run_id,
                            card_id=card_id,
                            agent_id=agent_id,
                            requested_by=requested_by,
                            idempotency_key=idempotency_key,
                            claim_state=AGENT_RUN_STATE_CLAIMED,
                            fencing_token=fencing_token,
                            lease_expires_at=lease_expires_at,
                            heartbeat_at=now,
                            created_at=now,
                            updated_at=now,
                        )
                        kind = "accepted"
                        created = True
            except _UniqueClaimRace:
                if attempt == 0:
                    continue

                _emit(
                    _EVENT_CONFLICT,
                    outcome="failure",
                    reason=_REASON_ACTIVE_RUN_EXISTS,
                    card_id=card_id,
                    agent_id=agent_id,
                    actor_id=requested_by,
                )
                raise AgentRunClaimConflictError(
                    card_id=card_id,
                    active_run_id=None,
                ) from None
            except AgentRunClaimConflictError as error:
                _emit(
                    _EVENT_CONFLICT,
                    outcome="failure",
                    reason=error.reason,
                    run_id=error.active_run_id,
                    card_id=card_id,
                    agent_id=agent_id,
                    actor_id=requested_by,
                )
                raise
            except AgentRunIdempotencyConflictError as error:
                _emit(
                    _EVENT_CONFLICT,
                    outcome="failure",
                    reason=error.reason,
                    run_id=error.existing_run_id,
                    card_id=card_id,
                    agent_id=agent_id,
                    actor_id=requested_by,
                )
                raise
            except (
                AgentRunCardNotFoundError,
                AgentRunIneligibleCardError,
                AgentRunAgentIdentityError,
            ) as error:
                _emit(
                    _EVENT_REJECTED,
                    outcome="failure",
                    reason=error.reason,
                    card_id=card_id,
                    agent_id=agent_id,
                    actor_id=requested_by,
                )
                raise
            except Exception:
                _emit(
                    _EVENT_REJECTED,
                    outcome="failure",
                    reason=_REASON_PERSISTENCE_FAILURE,
                    card_id=card_id,
                    agent_id=agent_id,
                    actor_id=requested_by,
                )
                raise

            if kind == "accepted":
                _emit(
                    _EVENT_ACCEPTED,
                    outcome="success",
                    run_id=run.run_id,
                    card_id=card_id,
                    agent_id=agent_id,
                    actor_id=requested_by,
                )
            else:
                _emit(
                    _EVENT_REPLAYED,
                    outcome="success",
                    run_id=run.run_id,
                    card_id=card_id,
                    agent_id=agent_id,
                    actor_id=requested_by,
                )

            return AgentRunClaim(run=run, created=created)
        finally:
            connection.close()


def recover_stale_claim(
    *,
    run_id: int,
    actor_id: int,
    actor_role: str,
    expected_fencing_token: int,
    now: int,
) -> AgentRunRecord:
    """Explicitly expire one stale claim using a fencing compare-and-set.

    Recovery validates the actor shape only; it grants no role policy and never
    creates a replacement run or executes anything.
    """

    try:
        _validate_recovery_inputs(
            run_id=run_id,
            actor_id=actor_id,
            actor_role=actor_role,
            expected_fencing_token=expected_fencing_token,
            now=now,
        )
    except AgentRunValidationError:
        _emit(
            _EVENT_REJECTED,
            outcome="failure",
            reason=_REASON_INVALID_REQUEST,
            run_id=_safe_id(run_id),
            actor_id=_safe_id(actor_id),
        )
        raise

    connection = database.get_connection()

    try:
        try:
            with connection:
                repository.begin_write(connection)
                row = repository.select_run_by_id(
                    connection,
                    run_id,
                    for_update=True,
                )

                if row is None:
                    raise AgentRunNotFoundError(
                        "The referenced agent run does not exist."
                    )

                run = _record_from_row(row)

                if run.claim_state != AGENT_RUN_STATE_CLAIMED:
                    raise AgentRunRecoveryConflictError(
                        reason=_REASON_CLAIM_NOT_ACTIVE,
                        run_id=run.run_id,
                    )

                if expected_fencing_token != run.fencing_token:
                    raise AgentRunRecoveryConflictError(
                        reason=_REASON_FENCING_MISMATCH,
                        run_id=run.run_id,
                    )

                if now < run.lease_expires_at:
                    raise AgentRunRecoveryConflictError(
                        reason=_REASON_LEASE_ACTIVE,
                        run_id=run.run_id,
                    )

                updated_rows = repository.update_run_recovered(
                    connection,
                    run_id=run_id,
                    expected_fencing_token=expected_fencing_token,
                    now=now,
                )

                if updated_rows != 1:
                    raise AgentRunRecoveryConflictError(
                        reason=_REASON_CLAIM_NOT_ACTIVE,
                        run_id=run.run_id,
                    )

                event_id = repository.allocate_event_id(connection)
                repository.insert_event(
                    connection,
                    event_id=event_id,
                    run_id=run.run_id,
                    card_id=run.card_id,
                    agent_id=run.agent_id,
                    actor_id=actor_id,
                    event=_EVENT_RECOVERED,
                    outcome="success",
                    reason=_REASON_STALE_LEASE_EXPIRED,
                    created_at=now,
                )

                recovered = AgentRunRecord(
                    run_id=run.run_id,
                    card_id=run.card_id,
                    agent_id=run.agent_id,
                    requested_by=run.requested_by,
                    idempotency_key=run.idempotency_key,
                    claim_state=AGENT_RUN_STATE_EXPIRED,
                    fencing_token=run.fencing_token,
                    lease_expires_at=run.lease_expires_at,
                    heartbeat_at=run.heartbeat_at,
                    created_at=run.created_at,
                    updated_at=now,
                )
        except AgentRunNotFoundError:
            _emit(
                _EVENT_REJECTED,
                outcome="failure",
                reason=_REASON_RUN_NOT_FOUND,
                run_id=run_id,
                actor_id=actor_id,
            )
            raise
        except AgentRunRecoveryConflictError as error:
            _emit(
                _EVENT_CONFLICT,
                outcome="failure",
                reason=error.reason,
                run_id=error.run_id,
                actor_id=actor_id,
            )
            raise
        except Exception:
            _emit(
                _EVENT_REJECTED,
                outcome="failure",
                reason=_REASON_PERSISTENCE_FAILURE,
                run_id=_safe_id(run_id),
                actor_id=_safe_id(actor_id),
            )
            raise

        _emit(
            _EVENT_RECOVERED,
            outcome="success",
            reason=_REASON_STALE_LEASE_EXPIRED,
            run_id=recovered.run_id,
            card_id=recovered.card_id,
            agent_id=recovered.agent_id,
            actor_id=actor_id,
        )
        return recovered
    finally:
        connection.close()


def get_agent_run(run_id: int) -> AgentRunRecord | None:
    """Return one persisted run by ID, or None when it does not exist."""

    if not _is_positive_int(run_id):
        raise AgentRunValidationError("run_id must be a positive integer.")

    connection = database.get_connection()

    try:
        row = repository.select_run_by_id(connection, run_id)
    finally:
        connection.close()

    return _record_from_row(row) if row is not None else None


def list_agent_runs(*, card_id: int | None = None) -> list[AgentRunRecord]:
    """Return persisted runs, optionally filtered to one card, ordered by ID."""

    if card_id is not None and not _is_positive_int(card_id):
        raise AgentRunValidationError("card_id must be a positive integer.")

    connection = database.get_connection()

    try:
        rows = repository.list_runs(connection, card_id=card_id)
    finally:
        connection.close()

    return [_record_from_row(row) for row in rows]


__all__ = [
    "ACTOR_ROLES",
    "AGENT_RUN_STATES",
    "AGENT_RUN_STATE_CLAIMED",
    "AGENT_RUN_STATE_EXPIRED",
    "AGENT_RUN_STATE_RELEASED",
    "AgentRunAgentIdentityError",
    "AgentRunCardNotFoundError",
    "AgentRunClaim",
    "AgentRunClaimConflictError",
    "AgentRunError",
    "AgentRunIdempotencyConflictError",
    "AgentRunIneligibleCardError",
    "AgentRunNotFoundError",
    "AgentRunRecord",
    "AgentRunRecoveryConflictError",
    "AgentRunRecoveryRequiredError",
    "AgentRunValidationError",
    "claim_agent_run",
    "get_agent_run",
    "list_agent_runs",
    "recover_stale_claim",
]
