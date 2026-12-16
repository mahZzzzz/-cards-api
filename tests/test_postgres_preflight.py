"""PostgreSQL Runtime Batch B: startup preflight (offline, fake driver).

These tests run in the ordinary offline suite. They select PostgreSQL through
monkeypatched configuration and a scripted fake psycopg module, so no
PostgreSQL server is contacted, the pytest guard rules are verified, and the
real cards.db is never opened. The live happy path against the prepared
``cards_api_test`` database lives in ``tests/test_postgres_live_preflight.py``
behind the existing opt-in guards.
"""

import sqlite3
import sys
import types
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

import database

ROOT = Path(__file__).resolve().parents[1]

# Deliberately credential-shaped: no message may echo the password, the host
# or the URL itself.
URL = "postgresql://cards_role:cards_secret@db.internal:5432/cards_app"
DRIVER_URL = "postgresql://cards_role:cards_secret@db.internal:5432/cards_app"

EXPECTED_PROBE_COUNT = len(database.POSTGRES_REQUIRED_TABLES) + 2


class ScriptedCursor:
    def __init__(self, rows):
        self._rows = list(rows)
        self.description = None
        self.rowcount = -1

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)

    def close(self):
        pass


class ScriptedConnection:
    """Raw fake psycopg connection answering only preflight probes.

    ``tables`` is the set of names ``to_regclass`` resolves; ``revisions`` is
    the row set of alembic_version (None means the table itself is absent) and
    ``error`` makes every probe raise, simulating an aborted inspection. Any
    SQL beyond the expected read-only probes fails the test.
    """

    def __init__(
        self,
        *,
        tables=None,
        revisions=(database.POSTGRES_BASELINE_REVISION,),
        error=None,
    ):
        self.tables = (
            set(database.POSTGRES_REQUIRED_TABLES) | {"alembic_version"}
            if tables is None
            else set(tables)
        )
        self.revisions = revisions
        self.error = error
        self.statements = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, params=None):
        self.statements.append((sql, params))

        if self.error is not None:
            raise self.error

        if "to_regclass" in sql:
            name = params[0]
            return ScriptedCursor([(name in self.tables,)])

        if "FROM alembic_version" in sql:
            assert "alembic_version" in self.tables
            return ScriptedCursor(
                [(revision,) for revision in self.revisions or ()]
            )

        raise AssertionError(f"preflight issued unexpected SQL: {sql}")

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def configure_postgres(monkeypatch, url=URL):
    """Select PostgreSQL with the test guard explicitly opted in."""

    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv(database.ALLOW_POSTGRES_IN_TESTS_ENV, "1")
    monkeypatch.setattr(database, "_running_under_pytest", lambda: True)


def install_fake_psycopg(monkeypatch, *, connection=None, connect_error=None):
    module = types.ModuleType("psycopg")
    connect_urls = []

    def connect(url, **kwargs):
        connect_urls.append(url)

        if connect_error is not None:
            raise connect_error

        return connection

    module.connect = connect
    monkeypatch.setitem(sys.modules, "psycopg", module)

    return connect_urls


def safe_assertions(message: str) -> None:
    """No preflight failure may leak the URL, password or host."""

    assert "cards_secret" not in message
    assert "db.internal" not in message
    assert URL not in message


# --- SQLite must stay exactly as before ------------------------------------


def test_preflight_does_nothing_on_sqlite(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    # A missing psycopg must not matter: the SQLite path never imports it.
    monkeypatch.setitem(sys.modules, "psycopg", None)

    assert database.preflight_postgres() is None


def test_initialize_database_on_sqlite_creates_the_same_tables(monkeypatch, tmp_path):
    db_path = tmp_path / "preflight_sqlite.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setitem(sys.modules, "psycopg", None)

    assert database.initialize_database() is None

    connection = sqlite3.connect(db_path)

    try:
        created = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        } - {"sqlite_sequence"}
    finally:
        connection.close()

    # SQLite bootstrap is unchanged and describes one schema with PostgreSQL.
    assert created == set(database.POSTGRES_REQUIRED_TABLES)


# --- the happy path ---------------------------------------------------------


def test_preflight_passes_for_a_prepared_database(monkeypatch):
    configure_postgres(monkeypatch)
    connection = ScriptedConnection()
    connect_urls = install_fake_psycopg(monkeypatch, connection=connection)

    assert database.preflight_postgres() is None
    assert connect_urls == [DRIVER_URL]

    statements = [sql for sql, _ in connection.statements]
    assert len(statements) == EXPECTED_PROBE_COUNT
    assert all(
        statement.strip().upper().startswith("SELECT")
        for statement in statements
    )
    forbidden = ("INSERT", "UPDATE", "DELETE", "CREATE", "ALTER", "DROP",
                 "TRUNCATE", "PRAGMA")
    assert not any(
        keyword in statement.upper()
        for statement in statements
        for keyword in forbidden
    )
    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is True


def test_initialize_database_runs_the_preflight_for_postgres(monkeypatch):
    configure_postgres(monkeypatch)
    connection = ScriptedConnection(tables=("cards",), revisions=None)
    install_fake_psycopg(monkeypatch, connection=connection)

    with pytest.raises(database.PostgresPreflightError) as error:
        database.initialize_database()

    message = str(error.value)
    expected_missing = ", ".join(
        table
        for table in database.POSTGRES_REQUIRED_TABLES
        if table != "cards"
    )
    assert f"missing required tables: {expected_missing}." in message
    safe_assertions(message)
    assert connection.closed is True


# --- rejection cases --------------------------------------------------------


def test_missing_tables_are_listed_actionably(monkeypatch):
    configure_postgres(monkeypatch)
    connection = ScriptedConnection(
        tables=("users", "sessions", "alembic_version")
    )
    install_fake_psycopg(monkeypatch, connection=connection)

    with pytest.raises(database.PostgresPreflightError) as error:
        database.preflight_postgres()

    message = str(error.value)

    for table in ("ai_usage", "cards", "comments", "counters",
                  "login_attempts"):
        assert table in message

    assert "upgrade head" in message
    safe_assertions(message)


def test_missing_alembic_version_table_is_a_missing_revision(monkeypatch):
    configure_postgres(monkeypatch)
    connection = ScriptedConnection(
        tables=database.POSTGRES_REQUIRED_TABLES,
        revisions=None,
    )
    install_fake_psycopg(monkeypatch, connection=connection)

    with pytest.raises(database.PostgresPreflightError) as error:
        database.preflight_postgres()

    message = str(error.value)

    assert "alembic_version is missing or empty" in message
    assert "upgrade head" in message
    safe_assertions(message)
    # The probe guards the revision query, so a missing table is never read.
    assert not any(
        "FROM alembic_version" in sql for sql, _ in connection.statements
    )


def test_empty_alembic_version_is_a_missing_revision(monkeypatch):
    configure_postgres(monkeypatch)
    install_fake_psycopg(monkeypatch, connection=ScriptedConnection(revisions=()))

    with pytest.raises(database.PostgresPreflightError) as error:
        database.preflight_postgres()

    message = str(error.value)

    assert "alembic_version is missing or empty" in message
    safe_assertions(message)


def test_unexpected_revision_is_rejected(monkeypatch):
    configure_postgres(monkeypatch)
    install_fake_psycopg(
        monkeypatch,
        connection=ScriptedConnection(revisions=("0002_next",)),
    )

    with pytest.raises(database.PostgresPreflightError) as error:
        database.preflight_postgres()

    message = str(error.value)

    assert "'0002_next'" in message
    assert f"'{database.POSTGRES_BASELINE_REVISION}'" in message
    safe_assertions(message)


def test_multiple_revisions_are_rejected(monkeypatch):
    configure_postgres(monkeypatch)
    install_fake_psycopg(
        monkeypatch,
        connection=ScriptedConnection(
            revisions=("0001_initial", "0001_other_branch")
        ),
    )

    with pytest.raises(database.PostgresPreflightError) as error:
        database.preflight_postgres()

    message = str(error.value)

    assert "0001_initial" in message
    assert "0001_other_branch" in message
    assert "expected exactly" in message
    safe_assertions(message)


def test_inspection_failure_is_wrapped_without_driver_details(monkeypatch):
    configure_postgres(monkeypatch)
    connection = ScriptedConnection(
        error=RuntimeError("permission denied for table users"),
    )
    install_fake_psycopg(monkeypatch, connection=connection)

    with pytest.raises(database.PostgresPreflightError) as error:
        database.preflight_postgres()

    message = str(error.value)

    assert "RuntimeError" in message
    assert "permission denied" not in message
    safe_assertions(message)
    assert connection.rollbacks == 1
    assert connection.closed is True


def test_connection_failure_keeps_the_existing_configuration_error(monkeypatch):
    configure_postgres(monkeypatch)
    install_fake_psycopg(
        monkeypatch,
        connect_error=RuntimeError("connection to db.internal failed"),
    )

    with pytest.raises(database.DatabaseConfigurationError) as error:
        database.preflight_postgres()

    assert "RuntimeError" in str(error.value)
    safe_assertions(str(error.value))


def test_missing_driver_is_reported_without_connecting(monkeypatch):
    configure_postgres(monkeypatch)
    connect_urls = install_fake_psycopg(monkeypatch, connection=None)
    monkeypatch.setitem(sys.modules, "psycopg", None)

    with pytest.raises(database.PostgresBackendUnavailable) as error:
        database.preflight_postgres()

    assert "psycopg" in str(error.value)
    assert connect_urls == []


# --- the existing guards must keep holding ----------------------------------


def test_preflight_respects_the_pytest_opt_in_guard(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)
    monkeypatch.delenv(database.ALLOW_POSTGRES_IN_TESTS_ENV, raising=False)
    monkeypatch.setattr(database, "_running_under_pytest", lambda: True)
    connect_urls = install_fake_psycopg(
        monkeypatch,
        connection=ScriptedConnection(),
    )

    with pytest.raises(database.PostgresInTestsError):
        database.preflight_postgres()

    with pytest.raises(database.PostgresInTestsError):
        database.initialize_database()

    assert connect_urls == []


def test_preflight_error_is_a_database_configuration_error():
    assert issubclass(
        database.PostgresPreflightError,
        database.DatabaseConfigurationError,
    )


# --- constants must not drift from their authoritative sources ---------------


def test_expected_revision_matches_the_alembic_head():
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    script = ScriptDirectory.from_config(config)

    assert script.get_current_head() == database.POSTGRES_BASELINE_REVISION


def test_preflight_constants_match_the_migration_spec():
    from app.data_migration import spec

    assert database.POSTGRES_BASELINE_REVISION == spec.EXPECTED_ALEMBIC_REVISION
    assert set(database.POSTGRES_REQUIRED_TABLES) == set(spec.TABLES_BY_NAME)


def test_alembic_version_table_constant_matches_alembic_default():
    assert database.ALEMBIC_VERSION_TABLE == "alembic_version"
