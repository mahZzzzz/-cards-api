"""Batch 3: PostgreSQL-specific SQL branches without a real server.

The PostgreSQL path is exercised through the Batch 2 adapter and a fake
DB-API connection. The SQLite path keeps its native connection and behavior.
"""

import sqlite3
from datetime import datetime, timezone

import database
from app.postgres_adapter import PostgresConnection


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


class ScriptedConnection:
    """Return cursors based on the statement being executed."""

    def __init__(self, count=0, existing=None, returning_id=None):
        self.count = count
        self.existing = existing
        self.returning_id = returning_id
        self.calls = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, *args):
        self.calls.append((sql, args))

        if "SELECT COUNT(*) FROM ai_usage" in sql:
            return FakeCursor([(self.count,)], (("count",),))

        if "SELECT window_started_at, request_count" in sql:
            rows = [self.existing] if self.existing is not None else []
            return FakeCursor(
                rows,
                (("window_started_at",), ("request_count",)),
            )

        if "RETURNING id" in sql and self.returning_id is not None:
            return FakeCursor([(self.returning_id,)], (("id",),))

        return FakeCursor()

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def fake_postgres(monkeypatch, **kwargs):
    fake = ScriptedConnection(**kwargs)
    adapter = PostgresConnection(fake)
    monkeypatch.setattr(database, "get_connection", lambda: adapter)
    return fake


def test_create_user_uses_returning_on_postgresql(monkeypatch):
    fake = fake_postgres(monkeypatch, returning_id=42)

    user_id = database.create_user(
        "alice",
        "hash",
        "member",
        "2026-01-01T00:00:00+00:00",
    )

    assert user_id == 42

    sql, args = fake.calls[0]
    assert "INSERT INTO users" in sql
    assert "RETURNING id" in sql
    assert "%s" in sql
    assert args == (("alice", "hash", "member", "2026-01-01T00:00:00+00:00"),)
    assert fake.commits == 1
    assert fake.rollbacks == 0
    assert fake.closed is True


def test_create_user_keeps_lastrowid_on_sqlite():
    user_id = database.create_user(
        "sqlite-batch3",
        "hash",
        "member",
        "2026-01-01T00:00:00+00:00",
    )

    assert user_id > 0
    assert database.get_user_by_id(user_id)["username"] == "sqlite-batch3"


def test_postgresql_quota_pruning_uses_the_composite_key(monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    now_epoch = int(now.timestamp())
    fake = fake_postgres(
        monkeypatch,
        count=database.AI_USAGE_MAX_ROWS + 1,
        existing=(now_epoch, 0),
    )

    result = database.consume_ai_quotas(
        1,
        [("assistant", 10, 60)],
        now,
    )

    assert result is None
    statements = [sql for sql, _ in fake.calls]
    assert not any("BEGIN IMMEDIATE" in sql for sql in statements)
    assert not any("rowid" in sql.casefold() for sql in statements)
    assert any("(user_id, route) IN" in sql for sql in statements)
    assert fake.commits == 1
    assert fake.rollbacks == 0
    assert fake.closed is True


def test_postgresql_quota_rejection_rolls_back_without_writes(monkeypatch):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    now_epoch = int(now.timestamp())
    fake = fake_postgres(
        monkeypatch,
        count=0,
        existing=(now_epoch, 10),
    )

    retry_after = database.consume_ai_quotas(
        1,
        [("assistant", 10, 60)],
        now,
    )

    assert retry_after == 60
    statements = [sql for sql, _ in fake.calls]
    assert not any("INSERT INTO ai_usage" in sql for sql in statements)
    assert fake.rollbacks == 1
    assert fake.commits == 0
    assert fake.closed is True


def test_sqlite_quota_path_keeps_begin_immediate_and_rowid(
    tmp_path,
    monkeypatch,
):
    db_path = tmp_path / "quota.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    database.initialize_database()

    traces = []

    def traced_connection():
        connection = sqlite3.connect(db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.set_trace_callback(traces.append)
        return connection

    monkeypatch.setattr(database, "get_connection", traced_connection)
    monkeypatch.setattr(database, "AI_USAGE_MAX_ROWS", -1)

    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    result = database.consume_ai_quotas(
        1,
        [("assistant", 10, 60)],
        now,
    )

    assert result is None
    assert any("BEGIN IMMEDIATE" in statement for statement in traces)
    assert any("rowid" in statement.casefold() for statement in traces)
