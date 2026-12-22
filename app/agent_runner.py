"""Agent Runner contract and disabled-by-default safety boundary (C1a).

This module is the configuration and execution-refusal boundary only. It does
not implement an executor, shell, subprocess launcher, worktree/Git lifecycle,
network client, credential provisioning, or background worker. See
``docs/adr/0002-agent-runner-contract.md`` for the contract and the unresolved
product decisions that require approval before any execution is built.

Fail-closed rules enforced here:

- ``AGENT_RUNNER_ENABLED`` unset or blank means disabled;
- an unrecognized value raises ``AgentRunnerConfigurationError`` instead of
  enabling the runner, and the raw value is never echoed;
- constructing or importing this module starts nothing and touches no
  database, credential store, filesystem workspace, or process table;
- a disabled execution request raises ``AgentRunnerDisabledError`` before any
  side effect;
- even when the opt-in flag is truthy, C1a has no executor, so a request
  raises ``AgentRunnerUnavailableError`` before any side effect.

Refusals emit one sanitized ``agent_runner.execution.denied`` audit event
through the existing ``cards.security`` logger (IDs and a fixed reason only).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Mapping

from app.security_logging import log_security_event


AGENT_RUNNER_ENABLED_ENV = "AGENT_RUNNER_ENABLED"

_TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSY_VALUES = frozenset({"0", "false", "no", "off"})

# Default-disabled when the variable is absent, blank, or explicitly false.
_DEFAULT_ENABLED = False


class AgentRunnerConfigurationError(RuntimeError):
    """The Agent Runner configuration is invalid and cannot be used."""


class AgentRunnerDisabledError(RuntimeError):
    """An execution request was refused because the Agent Runner is disabled."""


class AgentRunnerUnavailableError(RuntimeError):
    """Configuration opted in, but C1a provides no executor to run."""


@dataclass(frozen=True)
class AgentRunnerConfig:
    """Minimal Agent Runner configuration; disabled unless explicitly opted in."""

    enabled: bool = _DEFAULT_ENABLED

    def __post_init__(self) -> None:
        if not isinstance(self.enabled, bool):
            raise AgentRunnerConfigurationError(
                "AGENT_RUNNER_ENABLED must be a boolean value."
            )


@dataclass(frozen=True)
class ExecutionRequest:
    """Identifier-only request shape for the C1a refusal boundary.

    No instructions, credentials, paths, or repository details are accepted
    here. A future approved execution phase must define and validate its own
    immutable request contract.
    """

    card_id: int
    agent_id: int
    requested_by: int | None = None


def parse_agent_runner_config(value: str | None) -> AgentRunnerConfig:
    """Validate one raw ``AGENT_RUNNER_ENABLED`` value.

    Unset and blank values keep the runner disabled. Invalid values raise
    ``AgentRunnerConfigurationError`` (fail closed) without echoing the raw
    value.
    """

    if value is None:
        return AgentRunnerConfig()

    if not isinstance(value, str):
        raise AgentRunnerConfigurationError(
            "Invalid AGENT_RUNNER_ENABLED value. Expected true/false "
            "(also 1/0, yes/no, on/off), or leave it unset to keep the "
            "Agent Runner disabled."
        )

    normalized = value.strip().casefold()

    if not normalized:
        return AgentRunnerConfig()

    if normalized in _TRUTHY_VALUES:
        return AgentRunnerConfig(enabled=True)

    if normalized in _FALSY_VALUES:
        return AgentRunnerConfig(enabled=False)

    raise AgentRunnerConfigurationError(
        "Invalid AGENT_RUNNER_ENABLED value. Expected true/false "
        "(also 1/0, yes/no, on/off), or leave it unset to keep the "
        "Agent Runner disabled."
    )


def load_agent_runner_config(
    environ: Mapping[str, str] | None = None,
) -> AgentRunnerConfig:
    """Resolve the runner configuration lazily from the environment."""

    source = os.environ if environ is None else environ
    return parse_agent_runner_config(source.get(AGENT_RUNNER_ENABLED_ENV))


class AgentRunner:
    """Guard boundary only; construction never starts a process or worker."""

    def __init__(self, config: AgentRunnerConfig | None = None) -> None:
        self._config = (
            load_agent_runner_config() if config is None else config
        )

    @property
    def config(self) -> AgentRunnerConfig:
        return self._config

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    @property
    def running(self) -> bool:
        # C1a never spawns or owns a running process/worker.
        return False

    def request_execution(
        self,
        request: ExecutionRequest | None = None,
    ) -> None:
        """Refuse execution before any side effect in this phase.

        Disabled configuration is refused before the request payload is used
        beyond safe integer IDs for audit metadata. A truthy opt-in flag is
        also refused because C1a contains no executor; both paths fail closed.
        """

        if not self._config.enabled:
            self._audit_denial("runner_disabled", request)
            raise AgentRunnerDisabledError("Agent Runner is disabled.")

        self._audit_denial("runner_unavailable", request)
        raise AgentRunnerUnavailableError(
            "Agent Runner execution is not available in C1a."
        )

    @staticmethod
    def _audit_denial(
        reason: str,
        request: ExecutionRequest | None,
    ) -> None:
        metadata: dict[str, int] = {}

        if request is not None:
            card_id = getattr(request, "card_id", None)
            agent_id = getattr(request, "agent_id", None)

            if type(card_id) is int:
                metadata["card_id"] = card_id
            if type(agent_id) is int:
                metadata["agent_id"] = agent_id

        log_security_event(
            "agent_runner.execution.denied",
            outcome="failure",
            level=logging.WARNING,
            reason=reason,
            **metadata,
        )
