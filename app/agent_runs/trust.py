"""Trusted Worker identity policy boundary (C3b, prototype trust only).

This module implements the non-executable in-process prototype described in
``docs/adr/0007-agent-worker-trust-isolation.md``. It issues, verifies,
rotates, and revokes short-lived scoped Worker service credentials while
storing only cryptographic digests in memory. It defines no Worker process,
HTTP route, default account, default secret, environment provisioning, or
execution capability, and it is deliberately not wired into
``app.agent_runs.worker.resolve_worker_principal`` (which remains fail-closed).

The prototype protects against forged principals from request/card input,
role-string spoofing, raw bearer tokens presented as Worker proof, direct
``WorkerPrincipal`` construction, replay of expired/revoked/rotated
credentials, foreign-authority credentials, and scope expansion. It does not
defend against malicious code already executing inside this trusted Python
process, and it is not production service authentication.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass, field

from app.security_logging import log_security_event


EVENT_CREDENTIAL_ISSUED = "agent_worker.credential.issued"
EVENT_CREDENTIAL_VERIFIED = "agent_worker.credential.verified"
EVENT_CREDENTIAL_REJECTED = "agent_worker.credential.rejected"
EVENT_CREDENTIAL_REVOKED = "agent_worker.credential.revoked"
EVENT_CREDENTIAL_ROTATED = "agent_worker.credential.rotated"

REASON_INVALID_CREDENTIAL = "invalid_credential"
REASON_EXPIRED_CREDENTIAL = "expired_credential"
REASON_REVOKED_CREDENTIAL = "revoked_credential"
REASON_INSUFFICIENT_SCOPE = "insufficient_scope"
REASON_DIRECT_CONSTRUCTION = "direct_principal_construction_forbidden"
REASON_INVALID_REQUEST = "invalid_request"

WORKER_SCOPES = frozenset(
    {
        "worker.select",
        "worker.claim",
        "run.prepare",
        "run.execute",
        "run.cleanup",
    }
)

_MAX_WORKER_ID_LENGTH = 128
_CREDENTIAL_SECRET_BYTES = 32
_CREDENTIAL_ID_BYTES = 24
_AUTHORITY_ID_BYTES = 16

_PRINCIPAL_MINT_TOKEN = object()


class WorkerTrustError(Exception):
    """Sanitized Worker trust failure with a fixed machine-readable reason."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _is_non_negative_int(value) -> bool:
    return type(value) is int and value >= 0


def _is_valid_worker_id(value) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= _MAX_WORKER_ID_LENGTH
        and bool(value.strip())
        and all(character.isprintable() for character in value)
    )


def _is_valid_credential_id(value) -> bool:
    return (
        isinstance(value, str)
        and 1 <= len(value) <= _MAX_WORKER_ID_LENGTH
        and bool(value.strip())
        and all(character.isprintable() for character in value)
    )


def _validate_scopes(scopes) -> frozenset[str]:
    if isinstance(scopes, (str, bytes)) or not isinstance(
        scopes,
        (frozenset, set, tuple, list),
    ):
        raise WorkerTrustError(
            REASON_INVALID_REQUEST,
            "Worker scopes must be an explicit collection of known scopes.",
        )

    if not all(isinstance(scope, str) for scope in scopes):
        raise WorkerTrustError(
            REASON_INVALID_REQUEST,
            "Worker scopes must be strings.",
        )

    normalized = frozenset(scopes)
    if not normalized or not normalized <= WORKER_SCOPES:
        raise WorkerTrustError(
            REASON_INVALID_REQUEST,
            "Worker scopes must be a non-empty subset of approved Worker scopes.",
        )
    return normalized


def _digest_secret(secret: str) -> bytes:
    return hashlib.sha256(secret.encode("utf-8")).digest()


def _emit(
    event: str,
    *,
    outcome: str,
    reason: str | None = None,
    worker_id: str | None = None,
    credential_id: str | None = None,
) -> None:
    metadata: dict[str, object] = {}

    if reason is not None:
        metadata["reason"] = reason
    if worker_id is not None:
        metadata["worker_id"] = worker_id
    if credential_id is not None:
        metadata["credential_id"] = credential_id

    log_security_event(event, outcome=outcome, actor=None, **metadata)


@dataclass(frozen=True)
class WorkerCredential:
    """Short-lived opaque Worker service credential (secret redacted in repr)."""

    credential_id: str
    secret: str = field(repr=False)
    worker_id: str
    scopes: frozenset[str]
    issued_at: int
    expires_at: int
    generation: int
    authority_id: str = field(repr=False)


@dataclass
class _CredentialRecord:
    """Authority-side metadata; stores only a secret digest, never plaintext."""

    credential_id: str
    worker_id: str
    scopes: frozenset[str]
    issued_at: int
    expires_at: int
    generation: int
    secret_digest: bytes
    revoked: bool = False
    revoked_at: int | None = None


class WorkerPrincipal:
    """Sealed, non-user Worker service principal minted only by an authority.

    Direct construction always fails. Only
    :class:`WorkerIdentityAuthority.verify_credential` can mint an instance via
    the module-private token, and the resulting object is immutable and has no
    ``role``, ``user_id``, or admin flag.
    """

    __slots__ = (
        "worker_id",
        "scopes",
        "credential_id",
        "issued_at",
        "expires_at",
        "generation",
    )

    def __init__(self, *args, **kwargs) -> None:
        raise WorkerTrustError(
            REASON_DIRECT_CONSTRUCTION,
            "WorkerPrincipal cannot be constructed directly.",
        )

    @classmethod
    def _mint(
        cls,
        *,
        token,
        worker_id: str,
        scopes: frozenset[str],
        credential_id: str,
        issued_at: int,
        expires_at: int,
        generation: int,
    ) -> "WorkerPrincipal":
        if token is not _PRINCIPAL_MINT_TOKEN:
            raise WorkerTrustError(
                REASON_DIRECT_CONSTRUCTION,
                "WorkerPrincipal cannot be constructed directly.",
            )

        principal = object.__new__(cls)
        object.__setattr__(principal, "worker_id", worker_id)
        object.__setattr__(principal, "scopes", scopes)
        object.__setattr__(principal, "credential_id", credential_id)
        object.__setattr__(principal, "issued_at", issued_at)
        object.__setattr__(principal, "expires_at", expires_at)
        object.__setattr__(principal, "generation", generation)
        return principal

    def __setattr__(self, name, value) -> None:
        raise AttributeError("WorkerPrincipal is immutable.")

    def __delattr__(self, name) -> None:
        raise AttributeError("WorkerPrincipal is immutable.")

    def __repr__(self) -> str:
        return (
            "WorkerPrincipal("
            f"worker_id={self.worker_id!r}, "
            f"credential_id={self.credential_id!r}, "
            f"scopes={self.scopes!r}, "
            f"issued_at={self.issued_at!r}, "
            f"expires_at={self.expires_at!r}, "
            f"generation={self.generation!r})"
        )


class WorkerIdentityAuthority:
    """Explicit in-process authority for prototype Worker credentials.

    The authority has no default account, singleton secret, environment
    credential, or HTTP route. Callers must configure it explicitly in the
    trusted composition root (or in isolated tests) with a bounded maximum TTL.
    """

    def __init__(self, max_ttl_seconds: int) -> None:
        if (
            type(max_ttl_seconds) is not int
            or max_ttl_seconds <= 0
        ):
            raise WorkerTrustError(
                REASON_INVALID_REQUEST,
                "max_ttl_seconds must be a positive integer.",
            )

        self._max_ttl_seconds = max_ttl_seconds
        self._authority_id = secrets.token_urlsafe(_AUTHORITY_ID_BYTES)
        self._records: dict[str, _CredentialRecord] = {}

    def _validate_ttl(self, ttl_seconds) -> None:
        if (
            type(ttl_seconds) is not int
            or ttl_seconds <= 0
            or ttl_seconds > self._max_ttl_seconds
        ):
            raise WorkerTrustError(
                REASON_INVALID_REQUEST,
                "ttl_seconds must be a positive integer within the authority "
                "maximum TTL.",
            )

    def _new_credential_id(self) -> str:
        while True:
            candidate = "wc_" + secrets.token_urlsafe(_CREDENTIAL_ID_BYTES)
            if candidate not in self._records:
                return candidate

    def _new_secret(self) -> str:
        return secrets.token_urlsafe(_CREDENTIAL_SECRET_BYTES)

    def _mint_record(
        self,
        *,
        worker_id: str,
        scopes: frozenset[str],
        now: int,
        ttl_seconds: int,
        generation: int,
    ) -> tuple[WorkerCredential, _CredentialRecord]:
        credential_id = self._new_credential_id()
        secret = self._new_secret()
        digest = _digest_secret(secret)
        expires_at = now + ttl_seconds

        record = _CredentialRecord(
            credential_id=credential_id,
            worker_id=worker_id,
            scopes=scopes,
            issued_at=now,
            expires_at=expires_at,
            generation=generation,
            secret_digest=digest,
        )
        credential = WorkerCredential(
            credential_id=credential_id,
            secret=secret,
            worker_id=worker_id,
            scopes=scopes,
            issued_at=now,
            expires_at=expires_at,
            generation=generation,
            authority_id=self._authority_id,
        )
        return credential, record

    def issue_credential(
        self,
        *,
        worker_id: str,
        scopes,
        now: int,
        ttl_seconds: int,
    ) -> WorkerCredential:
        """Issue a scoped short-lived credential for one Worker identity."""

        try:
            if not _is_valid_worker_id(worker_id):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "worker_id must be a non-empty bounded printable string.",
                )
            if not _is_non_negative_int(now):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "now must be a non-negative integer timestamp.",
                )
            self._validate_ttl(ttl_seconds)
            normalized_scopes = _validate_scopes(scopes)
        except WorkerTrustError as error:
            _emit(
                EVENT_CREDENTIAL_REJECTED,
                outcome="failure",
                reason=error.reason,
            )
            raise

        credential, record = self._mint_record(
            worker_id=worker_id,
            scopes=normalized_scopes,
            now=now,
            ttl_seconds=ttl_seconds,
            generation=1,
        )
        self._records[record.credential_id] = record

        _emit(
            EVENT_CREDENTIAL_ISSUED,
            outcome="success",
            worker_id=worker_id,
            credential_id=record.credential_id,
        )
        return credential

    def verify_credential(
        self,
        *,
        credential,
        required_scope: str,
        now: int,
    ) -> WorkerPrincipal:
        """Verify a credential and mint a sealed principal, or fail closed."""

        try:
            if not _is_non_negative_int(now):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "now must be a non-negative integer timestamp.",
                )
            if (
                not isinstance(required_scope, str)
                or required_scope not in WORKER_SCOPES
            ):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "required_scope must be a known Worker scope.",
                )
            if type(credential) is not WorkerCredential:
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is invalid.",
                )
            if (
                not _is_valid_credential_id(credential.credential_id)
                or not isinstance(credential.secret, str)
                or not isinstance(credential.authority_id, str)
            ):
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is invalid.",
                )
            if not hmac.compare_digest(
                credential.authority_id.encode("utf-8"),
                self._authority_id.encode("utf-8"),
            ):
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is invalid.",
                )

            record = self._records.get(credential.credential_id)
            if record is None:
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is invalid.",
                )

            presented_digest = _digest_secret(credential.secret)
            if not hmac.compare_digest(
                presented_digest,
                record.secret_digest,
            ):
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is invalid.",
                )

            if record.revoked:
                raise WorkerTrustError(
                    REASON_REVOKED_CREDENTIAL,
                    "Worker credential has been revoked.",
                )
            if now >= record.expires_at:
                raise WorkerTrustError(
                    REASON_EXPIRED_CREDENTIAL,
                    "Worker credential has expired.",
                )
            if now < record.issued_at:
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is not valid yet.",
                )
            if required_scope not in record.scopes:
                raise WorkerTrustError(
                    REASON_INSUFFICIENT_SCOPE,
                    "Worker credential does not grant the required scope.",
                )
        except WorkerTrustError as error:
            _emit(
                EVENT_CREDENTIAL_REJECTED,
                outcome="failure",
                reason=error.reason,
            )
            raise

        _emit(
            EVENT_CREDENTIAL_VERIFIED,
            outcome="success",
            worker_id=record.worker_id,
            credential_id=record.credential_id,
        )
        return WorkerPrincipal._mint(
            token=_PRINCIPAL_MINT_TOKEN,
            worker_id=record.worker_id,
            scopes=record.scopes,
            credential_id=record.credential_id,
            issued_at=record.issued_at,
            expires_at=record.expires_at,
            generation=record.generation,
        )

    def revoke_credential(self, *, credential_id: str, now: int) -> None:
        """Immediately and idempotently revoke one credential by ID."""

        try:
            if not _is_non_negative_int(now):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "now must be a non-negative integer timestamp.",
                )
            if not _is_valid_credential_id(credential_id):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "credential_id must be a bounded printable identifier.",
                )
            record = self._records.get(credential_id)
            if record is None:
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is invalid.",
                )
        except WorkerTrustError as error:
            _emit(
                EVENT_CREDENTIAL_REJECTED,
                outcome="failure",
                reason=error.reason,
            )
            raise

        if not record.revoked:
            record.revoked = True
            record.revoked_at = now

        _emit(
            EVENT_CREDENTIAL_REVOKED,
            outcome="success",
            worker_id=record.worker_id,
            credential_id=record.credential_id,
        )

    def rotate_credential(
        self,
        *,
        credential_id: str,
        now: int,
        ttl_seconds: int,
    ) -> WorkerCredential:
        """Issue a new generation for the same Worker/scopes and revoke old."""

        try:
            if not _is_non_negative_int(now):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "now must be a non-negative integer timestamp.",
                )
            if not _is_valid_credential_id(credential_id):
                raise WorkerTrustError(
                    REASON_INVALID_REQUEST,
                    "credential_id must be a bounded printable identifier.",
                )
            self._validate_ttl(ttl_seconds)

            record = self._records.get(credential_id)
            if record is None:
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is invalid.",
                )
            if record.revoked:
                raise WorkerTrustError(
                    REASON_REVOKED_CREDENTIAL,
                    "Worker credential has been revoked.",
                )
            if now >= record.expires_at:
                raise WorkerTrustError(
                    REASON_EXPIRED_CREDENTIAL,
                    "Worker credential has expired.",
                )
            if now < record.issued_at:
                raise WorkerTrustError(
                    REASON_INVALID_CREDENTIAL,
                    "Worker credential is not valid yet.",
                )
        except WorkerTrustError as error:
            _emit(
                EVENT_CREDENTIAL_REJECTED,
                outcome="failure",
                reason=error.reason,
            )
            raise

        new_credential, new_record = self._mint_record(
            worker_id=record.worker_id,
            scopes=record.scopes,
            now=now,
            ttl_seconds=ttl_seconds,
            generation=record.generation + 1,
        )
        record.revoked = True
        record.revoked_at = now
        self._records[new_record.credential_id] = new_record

        _emit(
            EVENT_CREDENTIAL_ROTATED,
            outcome="success",
            worker_id=record.worker_id,
            credential_id=new_record.credential_id,
        )
        return new_credential


__all__ = [
    "EVENT_CREDENTIAL_ISSUED",
    "EVENT_CREDENTIAL_REJECTED",
    "EVENT_CREDENTIAL_REVOKED",
    "EVENT_CREDENTIAL_ROTATED",
    "EVENT_CREDENTIAL_VERIFIED",
    "REASON_DIRECT_CONSTRUCTION",
    "REASON_EXPIRED_CREDENTIAL",
    "REASON_INSUFFICIENT_SCOPE",
    "REASON_INVALID_CREDENTIAL",
    "REASON_INVALID_REQUEST",
    "REASON_REVOKED_CREDENTIAL",
    "WORKER_SCOPES",
    "WorkerCredential",
    "WorkerIdentityAuthority",
    "WorkerPrincipal",
    "WorkerTrustError",
]
