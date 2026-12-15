"""Batch 1: SQL parameter conversion seam.

The helper must leave the SQLite path byte-for-byte unchanged while making
the future PostgreSQL path safe. No test here opens a PostgreSQL connection.
"""

import sqlite3
from pathlib import Path

import pytest

from app import sql as sql_helpers

ROOT = Path(__file__).resolve().parents[1]
PRODUCTION_SQL_MODULES = (
    ROOT / "database.py",
    ROOT / "app" / "cards" / "repository.py",
)


class RecordingConnection:
    """Records the exact execute() call shape without a real database."""

    def __init__(self):
        self.calls = []

    def execute(self, sql, *args):
        self.calls.append((sql, args))
        return "cursor"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        (
            "SELECT * FROM cards WHERE id = ?",
            "SELECT * FROM cards WHERE id = %s",
        ),
        (
            "INSERT INTO cards (id, title) VALUES (?, ?)",
            "INSERT INTO cards (id, title) VALUES (%s, %s)",
        ),
        (
            "UPDATE cards SET title = ? WHERE id = ?",
            "UPDATE cards SET title = %s WHERE id = %s",
        ),
    ],
)
def test_postgresql_translates_positional_placeholders(sql, expected):
    assert (
        sql_helpers.translate_placeholders(
            sql,
            sql_helpers.POSTGRESQL_BACKEND,
        )
        == expected
    )


def test_sqlite_translation_is_a_passthrough():
    sql = (
        "SELECT * FROM cards WHERE title = ? "
        "AND note LIKE '100%' -- why?\n/* ? */"
    )

    assert (
        sql_helpers.translate_placeholders(sql, sql_helpers.SQLITE_BACKEND)
        == sql
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT '?' AS literal",
        "SELECT 'it''s ?' AS literal",
        'SELECT "card?title" FROM cards',
        "SELECT `card?title` FROM cards",
        "SELECT [card?title] FROM cards",
        "SELECT 1 -- why?\nFROM cards",
        "SELECT 1 /* why? */ FROM cards",
        "SELECT $$?$$",
        "SELECT $tag$? and ?$tag$",
    ],
)
def test_question_marks_in_sql_literals_and_comments_are_preserved(sql):
    assert (
        sql_helpers.translate_placeholders(
            sql,
            sql_helpers.POSTGRESQL_BACKEND,
        )
        == sql
    )


def test_percent_signs_are_escaped_for_postgresql():
    sql = "SELECT '100%' FROM cards WHERE id = ?"

    assert (
        sql_helpers.translate_placeholders(
            sql,
            sql_helpers.POSTGRESQL_BACKEND,
        )
        == "SELECT '100%%' FROM cards WHERE id = %s"
    )


def test_percent_signs_are_escaped_in_identifiers_and_comments():
    sql = 'SELECT "a%b" /* 5% */ FROM cards -- 2%\nWHERE id = ?'

    assert (
        sql_helpers.translate_placeholders(
            sql,
            sql_helpers.POSTGRESQL_BACKEND,
        )
        == 'SELECT "a%%b" /* 5%% */ FROM cards -- 2%%\nWHERE id = %s'
    )


def test_percent_signs_can_be_left_alone_without_parameters():
    assert (
        sql_helpers.translate_placeholders(
            "SELECT '100%'",
            sql_helpers.POSTGRESQL_BACKEND,
            escape_percent=False,
        )
        == "SELECT '100%'"
    )


def test_unknown_backend_is_rejected():
    with pytest.raises(ValueError, match="backend"):
        sql_helpers.translate_placeholders("SELECT 1", "oracle")


def test_execute_preserves_native_sqlite_behavior(tmp_path):
    connection = sqlite3.connect(tmp_path / "helper.db")
    connection.row_factory = sqlite3.Row

    try:
        sql_helpers.execute(
            connection,
            "CREATE TABLE cards (id INTEGER PRIMARY KEY, title TEXT)",
        )
        cursor = sql_helpers.execute(
            connection,
            "INSERT INTO cards (id, title) VALUES (?, ?)",
            (1, "100%"),
        )

        assert cursor.rowcount == 1
        assert isinstance(connection, sqlite3.Connection)

        row = sql_helpers.execute(
            connection,
            "SELECT id, title FROM cards WHERE title = ?",
            ("100%",),
        ).fetchone()

        assert row["id"] == 1
        assert row["title"] == "100%"
    finally:
        connection.close()


def test_execute_keeps_the_sqlite_no_parameter_call_shape():
    connection = RecordingConnection()

    result = sql_helpers.execute(
        connection,
        "SELECT 1",
        backend=sql_helpers.SQLITE_BACKEND,
    )

    assert result == "cursor"
    assert connection.calls == [("SELECT 1", ())]


def test_execute_keeps_the_sqlite_parameter_call_shape():
    connection = RecordingConnection()
    params = (1, "title")

    sql_helpers.execute(
        connection,
        "SELECT * FROM cards WHERE id = ? AND title = ?",
        params,
        backend=sql_helpers.SQLITE_BACKEND,
    )

    assert connection.calls == [
        ("SELECT * FROM cards WHERE id = ? AND title = ?", (params,))
    ]


def test_execute_translates_for_postgresql_with_parameters():
    connection = RecordingConnection()
    params = ("title",)

    result = sql_helpers.execute(
        connection,
        "SELECT * FROM cards WHERE title = ? AND note = '50%'",
        params,
        backend=sql_helpers.POSTGRESQL_BACKEND,
    )

    assert result == "cursor"
    assert connection.calls == [
        (
            "SELECT * FROM cards WHERE title = %s AND note = '50%%'",
            (params,),
        )
    ]


def test_execute_does_not_escape_percent_without_parameters():
    connection = RecordingConnection()

    sql_helpers.execute(
        connection,
        "SELECT '50%'",
        backend=sql_helpers.POSTGRESQL_BACKEND,
    )

    assert connection.calls == [("SELECT '50%'", ())]


def test_execute_infers_postgresql_for_non_sqlite_connections():
    connection = RecordingConnection()

    sql_helpers.execute(connection, "SELECT * FROM cards WHERE id = ?", (1,))

    assert connection.calls == [
        ("SELECT * FROM cards WHERE id = %s", ((1,),))
    ]


def test_production_sql_goes_through_the_execution_helper():
    for path in PRODUCTION_SQL_MODULES:
        source = path.read_text(encoding="utf-8")

        assert ".execute(" not in source, (
            f"{path.relative_to(ROOT)} still calls connection.execute directly"
        )
        assert "execute_sql(" in source
