"""Persistence for cards and comments.

Connections and the database path stay owned by :mod:`database`: every
operation calls ``database.get_connection()`` so the ``DB_PATH`` monkeypatch
used by the test suite keeps working. Counters are shared with the rest of
the application and live in the ``counters`` table; allocation is atomic so
concurrent writers never reuse an ID.
"""

import database
from app.sql import execute as execute_sql


def create_card(card: dict):
    """Insert a new card and return its atomically allocated ID.

    The caller supplies a candidate ``id`` for compatibility, but the
    persistent counter is authoritative: allocation and insertion share one
    transaction, so concurrent writers cannot choose the same ID and a failed
    insert rolls the allocation back.
    """

    connection = database.get_connection()

    try:
        with connection:
            card_id = database.allocate_counter(
                connection,
                database.CARD_COUNTER,
                "cards",
            )
            execute_sql(
                connection,
                """
                INSERT INTO cards (
                    id, title, description, status, assignee
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    card_id,
                    card["title"],
                    card["description"],
                    card["status"],
                    card.get("assignee"),
                ),
            )
    finally:
        connection.close()

    return card_id


def save_card(card: dict):
    """Insert or update a card in SQLite."""

    connection = database.get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                """
                INSERT INTO cards (
                    id, title, description, status, assignee
                )
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    status = excluded.status,
                    assignee = excluded.assignee
                """,
                (
                    card["id"],
                    card["title"],
                    card["description"],
                    card["status"],
                    card.get("assignee"),
                ),
            )
    finally:
        connection.close()


def load_cards():
    """Load all saved cards from SQLite."""

    connection = database.get_connection()

    try:
        rows = execute_sql(
            connection,
            "SELECT * FROM cards ORDER BY id"
        ).fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


def list_cards():
    """Load every persisted card as ``ORDER BY id`` rows.

    Card IDs are allocated monotonically from the ``counters`` table, so ID
    order is creation order: this keeps the insertion-order listing the
    endpoint has always returned, while reading the durable rows instead of
    the process cache.
    """

    return load_cards()


def get_card(card_id: int):
    """Load one persisted card by ID, or return ``None`` when absent.

    The column list is explicit so a stored row is validated against exactly
    the ``CardRead`` fields. Both backends answer with a mapping that supports
    ``dict(row)``, and the ``?`` placeholder is translated for PostgreSQL by
    :func:`app.sql.execute`.
    """

    connection = database.get_connection()

    try:
        row = execute_sql(
            connection,
            """
            SELECT id, title, description, status, assignee
            FROM cards
            WHERE id = ?
            """,
            (card_id,),
        ).fetchone()
    finally:
        connection.close()

    return dict(row) if row is not None else None


def create_comment(comment: dict):
    """Insert a new comment and return its atomically allocated ID.

    Allocation and insertion share one transaction, matching
    :func:`create_card` so concurrent writers cannot reuse a comment ID.
    """

    connection = database.get_connection()

    try:
        with connection:
            comment_id = database.allocate_counter(
                connection,
                database.COMMENT_COUNTER,
                "comments",
            )
            execute_sql(
                connection,
                """
                INSERT INTO comments (
                    id, card_id, author, text
                )
                VALUES (?, ?, ?, ?)
                """,
                (
                    comment_id,
                    comment["card_id"],
                    comment["author"],
                    comment["text"],
                ),
            )
    finally:
        connection.close()

    return comment_id


def load_comments():
    """Load all saved comments from SQLite."""

    connection = database.get_connection()

    try:
        rows = execute_sql(
            connection,
            "SELECT * FROM comments ORDER BY id"
        ).fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


def delete_card(card_id: int) -> bool:
    """Delete a card together with its comments in one transaction."""

    connection = database.get_connection()

    try:
        with connection:
            execute_sql(
                connection,
                "DELETE FROM comments WHERE card_id = ?",
                (card_id,),
            )
            cursor = execute_sql(
                connection,
                "DELETE FROM cards WHERE id = ?",
                (card_id,),
            )
    finally:
        connection.close()

    return cursor.rowcount > 0


def get_next_ids():
    """Return the persisted next card and comment IDs."""

    connection = database.get_connection()

    try:
        return (
            database.get_counter(connection, database.CARD_COUNTER),
            database.get_counter(connection, database.COMMENT_COUNTER),
        )
    finally:
        connection.close()
