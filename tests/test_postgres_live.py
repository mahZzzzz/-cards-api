"""Batch 2: live PostgreSQL integration tests (explicit opt-in).

These tests are the only automated suite that opens a real PostgreSQL
connection. Ordinary pytest runs skip the whole module: SQLite remains the
default and the project's ``cards.db`` is never touched. The suite targets
only the disposable ``cards_api_test`` database and uses the application's
existing functions (``database`` and ``app.cards.repository``) instead of
re-implementing persistence logic.

Opt-in requirements
-------------------
1. ``DATABASE_ALLOW_POSTGRES_IN_TESTS=1``
2. ``CARDS_POSTGRES_TEST_URL`` (preferred) or ``DATABASE_URL`` set to a
   PostgreSQL URL whose database name is exactly ``cards_api_test``.

The URL is read once at import time. It is never printed, logged, or included
in failure messages. Authentication must already work without the password
appearing in the command line, for example through a ``pgpass.conf`` file or a
shell that already exports the credentials.

Safe manual execution (PowerShell, repository root)
---------------------------------------------------
Put the password in ``%APPDATA%\\postgresql\\pgpass.conf`` first, then::

    $env:CARDS_POSTGRES_TEST_URL = "postgresql://<role>@127.0.0.1:5432/cards_api_test"
    $env:DATABASE_ALLOW_POSTGRES_IN_TESTS = "1"
    .\\.venv\\Scripts\\python.exe -m pytest tests/test_postgres_live.py -v
    Remove-Item Env:CARDS_POSTGRES_TEST_URL
    Remove-Item Env:DATABASE_ALLOW_POSTGRES_IN_TESTS

Replace ``<role>`` with the PostgreSQL role; do not put a password in the URL
or in the command line.

The guard helpers below are also exercised offline by
``tests/test_postgres_live_guard.py``, so the safety rules are tested even
when no PostgreSQL server is reachable.
"""

from __future__ import annotations

import importlib.util
import os
import uuid
from collections.abc import Mapping
from urllib.parse import unquote, urlsplit

import pytest

import database
from app.postgres_adapter import PostgresConnection
from app.sql import execute as execute_sql

POSTGRES_TEST_URL_ENV = "CARDS_POSTGRES_TEST_URL"
REQUIRED_DATABASE = "cards_api_test"

# Tables created by the Alembic baseline; their presence proves the test
# database has been prepared and that this suite is pointed at the right place.
APP_TABLES = (
    "agent_run_events",
    "agent_run_lifecycle",
    "agent_run_lifecycle_transitions",
    "agent_run_operation_intent_events",
    "agent_run_operation_intents",
    "agent_runs",
    "ai_usage",
    "cards",
    "comments",
    "counters",
    "login_attempts",
    "sessions",
    "users",
)

_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def configured_url(environ: Mapping[str, str] | None = None) -> str:
    """Return the test URL from a dedicated variable, then ``DATABASE_URL``.

    The dedicated variable keeps the application's ``DATABASE_URL`` untouched
    in the developer's shell. Either source is accepted so an already
    configured environment can run the suite without duplication.
    """

    env = os.environ if environ is None else environ
    value = env.get(POSTGRES_TEST_URL_ENV) or env.get("DATABASE_URL") or ""

    return value.strip()


def opted_in(environ: Mapping[str, str] | None = None) -> bool:
    """Return True only for an explicit PostgreSQL test opt-in."""

    env = os.environ if environ is None else environ
    value = env.get(database.ALLOW_POSTGRES_IN_TESTS_ENV, "")

    return value.strip().casefold() in _TRUE_VALUES


def driver_available() -> bool:
    """Return True when the pinned psycopg driver is importable."""

    return importlib.util.find_spec("psycopg") is not None


def database_name(url: str) -> str:
    """Return the database-name path component of a URL, percent-decoded."""

    path = unquote(urlsplit(url).path)

    if path.startswith("/"):
        path = path[1:]

    return path


def validate_live_url(url: str) -> str:
    """Return the validated database name, or raise a safe ``ValueError``.

    The supplied URL is never echoed. Only the required database name appears
    in messages, so a password embedded in the URL cannot leak into pytest
    output.
    """

    if not url:
        raise ValueError(
            f"Live PostgreSQL tests need {POSTGRES_TEST_URL_ENV} (or "
            f"DATABASE_URL) pointing at {REQUIRED_DATABASE}."
        )

    try:
        config = database.parse_database_url(url)
    except database.DatabaseConfigurationError as error:
        raise ValueError(
            "Live PostgreSQL tests need a valid PostgreSQL URL; the "
            "configured value was rejected."
        ) from error

    if config.backend != database.POSTGRESQL_BACKEND:
        raise ValueError(
            "Live PostgreSQL tests must never run against SQLite."
        )

    name = database_name(url)

    if name != REQUIRED_DATABASE:
        raise ValueError(
            "Live PostgreSQL tests only run against the disposable "
            f"{REQUIRED_DATABASE} database."
        )

    return name


def skip_reason(
    url: str,
    is_opted_in: bool,
    has_driver: bool,
) -> str | None:
    """Return why the live suite must be skipped, or None when it can run."""

    if not is_opted_in:
        return (
            "Live PostgreSQL tests require "
            f"{database.ALLOW_POSTGRES_IN_TESTS_ENV}=1."
        )

    if not url:
        return (
            "Live PostgreSQL tests require "
            f"{POSTGRES_TEST_URL_ENV} (or DATABASE_URL) pointing at "
            f"{REQUIRED_DATABASE}."
        )

    if not has_driver:
        return (
            "Live PostgreSQL tests require the psycopg driver in this "
            "interpreter."
        )

    return None


_URL = configured_url()
_SKIP_REASON = skip_reason(
    _URL,
    opted_in(),
    driver_available(),
)

pytestmark = pytest.mark.skipif(
    _SKIP_REASON is not None,
    reason=_SKIP_REASON or "",
)


@pytest.fixture(autouse=True)
def live_postgres(isolated_database, monkeypatch):
    """Enable PostgreSQL, verify the real target, then yield.

    ``isolated_database`` from ``tests/conftest.py`` runs first, so the
    ordinary SQLite fixture completes before PostgreSQL is selected. The
    environment change is scoped to this test through monkeypatch.
    """

    try:
        validate_live_url(_URL)
    except ValueError as error:
        pytest.fail(str(error))

    monkeypatch.setenv("DATABASE_URL", _URL)
    monkeypatch.setenv(database.ALLOW_POSTGRES_IN_TESTS_ENV, "1")

    connection = database.get_connection()

    try:
        if not isinstance(connection, PostgresConnection):
            pytest.fail(
                "The live suite must use the PostgreSQL adapter, not SQLite."
            )

        current = execute_sql(
            connection, "SELECT current_database()"
        ).fetchone()[0]

        if current != REQUIRED_DATABASE:
            pytest.fail(
                "Refusing to run: the connection does not use the "
                f"disposable {REQUIRED_DATABASE} database."
            )

        missing = [
            table
            for table in APP_TABLES
            if execute_sql(
                connection,
                """
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = 'public' AND table_name = ?
                """,
                (table,),
            ).fetchone()
            is None
        ]

        if missing:
            pytest.fail(
                "The test database is missing Alembic baseline tables: "
                + ", ".join(missing)
            )
    finally:
        connection.close()

    yield


@pytest.fixture
def live_prefix(live_postgres):
    """Return a unique marker and remove only rows created by this test.

    Counters are intentionally left advanced: allocation is monotonic and
    rewinding them would be a destructive reset of the test database.
    """

    prefix = f"pytest-live-{uuid.uuid4().hex}"

    yield prefix

    connection = database.get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                """
                DELETE FROM comments
                WHERE card_id IN (
                    SELECT id FROM cards WHERE title LIKE ?
                )
                """,
                (f"{prefix}%",),
            )
            execute_sql(
                connection,
                "DELETE FROM cards WHERE title LIKE ?",
                (f"{prefix}%",),
            )
            execute_sql(
                connection,
                "DELETE FROM users WHERE username LIKE ?",
                (f"{prefix}%",),
            )
    finally:
        connection.close()


def card_payload(prefix: str, suffix: str = "card", **overrides) -> dict:
    payload = {
        "id": 0,  # create_card ignores this candidate and allocates its own.
        "title": f"{prefix}-{suffix}",
        "description": "Created by the live PostgreSQL integration suite.",
        "status": "spec",
        "assignee": None,
    }
    payload.update(overrides)

    return payload


def find_card(card_id: int):
    return next(
        (row for row in database.load_cards() if row["id"] == card_id),
        None,
    )


def test_card_creation_and_reading(live_prefix):
    payload = card_payload(live_prefix)
    card_id = database.create_card(payload)

    assert isinstance(card_id, int)
    assert not isinstance(card_id, bool)
    assert card_id >= 1

    stored = find_card(card_id)

    assert stored is not None
    assert stored["title"] == payload["title"]
    assert stored["description"] == payload["description"]
    assert stored["status"] == payload["status"]
    assert stored["assignee"] is None

    # The adapter must expose key, positional and dict access on real rows.
    connection = database.get_connection()

    try:
        row = execute_sql(
            connection,
            "SELECT id, title FROM cards WHERE id = ?",
            (card_id,),
        ).fetchone()
    finally:
        connection.close()

    assert row is not None
    assert row["id"] == card_id
    assert row[0] == card_id
    assert row[1] == payload["title"]
    assert dict(row) == {"id": card_id, "title": payload["title"]}


def test_card_update_is_persisted(live_prefix):
    card_id = database.create_card(card_payload(live_prefix))

    database.save_card(
        {
            "id": card_id,
            "title": f"{live_prefix}-updated",
            "description": "Updated by the live PostgreSQL suite.",
            "status": "ready",
            "assignee": "Live Tester",
        }
    )

    stored = find_card(card_id)

    assert stored is not None
    assert stored["title"] == f"{live_prefix}-updated"
    assert stored["description"] == "Updated by the live PostgreSQL suite."
    assert stored["status"] == "ready"
    assert stored["assignee"] == "Live Tester"


def test_card_deletion_removes_comments(live_prefix):
    card_id = database.create_card(card_payload(live_prefix))
    comment_id = database.create_comment(
        {
            "id": 0,  # create_comment allocates its own ID.
            "card_id": card_id,
            "author": "Live suite",
            "text": f"{live_prefix}-comment",
        }
    )

    matching = [
        comment
        for comment in database.load_comments()
        if comment["card_id"] == card_id
    ]

    assert [comment["id"] for comment in matching] == [comment_id]

    assert database.delete_card(card_id) is True
    assert find_card(card_id) is None
    assert all(
        comment["id"] != comment_id
        for comment in database.load_comments()
    )
    assert database.delete_card(card_id) is False


def test_transaction_rollback_undoes_insert_and_counter(live_prefix):
    # Ensure the counter row exists so the rollback assertion is meaningful.
    database.create_card(card_payload(live_prefix, "seed"))
    before, _ = database.get_next_ids()
    title = f"{live_prefix}-rolled-back"
    connection = database.get_connection()

    try:
        with pytest.raises(RuntimeError, match="forced rollback"):
            with connection:
                card_id = database.allocate_counter(
                    connection,
                    database.CARD_COUNTER,
                    "cards",
                )
                execute_sql(
                    connection,
                    """
                    INSERT INTO cards (id, title, description, status, assignee)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (card_id, title, "Rolled back", "spec", None),
                )
                raise RuntimeError("forced rollback")
    finally:
        connection.close()

    after, _ = database.get_next_ids()

    assert after == before
    assert all(card["title"] != title for card in database.load_cards())


def test_failed_card_insert_does_not_consume_a_counter(live_prefix):
    database.create_card(card_payload(live_prefix, "seed"))
    before, _ = database.get_next_ids()

    with pytest.raises(Exception) as error:
        database.create_card(
            card_payload(live_prefix, "invalid", title=None)
        )

    # PostgreSQL NOT NULL violation, surfaced by the real driver.
    assert getattr(error.value, "sqlstate", None) == "23502"
    assert database.get_next_ids()[0] == before


def test_comment_creation_is_authoritative_on_a_missing_parent(live_prefix):
    # Batch D3 on the real backend: the parent-card check runs inside the same
    # transaction as the INSERT. A card that does not exist makes the locked
    # ``SELECT ... FOR UPDATE`` find no row, so the comment is an authoritative
    # miss (None) -- never a foreign-key error -- and the transaction rolls back
    # without consuming a comment ID. Nothing is written, so no cleanup is
    # needed and unrelated rows are untouched.
    missing_card_id = 99_999_999
    before = database.get_next_ids()[1]

    assert database.create_comment(
        {
            "id": 0,  # create_comment allocates its own ID.
            "card_id": missing_card_id,
            "author": "Live suite",
            "text": f"{live_prefix}-ghost",
        }
    ) is None

    assert database.get_next_ids()[1] == before
    assert all(row["card_id"] != missing_card_id for row in database.load_comments())


def test_comment_persists_then_is_removed_with_its_card(live_prefix):
    # The happy path D3 must preserve: a comment on a durable card is listed
    # from PostgreSQL and a card delete cascades it away.
    card_id = database.create_card(card_payload(live_prefix, "commented"))
    comment_id = database.create_comment(
        {
            "id": 0,
            "card_id": card_id,
            "author": "Live suite",
            "text": f"{live_prefix}-note",
        }
    )

    assert comment_id is not None
    rows = [
        row
        for row in database.list_comments(card_id)
        if row["id"] == comment_id
    ]
    assert [row["author"] for row in rows] == ["Live suite"]
    assert rows[0]["text"] == f"{live_prefix}-note"

    assert database.delete_card(card_id) is True
    assert database.list_comments(card_id) == []


def test_counter_allocation_is_unique_and_persists(live_prefix):
    first = database.create_card(card_payload(live_prefix, "first"))
    second = database.create_card(card_payload(live_prefix, "second"))

    assert second == first + 1

    next_card_id, _ = database.get_next_ids()

    assert next_card_id == second + 1

    # get_next_ids opens its own connection, so this proves persistence.
    assert database.get_next_ids()[0] == next_card_id

    connection = database.get_connection()

    try:
        stored = execute_sql(
            connection,
            "SELECT value FROM counters WHERE name = ?",
            (database.CARD_COUNTER,),
        ).fetchone()
    finally:
        connection.close()

    assert stored is not None
    assert stored["value"] == next_card_id


def test_adapter_translates_placeholders_and_percent_literals(live_prefix):
    connection = database.get_connection()

    try:
        row = execute_sql(
            connection,
            "SELECT ? AS answer, '100%' AS label",
            (42,),
        ).fetchone()

        assert row["answer"] == 42
        assert row[0] == 42
        assert row["label"] == "100%"
        assert dict(row) == {"answer": 42, "label": "100%"}

        # A question mark inside a string literal must not become a parameter.
        row = execute_sql(
            connection,
            "SELECT 'what?' AS question, ? AS value",
            (7,),
        ).fetchone()

        assert row["question"] == "what?"
        assert row["value"] == 7

        rows = execute_sql(
            connection,
            "SELECT ? AS n UNION ALL SELECT ?",
            (1, 2),
        ).fetchall()

        assert [item["n"] for item in rows] == [1, 2]
    finally:
        connection.close()


def test_create_user_returns_bigserial_id_and_rejects_duplicates(live_prefix):
    username = f"{live_prefix}-user"

    user_id = database.create_user(
        username,
        "not-a-real-hash",
        "member",
        "2026-01-01T00:00:00+00:00",
    )

    assert isinstance(user_id, int)
    assert user_id >= 1

    stored = database.get_user_by_username(username)

    assert stored is not None
    assert stored["id"] == user_id
    assert stored["role"] == "member"

    with pytest.raises(database.UserAlreadyExistsError):
        database.create_user(
            username,
            "not-a-real-hash",
            "member",
            "2026-01-01T00:00:00+00:00",
        )
