"""Persistence for cards and comments.

Connections and the database path stay owned by :mod:`database`: every
operation calls ``database.get_connection()`` so the ``DB_PATH`` monkeypatch
used by the test suite keeps working. Counters are shared with the rest of
the application and live in the ``counters`` table; allocation is atomic so
concurrent writers never reuse an ID. Card mutation goes through
:func:`update_card`, which reads, validates and writes back in one locked
transaction using an ``UPDATE`` (never :func:`save_card`'s UPSERT) so the
database—not the per-process cache—decides what a write sees and whether the
row still exists. Comment creation (:func:`create_comment`) follows the same
rule: the parent-card existence check and the ``INSERT`` share one locked
transaction, so the durable card row—not a stale cache—decides whether a
comment may be attached and a concurrent delete can never turn the insert into
a foreign-key error. :func:`delete_card` takes the matching lock order (parent
card first, then its comments) so a comment that wins the race is cascade
removed and the delete itself can never fail on the foreign key.
"""

import sqlite3

import database
from app.sql import backend_for, execute as execute_sql


class _ParentCardUnavailable(Exception):
    """Internal control-flow marker for a missing or raced-away parent card.

    Raised inside a :func:`create_comment` transaction so the ``with
    connection`` block rolls the whole thing back (never committing a comment
    or advancing the counter for a card that is gone), then translated to a
    plain ``None`` return by the caller. It never escapes the module.
    """


class AssigneeReferenceViolation(Exception):
    """The ``assignee_id`` foreign key failed inside a card write.

    Raised by :func:`create_card` / :func:`update_card` when a referenced
    user was deleted between the service's existence check and the locked
    write. The transaction rolls back, and the service maps this to the same
    sanitized domain error as a plain unknown id, so the route answers 422
    instead of leaking a raw driver IntegrityError as a 500.
    """


def _check_assignee_fk(error: Exception) -> None:
    """Translate an ``assignee_id`` foreign-key failure, re-raise otherwise."""

    if _is_foreign_key_violation(error):
        raise AssigneeReferenceViolation() from error

    raise


def user_exists(user_id: int) -> bool:
    """Return True when a users row with this ID exists.

    Batch B assignment validation. The read runs on its own connection; the
    authoritative guard against a race is the foreign key itself, which
    :func:`create_card` and :func:`update_card` translate inside their
    transactions.
    """

    connection = database.get_connection()

    try:
        row = execute_sql(
            connection,
            "SELECT 1 FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    finally:
        connection.close()

    return row is not None


def _is_foreign_key_violation(error: Exception) -> bool:
    """Return True for a SQLite or PostgreSQL foreign-key constraint failure.

    :func:`create_comment` treats this exactly like a missing parent card, so
    the route answers the existing HTTP 404 instead of leaking a 500. The
    detection mirrors :func:`database._is_unique_violation`: SQLite reports a
    message, psycopg exposes SQLSTATE ``23503`` on several attributes.
    """

    if isinstance(error, sqlite3.IntegrityError):
        return "foreign key" in str(error).casefold()

    if getattr(error, "sqlstate", None) == "23503":
        return True

    if getattr(error, "pgcode", None) == "23503":
        return True

    return getattr(getattr(error, "diag", None), "sqlstate", None) == "23503"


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
            try:
                execute_sql(
                    connection,
                    """
                    INSERT INTO cards (
                        id, title, description, status, assignee,
                        assignee_id
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        card_id,
                        card["title"],
                        card["description"],
                        card["status"],
                        card.get("assignee"),
                        card.get("assignee_id"),
                    ),
                )
            except Exception as error:
                # Batch B: the referenced user disappeared between the
                # service's existence check and this insert. Roll the whole
                # transaction back (allocation included) and report the same
                # sanitized error the service maps to 422.
                _check_assignee_fk(error)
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
                    id, title, description, status, assignee,
                    assignee_id
                )
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    description = excluded.description,
                    status = excluded.status,
                    assignee = excluded.assignee,
                    assignee_id = excluded.assignee_id
                """,
                (
                    card["id"],
                    card["title"],
                    card["description"],
                    card["status"],
                    card.get("assignee"),
                    card.get("assignee_id"),
                ),
            )
    finally:
        connection.close()


def update_card(card_id: int, transform):
    """Atomically transform the persisted card and write it back with UPDATE.

    ``transform`` receives the current persisted row as a dict and returns the
    next values as a dict, or raises a domain error to abort. The read, the
    transform and the write share one transaction so no other worker can slip
    a delete or a competing transition between them: SQLite opens the section
    with ``BEGIN IMMEDIATE`` (the same helper the counters use) and PostgreSQL
    locks the row with ``SELECT ... FOR UPDATE``. This makes the whole
    read → validate → update sequence authoritative across processes rather
    than relying on the in-process ``state.lock``.

    The write is a plain ``UPDATE ... WHERE id`` and never :func:`save_card`'s
    UPSERT, so a card another worker deleted stays deleted: an update whose
    target row has vanished reports ``None`` instead of re-inserting it.

    Returns the persisted row dict, or ``None`` when the card does not exist
    or disappeared before the transaction could lock it.
    """

    connection = database.get_connection()
    backend = backend_for(connection)

    try:
        with connection:
            if backend == database.SQLITE_BACKEND:
                # Take the write lock before the read so a later UPDATE never
                # races to upgrade a deferred transaction (see database).
                if not connection.in_transaction:
                    execute_sql(connection, "BEGIN IMMEDIATE")

            # FOR UPDATE locks the row only on PostgreSQL; SQLite relies on
            # the immediate transaction lock above, so the clause is omitted.
            select_sql = (
                "SELECT id, title, description, status, assignee, "
                "assignee_id FROM cards WHERE id = ?"
            )

            if backend != database.SQLITE_BACKEND:
                select_sql += " FOR UPDATE"

            row = execute_sql(connection, select_sql, (card_id,)).fetchone()

            if row is None:
                return None

            updated = dict(transform(dict(row)))

            try:
                cursor = execute_sql(
                    connection,
                    """
                    UPDATE cards
                    SET title = ?, description = ?, status = ?,
                        assignee = ?, assignee_id = ?
                    WHERE id = ?
                    """,
                    (
                        updated["title"],
                        updated["description"],
                        updated["status"],
                        updated.get("assignee"),
                        updated.get("assignee_id"),
                        card_id,
                    ),
                )
            except Exception as error:
                # Batch B: the assignee user was deleted after the service
                # checked existence but before this locked UPDATE committed.
                # The FK is the authority: roll the transaction back (the
                # card keeps its previous row exactly) and let the service
                # map the violation to the same sanitized 422.
                _check_assignee_fk(error)
    finally:
        connection.close()

    # The DELETE/UPDATE rowcount, not the cache, is the authority on whether
    # the row survived to be written.
    if cursor.rowcount == 0:
        return None

    return updated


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


def list_cards_by_assignee(assignee_id: int):
    """Load the cards whose ``assignee_id`` equals this user id, ``ORDER BY id``.

    Batch C's My Cards filter. The statement is written with the standard
    ``?`` placeholder and reaches PostgreSQL through
    :func:`app.sql.execute`'s translation, so both backends share one
    code path. The column list is explicit (mirroring :func:`get_card`) so
    each row validates against exactly the ``CardRead`` fields. Unknown ids
    simply match no rows: the filter answers an empty list rather than
    probing user existence, keeping the listing read-only and free of
    enumeration behavior.
    """

    connection = database.get_connection()

    try:
        rows = execute_sql(
            connection,
            """
            SELECT id, title, description, status, assignee, assignee_id
            FROM cards
            WHERE assignee_id = ?
            ORDER BY id
            """,
            (assignee_id,),
        ).fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


def list_cards_for_ai_context():
    """Load the five-column board context for the assistant and PRD paths.

    Deliberately narrower than the API rows: since Batch B, ``cards`` also
    carries ``assignee_id``, but the assistant's tool schema and the PRD
    duplicate check consume the historical ``id``/``title``/``description``/
    ``status``/``assignee`` shape exactly as the dumped ``CardRead`` cache
    used to provide it. Projecting here keeps the AI input contract stable,
    avoids sending internal account identifiers into a model prompt, and
    stops future card columns from leaking into that prompt by accident.
    """

    connection = database.get_connection()

    try:
        rows = execute_sql(
            connection,
            """
            SELECT id, title, description, status, assignee
            FROM cards
            ORDER BY id
            """,
        ).fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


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
            SELECT id, title, description, status, assignee, assignee_id
            FROM cards
            WHERE id = ?
            """,
            (card_id,),
        ).fetchone()
    finally:
        connection.close()

    return dict(row) if row is not None else None


def create_comment(comment: dict):
    """Insert a comment onto a card, guarded by the database, and return its ID.

    The parent-card existence check and the ``INSERT`` run inside a single
    locked transaction, so the durable card row—not this process's cache—is
    the authority on whether a comment may be attached, and a concurrent card
    delete can never slip between the check and the insert to trip the foreign
    key (which used to surface as an HTTP 500). SQLite opens the section with
    ``BEGIN IMMEDIATE`` (the same helper :func:`update_card` and the counters
    use) so a competing writer cannot modify the row mid-transaction;
    PostgreSQL locks the parent card with ``SELECT ... FOR UPDATE``.

    Allocation and insertion share the transaction, matching
    :func:`create_card`, so concurrent writers cannot reuse a comment ID and a
    failed insert rolls the allocation back.

    Returns the atomically allocated comment ID, or ``None`` when the parent
    card does not exist or disappeared before the transaction could lock it.
    The ``None`` result is what the route maps to the existing HTTP 404
    contract; no comment row is written and no counter is advanced in that
    case.
    """

    connection = database.get_connection()
    backend = backend_for(connection)

    try:
        with connection:
            if backend == database.SQLITE_BACKEND:
                # Take the write lock before the read so the later INSERT never
                # races to upgrade a deferred transaction (see database).
                if not connection.in_transaction:
                    execute_sql(connection, "BEGIN IMMEDIATE")

            # Lock the parent card for the whole transaction. On SQLite the
            # immediate lock above already blocks a concurrent DELETE;
            # PostgreSQL additionally needs FOR UPDATE so the delete waits.
            check_sql = "SELECT id FROM cards WHERE id = ?"

            if backend != database.SQLITE_BACKEND:
                check_sql += " FOR UPDATE"

            if execute_sql(
                connection,
                check_sql,
                (comment["card_id"],),
            ).fetchone() is None:
                raise _ParentCardUnavailable

            comment_id = database.allocate_counter(
                connection,
                database.COMMENT_COUNTER,
                "comments",
            )

            try:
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
            except Exception as error:
                # The parent lock makes this unreachable in practice, but a
                # foreign-key failure means the card is not there: treat it as
                # the same authoritative miss rather than rolling back into a
                # 500. Any other integrity error (NOT NULL, ...) re-raises.
                if _is_foreign_key_violation(error):
                    raise _ParentCardUnavailable from error

                raise
    except _ParentCardUnavailable:
        return None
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


def list_comments(card_id: int):
    """Load one card's persisted comments as ``ORDER BY id`` rows.

    Comment IDs are allocated monotonically from the ``counters`` table, so ID
    order is creation order: this keeps the insertion-order listing the
    endpoint has always returned, while reading the durable rows for the card
    instead of the process cache. The column list is explicit so a stored row
    validates against exactly the ``CommentRead`` fields, mirroring
    :func:`get_card`.
    """

    connection = database.get_connection()

    try:
        rows = execute_sql(
            connection,
            """
            SELECT id, card_id, author, text
            FROM comments
            WHERE card_id = ?
            ORDER BY id
            """,
            (card_id,),
        ).fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


def delete_card(card_id: int) -> bool:
    """Delete a card together with its comments in one transaction.

    The parent card row is locked before its comments are removed, so the
    delete serializes on the same lock :func:`create_comment` takes. PostgreSQL
    ``DELETE FROM comments`` does not lock the parent row, so without the
    explicit ``SELECT ... FOR UPDATE`` a concurrent comment insert could land
    between the comment cleanup and the card delete and turn the delete into a
    foreign-key error. SQLite reaches the same guarantee with ``BEGIN
    IMMEDIATE``. Locking the parent first (card, then comments) also matches
    :func:`create_comment`'s lock order, so the two never deadlock.

    The rowcount of the ``cards`` delete still decides the outcome: a card
    another worker already removed reports ``False`` (route 404).
    """

    connection = database.get_connection()
    backend = backend_for(connection)

    try:
        with connection:
            if backend == database.SQLITE_BACKEND:
                # Hold the write lock before the read so a later delete never
                # races to upgrade a deferred transaction (see database).
                if not connection.in_transaction:
                    execute_sql(connection, "BEGIN IMMEDIATE")
            else:
                # PostgreSQL: lock the parent card row first so a concurrent
                # create_comment cannot insert between the comment cleanup and
                # the card delete.
                execute_sql(
                    connection,
                    "SELECT id FROM cards WHERE id = ? FOR UPDATE",
                    (card_id,),
                )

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
