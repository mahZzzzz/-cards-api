"""Pure, non-executable isolated execution policy boundary (C3b).

This module implements only the pure validation and policy contracts described
in ``docs/adr/0007-agent-worker-trust-isolation.md``. It starts no container,
Docker or Git command, subprocess, worktree, network call, scheduler, worker,
or credential provisioning. Every validation function is deterministic and
uses only its arguments (or safe path resolution for containment checks).
"""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from app.agent_runs.trust import WORKER_SCOPES, WorkerPrincipal


MAX_PATH_LENGTH = 4096
_MAX_LIMIT_VALUE = 2**31 - 1

MANDATORY_GUARDRAILS = frozenset(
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

CLEANUP_STEPS = (
    "stop_process_tree",
    "revoke_run_credentials",
    "remove_container",
    "remove_workspace",
    "verify_removed",
    "emit_cleanup_audit",
)

ALLOWED_OPERATIONS = frozenset(
    {
        "prepare_isolation",
        "run_agent",
        "run_tests",
        "commit_branch",
        "push_branch",
        "create_pull_request",
        "cleanup",
    }
)

FORBIDDEN_OPERATIONS = frozenset(
    {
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
    }
)

NETWORK_PURPOSES = frozenset({"model_provider", "git_remote"})

ALLOWED_CREDENTIAL_PLACEMENTS = frozenset(
    {
        "ephemeral_file",
        "tmpfs_file",
        "process_environment",
    }
)

CREDENTIAL_KIND_SCOPES = {
    "model_provider": frozenset({"model.invoke"}),
    "git_remote": frozenset(
        {
            "git.push_branch",
            "git.open_pull_request",
        }
    ),
}

AUDIT_METADATA_ALLOWED_KEYS = frozenset(
    {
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
)

_AUDIT_INT_KEYS = frozenset(
    {
        "run_id",
        "card_id",
        "agent_id",
        "duration_ms",
        "turn_count",
    }
)

_AUDIT_STRING_KEYS = frozenset(
    {
        "event",
        "outcome",
        "worker_id",
        "credential_id",
        "reason",
        "status",
        "limit_name",
    }
)

_PROTECTED_BRANCH_BARE = frozenset(
    {
        "main",
        "master",
        "production",
        "release",
        "head",
    }
)

_PROTECTED_BRANCHES = _PROTECTED_BRANCH_BARE | frozenset(
    f"refs/heads/{name}" for name in _PROTECTED_BRANCH_BARE
)

_PROTECTED_NAMES = frozenset(
    {
        ".env",
        "cards.db",
        ".ssh",
        ".git-credentials",
        ".netrc",
        "id_rsa",
        "id_ed25519",
        ".aws",
        ".kube",
        ".npmrc",
        ".pypirc",
    }
)

_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_IMAGE_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9._/:+-]*@sha256:[0-9a-fA-F]{64}"
)
_DNS_LABEL_RE = re.compile(
    r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
)
_BRANCH_COMPONENT_RE = re.compile(r"[A-Za-z0-9._-]+")
_USER_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_-]*")


class IsolationPolicyError(Exception):
    """Sanitized isolation policy failure with a fixed reason code."""

    def __init__(self, reason: str, message: str | None = None) -> None:
        super().__init__(message or reason)
        self.reason = reason


@dataclass(frozen=True)
class RunLimits:
    """Required bounded resource and budget limits for one future run."""

    wall_clock_seconds: int
    cpu_seconds: int
    memory_bytes: int
    workspace_disk_bytes: int
    max_turns: int
    max_budget_units: int
    max_stdout_bytes: int
    max_stderr_bytes: int
    max_processes: int
    max_open_files: int

    def __post_init__(self) -> None:
        for field_name in (
            "wall_clock_seconds",
            "cpu_seconds",
            "memory_bytes",
            "workspace_disk_bytes",
            "max_turns",
            "max_budget_units",
            "max_stdout_bytes",
            "max_stderr_bytes",
            "max_processes",
            "max_open_files",
        ):
            value = getattr(self, field_name)
            if (
                type(value) is not int
                or value <= 0
                or value > _MAX_LIMIT_VALUE
            ):
                raise IsolationPolicyError(
                    "invalid_limits",
                    f"{field_name} must be a positive bounded integer.",
                )


@dataclass(frozen=True)
class MountSpec:
    """A requested mount inside the future container boundary."""

    source: str
    target: str
    read_only: bool


@dataclass(frozen=True)
class ContainerSecurity:
    """Declarative container hardening flags validated before any runtime use."""

    image: str
    user: str
    privileged: bool
    capabilities_drop: frozenset[str]
    capabilities_add: frozenset[str]
    no_new_privileges: bool
    read_only_rootfs: bool
    host_network: bool
    host_pid: bool
    host_ipc: bool
    mounts: tuple[MountSpec, ...] = ()


@dataclass(frozen=True)
class NetworkDestination:
    """One explicit exact host/port/purpose network allow-list entry."""

    host: str
    port: int
    purpose: str


@dataclass(frozen=True)
class NetworkPolicy:
    """Default-deny egress policy with an optional explicit destination tuple."""

    mode: str = "deny_all"
    allowed: tuple[NetworkDestination, ...] = ()


@dataclass(frozen=True)
class CredentialBinding:
    """Opaque per-run credential reference; never carries a raw secret."""

    lease_ref: str
    kind: str
    placement: str
    scopes: frozenset[str]
    expires_at: int


@dataclass(frozen=True)
class RunIsolationSpec:
    """Validated, non-executable policy description for one claimed run."""

    run_id: int
    card_id: int
    agent_id: int
    worker_id: str
    fencing_token: int
    workspace_root: Path
    branch_name: str
    base_commit: str
    container: ContainerSecurity
    limits: RunLimits
    network_policy: NetworkPolicy
    credential_bindings: tuple[CredentialBinding, ...]
    mandatory_guardrails: frozenset[str] = MANDATORY_GUARDRAILS


@dataclass(frozen=True)
class CleanupContract:
    """Deterministic ordered cleanup plan with no destructive side effects."""

    run_id: int
    steps: tuple[str, ...]
    credential_refs: tuple[str, ...]
    workspace_root: Path


def _require_path(value) -> Path:
    if not isinstance(value, (str, Path)):
        raise IsolationPolicyError(
            "invalid_request",
            "Path must be a path value.",
        )
    text = str(value)
    if (
        not text
        or len(text) > MAX_PATH_LENGTH
        or any(ord(character) < 32 or ord(character) == 127 for character in text)
    ):
        raise IsolationPolicyError(
            "invalid_request",
            "Path is malformed.",
        )
    return Path(value)


def _path_key(path) -> str:
    resolved = Path(path).resolve(strict=False)
    return os.path.normcase(os.path.normpath(str(resolved)))


def _path_within_or_equal(child, parent) -> bool:
    try:
        child_key = _path_key(child)
        parent_key = _path_key(parent)
        return os.path.commonpath([child_key, parent_key]) == parent_key
    except (OSError, ValueError):
        return False


def _paths_overlap(first, second) -> bool:
    return _path_within_or_equal(first, second) or _path_within_or_equal(
        second,
        first,
    )


def _is_protected_name(name: str) -> bool:
    lowered = name.casefold()
    if lowered in _PROTECTED_NAMES:
        return True
    if lowered.startswith(".env."):
        return True
    if lowered.startswith("cards.db-"):
        return True
    if lowered.endswith(".pem") or lowered.endswith(".key"):
        return True
    return False


def _path_has_protected_segment(path: Path) -> bool:
    return any(_is_protected_name(part) for part in path.parts)


def validate_workspace_root(
    workspace_root,
    *,
    app_root,
    protected_paths=(),
) -> Path:
    """Validate a dedicated ephemeral workspace root outside app/secrets."""

    root_path = _require_path(workspace_root)
    if not root_path.is_absolute():
        raise IsolationPolicyError(
            "invalid_request",
            "workspace_root must be an absolute path.",
        )

    workspace = root_path.resolve(strict=False)
    anchor = Path(workspace.anchor)
    if workspace == anchor:
        raise IsolationPolicyError(
            "invalid_request",
            "workspace_root cannot be a filesystem root.",
        )
    if _path_has_protected_segment(workspace):
        raise IsolationPolicyError(
            "protected_path_overlap",
            "workspace_root uses a protected path name.",
        )

    application = _require_path(app_root).resolve(strict=False)
    if _paths_overlap(workspace, application):
        raise IsolationPolicyError(
            "workspace_inside_app_root",
            "workspace_root cannot overlap the application repository.",
        )

    for protected in protected_paths or ():
        protected_resolved = _require_path(protected).resolve(strict=False)
        if _paths_overlap(workspace, protected_resolved):
            raise IsolationPolicyError(
                "protected_path_overlap",
                "workspace_root cannot overlap a protected path.",
            )

    return workspace


def validate_resolved_path(
    workspace_root,
    resolved_path,
    *,
    protected_paths=(),
) -> Path:
    """Validate canonical containment of an already-resolved path."""

    root = _require_path(workspace_root).resolve(strict=False)
    candidate = _require_path(resolved_path).resolve(strict=False)

    if not _path_within_or_equal(candidate, root):
        raise IsolationPolicyError(
            "workspace_escape",
            "Resolved path escapes the workspace root.",
        )

    try:
        relative = candidate.relative_to(root)
        relative_parts = relative.parts
    except ValueError:
        relative_parts = candidate.parts

    if any(_is_protected_name(part) for part in relative_parts):
        raise IsolationPolicyError(
            "protected_path",
            "Path references a protected file or directory name.",
        )

    for protected in protected_paths or ():
        protected_resolved = _require_path(protected).resolve(strict=False)
        if _paths_overlap(candidate, protected_resolved):
            raise IsolationPolicyError(
                "protected_path",
                "Path overlaps a protected path.",
            )

    return candidate


def resolve_workspace_path(workspace_root, relative_path: str) -> Path:
    """Resolve one relative workspace path, rejecting escapes and secrets."""

    root = _require_path(workspace_root).resolve(strict=False)

    if not isinstance(relative_path, str) or not relative_path:
        raise IsolationPolicyError(
            "workspace_escape",
            "relative_path must be a non-empty relative path.",
        )
    if (
        len(relative_path) > MAX_PATH_LENGTH
        or any(
            ord(character) < 32 or ord(character) == 127
            for character in relative_path
        )
        or relative_path != relative_path.strip()
    ):
        raise IsolationPolicyError(
            "workspace_escape",
            "relative_path contains invalid characters.",
        )

    windows_path = PureWindowsPath(relative_path)
    if (
        windows_path.anchor
        or windows_path.drive
        or Path(relative_path).is_absolute()
    ):
        raise IsolationPolicyError(
            "workspace_escape",
            "Absolute paths are not permitted.",
        )

    normalized = relative_path.replace("\\", "/")
    raw_segments = normalized.split("/")
    if any(segment == ".." for segment in raw_segments):
        raise IsolationPolicyError(
            "workspace_escape",
            "Path traversal is not permitted.",
        )
    if any(":" in segment for segment in raw_segments):
        raise IsolationPolicyError(
            "workspace_escape",
            "Drive or stream qualifiers are not permitted.",
        )

    segments = [
        segment
        for segment in raw_segments
        if segment not in ("", ".")
    ]
    if not segments:
        raise IsolationPolicyError(
            "workspace_escape",
            "Path must identify a file inside the workspace.",
        )

    for segment in segments:
        if _is_protected_name(segment):
            raise IsolationPolicyError(
                "protected_path",
                "Path references a protected file or directory name.",
            )

    candidate = root.joinpath(*segments).resolve(strict=False)
    return validate_resolved_path(root, candidate)


def _validate_image(image) -> None:
    if (
        not isinstance(image, str)
        or not image
        or len(image) > 512
        or any(
            not character.isprintable() or character.isspace()
            for character in image
        )
        or not _IMAGE_RE.fullmatch(image)
    ):
        raise IsolationPolicyError(
            "image_must_be_digest_pinned",
            "Container image must be pinned by a sha256 digest.",
        )


def _validate_non_root_user(user) -> None:
    if not isinstance(user, str) or not user or user != user.strip():
        raise IsolationPolicyError(
            "non_root_container_required",
            "Container user must be a non-root numeric user.",
        )
    if any(
        not character.isprintable() or character.isspace()
        for character in user
    ):
        raise IsolationPolicyError(
            "non_root_container_required",
            "Container user is malformed.",
        )

    parts = user.split(":")
    if len(parts) > 2 or any(not part for part in parts):
        raise IsolationPolicyError(
            "non_root_container_required",
            "Container user must be non-root.",
        )

    uid = parts[0]
    if uid.casefold() == "root":
        raise IsolationPolicyError(
            "non_root_container_required",
            "Root container user is forbidden.",
        )
    if uid.isdigit():
        if int(uid) == 0:
            raise IsolationPolicyError(
                "non_root_container_required",
                "Root container user is forbidden.",
            )
    elif not _USER_NAME_RE.fullmatch(uid):
        raise IsolationPolicyError(
            "non_root_container_required",
            "Container user is malformed.",
        )

    if len(parts) == 2:
        gid = parts[1]
        if gid.casefold() == "root":
            raise IsolationPolicyError(
                "non_root_container_required",
                "Root container group is forbidden.",
            )
        if gid.isdigit():
            if int(gid) == 0:
                raise IsolationPolicyError(
                    "non_root_container_required",
                    "Root container group is forbidden.",
                )
        elif not _USER_NAME_RE.fullmatch(gid):
            raise IsolationPolicyError(
                "non_root_container_required",
                "Container group is malformed.",
            )


def _normalize_mount_path(value) -> str | None:
    if (
        not isinstance(value, str)
        or not value
        or any(
            ord(character) < 32 or ord(character) == 127
            for character in value
        )
    ):
        return None
    return value.replace("\\", "/").casefold()


def _is_forbidden_mount_path(value) -> bool:
    normalized = _normalize_mount_path(value)
    if normalized is None:
        return True
    if any(
        token in normalized
        for token in (
            "docker.sock",
            "docker_engine",
            "//./pipe/",
            "/pipe/",
        )
    ):
        return True

    stripped = normalized.rstrip("/")
    if not stripped:
        return True
    if re.fullmatch(r"[a-z]:", stripped) or stripped == "//":
        return True

    if (
        normalized.startswith("/home/")
        or normalized.startswith("/root/")
        or normalized == "/root"
        or normalized.startswith("/users/")
        or normalized.startswith("c:/users/")
    ):
        return True

    parts = [
        part
        for part in normalized.split("/")
        if part not in ("", ".")
    ]
    if any(_is_protected_name(part) for part in parts):
        return True
    return False


def validate_container_security(container, *, workspace_root) -> None:
    """Validate mandatory container hardening and mount prohibitions."""

    if type(container) is not ContainerSecurity:
        raise IsolationPolicyError(
            "invalid_request",
            "container must be a ContainerSecurity policy object.",
        )

    _validate_image(container.image)
    _validate_non_root_user(container.user)

    if container.privileged is not False:
        raise IsolationPolicyError(
            "privileged_container_forbidden",
            "Privileged containers are forbidden.",
        )

    try:
        capabilities_drop = frozenset(container.capabilities_drop)
        capabilities_add = frozenset(container.capabilities_add)
    except TypeError:
        raise IsolationPolicyError(
            "capabilities_must_be_dropped",
            "Container capabilities must be dropped.",
        ) from None

    if "ALL" not in capabilities_drop or capabilities_add:
        raise IsolationPolicyError(
            "capabilities_must_be_dropped",
            "Container must drop ALL capabilities and add none.",
        )

    if container.no_new_privileges is not True:
        raise IsolationPolicyError(
            "no_new_privileges_required",
            "Container must set no-new-privileges.",
        )
    if container.read_only_rootfs is not True:
        raise IsolationPolicyError(
            "read_only_rootfs_required",
            "Container root filesystem must be read-only.",
        )
    if (
        container.host_network is not False
        or container.host_pid is not False
        or container.host_ipc is not False
    ):
        raise IsolationPolicyError(
            "host_namespace_forbidden",
            "Host network, PID, and IPC namespaces are forbidden.",
        )

    workspace = _require_path(workspace_root).resolve(strict=False)
    try:
        mounts = tuple(container.mounts)
    except TypeError:
        raise IsolationPolicyError(
            "forbidden_mount",
            "Container mounts must be a sequence of mount specs.",
        ) from None

    for mount in mounts:
        if type(mount) is not MountSpec:
            raise IsolationPolicyError(
                "forbidden_mount",
                "Malformed container mount is forbidden.",
            )
        if _is_forbidden_mount_path(mount.source) or _is_forbidden_mount_path(
            mount.target
        ):
            raise IsolationPolicyError(
                "forbidden_mount",
                "Docker socket, host root, host secret, or protected mount is forbidden.",
            )
        if not isinstance(mount.read_only, bool):
            raise IsolationPolicyError(
                "forbidden_mount",
                "Mount read_only flag must be boolean.",
            )

        source_path = Path(mount.source)
        if not source_path.is_absolute():
            raise IsolationPolicyError(
                "forbidden_mount",
                "Mount source must be an absolute per-run workspace path.",
            )
        resolved_source = source_path.resolve(strict=False)
        if not _path_within_or_equal(resolved_source, workspace):
            raise IsolationPolicyError(
                "forbidden_mount",
                "Mount source must be contained in the per-run workspace.",
            )


def check_run_fencing(run, *, expected_fencing_token: int, now: int) -> None:
    """Require an active claimed run, matching fencing token, and live lease."""

    if type(expected_fencing_token) is not int or expected_fencing_token <= 0:
        raise IsolationPolicyError(
            "invalid_fencing_context",
            "expected_fencing_token must be a positive integer.",
        )
    if type(now) is not int or now < 0:
        raise IsolationPolicyError(
            "invalid_fencing_context",
            "now must be a non-negative integer timestamp.",
        )
    if run is None:
        raise IsolationPolicyError(
            "invalid_fencing_context",
            "A run claim record is required.",
        )

    run_token = getattr(run, "fencing_token", None)
    lease_expires_at = getattr(run, "lease_expires_at", None)
    if (
        type(run_token) is not int
        or run_token <= 0
        or type(lease_expires_at) is not int
        or lease_expires_at <= 0
    ):
        raise IsolationPolicyError(
            "invalid_fencing_context",
            "Run fencing context is malformed.",
        )

    if getattr(run, "claim_state", None) != "claimed":
        raise IsolationPolicyError(
            "claim_not_active",
            "The run claim is not active.",
        )
    if run_token != expected_fencing_token:
        raise IsolationPolicyError(
            "stale_fencing_token",
            "The supplied fencing token is stale.",
        )
    if now >= lease_expires_at:
        raise IsolationPolicyError(
            "lease_expired",
            "The run claim lease has expired.",
        )


def authorize_run_operation(
    *,
    operation: str,
    run,
    expected_fencing_token: int,
    now: int,
) -> None:
    """Deny forbidden operations and fence every allowed state-changing one."""

    if not isinstance(operation, str) or not operation:
        raise IsolationPolicyError(
            "operation_not_allowed",
            "An explicit operation name is required.",
        )
    if operation in FORBIDDEN_OPERATIONS:
        raise IsolationPolicyError(
            "operation_forbidden",
            "This operation is forbidden by isolation policy.",
        )
    if operation not in ALLOWED_OPERATIONS:
        raise IsolationPolicyError(
            "operation_not_allowed",
            "This operation is not in the allowed operation set.",
        )

    check_run_fencing(
        run,
        expected_fencing_token=expected_fencing_token,
        now=now,
    )


def validate_branch_name(branch_name: str) -> str:
    """Validate a dedicated non-protected branch name."""

    if not isinstance(branch_name, str) or not branch_name:
        raise IsolationPolicyError(
            "invalid_branch_name",
            "Branch name must be a non-empty string.",
        )

    lowered = branch_name.casefold()
    if lowered in _PROTECTED_BRANCHES:
        raise IsolationPolicyError(
            "protected_branch",
            "Writes to protected branches are forbidden.",
        )

    if (
        branch_name != branch_name.strip()
        or len(branch_name) > 255
        or any(
            not character.isprintable() or character.isspace()
            for character in branch_name
        )
        or "\\" in branch_name
        or branch_name.startswith("-")
        or branch_name.startswith("/")
        or branch_name.endswith("/")
        or branch_name.endswith(".")
        or branch_name.endswith(".lock")
        or "//" in branch_name
        or ".." in branch_name
        or "@{" in branch_name
        or any(character in "~^:?*[@" for character in branch_name)
    ):
        raise IsolationPolicyError(
            "invalid_branch_name",
            "Branch name is not a valid Git ref name.",
        )

    for component in branch_name.split("/"):
        if (
            not component
            or component.startswith(".")
            or component.endswith(".lock")
            or not _BRANCH_COMPONENT_RE.fullmatch(component)
        ):
            raise IsolationPolicyError(
                "invalid_branch_name",
                "Branch name contains an invalid component.",
            )

    return branch_name


def _validate_host_shape(host: str) -> None:
    if (
        not isinstance(host, str)
        or not host
        or host != host.strip()
        or len(host) > 253
        or any(not character.isprintable() or character.isspace() for character in host)
    ):
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination host is malformed.",
        )

    if any(
        marker in host
        for marker in ("://", "/", "\\", "*", "?", "@", "#")
    ):
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination host must be an exact hostname or IP address.",
        )

    candidate = host
    if host.startswith("[") and host.endswith("]"):
        candidate = host[1:-1]

    try:
        ipaddress.ip_address(candidate)
        return
    except ValueError:
        pass

    if "[" in host or "]" in host or ":" in host:
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination host is malformed.",
        )
    if host.startswith(".") or host.endswith(".") or ".." in host:
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination host is malformed.",
        )
    for label in host.split("."):
        if (
            not label
            or len(label) > 63
            or not _DNS_LABEL_RE.fullmatch(label)
        ):
            raise IsolationPolicyError(
                "invalid_network_destination",
                "Network destination host is malformed.",
            )


def _is_sensitive_host(host: str) -> bool:
    lowered = host.strip().casefold()
    if lowered.startswith("[") and lowered.endswith("]"):
        lowered = lowered[1:-1]

    if lowered in {
        "localhost",
        "metadata",
        "metadata.google.internal",
        "host.docker.internal",
    }:
        return True
    if (
        lowered.endswith(".localhost")
        or lowered.endswith(".internal")
        or lowered.endswith(".local")
    ):
        return True

    try:
        address = ipaddress.ip_address(lowered)
    except ValueError:
        return False

    return (
        address.is_loopback
        or address.is_private
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
        or not address.is_global
    )


def _validate_network_destination(destination) -> NetworkDestination:
    if type(destination) is not NetworkDestination:
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination must be a NetworkDestination.",
        )

    _validate_host_shape(destination.host)
    if type(destination.port) is not int or not 1 <= destination.port <= 65535:
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination port is invalid.",
        )
    if (
        not isinstance(destination.purpose, str)
        or destination.purpose not in NETWORK_PURPOSES
    ):
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination purpose is invalid.",
        )

    if _is_sensitive_host(destination.host):
        raise IsolationPolicyError(
            "network_destination_denied",
            "Sensitive network destinations are forbidden even if listed.",
        )
    return destination


def validate_network_policy(policy) -> NetworkPolicy:
    """Validate default-deny policy and explicit exact allow-list entries."""

    if type(policy) is not NetworkPolicy:
        raise IsolationPolicyError(
            "network_mode_forbidden",
            "Network policy must be a NetworkPolicy.",
        )
    if policy.mode != "deny_all":
        raise IsolationPolicyError(
            "network_mode_forbidden",
            "Only the deny_all network policy mode is permitted.",
        )
    if isinstance(policy.allowed, (str, bytes, Mapping)):
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network allow-list must be a sequence of destinations.",
        )
    try:
        allowed = tuple(policy.allowed)
    except TypeError:
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network allow-list must be a sequence of destinations.",
        ) from None

    for destination in allowed:
        _validate_network_destination(destination)
    return policy


def assert_network_destination_allowed(
    *,
    host: str,
    port: int,
    policy,
) -> NetworkDestination:
    """Allow only an exact explicitly listed non-sensitive destination."""

    validate_network_policy(policy)
    _validate_host_shape(host)
    if type(port) is not int or not 1 <= port <= 65535:
        raise IsolationPolicyError(
            "invalid_network_destination",
            "Network destination port is invalid.",
        )
    if _is_sensitive_host(host):
        raise IsolationPolicyError(
            "network_destination_denied",
            "Sensitive network destinations are denied.",
        )

    target_host = host.casefold()
    for destination in policy.allowed:
        if (
            destination.host.casefold() == target_host
            and destination.port == port
        ):
            return destination

    raise IsolationPolicyError(
        "network_destination_denied",
        "Network destination is not in the explicit allow-list.",
    )


def validate_credential_bindings(bindings, *, run, now: int) -> tuple:
    """Validate opaque per-run credential references and their bounds."""

    if type(now) is not int or now < 0:
        raise IsolationPolicyError(
            "invalid_request",
            "now must be a non-negative integer timestamp.",
        )
    if run is None:
        raise IsolationPolicyError(
            "invalid_fencing_context",
            "A run claim record is required.",
        )
    if getattr(run, "claim_state", None) != "claimed":
        raise IsolationPolicyError(
            "claim_not_active",
            "The run claim is not active.",
        )
    lease_expires_at = getattr(run, "lease_expires_at", None)
    if type(lease_expires_at) is not int or lease_expires_at <= 0:
        raise IsolationPolicyError(
            "invalid_fencing_context",
            "Run lease context is malformed.",
        )
    if now >= lease_expires_at:
        raise IsolationPolicyError(
            "lease_expired",
            "The run claim lease has expired.",
        )

    if isinstance(bindings, Mapping):
        raise IsolationPolicyError(
            "raw_secret_forbidden",
            "Raw credential mappings or secrets are forbidden.",
        )
    if isinstance(bindings, (str, bytes)) or not hasattr(bindings, "__iter__"):
        raise IsolationPolicyError(
            "invalid_credential_binding",
            "Credential bindings must be an iterable of bindings.",
        )

    validated = []
    for binding in bindings:
        if isinstance(binding, Mapping):
            raise IsolationPolicyError(
                "raw_secret_forbidden",
                "Raw credential mappings or secrets are forbidden.",
            )
        if type(binding) is not CredentialBinding:
            raise IsolationPolicyError(
                "invalid_credential_binding",
                "Credential binding is malformed.",
            )
        if binding.kind not in CREDENTIAL_KIND_SCOPES:
            raise IsolationPolicyError(
                "invalid_credential_binding",
                "Credential binding kind is invalid.",
            )
        if (
            not isinstance(binding.placement, str)
            or binding.placement not in ALLOWED_CREDENTIAL_PLACEMENTS
        ):
            raise IsolationPolicyError(
                "unsafe_credential_injection",
                "Credential placement is unsafe and forbidden.",
            )
        if (
            not isinstance(binding.lease_ref, str)
            or not 1 <= len(binding.lease_ref) <= 128
            or not binding.lease_ref.strip()
            or any(
                not character.isprintable()
                for character in binding.lease_ref
            )
        ):
            raise IsolationPolicyError(
                "invalid_credential_binding",
                "Credential lease reference is malformed.",
            )

        if isinstance(binding.scopes, (str, bytes)) or not isinstance(
            binding.scopes,
            (frozenset, set, tuple, list),
        ):
            raise IsolationPolicyError(
                "credential_scope_forbidden",
                "Credential scopes must be an explicit collection.",
            )
        if not all(isinstance(scope, str) for scope in binding.scopes):
            raise IsolationPolicyError(
                "credential_scope_forbidden",
                "Credential scopes must be strings.",
            )
        scopes = frozenset(binding.scopes)
        allowed_scopes = CREDENTIAL_KIND_SCOPES[binding.kind]
        if not scopes or not scopes <= allowed_scopes:
            raise IsolationPolicyError(
                "credential_scope_forbidden",
                "Credential scopes exceed the approved least-privilege set.",
            )

        if type(binding.expires_at) is not int or binding.expires_at <= 0:
            raise IsolationPolicyError(
                "invalid_credential_binding",
                "Credential expiry must be a positive integer timestamp.",
            )
        if now >= binding.expires_at:
            raise IsolationPolicyError(
                "expired_credential",
                "Run credential has expired.",
            )
        if binding.expires_at > lease_expires_at:
            raise IsolationPolicyError(
                "credential_ttl_exceeds_run",
                "Run credential expiry must not exceed the run lease.",
            )

        validated.append(binding)

    return tuple(validated)


def _require_worker_principal(worker) -> None:
    if type(worker) is not WorkerPrincipal:
        raise IsolationPolicyError(
            "invalid_worker_principal",
            "A sealed WorkerPrincipal from the trust authority is required.",
        )

    worker_id = getattr(worker, "worker_id", None)
    scopes = getattr(worker, "scopes", None)
    credential_id = getattr(worker, "credential_id", None)
    generation = getattr(worker, "generation", None)
    if (
        not isinstance(worker_id, str)
        or not worker_id.strip()
        or any(not character.isprintable() for character in worker_id)
    ):
        raise IsolationPolicyError(
            "invalid_worker_principal",
            "WorkerPrincipal identity is malformed.",
        )
    if (
        not isinstance(scopes, frozenset)
        or not scopes
        or not scopes <= WORKER_SCOPES
    ):
        raise IsolationPolicyError(
            "invalid_worker_principal",
            "WorkerPrincipal scopes are malformed.",
        )
    if "run.prepare" not in scopes:
        raise IsolationPolicyError(
            "insufficient_scope",
            "WorkerPrincipal does not grant run.prepare.",
        )
    if not isinstance(credential_id, str) or not credential_id:
        raise IsolationPolicyError(
            "invalid_worker_principal",
            "WorkerPrincipal credential binding is malformed.",
        )
    if type(generation) is not int or generation <= 0:
        raise IsolationPolicyError(
            "invalid_worker_principal",
            "WorkerPrincipal generation is malformed.",
        )


def build_run_isolation_spec(
    *,
    run,
    worker,
    expected_fencing_token: int,
    now: int,
    workspace_root,
    branch_name: str,
    base_commit: str,
    container,
    limits,
    network_policy,
    credential_bindings,
    app_root,
    protected_paths=(),
) -> RunIsolationSpec:
    """Validate and assemble a pure isolation policy spec; no side effects."""

    if limits is None:
        raise IsolationPolicyError(
            "limits_required",
            "Explicit bounded run limits are required.",
        )
    if type(limits) is not RunLimits:
        raise IsolationPolicyError(
            "invalid_limits",
            "limits must be a validated RunLimits object.",
        )

    check_run_fencing(
        run,
        expected_fencing_token=expected_fencing_token,
        now=now,
    )
    _require_worker_principal(worker)

    resolved_workspace = validate_workspace_root(
        workspace_root,
        app_root=app_root,
        protected_paths=protected_paths,
    )
    validate_branch_name(branch_name)

    if (
        not isinstance(base_commit, str)
        or not re.fullmatch(r"[0-9a-fA-F]{40}", base_commit)
    ):
        raise IsolationPolicyError(
            "invalid_base_commit",
            "base_commit must be a full immutable commit hash.",
        )

    validate_container_security(
        container,
        workspace_root=resolved_workspace,
    )

    if network_policy is None:
        resolved_network_policy = NetworkPolicy()
    else:
        resolved_network_policy = network_policy
    validate_network_policy(resolved_network_policy)

    validated_bindings = validate_credential_bindings(
        credential_bindings,
        run=run,
        now=now,
    )

    return RunIsolationSpec(
        run_id=run.run_id,
        card_id=run.card_id,
        agent_id=run.agent_id,
        worker_id=worker.worker_id,
        fencing_token=run.fencing_token,
        workspace_root=resolved_workspace,
        branch_name=branch_name,
        base_commit=base_commit,
        container=container,
        limits=limits,
        network_policy=resolved_network_policy,
        credential_bindings=validated_bindings,
        mandatory_guardrails=MANDATORY_GUARDRAILS,
    )


def build_cleanup_contract(spec) -> CleanupContract:
    """Return a deterministic ordered cleanup plan with credential refs only."""

    if type(spec) is not RunIsolationSpec:
        raise IsolationPolicyError(
            "invalid_request",
            "cleanup contract requires a validated RunIsolationSpec.",
        )

    credential_refs = tuple(
        binding.lease_ref for binding in spec.credential_bindings
    )
    return CleanupContract(
        run_id=spec.run_id,
        steps=CLEANUP_STEPS,
        credential_refs=credential_refs,
        workspace_root=spec.workspace_root,
    )


def _clean_secrets(secrets) -> tuple[str, ...]:
    if secrets is None:
        return ()
    if isinstance(secrets, str):
        return (secrets,) if secrets else ()
    try:
        return tuple(
            secret
            for secret in secrets
            if isinstance(secret, str) and secret
        )
    except TypeError:
        return ()


def _redact(text: str, secrets: tuple[str, ...]) -> str:
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, "[REDACTED]")
    return text


def sanitize_run_output(text, *, secrets, max_chars: int) -> str:
    """Redact registered secrets, strip controls, and bound output size."""

    if not isinstance(text, str):
        raise IsolationPolicyError(
            "invalid_request",
            "Output text must be a string.",
        )
    if type(max_chars) is not int or max_chars <= 0:
        raise IsolationPolicyError(
            "invalid_request",
            "max_chars must be a positive integer.",
        )

    cleaned = _redact(text, _clean_secrets(secrets))
    cleaned = _CONTROL_CHARS.sub("", cleaned)

    if len(cleaned) > max_chars:
        marker = "[TRUNCATED]"
        if max_chars <= len(marker):
            cleaned = marker[:max_chars]
        else:
            cleaned = cleaned[: max_chars - len(marker)] + marker

    return cleaned


def sanitize_audit_metadata(metadata, *, secrets) -> dict:
    """Return only allow-listed, bounded, redacted audit metadata fields."""

    if not isinstance(metadata, Mapping):
        raise IsolationPolicyError(
            "invalid_request",
            "Audit metadata must be a mapping.",
        )

    secret_list = _clean_secrets(secrets)
    sanitized: dict[str, object] = {}

    for key in AUDIT_METADATA_ALLOWED_KEYS:
        if key not in metadata:
            continue

        value = metadata[key]
        if value is None:
            continue

        if key in _AUDIT_INT_KEYS or (key == "status" and type(value) is int):
            if type(value) is int:
                sanitized[key] = value
            continue

        if key in _AUDIT_STRING_KEYS:
            if not isinstance(value, str):
                continue
            cleaned = _redact(value, secret_list)
            cleaned = _CONTROL_CHARS.sub("", cleaned)[:128]
            if cleaned:
                sanitized[key] = cleaned

    return sanitized


__all__ = [
    "ALLOWED_CREDENTIAL_PLACEMENTS",
    "ALLOWED_OPERATIONS",
    "AUDIT_METADATA_ALLOWED_KEYS",
    "CLEANUP_STEPS",
    "CREDENTIAL_KIND_SCOPES",
    "CleanupContract",
    "ContainerSecurity",
    "CredentialBinding",
    "FORBIDDEN_OPERATIONS",
    "IsolationPolicyError",
    "MANDATORY_GUARDRAILS",
    "MountSpec",
    "NETWORK_PURPOSES",
    "NetworkDestination",
    "NetworkPolicy",
    "RunIsolationSpec",
    "RunLimits",
    "assert_network_destination_allowed",
    "authorize_run_operation",
    "build_cleanup_contract",
    "build_run_isolation_spec",
    "check_run_fencing",
    "resolve_workspace_path",
    "sanitize_audit_metadata",
    "sanitize_run_output",
    "validate_branch_name",
    "validate_container_security",
    "validate_credential_bindings",
    "validate_network_policy",
    "validate_resolved_path",
    "validate_workspace_root",
]
