"""C1a: Agent Runner contract and disabled-by-default safety boundary.

Instructor context: the 9 December 2026 review identified Agent Runner and
Runner Guardrails as missing deliverables. The C0 audit found agent identity
(Batch A) and card-transition restrictions (Batch D) already exist, but there
is no Agent Runner, sandbox, worktree lifecycle, or execution approval
mechanism.

C1a deliberately implements **no executor**. It proves only the safety
boundary:

- the runner is disabled when configuration is absent;
- invalid configuration fails closed (raises, never enables);
- no runner process starts on import, construction, or application startup;
- no agent credentials are created;
- disabled execution requests cannot spawn subprocesses, perform Git or
  network operations, touch the database, or create credentials;
- even an explicit ``AGENT_RUNNER_ENABLED=true`` cannot execute anything in
  C1a because no executor exists.

Tests are written failing-first: against the pre-C1a tree the module
``app.agent_runner`` does not exist, so every test below fails (import or
assertion) before the minimal boundary is added. They use the isolated
temporary SQLite database from ``conftest.py``; real ``cards.db``, ``.env``,
PostgreSQL, network, LLM/PDF/OCR services and Git are never touched.
"""

import ast
import logging
import os
import secrets
import subprocess
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import database
from app import auth


AGENT_RUNNER_MODULE = "app.agent_runner"
ENABLED_ENV = "AGENT_RUNNER_ENABLED"
LOGGER_NAME = "cards.security"


@pytest.fixture(autouse=True)
def security_caplog(caplog):
    caplog.set_level(logging.DEBUG, logger=LOGGER_NAME)
    return caplog


def load_agent_runner():
    """Import the C1a boundary module lazily so red runs fail per test."""

    import importlib

    return importlib.import_module(AGENT_RUNNER_MODULE)


def security_events(caplog):
    return [
        record.security
        for record in caplog.records
        if getattr(record, "security", None) is not None
    ]


def install_process_guard(monkeypatch):
    """Block every process/exec primitive and record any attempted call."""

    calls = []

    def guard(label):
        def _guard(*args, **kwargs):
            calls.append(label)
            raise AssertionError(f"{label} must not be called")

        return _guard

    for name in ("Popen", "run", "call", "check_call", "check_output"):
        monkeypatch.setattr(
            subprocess,
            name,
            guard(f"subprocess.{name}"),
        )

    for name in (
        "system",
        "popen",
        "startfile",
        "fork",
        "forkpty",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "posix_spawn",
        "posix_spawnp",
        "execv",
        "execve",
        "execvp",
        "execvpe",
        "execl",
        "execle",
        "execlp",
        "execlpe",
    ):
        if hasattr(os, name):
            monkeypatch.setattr(os, name, guard(f"os.{name}"))

    return calls


def install_credential_guard(monkeypatch):
    """Fail if anything tries to create users, sessions, tokens, or hashes."""

    calls = []

    def guard(label):
        def _guard(*args, **kwargs):
            calls.append(label)
            raise AssertionError(f"{label} must not be called")

        return _guard

    monkeypatch.setattr(
        database,
        "create_user",
        guard("database.create_user"),
    )
    monkeypatch.setattr(
        database,
        "create_session",
        guard("database.create_session"),
    )
    monkeypatch.setattr(
        auth,
        "issue_token",
        guard("auth.issue_token"),
    )
    monkeypatch.setattr(
        auth,
        "hash_password",
        guard("auth.hash_password"),
    )
    monkeypatch.setattr(
        secrets,
        "token_urlsafe",
        guard("secrets.token_urlsafe"),
    )
    monkeypatch.setattr(
        secrets,
        "token_bytes",
        guard("secrets.token_bytes"),
    )
    monkeypatch.setattr(
        secrets,
        "token_hex",
        guard("secrets.token_hex"),
    )
    return calls


def count_agent_rows():
    connection = database.get_connection()
    try:
        return connection.execute(
            "SELECT COUNT(*) FROM users WHERE role = 'agent'"
        ).fetchone()[0]
    finally:
        connection.close()


# --------------------------------------------------------------------------
# Disabled by default and fail-closed configuration
# --------------------------------------------------------------------------


def test_runner_is_disabled_when_configuration_is_absent(monkeypatch):
    monkeypatch.delenv(ENABLED_ENV, raising=False)
    agent_runner = load_agent_runner()

    config = agent_runner.load_agent_runner_config()

    assert config.enabled is False
    assert agent_runner.load_agent_runner_config(environ={}).enabled is False
    assert agent_runner.AgentRunner().enabled is False
    assert agent_runner.AgentRunner().running is False


@pytest.mark.parametrize(
    "raw_value",
    [None, "", "   ", "0", "false", "FALSE", "no", "off", " off "],
)
def test_blank_or_false_configuration_keeps_runner_disabled(
    monkeypatch,
    raw_value,
):
    if raw_value is None:
        monkeypatch.delenv(ENABLED_ENV, raising=False)
    else:
        monkeypatch.setenv(ENABLED_ENV, raw_value)
    agent_runner = load_agent_runner()

    assert agent_runner.load_agent_runner_config().enabled is False


@pytest.mark.parametrize(
    "raw_value",
    ["maybe", "2", "enabled", "truthy", "falsee", "secret-token-value"],
)
def test_invalid_configuration_fails_closed_without_side_effects(
    monkeypatch,
    raw_value,
):
    monkeypatch.setenv(ENABLED_ENV, raw_value)
    agent_runner = load_agent_runner()

    process_calls = install_process_guard(monkeypatch)
    credential_calls = install_credential_guard(monkeypatch)

    with pytest.raises(
        agent_runner.AgentRunnerConfigurationError,
    ) as error:
        agent_runner.load_agent_runner_config()

    message = str(error.value)
    assert ENABLED_ENV in message
    assert "secret-token-value" not in message
    assert "enabled" in message.lower()

    with pytest.raises(agent_runner.AgentRunnerConfigurationError):
        agent_runner.AgentRunner()

    assert process_calls == []
    assert credential_calls == []


@pytest.mark.parametrize(
    "raw_value",
    ["1", "true", "TRUE", "yes", "on", " true "],
)
def test_explicit_truthy_configuration_is_recognized_but_cannot_execute(
    monkeypatch,
    raw_value,
):
    monkeypatch.setenv(ENABLED_ENV, raw_value)
    agent_runner = load_agent_runner()

    config = agent_runner.load_agent_runner_config()

    assert config.enabled is True
    runner = agent_runner.AgentRunner(config=config)
    assert runner.enabled is True
    # No executor exists in C1a, even when the opt-in flag is truthy.
    assert runner.running is False


# --------------------------------------------------------------------------
# No automatic process, worker, credential, or database side effect
# --------------------------------------------------------------------------


def test_importing_and_constructing_runner_starts_no_process_or_thread(
    monkeypatch,
):
    monkeypatch.setenv(ENABLED_ENV, "true")
    agent_runner = load_agent_runner()
    process_calls = install_process_guard(monkeypatch)
    credential_calls = install_credential_guard(monkeypatch)

    threads_before = threading.active_count()
    import importlib

    reloaded = importlib.reload(agent_runner)
    reloaded.load_agent_runner_config()
    runner = reloaded.AgentRunner()

    assert runner.running is False
    assert threading.active_count() == threads_before
    assert process_calls == []
    assert credential_calls == []


def test_application_startup_does_not_start_runner_or_create_agent(
    seeded_users,
    monkeypatch,
):
    monkeypatch.setenv(ENABLED_ENV, "true")
    load_agent_runner()
    users_before = database.count_users()
    agents_before = count_agent_rows()
    process_calls = install_process_guard(monkeypatch)
    credential_calls = install_credential_guard(monkeypatch)

    with TestClient(main_module.app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert process_calls == []
    assert credential_calls == []
    assert database.count_users() == users_before
    assert count_agent_rows() == agents_before == 0


def test_no_agent_credentials_are_created_by_config_or_boundary(
    seeded_users,
    monkeypatch,
):
    users_before = database.count_users()
    agents_before = count_agent_rows()
    credential_calls = install_credential_guard(monkeypatch)
    process_calls = install_process_guard(monkeypatch)
    agent_runner = load_agent_runner()

    runner = agent_runner.AgentRunner(
        config=agent_runner.load_agent_runner_config(environ={})
    )
    with pytest.raises(agent_runner.AgentRunnerDisabledError):
        runner.request_execution(
            agent_runner.ExecutionRequest(card_id=1, agent_id=7)
        )

    assert credential_calls == []
    assert process_calls == []
    assert database.count_users() == users_before
    assert count_agent_rows() == agents_before == 0


# --------------------------------------------------------------------------
# Disabled (and unimplemented) execution requests remain inert
# --------------------------------------------------------------------------


def test_disabled_execution_request_cannot_spawn_processes_git_or_touch_db(
    monkeypatch,
    security_caplog,
):
    monkeypatch.delenv(ENABLED_ENV, raising=False)
    agent_runner = load_agent_runner()
    process_calls = install_process_guard(monkeypatch)
    credential_calls = install_credential_guard(monkeypatch)
    database_calls = []

    def fail_db(*args, **kwargs):
        database_calls.append("database.get_connection")
        raise AssertionError("database.get_connection must not be called")

    monkeypatch.setattr(database, "get_connection", fail_db)

    runner = agent_runner.AgentRunner()
    request = agent_runner.ExecutionRequest(card_id=3, agent_id=4)

    with pytest.raises(agent_runner.AgentRunnerDisabledError) as error:
        runner.request_execution(request)

    assert "disabled" in str(error.value).lower()
    assert runner.running is False
    assert process_calls == []
    assert credential_calls == []
    assert database_calls == []

    events = security_events(security_caplog)
    denials = [
        payload
        for payload in events
        if payload["event"] == "agent_runner.execution.denied"
    ]
    assert len(denials) == 1
    assert denials[0]["reason"] == "runner_disabled"
    assert denials[0]["card_id"] == 3
    assert denials[0]["agent_id"] == 4
    assert denials[0]["outcome"] == "failure"


def test_enabled_flag_still_refuses_execution_until_implemented(
    monkeypatch,
    security_caplog,
):
    monkeypatch.setenv(ENABLED_ENV, "true")
    agent_runner = load_agent_runner()
    process_calls = install_process_guard(monkeypatch)
    credential_calls = install_credential_guard(monkeypatch)
    runner = agent_runner.AgentRunner()

    with pytest.raises(agent_runner.AgentRunnerUnavailableError):
        runner.request_execution(
            agent_runner.ExecutionRequest(card_id=5, agent_id=6)
        )

    assert process_calls == []
    assert credential_calls == []
    assert runner.running is False

    denials = [
        payload
        for payload in security_events(security_caplog)
        if payload["event"] == "agent_runner.execution.denied"
    ]
    assert len(denials) == 1
    assert denials[0]["reason"] == "runner_unavailable"
    assert denials[0]["card_id"] == 5
    assert denials[0]["agent_id"] == 6


# --------------------------------------------------------------------------
# Static contract guard: no execution, Git, network, or credential imports
# --------------------------------------------------------------------------


def test_agent_runner_module_has_no_execution_git_network_or_credential_imports():
    agent_runner = load_agent_runner()
    source_path = Path(agent_runner.__file__)
    tree = ast.parse(source_path.read_text(encoding="utf-8"))

    allowed_import_roots = {
        "__future__",
        "app",
        "dataclasses",
        "logging",
        "os",
        "typing",
    }
    forbidden_modules = {
        "app.auth",
        "database",
        "git",
        "httpx",
        "http",
        "multiprocessing",
        "requests",
        "secrets",
        "shutil",
        "socket",
        "subprocess",
        "threading",
        "urllib",
    }

    imported = set()

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module)

    roots = {name.split(".")[0] for name in imported}
    assert roots <= allowed_import_roots
    assert not any(
        name == forbidden or name.startswith(forbidden + ".")
        for name in imported
        for forbidden in forbidden_modules
    )

    # The only permitted os surface is reading the environment.
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "os"
        ):
            assert node.attr == "environ", (
                f"unexpected os.{node.attr} use in agent_runner"
            )
