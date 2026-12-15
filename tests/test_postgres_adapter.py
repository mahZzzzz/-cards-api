"""Batch 1: PostgreSQL runtime connection integration.

All tests use fake DB-API and psycopg objects. No PostgreSQL server or driver
is required and the project's real cards.db is never touched.
"""

import sqlite3
import sys
import types

import pytest

import database
from app.postgres_adapter import Cursor, PostgresConnection, Row
from app.sql import execute as execute_sql

DESCRIPTION = (("id",), ("title",))


class FakeCursor:
    def __init__(self, rows=(), description=None, rowcount=-1):
        self._rows = list(rows)
        self.description = description
        self.rowcount = rowcount
        self.closed = False

    def fetchone(self):
        if not self._rows:
            return None

        return self._rows.pop(0)

    def fetchall(self):
        rows = self._rows
        self._rows = []
        return rows

    def fetchmany(self, size=None):
        if size is None:
            size = len(self._rows)

        rows = self._rows[:size]
        self._rows = self._rows[size:]
        return rows

    def __iter__(self):
        return iter(self._rows)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, cursor):
        self.cursor = cursor
        self.calls = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, *args):
        self.calls.append((sql, args))
        return self.cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def make_adapter(rows=(), description=None, rowcount=-1):
    cursor = FakeCursor(rows, description, rowcount)
    connection = FakeConnection(cursor)
    return PostgresConnection(connection), connection, cursor


def test_execute_without_parameters_preserves_the_call_shape():
    adapter, connection, _ = make_adapter()

    result = adapter.execute("SELECT 1")

    assert isinstance(result, Cursor)
    assert connection.calls == [("SELECT 1", ())]


def test_execute_with_parameters_preserves_the_call_shape():
    adapter, connection, _ = make_adapter()
    params = (1,)

    adapter.execute("SELECT * FROM cards WHERE id = ?", params)

    assert connection.calls == [
        ("SELECT * FROM cards WHERE id = ?", (params,))
    ]


def test_fetchone_supports_key_index_and_dict_access():
    adapter, _, _ = make_adapter([(1, "First")], DESCRIPTION)

    row = adapter.execute("SELECT id, title FROM cards").fetchone()

    assert isinstance(row, Row)
    assert row["id"] == 1
    assert row["title"] == "First"
    assert row[0] == 1
    assert row[1] == "First"
    assert dict(row) == {"id": 1, "title": "First"}


def test_fetchone_returns_none_when_the_result_is_empty():
    adapter, _, _ = make_adapter()

    assert adapter.execute("SELECT id FROM cards").fetchone() is None


def test_fetchall_wraps_every_row():
    adapter, _, _ = make_adapter(
        [(1, "First"), (2, "Second")],
        DESCRIPTION,
    )

    rows = adapter.execute("SELECT id, title FROM cards").fetchall()

    assert [row["id"] for row in rows] == [1, 2]
    assert [row[0] for row in rows] == [1, 2]
    assert [dict(row) for row in rows] == [
        {"id": 1, "title": "First"},
        {"id": 2, "title": "Second"},
    ]


def test_fetchmany_wraps_rows():
    adapter, _, _ = make_adapter(
        [(1, "First"), (2, "Second")],
        DESCRIPTION,
    )

    cursor = adapter.execute("SELECT id, title FROM cards")

    assert [row["id"] for row in cursor.fetchmany(1)] == [1]
    assert [row["id"] for row in cursor.fetchmany(1)] == [2]


def test_cursor_is_iterable():
    adapter, _, _ = make_adapter(
        [(1, "First"), (2, "Second")],
        DESCRIPTION,
    )

    rows = list(adapter.execute("SELECT id, title FROM cards"))

    assert [row["id"] for row in rows] == [1, 2]


def test_rowcount_is_delegated():
    adapter, _, _ = make_adapter(rowcount=7)

    cursor = adapter.execute("UPDATE cards SET title = 'Updated'")

    assert cursor.rowcount == 7


def test_cursor_metadata_and_close_are_delegated():
    adapter, _, fake_cursor = make_adapter(description=DESCRIPTION)

    cursor = adapter.execute("SELECT id, title FROM cards")

    assert cursor.description == DESCRIPTION
    cursor.close()
    assert fake_cursor.closed is True


def test_context_manager_commits_on_success_and_does_not_close():
    adapter, connection, _ = make_adapter()

    with adapter as active:
        assert active is adapter
        adapter.execute("INSERT INTO cards (id) VALUES (1)")

    assert connection.commits == 1
    assert connection.rollbacks == 0
    assert connection.closed is False


def test_context_manager_rolls_back_and_propagates_errors():
    adapter, connection, _ = make_adapter()

    with pytest.raises(RuntimeError, match="boom"):
        with adapter:
            raise RuntimeError("boom")

    assert connection.rollbacks == 1
    assert connection.commits == 0
    assert connection.closed is False


def test_explicit_commit_rollback_and_close_are_delegated():
    adapter, connection, _ = make_adapter()

    adapter.commit()
    adapter.rollback()
    adapter.close()

    assert connection.commits == 1
    assert connection.rollbacks == 1
    assert connection.closed is True


def test_mapping_rows_are_normalised_to_row_objects():
    adapter, _, _ = make_adapter(
        [{"id": 1, "title": "First"}],
        DESCRIPTION,
    )

    row = adapter.execute("SELECT id, title FROM cards").fetchone()

    assert isinstance(row, Row)
    assert row["id"] == 1
    assert row[0] == 1
    assert dict(row) == {"id": 1, "title": "First"}


def test_adapter_works_with_the_sql_translation_seam():
    adapter, connection, _ = make_adapter()

    execute_sql(
        adapter,
        "SELECT * FROM cards WHERE id = ?",
        (1,),
    )

    assert connection.calls == [
        ("SELECT * FROM cards WHERE id = %s", ((1,),))
    ]


def test_sqlite_connections_remain_native_and_unchanged(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "native.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    connection = database.get_connection()

    try:
        assert isinstance(connection, sqlite3.Connection)
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1

        connection.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
        connection.execute("INSERT INTO t (id) VALUES (?)", (1,))
        row = connection.execute("SELECT id FROM t").fetchone()

        assert row["id"] == 1
    finally:
        connection.close()


def configure_postgres(
    monkeypatch,
    url="postgresql://user@localhost/cards",
):
    monkeypatch.setenv("DATABASE_URL", url)
    monkeypatch.setenv(database.ALLOW_POSTGRES_IN_TESTS_ENV, "1")
    monkeypatch.setattr(database, "_running_under_pytest", lambda: True)


def install_fake_psycopg(monkeypatch, *, error=None):
    """Install a fake psycopg module; no server or driver is required."""

    module = types.ModuleType("psycopg")
    connect_calls = []
    connections = []

    def connect(url, **kwargs):
        connect_calls.append(url)

        if error is not None:
            raise error

        connection = FakeConnection(FakeCursor())
        connections.append(connection)
        return connection

    module.connect = connect
    monkeypatch.setitem(sys.modules, "psycopg", module)

    return connect_calls, connections


def test_get_connection_returns_the_postgres_adapter(monkeypatch):
    configure_postgres(monkeypatch)
    connect_calls, connections = install_fake_psycopg(monkeypatch)

    connection = database.get_connection()

    assert isinstance(connection, PostgresConnection)
    assert connect_calls == ["postgresql://user@localhost/cards"]
    # No SQLite PRAGMA or schema statement runs on PostgreSQL.
    assert connections[0].calls == []

    connection.close()
    assert connections[0].closed is True


@pytest.mark.parametrize(
    ("configured_url", "driver_url"),
    [
        (
            "postgres://user@localhost/cards",
            "postgresql://user@localhost/cards",
        ),
        (
            "postgresql+psycopg://user@localhost/cards",
            "postgresql://user@localhost/cards",
        ),
        (
            "postgresql://user@localhost/cards",
            "postgresql://user@localhost/cards",
        ),
    ],
)
def test_postgres_driver_urls_are_normalised(
    monkeypatch,
    configured_url,
    driver_url,
):
    configure_postgres(monkeypatch, configured_url)
    connect_calls, _ = install_fake_psycopg(monkeypatch)

    connection = database.get_connection()

    try:
        assert connect_calls == [driver_url]
    finally:
        connection.close()


def test_postgres_adapter_translates_parameters_and_commits(monkeypatch):
    configure_postgres(monkeypatch)
    _, connections = install_fake_psycopg(monkeypatch)
    connection = database.get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                "SELECT * FROM cards WHERE id = ?",
                (1,),
            )
    finally:
        connection.close()

    assert connections[0].calls == [
        ("SELECT * FROM cards WHERE id = %s", ((1,),))
    ]
    assert connections[0].commits == 1
    assert connections[0].closed is True


def test_postgres_connection_failures_do_not_echo_the_url(monkeypatch):
    configure_postgres(
        monkeypatch,
        "postgresql://user:secret@localhost/cards",
    )
    install_fake_psycopg(
        monkeypatch,
        error=RuntimeError("could not connect to user:secret"),
    )

    with pytest.raises(database.DatabaseConfigurationError) as error:
        database.get_connection()

    message = str(error.value)

    assert "secret" not in message
    assert "RuntimeError" in message


class PreflightCursor:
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


class PreflightConnection:
    """Raw fake connection answering only the Batch B startup preflight.

    Any SQL beyond the read-only probes (CREATE TABLE, PRAGMA, INSERT, ...)
    raises, so this fake pins the guarantee that initialize_database never
    creates or modifies a PostgreSQL schema.
    """

    def __init__(self, tables, revisions):
        self.tables = set(tables)
        self.revisions = tuple(revisions)
        self.calls = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, params=None):
        self.calls.append((sql, params))

        if "to_regclass" in sql:
            name = params[0]
            return PreflightCursor([(name in self.tables,)])

        if "FROM alembic_version" in sql:
            return PreflightCursor(
                [(revision,) for revision in self.revisions]
            )

        raise AssertionError(f"startup issued unexpected SQL on PostgreSQL: {sql}")

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def test_initialize_database_never_creates_postgres_schema(monkeypatch):
    configure_postgres(monkeypatch)
    connection = PreflightConnection(
        tuple(database.POSTGRES_REQUIRED_TABLES) + ("alembic_version",),
        (database.POSTGRES_BASELINE_REVISION,),
    )

    module = types.ModuleType("psycopg")
    module.connect = lambda url, **kwargs: connection
    monkeypatch.setitem(sys.modules, "psycopg", module)

    assert database.initialize_database() is None
    # Startup only issues the read-only preflight probes and closes the
    # connection again; no CREATE TABLE, PRAGMA, INSERT or counter seeding.
    statements = [sql for sql, _ in connection.calls]
    assert statements
    assert all(
        sql.strip().upper().startswith("SELECT") for sql in statements
    )
    assert connection.closed is True


def test_open_postgres_connection_bounds_the_connect_wait(monkeypatch):
    """Batch C: every PostgreSQL connect carries the bounded timeout.

    A black-holed host must not park a request worker thread (or the
    startup preflight) indefinitely, so the timeout keyword is pinned to
    the module constant.
    """

    configure_postgres(monkeypatch)

    recorded = {}
    module = types.ModuleType("psycopg")

    def connect(url, **kwargs):
        recorded["url"] = url
        recorded.update(kwargs)
        return FakeConnection(FakeCursor())

    module.connect = connect
    monkeypatch.setitem(sys.modules, "psycopg", module)

    connection = database.get_connection()

    try:
        assert recorded["url"] == "postgresql://user@localhost/cards"
        assert (
            recorded["connect_timeout"]
            == database.POSTGRES_CONNECT_TIMEOUT_SECONDS
        )
    finally:
        connection.close()
