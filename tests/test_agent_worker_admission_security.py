"""C8c-1 adversarial security tests for Worker credential admission.

Design record: ``docs/adr/0012-c8c1-worker-admission-security-findings.md``.

These tests exercise ``worker.admit_worker_credential`` and its adjacent
authorization boundaries with isolated synthetic credentials, in-memory
authorities, and the autouse temporary SQLite database from
``tests/conftest.py``. They never touch real ``cards.db``, ``.env``, the
existing ``web/`` directory, or the existing stash, and they start no Worker,
network call, subprocess, container, Git operation, or LLM request.

Failures are expected for confirmed C8c-1 defects documented in the findings
ADR; every failure is classified there. All other tests are deterministic
regression/security checks.
"""

from __future__ import annotations

import ast
import inspect
import logging
import traceback
from dataclasses import replace
from types import SimpleNamespace

import pytest

import app.auth as auth
import database
from app import agent_runner
from app.agent_runs import isolation, lifecycle, trust, worker
from app.agent_runs.service import AgentRunRecord


FORBIDDEN_EXECUTION_IMPORTS = frozenset(
    {
        "asyncio",
        "concurrent",
        "ctypes",
        "docker",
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
ADMISSION_FORBIDDEN_CALLS = frozenset(
    {
        "issue_credential",
        "revoke_credential",
        "rotate_credential",
        "get_connection",
        "log_security_event",
    }
)


def _authority(*, max_ttl_seconds: int = 900):
    return trust.WorkerIdentityAuthority(max_ttl_seconds=max_ttl_seconds)


def _issue(
    authority,
    *,
    worker_id: str = "worker-local-1",
    scopes=("worker.select",),
    now: int = 1_000,
    ttl_seconds: int = 120,
):
    return authority.issue_credential(
        worker_id=worker_id,
        scopes=frozenset(scopes),
        now=now,
        ttl_seconds=ttl_seconds,
    )


def _admit(
    authority,
    credential,
    *,
    required_scope="worker.select",
    now: int = 1_010,
    expected_worker_id=None,
):
    return worker.admit_worker_credential(
        authority=authority,
        credential=credential,
        required_scope=required_scope,
        now=now,
        expected_worker_id=expected_worker_id,
    )


def _security_payloads(caplog) -> list[dict]:
    return [
        getattr(record, "security", {})
        for record in caplog.records
        if isinstance(getattr(record, "security", None), dict)
    ]


def _assert_no_secret_in_logs(caplog, *secrets: str) -> None:
    for record in caplog.records:
        rendered = (
            record.getMessage()
            + " "
            + str(getattr(record, "security", {}))
            + " "
            + str(record.args)
        )
        for secret in secrets:
            assert secret not in rendered


def _all_table_counts() -> dict[str, int]:
    connection = database.get_connection()
    try:
        names = [
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            ).fetchall()
        ]
        return {
            name: connection.execute(
                f'SELECT COUNT(*) FROM "{name}"'
            ).fetchone()[0]
            for name in names
        }
    finally:
        connection.close()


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


def _create_agent(username: str) -> int:
    return database.create_user(
        username,
        "isolated-test-password-hash",
        "agent",
        "2026-01-01T00:00:00+00:00",
    )


def _create_card(*, assignee_id: int, title: str = "Security card") -> int:
    return database.create_card(
        {
            "id": 0,
            "title": title,
            "description": "Synthetic admission security card",
            "status": "ready",
            "assignee": None,
            "assignee_id": assignee_id,
        }
    )


def _synthetic_run(**overrides) -> AgentRunRecord:
    values = {
        "run_id": 7,
        "card_id": 11,
        "agent_id": 13,
        "requested_by": 17,
        "idempotency_key": "c8c1-synthetic-idempotency-key",
        "claim_state": "claimed",
        "fencing_token": 5,
        "lease_expires_at": 5_000,
        "heartbeat_at": 1_000,
        "created_at": 1_000,
        "updated_at": 1_000,
    }
    values.update(overrides)
    return AgentRunRecord(**values)


def _authority_record_state(authority) -> dict:
    return {
        credential_id: (
            record.worker_id,
            record.scopes,
            record.issued_at,
            record.expires_at,
            record.generation,
            record.secret_digest,
            record.revoked,
            record.revoked_at,
        )
        for credential_id, record in authority._records.items()
    }


def _forge_principal(**fields) -> trust.WorkerPrincipal:
    forged = object.__new__(trust.WorkerPrincipal)
    for name, value in fields.items():
        object.__setattr__(forged, name, value)
    return forged


# ---------------------------------------------------------------------------
# Authority and credential shape / forgery boundaries
# ---------------------------------------------------------------------------


def test_missing_malformed_and_duck_typed_authorities_rejected(caplog):
    authority = _authority()
    credential = _issue(authority)
    caplog.set_level(logging.INFO, logger="cards.security")
    duck_calls = []

    class DuckAuthority:
        def verify_credential(self, **kwargs):
            duck_calls.append(kwargs)
            return None

    class DerivedAuthority(trust.WorkerIdentityAuthority):
        pass

    derived = DerivedAuthority(max_ttl_seconds=900)
    derived_credential = _issue(derived)

    bad_authorities = (
        None,
        "",
        " ",
        "authority",
        b"authority",
        0,
        123,
        True,
        1.5,
        object(),
        {},
        [],
        (),
        DuckAuthority(),
        trust.WorkerIdentityAuthority,
        derived,
    )
    for bad in bad_authorities:
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            _admit(bad, credential)
        assert rejected.value.reason == "invalid_request"
        assert credential.secret not in str(rejected.value)
        assert credential.secret not in repr(rejected.value)

    with pytest.raises(worker.AgentWorkerAuthorizationError) as derived_error:
        _admit(derived, derived_credential)
    assert derived_error.value.reason == "invalid_request"
    assert derived_credential.secret not in str(derived_error.value)

    assert duck_calls == []
    assert all(
        credential.secret not in record.getMessage()
        for record in caplog.records
    )


def test_forged_subclassed_and_duck_typed_credentials_rejected(caplog):
    authority = _authority()
    credential = _issue(authority)
    caplog.set_level(logging.INFO, logger="cards.security")

    class DerivedCredential(trust.WorkerCredential):
        pass

    class DerivedPrincipal(trust.WorkerPrincipal):
        pass

    derived_credential = DerivedCredential(
        credential_id=credential.credential_id,
        secret=credential.secret,
        worker_id=credential.worker_id,
        scopes=credential.scopes,
        issued_at=credential.issued_at,
        expires_at=credential.expires_at,
        generation=credential.generation,
        authority_id=credential.authority_id,
    )
    duck_credential = SimpleNamespace(
        credential_id=credential.credential_id,
        secret=credential.secret,
        worker_id=credential.worker_id,
        scopes=credential.scopes,
        issued_at=credential.issued_at,
        expires_at=credential.expires_at,
        generation=credential.generation,
        authority_id=credential.authority_id,
    )
    forged_principal = object.__new__(trust.WorkerPrincipal)
    derived_principal = object.__new__(DerivedPrincipal)

    forged_credentials = (
        None,
        "",
        " ",
        "Bearer synthetic-token",
        b"worker.select",
        0,
        1,
        True,
        1.5,
        [],
        {},
        set(),
        (),
        SimpleNamespace(),
        duck_credential,
        derived_credential,
        worker.WorkerPrincipal(worker_id="worker-local-1"),
        trust.WorkerPrincipal,
        forged_principal,
        derived_principal,
        object(),
    )
    for forged in forged_credentials:
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            _admit(authority, forged)
        assert rejected.value.reason == "invalid_credential"
        assert credential.secret not in str(rejected.value)
        assert credential.secret not in repr(rejected.value)

    _assert_no_secret_in_logs(
        caplog,
        credential.secret,
        credential.authority_id,
    )


def test_foreign_authority_and_cross_authority_replay_rejected(caplog):
    authority_a = _authority()
    authority_b = _authority()
    authority_c = _authority()
    credential_a = _issue(
        authority_a,
        worker_id="worker-shared",
        scopes=("worker.select",),
    )
    credential_b = _issue(
        authority_b,
        worker_id="worker-shared",
        scopes=("worker.select",),
    )
    caplog.set_level(logging.INFO, logger="cards.security")

    assert credential_a.credential_id != credential_b.credential_id
    assert credential_a.secret != credential_b.secret
    assert credential_a.authority_id != credential_b.authority_id

    before_a = _authority_record_state(authority_a)
    before_b = _authority_record_state(authority_b)
    before_c = _authority_record_state(authority_c)

    for authority, candidate in (
        (authority_a, credential_b),
        (authority_b, credential_a),
        (authority_c, credential_a),
        (authority_c, credential_b),
    ):
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            _admit(authority, candidate)
        assert rejected.value.reason == "invalid_credential"
        assert candidate.secret not in str(rejected.value)

    assert _admit(authority_a, credential_a).worker_id == "worker-shared"
    assert _admit(authority_b, credential_b).worker_id == "worker-shared"
    assert _authority_record_state(authority_a) == before_a
    assert _authority_record_state(authority_b) == before_b
    assert _authority_record_state(authority_c) == before_c
    _assert_no_secret_in_logs(
        caplog,
        credential_a.secret,
        credential_b.secret,
    )


def test_altered_credential_fields_do_not_change_authoritative_identity(caplog):
    authority = _authority()
    credential = _issue(
        authority,
        worker_id="worker-a",
        scopes=("worker.select",),
        now=1_000,
        ttl_seconds=60,
    )
    second = _issue(
        authority,
        worker_id="worker-b",
        scopes=("worker.select",),
        now=1_000,
        ttl_seconds=60,
    )
    caplog.set_level(logging.INFO, logger="cards.security")

    invalid_tampering = (
        replace(credential, credential_id="unknown-credential-id"),
        replace(credential, credential_id=second.credential_id),
        replace(credential, secret=credential.secret + "-tampered"),
        replace(credential, secret=second.secret),
        replace(credential, authority_id="foreign-authority-id"),
    )
    for candidate in invalid_tampering:
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            _admit(authority, candidate)
        assert rejected.value.reason == "invalid_credential"
        assert candidate.secret not in str(rejected.value)

    metadata_tampering = (
        replace(credential, worker_id="worker-victim"),
        replace(credential, scopes=frozenset({"run.execute"})),
        replace(credential, issued_at=0),
        replace(credential, expires_at=99_999),
        replace(credential, generation=99),
    )
    for candidate in metadata_tampering:
        principal = _admit(
            authority,
            candidate,
            required_scope="worker.select",
            now=1_010,
            expected_worker_id="worker-a",
        )
        assert principal.worker_id == "worker-a"
        assert principal.scopes == frozenset({"worker.select"})
        assert principal.issued_at == 1_000
        assert principal.expires_at == 1_060
        assert principal.generation == 1
        assert principal.credential_id == credential.credential_id

    with pytest.raises(worker.AgentWorkerAuthorizationError) as wrong_worker:
        _admit(
            authority,
            replace(credential, worker_id="worker-victim"),
            expected_worker_id="worker-victim",
        )
    assert wrong_worker.value.reason == "invalid_credential"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as scope:
        _admit(
            authority,
            replace(credential, scopes=frozenset({"run.execute"})),
            required_scope="run.execute",
        )
    assert scope.value.reason == "insufficient_scope"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as expiry:
        _admit(
            authority,
            replace(credential, expires_at=99_999),
            now=1_060,
        )
    assert expiry.value.reason == "expired_credential"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as not_yet:
        _admit(
            authority,
            replace(credential, issued_at=0),
            now=999,
        )
    assert not_yet.value.reason == "invalid_credential"

    _assert_no_secret_in_logs(
        caplog,
        credential.secret,
        second.secret,
    )


def test_mutation_attempts_do_not_alter_authoritative_verification(caplog):
    authority = _authority()
    frozen_credential = _issue(authority, worker_id="worker-a")
    caplog.set_level(logging.INFO, logger="cards.security")

    with pytest.raises(AttributeError):
        frozen_credential.secret = "mutated-secret"
    with pytest.raises(AttributeError):
        frozen_credential.worker_id = "worker-victim"
    assert frozen_credential.worker_id == "worker-a"

    identity_mutated = _issue(authority, worker_id="worker-a")
    object.__setattr__(identity_mutated, "worker_id", "worker-victim")
    principal = _admit(authority, identity_mutated)
    assert principal.worker_id == "worker-a"
    with pytest.raises(worker.AgentWorkerAuthorizationError) as mismatch:
        _admit(
            authority,
            identity_mutated,
            expected_worker_id="worker-victim",
        )
    assert mismatch.value.reason == "invalid_credential"

    scope_mutated = _issue(authority, worker_id="worker-a")
    object.__setattr__(
        scope_mutated,
        "scopes",
        frozenset({"run.execute"}),
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as scope:
        _admit(
            authority,
            scope_mutated,
            required_scope="run.execute",
        )
    assert scope.value.reason == "insufficient_scope"

    secret_mutated = _issue(authority, worker_id="worker-a")
    object.__setattr__(secret_mutated, "secret", "mutated-secret-value")
    with pytest.raises(worker.AgentWorkerAuthorizationError) as invalid:
        _admit(authority, secret_mutated)
    assert invalid.value.reason == "invalid_credential"
    assert "mutated-secret-value" not in str(invalid.value)
    assert "mutated-secret-value" not in repr(invalid.value)
    _assert_no_secret_in_logs(caplog, "mutated-secret-value")


# ---------------------------------------------------------------------------
# Time, lifecycle, revocation, and scope boundaries
# ---------------------------------------------------------------------------


def test_expiry_and_not_before_boundaries_with_timestamp_types():
    authority = _authority()
    credential = _issue(
        authority,
        now=1_000,
        ttl_seconds=60,
    )

    assert _admit(authority, credential, now=1_000).expires_at == 1_060
    assert _admit(authority, credential, now=1_059).worker_id == "worker-local-1"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as expired:
        _admit(authority, credential, now=1_060)
    assert expired.value.reason == "expired_credential"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as not_yet:
        _admit(authority, credential, now=999)
    assert not_yet.value.reason == "invalid_credential"

    zero_credential = _issue(
        authority,
        now=0,
        ttl_seconds=1,
    )
    assert _admit(authority, zero_credential, now=0).issued_at == 0
    with pytest.raises(worker.AgentWorkerAuthorizationError) as zero_expired:
        _admit(authority, zero_credential, now=1)
    assert zero_expired.value.reason == "expired_credential"

    class IntLike(int):
        pass

    invalid_times = (
        None,
        "1000",
        1000.0,
        True,
        False,
        -1,
        [],
        {},
        (),
        object(),
        IntLike(1000),
    )
    for bad_now in invalid_times:
        with pytest.raises(worker.AgentWorkerValidationError) as invalid:
            _admit(authority, credential, now=bad_now)
        assert invalid.value.reason == "invalid_request"


def test_revocation_and_rotation_deny_old_credentials_and_audit_safely(
    caplog,
):
    caplog.set_level(logging.INFO, logger="cards.security")
    authority = _authority()
    credential = _issue(authority, now=1_000, ttl_seconds=120)
    assert _admit(authority, credential, now=1_010).worker_id == "worker-local-1"

    authority.revoke_credential(
        credential_id=credential.credential_id,
        now=1_020,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as revoked:
        _admit(authority, credential, now=1_020)
    assert revoked.value.reason == "revoked_credential"

    # Revocation is idempotent and remains effective on repeated attempts.
    authority.revoke_credential(
        credential_id=credential.credential_id,
        now=1_030,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as repeated:
        _admit(authority, credential, now=1_040)
    assert repeated.value.reason == "revoked_credential"

    rotation_authority = _authority()
    old = _issue(rotation_authority, now=1_000, ttl_seconds=120)
    middle = rotation_authority.rotate_credential(
        credential_id=old.credential_id,
        now=1_030,
        ttl_seconds=60,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as old_replay:
        _admit(rotation_authority, old, now=1_040)
    assert old_replay.value.reason == "revoked_credential"
    assert _admit(rotation_authority, middle, now=1_040).generation == 2

    newest = rotation_authority.rotate_credential(
        credential_id=middle.credential_id,
        now=1_050,
        ttl_seconds=60,
    )
    for retired in (old, middle):
        with pytest.raises(worker.AgentWorkerAuthorizationError) as retired_replay:
            _admit(rotation_authority, retired, now=1_060)
        assert retired_replay.value.reason == "revoked_credential"
    assert _admit(rotation_authority, newest, now=1_060).generation == 3

    expired_authority = _authority()
    expired = _issue(expired_authority, now=1_000, ttl_seconds=10)
    with pytest.raises(trust.WorkerTrustError) as rotate_expired:
        expired_authority.rotate_credential(
            credential_id=expired.credential_id,
            now=1_010,
            ttl_seconds=10,
        )
    assert rotate_expired.value.reason == "expired_credential"
    with pytest.raises(worker.AgentWorkerAuthorizationError) as expired_use:
        _admit(expired_authority, expired, now=1_010)
    assert expired_use.value.reason == "expired_credential"

    _assert_no_secret_in_logs(
        caplog,
        credential.secret,
        old.secret,
        middle.secret,
        newest.secret,
        expired.secret,
    )


def test_valid_credential_reverification_is_permitted_within_lifetime(caplog):
    caplog.set_level(logging.INFO, logger="cards.security")
    authority = _authority()
    credential = _issue(authority, worker_id="worker-a", now=1_000, ttl_seconds=60)

    first = _admit(authority, credential, now=1_005, expected_worker_id="worker-a")
    second = _admit(authority, credential, now=1_010, expected_worker_id="worker-a")

    assert type(first) is trust.WorkerPrincipal
    assert type(second) is trust.WorkerPrincipal
    assert first.worker_id == second.worker_id == "worker-a"
    assert first.credential_id == second.credential_id == credential.credential_id
    assert first.scopes == second.scopes == frozenset({"worker.select"})
    assert first.issued_at == second.issued_at == 1_000
    assert first.expires_at == second.expires_at == 1_060
    assert first.generation == second.generation == 1

    verified_events = [
        payload
        for payload in _security_payloads(caplog)
        if payload.get("event") == trust.EVENT_CREDENTIAL_VERIFIED
        and payload.get("credential_id") == credential.credential_id
    ]
    assert len(verified_events) >= 2

    with pytest.raises(worker.AgentWorkerAuthorizationError) as expired:
        _admit(authority, credential, now=1_060)
    assert expired.value.reason == "expired_credential"

    authority.revoke_credential(
        credential_id=credential.credential_id,
        now=1_015,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as revoked:
        _admit(authority, credential, now=1_020)
    assert revoked.value.reason == "revoked_credential"
    _assert_no_secret_in_logs(caplog, credential.secret)


def test_scopes_reject_unexpected_unicode_role_and_empty_values():
    authority = _authority()
    credential = _issue(authority)

    invalid_scopes = (
        None,
        "",
        " ",
        "worker.select ",
        " worker.select",
        "worker.select\n",
        "worker.select\x00",
        "worker.select\u200b",
        "worker.sel\u0435ct",
        "WORKER.SELECT",
        "admin",
        "member",
        "agent",
        "merge",
        "deploy",
        "card.approve",
        "card.complete",
        "unknown.scope",
        b"worker.select",
        ["worker.select"],
        {"worker.select"},
        123,
        True,
    )
    for invalid_scope in invalid_scopes:
        with pytest.raises(worker.AgentWorkerValidationError) as rejected:
            _admit(authority, credential, required_scope=invalid_scope)
        assert rejected.value.reason == "invalid_request"

    valid_unicode_worker = "worker-\u0394"
    unicode_credential = _issue(
        authority,
        worker_id=valid_unicode_worker,
        scopes=("worker.select",),
    )
    principal = _admit(
        authority,
        unicode_credential,
        expected_worker_id=valid_unicode_worker,
    )
    assert principal.worker_id == valid_unicode_worker
    with pytest.raises(worker.AgentWorkerAuthorizationError) as unicode_case:
        _admit(
            authority,
            unicode_credential,
            expected_worker_id="worker-\u03b4",
        )
    assert unicode_case.value.reason == "invalid_credential"

    max_length_id = "w" * 128
    max_credential = _issue(
        authority,
        worker_id=max_length_id,
        scopes=("worker.select",),
    )
    assert _admit(
        authority,
        max_credential,
        expected_worker_id=max_length_id,
    ).worker_id == max_length_id

    for bad_worker_id in (
        "",
        "   ",
        "worker\n",
        "worker\x00",
        "worker\u200b",
        "x" * 129,
        123,
        True,
        b"worker",
    ):
        with pytest.raises(worker.AgentWorkerValidationError) as bad_expected:
            _admit(
                authority,
                unicode_credential,
                expected_worker_id=bad_worker_id,
            )
        assert bad_expected.value.reason == "invalid_request"

    for bad_issue_id in (
        "",
        "   ",
        "worker\n",
        "worker\x00",
        "worker\u200b",
        "x" * 129,
    ):
        with pytest.raises(trust.WorkerTrustError) as issue_rejected:
            authority.issue_credential(
                worker_id=bad_issue_id,
                scopes=frozenset({"worker.select"}),
                now=1_000,
                ttl_seconds=60,
            )
        assert issue_rejected.value.reason == "invalid_request"


def test_expected_worker_id_validation_and_exact_binding(caplog):
    caplog.set_level(logging.INFO, logger="cards.security")
    authority = _authority()
    credential = _issue(authority, worker_id="worker-a")

    assert _admit(authority, credential).worker_id == "worker-a"
    assert _admit(
        authority,
        credential,
        expected_worker_id=None,
    ).worker_id == "worker-a"

    for mismatched in (
        "worker-b",
        "Worker-A",
        " worker-a",
        "worker-a ",
        "worker-a.extra",
    ):
        with pytest.raises(worker.AgentWorkerAuthorizationError) as mismatch:
            _admit(
                authority,
                credential,
                expected_worker_id=mismatched,
            )
        assert mismatch.value.reason == "invalid_credential"

    for malformed in (
        "",
        " ",
        "   ",
        "\t",
        "worker\na",
        "worker\x00a",
        "worker\u200ba",
        123,
        True,
        [],
        {},
        b"worker-a",
        "y" * 129,
    ):
        with pytest.raises(worker.AgentWorkerValidationError) as invalid:
            _admit(
                authority,
                credential,
                expected_worker_id=malformed,
            )
        assert invalid.value.reason == "invalid_request"

    _assert_no_secret_in_logs(caplog, credential.secret)


# ---------------------------------------------------------------------------
# Human identity separation and Worker selection/claim bypass attempts
# ---------------------------------------------------------------------------


def test_human_session_tokens_roles_and_plain_principals_rejected(
    seeded_users,
    seeded_agent,
    caplog,
):
    authority = _authority()
    member_token = auth.issue_token(seeded_users["member"]["id"])
    agent_token = auth.issue_token(seeded_agent["id"])
    caplog.set_level(logging.INFO, logger="cards.security")

    before_counts = _all_table_counts()
    before_records = _authority_record_state(authority)

    human_or_role_inputs = (
        member_token,
        f"Bearer {member_token}",
        agent_token,
        f"Bearer {agent_token}",
        {"username": "test-member", "role": "member"},
        {"id": seeded_users["admin"]["id"], "role": "admin"},
        {"worker_id": "worker-a", "role": "agent"},
        {"sub": seeded_agent["id"], "scope": "worker.select"},
        worker.WorkerPrincipal(worker_id="worker-a"),
        object.__new__(trust.WorkerPrincipal),
    )
    for candidate in human_or_role_inputs:
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            _admit(authority, candidate)
        assert rejected.value.reason == "invalid_credential"
        for token in (member_token, agent_token):
            assert token not in str(rejected.value)
            assert token not in repr(rejected.value)

    assert _all_table_counts() == before_counts
    assert _authority_record_state(authority) == before_records
    _assert_no_secret_in_logs(caplog, member_token, agent_token)


def test_forged_principals_bypassing_admission_are_rejected_by_selection_and_claim(
    seeded_users,
    seeded_agent,
    caplog,
):
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)
    authority = _authority()
    credential = _issue(
        authority,
        worker_id="worker-a",
        scopes=("worker.select", "worker.claim"),
    )
    sealed_principal = _admit(authority, credential)

    class DerivedWorkerPrincipal(worker.WorkerPrincipal):
        pass

    derived_worker = object.__new__(DerivedWorkerPrincipal)
    object.__setattr__(derived_worker, "worker_id", "worker-a")

    forged_callers = (
        None,
        "",
        "worker-a",
        {"worker_id": "worker-a", "role": "worker"},
        {"worker_id": "worker-a", "role": "admin"},
        object(),
        [],
        worker.WorkerPrincipal,
        sealed_principal,
        object.__new__(worker.WorkerPrincipal),
        derived_worker,
    )
    before_counts = _all_table_counts()
    caplog.set_level(logging.INFO, logger="cards.security")

    for forged in forged_callers:
        with pytest.raises(worker.AgentWorkerAuthorizationError) as select_error:
            worker.select_ready_candidates(worker=forged, limit=5)
        assert select_error.value.reason == "worker_forbidden"

        with pytest.raises(worker.AgentWorkerAuthorizationError) as claim_error:
            worker.claim_worker_card(
                worker=forged,
                card_id=card_id,
                agent_id=agent_id,
                requested_by=member_id,
                idempotency_key="forged-principal-key",
                now=1_000,
                lease_expires_at=1_600,
            )
        assert claim_error.value.reason == "worker_forbidden"

    assert _all_table_counts() == before_counts
    assert database.get_card(card_id)["status"] == "ready"
    assert _rows("agent_runs") == []
    assert _rows("agent_run_events") == []


def test_legacy_plain_worker_principal_remains_documented_in_process_seam(
    seeded_users,
    seeded_agent,
):
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    card_id = _create_card(assignee_id=agent_id)
    legacy_principal = worker.WorkerPrincipal(worker_id="worker-legacy")

    candidates = worker.select_ready_candidates(
        worker=legacy_principal,
        limit=5,
    )
    assert [(candidate.card_id, candidate.agent_id) for candidate in candidates] == [
        (card_id, agent_id)
    ]
    claim = worker.claim_worker_card(
        worker=legacy_principal,
        card_id=card_id,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="legacy-seam-key",
        now=1_000,
        lease_expires_at=1_600,
    )
    assert claim.created is True
    assert claim.run.card_id == card_id
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 1

    # The external-facing resolver remains fail-closed even for this seam.
    with pytest.raises(worker.AgentWorkerIdentityUnavailableError) as unavailable:
        worker.resolve_worker_principal(credential=legacy_principal)
    assert unavailable.value.reason == "worker_identity_unavailable"


# ---------------------------------------------------------------------------
# Pure verification boundary, no writes, no execution activation
# ---------------------------------------------------------------------------


def test_admission_is_pure_verification_without_issuance_writes_or_execution(
    monkeypatch,
    caplog,
):
    monkeypatch.delenv(agent_runner.AGENT_RUNNER_ENABLED_ENV, raising=False)
    caplog.set_level(logging.INFO, logger="cards.security")
    authority = _authority()
    credential = _issue(
        authority,
        worker_id="worker-a",
        scopes=("worker.select",),
    )
    before_tables = _all_table_counts()
    before_records = _authority_record_state(authority)
    # Exclude the synthetic issuance event from the admission-only event check.
    caplog.clear()

    assert _admit(authority, credential, now=1_010).worker_id == "worker-a"
    assert _admit(authority, credential, now=1_020).worker_id == "worker-a"
    with pytest.raises(worker.AgentWorkerAuthorizationError):
        _admit(
            authority,
            replace(credential, secret=credential.secret + "-bad"),
            now=1_010,
        )
    with pytest.raises(worker.AgentWorkerAuthorizationError):
        _admit(authority, credential, now=credential.expires_at)
    with pytest.raises(worker.AgentWorkerAuthorizationError):
        _admit(authority, credential, required_scope="run.execute")
    with pytest.raises(worker.AgentWorkerAuthorizationError):
        _admit(authority, credential, expected_worker_id="worker-b")

    assert _all_table_counts() == before_tables
    assert _authority_record_state(authority) == before_records
    assert set(authority._records) == {credential.credential_id}

    event_names = {
        payload.get("event") for payload in _security_payloads(caplog)
    }
    assert trust.EVENT_CREDENTIAL_ISSUED not in event_names
    assert trust.EVENT_CREDENTIAL_REVOKED not in event_names
    assert trust.EVENT_CREDENTIAL_ROTATED not in event_names
    assert trust.EVENT_CREDENTIAL_VERIFIED in event_names
    assert trust.EVENT_CREDENTIAL_REJECTED in event_names
    _assert_no_secret_in_logs(caplog, credential.secret)

    for module in (worker, trust):
        tree = ast.parse(inspect.getsource(module))
        imported_roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(
                    alias.name.split(".")[0] for alias in node.names
                )
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_roots.add(node.module.split(".")[0])
        assert imported_roots.isdisjoint(FORBIDDEN_EXECUTION_IMPORTS)

    admission_tree = ast.parse(
        inspect.getsource(worker.admit_worker_credential)
    )
    called_names = set()
    for node in ast.walk(admission_tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            called_names.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            called_names.add(node.func.attr)
    assert called_names.isdisjoint(ADMISSION_FORBIDDEN_CALLS)

    runner = agent_runner.AgentRunner(
        agent_runner.load_agent_runner_config()
    )
    assert runner.enabled is False
    assert runner.running is False
    with pytest.raises(agent_runner.AgentRunnerDisabledError):
        runner.request_execution()


# ---------------------------------------------------------------------------
# Cross-card, cross-run, lease and fencing boundaries
# ---------------------------------------------------------------------------


def test_cross_card_assignment_lease_and_fencing_confusion_rejected(
    seeded_users,
    seeded_agent,
):
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    other_agent_id = _create_agent("other-security-agent")
    principal = worker.WorkerPrincipal(worker_id="worker-claim-security")

    first_card = _create_card(assignee_id=agent_id, title="First")
    second_card = _create_card(assignee_id=agent_id, title="Second")
    other_agent_card = _create_card(assignee_id=other_agent_id, title="Other")
    lease_card = _create_card(assignee_id=agent_id, title="Lease")

    accepted = worker.claim_worker_card(
        worker=principal,
        card_id=first_card,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="cross-card-shared-key",
        now=1_000,
        lease_expires_at=1_600,
    )
    assert accepted.created is True

    with pytest.raises(worker.AgentWorkerIdempotencyConflictError) as cross_card:
        worker.claim_worker_card(
            worker=principal,
            card_id=second_card,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="cross-card-shared-key",
            now=1_000,
            lease_expires_at=1_600,
        )
    assert cross_card.value.reason == "idempotency_key_conflict"

    with pytest.raises(worker.AgentWorkerCardEligibilityError) as assignment:
        worker.claim_worker_card(
            worker=principal,
            card_id=other_agent_card,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="wrong-assignment-key",
            now=1_000,
            lease_expires_at=1_600,
        )
    assert assignment.value.reason == "card_assignment_mismatch"

    lease_claim = worker.claim_worker_card(
        worker=principal,
        card_id=lease_card,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="lease-key",
        now=1_000,
        lease_expires_at=1_100,
    )
    assert lease_claim.created is True

    with pytest.raises(worker.AgentWorkerRecoveryRequiredError) as stale_lease:
        worker.claim_worker_card(
            worker=principal,
            card_id=lease_card,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="lease-key-2",
            now=1_200,
            lease_expires_at=1_800,
        )
    assert stale_lease.value.reason == "stale_claim_recovery_required"
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 2
    assert database.get_card(second_card)["status"] == "ready"
    assert database.get_card(other_agent_card)["status"] == "ready"

    active_run = SimpleNamespace(
        run_id=7,
        card_id=first_card,
        agent_id=agent_id,
        claim_state="claimed",
        fencing_token=5,
        lease_expires_at=2_000,
    )
    isolation.check_run_fencing(
        active_run,
        expected_fencing_token=5,
        now=1_999,
    )
    for expected_token, now, reason in (
        (6, 1_000, "stale_fencing_token"),
        (5, 2_000, "lease_expired"),
        (0, 1_000, "invalid_fencing_context"),
    ):
        with pytest.raises(isolation.IsolationPolicyError) as fencing:
            isolation.check_run_fencing(
                active_run,
                expected_fencing_token=expected_token,
                now=now,
            )
        assert fencing.value.reason == reason

    released_run = SimpleNamespace(
        run_id=7,
        card_id=first_card,
        agent_id=agent_id,
        claim_state="released",
        fencing_token=5,
        lease_expires_at=2_000,
    )
    with pytest.raises(isolation.IsolationPolicyError) as not_active:
        isolation.check_run_fencing(
            released_run,
            expected_fencing_token=5,
            now=1_000,
        )
    assert not_active.value.reason == "claim_not_active"


def test_cross_run_worker_card_fencing_and_lease_confusion_rejected_in_lifecycle():
    authority = _authority()
    worker_a_credential = _issue(
        authority,
        worker_id="worker-a",
        scopes=("run.prepare", "run.execute"),
        ttl_seconds=500,
    )
    worker_b_credential = _issue(
        authority,
        worker_id="worker-b",
        scopes=("run.prepare", "run.execute"),
        ttl_seconds=500,
    )
    run = _synthetic_run()
    record = lifecycle.create_run_lifecycle(
        run=run,
        authority=authority,
        credential=worker_a_credential,
        now=1_010,
    )
    card = {
        "id": 11,
        "title": "Synthetic card",
        "description": "Synthetic description",
        "status": "ready",
        "assignee_id": 13,
    }
    agent_user = {"id": 13, "role": "agent"}

    def transition(
        *,
        credential=worker_a_credential,
        run_record=run,
        card_record=card,
        agent_record=agent_user,
        now=1_020,
    ):
        return lifecycle.transition_run_lifecycle(
            record,
            "running",
            run=run_record,
            card=card_record,
            agent_user=agent_record,
            authority=authority,
            credential=credential,
            now=now,
        )

    with pytest.raises(lifecycle.RunLifecycleAuthorizationError) as wrong_worker:
        transition(credential=worker_b_credential)
    assert wrong_worker.value.reason == "invalid_credential"

    with pytest.raises(lifecycle.RunLifecycleValidationError) as cross_run:
        transition(run_record=_synthetic_run(run_id=8))
    assert cross_run.value.reason == "invalid_request"

    with pytest.raises(lifecycle.RunLifecycleValidationError) as cross_run_card:
        transition(run_record=_synthetic_run(card_id=12))
    assert cross_run_card.value.reason == "invalid_request"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as cross_card:
        transition(card_record={**card, "id": 12})
    assert cross_card.value.reason == "card_not_found"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as assignment:
        transition(card_record={**card, "assignee_id": 14})
    assert assignment.value.reason == "card_assignment_mismatch"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as agent_identity:
        transition(agent_record={"id": 13, "role": "member"})
    assert agent_identity.value.reason == "agent_identity_invalid"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as stale_fence:
        transition(run_record=_synthetic_run(fencing_token=6))
    assert stale_fence.value.reason == "stale_fencing_token"

    with pytest.raises(lifecycle.RunLifecyclePolicyError) as expired_lease:
        transition(
            run_record=_synthetic_run(lease_expires_at=1_010),
            now=1_020,
        )
    assert expired_lease.value.reason == "lease_expired"


# ---------------------------------------------------------------------------
# Fault injection, malformed verification returns, and sanitization
# ---------------------------------------------------------------------------


def test_malformed_verification_returns_wrong_types_rejected_sanitized(
    monkeypatch,
    caplog,
):
    caplog.set_level(logging.INFO, logger="cards.security")
    authority = _authority()
    credential = _issue(authority)
    synthetic_secret = credential.secret

    class DerivedPrincipal(trust.WorkerPrincipal):
        pass

    malformed_returns = (
        None,
        "",
        "principal",
        {},
        [],
        object(),
        SimpleNamespace(
            worker_id="worker-local-1",
            scopes=frozenset({"worker.select"}),
            credential_id=credential.credential_id,
            issued_at=1_000,
            expires_at=1_120,
            generation=1,
        ),
        worker.WorkerPrincipal(worker_id="worker-local-1"),
        trust.WorkerPrincipal,
        object.__new__(DerivedPrincipal),
    )
    for malformed in malformed_returns:
        monkeypatch.setattr(
            authority,
            "verify_credential",
            lambda _value=malformed, **_: _value,
        )
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            _admit(authority, credential)
        assert rejected.value.reason == "invalid_credential"
        assert synthetic_secret not in str(rejected.value)
        assert synthetic_secret not in repr(rejected.value)

    _assert_no_secret_in_logs(caplog, synthetic_secret)


def test_unexpected_authority_exception_is_sanitized_without_secret_leakage(
    monkeypatch,
    caplog,
):
    authority = _authority()
    credential = _issue(authority)
    synthetic_secret = credential.secret
    caplog.set_level(logging.INFO, logger="cards.security")
    before_tables = _all_table_counts()
    before_records = _authority_record_state(authority)

    def exploding_verify(**kwargs):
        raise RuntimeError(
            "sensitive authority failure token=" + synthetic_secret
        )

    monkeypatch.setattr(authority, "verify_credential", exploding_verify)

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, credential)

    assert rejected.value.reason == "invalid_credential"
    rendered = (
        str(rejected.value)
        + " "
        + repr(rejected.value)
        + " "
        + "".join(
            traceback.format_exception(
                type(rejected.value),
                rejected.value,
                rejected.value.__traceback__,
            )
        )
    )
    assert synthetic_secret not in rendered
    assert "sensitive authority failure" not in rendered
    assert _all_table_counts() == before_tables
    assert _authority_record_state(authority) == before_records
    _assert_no_secret_in_logs(
        caplog,
        synthetic_secret,
        "sensitive authority failure",
    )


@pytest.mark.parametrize("field", ["secret", "authority_id"])
def test_malformed_surrogate_credential_fields_fail_sanitized(field, caplog):
    authority = _authority()
    credential = _issue(authority)
    caplog.set_level(logging.INFO, logger="cards.security")
    before_tables = _all_table_counts()
    before_records = _authority_record_state(authority)

    candidate = replace(credential, **{field: "prefix-" + chr(0xD800)})
    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, candidate)
    assert rejected.value.reason == "invalid_credential"
    rendered = (
        str(rejected.value)
        + " "
        + repr(rejected.value)
        + " "
        + "".join(
            traceback.format_exception(
                type(rejected.value),
                rejected.value,
                rejected.value.__traceback__,
            )
        )
    )
    assert "UnicodeEncodeError" not in rendered
    assert "codec" not in rendered
    assert "surrogates not allowed" not in rendered

    assert _all_table_counts() == before_tables
    assert _authority_record_state(authority) == before_records
    for record in caplog.records:
        assert "UnicodeEncodeError" not in record.getMessage()
        assert "surrogates not allowed" not in record.getMessage()


def test_malformed_exact_principal_return_missing_fields_fails_sanitized(
    monkeypatch,
):
    authority = _authority()
    credential = _issue(authority)
    malformed_principal = object.__new__(trust.WorkerPrincipal)
    monkeypatch.setattr(
        authority,
        "verify_credential",
        lambda **_: malformed_principal,
    )

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, credential)
    assert rejected.value.reason == "invalid_credential"


@pytest.mark.parametrize(
    "fields",
    [
        {
            "worker_id": "worker-local-1",
            "scopes": "worker.select",
            "credential_id": "forged-credential",
            "issued_at": 1_000,
            "expires_at": 1_120,
            "generation": 1,
        },
        {
            "worker_id": "worker-local-1",
            "scopes": frozenset({"worker.select"}),
            "credential_id": "forged-expired-credential",
            "issued_at": 0,
            "expires_at": 1,
            "generation": 1,
        },
        {
            "worker_id": "worker-local-1",
            "scopes": frozenset({"worker.select"}),
            "credential_id": "forged-other-credential",
            "issued_at": 1_000,
            "expires_at": 1_120,
            "generation": 1,
        },
        {
            "worker_id": "worker-local-1",
            "scopes": frozenset({"worker.select"}),
            "credential_id": "forged-generation",
            "issued_at": 1_000,
            "expires_at": 1_120,
            "generation": 99,
        },
    ],
)
def test_malformed_exact_principal_return_shape_and_binding_not_accepted(
    monkeypatch,
    fields,
):
    authority = _authority()
    credential = _issue(authority)
    malformed = _forge_principal(**fields)
    monkeypatch.setattr(
        authority,
        "verify_credential",
        lambda _value=malformed, **_: _value,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(
            authority,
            credential,
            expected_worker_id="worker-local-1",
            now=1_010,
        )
    assert rejected.value.reason == "invalid_credential"


def test_secret_and_token_sanitization_across_errors_reprs_and_audit(
    seeded_users,
    seeded_agent,
    caplog,
):
    caplog.set_level(logging.INFO, logger="cards.security")
    authority = _authority()
    credential = _issue(
        authority,
        worker_id="worker-a",
        scopes=("worker.select",),
        now=1_000,
        ttl_seconds=60,
    )
    member_token = auth.issue_token(seeded_users["member"]["id"])
    synthetic_secret = credential.secret
    authority_id = credential.authority_id
    errors = []

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, replace(credential, secret=credential.secret + "-bad"))
    errors.append(rejected.value)

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, credential, now=credential.expires_at)
    errors.append(rejected.value)

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, credential, required_scope="run.execute")
    errors.append(rejected.value)

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, credential, expected_worker_id="worker-b")
    errors.append(rejected.value)

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, member_token)
    errors.append(rejected.value)

    for error in errors:
        rendered = str(error) + " " + repr(error)
        for sensitive in (
            synthetic_secret,
            authority_id,
            member_token,
            "Bearer",
        ):
            assert sensitive not in rendered

    assert synthetic_secret not in repr(credential)
    assert synthetic_secret not in str(credential)
    assert authority_id not in repr(credential)
    assert authority_id not in str(credential)
    _assert_no_secret_in_logs(
        caplog,
        synthetic_secret,
        authority_id,
        member_token,
    )

    events = _security_payloads(caplog)
    assert any(
        payload.get("event") == trust.EVENT_CREDENTIAL_REJECTED
        and payload.get("reason") == "expired_credential"
        for payload in events
    )
    assert any(
        payload.get("event") == trust.EVENT_CREDENTIAL_REJECTED
        and payload.get("reason") == "insufficient_scope"
        for payload in events
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"generation": 2},
        {"worker_id": "worker-other"},
        {"scopes": frozenset({"worker.select", "run.execute"})},
        {"issued_at": 1_001},
        {"expires_at": 9_999},
    ],
)
def test_forged_exact_principal_binding_mismatch_not_accepted(
    monkeypatch,
    overrides,
):
    authority = _authority()
    credential = _issue(
        authority,
        worker_id="worker-local-1",
        scopes=("worker.select",),
        now=1_000,
        ttl_seconds=120,
    )
    fields = {
        "worker_id": "worker-local-1",
        "scopes": frozenset({"worker.select"}),
        "credential_id": credential.credential_id,
        "issued_at": 1_000,
        "expires_at": 1_120,
        "generation": 1,
    }
    fields.update(overrides)
    forged = _forge_principal(**fields)
    monkeypatch.setattr(
        authority,
        "verify_credential",
        lambda _value=forged, **_: _value,
    )

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(
            authority,
            credential,
            expected_worker_id="worker-local-1",
            now=1_010,
        )
    assert rejected.value.reason == "invalid_credential"
    assert credential.secret not in str(rejected.value)
    assert credential.secret not in repr(rejected.value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"worker_id": "worker\n"},
        {"scopes": frozenset({"unknown.scope"})},
        {"scopes": ["worker.select"]},
        {"credential_id": ""},
        {"issued_at": True},
        {"expires_at": "1120"},
        {"generation": 0},
    ],
)
def test_malformed_exact_principal_attribute_types_rejected_sanitized(
    monkeypatch,
    overrides,
):
    authority = _authority()
    credential = _issue(authority)
    fields = {
        "worker_id": "worker-local-1",
        "scopes": frozenset({"worker.select"}),
        "credential_id": credential.credential_id,
        "issued_at": 1_000,
        "expires_at": 1_120,
        "generation": 1,
    }
    fields.update(overrides)
    malformed = _forge_principal(**fields)
    monkeypatch.setattr(
        authority,
        "verify_credential",
        lambda _value=malformed, **_: _value,
    )

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(
            authority,
            credential,
            expected_worker_id="worker-local-1",
            now=1_010,
        )
    assert rejected.value.reason == "invalid_credential"
    assert "AttributeError" not in str(rejected.value)
    assert "AttributeError" not in repr(rejected.value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"worker_id": "worker-" + chr(0xD800)},
        {"credential_id": "id-" + chr(0xD800)},
        {"scopes": frozenset({"worker." + chr(0xD800)})},
        {"generation": True},
        {"issued_at": -1},
    ],
)
def test_malformed_presented_credential_fields_rejected_before_authority(
    monkeypatch,
    overrides,
):
    authority = _authority()
    credential = _issue(authority)
    calls = []

    def fail_if_called(**kwargs):
        calls.append(kwargs)
        raise AssertionError("malformed credential must not reach authority")

    monkeypatch.setattr(authority, "verify_credential", fail_if_called)
    candidate = replace(credential, **overrides)

    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, candidate)
    assert rejected.value.reason == "invalid_credential"
    assert calls == []
    assert chr(0xD800) not in str(rejected.value)
    assert chr(0xD800) not in repr(rejected.value)


def test_unexpected_authority_exception_has_no_exception_chain(
    monkeypatch,
):
    authority = _authority()
    credential = _issue(authority)

    def exploding_verify(**kwargs):
        raise RuntimeError("sensitive failure " + credential.secret)

    monkeypatch.setattr(authority, "verify_credential", exploding_verify)
    with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
        _admit(authority, credential)

    assert rejected.value.reason == "invalid_credential"
    assert rejected.value.__cause__ is None
    assert rejected.value.__context__ is None
    assert credential.secret not in str(rejected.value)
    assert credential.secret not in repr(rejected.value)
