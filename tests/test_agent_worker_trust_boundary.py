"""C8a failing-first tests for the Worker credential admission boundary.

Design record: ``docs/adr/0012-worker-trust-runtime-readiness.md``.

The selected C8b boundary is one pure Worker credential admission function in
``app.agent_runs.worker``:

    admit_worker_credential(
        *,
        authority,
        credential,
        required_scope,
        now,
        expected_worker_id=None,
    ) -> trust.WorkerPrincipal

The boundary does not exist yet. Tests that exercise it fail with one explicit
missing-implementation assertion inside the test body, never an accidental
import/collection error. Tests at the bottom pin existing already-implemented
protections (fail-closed resolver, disabled runner, claim safety, lifecycle
Worker-ID binding) and are expected to pass now.

Only the autouse isolated temporary SQLite database from ``tests/conftest.py``
is used. No test starts a Worker, container, subprocess, thread, network call,
Git operation, or external service, and no test reads/writes real ``cards.db``,
``.env``, ``web/``, the existing stash, or production data.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from types import SimpleNamespace

import pytest

import app.auth as auth
import database
from app.agent_runs import lifecycle, trust, worker
from app.agent_runs.service import AgentRunRecord
from app import agent_runner


MISSING_ADMISSION_MESSAGE = (
    "C8b Worker admission verification boundary is not implemented: "
    "missing app.agent_runs.worker.admit_worker_credential"
)


def _admission():
    function = getattr(worker, "admit_worker_credential", None)
    assert callable(function), MISSING_ADMISSION_MESSAGE
    return function


def _authority(*, max_ttl_seconds: int = 900):
    return trust.WorkerIdentityAuthority(max_ttl_seconds=max_ttl_seconds)


def _issue(
    authority,
    *,
    worker_id: str = "worker-local-1",
    scopes=("worker.select", "worker.claim", "run.prepare"),
    now: int = 1_000,
    ttl_seconds: int = 120,
):
    return authority.issue_credential(
        worker_id=worker_id,
        scopes=frozenset(scopes),
        now=now,
        ttl_seconds=ttl_seconds,
    )


def _create_agent(username: str) -> int:
    return database.create_user(
        username,
        "isolated-test-password-hash",
        "agent",
        "2026-01-01T00:00:00+00:00",
    )


def _create_card(*, assignee_id: int, title: str = "Boundary card") -> int:
    return database.create_card(
        {
            "id": 0,
            "title": title,
            "description": "Synthetic boundary test card",
            "status": "ready",
            "assignee": None,
            "assignee_id": assignee_id,
        }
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


def _synthetic_run(**overrides) -> AgentRunRecord:
    values = {
        "run_id": 7,
        "card_id": 11,
        "agent_id": 13,
        "requested_by": 17,
        "idempotency_key": "c8a-synthetic-idempotency-key",
        "claim_state": "claimed",
        "fencing_token": 5,
        "lease_expires_at": 5_000,
        "heartbeat_at": 1_000,
        "created_at": 1_000,
        "updated_at": 1_000,
    }
    values.update(overrides)
    return AgentRunRecord(**values)


# ---------------------------------------------------------------------------
# C8b admission boundary contract (expected missing implementation now)
# ---------------------------------------------------------------------------


def test_admission_requires_explicit_authority_and_verifies_valid_scoped_credential():
    admit = _admission()
    authority = _authority()
    credential = _issue(authority, scopes=("worker.select",))

    principal = admit(
        authority=authority,
        credential=credential,
        required_scope="worker.select",
        now=1_010,
    )

    assert type(principal) is trust.WorkerPrincipal
    assert principal.worker_id == "worker-local-1"
    assert principal.credential_id == credential.credential_id
    assert principal.scopes == frozenset({"worker.select"})
    assert principal.generation == credential.generation
    assert not hasattr(principal, "role")
    assert not hasattr(principal, "user_id")
    assert not hasattr(principal, "is_admin")

    class UnauthorizedAuthority:
        def verify_credential(self, **kwargs):
            raise AssertionError("untrusted authority must never be called")

    for bad_authority in (None, object(), UnauthorizedAuthority()):
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            admit(
                authority=bad_authority,
                credential=credential,
                required_scope="worker.select",
                now=1_010,
            )
        assert rejected.value.reason == "invalid_request"


def test_admission_rejects_inexact_authority_credential_types_and_principal_construction():
    admit = _admission()

    class DerivedAuthority(trust.WorkerIdentityAuthority):
        pass

    derived_authority = DerivedAuthority(max_ttl_seconds=900)
    derived_credential = _issue(derived_authority, scopes=("worker.select",))
    with pytest.raises(worker.AgentWorkerAuthorizationError) as bad_authority:
        admit(
            authority=derived_authority,
            credential=derived_credential,
            required_scope="worker.select",
            now=1_010,
        )
    assert bad_authority.value.reason == "invalid_request"

    authority = _authority()
    valid = _issue(authority, scopes=("worker.select",))
    duck_typed_credential = SimpleNamespace(
        credential_id=valid.credential_id,
        secret=valid.secret,
        worker_id=valid.worker_id,
        scopes=valid.scopes,
        issued_at=valid.issued_at,
        expires_at=valid.expires_at,
        generation=valid.generation,
        authority_id=valid.authority_id,
    )
    forged_principal = object.__new__(trust.WorkerPrincipal)

    for candidate in (duck_typed_credential, forged_principal):
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            admit(
                authority=authority,
                credential=candidate,
                required_scope="worker.select",
                now=1_010,
            )
        assert rejected.value.reason == "invalid_credential"
        assert valid.secret not in str(rejected.value)

    with pytest.raises(trust.WorkerTrustError) as direct:
        trust.WorkerPrincipal(
            worker_id="worker-local-1",
            scopes=frozenset({"worker.select"}),
            credential_id=valid.credential_id,
            issued_at=valid.issued_at,
            expires_at=valid.expires_at,
            generation=valid.generation,
        )
    assert direct.value.reason == "direct_principal_construction_forbidden"


def test_admission_rejects_missing_malformed_unknown_tampered_and_foreign_credentials():
    admit = _admission()
    authority = _authority()
    credential = _issue(authority, scopes=("worker.select",))
    foreign_authority = _authority()
    foreign_credential = _issue(
        foreign_authority,
        scopes=("worker.select",),
    )
    tampered = replace(credential, secret=credential.secret + "-tampered")
    unknown_id = replace(credential, credential_id="unknown-credential-id")
    foreign_authority_id = replace(credential, authority_id="foreign-authority")

    forged_credentials = (
        None,
        "",
        "Bearer synthetic-human-or-worker-token",
        {"worker_id": "worker-local-1", "role": "worker"},
        {"worker_id": "worker-local-1", "role": "admin"},
        {"worker_id": "worker-local-1", "role": "agent"},
        {"worker_id": "worker-local-1", "scopes": ["worker.select"]},
        ("worker.select",),
        12345,
        worker.WorkerPrincipal(worker_id="worker-local-1"),
        tampered,
        unknown_id,
        foreign_credential,
        foreign_authority_id,
    )

    for candidate in forged_credentials:
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            admit(
                authority=authority,
                credential=candidate,
                required_scope="worker.select",
                now=1_010,
            )
        assert rejected.value.reason == "invalid_credential"
        assert credential.secret not in str(rejected.value)
        if isinstance(candidate, trust.WorkerCredential):
            assert candidate.secret not in str(rejected.value)

    assert credential.secret not in repr(credential)
    assert credential.secret not in str(credential)


def test_admission_rejects_expired_not_yet_valid_and_replayed_rotated_credentials():
    admit = _admission()
    authority = _authority()
    credential = _issue(
        authority,
        scopes=("worker.select",),
        now=1_000,
        ttl_seconds=60,
    )

    valid = admit(
        authority=authority,
        credential=credential,
        required_scope="worker.select",
        now=1_059,
    )
    assert valid.worker_id == "worker-local-1"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as expired:
        admit(
            authority=authority,
            credential=credential,
            required_scope="worker.select",
            now=1_060,
        )
    assert expired.value.reason == "expired_credential"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as not_yet_valid:
        admit(
            authority=authority,
            credential=credential,
            required_scope="worker.select",
            now=999,
        )
    assert not_yet_valid.value.reason == "invalid_credential"

    authority_for_rotation = _authority()
    old_credential = _issue(
        authority_for_rotation,
        scopes=("worker.select",),
    )
    rotated = authority_for_rotation.rotate_credential(
        credential_id=old_credential.credential_id,
        now=1_030,
        ttl_seconds=60,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as old_rejected:
        admit(
            authority=authority_for_rotation,
            credential=old_credential,
            required_scope="worker.select",
            now=1_040,
        )
    assert old_rejected.value.reason == "revoked_credential"

    new_principal = admit(
        authority=authority_for_rotation,
        credential=rotated,
        required_scope="worker.select",
        now=1_040,
    )
    assert new_principal.generation == old_credential.generation + 1
    assert new_principal.credential_id == rotated.credential_id


def test_admission_rejects_revoked_credentials_and_wrong_worker_binding():
    admit = _admission()
    authority = _authority()
    credential = _issue(
        authority,
        worker_id="worker-a",
        scopes=("worker.select",),
    )

    with pytest.raises(worker.AgentWorkerAuthorizationError) as wrong_worker:
        admit(
            authority=authority,
            credential=credential,
            required_scope="worker.select",
            now=1_010,
            expected_worker_id="worker-b",
        )
    assert wrong_worker.value.reason == "invalid_credential"

    bound = admit(
        authority=authority,
        credential=credential,
        required_scope="worker.select",
        now=1_010,
        expected_worker_id="worker-a",
    )
    assert bound.worker_id == "worker-a"

    for invalid_expected in ("", "   ", 123, "x" * 129):
        with pytest.raises(worker.AgentWorkerValidationError) as bad_binding:
            admit(
                authority=authority,
                credential=credential,
                required_scope="worker.select",
                now=1_010,
                expected_worker_id=invalid_expected,
            )
        assert bad_binding.value.reason == "invalid_request"

    authority.revoke_credential(
        credential_id=credential.credential_id,
        now=1_050,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as revoked:
        admit(
            authority=authority,
            credential=credential,
            required_scope="worker.select",
            now=1_060,
        )
    assert revoked.value.reason == "revoked_credential"


def test_admission_rejects_human_sessions_and_role_identity_confusion(
    seeded_users,
    seeded_agent,
):
    admit = _admission()
    authority = _authority()
    member_token = auth.issue_token(seeded_users["member"]["id"])
    agent_token = auth.issue_token(seeded_agent["id"])
    users_before = _scalar("SELECT COUNT(*) FROM users")
    sessions_before = _scalar("SELECT COUNT(*) FROM sessions")
    runs_before = _scalar("SELECT COUNT(*) FROM agent_runs")

    human_or_role_inputs = (
        member_token,
        f"Bearer {member_token}",
        agent_token,
        f"Bearer {agent_token}",
        {"id": seeded_users["admin"]["id"], "role": "admin"},
        {"id": seeded_agent["id"], "role": "agent"},
        worker.WorkerPrincipal(worker_id="worker-local-1"),
    )

    for candidate in human_or_role_inputs:
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            admit(
                authority=authority,
                credential=candidate,
                required_scope="worker.select",
                now=1_010,
            )
        assert rejected.value.reason == "invalid_credential"
        assert member_token not in str(rejected.value)
        assert agent_token not in str(rejected.value)

    assert _scalar("SELECT COUNT(*) FROM users") == users_before
    assert _scalar("SELECT COUNT(*) FROM sessions") == sessions_before
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == runs_before


def test_admission_requires_exact_worker_scope_and_rejects_role_scopes(
    seeded_users,
    seeded_agent,
):
    admit = _admission()
    authority = _authority()
    low_scope = _issue(
        authority,
        scopes=("worker.select",),
    )

    for required_scope in (
        "worker.claim",
        "run.prepare",
        "run.execute",
        "run.cleanup",
    ):
        with pytest.raises(worker.AgentWorkerAuthorizationError) as denied:
            admit(
                authority=authority,
                credential=low_scope,
                required_scope=required_scope,
                now=1_010,
            )
        assert denied.value.reason == "insufficient_scope"

    for invalid_scope in (
        None,
        "",
        "admin",
        "member",
        "agent",
        "merge",
        "deploy",
        "card.approve",
        "card.complete",
        "unknown.scope",
    ):
        with pytest.raises(worker.AgentWorkerValidationError) as invalid:
            admit(
                authority=authority,
                credential=low_scope,
                required_scope=invalid_scope,
                now=1_010,
            )
        assert invalid.value.reason == "invalid_request"

    for forbidden_scope in ("admin", "member", "agent", "merge", "deploy"):
        with pytest.raises(trust.WorkerTrustError) as scope_rejected:
            authority.issue_credential(
                worker_id="worker-local-1",
                scopes=frozenset({forbidden_scope}),
                now=1_000,
                ttl_seconds=60,
            )
        assert scope_rejected.value.reason == "invalid_request"

    for invalid_now in (-1, True, "1000", None):
        with pytest.raises(worker.AgentWorkerValidationError) as bad_time:
            admit(
                authority=authority,
                credential=low_scope,
                required_scope="worker.select",
                now=invalid_now,
            )
        assert bad_time.value.reason == "invalid_request"


def test_admission_missing_context_fails_closed_without_secret_leakage(caplog):
    admit = _admission()
    authority = _authority()
    credential = _issue(
        authority,
        worker_id="worker-a",
        scopes=("worker.select",),
    )
    synthetic_secret = credential.secret
    caplog.set_level(logging.INFO, logger="cards.security")

    class UnauthorizedAuthority:
        def verify_credential(self, **kwargs):
            raise AssertionError("untrusted authority must never be called")

    for bad_authority in (None, object(), UnauthorizedAuthority()):
        with pytest.raises(worker.AgentWorkerAuthorizationError) as rejected:
            admit(
                authority=bad_authority,
                credential=credential,
                required_scope="worker.select",
                now=1_010,
            )
        assert rejected.value.reason == "invalid_request"

    with pytest.raises(worker.AgentWorkerAuthorizationError) as missing_credential:
        admit(
            authority=authority,
            credential=None,
            required_scope="worker.select",
            now=1_010,
        )
    assert missing_credential.value.reason == "invalid_credential"

    authority.revoke_credential(
        credential_id=credential.credential_id,
        now=1_050,
    )
    with pytest.raises(worker.AgentWorkerAuthorizationError) as revoked:
        admit(
            authority=authority,
            credential=credential,
            required_scope="worker.select",
            now=1_060,
        )
    assert revoked.value.reason == "revoked_credential"

    assert synthetic_secret not in str(revoked.value)
    assert synthetic_secret not in repr(credential)
    assert synthetic_secret not in str(credential)
    security_events = [
        getattr(record, "security", {})
        for record in caplog.records
        if isinstance(getattr(record, "security", None), dict)
    ]
    assert any(
        payload.get("event") == trust.EVENT_CREDENTIAL_REJECTED
        and payload.get("reason") == "revoked_credential"
        for payload in security_events
    )
    assert all(
        synthetic_secret not in record.getMessage()
        and synthetic_secret not in str(getattr(record, "security", {}))
        for record in caplog.records
    )


# ---------------------------------------------------------------------------
# Existing protections (expected green now)
# ---------------------------------------------------------------------------


def test_existing_fail_closed_resolver_and_disabled_runner_are_preserved(
    monkeypatch,
    caplog,
):
    monkeypatch.delenv(agent_runner.AGENT_RUNNER_ENABLED_ENV, raising=False)
    authority = _authority()
    credential = _issue(authority, scopes=("worker.select",))
    synthetic_secret = credential.secret

    for presented in (
        None,
        credential,
        "Bearer synthetic-token",
        {"worker_id": "worker-local-1", "role": "worker"},
        {"worker_id": "worker-local-1", "role": "agent"},
        worker.WorkerPrincipal(worker_id="worker-local-1"),
    ):
        with pytest.raises(
            worker.AgentWorkerIdentityUnavailableError
        ) as unavailable:
            worker.resolve_worker_principal(credential=presented)
        assert unavailable.value.reason == "worker_identity_unavailable"
        assert synthetic_secret not in str(unavailable.value)

    caplog.set_level(logging.INFO, logger="cards.security")
    config = agent_runner.load_agent_runner_config()
    runner = agent_runner.AgentRunner(config)
    assert config.enabled is False
    assert runner.enabled is False
    assert runner.running is False
    with pytest.raises(agent_runner.AgentRunnerDisabledError):
        runner.request_execution()
    assert all(
        synthetic_secret not in record.getMessage()
        for record in caplog.records
    )


def test_existing_claim_rejects_impersonation_cross_card_replay_and_stale_lease(
    seeded_users,
    seeded_agent,
):
    agent_id = seeded_agent["id"]
    member_id = seeded_users["member"]["id"]
    principal = worker.WorkerPrincipal(worker_id="existing-claim-worker")
    first_card = _create_card(assignee_id=agent_id, title="First card")
    second_card = _create_card(assignee_id=agent_id, title="Second card")
    lease_card = _create_card(assignee_id=agent_id, title="Lease card")

    with pytest.raises(worker.AgentWorkerAuthorizationError) as forged:
        worker.claim_worker_card(
            worker={"worker_id": "forged-worker", "role": "worker"},
            card_id=first_card,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="forged-worker-key",
            now=1_000,
            lease_expires_at=1_600,
        )
    assert forged.value.reason == "worker_forbidden"
    assert _rows("agent_runs") == []

    accepted = worker.claim_worker_card(
        worker=principal,
        card_id=first_card,
        agent_id=agent_id,
        requested_by=member_id,
        idempotency_key="shared-key",
        now=1_000,
        lease_expires_at=1_600,
    )
    assert accepted.created is True

    with pytest.raises(
        worker.AgentWorkerIdempotencyConflictError
    ) as cross_card:
        worker.claim_worker_card(
            worker=principal,
            card_id=second_card,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="shared-key",
            now=1_000,
            lease_expires_at=1_600,
        )
    assert cross_card.value.reason == "idempotency_key_conflict"
    run_rows = _rows("agent_runs")
    assert len(run_rows) == 1
    assert run_rows[0]["id"] == accepted.run.run_id
    assert run_rows[0]["card_id"] == first_card
    assert database.get_card(second_card)["status"] == "ready"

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

    with pytest.raises(worker.AgentWorkerRecoveryRequiredError) as stale:
        worker.claim_worker_card(
            worker=principal,
            card_id=lease_card,
            agent_id=agent_id,
            requested_by=member_id,
            idempotency_key="lease-key-2",
            now=1_200,
            lease_expires_at=1_800,
        )
    assert stale.value.reason == "stale_claim_recovery_required"
    assert _scalar("SELECT COUNT(*) FROM agent_runs") == 2
    assert _scalar("SELECT COUNT(*) FROM agent_run_events") == 2


def test_existing_lifecycle_rejects_forged_and_wrong_worker_credentials():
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
    assert record.worker_id == "worker-a"

    card = {
        "id": 11,
        "title": "Synthetic card",
        "description": "Synthetic description",
        "status": "ready",
        "assignee_id": 13,
    }
    agent_user = {"id": 13, "role": "agent"}

    with pytest.raises(
        lifecycle.RunLifecycleAuthorizationError
    ) as wrong_worker:
        lifecycle.transition_run_lifecycle(
            record,
            "running",
            run=run,
            card=card,
            agent_user=agent_user,
            authority=authority,
            credential=worker_b_credential,
            now=1_020,
        )
    assert wrong_worker.value.reason == "invalid_credential"

    for forged in (
        "Bearer synthetic-worker-token",
        {"worker_id": "worker-a", "role": "admin"},
        worker.WorkerPrincipal(worker_id="worker-a"),
    ):
        with pytest.raises(
            lifecycle.RunLifecycleAuthorizationError
        ) as rejected:
            lifecycle.transition_run_lifecycle(
                record,
                "running",
                run=run,
                card=card,
                agent_user=agent_user,
                authority=authority,
                credential=forged,
                now=1_020,
            )
        assert rejected.value.reason == "invalid_credential"
