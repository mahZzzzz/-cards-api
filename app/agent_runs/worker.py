"""Non-executable Agent Worker selection and claiming contract (C2b).

This module implements the coordination boundary described in
``docs/adr/0006-agent-worker-selection-claim.md``: read-only bounded candidate
selection, fail-closed worker identity, and assignment-scoped atomic claiming
through the existing C1d persistence primitives, plus the pure C8b Worker
credential admission gate from
``docs/adr/0012-worker-trust-runtime-readiness.md``. It starts no worker, loop,
scheduler, dispatch, or execution, and ``app.agent_runner`` remains unchanged
and disabled by default.
"""

from __future__ import annotations

from dataclasses import dataclass

import database
from app.agent_runs import repository, trust
from app.agent_runs.service import (
    AGENT_RUN_STATE_CLAIMED,
    AgentRunClaim,
    AgentRunRecord,
)
from app.security_logging import log_security_event


DEFAULT_CANDIDATE_LIMIT = 20
MAX_CANDIDATE_LIMIT = 100

_MAX_WORKER_ID_LENGTH = 128

_EVENT_ACCEPTED = "agent_run.claim.accepted"
_EVENT_REPLAYED = "agent_run.claim.replayed"
_EVENT_CONFLICT = "agent_run.claim.conflict"
_EVENT_REJECTED = "agent_run.claim.rejected"

_REASON_INVALID_REQUEST = "invalid_request"
_REASON_WORKER_IDENTITY_UNAVAILABLE = "worker_identity_unavailable"
_REASON_WORKER_FORBIDDEN = "worker_forbidden"
_REASON_CARD_NOT_FOUND = "card_not_found"
_REASON_CARD_NOT_READY = "card_not_ready"
_REASON_CARD_ASSIGNMENT_MISSING = "card_assignment_missing"
_REASON_CARD_ASSIGNMENT_MISMATCH = "card_assignment_mismatch"
_REASON_AGENT_IDENTITY_INVALID = "agent_identity_invalid"
_REASON_ACTIVE_RUN_EXISTS = "active_run_exists"
_REASON_STALE_RECOVERY_REQUIRED = "stale_claim_recovery_required"
_REASON_IDEMPOTENCY_CONFLICT = "idempotency_key_conflict"
_REASON_PERSISTENCE_FAILURE = "persistence_failure"

_ADMISSION_CREDENTIAL_REASONS = frozenset(
    {
        trust.REASON_INVALID_CREDENTIAL,
        trust.REASON_EXPIRED_CREDENTIAL,
        trust.REASON_REVOKED_CREDENTIAL,
        trust.REASON_INSUFFICIENT_SCOPE,
    }
)
_AUTHORIZATION_REASONS = frozenset(
    {
        _REASON_WORKER_FORBIDDEN,
        _REASON_INVALID_REQUEST,
        *_ADMISSION_CREDENTIAL_REASONS,
    }
)


class AgentWorkerError(Exception):
    """Base class for sanitized Agent Worker domain errors."""

    reason = "agent_worker_error"


class AgentWorkerValidationError(AgentWorkerError):
    """Malformed worker ID, limit, claim IDs, key, or timestamps."""

    reason = _REASON_INVALID_REQUEST


class AgentWorkerIdentityUnavailableError(AgentWorkerError):
    """No approved Worker service identity mechanism is available."""

    reason = _REASON_WORKER_IDENTITY_UNAVAILABLE


class AgentWorkerAuthorizationError(AgentWorkerError):
    """The caller is not an authenticated Worker principal."""

    reason = _REASON_WORKER_FORBIDDEN

    def __init__(
        self,
        message: str = "An authenticated Worker principal is required.",
        *,
        reason: str = _REASON_WORKER_FORBIDDEN,
    ) -> None:
        super().__init__(message)
        self.reason = (
            reason
            if reason in _AUTHORIZATION_REASONS
            else _REASON_WORKER_FORBIDDEN
        )


class AgentWorkerCardEligibilityError(AgentWorkerError):
    """The card or its identity-linked assignee is not worker-eligible."""

    def __init__(
        self,
        reason: str = _REASON_CARD_NOT_FOUND,
        message: str = "The card is not eligible for a worker claim.",
    ) -> None:
        super().__init__(message)
        self.reason = reason


class AgentWorkerClaimConflictError(AgentWorkerError):
    """An active claim already exists for the card."""

    def __init__(
        self,
        message: str = (
            "An active worker claim already exists for this card."
        ),
        *,
        card_id: int | None = None,
        active_run_id: int | None = None,
        reason: str = _REASON_ACTIVE_RUN_EXISTS,
    ) -> None:
        super().__init__(message)
        self.card_id = card_id
        self.active_run_id = active_run_id
        self.reason = reason


class AgentWorkerRecoveryRequiredError(AgentWorkerClaimConflictError):
    """The active claim lease is expired and requires explicit recovery."""

    def __init__(
        self,
        message: str = (
            "The active worker claim lease has expired and requires "
            "explicit recovery."
        ),
        *,
        card_id: int | None = None,
        active_run_id: int | None = None,
    ) -> None:
        super().__init__(
            message,
            card_id=card_id,
            active_run_id=active_run_id,
            reason=_REASON_STALE_RECOVERY_REQUIRED,
        )


class AgentWorkerIdempotencyConflictError(AgentWorkerError):
    """The idempotency key is bound to a different request fingerprint."""

    def __init__(
        self,
        message: str = (
            "The idempotency key is already bound to a different worker "
            "claim request."
        ),
        *,
        existing_run_id: int | None = None,
        reason: str = _REASON_IDEMPOTENCY_CONFLICT,
    ) -> None:
        super().__init__(message)
        self.existing_run_id = existing_run_id
        self.reason = reason


def _is_valid_worker_id(value) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= _MAX_WORKER_ID_LENGTH
        and bool(value.strip())
        and all(character.isprintable() for character in value)
    )


def _is_safe_admission_text(value) -> bool:
    if type(value) is not str:
        return False
    try:
        value.encode("utf-8")
    except Exception:
        return False
    return True


def _is_safe_admission_scope_set(value) -> bool:
    return (
        type(value) is frozenset
        and bool(value)
        and all(
            type(scope) is str and scope in trust.WORKER_SCOPES
            for scope in value
        )
    )


def _is_safe_presented_credential(credential) -> bool:
    if type(credential) is not trust.WorkerCredential:
        return False
    try:
        credential_id = getattr(credential, "credential_id", None)
        secret = getattr(credential, "secret", None)
        worker_id = getattr(credential, "worker_id", None)
        scopes = getattr(credential, "scopes", None)
        issued_at = getattr(credential, "issued_at", None)
        expires_at = getattr(credential, "expires_at", None)
        generation = getattr(credential, "generation", None)
        authority_id = getattr(credential, "authority_id", None)
    except Exception:
        return False
    return (
        _is_safe_admission_text(credential_id)
        and _is_valid_worker_id(credential_id)
        and _is_safe_admission_text(secret)
        and _is_safe_admission_text(worker_id)
        and _is_valid_worker_id(worker_id)
        and _is_safe_admission_scope_set(scopes)
        and _is_non_negative_int(issued_at)
        and _is_non_negative_int(expires_at)
        and _is_positive_int(generation)
        and _is_safe_admission_text(authority_id)
    )


def _is_valid_admitted_principal(
    *,
    authority,
    principal,
    credential,
    now,
) -> bool:
    if type(principal) is not trust.WorkerPrincipal:
        return False
    if type(credential) is not trust.WorkerCredential:
        return False
    try:
        worker_id = getattr(principal, "worker_id", None)
        scopes = getattr(principal, "scopes", None)
        credential_id = getattr(principal, "credential_id", None)
        issued_at = getattr(principal, "issued_at", None)
        expires_at = getattr(principal, "expires_at", None)
        generation = getattr(principal, "generation", None)
        presented_credential_id = getattr(credential, "credential_id", None)
        records = getattr(authority, "_records", None)
    except Exception:
        return False
    if not (
        _is_safe_admission_text(worker_id)
        and _is_valid_worker_id(worker_id)
        and _is_safe_admission_scope_set(scopes)
        and _is_safe_admission_text(credential_id)
        and _is_valid_worker_id(credential_id)
        and _is_non_negative_int(issued_at)
        and _is_non_negative_int(expires_at)
        and _is_positive_int(generation)
        and issued_at <= now < expires_at
        and credential_id == presented_credential_id
    ):
        return False
    if type(records) is not dict:
        return False
    record = records.get(credential_id)
    if record is None:
        return False
    try:
        return (
            getattr(record, "worker_id", None) == worker_id
            and getattr(record, "scopes", None) == scopes
            and getattr(record, "issued_at", None) == issued_at
            and getattr(record, "expires_at", None) == expires_at
            and getattr(record, "generation", None) == generation
        )
    except Exception:
        return False


@dataclass(frozen=True)
class WorkerPrincipal:
    """Authenticated Worker service identity, distinct from any users row.

    Direct construction is an in-process composition/test seam only; it is
    never populated from request data and is not an externally reachable
    authentication path.
    """

    worker_id: str

    def __post_init__(self) -> None:
        if not _is_valid_worker_id(self.worker_id):
            raise AgentWorkerValidationError(
                "worker_id must be a non-empty bounded printable string."
            )


@dataclass(frozen=True)
class ReadyCandidate:
    """One eligible Ready card and its identity-linked agent assignee."""

    card_id: int
    agent_id: int


class _UniqueWorkerClaimRace(Exception):
    """Internal marker for a database unique-constraint backstop."""


def _is_positive_int(value) -> bool:
    return type(value) is int and value > 0


def _is_non_negative_int(value) -> bool:
    return type(value) is int and value >= 0


def _safe_id(value):
    return value if _is_positive_int(value) else None


def _require_worker(worker) -> None:
    if type(worker) is not WorkerPrincipal or not _is_valid_worker_id(
        getattr(worker, "worker_id", None)
    ):
        raise AgentWorkerAuthorizationError(
            "An authenticated Worker principal is required."
        )


def _validate_limit(limit) -> None:
    if type(limit) is not int or not 1 <= limit <= MAX_CANDIDATE_LIMIT:
        raise AgentWorkerValidationError(
            "limit must be an integer between 1 and "
            f"{MAX_CANDIDATE_LIMIT}."
        )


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
        raise AgentWorkerValidationError(
            "card_id must be a positive integer."
        )
    if not _is_positive_int(agent_id):
        raise AgentWorkerValidationError(
            "agent_id must be a positive integer."
        )
    if not _is_positive_int(requested_by):
        raise AgentWorkerValidationError(
            "requested_by must be a positive integer."
        )
    if not isinstance(idempotency_key, str):
        raise AgentWorkerValidationError("idempotency_key must be text.")
    if not 1 <= len(idempotency_key) <= 128:
        raise AgentWorkerValidationError(
            "idempotency_key must be between 1 and 128 characters."
        )
    if not idempotency_key.strip():
        raise AgentWorkerValidationError(
            "idempotency_key must not be blank."
        )
    if any(not character.isprintable() for character in idempotency_key):
        raise AgentWorkerValidationError(
            "idempotency_key must contain printable characters only."
        )
    if not _is_non_negative_int(now):
        raise AgentWorkerValidationError(
            "now must be a non-negative integer."
        )
    if not _is_non_negative_int(lease_expires_at):
        raise AgentWorkerValidationError(
            "lease_expires_at must be a non-negative integer."
        )
    if lease_expires_at <= now:
        raise AgentWorkerValidationError(
            "lease_expires_at must be greater than now."
        )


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


def admit_worker_credential(
    *,
    authority,
    credential,
    required_scope,
    now,
    expected_worker_id=None,
) -> trust.WorkerPrincipal:
    """Verify a Worker credential and return only a sealed Worker principal.

    This is a pure, non-executable admission gate. It requires an explicitly
    supplied, exact :class:`trust.WorkerIdentityAuthority`, delegates all
    credential verification to that authority, and fails closed with fixed
    sanitized reasons. It never returns the directly constructible
    :class:`worker.WorkerPrincipal` or creates any state.
    """

    if type(authority) is not trust.WorkerIdentityAuthority:
        raise AgentWorkerAuthorizationError(
            "A trusted Worker identity authority is required.",
            reason=_REASON_INVALID_REQUEST,
        )
    if (
        not isinstance(required_scope, str)
        or required_scope not in trust.WORKER_SCOPES
    ):
        raise AgentWorkerValidationError(
            "required_scope must be a known Worker scope."
        )
    if not _is_non_negative_int(now):
        raise AgentWorkerValidationError(
            "now must be a non-negative integer."
        )
    if expected_worker_id is not None and not _is_valid_worker_id(
        expected_worker_id
    ):
        raise AgentWorkerValidationError(
            "expected_worker_id must be a non-empty bounded printable string."
        )

    if type(credential) is trust.WorkerCredential and not (
        _is_safe_presented_credential(credential)
    ):
        raise AgentWorkerAuthorizationError(
            "Worker credential verification failed.",
            reason=trust.REASON_INVALID_CREDENTIAL,
        )

    verification_failure = None
    principal = None
    try:
        principal = authority.verify_credential(
            credential=credential,
            required_scope=required_scope,
            now=now,
        )
    except trust.WorkerTrustError as error:
        reason = getattr(error, "reason", None)
        verification_failure = (
            reason
            if type(reason) is str
            else trust.REASON_INVALID_CREDENTIAL
        )
    except Exception:
        verification_failure = trust.REASON_INVALID_CREDENTIAL

    if verification_failure is not None:
        if verification_failure in _ADMISSION_CREDENTIAL_REASONS:
            raise AgentWorkerAuthorizationError(
                "Worker credential verification failed.",
                reason=verification_failure,
            ) from None
        raise AgentWorkerValidationError(
            "Worker credential verification context is invalid."
        ) from None

    if not _is_valid_admitted_principal(
        authority=authority,
        principal=principal,
        credential=credential,
        now=now,
    ):
        raise AgentWorkerAuthorizationError(
            "Worker credential verification failed.",
            reason=trust.REASON_INVALID_CREDENTIAL,
        )
    if required_scope not in principal.scopes:
        raise AgentWorkerAuthorizationError(
            "Worker credential does not grant the required scope.",
            reason=trust.REASON_INSUFFICIENT_SCOPE,
        )
    if (
        expected_worker_id is not None
        and principal.worker_id != expected_worker_id
    ):
        raise AgentWorkerAuthorizationError(
            "Worker credential does not match the expected Worker identity.",
            reason=trust.REASON_INVALID_CREDENTIAL,
        )
    return principal


def resolve_worker_principal(*, credential=None) -> WorkerPrincipal:
    """Fail closed until an approved Worker service identity exists.

    Every supplied credential shape is rejected without creating users,
    sessions, credentials, or any other state.
    """

    raise AgentWorkerIdentityUnavailableError(
        "Worker service identity is not available."
    )


def select_ready_candidates(
    *,
    worker: WorkerPrincipal,
    limit: int = DEFAULT_CANDIDATE_LIMIT,
) -> list[ReadyCandidate]:
    """Return bounded, deterministic Ready-card candidates without writes."""

    _require_worker(worker)
    _validate_limit(limit)

    connection = database.get_connection()

    try:
        rows = repository.select_ready_candidates(connection, limit)
    finally:
        connection.close()

    return [
        ReadyCandidate(card_id=row["card_id"], agent_id=row["agent_id"])
        for row in rows
    ]


def _append_replay_event(
    *,
    run: AgentRunRecord,
    requested_by: int,
    now: int,
) -> None:
    connection = database.get_connection()

    try:
        with connection:
            repository.begin_write(connection)
            event_id = repository.allocate_event_id(connection)
            repository.insert_event(
                connection,
                event_id=event_id,
                run_id=run.run_id,
                card_id=run.card_id,
                agent_id=run.agent_id,
                actor_id=requested_by,
                event=_EVENT_REPLAYED,
                outcome="success",
                reason=None,
                created_at=now,
            )
    finally:
        connection.close()


def _finish_worker_claim_race(
    *,
    card_id: int,
    agent_id: int,
    requested_by: int,
    idempotency_key: str,
    now: int,
) -> AgentRunClaim:
    connection = database.get_connection()

    try:
        existing_row = repository.select_run_by_idempotency_key(
            connection,
            idempotency_key,
        )
        active_row = repository.select_active_run_for_card(
            connection,
            card_id,
        )
    finally:
        connection.close()

    if existing_row is not None:
        existing = _record_from_row(existing_row)
        if (
            existing.card_id,
            existing.agent_id,
            existing.requested_by,
        ) != (card_id, agent_id, requested_by):
            error = AgentWorkerIdempotencyConflictError(
                existing_run_id=existing.run_id,
            )
            _emit(
                _EVENT_CONFLICT,
                outcome="failure",
                reason=error.reason,
                run_id=existing.run_id,
                card_id=card_id,
                agent_id=agent_id,
                actor_id=requested_by,
            )
            raise error

        _append_replay_event(
            run=existing,
            requested_by=requested_by,
            now=now,
        )
        _emit(
            _EVENT_REPLAYED,
            outcome="success",
            run_id=existing.run_id,
            card_id=existing.card_id,
            agent_id=existing.agent_id,
            actor_id=requested_by,
        )
        return AgentRunClaim(run=existing, created=False)

    if active_row is not None:
        active = _record_from_row(active_row)

        if now < active.lease_expires_at:
            error = AgentWorkerClaimConflictError(
                card_id=card_id,
                active_run_id=active.run_id,
            )
        else:
            error = AgentWorkerRecoveryRequiredError(
                card_id=card_id,
                active_run_id=active.run_id,
            )

        _emit(
            _EVENT_CONFLICT,
            outcome="failure",
            reason=error.reason,
            run_id=error.active_run_id,
            card_id=card_id,
            agent_id=agent_id,
            actor_id=requested_by,
        )
        raise error

    error = AgentWorkerClaimConflictError(
        card_id=card_id,
        active_run_id=None,
    )
    _emit(
        _EVENT_CONFLICT,
        outcome="failure",
        reason=error.reason,
        card_id=card_id,
        agent_id=agent_id,
        actor_id=requested_by,
    )
    raise error


def claim_worker_card(
    *,
    worker: WorkerPrincipal,
    card_id: int,
    agent_id: int,
    requested_by: int,
    idempotency_key: str,
    now: int,
    lease_expires_at: int,
) -> AgentRunClaim:
    """Atomically claim one Ready card assigned to the target agent.

    Worker authorization and input validation happen before any database
    access. Card status, identity-linked assignment, assignee role, and active
    claim state are revalidated inside the same write transaction that inserts
    the run and sanitized audit row.
    """

    if type(worker) is not WorkerPrincipal or not _is_valid_worker_id(
        getattr(worker, "worker_id", None)
    ):
        _emit(
            _EVENT_REJECTED,
            outcome="failure",
            reason=_REASON_WORKER_FORBIDDEN,
            card_id=_safe_id(card_id),
            agent_id=_safe_id(agent_id),
            actor_id=_safe_id(requested_by),
        )
        raise AgentWorkerAuthorizationError(
            "An authenticated Worker principal is required."
        )

    try:
        _validate_claim_inputs(
            card_id=card_id,
            agent_id=agent_id,
            requested_by=requested_by,
            idempotency_key=idempotency_key,
            now=now,
            lease_expires_at=lease_expires_at,
        )
    except AgentWorkerValidationError:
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

                    card = repository.select_card_for_worker_update(
                        connection,
                        card_id,
                    )
                    if card is None:
                        raise AgentWorkerCardEligibilityError(
                            _REASON_CARD_NOT_FOUND,
                            "The referenced card does not exist.",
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

                        if fingerprint != (
                            card_id,
                            agent_id,
                            requested_by,
                        ):
                            raise AgentWorkerIdempotencyConflictError(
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
                            raise AgentWorkerCardEligibilityError(
                                _REASON_CARD_NOT_READY,
                                "The card is not in the Ready status.",
                            )

                        assignee_id = card.get("assignee_id")
                        if assignee_id is None:
                            raise AgentWorkerCardEligibilityError(
                                _REASON_CARD_ASSIGNMENT_MISSING,
                                "The card has no identity-linked assignee.",
                            )
                        if assignee_id != agent_id:
                            raise AgentWorkerCardEligibilityError(
                                _REASON_CARD_ASSIGNMENT_MISMATCH,
                                "The card is assigned to a different agent.",
                            )

                        user = repository.select_user(connection, agent_id)
                        if user is None or user["role"] != "agent":
                            raise AgentWorkerCardEligibilityError(
                                _REASON_AGENT_IDENTITY_INVALID,
                                "agent_id must reference an existing agent "
                                "account.",
                            )

                        active_row = repository.select_active_run_for_card(
                            connection,
                            card_id,
                        )
                        if active_row is not None:
                            active = _record_from_row(active_row)

                            if now < active.lease_expires_at:
                                raise AgentWorkerClaimConflictError(
                                    card_id=card_id,
                                    active_run_id=active.run_id,
                                )

                            raise AgentWorkerRecoveryRequiredError(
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
                                raise _UniqueWorkerClaimRace() from error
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
            except _UniqueWorkerClaimRace:
                if attempt == 0:
                    continue
            except AgentWorkerClaimConflictError as error:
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
            except AgentWorkerIdempotencyConflictError as error:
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
            except AgentWorkerCardEligibilityError as error:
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
            else:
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

    return _finish_worker_claim_race(
        card_id=card_id,
        agent_id=agent_id,
        requested_by=requested_by,
        idempotency_key=idempotency_key,
        now=now,
    )


__all__ = [
    "admit_worker_credential",
    "AgentWorkerAuthorizationError",
    "AgentWorkerCardEligibilityError",
    "AgentWorkerClaimConflictError",
    "AgentWorkerError",
    "AgentWorkerIdempotencyConflictError",
    "AgentWorkerIdentityUnavailableError",
    "AgentWorkerRecoveryRequiredError",
    "AgentWorkerValidationError",
    "DEFAULT_CANDIDATE_LIMIT",
    "MAX_CANDIDATE_LIMIT",
    "ReadyCandidate",
    "WorkerPrincipal",
    "claim_worker_card",
    "resolve_worker_principal",
    "select_ready_candidates",
]
