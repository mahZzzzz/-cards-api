"""Batch D3 follow-up: PostgreSQL create-comment vs delete-card FK race.

The D3 report flagged that ``repository.create_comment`` locks the parent card
(``SELECT ... FOR UPDATE``) but ``repository.delete_card`` deleted the comments
before locking the parent card. On PostgreSQL -- unlike SQLite's whole-database
``BEGIN IMMEDIATE`` write lock -- ``DELETE FROM comments`` does not lock the
parent row, so a concurrent comment insert could commit between the delete's
comment cleanup and its card delete and turn the delete into a foreign-key
violation (HTTP 500 on the DELETE endpoint).

This is the only automated test that forces that exact interleaving on a real
server. It uses two **independent** connections (the writer inside
``create_comment``, the deleter inside ``delete_card``), synchronised by one
timing seam so the ordering is deterministic rather than probabilistic, and
targets only the disposable ``cards_api_test`` database via the shared Batch 2
harness. Ordinary pytest runs skip the whole module.

Opt-in requirements and the safe manual command are documented in
``tests/test_postgres_live.py``; the same environment variables apply here.
"""

from __future__ import annotations

import threading
import time

import pytest

import database
from app.cards import repository

# Reuse the Batch 2 harness (URL/opt-in/driver rules, target validation, the
# backend guard fixture and the card payload helper) rather than re-implement
# it. Importing this module is side-effect free: the heavy fixtures only run
# when a test actually requests them.
import test_postgres_live as live
from test_postgres_live import card_payload, live_prefix, live_postgres

pytestmark = pytest.mark.skipif(
    live.skip_reason(
        live.configured_url(),
        live.opted_in(),
        live.driver_available(),
    )
    is not None,
    reason=(
        live.skip_reason(
            live.configured_url(),
            live.opted_in(),
            live.driver_available(),
        )
        or ""
    ),
)


@pytest.fixture(autouse=True)
def live_race_backend(live_postgres):
    """Force the reused Batch 2 backend guard before every test here.

    ``live_postgres`` validates the URL, re-checks that ``get_connection``
    returns the PostgreSQL adapter, that ``current_database()`` is
    ``cards_api_test`` and that the Alembic baseline tables exist.
    """

    yield


def _sqlstate(error: Exception) -> str | None:
    return (
        getattr(error, "sqlstate", None)
        or getattr(error, "pgcode", None)
        or getattr(getattr(error, "diag", None), "sqlstate", None)
    )


def test_delete_card_locks_parent_before_comments_on_postgres(
    live_prefix,
    monkeypatch,
):
    card_id = database.create_card(card_payload(live_prefix, "race"))

    create_locked = threading.Event()
    proceed = threading.Event()
    original_allocate = database.allocate_counter

    def gated_allocate(connection, name, table):
        # Runs inside create_comment's transaction AFTER the parent FOR UPDATE
        # lock is taken and BEFORE the comment is inserted. Park the writer on
        # the held lock so the delete reaches its blocking statement first.
        create_locked.set()
        assert proceed.wait(10.0), "harness never released the comment writer"
        return original_allocate(connection, name, table)

    monkeypatch.setattr(database, "allocate_counter", gated_allocate)

    create_outcome: dict = {}
    delete_outcome: dict = {}

    def comment_writer():
        try:
            create_outcome["id"] = repository.create_comment(
                {
                    "id": 0,
                    "card_id": card_id,
                    "author": "racer",
                    "text": f"{live_prefix}-note",
                }
            )
        except Exception as error:  # noqa: BLE001 - reported below
            create_outcome["error"] = error

    def card_deleter():
        try:
            delete_outcome["deleted"] = repository.delete_card(card_id)
        except Exception as error:  # noqa: BLE001 - reported below
            delete_outcome["error"] = error
            delete_outcome["sqlstate"] = _sqlstate(error)

    writer = threading.Thread(target=comment_writer)
    deleter = threading.Thread(target=card_deleter)

    try:
        # Force the historical losing order: the comment writer holds the
        # parent lock while the delete is already blocked on it.
        writer.start()
        assert create_locked.wait(10.0), "create_comment never locked the parent"

        deleter.start()
        # Give the delete time to block on the parent card row.
        time.sleep(0.5)

        proceed.set()
        writer.join(20.0)
        deleter.join(20.0)
    finally:
        proceed.set()
        for thread in (writer, deleter):
            if thread.is_alive():
                thread.join(10.0)

    assert not writer.is_alive() and not deleter.is_alive()

    # The comment committed successfully; it held the parent lock throughout.
    assert "error" not in create_outcome, create_outcome.get("error")
    assert isinstance(create_outcome.get("id"), int)

    # Regression guard: the delete must never surface SQLSTATE 23503. Before
    # the fix it raised ForeignKeyViolation here.
    assert "error" not in delete_outcome, (
        f"delete_card raised {delete_outcome.get('error')!r} "
        f"(sqlstate={delete_outcome.get('sqlstate')!r})"
    )
    assert delete_outcome.get("deleted") is True

    # Durable state stays coherent: the card and the raced comment are gone.
    assert repository.get_card(card_id) is None
    assert repository.list_comments(card_id) == []
    assert not any(
        row["card_id"] == card_id for row in repository.load_comments()
    )


def test_comment_on_a_card_deleted_first_is_authoritative_on_postgres(
    live_prefix,
):
    # The opposite order -- a durable delete committed before the writer even
    # starts -- must also stay coherent: create_comment's locked parent check
    # finds no row and reports a miss (HTTP 404) rather than inserting an orphan.
    card_id = database.create_card(card_payload(live_prefix, "gone"))

    assert repository.delete_card(card_id) is True

    assert repository.create_comment(
        {
            "id": 0,
            "card_id": card_id,
            "author": "late",
            "text": f"{live_prefix}-orphan",
        }
    ) is None
    assert repository.list_comments(card_id) == []
