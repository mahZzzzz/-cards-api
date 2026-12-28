"""Durable Agent operation intent and reconciliation persistence (C6b).

Implements the additive, non-executable operation-intent boundary described in
``docs/adr/0010-agent-operation-intent-reconciliation.md``. It records
operation intent, durable pre-dispatch markers, conservative ambiguity, human
escalation, and sealed evidence-based reconciliation using the existing claim,
trust, isolation, and lifecycle contracts.

This module never dispatches an operation or performs an external side effect:
no worker loop, dispatcher, queue, container, Docker/Git command, subprocess,
network request, LLM call, or execution adapter is started here. A committed
dispatch marker only records that a future dispatcher may begin an effect.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass

import database
from app.agent_runs import isolation, lifecycle, repository, trust
from app.sql import backend_for, execute as execute_sql


INTENT_TABLE = "agent_run_operation_intents"
AUDIT_TABLE = "agent_run_operation_intent_events"

FINGERPRINT_VERSION = "sha256-v1"

OPERATION_INTENT_STATE_RECORDED = "recorded_not_dispatched"
OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED = "side_effect_may_have_started"
OPERATION_INTENT_STATE_CONFIRMED_SUCCEEDED = "confirmed_succeeded"
OPERATION_INTENT_STATE_CONFIRMED_FAILED = "confirmed_failed"
OPERATION_INTENT_STATE_AMBIGUOUS = "ambiguous"
OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED = "requires_reconciliation"

OPERATION_INTENT_STATES = frozenset(
    {
        OPERATION_INTENT_STATE_RECORDED,
        OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED,
        OPERATION_INTENT_STATE_CONFIRMED_SUCCEEDED,
        OPERATION_INTENT_STATE_CONFIRMED_FAILED,
        OPERATION_INTENT_STATE_AMBIGUOUS,
        OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED,
    }
)

TERMINAL_OPERATION_INTENT_STATES = frozenset(
    {
        OPERATION_INTENT_STATE_CONFIRMED_SUCCEEDED,
        OPERATION_INTENT_STATE_CONFIRMED_FAILED,
    }
)

# States that may represent an external effect whose outcome is unresolved.
# ``side_effect_may_have_started`` is included conservatively: the external
# effect may already have occurred even before an ambiguity is recorded.
# ``recorded_not_dispatched`` and terminal states are provably effect-free or
# resolved and therefore do not block a new intent.
UNRESOLVED_OPERATION_INTENT_STATES = frozenset(
    {
        OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED,
        OPERATION_INTENT_STATE_AMBIGUOUS,
        OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED,
    }
)

OPERATION_EVENT_CREATED = "agent_operation.intent.created"
OPERATION_EVENT_DISPATCH_STARTED = "agent_operation.dispatch.started"
OPERATION_EVENT_OUTCOME_RECORDED = "agent_operation.outcome.recorded"
OPERATION_EVENT_RECONCILIATION_REQUIRED = (
    "agent_operation.reconciliation.required"
)
OPERATION_EVENT_RECONCILED = "agent_operation.reconciled"

OPERATION_AUDIT_EVENTS = frozenset(
    {
        OPERATION_EVENT_CREATED,
        OPERATION_EVENT_DISPATCH_STARTED,
        OPERATION_EVENT_OUTCOME_RECORDED,
        OPERATION_EVENT_RECONCILIATION_REQUIRED,
        OPERATION_EVENT_RECONCILED,
    }
)

OPERATION_CLASSES = {
    "prepare_isolation": "locally_isolated_prep",
    "run_tests": "locally_isolated_prep",
    "commit_branch": "locally_isolated_prep",
    "run_agent": "potentially_irreversible_external",
    "push_branch": "potentially_irreversible_external",
    "create_pull_request": "potentially_irreversible_external",
    "cleanup": "cleanup",
}

OPERATION_SCOPES = {
    "prepare_isolation": "run.prepare",
    "run_tests": "run.execute",
    "commit_branch": "run.execute",
    "run_agent": "run.execute",
    "push_branch": "run.execute",
    "create_pull_request": "run.execute",
    "cleanup": "run.cleanup",
}

REASON_CODES = frozenset(
    {
        "intent_created",
        "dispatch_started",
        "provider_ack_success",
        "provider_ack_failed",
        "response_lost",
        "provider_timeout",
        "connection_lost",
        "worker_interrupted",
        "lease_expired",
        "reconciliation_required",
        "reconciliation_unavailable",
        "read_only_evidence",
        "human_review_confirmed",
        "human_review_rejected",
        "cancelled_before_dispatch",
        "untrusted_evidence",
    }
)

_MAX_TEXT_LENGTH = 128
_MAX_STRING_VALUE_LENGTH = 256
_MAX_PARAMETER_BYTES = 1024
_MAX_METADATA_BYTES = 1024
_MAX_CLEANUP_STEPS = 32
_MAX_PLAN_JSON_BYTES = 4096

_HEX_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")

_ALLOWED_PARAMETER_KEYS = frozenset(
    {
        "branch_name",
        "base_commit",
        "change_status",
        "tests_passed",
        "container_image_digest",
        "image_digest",
        "model_id",
        "max_turns",
        "max_budget_units",
        "wall_clock_seconds",
        "cpu_seconds",
        "memory_bytes",
        "workspace_disk_bytes",
        "max_stdout_bytes",
        "max_stderr_bytes",
        "max_processes",
        "max_open_files",
        "timeout_seconds",
        "budget_units",
        "cleanup_steps",
        "cleanup_step_names",
    }
)

_SENSITIVE_KEYS = frozenset(
    {
        "prompt",
        "prompts",
        "instructions",
        "command",
        "commands",
        "card_text",
        "card_title",
        "title",
        "description",
        "payload",
        "secret",
        "secrets",
        "token",
        "tokens",
        "password",
        "password_hash",
        "token_hash",
        "credential",
        "credentials",
        "raw_credential",
        "output",
        "stdout",
        "stderr",
        "raw_output",
        "raw_external_output",
        "diff",
        "patch",
    }
)

ALLOWED_RECONCILIATION_METADATA_KEYS = frozenset(
    {"source_kind", "http_status", "observed_at", "reviewer_id"}
)

_READ_ONLY_SOURCE_KINDS = frozenset(
    {"provider_read_only_api", "git_remote_ref_query"}
)
_HUMAN_REVIEW_SOURCE_KIND = "human_review"
_CONFIRMED_OUTCOMES = frozenset(
    {
        OPERATION_INTENT_STATE_CONFIRMED_SUCCEEDED,
        OPERATION_INTENT_STATE_CONFIRMED_FAILED,
    }
)

_INTENT_COLUMNS = (
    "operation_id, run_id, operation_type, idempotency_key, "
    "fingerprint_version, request_fingerprint, worker_id, fencing_token, "
    "lifecycle_version, state, version, external_operation_id, "
    "reconciliation_reason, reconciliation_metadata, dispatch_started_at, "
    "completed_at, created_at, updated_at"
)

_AUDIT_COLUMNS = (
    "operation_id, event_seq, event_id, event, from_state, to_state, reason, "
    "actor_kind, actor_id, worker_id, fencing_token, lifecycle_version, "
    "version, external_operation_id, metadata, created_at"
)

_RUN_COLUMNS = (
    "id, card_id, agent_id, requested_by, idempotency_key, claim_state, "
    "fencing_token, lease_expires_at, heartbeat_at, created_at, updated_at"
)

_LIFECYCLE_COLUMNS = (
    "run_id, card_id, agent_id, worker_id, fencing_token, state, "
    "transition_seq, last_transition_id, last_reason, "
    "requires_reconciliation, recovery_required_at, recovered_at, "
    "created_at, updated_at"
)


# ---------------------------------------------------------------------------
# Sanitized errors
# ---------------------------------------------------------------------------


class OperationIntentError(Exception):
    """Base sanitized operation-intent failure with a fixed reason code."""

    reason = "invalid_request"

    def __init__(self, reason: str | None = None, message: str | None = None):
        resolved = reason or type(self).reason
        super().__init__(message or resolved)
        self.reason = resolved


class OperationIntentValidationError(OperationIntentError):
    reason = "invalid_request"


class OperationIntentAuthorizationError(OperationIntentError):
    reason = "invalid_credential"


class OperationIntentPolicyError(OperationIntentError):
    reason = "invalid_transition"


class OperationIntentPersistenceError(OperationIntentError):
    reason = "persistence_failure"


class OperationIntentConflictError(OperationIntentError):
    reason = "idempotency_conflict"


class OperationIntentNotFoundError(OperationIntentError):
    reason = "operation_not_found"


class OperationIntentVersionConflictError(OperationIntentError):
    reason = "operation_version_conflict"


class OperationIntentReconciliationRequiredError(OperationIntentError):
    reason = "reconciliation_required"


class OperationIntentMetadataError(OperationIntentError):
    reason = "sensitive_metadata"


class OperationIntentEvidenceError(OperationIntentError):
    reason = "untrusted_evidence"


# ---------------------------------------------------------------------------
# Frozen records and sealed evidence
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class OperationIntentRecord:
    """One persisted operation-intent row with decoded sanitized metadata."""

    operation_id: str
    run_id: int
    operation_type: str
    idempotency_key: str
    fingerprint_version: str
    request_fingerprint: str
    worker_id: str
    fencing_token: int
    lifecycle_version: int
    state: str
    version: int
    external_operation_id: str | None
    reconciliation_reason: str | None
    reconciliation_metadata: dict[str, object]
    dispatch_started_at: int | None
    completed_at: int | None
    created_at: int
    updated_at: int


@dataclass(frozen=True)
class OperationIntentResult:
    """Result of a mutation request; replay returns the committed record."""

    record: OperationIntentRecord
    applied: bool
    replayed: bool


@dataclass(frozen=True)
class OperationIntentAuditEvent:
    """One append-only sanitized operation-intent audit row."""

    operation_id: str
    event_seq: int
    event_id: str | None
    event: str
    from_state: str | None
    to_state: str
    reason: str | None
    actor_kind: str
    actor_id: int | None
    worker_id: str | None
    fencing_token: int | None
    lifecycle_version: int | None
    version: int
    external_operation_id: str | None
    metadata: dict[str, object]
    created_at: int


_EVIDENCE_MINT_TOKEN = object()


class VerifiedOperationEvidence:
    """Sealed evidence minted only by :class:`ReconciliationEvidenceAuthority`.

    Direct construction is forbidden; callers must obtain evidence from the
    authority's read-only or human-review verification methods.
    """

    __slots__ = (
        "_mint_token",
        "source_kind",
        "operation_id",
        "run_id",
        "operation_type",
        "request_fingerprint",
        "external_operation_id",
        "observed_outcome",
        "observed_at",
        "reviewer_id",
    )

    def __init__(self, *args, **kwargs) -> None:
        raise OperationIntentEvidenceError(
            "untrusted_evidence",
            "Verified operation evidence cannot be constructed directly.",
        )

    @classmethod
    def _mint(
        cls,
        *,
        token,
        source_kind: str,
        operation_id: str,
        run_id: int,
        operation_type: str,
        request_fingerprint: str,
        external_operation_id: str,
        observed_outcome: str,
        observed_at: int,
        reviewer_id: int | None,
    ) -> "VerifiedOperationEvidence":
        if token is not _EVIDENCE_MINT_TOKEN:
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Verified operation evidence cannot be constructed directly.",
            )
        evidence = object.__new__(cls)
        values = {
            "_mint_token": token,
            "source_kind": source_kind,
            "operation_id": operation_id,
            "run_id": run_id,
            "operation_type": operation_type,
            "request_fingerprint": request_fingerprint,
            "external_operation_id": external_operation_id,
            "observed_outcome": observed_outcome,
            "observed_at": observed_at,
            "reviewer_id": reviewer_id,
        }
        for name, value in values.items():
            object.__setattr__(evidence, name, value)
        return evidence

    def __setattr__(self, name, value) -> None:
        raise AttributeError("VerifiedOperationEvidence is immutable.")

    def __delattr__(self, name) -> None:
        raise AttributeError("VerifiedOperationEvidence is immutable.")

    def __repr__(self) -> str:
        return (
            "VerifiedOperationEvidence("
            f"source_kind={self.source_kind!r}, "
            f"operation_id={self.operation_id!r}, "
            f"run_id={self.run_id!r}, "
            f"observed_outcome={self.observed_outcome!r}, "
            f"external_operation_id={self.external_operation_id!r})"
        )


class ReconciliationEvidenceAuthority:
    """Pure deterministic verifier for read-only or human reconciliation."""

    def __init__(self, max_age_seconds: int) -> None:
        if (
            type(max_age_seconds) is not int
            or max_age_seconds <= 0
            or max_age_seconds > 365 * 24 * 60 * 60
        ):
            raise OperationIntentValidationError(
                "invalid_request",
                "max_age_seconds must be a positive bounded integer.",
            )
        self._max_age_seconds = max_age_seconds

    def _verify_common(
        self,
        *,
        intent,
        observation,
        now,
        allowed_sources: frozenset[str],
        reviewer_id: int | None = None,
    ) -> VerifiedOperationEvidence:
        if type(intent) is not OperationIntentRecord:
            raise OperationIntentValidationError(
                "invalid_request",
                "A committed OperationIntentRecord is required.",
            )
        if type(now) is not int or now < 0:
            raise OperationIntentValidationError(
                "invalid_request",
                "now must be a non-negative integer timestamp.",
            )
        if not isinstance(observation, Mapping):
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Reconciliation observation must be a verified mapping.",
            )

        source_kind = observation.get("source_kind")
        if source_kind not in allowed_sources:
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Reconciliation source is not a trusted read-only source.",
            )
        if observation.get("read_only") is not True:
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Reconciliation observation must be read-only.",
            )

        observed_outcome = observation.get("observed_outcome")
        if observed_outcome not in _CONFIRMED_OUTCOMES:
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Reconciliation outcome must be confirmed success or failure.",
            )

        if (
            observation.get("operation_id") != intent.operation_id
            or observation.get("run_id") != intent.run_id
            or observation.get("operation_type") != intent.operation_type
            or observation.get("request_fingerprint")
            != intent.request_fingerprint
        ):
            raise OperationIntentEvidenceError(
                "evidence_mismatch",
                "Reconciliation evidence does not match the operation intent.",
            )

        if (
            reviewer_id is not None
            and observation.get("reviewer_id") != reviewer_id
        ):
            raise OperationIntentEvidenceError(
                "evidence_mismatch",
                "Human-review evidence does not match the reviewer principal.",
            )

        external_operation_id = observation.get("external_operation_id")
        if not _is_bounded_printable(external_operation_id):
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "External operation identity is malformed.",
            )

        observed_at = observation.get("observed_at")
        if (
            type(observed_at) is not int
            or observed_at < 0
            or observed_at > now
            or now - observed_at > self._max_age_seconds
        ):
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Reconciliation observation timestamp is stale or invalid.",
            )

        return VerifiedOperationEvidence._mint(
            token=_EVIDENCE_MINT_TOKEN,
            source_kind=source_kind,
            operation_id=intent.operation_id,
            run_id=intent.run_id,
            operation_type=intent.operation_type,
            request_fingerprint=intent.request_fingerprint,
            external_operation_id=external_operation_id,
            observed_outcome=observed_outcome,
            observed_at=observed_at,
            reviewer_id=reviewer_id,
        )

    def verify_read_only_observation(
        self,
        *,
        intent,
        observation,
        now,
    ) -> VerifiedOperationEvidence:
        """Verify one read-only external observation without any I/O."""

        if not isinstance(observation, Mapping):
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Reconciliation observation must be a verified mapping.",
            )
        if observation.get("source_kind") not in _READ_ONLY_SOURCE_KINDS:
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Reconciliation source is not a trusted read-only source.",
            )
        return self._verify_common(
            intent=intent,
            observation=observation,
            now=now,
            allowed_sources=_READ_ONLY_SOURCE_KINDS,
            reviewer_id=None,
        )

    def verify_human_review(
        self,
        *,
        intent,
        reviewer,
        observation,
        now,
    ) -> VerifiedOperationEvidence:
        """Verify one authenticated human-review observation without I/O."""

        if (
            type(reviewer) is not lifecycle.HumanPrincipal
            or reviewer.role not in lifecycle.HUMAN_VALIDATOR_ROLES
            or not _is_positive_int(reviewer.actor_id)
        ):
            raise OperationIntentEvidenceError(
                "human_review_required",
                "Human review requires an authenticated admin or member.",
            )
        if not isinstance(observation, Mapping):
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Human-review observation must be a verified mapping.",
            )
        if observation.get("source_kind") != _HUMAN_REVIEW_SOURCE_KIND:
            raise OperationIntentEvidenceError(
                "untrusted_evidence",
                "Human review requires a human-review source.",
            )
        return self._verify_common(
            intent=intent,
            observation=observation,
            now=now,
            allowed_sources=frozenset({_HUMAN_REVIEW_SOURCE_KIND}),
            reviewer_id=reviewer.actor_id,
        )


# ---------------------------------------------------------------------------
# Validation and canonicalization helpers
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


def _validation_error(message: str) -> OperationIntentValidationError:
    return OperationIntentValidationError("invalid_request", message)


def _validate_identifier(value, *, field_name: str) -> None:
    if not _is_bounded_printable(value):
        raise _validation_error(f"{field_name} must be a bounded printable value.")


def _validate_now(now) -> None:
    if not _is_non_negative_int(now):
        raise _validation_error("now must be a non-negative integer timestamp.")


def _validate_expected_version(expected_version) -> None:
    if not _is_non_negative_int(expected_version):
        raise _validation_error(
            "expected_version must be a non-negative integer."
        )


def _validate_operation_type(operation_type) -> str:
    if (
        not isinstance(operation_type, str)
        or operation_type not in OPERATION_CLASSES
    ):
        raise _validation_error("operation_type is not an allowed operation.")
    return operation_type


def _validate_fingerprint(fingerprint) -> str:
    if not isinstance(fingerprint, str) or not _HEX_DIGEST_RE.fullmatch(
        fingerprint
    ):
        raise _validation_error(
            "request_fingerprint must be a lowercase SHA-256 hex digest."
        )
    return fingerprint


def _validate_reason(reason) -> str:
    if not isinstance(reason, str) or reason not in REASON_CODES:
        raise _validation_error("reason must be a known closed reason code.")
    return reason


def _canonical_json(value) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    )


def _digest(domain: str, payload) -> str:
    serialized = _canonical_json(payload)
    return hashlib.sha256(
        (domain + serialized).encode("utf-8")
    ).hexdigest()


def _normalize_parameter_value(key: str, value):
    if key in ("cleanup_steps", "cleanup_step_names"):
        if (
            not isinstance(value, (list, tuple))
            or len(value) > _MAX_CLEANUP_STEPS
        ):
            raise _validation_error(
                "cleanup steps must be a bounded ordered list of names."
            )
        normalized = []
        for item in value:
            if not _is_bounded_printable(
                item, max_length=_MAX_TEXT_LENGTH
            ):
                raise _validation_error(
                    "cleanup step names must be bounded printable strings."
                )
            normalized.append(item)
        return normalized
    if isinstance(value, bool):
        return value
    if type(value) is int:
        if value < -(2**63) or value > 2**63 - 1:
            raise _validation_error("parameter integer is out of range.")
        return value
    if isinstance(value, str):
        if not _is_bounded_printable(
            value, max_length=_MAX_STRING_VALUE_LENGTH
        ):
            raise _validation_error(
                "parameter string value is malformed or too long."
            )
        return value
    raise _validation_error("parameter value type is not allow-listed.")


def _normalize_parameters(parameters) -> dict[str, object]:
    if parameters is None:
        parameters = {}
    if not isinstance(parameters, Mapping) or isinstance(
        parameters, (str, bytes)
    ):
        raise _validation_error("parameters must be a mapping.")
    normalized: dict[str, object] = {}
    for key, value in parameters.items():
        if not isinstance(key, str):
            raise _validation_error("parameter keys must be strings.")
        if key in _SENSITIVE_KEYS:
            raise OperationIntentMetadataError(
                "sensitive_metadata",
                "Sensitive parameter keys are not allowed.",
            )
        if key not in _ALLOWED_PARAMETER_KEYS:
            raise OperationIntentMetadataError(
                "sensitive_metadata",
                "Unknown parameter keys are not allowed.",
            )
        normalized[key] = _normalize_parameter_value(key, value)
    try:
        encoded = _canonical_json(normalized).encode("utf-8")
    except (TypeError, ValueError):
        raise _validation_error("parameters are not canonicalizable.") from None
    if len(encoded) > _MAX_PARAMETER_BYTES:
        raise _validation_error("parameters exceed the bounded size limit.")
    return normalized


def _canonical_metadata(metadata) -> str:
    if metadata is None:
        metadata = {}
    if not isinstance(metadata, Mapping) or isinstance(
        metadata, (str, bytes)
    ):
        raise _validation_error("reconciliation metadata must be a mapping.")
    normalized: dict[str, object] = {}
    for key, value in metadata.items():
        if not isinstance(key, str):
            raise _validation_error("metadata keys must be strings.")
        if (
            key in _SENSITIVE_KEYS
            or key not in ALLOWED_RECONCILIATION_METADATA_KEYS
        ):
            raise OperationIntentMetadataError(
                "sensitive_metadata",
                "Metadata contains a disallowed key.",
            )
        if key == "source_kind":
            if not _is_bounded_printable(value):
                raise _validation_error(
                    "source_kind must be a bounded printable string."
                )
            normalized[key] = value
        elif key == "http_status":
            if type(value) is not int or not 100 <= value <= 599:
                raise _validation_error("http_status must be a valid status.")
            normalized[key] = value
        elif key == "observed_at":
            if not _is_non_negative_int(value):
                raise _validation_error(
                    "observed_at must be a non-negative integer."
                )
            normalized[key] = value
        elif key == "reviewer_id":
            if not _is_positive_int(value):
                raise _validation_error(
                    "reviewer_id must be a positive integer."
                )
            normalized[key] = value
    try:
        serialized = _canonical_json(normalized)
    except (TypeError, ValueError):
        raise _validation_error("metadata is not canonicalizable.") from None
    if len(serialized.encode("utf-8")) > _MAX_METADATA_BYTES:
        raise _validation_error("reconciliation metadata exceeds 1024 bytes.")
    return serialized


def _decode_metadata(raw) -> dict[str, object]:
    try:
        decoded = json.loads(raw if raw is not None else "{}")
    except (TypeError, ValueError):
        raise OperationIntentPersistenceError() from None
    if not isinstance(decoded, dict):
        raise OperationIntentPersistenceError()
    return decoded


# ---------------------------------------------------------------------------
# Fingerprint builders
# ---------------------------------------------------------------------------


def build_request_fingerprint(
    *,
    operation_type: str,
    run_id: int,
    card_id: int,
    agent_id: int,
    worker_id: str,
    fencing_token: int,
    lifecycle_version: int,
    parameters=None,
) -> str:
    """Build a versioned canonical SHA-256 request fingerprint."""

    _validate_operation_type(operation_type)
    if not _is_positive_int(run_id):
        raise _validation_error("run_id must be a positive integer.")
    if not _is_positive_int(card_id):
        raise _validation_error("card_id must be a positive integer.")
    if not _is_positive_int(agent_id):
        raise _validation_error("agent_id must be a positive integer.")
    if not _is_bounded_printable(worker_id):
        raise _validation_error("worker_id must be bounded and printable.")
    if not _is_positive_int(fencing_token):
        raise _validation_error("fencing_token must be a positive integer.")
    if not _is_non_negative_int(lifecycle_version):
        raise _validation_error(
            "lifecycle_version must be a non-negative integer."
        )
    normalized = _normalize_parameters(parameters)
    payload = {
        "fingerprint_version": FINGERPRINT_VERSION,
        "operation_type": operation_type,
        "run_id": run_id,
        "card_id": card_id,
        "agent_id": agent_id,
        "worker_id": worker_id,
        "fencing_token": fencing_token,
        "lifecycle_version": lifecycle_version,
        "parameters": normalized,
    }
    return _digest("agent-operation-intent:", payload)


def build_preparation_plan_fingerprint(plan, *, secrets=()) -> str:
    """Hash an allow-listed structural projection of a preparation plan."""

    if type(plan) is not lifecycle.RunPreparationPlan:
        raise _validation_error("A RunPreparationPlan is required.")
    if (
        isinstance(secrets, (str, bytes))
        or not isinstance(secrets, (tuple, list, set, frozenset))
        or not all(isinstance(item, str) for item in secrets)
    ):
        raise _validation_error("secrets must be a collection of strings.")

    try:
        record = plan.record
        spec = plan.isolation_spec
        contract = plan.cleanup_contract
        if (
            type(record) is not lifecycle.RunLifecycleRecord
            or type(spec) is not isolation.RunIsolationSpec
            or type(contract) is not isolation.CleanupContract
        ):
            raise _validation_error("Preparation plan structure is malformed.")
        container = spec.container
        limits = spec.limits
        network = spec.network_policy
        payload = {
            "fingerprint_version": FINGERPRINT_VERSION,
            "plan_schema_version": 1,
            "record": {
                "run_id": record.run_id,
                "card_id": record.card_id,
                "agent_id": record.agent_id,
                "worker_id": record.worker_id,
                "fencing_token": record.fencing_token,
                "state": record.state,
                "transition_seq": record.transition_seq,
                "last_transition_id": record.last_transition_id,
                "last_reason": record.last_reason,
            },
            "isolation": {
                "run_id": spec.run_id,
                "card_id": spec.card_id,
                "agent_id": spec.agent_id,
                "worker_id": spec.worker_id,
                "fencing_token": spec.fencing_token,
                "branch_name": spec.branch_name,
                "base_commit": spec.base_commit,
                "container": {
                    "image": container.image,
                    "user": container.user,
                    "privileged": bool(container.privileged),
                    "capabilities_drop": sorted(container.capabilities_drop),
                    "capabilities_add": sorted(container.capabilities_add),
                    "no_new_privileges": bool(container.no_new_privileges),
                    "read_only_rootfs": bool(container.read_only_rootfs),
                    "host_network": bool(container.host_network),
                    "host_pid": bool(container.host_pid),
                    "host_ipc": bool(container.host_ipc),
                    "mounts": [
                        {
                            "target": mount.target,
                            "read_only": bool(mount.read_only),
                        }
                        for mount in container.mounts
                    ],
                },
                "limits": {
                    "wall_clock_seconds": limits.wall_clock_seconds,
                    "cpu_seconds": limits.cpu_seconds,
                    "memory_bytes": limits.memory_bytes,
                    "workspace_disk_bytes": limits.workspace_disk_bytes,
                    "max_turns": limits.max_turns,
                    "max_budget_units": limits.max_budget_units,
                    "max_stdout_bytes": limits.max_stdout_bytes,
                    "max_stderr_bytes": limits.max_stderr_bytes,
                    "max_processes": limits.max_processes,
                    "max_open_files": limits.max_open_files,
                },
                "network_policy": {
                    "mode": network.mode,
                    "allowed": [
                        {
                            "host": destination.host,
                            "port": destination.port,
                            "purpose": destination.purpose,
                        }
                        for destination in network.allowed
                    ],
                },
                "mandatory_guardrails": sorted(
                    spec.mandatory_guardrails
                ),
            },
            "cleanup": {
                "run_id": contract.run_id,
                "steps": list(contract.steps),
            },
        }
        encoded = _canonical_json(payload).encode("utf-8")
    except OperationIntentError:
        raise
    except (AttributeError, TypeError, ValueError):
        raise _validation_error("Preparation plan is malformed.") from None
    if len(encoded) > _MAX_PLAN_JSON_BYTES:
        raise _validation_error(
            "Preparation plan projection exceeds the bounded size limit."
        )
    return _digest("agent-preparation-plan:", payload)


# ---------------------------------------------------------------------------
# Worker and human authority validation
# ---------------------------------------------------------------------------


def _verify_worker_credential(
    *,
    authority,
    credential,
    required_scope: str,
    now: int,
) -> trust.WorkerPrincipal:
    if type(authority) is not trust.WorkerIdentityAuthority:
        raise OperationIntentAuthorizationError(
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
        raise OperationIntentAuthorizationError(
            error.reason,
            "Worker credential verification failed.",
        ) from None
    if type(principal) is not trust.WorkerPrincipal:
        raise OperationIntentAuthorizationError(
            "invalid_credential",
            "Worker credential verification failed.",
        )
    if required_scope not in principal.scopes:
        raise OperationIntentAuthorizationError(
            "insufficient_scope",
            "Worker credential does not grant the required scope.",
        )
    return principal


def _require_worker_matches(stored_worker_id: str, principal) -> None:
    if principal.worker_id != stored_worker_id:
        raise OperationIntentAuthorizationError(
            "invalid_credential",
            "Worker credential does not match the operation intent.",
        )


def _validate_human_actor_shape(actor) -> None:
    if (
        type(actor) is not lifecycle.HumanPrincipal
        or actor.role not in lifecycle.HUMAN_VALIDATOR_ROLES
        or not _is_positive_int(getattr(actor, "actor_id", None))
    ):
        raise OperationIntentAuthorizationError(
            "reconciliation_authority_required",
            "An authenticated admin or member principal is required.",
        )


def _verify_human_actor(connection, actor) -> None:
    actor_user = _select_user(connection, actor.actor_id, lock=True)
    if (
        actor_user is None
        or actor_user.get("id") != actor.actor_id
        or actor_user.get("role") != actor.role
        or actor_user.get("role") not in lifecycle.HUMAN_VALIDATOR_ROLES
    ):
        raise OperationIntentAuthorizationError(
            "reconciliation_authority_required",
            "An authenticated admin or member principal is required.",
        )


# ---------------------------------------------------------------------------
# Row mapping and SQL helpers
# ---------------------------------------------------------------------------


def _intent_from_row(row) -> OperationIntentRecord:
    data = dict(row)
    return OperationIntentRecord(
        operation_id=data["operation_id"],
        run_id=data["run_id"],
        operation_type=data["operation_type"],
        idempotency_key=data["idempotency_key"],
        fingerprint_version=data["fingerprint_version"],
        request_fingerprint=data["request_fingerprint"],
        worker_id=data["worker_id"],
        fencing_token=data["fencing_token"],
        lifecycle_version=data["lifecycle_version"],
        state=data["state"],
        version=data["version"],
        external_operation_id=data["external_operation_id"],
        reconciliation_reason=data["reconciliation_reason"],
        reconciliation_metadata=_decode_metadata(
            data["reconciliation_metadata"]
        ),
        dispatch_started_at=data["dispatch_started_at"],
        completed_at=data["completed_at"],
        created_at=data["created_at"],
        updated_at=data["updated_at"],
    )


def _event_from_row(row) -> OperationIntentAuditEvent:
    data = dict(row)
    return OperationIntentAuditEvent(
        operation_id=data["operation_id"],
        event_seq=data["event_seq"],
        event_id=data["event_id"],
        event=data["event"],
        from_state=data["from_state"],
        to_state=data["to_state"],
        reason=data["reason"],
        actor_kind=data["actor_kind"],
        actor_id=data["actor_id"],
        worker_id=data["worker_id"],
        fencing_token=data["fencing_token"],
        lifecycle_version=data["lifecycle_version"],
        version=data["version"],
        external_operation_id=data["external_operation_id"],
        metadata=_decode_metadata(data["metadata"]),
        created_at=data["created_at"],
    )


def _for_update(connection, sql: str) -> str:
    if backend_for(connection) != database.SQLITE_BACKEND:
        return sql + " FOR UPDATE"
    return sql


def _select_intent(connection, operation_id: str, *, lock: bool = False):
    sql = (
        f"SELECT {_INTENT_COLUMNS} FROM {INTENT_TABLE} "
        "WHERE operation_id = ?"
    )
    if lock:
        sql = _for_update(connection, sql)
    row = execute_sql(connection, sql, (operation_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_intent_by_key(
    connection,
    run_id: int,
    idempotency_key: str,
    *,
    lock: bool = False,
):
    sql = (
        f"SELECT {_INTENT_COLUMNS} FROM {INTENT_TABLE} "
        "WHERE run_id = ? AND idempotency_key = ?"
    )
    if lock:
        sql = _for_update(connection, sql)
    row = execute_sql(connection, sql, (run_id, idempotency_key)).fetchone()
    return dict(row) if row is not None else None


def _select_blocking_intents_for_card(connection, card_id: int):
    states = sorted(UNRESOLVED_OPERATION_INTENT_STATES)
    placeholders = ", ".join("?" for _ in states)
    rows = execute_sql(
        connection,
        f"""
        SELECT i.operation_id, i.state
        FROM {INTENT_TABLE} AS i
        JOIN agent_run_lifecycle AS l ON l.run_id = i.run_id
        WHERE l.card_id = ?
          AND i.state IN ({placeholders})
        ORDER BY i.operation_id ASC
        """,
        (card_id, *states),
    ).fetchall()
    return [dict(row) for row in rows]


def _select_event_by_id(
    connection,
    operation_id: str,
    event_id: str,
):
    row = execute_sql(
        connection,
        f"""
        SELECT {_AUDIT_COLUMNS}
        FROM {AUDIT_TABLE}
        WHERE operation_id = ? AND event_id = ?
        """,
        (operation_id, event_id),
    ).fetchone()
    return dict(row) if row is not None else None


def _select_lifecycle(connection, run_id: int, *, lock: bool = False):
    sql = (
        f"SELECT {_LIFECYCLE_COLUMNS} FROM agent_run_lifecycle "
        "WHERE run_id = ?"
    )
    if lock:
        sql = _for_update(connection, sql)
    row = execute_sql(connection, sql, (run_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_run(connection, run_id: int, *, lock: bool = False):
    sql = f"SELECT {_RUN_COLUMNS} FROM agent_runs WHERE id = ?"
    if lock:
        sql = _for_update(connection, sql)
    row = execute_sql(connection, sql, (run_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_card(connection, card_id: int, *, lock: bool = False):
    sql = "SELECT id, status, assignee_id FROM cards WHERE id = ?"
    if lock:
        sql = _for_update(connection, sql)
    row = execute_sql(connection, sql, (card_id,)).fetchone()
    return dict(row) if row is not None else None


def _select_user(connection, user_id: int, *, lock: bool = False):
    sql = "SELECT id, role FROM users WHERE id = ?"
    if lock:
        sql = _for_update(connection, sql)
    row = execute_sql(connection, sql, (user_id,)).fetchone()
    return dict(row) if row is not None else None


def _run_context(run_row):
    return _RunContext(
        run_id=run_row["id"],
        card_id=run_row["card_id"],
        agent_id=run_row["agent_id"],
        claim_state=run_row["claim_state"],
        fencing_token=run_row["fencing_token"],
        lease_expires_at=run_row["lease_expires_at"],
    )


@dataclass(frozen=True)
class _RunContext:
    run_id: int
    card_id: int
    agent_id: int
    claim_state: str
    fencing_token: int
    lease_expires_at: int


def _validate_active_boundary(
    lifecycle_row: dict,
    *,
    run_row: dict | None,
    card: dict | None,
    agent_user: dict | None,
    now: int,
) -> None:
    if run_row is None:
        raise _validation_error("A run claim record is required.")
    if (
        run_row.get("id") != lifecycle_row.get("run_id")
        or run_row.get("card_id") != lifecycle_row.get("card_id")
        or run_row.get("agent_id") != lifecycle_row.get("agent_id")
    ):
        raise _validation_error(
            "Run identity does not match the lifecycle record."
        )
    try:
        isolation.check_run_fencing(
            _run_context(run_row),
            expected_fencing_token=lifecycle_row["fencing_token"],
            now=now,
        )
    except isolation.IsolationPolicyError as error:
        raise OperationIntentPolicyError(
            error.reason,
            "The run claim no longer permits this operation.",
        ) from None

    if card is None or card.get("id") != lifecycle_row.get("card_id"):
        raise OperationIntentPolicyError(
            "card_not_found",
            "The referenced card does not exist.",
        )
    if card.get("status") != "ready":
        raise OperationIntentPolicyError(
            "card_not_ready",
            "The card is not in the Ready status.",
        )
    assignee_id = card.get("assignee_id")
    if assignee_id is None:
        raise OperationIntentPolicyError(
            "card_assignment_missing",
            "The card has no identity-linked assignee.",
        )
    if (
        assignee_id != lifecycle_row.get("agent_id")
        or assignee_id != run_row.get("agent_id")
    ):
        raise OperationIntentPolicyError(
            "card_assignment_mismatch",
            "The card is assigned to a different agent.",
        )
    if (
        agent_user is None
        or agent_user.get("id") != lifecycle_row.get("agent_id")
        or agent_user.get("role") != "agent"
    ):
        raise OperationIntentPolicyError(
            "agent_identity_invalid",
            "The assigned agent identity is invalid.",
        )


def _insert_event(
    connection,
    *,
    operation_id: str,
    event_seq: int,
    event_id: str | None,
    event: str,
    from_state: str | None,
    to_state: str,
    reason: str | None,
    actor_kind: str,
    actor_id: int | None,
    worker_id: str | None,
    fencing_token: int | None,
    lifecycle_version: int | None,
    version: int,
    external_operation_id: str | None,
    metadata_json: str,
    created_at: int,
) -> None:
    execute_sql(
        connection,
        f"""
        INSERT INTO {AUDIT_TABLE} (
            operation_id, event_seq, event_id, event, from_state, to_state,
            reason, actor_kind, actor_id, worker_id, fencing_token,
            lifecycle_version, version, external_operation_id, metadata,
            created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            operation_id,
            event_seq,
            event_id,
            event,
            from_state,
            to_state,
            reason,
            actor_kind,
            actor_id,
            worker_id,
            fencing_token,
            lifecycle_version,
            version,
            external_operation_id,
            metadata_json,
            created_at,
        ),
    )


def _update_intent(
    connection,
    *,
    current: dict,
    state: str,
    version: int,
    external_operation_id: str | None,
    reconciliation_reason: str | None,
    reconciliation_metadata: str,
    dispatch_started_at: int | None,
    completed_at: int | None,
    updated_at: int,
) -> None:
    cursor = execute_sql(
        connection,
        f"""
        UPDATE {INTENT_TABLE}
        SET state = ?,
            version = ?,
            external_operation_id = ?,
            reconciliation_reason = ?,
            reconciliation_metadata = ?,
            dispatch_started_at = ?,
            completed_at = ?,
            updated_at = ?
        WHERE operation_id = ?
          AND version = ?
          AND state = ?
          AND fencing_token = ?
        """,
        (
            state,
            version,
            external_operation_id,
            reconciliation_reason,
            reconciliation_metadata,
            dispatch_started_at,
            completed_at,
            updated_at,
            current["operation_id"],
            current["version"],
            current["state"],
            current["fencing_token"],
        ),
    )
    if cursor.rowcount != 1:
        raise OperationIntentVersionConflictError(
            "operation_version_conflict",
            "The operation intent version changed before the update.",
        )


def _refresh_record(connection, operation_id: str) -> OperationIntentRecord:
    row = _select_intent(connection, operation_id)
    if row is None:
        raise OperationIntentNotFoundError()
    return _intent_from_row(row)


def _execute_write(operation):
    connection = database.get_connection()
    try:
        try:
            with connection:
                repository.begin_write(connection)
                return operation(connection)
        except OperationIntentError:
            raise
        except Exception:
            raise OperationIntentPersistenceError() from None
    finally:
        connection.close()


def _execute_read(operation):
    connection = database.get_connection()
    try:
        try:
            return operation(connection)
        except OperationIntentError:
            raise
        except Exception:
            raise OperationIntentPersistenceError() from None
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Idempotency comparisons
# ---------------------------------------------------------------------------


def _intent_matches_request(
    existing: dict,
    *,
    operation_id: str,
    run_id: int,
    operation_type: str,
    idempotency_key: str,
    request_fingerprint: str,
    worker_id: str,
) -> bool:
    return (
        existing["operation_id"] == operation_id
        and existing["run_id"] == run_id
        and existing["operation_type"] == operation_type
        and existing["idempotency_key"] == idempotency_key
        and existing["fingerprint_version"] == FINGERPRINT_VERSION
        and existing["request_fingerprint"] == request_fingerprint
        and existing["worker_id"] == worker_id
    )


def _event_matches_dispatch(
    existing: dict,
    *,
    operation_id: str,
    worker_id: str,
) -> bool:
    return (
        existing["operation_id"] == operation_id
        and existing["event"] == OPERATION_EVENT_DISPATCH_STARTED
        and existing["from_state"] == OPERATION_INTENT_STATE_RECORDED
        and existing["to_state"] == OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED
        and existing["reason"] == "dispatch_started"
        and existing["actor_kind"] == "worker"
        and existing["worker_id"] == worker_id
    )


def _event_matches_outcome(
    existing: dict,
    *,
    operation_id: str,
    reason: str,
    worker_id: str,
) -> bool:
    return (
        existing["operation_id"] == operation_id
        and existing["event"] == OPERATION_EVENT_OUTCOME_RECORDED
        and existing["from_state"] == OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED
        and existing["to_state"] == OPERATION_INTENT_STATE_AMBIGUOUS
        and existing["reason"] == reason
        and existing["actor_kind"] == "worker"
        and existing["worker_id"] == worker_id
    )


def _event_matches_escalation(
    existing: dict,
    *,
    operation_id: str,
    reason: str,
    actor_id: int,
) -> bool:
    return (
        existing["operation_id"] == operation_id
        and existing["event"] == OPERATION_EVENT_RECONCILIATION_REQUIRED
        and existing["to_state"]
        == OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED
        and existing["reason"] == reason
        and existing["actor_kind"] == "human"
        and existing["actor_id"] == actor_id
    )


def _event_matches_reconciliation(
    existing: dict,
    *,
    operation_id: str,
    evidence,
    reason: str,
    metadata_json: str,
    actor_id: int,
) -> bool:
    return (
        existing["operation_id"] == operation_id
        and existing["event"] == OPERATION_EVENT_RECONCILED
        and existing["to_state"] == evidence.observed_outcome
        and existing["reason"] == reason
        and existing["actor_kind"] == "human"
        and existing["actor_id"] == actor_id
        and existing["external_operation_id"]
        == evidence.external_operation_id
        and existing["metadata"] == metadata_json
    )


# ---------------------------------------------------------------------------
# Intent creation and read-back
# ---------------------------------------------------------------------------


def create_operation_intent(
    *,
    operation_id: str,
    run_id: int,
    operation_type: str,
    idempotency_key: str,
    request_fingerprint: str,
    expected_lifecycle_version: int,
    authority,
    credential,
    now: int,
) -> OperationIntentResult:
    """Atomically persist one durable operation intent and creation audit."""

    _validate_identifier(operation_id, field_name="operation_id")
    if not _is_positive_int(run_id):
        raise _validation_error("run_id must be a positive integer.")
    _validate_operation_type(operation_type)
    _validate_identifier(idempotency_key, field_name="idempotency_key")
    _validate_fingerprint(request_fingerprint)
    if not _is_non_negative_int(expected_lifecycle_version):
        raise _validation_error(
            "expected_lifecycle_version must be a non-negative integer."
        )
    _validate_now(now)
    required_scope = OPERATION_SCOPES[operation_type]
    principal = _verify_worker_credential(
        authority=authority,
        credential=credential,
        required_scope=required_scope,
        now=now,
    )

    def operation(connection):
        peek_lifecycle = _select_lifecycle(connection, run_id)
        if peek_lifecycle is None:
            raise OperationIntentPolicyError(
                "lifecycle_not_found",
                "A lifecycle record is required for an operation intent.",
            )
        card_id = peek_lifecycle["card_id"]
        agent_id = peek_lifecycle["agent_id"]

        # Fixed lock order:
        # cards -> agent_runs -> lifecycle -> operation_intents -> users.
        card = _select_card(connection, card_id, lock=True)
        run_row = _select_run(connection, run_id, lock=True)
        lifecycle_row = _select_lifecycle(connection, run_id, lock=True)
        if lifecycle_row is None:
            raise OperationIntentPolicyError(
                "lifecycle_not_found",
                "A lifecycle record is required for an operation intent.",
            )
        existing_by_key = _select_intent_by_key(
            connection,
            run_id,
            idempotency_key,
            lock=True,
        )
        existing_by_operation = _select_intent(
            connection,
            operation_id,
            lock=True,
        )
        agent_user = _select_user(connection, agent_id, lock=True)

        if principal.worker_id != lifecycle_row["worker_id"]:
            raise OperationIntentAuthorizationError(
                "invalid_credential",
                "Worker credential does not match the lifecycle record.",
            )

        if (
            existing_by_key is not None
            and existing_by_operation is not None
            and existing_by_key["operation_id"]
            != existing_by_operation["operation_id"]
        ):
            raise OperationIntentConflictError()
        existing = existing_by_key or existing_by_operation
        if existing is not None:
            if _intent_matches_request(
                existing,
                operation_id=operation_id,
                run_id=run_id,
                operation_type=operation_type,
                idempotency_key=idempotency_key,
                request_fingerprint=request_fingerprint,
                worker_id=principal.worker_id,
            ):
                return OperationIntentResult(
                    record=_intent_from_row(existing),
                    applied=False,
                    replayed=True,
                )
            raise OperationIntentConflictError()

        # The card row lock acquired above serializes intent creation and
        # transitions for all runs of this card. Any unresolved intent on the
        # card blocks a new intent, regardless of key, operation ID, run ID,
        # worker, fencing token, or lifecycle version: persisted operation
        # identity cannot prove that another operation on the same card is
        # independent of an effect that may already have occurred.
        if _select_blocking_intents_for_card(connection, card_id):
            raise OperationIntentReconciliationRequiredError(
                "reconciliation_required",
                "An unresolved operation intent blocks new operations for this card.",
            )

        _validate_active_boundary(
            lifecycle_row,
            run_row=run_row,
            card=card,
            agent_user=agent_user,
            now=now,
        )
        if expected_lifecycle_version != lifecycle_row["transition_seq"]:
            raise OperationIntentVersionConflictError(
                "lifecycle_version_conflict",
                "The lifecycle version does not match the expected version.",
            )

        record = OperationIntentRecord(
            operation_id=operation_id,
            run_id=run_id,
            operation_type=operation_type,
            idempotency_key=idempotency_key,
            fingerprint_version=FINGERPRINT_VERSION,
            request_fingerprint=request_fingerprint,
            worker_id=principal.worker_id,
            fencing_token=lifecycle_row["fencing_token"],
            lifecycle_version=lifecycle_row["transition_seq"],
            state=OPERATION_INTENT_STATE_RECORDED,
            version=1,
            external_operation_id=None,
            reconciliation_reason=None,
            reconciliation_metadata={},
            dispatch_started_at=None,
            completed_at=None,
            created_at=now,
            updated_at=now,
        )
        execute_sql(
            connection,
            f"""
            INSERT INTO {INTENT_TABLE} (
                operation_id, run_id, operation_type, idempotency_key,
                fingerprint_version, request_fingerprint, worker_id,
                fencing_token, lifecycle_version, state, version,
                external_operation_id, reconciliation_reason,
                reconciliation_metadata, dispatch_started_at, completed_at,
                created_at, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                record.operation_id,
                record.run_id,
                record.operation_type,
                record.idempotency_key,
                record.fingerprint_version,
                record.request_fingerprint,
                record.worker_id,
                record.fencing_token,
                record.lifecycle_version,
                record.state,
                record.version,
                record.external_operation_id,
                record.reconciliation_reason,
                "{}",
                record.dispatch_started_at,
                record.completed_at,
                record.created_at,
                record.updated_at,
            ),
        )
        _insert_event(
            connection,
            operation_id=record.operation_id,
            event_seq=1,
            event_id=None,
            event=OPERATION_EVENT_CREATED,
            from_state=None,
            to_state=OPERATION_INTENT_STATE_RECORDED,
            reason="intent_created",
            actor_kind="worker",
            actor_id=None,
            worker_id=record.worker_id,
            fencing_token=record.fencing_token,
            lifecycle_version=record.lifecycle_version,
            version=1,
            external_operation_id=None,
            metadata_json="{}",
            created_at=now,
        )
        return OperationIntentResult(
            record=record,
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


def get_operation_intent(operation_id: str) -> OperationIntentRecord | None:
    """Return one committed intent, or None when absent."""

    _validate_identifier(operation_id, field_name="operation_id")

    def operation(connection):
        row = _select_intent(connection, operation_id)
        return _intent_from_row(row) if row is not None else None

    return _execute_read(operation)


def get_operation_intent_by_key(
    run_id: int,
    idempotency_key: str,
) -> OperationIntentRecord | None:
    """Return the intent bound to ``(run_id, idempotency_key)``, if any."""

    if not _is_positive_int(run_id):
        raise _validation_error("run_id must be a positive integer.")
    _validate_identifier(idempotency_key, field_name="idempotency_key")

    def operation(connection):
        row = _select_intent_by_key(connection, run_id, idempotency_key)
        return _intent_from_row(row) if row is not None else None

    return _execute_read(operation)


def list_operation_intent_events(
    operation_id: str,
) -> tuple[OperationIntentAuditEvent, ...]:
    """Return append-only sanitized audit rows ordered by sequence."""

    _validate_identifier(operation_id, field_name="operation_id")

    def operation(connection):
        rows = execute_sql(
            connection,
            f"""
            SELECT {_AUDIT_COLUMNS}
            FROM {AUDIT_TABLE}
            WHERE operation_id = ?
            ORDER BY event_seq ASC
            """,
            (operation_id,),
        ).fetchall()
        return tuple(_event_from_row(row) for row in rows)

    return _execute_read(operation)


# ---------------------------------------------------------------------------
# Worker dispatch marker and ambiguity outcome
# ---------------------------------------------------------------------------


def _select_locked_intent_context(connection, operation_id: str):
    peek_intent = _select_intent(connection, operation_id)
    if peek_intent is None:
        raise OperationIntentNotFoundError()
    peek_lifecycle = _select_lifecycle(connection, peek_intent["run_id"])
    if peek_lifecycle is None:
        raise OperationIntentPolicyError(
            "lifecycle_not_found",
            "A lifecycle record is required for an operation intent.",
        )
    card = _select_card(connection, peek_lifecycle["card_id"], lock=True)
    run_row = _select_run(connection, peek_intent["run_id"], lock=True)
    lifecycle_row = _select_lifecycle(
        connection,
        peek_intent["run_id"],
        lock=True,
    )
    intent_row = _select_intent(connection, operation_id, lock=True)
    if lifecycle_row is None or intent_row is None:
        raise OperationIntentNotFoundError()
    return intent_row, lifecycle_row, run_row, card, peek_lifecycle["agent_id"]


def mark_operation_dispatch_started(
    *,
    operation_id: str,
    expected_version: int,
    transition_id: str,
    authority,
    credential,
    now: int,
) -> OperationIntentResult:
    """Commit the durable pre-dispatch marker before any external effect."""

    _validate_identifier(operation_id, field_name="operation_id")
    _validate_expected_version(expected_version)
    _validate_identifier(transition_id, field_name="transition_id")
    _validate_now(now)

    def operation(connection):
        (
            intent_row,
            lifecycle_row,
            run_row,
            card,
            agent_id,
        ) = _select_locked_intent_context(connection, operation_id)
        agent_user = _select_user(connection, agent_id, lock=True)
        required_scope = OPERATION_SCOPES[intent_row["operation_type"]]
        principal = _verify_worker_credential(
            authority=authority,
            credential=credential,
            required_scope=required_scope,
            now=now,
        )
        _require_worker_matches(intent_row["worker_id"], principal)

        existing_event = _select_event_by_id(
            connection,
            operation_id,
            transition_id,
        )
        if existing_event is not None:
            if _event_matches_dispatch(
                existing_event,
                operation_id=operation_id,
                worker_id=principal.worker_id,
            ):
                return OperationIntentResult(
                    record=_intent_from_row(intent_row),
                    applied=False,
                    replayed=True,
                )
            raise OperationIntentConflictError()

        state = intent_row["state"]
        if state in TERMINAL_OPERATION_INTENT_STATES:
            raise OperationIntentPolicyError(
                "terminal_state",
                "Terminal operation intents cannot be reopened.",
            )
        if state in (
            OPERATION_INTENT_STATE_AMBIGUOUS,
            OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED,
        ):
            raise OperationIntentReconciliationRequiredError()
        if state == OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED:
            raise OperationIntentPolicyError(
                "dispatch_already_started",
                "The dispatch marker was already committed.",
            )
        if state != OPERATION_INTENT_STATE_RECORDED:
            raise OperationIntentPolicyError(
                "invalid_transition",
                "The operation intent cannot be dispatched from this state.",
            )
        if intent_row["worker_id"] != lifecycle_row["worker_id"]:
            raise OperationIntentAuthorizationError(
                "invalid_credential",
                "Worker credential does not match the lifecycle record.",
            )
        if intent_row["fencing_token"] != lifecycle_row["fencing_token"]:
            raise OperationIntentPolicyError(
                "stale_fencing_token",
                "The operation intent fencing token is stale.",
            )

        _validate_active_boundary(
            lifecycle_row,
            run_row=run_row,
            card=card,
            agent_user=agent_user,
            now=now,
        )
        if lifecycle_row["transition_seq"] != intent_row["lifecycle_version"]:
            raise OperationIntentVersionConflictError(
                "lifecycle_version_conflict",
                "The lifecycle version changed after intent creation.",
            )
        if expected_version != intent_row["version"]:
            raise OperationIntentVersionConflictError(
                "operation_version_conflict",
                "The operation intent version does not match.",
            )

        new_version = intent_row["version"] + 1
        _update_intent(
            connection,
            current=intent_row,
            state=OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED,
            version=new_version,
            external_operation_id=intent_row["external_operation_id"],
            reconciliation_reason=intent_row["reconciliation_reason"],
            reconciliation_metadata=intent_row["reconciliation_metadata"],
            dispatch_started_at=now,
            completed_at=intent_row["completed_at"],
            updated_at=now,
        )
        _insert_event(
            connection,
            operation_id=operation_id,
            event_seq=new_version,
            event_id=transition_id,
            event=OPERATION_EVENT_DISPATCH_STARTED,
            from_state=OPERATION_INTENT_STATE_RECORDED,
            to_state=OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED,
            reason="dispatch_started",
            actor_kind="worker",
            actor_id=None,
            worker_id=principal.worker_id,
            fencing_token=intent_row["fencing_token"],
            lifecycle_version=intent_row["lifecycle_version"],
            version=new_version,
            external_operation_id=None,
            metadata_json="{}",
            created_at=now,
        )
        return OperationIntentResult(
            record=_refresh_record(connection, operation_id),
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


def record_operation_outcome(
    *,
    operation_id: str,
    outcome: str,
    expected_version: int,
    transition_id: str,
    reason: str,
    authority,
    credential,
    now: int,
) -> OperationIntentResult:
    """Record worker ambiguity only; confirmed outcomes require evidence."""

    _validate_identifier(operation_id, field_name="operation_id")
    _validate_expected_version(expected_version)
    _validate_identifier(transition_id, field_name="transition_id")
    _validate_now(now)
    if not isinstance(outcome, str):
        raise _validation_error("outcome must be a known outcome value.")
    if outcome in _CONFIRMED_OUTCOMES:
        raise OperationIntentEvidenceError(
            "verification_required",
            "Confirmed outcomes require sealed reconciliation evidence.",
        )
    if outcome != OPERATION_INTENT_STATE_AMBIGUOUS:
        raise _validation_error("outcome must be ambiguous.")
    _validate_reason(reason)

    def operation(connection):
        (
            intent_row,
            lifecycle_row,
            run_row,
            card,
            agent_id,
        ) = _select_locked_intent_context(connection, operation_id)
        agent_user = _select_user(connection, agent_id, lock=True)
        required_scope = OPERATION_SCOPES[intent_row["operation_type"]]
        principal = _verify_worker_credential(
            authority=authority,
            credential=credential,
            required_scope=required_scope,
            now=now,
        )
        _require_worker_matches(intent_row["worker_id"], principal)

        existing_event = _select_event_by_id(
            connection,
            operation_id,
            transition_id,
        )
        if existing_event is not None:
            if _event_matches_outcome(
                existing_event,
                operation_id=operation_id,
                reason=reason,
                worker_id=principal.worker_id,
            ):
                return OperationIntentResult(
                    record=_intent_from_row(intent_row),
                    applied=False,
                    replayed=True,
                )
            raise OperationIntentConflictError()

        state = intent_row["state"]
        if state in TERMINAL_OPERATION_INTENT_STATES:
            raise OperationIntentPolicyError(
                "terminal_state",
                "Terminal operation intents cannot be reopened.",
            )
        if state in (
            OPERATION_INTENT_STATE_AMBIGUOUS,
            OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED,
        ):
            raise OperationIntentReconciliationRequiredError()
        if state != OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED:
            raise OperationIntentPolicyError(
                "invalid_transition",
                "Only a dispatched operation can record an ambiguous outcome.",
            )
        if intent_row["worker_id"] != lifecycle_row["worker_id"]:
            raise OperationIntentAuthorizationError(
                "invalid_credential",
                "Worker credential does not match the lifecycle record.",
            )
        if intent_row["fencing_token"] != lifecycle_row["fencing_token"]:
            raise OperationIntentPolicyError(
                "stale_fencing_token",
                "The operation intent fencing token is stale.",
            )

        _validate_active_boundary(
            lifecycle_row,
            run_row=run_row,
            card=card,
            agent_user=agent_user,
            now=now,
        )
        if lifecycle_row["transition_seq"] != intent_row["lifecycle_version"]:
            raise OperationIntentVersionConflictError(
                "lifecycle_version_conflict",
                "The lifecycle version changed after intent creation.",
            )
        if expected_version != intent_row["version"]:
            raise OperationIntentVersionConflictError(
                "operation_version_conflict",
                "The operation intent version does not match.",
            )

        new_version = intent_row["version"] + 1
        _update_intent(
            connection,
            current=intent_row,
            state=OPERATION_INTENT_STATE_AMBIGUOUS,
            version=new_version,
            external_operation_id=intent_row["external_operation_id"],
            reconciliation_reason=reason,
            reconciliation_metadata=intent_row["reconciliation_metadata"],
            dispatch_started_at=intent_row["dispatch_started_at"],
            completed_at=None,
            updated_at=now,
        )
        _insert_event(
            connection,
            operation_id=operation_id,
            event_seq=new_version,
            event_id=transition_id,
            event=OPERATION_EVENT_OUTCOME_RECORDED,
            from_state=OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED,
            to_state=OPERATION_INTENT_STATE_AMBIGUOUS,
            reason=reason,
            actor_kind="worker",
            actor_id=None,
            worker_id=principal.worker_id,
            fencing_token=intent_row["fencing_token"],
            lifecycle_version=intent_row["lifecycle_version"],
            version=new_version,
            external_operation_id=None,
            metadata_json="{}",
            created_at=now,
        )
        return OperationIntentResult(
            record=_refresh_record(connection, operation_id),
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


# ---------------------------------------------------------------------------
# Explicit human escalation and sealed reconciliation
# ---------------------------------------------------------------------------


def mark_operation_reconciliation_required(
    *,
    operation_id: str,
    expected_version: int,
    transition_id: str,
    actor,
    now: int,
    reason: str,
) -> OperationIntentResult:
    """Move dispatched/ambiguous intent to explicit human reconciliation."""

    _validate_identifier(operation_id, field_name="operation_id")
    _validate_expected_version(expected_version)
    _validate_identifier(transition_id, field_name="transition_id")
    _validate_human_actor_shape(actor)
    _validate_now(now)
    _validate_reason(reason)

    def operation(connection):
        (
            intent_row,
            _lifecycle_row,
            _run_row,
            _card,
            _agent_id,
        ) = _select_locked_intent_context(connection, operation_id)
        _verify_human_actor(connection, actor)

        existing_event = _select_event_by_id(
            connection,
            operation_id,
            transition_id,
        )
        if existing_event is not None:
            if _event_matches_escalation(
                existing_event,
                operation_id=operation_id,
                reason=reason,
                actor_id=actor.actor_id,
            ):
                return OperationIntentResult(
                    record=_intent_from_row(intent_row),
                    applied=False,
                    replayed=True,
                )
            raise OperationIntentConflictError()

        state = intent_row["state"]
        if state in TERMINAL_OPERATION_INTENT_STATES:
            raise OperationIntentPolicyError(
                "terminal_state",
                "Terminal operation intents cannot be reopened.",
            )
        if state == OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED:
            raise OperationIntentReconciliationRequiredError()
        if state not in (
            OPERATION_INTENT_STATE_SIDE_EFFECT_STARTED,
            OPERATION_INTENT_STATE_AMBIGUOUS,
        ):
            raise OperationIntentPolicyError(
                "invalid_transition",
                "Only a dispatched or ambiguous operation can be escalated.",
            )
        if expected_version != intent_row["version"]:
            raise OperationIntentVersionConflictError(
                "operation_version_conflict",
                "The operation intent version does not match.",
            )

        new_version = intent_row["version"] + 1
        _update_intent(
            connection,
            current=intent_row,
            state=OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED,
            version=new_version,
            external_operation_id=intent_row["external_operation_id"],
            reconciliation_reason=reason,
            reconciliation_metadata=intent_row["reconciliation_metadata"],
            dispatch_started_at=intent_row["dispatch_started_at"],
            completed_at=intent_row["completed_at"],
            updated_at=now,
        )
        _insert_event(
            connection,
            operation_id=operation_id,
            event_seq=new_version,
            event_id=transition_id,
            event=OPERATION_EVENT_RECONCILIATION_REQUIRED,
            from_state=state,
            to_state=OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED,
            reason=reason,
            actor_kind="human",
            actor_id=actor.actor_id,
            worker_id=None,
            fencing_token=None,
            lifecycle_version=None,
            version=new_version,
            external_operation_id=None,
            metadata_json="{}",
            created_at=now,
        )
        return OperationIntentResult(
            record=_refresh_record(connection, operation_id),
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


def reconcile_operation_intent(
    *,
    operation_id: str,
    expected_version: int,
    reconciliation_id: str,
    actor,
    evidence,
    now: int,
    reason: str,
    metadata=None,
) -> OperationIntentResult:
    """Resolve an ambiguous/reconciliation-required intent with evidence."""

    _validate_identifier(operation_id, field_name="operation_id")
    _validate_expected_version(expected_version)
    _validate_identifier(
        reconciliation_id,
        field_name="reconciliation_id",
    )
    _validate_human_actor_shape(actor)
    _validate_now(now)
    _validate_reason(reason)
    metadata_json = _canonical_metadata(metadata)
    if evidence is None:
        raise OperationIntentEvidenceError(
            "reconciliation_unavailable",
            "No verified reconciliation evidence is available.",
        )
    if (
        type(evidence) is not VerifiedOperationEvidence
        or getattr(evidence, "_mint_token", None) is not _EVIDENCE_MINT_TOKEN
    ):
        raise OperationIntentEvidenceError(
            "untrusted_evidence",
            "Sealed verified operation evidence is required.",
        )

    def operation(connection):
        (
            intent_row,
            _lifecycle_row,
            _run_row,
            _card,
            _agent_id,
        ) = _select_locked_intent_context(connection, operation_id)
        _verify_human_actor(connection, actor)

        if (
            evidence.operation_id != intent_row["operation_id"]
            or evidence.run_id != intent_row["run_id"]
            or evidence.operation_type != intent_row["operation_type"]
            or evidence.request_fingerprint
            != intent_row["request_fingerprint"]
        ):
            raise OperationIntentEvidenceError(
                "evidence_mismatch",
                "Reconciliation evidence does not match this intent.",
            )
        if (
            OPERATION_CLASSES[intent_row["operation_type"]] == "cleanup"
            and evidence.source_kind != _HUMAN_REVIEW_SOURCE_KIND
        ):
            raise OperationIntentEvidenceError(
                "human_review_required",
                "Destructive cleanup reconciliation requires human review.",
            )
        if (
            evidence.source_kind == _HUMAN_REVIEW_SOURCE_KIND
            and evidence.reviewer_id != actor.actor_id
        ):
            raise OperationIntentEvidenceError(
                "human_review_required",
                "Human-review evidence requires the same authenticated reviewer.",
            )

        existing_event = _select_event_by_id(
            connection,
            operation_id,
            reconciliation_id,
        )
        if existing_event is not None:
            if _event_matches_reconciliation(
                existing_event,
                operation_id=operation_id,
                evidence=evidence,
                reason=reason,
                metadata_json=metadata_json,
                actor_id=actor.actor_id,
            ):
                return OperationIntentResult(
                    record=_intent_from_row(intent_row),
                    applied=False,
                    replayed=True,
                )
            raise OperationIntentConflictError()

        state = intent_row["state"]
        if state in TERMINAL_OPERATION_INTENT_STATES:
            raise OperationIntentPolicyError(
                "terminal_state",
                "Terminal operation intents cannot be reopened.",
            )
        if state not in (
            OPERATION_INTENT_STATE_AMBIGUOUS,
            OPERATION_INTENT_STATE_RECONCILIATION_REQUIRED,
        ):
            raise OperationIntentPolicyError(
                "invalid_transition",
                "Only ambiguous or escalated intents can be reconciled.",
            )
        if expected_version != intent_row["version"]:
            raise OperationIntentVersionConflictError(
                "operation_version_conflict",
                "The operation intent version does not match.",
            )

        new_version = intent_row["version"] + 1
        _update_intent(
            connection,
            current=intent_row,
            state=evidence.observed_outcome,
            version=new_version,
            external_operation_id=evidence.external_operation_id,
            reconciliation_reason=reason,
            reconciliation_metadata=metadata_json,
            dispatch_started_at=intent_row["dispatch_started_at"],
            completed_at=now,
            updated_at=now,
        )
        _insert_event(
            connection,
            operation_id=operation_id,
            event_seq=new_version,
            event_id=reconciliation_id,
            event=OPERATION_EVENT_RECONCILED,
            from_state=state,
            to_state=evidence.observed_outcome,
            reason=reason,
            actor_kind="human",
            actor_id=actor.actor_id,
            worker_id=None,
            fencing_token=None,
            lifecycle_version=None,
            version=new_version,
            external_operation_id=evidence.external_operation_id,
            metadata_json=metadata_json,
            created_at=now,
        )
        return OperationIntentResult(
            record=_refresh_record(connection, operation_id),
            applied=True,
            replayed=False,
        )

    return _execute_write(operation)


__all__ = [
    "ALLOWED_RECONCILIATION_METADATA_KEYS",
    "AUDIT_TABLE",
    "FINGERPRINT_VERSION",
    "INTENT_TABLE",
    "OPERATION_AUDIT_EVENTS",
    "OPERATION_CLASSES",
    "OPERATION_INTENT_STATES",
    "OPERATION_SCOPES",
    "REASON_CODES",
    "TERMINAL_OPERATION_INTENT_STATES",
    "UNRESOLVED_OPERATION_INTENT_STATES",
    "OperationIntentAuditEvent",
    "OperationIntentAuthorizationError",
    "OperationIntentConflictError",
    "OperationIntentError",
    "OperationIntentEvidenceError",
    "OperationIntentMetadataError",
    "OperationIntentNotFoundError",
    "OperationIntentPersistenceError",
    "OperationIntentPolicyError",
    "OperationIntentReconciliationRequiredError",
    "OperationIntentRecord",
    "OperationIntentResult",
    "OperationIntentValidationError",
    "OperationIntentVersionConflictError",
    "ReconciliationEvidenceAuthority",
    "VerifiedOperationEvidence",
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
]
