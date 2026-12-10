"""Step 1: DATABASE_URL configuration and backend selection.

SQLite stays the default backend and must keep honouring a monkeypatched
``database.DB_PATH``. PostgreSQL URLs are validated only; opening one is
blocked in ordinary pytest runs and is not implemented yet.
"""

import sqlite3
from pathlib import Path

import pytest

import database


def test_unset_database_url_uses_the_current_db_path(monkeypatch, tmp_path):
    db_path = tmp_path / "configured.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    config = database.get_database_config()

    assert config.backend == database.SQLITE_BACKEND
    assert config.sqlite_path == db_path
    assert config.url is None


def test_blank_database_url_uses_the_current_db_path(monkeypatch, tmp_path):
    db_path = tmp_path / "blank.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.setenv("DATABASE_URL", "   ")

    assert database.get_database_config().sqlite_path == db_path


def test_db_path_is_resolved_per_call(monkeypatch, tmp_path):
    first = tmp_path / "first.db"
    second = tmp_path / "second.db"

    monkeypatch.setattr(database, "DB_PATH", first)
    assert database.get_database_config().sqlite_path == first

    monkeypatch.setattr(database, "DB_PATH", second)
    assert database.get_database_config().sqlite_path == second


def test_default_connection_still_uses_monkeypatched_db_path(
    monkeypatch,
    tmp_path,
):
    db_path = tmp_path / "connection.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    connection = database.get_connection()

    try:
        assert isinstance(connection, sqlite3.Connection)
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    finally:
        connection.close()

    assert db_path.is_file()


@pytest.mark.parametrize(
    ("url", "expected_path"),
    [
        ("sqlite:///cards.db", "cards.db"),
        ("sqlite:////var/lib/cards.db", "/var/lib/cards.db"),
        ("sqlite:///C:/data/cards.db", "C:/data/cards.db"),
        ("sqlite:///folder%20name/cards.db", "folder name/cards.db"),
    ],
)
def test_sqlite_urls_select_a_file_path(url, expected_path):
    config = database.parse_database_url(url)

    assert config.backend == database.SQLITE_BACKEND
    assert config.sqlite_path == Path(expected_path)
    assert config.url is None


def test_sqlite_url_takes_precedence_over_db_path(monkeypatch, tmp_path):
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "ignored.db")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///explicit.db")

    assert database.get_database_config().sqlite_path == Path(
        "explicit.db"
    )


def test_sqlite_url_is_used_by_get_connection(monkeypatch, tmp_path):
    db_path = tmp_path / "url.db"
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "ignored.db")
    monkeypatch.setenv(
        "DATABASE_URL",
        f"sqlite:///{db_path.as_posix()}",
    )

    connection = database.get_connection()

    try:
        assert connection.execute(
            "SELECT COUNT(*) FROM sqlite_master"
        ).fetchone()[0] == 0
    finally:
        connection.close()

    assert db_path.is_file()
    assert not (tmp_path / "ignored.db").exists()


@pytest.mark.parametrize(
    "url",
    [
        "postgresql://user@localhost:5432/cards",
        "postgres://user@localhost/cards",
        "postgresql+psycopg://user@localhost/cards",
        "postgresql:///cards",
    ],
)
def test_postgres_urls_are_accepted_and_classified(url):
    config = database.parse_database_url(url)

    assert config.backend == database.POSTGRESQL_BACKEND
    assert config.url == url
    assert config.sqlite_path is None


@pytest.mark.parametrize(
    ("url", "fragment"),
    [
        ("mysql://user:secret@localhost/cards", "scheme"),
        ("postgresql+asyncpg://user@localhost/cards", "scheme"),
        ("cards.db", "scheme"),
        ("sqlite:cards.db", "scheme://"),
        ("sqlite://", "file path"),
        ("sqlite:///", "file path"),
        ("sqlite:///:memory:", "in-memory"),
        ("sqlite://localhost/cards.db", "host"),
        ("sqlite:///cards.db?mode=ro", "query"),
        ("postgresql://user@localhost/", "database name"),
        ("postgresql://user@localhost:notaport/cards", "port"),
    ],
)
def test_invalid_or_unsupported_urls_are_rejected(url, fragment):
    with pytest.raises(database.DatabaseConfigurationError) as error:
        database.parse_database_url(url)

    assert fragment in str(error.value).casefold()


def test_invalid_scheme_error_does_not_echo_credentials():
    with pytest.raises(database.DatabaseConfigurationError) as error:
        database.parse_database_url(
            "mysql://user:topsecret@localhost/cards"
        )

    message = str(error.value)

    assert "topsecret" not in message
    assert "mysql" in message


def test_pytest_detection_is_active_in_this_suite():
    assert database._running_under_pytest() is True


def test_postgres_connection_is_blocked_during_pytest(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user:secret@localhost/cards",
    )
    monkeypatch.delenv(
        database.ALLOW_POSTGRES_IN_TESTS_ENV,
        raising=False,
    )
    monkeypatch.setattr(database, "_running_under_pytest", lambda: True)

    with pytest.raises(database.PostgresInTestsError) as error:
        database.get_connection()

    assert database.ALLOW_POSTGRES_IN_TESTS_ENV in str(error.value)


def test_postgres_opt_in_bypasses_the_test_guard(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user@localhost/cards",
    )
    monkeypatch.setenv(database.ALLOW_POSTGRES_IN_TESTS_ENV, "1")
    monkeypatch.setattr(database, "_running_under_pytest", lambda: True)

    with pytest.raises(database.PostgresBackendUnavailable):
        database.get_connection()


def test_postgres_is_not_operational_outside_tests(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://user@localhost/cards",
    )
    monkeypatch.setattr(database, "_running_under_pytest", lambda: False)

    with pytest.raises(database.PostgresBackendUnavailable):
        database.get_connection()
