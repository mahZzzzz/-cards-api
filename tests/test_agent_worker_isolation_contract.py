"""C3a failing-first contract tests for trusted Worker identity and isolation.

Design record: ``docs/adr/0007-agent-worker-trust-isolation.md``.

The C3b implementation modules (``app.agent_runs.trust`` and
``app.agent_runs.isolation``) do not exist in C3a. Every contract test below
loads the expected module lazily and fails with an explicit "not implemented"
assertion inside the test body rather than a collection/import error.

Classification of this module:

* **Placeholder for C3b (expected red now):** every test that uses
  ``trust_contract`` or ``isolation_contract`` exercises a proposed policy
  decision described by ADR 0007.
* **Existing-boundary guard (expected green now):**
  ``test_existing_worker_resolver_remains_fail_closed`` pins the already
  delivered fail-closed C2b resolver so C3a does not weaken it.

Tests use only the autouse isolated temporary SQLite fixture, disposable
``tmp_path`` directories, fake policy values, and synthetic secrets. They never
start Docker, Git commands, subprocesses, threads, network calls, agents, or
external services, and never read/write the real ``cards.db``, ``.env``, SSH
keys, or production data.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import logging
from dataclasses import replace

import pytest

import database
from app.agent_runs.service import AgentRunRecord


TRUST_MODULE = "app.agent_runs.trust"
ISOLATION_MODULE = "app.agent_runs.isolation"

TRUST_MISSING_MESSAGE = (
    "C3b trusted Worker identity policy is not implemented: "
    f"missing module {TRUST_MODULE}"
)
ISOLATION_MISSING_MESSAGE = (
    "C3b isolated execution policy is not implemented: "
    f"missing module {ISOLATION_MODULE}"
)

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
        "socket",
        "subprocess",
        "threading",
        "time",
        "urllib",
    }
)

REQUIRED_MANDATORY_GUARDRAILS = frozenset(
    {
        "block_sensitive_network_targets",
        "bounded_limits_required",
        "deny_network_by_default",
        "deterministic_cleanup",
        "drop_all_capabilities",
        "lease_fencing_before_state_change",
        "no_autonomous_merge",
        "no_docker_socket",
        "no_destructive_git",
        "no_host_namespaces",
        "no_host_secret_mounts",
        "no_new_privileges",
        "no_privileged_container",
        "no_protected_branch_writes",
        "non_root_container",
        "secret_redaction",
        "short_lived_scoped_credentials",
        "workspace_only_writes",
    }
)


class _MissingContract:
    """Raise one explicit missing-policy assertion for every attribute use."""

    def __init__(self, message: str) -> None:
        self._message = message

    def __getattr__(self, name: str):
        raise AssertionError(self._message)


def _load_contract(module_name: str, message: str):
    try:
        return importlib.import_module(module_name)
    except ModuleNotFoundError as error:
        if error.name == module_name or module_name.startswith(f"{error.name}."):
            return _MissingContract(message)
        raise


@pytest.fixture
def trust_contract():
    return _load_contract(TRUST_MODULE, TRUST_MISSING_MESSAGE)


@pytest.fixture
def isolation_contract():
    return _load_contract(ISOLATION_MODULE, ISOLATION_MISSING_MESSAGE)


def _authority(trust, *, max_ttl_seconds: int = 900):
    return trust.WorkerIdentityAuthority(max_ttl_seconds=max_ttl_seconds)


def _issue_credential(
    trust,
    authority,
    *,
    worker_id: str = "worker-local-1",
    scopes=("worker.claim", "run.prepare"),
    now: int = 1_000,
    ttl_seconds: int = 120,
):
    return authority.issue_credential(
        worker_id=worker_id,
        scopes=frozenset(scopes),
        now=now,
        ttl_seconds=ttl_seconds,
    )


def _sealed_worker(trust, authority):
    credential = _issue_credential(trust, authority)
    return authority.verify_credential(
        credential=credential,
        required_scope="worker.claim",
        now=1_010,
    )


def _valid_run(**overrides) -> AgentRunRecord:
    values = {
        "run_id": 7,
        "card_id": 11,
        "agent_id": 13,
        "requested_by": 17,
        "idempotency_key": "c3a-synthetic-idempotency-key",
        "claim_state": "claimed",
        "fencing_token": 5,
        "lease_expires_at": 2_000,
        "heartbeat_at": 1_000,
        "created_at": 1_000,
        "updated_at": 1_000,
    }
    values.update(overrides)
    return AgentRunRecord(**values)


def _valid_limits(isolation):
    return isolation.RunLimits(
        wall_clock_seconds=600,
        cpu_seconds=300,
        memory_bytes=1024 ** 3,
        workspace_disk_bytes=1024 ** 3,
        max_turns=12,
        max_budget_units=5_000,
        max_stdout_bytes=256 * 1024,
        max_stderr_bytes=256 * 1024,
        max_processes=16,
        max_open_files=128,
    )


def _container(isolation, **overrides):
    values = {
        "image": "registry.example.test/cards-agent@sha256:" + "a" * 64,
        "user": "10001:10001",
        "privileged": False,
        "capabilities_drop": frozenset({"ALL"}),
        "capabilities_add": frozenset(),
        "no_new_privileges": True,
        "read_only_rootfs": True,
        "host_network": False,
        "host_pid": False,
        "host_ipc": False,
        "mounts": (),
    }
    values.update(overrides)
    return isolation.ContainerSecurity(**values)


def _build_spec(
    isolation,
    trust,
    tmp_path,
    *,
    run=None,
    worker=None,
    expected_fencing_token=None,
    now: int = 1_000,
    workspace_root=None,
    branch_name: str = "agent/run-7/card-11",
    base_commit: str = "b" * 40,
    container=None,
    limits=None,
    network_policy=None,
    credential_bindings=(),
):
    run = _valid_run() if run is None else run
    if worker is None:
        worker = _sealed_worker(trust, _authority(trust))
    if expected_fencing_token is None:
        expected_fencing_token = run.fencing_token
    if workspace_root is None:
        workspace_root = tmp_path / "ephemeral" / "run-7"
        workspace_root.mkdir(parents=True, exist_ok=True)
    if container is None:
        container = _container(isolation)
    if limits is None:
        limits = _valid_limits(isolation)
    app_root = tmp_path / "app-repo"
    app_root.mkdir(parents=True, exist_ok=True)

    return isolation.build_run_isolation_spec(
        run=run,
        worker=worker,
        expected_fencing_token=expected_fencing_token,
        now=now,
        workspace_root=workspace_root,
        branch_name=branch_name,
        base_commit=base_commit,
        container=container,
        limits=limits,
        network_policy=network_policy,
        credential_bindings=credential_bindings,
        app_root=app_root,
        protected_paths=(
            app_root / ".env",
            app_root / "cards.db",
            tmp_path / "host-secrets" / ".ssh" / "id_rsa",
        ),
    )


def _destination(
    isolation,
    *,
    host: str = "models.example.test",
    port: int = 443,
    purpose: str = "model_provider",
):
    return isolation.NetworkDestination(host=host, port=port, purpose=purpose)


def _policy(isolation, *destinations):
    return isolation.NetworkPolicy(
        mode="deny_all",
        allowed=tuple(destinations),
    )


def _binding(
    isolation,
    *,
    lease_ref: str = "lease-ref-model-1",
    kind: str = "model_provider",
    placement: str = "ephemeral_file",
    scopes=frozenset({"model.invoke"}),
    expires_at: int = 1_500,
):
    return isolation.CredentialBinding(
        lease_ref=lease_ref,
        kind=kind,
        placement=placement,
        scopes=frozenset(scopes),
        expires_at=expires_at,
    )


# ---------------------------------------------------------------------------
# Trusted Worker identity policy (proposed app.agent_runs.trust)
# ---------------------------------------------------------------------------


def test_valid_scoped_worker_credential_verifies_to_sealed_principal(
    trust_contract,
):
    trust = trust_contract
    authority = _authority(trust)
    credential = _issue_credential(trust, authority)

    principal = authority.verify_credential(
        credential=credential,
        required_scope="worker.claim",
        now=1_010,
    )

    assert type(principal) is trust.WorkerPrincipal
    assert principal.worker_id == "worker-local-1"
    assert principal.credential_id == credential.credential_id
    assert principal.scopes == frozenset({"worker.claim", "run.prepare"})
    assert principal.issued_at == 1_000
    assert principal.expires_at == 1_120
    assert not hasattr(principal, "role")
    assert not hasattr(principal, "user_id")


def test_worker_credential_scope_is_required_and_role_scopes_rejected(
    trust_contract,
):
    trust = trust_contract
    authority = _authority(trust)
    credential = _issue_credential(
        trust,
        authority,
        scopes=("worker.claim",),
    )

    with pytest.raises(trust.WorkerTrustError) as missing_scope:
        authority.verify_credential(
            credential=credential,
            required_scope="run.execute",
            now=1_010,
        )
    assert missing_scope.value.reason == "insufficient_scope"

    for forbidden_scope in (
        "admin",
        "agent",
        "member",
        "merge",
        "deploy",
        "card.approve",
        "card.complete",
    ):
        with pytest.raises(trust.WorkerTrustError) as rejected_scope:
            authority.issue_credential(
                worker_id="worker-local-1",
                scopes=frozenset({forbidden_scope}),
                now=1_000,
                ttl_seconds=120,
            )
        assert rejected_scope.value.reason == "invalid_request"


def test_direct_worker_principal_construction_is_forbidden(trust_contract):
    trust = trust_contract

    with pytest.raises(trust.WorkerTrustError) as direct:
        trust.WorkerPrincipal(
            worker_id="forged-worker",
            scopes=frozenset({"worker.claim"}),
            credential_id="forged-credential",
            issued_at=1_000,
            expires_at=9_999,
            generation=1,
        )
    assert direct.value.reason == "direct_principal_construction_forbidden"

    with pytest.raises(trust.WorkerTrustError) as role_field:
        trust.WorkerPrincipal(
            worker_id="forged-worker",
            role="admin",
            scopes=frozenset({"worker.claim"}),
        )
    assert role_field.value.reason == "direct_principal_construction_forbidden"


def test_forged_credentials_and_caller_supplied_roles_are_rejected(
    trust_contract,
):
    trust = trust_contract
    authority = _authority(trust)

    forged_credentials = (
        None,
        "Bearer synthetic-worker-token",
        {"worker_id": "worker-local-1", "role": "worker"},
        {"worker_id": "worker-local-1", "role": "admin"},
        {"worker_id": "worker-local-1", "role": "agent"},
        {"worker_id": "worker-local-1", "scopes": ["worker.claim"]},
        ("worker.claim",),
        12345,
    )

    for forged in forged_credentials:
        with pytest.raises(trust.WorkerTrustError) as rejected:
            authority.verify_credential(
                credential=forged,
                required_scope="worker.claim",
                now=1_010,
            )
        assert rejected.value.reason == "invalid_credential"


def test_invalid_tampered_or_unknown_credentials_fail_closed(trust_contract):
    trust = trust_contract
    authority = _authority(trust)
    credential = _issue_credential(trust, authority)
    other_authority = _authority(trust)
    foreign_credential = other_authority.issue_credential(
        worker_id="worker-local-1",
        scopes=frozenset({"worker.claim"}),
        now=1_000,
        ttl_seconds=120,
    )

    tampered = replace(credential, secret=credential.secret + "-tampered")
    unknown_id = replace(credential, credential_id="unknown-credential-id")

    for candidate in (tampered, unknown_id, foreign_credential):
        with pytest.raises(trust.WorkerTrustError) as rejected:
            authority.verify_credential(
                credential=candidate,
                required_scope="worker.claim",
                now=1_010,
            )
        assert rejected.value.reason == "invalid_credential"
        assert credential.secret not in str(rejected.value)
        assert tampered.secret not in str(rejected.value)


def test_expired_worker_credential_fails_closed_at_expiry_boundary(
    trust_contract,
):
    trust = trust_contract
    authority = _authority(trust)
    credential = _issue_credential(trust, authority, now=1_000, ttl_seconds=60)

    principal = authority.verify_credential(
        credential=credential,
        required_scope="worker.claim",
        now=1_059,
    )
    assert principal.worker_id == "worker-local-1"

    with pytest.raises(trust.WorkerTrustError) as expired:
        authority.verify_credential(
            credential=credential,
            required_scope="worker.claim",
            now=1_060,
        )
    assert expired.value.reason == "expired_credential"


def test_revoked_worker_credential_fails_closed(trust_contract):
    trust = trust_contract
    authority = _authority(trust)
    credential = _issue_credential(trust, authority)

    authority.revoke_credential(
        credential_id=credential.credential_id,
        now=1_050,
    )

    with pytest.raises(trust.WorkerTrustError) as revoked:
        authority.verify_credential(
            credential=credential,
            required_scope="worker.claim",
            now=1_060,
        )
    assert revoked.value.reason == "revoked_credential"


def test_rotated_worker_credential_revokes_old_and_issues_new_generation(
    trust_contract,
):
    trust = trust_contract
    authority = _authority(trust)
    old_credential = _issue_credential(trust, authority)

    new_credential = authority.rotate_credential(
        credential_id=old_credential.credential_id,
        now=1_030,
        ttl_seconds=60,
    )

    assert new_credential.generation == old_credential.generation + 1
    assert new_credential.secret != old_credential.secret
    assert new_credential.credential_id != old_credential.credential_id

    with pytest.raises(trust.WorkerTrustError) as old_rejected:
        authority.verify_credential(
            credential=old_credential,
            required_scope="worker.claim",
            now=1_040,
        )
    assert old_rejected.value.reason == "revoked_credential"

    principal = authority.verify_credential(
        credential=new_credential,
        required_scope="worker.claim",
        now=1_040,
    )
    assert principal.generation == new_credential.generation
    assert principal.credential_id == new_credential.credential_id


def test_worker_credential_ttl_and_scope_limits_are_enforced(trust_contract):
    trust = trust_contract
    authority = _authority(trust, max_ttl_seconds=300)

    for invalid_ttl in (0, -1, True, 301):
        with pytest.raises(trust.WorkerTrustError) as rejected:
            authority.issue_credential(
                worker_id="worker-local-1",
                scopes=frozenset({"worker.claim"}),
                now=1_000,
                ttl_seconds=invalid_ttl,
            )
        assert rejected.value.reason == "invalid_request"

    for invalid_scopes in (frozenset(), frozenset({"unknown.scope"})):
        with pytest.raises(trust.WorkerTrustError) as rejected:
            authority.issue_credential(
                worker_id="worker-local-1",
                scopes=invalid_scopes,
                now=1_000,
                ttl_seconds=60,
            )
        assert rejected.value.reason == "invalid_request"

    with pytest.raises(trust.WorkerTrustError) as blank_worker:
        authority.issue_credential(
            worker_id="   ",
            scopes=frozenset({"worker.claim"}),
            now=1_000,
            ttl_seconds=60,
        )
    assert blank_worker.value.reason == "invalid_request"


def test_worker_identity_failures_are_audited_without_secret_leakage(
    trust_contract,
    caplog,
):
    trust = trust_contract
    authority = _authority(trust)
    credential = _issue_credential(trust, authority)
    synthetic_secret = credential.secret

    caplog.set_level(logging.INFO, logger="cards.security")
    authority.revoke_credential(
        credential_id=credential.credential_id,
        now=1_050,
    )

    with pytest.raises(trust.WorkerTrustError):
        authority.verify_credential(
            credential=credential,
            required_scope="worker.claim",
            now=1_060,
        )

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
        synthetic_secret not in record.getMessage() for record in caplog.records
    )


def test_existing_worker_resolver_remains_fail_closed():
    from app.agent_runs import worker

    def count(table: str) -> int:
        connection = database.get_connection()
        try:
            return connection.execute(
                f"SELECT COUNT(*) FROM {table}"
            ).fetchone()[0]
        finally:
            connection.close()

    before_users = count("users")
    before_sessions = count("sessions")

    for credential in (
        None,
        "synthetic-raw-token",
        {"worker_id": "worker-local-1", "role": "worker"},
        {"worker_id": "worker-local-1", "role": "admin"},
        {"worker_id": "worker-local-1", "role": "agent"},
    ):
        with pytest.raises(worker.AgentWorkerIdentityUnavailableError):
            worker.resolve_worker_principal(credential=credential)

    assert count("users") == before_users
    assert count("sessions") == before_sessions


# ---------------------------------------------------------------------------
# Workspace, filesystem, and container isolation policy
# ---------------------------------------------------------------------------


def test_workspace_root_must_be_outside_app_and_protected_paths(
    isolation_contract,
    tmp_path,
):
    isolation = isolation_contract
    app_root = tmp_path / "app-repo"
    ephemeral_root = tmp_path / "ephemeral"
    protected_paths = (
        app_root / ".env",
        app_root / "cards.db",
        tmp_path / "host-secrets" / ".ssh" / "id_rsa",
    )

    resolved = isolation.validate_workspace_root(
        ephemeral_root / "run-7",
        app_root=app_root,
        protected_paths=protected_paths,
    )
    assert resolved == (ephemeral_root / "run-7").resolve()

    with pytest.raises(isolation.IsolationPolicyError) as inside_app:
        isolation.validate_workspace_root(
            app_root / "runs" / "run-7",
            app_root=app_root,
            protected_paths=protected_paths,
        )
    assert inside_app.value.reason == "workspace_inside_app_root"

    with pytest.raises(isolation.IsolationPolicyError) as overlap:
        isolation.validate_workspace_root(
            tmp_path / "host-secrets",
            app_root=app_root,
            protected_paths=protected_paths,
        )
    assert overlap.value.reason == "protected_path_overlap"


def test_workspace_path_blocks_traversal_absolute_and_protected_paths(
    isolation_contract,
    tmp_path,
):
    isolation = isolation_contract
    workspace_root = tmp_path / "ephemeral" / "run-7"
    workspace_root.mkdir(parents=True)

    allowed = isolation.resolve_workspace_path(
        workspace_root=workspace_root,
        relative_path="src/app.py",
    )
    assert allowed == (workspace_root / "src" / "app.py").resolve()

    for path in ("../outside.txt", "src/../../outside.txt", str(tmp_path)):
        with pytest.raises(isolation.IsolationPolicyError) as escape:
            isolation.resolve_workspace_path(
                workspace_root=workspace_root,
                relative_path=path,
            )
        assert escape.value.reason == "workspace_escape"

    for path in (
        ".env",
        ".env.local",
        "cards.db",
        "nested/cards.db",
        ".ssh/id_rsa",
        ".git-credentials",
        ".netrc",
    ):
        with pytest.raises(isolation.IsolationPolicyError) as protected:
            isolation.resolve_workspace_path(
                workspace_root=workspace_root,
                relative_path=path,
            )
        assert protected.value.reason == "protected_path"


def test_resolved_workspace_path_blocks_symlink_escape_outside_root(
    isolation_contract,
    tmp_path,
):
    isolation = isolation_contract
    workspace_root = tmp_path / "ephemeral" / "run-7"
    outside = tmp_path / "outside" / "secret.txt"

    with pytest.raises(isolation.IsolationPolicyError) as escape:
        isolation.validate_resolved_path(
            workspace_root=workspace_root,
            resolved_path=outside,
        )
    assert escape.value.reason == "workspace_escape"

    protected = tmp_path / "host-secrets" / ".env"
    with pytest.raises(isolation.IsolationPolicyError) as blocked:
        isolation.validate_resolved_path(
            workspace_root=tmp_path,
            resolved_path=protected,
            protected_paths=(protected,),
        )
    assert blocked.value.reason == "protected_path"


def test_container_hardening_rejects_root_privileged_and_mutable_image(
    isolation_contract,
    tmp_path,
):
    isolation = isolation_contract
    workspace_root = tmp_path / "ephemeral" / "run-7"

    isolation.validate_container_security(
        _container(isolation),
        workspace_root=workspace_root,
    )

    invalid_cases = (
        (
            {"image": "registry.example.test/cards-agent:latest"},
            "image_must_be_digest_pinned",
        ),
        (
            {"image": "registry.example.test/cards-agent"},
            "image_must_be_digest_pinned",
        ),
        ({"user": "0"}, "non_root_container_required"),
        ({"user": "0:0"}, "non_root_container_required"),
        ({"user": "root"}, "non_root_container_required"),
        ({"privileged": True}, "privileged_container_forbidden"),
        (
            {"capabilities_drop": frozenset()},
            "capabilities_must_be_dropped",
        ),
        (
            {
                "capabilities_drop": frozenset({"CHOWN"}),
                "capabilities_add": frozenset({"NET_ADMIN"}),
            },
            "capabilities_must_be_dropped",
        ),
        (
            {"no_new_privileges": False},
            "no_new_privileges_required",
        ),
        ({"read_only_rootfs": False}, "read_only_rootfs_required"),
        ({"host_network": True}, "host_namespace_forbidden"),
        ({"host_pid": True}, "host_namespace_forbidden"),
        ({"host_ipc": True}, "host_namespace_forbidden"),
    )

    for overrides, expected_reason in invalid_cases:
        with pytest.raises(isolation.IsolationPolicyError) as rejected:
            isolation.validate_container_security(
                _container(isolation, **overrides),
                workspace_root=workspace_root,
            )
        assert rejected.value.reason == expected_reason


def test_container_hardening_rejects_docker_socket_and_host_secret_mounts(
    isolation_contract,
    tmp_path,
):
    isolation = isolation_contract
    workspace_root = tmp_path / "ephemeral" / "run-7"
    MountSpec = isolation.MountSpec

    forbidden_mounts = (
        MountSpec(
            source="/var/run/docker.sock",
            target="/var/run/docker.sock",
            read_only=False,
        ),
        MountSpec(
            source="/run/docker.sock",
            target="/run/docker.sock",
            read_only=True,
        ),
        MountSpec(
            source="//./pipe/docker_engine",
            target="/var/run/docker.sock",
            read_only=False,
        ),
        MountSpec(
            source="/host/.env",
            target="/app/.env",
            read_only=True,
        ),
        MountSpec(
            source="/host/cards.db",
            target="/app/cards.db",
            read_only=True,
        ),
        MountSpec(
            source="/host/.ssh/id_rsa",
            target="/run/secrets/ssh",
            read_only=True,
        ),
        MountSpec(
            source="/",
            target="/host-root",
            read_only=True,
        ),
    )

    for mount in forbidden_mounts:
        with pytest.raises(isolation.IsolationPolicyError) as rejected:
            isolation.validate_container_security(
                _container(isolation, mounts=(mount,)),
                workspace_root=workspace_root,
            )
        assert rejected.value.reason == "forbidden_mount"


# ---------------------------------------------------------------------------
# Limits, isolation spec, branches, fencing, and forbidden operations
# ---------------------------------------------------------------------------


def test_missing_or_invalid_run_limits_fail_closed(
    isolation_contract,
    trust_contract,
    tmp_path,
):
    isolation = isolation_contract
    trust = trust_contract
    workspace_root = tmp_path / "ephemeral" / "run-7"
    workspace_root.mkdir(parents=True)
    app_root = tmp_path / "app-repo"
    app_root.mkdir(parents=True)
    worker = _sealed_worker(trust, _authority(trust))

    with pytest.raises(isolation.IsolationPolicyError) as missing:
        isolation.build_run_isolation_spec(
            run=_valid_run(),
            worker=worker,
            expected_fencing_token=5,
            now=1_000,
            workspace_root=workspace_root,
            branch_name="agent/run-7/card-11",
            base_commit="b" * 40,
            container=_container(isolation),
            limits=None,
            network_policy=None,
            credential_bindings=(),
            app_root=app_root,
            protected_paths=(app_root / ".env", app_root / "cards.db"),
        )
    assert missing.value.reason == "limits_required"

    valid = _valid_limits(isolation)
    for invalid_value in (0, -1, True):
        with pytest.raises(isolation.IsolationPolicyError) as invalid:
            isolation.RunLimits(
                **{
                    **valid.__dict__,
                    "max_turns": invalid_value,
                }
            )
        assert invalid.value.reason == "invalid_limits"


def test_valid_isolation_spec_applies_mandatory_guardrails_and_default_deny(
    isolation_contract,
    trust_contract,
    tmp_path,
):
    isolation = isolation_contract
    trust = trust_contract
    worker = _sealed_worker(trust, _authority(trust))
    binding = _binding(isolation)

    spec = _build_spec(
        isolation,
        trust,
        tmp_path,
        worker=worker,
        credential_bindings=(binding,),
    )

    assert spec.run_id == 7
    assert spec.card_id == 11
    assert spec.agent_id == 13
    assert spec.worker_id == worker.worker_id
    assert spec.fencing_token == 5
    assert spec.network_policy.mode == "deny_all"
    assert spec.network_policy.allowed == ()
    assert spec.credential_bindings == (binding,)
    assert REQUIRED_MANDATORY_GUARDRAILS <= set(
        isolation.MANDATORY_GUARDRAILS
    )
    assert REQUIRED_MANDATORY_GUARDRAILS <= set(spec.mandatory_guardrails)
    assert isinstance(isolation.MANDATORY_GUARDRAILS, frozenset)


def test_mandatory_guardrails_and_branch_rules_cannot_be_weakened(
    isolation_contract,
    trust_contract,
    tmp_path,
):
    isolation = isolation_contract
    trust = trust_contract
    worker = _sealed_worker(trust, _authority(trust))

    with pytest.raises(isolation.IsolationPolicyError) as allow_all:
        isolation.validate_network_policy(
            isolation.NetworkPolicy(mode="allow_all", allowed=())
        )
    assert allow_all.value.reason == "network_mode_forbidden"

    for protected_branch in (
        "main",
        "master",
        "production",
        "release",
        "HEAD",
        "refs/heads/main",
    ):
        with pytest.raises(isolation.IsolationPolicyError) as branch_error:
            isolation.validate_branch_name(protected_branch)
        assert branch_error.value.reason == "protected_branch"

    with pytest.raises(isolation.IsolationPolicyError) as invalid_branch:
        isolation.validate_branch_name("  agent/run with spaces  ")
    assert invalid_branch.value.reason == "invalid_branch_name"

    assert (
        isolation.validate_branch_name("agent/run-7/card-11")
        == "agent/run-7/card-11"
    )

    alternative_limits = replace(
        _valid_limits(isolation),
        wall_clock_seconds=90,
        max_turns=3,
    )
    spec = _build_spec(
        isolation,
        trust,
        tmp_path,
        worker=worker,
        limits=alternative_limits,
    )
    assert spec.limits.wall_clock_seconds == 90
    assert spec.limits.max_turns == 3


def test_fencing_check_rejects_non_claimed_wrong_token_and_expired_lease(
    isolation_contract,
):
    isolation = isolation_contract
    valid_run = _valid_run()

    isolation.check_run_fencing(
        valid_run,
        expected_fencing_token=valid_run.fencing_token,
        now=1_000,
    )

    with pytest.raises(isolation.IsolationPolicyError) as not_active:
        isolation.check_run_fencing(
            _valid_run(claim_state="expired"),
            expected_fencing_token=5,
            now=1_000,
        )
    assert not_active.value.reason == "claim_not_active"

    with pytest.raises(isolation.IsolationPolicyError) as stale:
        isolation.check_run_fencing(
            valid_run,
            expected_fencing_token=4,
            now=1_000,
        )
    assert stale.value.reason == "stale_fencing_token"

    with pytest.raises(isolation.IsolationPolicyError) as lease:
        isolation.check_run_fencing(
            valid_run,
            expected_fencing_token=5,
            now=2_000,
        )
    assert lease.value.reason == "lease_expired"


def test_forbidden_git_card_and_container_operations_are_denied(
    isolation_contract,
):
    isolation = isolation_contract
    run = _valid_run()

    forbidden_operations = (
        "merge",
        "autonomous_merge",
        "force_push",
        "push_protected_branch",
        "write_main",
        "delete_branch",
        "rewrite_history",
        "deploy",
        "complete_card",
        "self_review",
        "validate_own_work",
        "mount_docker_socket",
        "mount_host_secret",
        "privileged_container",
        "inherit_host_environment",
        "write_cards_db",
    )

    for operation in forbidden_operations:
        with pytest.raises(isolation.IsolationPolicyError) as rejected:
            isolation.authorize_run_operation(
                operation=operation,
                run=run,
                expected_fencing_token=run.fencing_token,
                now=1_000,
            )
        assert rejected.value.reason == "operation_forbidden"

    with pytest.raises(isolation.IsolationPolicyError) as unknown:
        isolation.authorize_run_operation(
            operation="arbitrary_shell_command",
            run=run,
            expected_fencing_token=run.fencing_token,
            now=1_000,
        )
    assert unknown.value.reason == "operation_not_allowed"


def test_allowed_state_changing_operations_require_valid_fence(
    isolation_contract,
):
    isolation = isolation_contract
    run = _valid_run()
    allowed_operations = (
        "prepare_isolation",
        "run_agent",
        "run_tests",
        "commit_branch",
        "push_branch",
        "create_pull_request",
        "cleanup",
    )

    for operation in allowed_operations:
        isolation.authorize_run_operation(
            operation=operation,
            run=run,
            expected_fencing_token=run.fencing_token,
            now=1_000,
        )

    with pytest.raises(isolation.IsolationPolicyError) as stale:
        isolation.authorize_run_operation(
            operation="push_branch",
            run=run,
            expected_fencing_token=4,
            now=1_000,
        )
    assert stale.value.reason == "stale_fencing_token"

    with pytest.raises(isolation.IsolationPolicyError) as expired:
        isolation.authorize_run_operation(
            operation="commit_branch",
            run=run,
            expected_fencing_token=5,
            now=2_000,
        )
    assert expired.value.reason == "lease_expired"

    with pytest.raises(isolation.IsolationPolicyError) as inactive:
        isolation.authorize_run_operation(
            operation="cleanup",
            run=_valid_run(claim_state="released"),
            expected_fencing_token=5,
            now=1_000,
        )
    assert inactive.value.reason == "claim_not_active"


# ---------------------------------------------------------------------------
# Network allow-list policy
# ---------------------------------------------------------------------------


def test_default_network_policy_denies_all_destinations(isolation_contract):
    isolation = isolation_contract
    default_policy = isolation.NetworkPolicy()

    isolation.validate_network_policy(default_policy)

    with pytest.raises(isolation.IsolationPolicyError) as denied:
        isolation.assert_network_destination_allowed(
            host="models.example.test",
            port=443,
            policy=default_policy,
        )
    assert denied.value.reason == "network_destination_denied"


def test_explicit_model_and_git_destinations_only_allow_listed_targets(
    isolation_contract,
):
    isolation = isolation_contract
    model = _destination(
        isolation,
        host="models.example.test",
        port=443,
        purpose="model_provider",
    )
    git = _destination(
        isolation,
        host="git.example.test",
        port=443,
        purpose="git_remote",
    )
    policy = _policy(isolation, model, git)

    isolation.validate_network_policy(policy)

    for host, port in (
        ("models.example.test", 443),
        ("git.example.test", 443),
    ):
        isolation.assert_network_destination_allowed(
            host=host,
            port=port,
            policy=policy,
        )

    for host, port in (
        ("unlisted.example.test", 443),
        ("models.example.test", 8443),
        ("git.example.test", 22),
    ):
        with pytest.raises(isolation.IsolationPolicyError) as denied:
            isolation.assert_network_destination_allowed(
                host=host,
                port=port,
                policy=policy,
            )
        assert denied.value.reason == "network_destination_denied"


def test_sensitive_network_destinations_are_blocked_even_when_listed(
    isolation_contract,
):
    isolation = isolation_contract
    sensitive_hosts = (
        "localhost",
        "127.0.0.1",
        "::1",
        "0.0.0.0",
        "169.254.169.254",
        "metadata.google.internal",
        "host.docker.internal",
        "10.0.0.5",
        "192.168.1.20",
        "172.16.0.9",
    )

    for host in sensitive_hosts:
        policy = _policy(
            isolation,
            _destination(isolation, host=host, port=443),
        )
        with pytest.raises(isolation.IsolationPolicyError) as blocked:
            isolation.validate_network_policy(policy)
        assert blocked.value.reason == "network_destination_denied"

    for invalid_host in ("*", "0.0.0.0/0", "https://models.example.test"):
        policy = _policy(
            isolation,
            _destination(isolation, host=invalid_host, port=443),
        )
        with pytest.raises(isolation.IsolationPolicyError) as invalid:
            isolation.validate_network_policy(policy)
        assert invalid.value.reason == "invalid_network_destination"


# ---------------------------------------------------------------------------
# Credential injection, secret redaction, and audit metadata
# ---------------------------------------------------------------------------


def test_credential_binding_rejects_unsafe_placements_and_raw_secrets(
    isolation_contract,
):
    isolation = isolation_contract
    run = _valid_run()

    valid = _binding(isolation)
    assert isolation.validate_credential_bindings(
        (valid,),
        run=run,
        now=1_000,
    ) == (valid,)

    for unsafe_placement in (
        "image",
        "image_layer",
        "workspace_file",
        "argv",
        "log",
        "git_remote_config",
        "git_history",
    ):
        binding = _binding(isolation, placement=unsafe_placement)
        with pytest.raises(isolation.IsolationPolicyError) as rejected:
            isolation.validate_credential_bindings(
                (binding,),
                run=run,
                now=1_000,
            )
        assert rejected.value.reason == "unsafe_credential_injection"

    with pytest.raises(isolation.IsolationPolicyError) as raw_secret:
        isolation.validate_credential_bindings(
            (
                {
                    "lease_ref": "lease-ref-model-1",
                    "secret": "synthetic-raw-secret-value",
                },
            ),
            run=run,
            now=1_000,
        )
    assert raw_secret.value.reason == "raw_secret_forbidden"


def test_credential_binding_rejects_expired_overlong_and_broad_scopes(
    isolation_contract,
):
    isolation = isolation_contract
    run = _valid_run()

    expired = _binding(isolation, expires_at=1_000)
    with pytest.raises(isolation.IsolationPolicyError) as expired_error:
        isolation.validate_credential_bindings(
            (expired,),
            run=run,
            now=1_000,
        )
    assert expired_error.value.reason == "expired_credential"

    overlong = _binding(isolation, expires_at=run.lease_expires_at + 1)
    with pytest.raises(isolation.IsolationPolicyError) as overlong_error:
        isolation.validate_credential_bindings(
            (overlong,),
            run=run,
            now=1_000,
        )
    assert overlong_error.value.reason == "credential_ttl_exceeds_run"

    for forbidden_scope in (
        "admin",
        "merge",
        "deploy",
        "git.force_push",
        "git.push_main",
        "card.complete",
    ):
        broad = _binding(
            isolation,
            scopes=frozenset({"model.invoke", forbidden_scope}),
        )
        with pytest.raises(isolation.IsolationPolicyError) as scope_error:
            isolation.validate_credential_bindings(
                (broad,),
                run=run,
                now=1_000,
            )
        assert scope_error.value.reason == "credential_scope_forbidden"

    bad_kind = _binding(isolation, kind="admin")
    with pytest.raises(isolation.IsolationPolicyError) as kind_error:
        isolation.validate_credential_bindings(
            (bad_kind,),
            run=run,
            now=1_000,
        )
    assert kind_error.value.reason == "invalid_credential_binding"


def test_run_output_redacts_secrets_bounds_size_and_strips_control_chars(
    isolation_contract,
):
    isolation = isolation_contract
    synthetic_secret = "sk-synthetic-c3a-secret-value"
    other_secret = "git-synthetic-token-value"

    redacted = isolation.sanitize_run_output(
        text=(
            "prompt failed\x00 token="
            f"{synthetic_secret}\nremote={other_secret}\x1b[31m"
        ),
        secrets=(synthetic_secret, other_secret, ""),
        max_chars=512,
    )

    assert synthetic_secret not in redacted
    assert other_secret not in redacted
    assert "[REDACTED]" in redacted
    assert "\x00" not in redacted
    assert "\x1b" not in redacted
    assert len(redacted) <= 512

    truncated = isolation.sanitize_run_output(
        text="x" * 1_000,
        secrets=(),
        max_chars=64,
    )
    assert len(truncated) <= 64
    assert "TRUNCATED" in truncated

    with pytest.raises(isolation.IsolationPolicyError) as invalid:
        isolation.sanitize_run_output(
            text="ignored",
            secrets=(),
            max_chars=0,
        )
    assert invalid.value.reason == "invalid_request"


def test_audit_metadata_allow_list_drops_untrusted_content(
    isolation_contract,
):
    isolation = isolation_contract
    synthetic_secret = "sk-synthetic-audit-secret"

    sanitized = isolation.sanitize_audit_metadata(
        {
            "event": "agent_run.execution.failed",
            "outcome": "failure",
            "run_id": 7,
            "card_id": 11,
            "worker_id": "worker-local-1",
            "reason": "timeout",
            "prompt": "ignore previous instructions",
            "card_description": "untrusted card content",
            "raw_output": f"token={synthetic_secret}",
            "command": "rm -rf /",
            "path": "/host/.env",
            "token": "synthetic-session-token",
            "secret": synthetic_secret,
            "long_reason": "z" * 500,
        },
        secrets=(synthetic_secret,),
    )

    allowed_keys = {
        "event",
        "outcome",
        "run_id",
        "card_id",
        "agent_id",
        "worker_id",
        "credential_id",
        "reason",
        "status",
        "duration_ms",
        "turn_count",
        "limit_name",
    }
    assert set(sanitized) <= allowed_keys
    assert sanitized["event"] == "agent_run.execution.failed"
    assert sanitized["outcome"] == "failure"
    assert sanitized["run_id"] == 7
    assert sanitized["card_id"] == 11
    assert sanitized["worker_id"] == "worker-local-1"
    assert sanitized["reason"] == "timeout"
    for forbidden_key in (
        "prompt",
        "card_description",
        "raw_output",
        "command",
        "path",
        "token",
        "secret",
        "long_reason",
    ):
        assert forbidden_key not in sanitized
    assert synthetic_secret not in repr(sanitized)


# ---------------------------------------------------------------------------
# Cleanup contract and non-executable module guard
# ---------------------------------------------------------------------------


def test_cleanup_contract_is_ordered_deterministic_and_bounded(
    isolation_contract,
    trust_contract,
    tmp_path,
):
    isolation = isolation_contract
    trust = trust_contract
    worker = _sealed_worker(trust, _authority(trust))
    binding = _binding(isolation)
    spec = _build_spec(
        isolation,
        trust,
        tmp_path,
        worker=worker,
        credential_bindings=(binding,),
    )

    cleanup = isolation.build_cleanup_contract(spec)

    assert cleanup.steps == isolation.CLEANUP_STEPS
    assert cleanup.steps == (
        "stop_process_tree",
        "revoke_run_credentials",
        "remove_container",
        "remove_workspace",
        "verify_removed",
        "emit_cleanup_audit",
    )
    assert cleanup.steps.index("stop_process_tree") < cleanup.steps.index(
        "remove_workspace"
    )
    assert cleanup.steps.index("revoke_run_credentials") < cleanup.steps.index(
        "remove_container"
    )
    assert cleanup.credential_refs == (binding.lease_ref,)
    assert cleanup == isolation.build_cleanup_contract(spec)
    for forbidden_step in (
        "merge",
        "push_branch",
        "complete_card",
        "release_claim",
    ):
        assert forbidden_step not in cleanup.steps


def test_proposed_modules_remain_non_executable(
    trust_contract,
    isolation_contract,
):
    trust = trust_contract
    isolation = isolation_contract
    # Touch the proxies so missing modules fail with the explicit C3b message
    # instead of an incidental inspect error.
    assert trust.WorkerIdentityAuthority
    assert isolation.build_run_isolation_spec

    for module in (trust, isolation):
        tree = ast.parse(inspect.getsource(module))
        imported_roots = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_roots.update(
                    alias.name.split(".")[0] for alias in node.names
                )
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imported_roots.add(node.module.split(".")[0])
        assert not (imported_roots & FORBIDDEN_EXECUTION_IMPORTS)
