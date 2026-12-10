"""Batch 4: deterministic concurrency and rollback regression tests.

SQLite is exercised with real threads against the isolated temporary file
database. PostgreSQL is exercised through the DB-API adapter with scripted
fake connections, because no server or driver is available and runtime
PostgreSQL stays disabled. The real ``cards.db`` is never touched.
"""

import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import pytest

import database
from app import auth
from app.postgres_adapter import PostgresConnection


class FakeCursor:
    def __init__(self, rows=(), description=None, rowcount=-1):
        self._rows = list(rows)
        self.description = description
        self.rowcount = rowcount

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
        pass


class ScriptedConnection:
    """A fake psycopg connection that records every translated statement."""

    def __init__(
        self,
        count=0,
        existing=None,
        counter_value=1,
        returning_id=None,
        fail_on=None,
    ):
        self.count = count
        self.existing = existing
        self.counter_value = counter_value
        self.returning_id = returning_id
        self.fail_on = fail_on
        self.calls = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, *args):
        self.calls.append((sql, args))

        if self.fail_on is not None and self.fail_on in sql:
            raise RuntimeError("simulated database failure")

        if "pg_advisory_xact_lock" in sql:
            return FakeCursor([(None,)], (("pg_advisory_xact_lock",),))

        if "SELECT COALESCE(MAX(id), 0)" in sql:
            return FakeCursor([(0,)], (("max",),))

        if "UPDATE counters" in sql and "RETURNING value" in sql:
            return FakeCursor([(self.counter_value,)], (("value",),))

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
    return fake, adapter


def card_payload(title="Concurrent card", candidate_id=1):
    return {
        "id": candidate_id,
        "title": title,
        "description": "Created concurrently",
        "status": "spec",
        "assignee": None,
    }


def comment_payload(card_id, text="Concurrent comment", candidate_id=1):
    return {
        "id": candidate_id,
        "card_id": card_id,
        "author": "Concurrent",
        "text": text,
    }


# ---------------------------------------------------------------------------
# Card and comment ID allocation
# ---------------------------------------------------------------------------


def test_concurrent_card_creation_allocates_unique_monotonic_ids():
    def create(index):
        return database.create_card(card_payload(f"Card {index}"))

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(create, range(20)))

    assert sorted(ids) == list(range(1, 21))
    assert len(set(ids)) == 20
    assert database.get_next_ids() == (21, 1)
    assert sorted(row["id"] for row in database.load_cards()) == list(
        range(1, 21)
    )


def test_concurrent_comment_creation_allocates_unique_monotonic_ids():
    card_id = database.create_card(card_payload("Comment host"))

    def create(index):
        return database.create_comment(
            comment_payload(card_id, f"Comment {index}")
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        ids = list(pool.map(create, range(20)))

    assert sorted(ids) == list(range(1, 21))
    assert len(set(ids)) == 20
    assert database.get_next_ids() == (2, 21)
    assert sorted(row["id"] for row in database.load_comments()) == list(
        range(1, 21)
    )


def test_counter_allocation_rolls_back_when_the_insert_fails():
    broken = card_payload("Invalid card")
    broken["title"] = None

    with pytest.raises(sqlite3.IntegrityError):
        database.create_card(broken)

    # The failed insert must roll back the allocation, so ID 1 is still free.
    assert database.get_next_ids() == (1, 1)
    assert database.create_card(card_payload("Valid card")) == 1
    assert database.get_next_ids() == (2, 1)


# ---------------------------------------------------------------------------
# AI quotas
# ---------------------------------------------------------------------------


def test_concurrent_quota_consumption_never_exceeds_the_limit():
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    quotas = [("assistant_chat", 5, 60)]

    def consume(_index):
        return database.consume_ai_quotas(7, quotas, now)

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(consume, range(20)))

    assert sum(result is None for result in results) == 5
    assert all(
        result is None or result > 0
        for result in results
    )

    connection = database.get_connection()
    try:
        row = connection.execute(
            """
            SELECT window_started_at, request_count
            FROM ai_usage
            WHERE user_id = ? AND route = ?
            """,
            (7, "assistant_chat"),
        ).fetchone()
    finally:
        connection.close()

    assert row["window_started_at"] == int(now.timestamp())
    assert row["request_count"] == 5


def test_quota_rejection_does_not_partially_charge_another_route():
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

    assert database.consume_ai_quotas(
        9,
        [("exhausted", 1, 60)],
        now,
    ) is None

    retry_after = database.consume_ai_quotas(
        9,
        [("fresh_route", 10, 60), ("exhausted", 1, 60)],
        now,
    )

    assert retry_after == 60

    connection = database.get_connection()
    try:
        rows = connection.execute(
            """
            SELECT route, request_count
            FROM ai_usage
            WHERE user_id = ?
            ORDER BY route
            """,
            (9,),
        ).fetchall()
    finally:
        connection.close()

    assert [(row["route"], row["request_count"]) for row in rows] == [
        ("exhausted", 1)
    ]


def test_postgresql_quota_takes_a_transaction_advisory_lock_first(
    monkeypatch,
):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    fake, _ = fake_postgres(
        monkeypatch,
        count=0,
        existing=(int(now.timestamp()), 0),
    )

    assert database.consume_ai_quotas(
        7,
        [("assistant_chat", 10, 60)],
        now,
    ) is None

    statements = [statement for statement, _ in fake.calls]

    assert "pg_advisory_xact_lock" in statements[0]
    assert fake.calls[0][1] == ((7,),)
    first_usage = next(
        index
        for index, statement in enumerate(statements)
        if "ai_usage" in statement
    )
    assert first_usage > 0
    assert not any("BEGIN IMMEDIATE" in statement for statement in statements)
    assert not any("PRAGMA" in statement.upper() for statement in statements)
    assert fake.commits == 1
    assert fake.rollbacks == 0
    assert fake.closed is True


def test_postgresql_quota_exception_rolls_back_the_whole_transaction(
    monkeypatch,
):
    now = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)
    fake, _ = fake_postgres(
        monkeypatch,
        count=0,
        existing=(int(now.timestamp()), 0),
        fail_on="INSERT INTO ai_usage",
    )

    with pytest.raises(RuntimeError, match="simulated database failure"):
        database.consume_ai_quotas(
            7,
            [("assistant_chat", 10, 60)],
            now,
        )

    assert fake.commits == 0
    assert fake.rollbacks == 1
    assert fake.closed is True


# ---------------------------------------------------------------------------
# PostgreSQL counter allocation and connection setup
# ---------------------------------------------------------------------------


def test_postgresql_counter_allocation_uses_one_atomic_returning_update():
    fake = ScriptedConnection(counter_value=5)
    adapter = PostgresConnection(fake)

    allocated = database.allocate_counter(
        adapter,
        database.CARD_COUNTER,
        "cards",
    )

    assert allocated == 4
    statements = [statement for statement, _ in fake.calls]
    assert any(
        "UPDATE counters" in statement
        and "RETURNING value" in statement
        for statement in statements
    )
    assert not any("BEGIN IMMEDIATE" in statement for statement in statements)
    assert not any("PRAGMA" in statement.upper() for statement in statements)
    assert not any("rowid" in statement.casefold() for statement in statements)


def test_postgresql_card_creation_allocates_and_commits_atomically(monkeypatch):
    fake, _ = fake_postgres(monkeypatch, counter_value=3)

    card_id = database.create_card(card_payload("PostgreSQL card"))

    assert card_id == 2
    statements = [statement for statement, _ in fake.calls]
    assert any(
        "UPDATE counters" in statement
        and "RETURNING value" in statement
        for statement in statements
    )
    assert any("INSERT INTO cards" in statement for statement in statements)
    assert not any("BEGIN IMMEDIATE" in statement for statement in statements)
    assert not any("PRAGMA" in statement.upper() for statement in statements)
    assert not any("rowid" in statement.casefold() for statement in statements)
    assert fake.commits == 1
    assert fake.rollbacks == 0
    assert fake.closed is True


def test_postgresql_connection_never_issues_sqlite_pragmas():
    fake = ScriptedConnection()
    adapter = PostgresConnection(fake)

    configured = database._configure_connection(
        adapter,
        database.POSTGRESQL_BACKEND,
    )

    assert configured is adapter
    assert fake.calls == []


def test_sqlite_connection_still_enables_foreign_keys(tmp_path):
    connection = sqlite3.connect(tmp_path / "configured.db")

    try:
        configured = database._configure_connection(
            connection,
            database.SQLITE_BACKEND,
        )

        assert configured is connection
        assert connection.execute(
            "PRAGMA foreign_keys"
        ).fetchone()[0] == 1
    finally:
        connection.close()


# ---------------------------------------------------------------------------
# Login attempts and bootstrap admin races
# ---------------------------------------------------------------------------


def test_concurrent_login_failures_are_counted_atomically():
    attempt_key = "shared-account-key"
    now_iso = "2026-12-10T12:00:00+00:00"
    window_start_iso = "2026-12-10T11:45:00+00:00"
    locked_until_iso = "2026-12-10T12:15:00+00:00"

    def record(_index):
        database.record_login_failure(
            attempt_key,
            now_iso,
            window_start_iso,
            max_attempts=100,
            locked_until_iso=locked_until_iso,
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(record, range(20)))

    attempt = database.get_login_attempt(attempt_key)

    assert attempt["failed_count"] == 20
    assert attempt["locked_until"] is None


def test_bootstrap_admin_race_creates_exactly_one_admin(monkeypatch):
    # Use a nested context so only these patches are undone; the autouse
    # fixture's isolated DB_PATH patch must stay active for the assertions.
    with monkeypatch.context() as race:
        race.setenv("BOOTSTRAP_ADMIN_USERNAME", "race-admin")
        race.setenv("BOOTSTRAP_ADMIN_PASSWORD", "bootstrap-password")
        race.setattr(auth, "hash_password", lambda _password: "test-hash")

        # Force both callers through the same count_users() == 0 window.
        race.setattr(database, "count_users", lambda: 0)

        auth.ensure_bootstrap_admin()
        auth.ensure_bootstrap_admin()

    assert database.count_users() == 1

    user = database.get_user_by_username("race-admin")
    assert user is not None
    assert user["role"] == "admin"
