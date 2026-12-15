"""Batch D3: comment creation and listing are database-authoritative.

``app/state.py`` is a per-process cache, so in a multi-worker deployment its
mirrors are routinely stale: another worker may have created a card this
process never cached, or deleted a card this process still holds. D1 made card
*reads* follow the durable rows and D2 made card *writes* do the same. D3 brings
the comment routes along: the parent-card existence check and the comment
``INSERT`` now share one locked transaction in the repository, so a gone parent
is an authoritative miss (HTTP 404) instead of a stale-cache false 404 or a
foreign-key 500, and comment listing reads persisted rows instead of the cache.

Each test simulates a second worker by committing on an **independent
connection** (or calling the repository directly), leaving this process cache
deliberately out of date. The PostgreSQL branch is exercised offline through the
DB-API adapter with a scripted fake connection because the automated suite runs
on SQLite. Scope is comments only; card CRUD and the D1/D2 invariants already
have dedicated coverage and are not repeated:

* ``test_db_backed_card_reads.py`` / ``test_db_backed_card_writes.py``: the
  authoritative card read/update/delete paths D3 builds on.
* ``test_comments_assignment.py``: authorship, spoofing, validation 422s and the
  non-existent-card 404 on the public contract.
* ``test_cards_repository.py`` / ``test_concurrency_safety.py``: cascade delete,
  comment ID ordering and concurrent comment-ID allocation.
* ``test_event_loop_nonblocking.py``: single-process thread contention and the
  create-vs-delete no-resurrection invariant through HTTP.
"""

import inspect
import sqlite3
import threading

import pytest

import database
from app import state
from app.cards import repository, service
from app.models import CardCreate
from app.postgres_adapter import PostgresConnection

# Reuse the D2 independent-connection helper (a durable write from a second
# worker that bypasses service and cache) instead of re-implementing it.
from test_db_backed_card_writes import commit_like_other_worker


def create_card(title="D3 card") -> int:
    return service.create_card(CardCreate(title=title)).id


def comment_payload(card_id, text="note", author="commenter", candidate_id=1):
    return {
        "id": candidate_id,
        "card_id": card_id,
        "author": author,
        "text": text,
    }


# ---------------------------------------------------------------------------
# Stale cache: a card that only exists in the database
# ---------------------------------------------------------------------------


def test_create_comment_persists_for_a_card_the_cache_never_saw():
    # A card committed by another worker that never entered this process cache.
    card_id = repository.create_card(
        {
            "id": state.next_card_id,
            "title": "Created elsewhere",
            "description": "Never cached here",
            "status": "spec",
            "assignee": None,
        }
    )
    assert card_id not in state.cards

    # The old cache-membership check would have raised a spurious 404; the
    # database-authoritative transaction attaches the comment instead.
    comment_id = repository.create_comment(comment_payload(card_id))

    assert comment_id is not None
    assert [row["id"] for row in repository.list_comments(card_id)] == [comment_id]


def test_endpoint_creates_comment_for_a_card_the_cache_never_saw(admin_client):
    card_id = repository.create_card(
        {
            "id": state.next_card_id,
            "title": "Uncached host",
            "description": "",
            "status": "spec",
            "assignee": None,
        }
    )
    assert card_id not in state.cards

    response = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "still allowed"}
    )

    assert response.status_code == 201
    assert response.json()["card_id"] == card_id
    assert response.json()["text"] == "still allowed"


# ---------------------------------------------------------------------------
# Stale cache: a card that only exists in the cache (deleted in the database)
# ---------------------------------------------------------------------------


def test_create_comment_returns_none_when_only_the_cache_holds_the_card():
    card_id = create_card("Deleted elsewhere")
    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card_id,))

    # The stale mirror still holds the card; the durable row is gone.
    assert card_id in state.cards

    # A missing parent is an authoritative None, never an IntegrityError that
    # the route would turn into a 500.
    assert repository.create_comment(comment_payload(card_id)) is None
    assert repository.list_comments(card_id) == []


def test_create_comment_missing_parent_returns_none_on_sqlite():
    # No such card in the database at all.
    assert repository.create_comment(comment_payload(999_999)) is None
    # The miss must not consume a comment ID.
    assert database.get_next_ids()[1] == 1


def test_endpoint_returns_404_not_500_for_a_stale_cached_card(admin_client):
    card_id = admin_client.post("/cards", json={"title": "Doomed"}).json()["id"]

    # Another worker deletes it; this process still caches the card, which is
    # exactly the state that used to let the INSERT through to a foreign key.
    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card_id,))
    assert card_id in state.cards

    response = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "late note"}
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "Card not found"}
    # Nothing was persisted and nothing leaked into the cache mirror.
    assert not any(row["card_id"] == card_id for row in repository.load_comments())
    assert not any(c.card_id == card_id for c in state.comments.values())


def test_listing_returns_404_for_a_stale_cached_card(admin_client):
    card_id = admin_client.post("/cards", json={"title": "Doomed listing"}).json()["id"]
    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card_id,))
    assert card_id in state.cards

    listing = admin_client.get(f"/cards/{card_id}/comments")

    assert listing.status_code == 404
    assert listing.json() == {"detail": "Card not found"}


# ---------------------------------------------------------------------------
# Listing reads the durable rows, not the cache
# ---------------------------------------------------------------------------


def test_endpoint_lists_comments_committed_by_another_worker(admin_client):
    card_id = admin_client.post("/cards", json={"title": "Host"}).json()["id"]

    # A comment from a second connection: durable, invisible to this cache.
    external_id = repository.create_comment(
        comment_payload(card_id, text="Committed elsewhere", author="other-worker")
    )
    assert external_id not in state.comments

    listing = admin_client.get(f"/cards/{card_id}/comments")

    assert listing.status_code == 200
    body = listing.json()
    assert [comment["id"] for comment in body] == [external_id]
    assert body[0]["author"] == "other-worker"
    assert body[0]["card_id"] == card_id
    assert body[0]["text"] == "Committed elsewhere"


def test_endpoint_list_comments_orders_by_creation_id(admin_client):
    card_id = admin_client.post("/cards", json={"title": "Order"}).json()["id"]
    first = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "one"}
    ).json()["id"]
    second = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "two"}
    ).json()["id"]

    listing = admin_client.get(f"/cards/{card_id}/comments").json()

    assert [comment["id"] for comment in listing] == [first, second]
    assert [comment["text"] for comment in listing] == ["one", "two"]


def test_listing_ignores_other_cards_comments(admin_client):
    kept = admin_client.post("/cards", json={"title": "kept"}).json()["id"]
    other = admin_client.post("/cards", json={"title": "other"}).json()["id"]
    admin_client.post(f"/cards/{kept}/comments", json={"text": "mine"})
    admin_client.post(f"/cards/{other}/comments", json={"text": "theirs"})

    listing = admin_client.get(f"/cards/{kept}/comments").json()

    assert [comment["text"] for comment in listing] == ["mine"]


def test_empty_listing_for_a_card_with_no_comments(admin_client):
    card_id = admin_client.post("/cards", json={"title": "silent"}).json()["id"]

    response = admin_client.get(f"/cards/{card_id}/comments")

    assert response.status_code == 200
    assert response.json() == []


# ---------------------------------------------------------------------------
# Compatibility: the write-through cache publish is preserved
# ---------------------------------------------------------------------------


def test_create_comment_still_publishes_to_the_cache(admin_client):
    card_id = admin_client.post("/cards", json={"title": "Mirror"}).json()["id"]

    comment_id = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "cached"}
    ).json()["id"]

    assert comment_id in state.comments
    assert state.comments[comment_id].text == "cached"
    assert state.next_comment_id == comment_id + 1


# ---------------------------------------------------------------------------
# The transactional create-vs-delete race across independent connections
# ---------------------------------------------------------------------------


def test_create_comment_and_delete_race_is_authoritative_across_connections():
    # Every repository call opens its own connection, so this is exactly two
    # independent workers: no shared process lock protects the sequence.
    card_id = repository.create_card(
        {
            "id": state.next_card_id,
            "title": "Race host",
            "description": "",
            "status": "spec",
            "assignee": None,
        }
    )

    commenters = 4
    barrier = threading.Barrier(commenters + 1)
    created = []
    misses = []
    errors = []

    def commenter(index):
        try:
            barrier.wait(5.0)
            result = repository.create_comment(
                comment_payload(card_id, text=f"note {index}", author=f"w{index}")
            )
            (created if result is not None else misses).append(result)
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(error)

    def deleter():
        try:
            barrier.wait(5.0)
            repository.delete_card(card_id)
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [
        threading.Thread(target=commenter, args=(index,))
        for index in range(commenters)
    ]
    threads.append(threading.Thread(target=deleter))

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20.0)
        assert not thread.is_alive()

    # The core D3 invariant: a comment never lands on a deleted card, so no
    # foreign-key error escapes. Every create is a durable ID or an
    # authoritative miss, never an unexpected exception.
    assert errors == []
    assert len(created) + len(misses) == commenters

    # The delete always ran, and no comment referencing the card survives: a
    # create that won committed before the delete and was cascade-removed; a
    # create that lost the parent check returned None.
    assert repository.get_card(card_id) is None
    assert card_id not in {row["id"] for row in repository.load_cards()}
    assert not any(row["card_id"] == card_id for row in repository.load_comments())


# ---------------------------------------------------------------------------
# Source guards for the concurrency contract
# ---------------------------------------------------------------------------


def test_repository_create_comment_is_concurrency_guarded_for_both_backends():
    source = inspect.getsource(repository.create_comment)

    # The atomic section takes the write lock (SQLite) / row lock (PostgreSQL)
    # before the existence check and INSERT, and never relies on the old UPSERT.
    assert "BEGIN IMMEDIATE" in source
    assert "FOR UPDATE" in source
    assert "SELECT id FROM cards WHERE id = ?" in source
    assert "INSERT INTO comments" in source
    assert "ON CONFLICT" not in source
    assert "save_card(" not in source


def test_repository_delete_card_locks_the_parent_before_its_comments():
    # The follow-up fix: delete_card must take the same parent-card lock as
    # create_comment, in the same order (card then comments), so a raced comment
    # cannot survive to make the card delete fail on the foreign key. The lock
    # guard must sit before the comment cleanup in the source. Match the full
    # statements (with their WHERE clauses) so the docstring prose -- which
    # also names these tables -- does not create a false ordering.
    source = inspect.getsource(repository.delete_card)

    assert "FOR UPDATE" in source
    assert "BEGIN IMMEDIATE" in source

    lock_index = source.index("SELECT id FROM cards WHERE id = ? FOR UPDATE")
    comment_delete_index = source.index("DELETE FROM comments WHERE card_id = ?")
    card_delete_index = source.index("DELETE FROM cards WHERE id = ?")
    assert lock_index < comment_delete_index < card_delete_index
    # Still a plain rowcount-authoritative delete, never an UPSERT/insert.
    assert "ON CONFLICT" not in source
    assert "INSERT INTO cards" not in source


def test_foreign_key_violation_detection_matches_both_backends():
    assert repository._is_foreign_key_violation(
        sqlite3.IntegrityError("FOREIGN KEY constraint failed")
    )

    class SqlstateError(Exception):
        sqlstate = "23503"

    class PgCodeError(Exception):
        pgcode = "23503"

    class Diag:
        sqlstate = "23503"

    class DiagError(Exception):
        diag = Diag()

    assert repository._is_foreign_key_violation(SqlstateError())
    assert repository._is_foreign_key_violation(PgCodeError())
    assert repository._is_foreign_key_violation(DiagError())

    # A UNIQUE violation or an unrelated error is not a missing parent.
    assert not repository._is_foreign_key_violation(
        sqlite3.IntegrityError("UNIQUE constraint failed: comments.id")
    )
    assert not repository._is_foreign_key_violation(ValueError("boom"))


# ---------------------------------------------------------------------------
# The PostgreSQL branch, exercised offline through the adapter + a fake
# ---------------------------------------------------------------------------


class FakeCursor:
    def __init__(self, rows=(), rowcount=-1):
        self._rows = list(rows)
        self.rowcount = rowcount
        self.description = None

    def fetchone(self):
        return self._rows.pop(0) if self._rows else None

    def fetchall(self):
        rows, self._rows = self._rows, []
        return rows

    def close(self):
        pass


class FakeForeignKeyError(Exception):
    sqlstate = "23503"


class CommentFakeConnection:
    """Script a psycopg connection so the PostgreSQL comment path is visible."""

    def __init__(self, *, parent_exists=True, counter_value=5, fail_on=None):
        self.parent_exists = parent_exists
        self.counter_value = counter_value
        self.fail_on = fail_on
        self.calls = []
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def execute(self, sql, *args):
        self.calls.append((sql, args))

        if "SELECT id FROM cards" in sql:
            if self.fail_on == "check":
                raise RuntimeError("simulated failure at the parent check")
            return FakeCursor([(1,)] if self.parent_exists else [])

        if "SELECT COALESCE(MAX(id), 0)" in sql:
            return FakeCursor([(0,)])

        if "UPDATE counters" in sql and "RETURNING value" in sql:
            return FakeCursor([(self.counter_value,)])

        if "INSERT INTO comments" in sql:
            if self.fail_on == "fk":
                raise FakeForeignKeyError()
            if self.fail_on == "other":
                raise RuntimeError("simulated non-FK failure")
            return FakeCursor([])

        return FakeCursor([])

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def fake_postgres_connection(monkeypatch, **kwargs):
    fake = CommentFakeConnection(**kwargs)
    adapter = PostgresConnection(fake)
    monkeypatch.setattr(database, "get_connection", lambda: adapter)
    return fake


def test_postgresql_create_comment_locks_the_parent_before_inserting(monkeypatch):
    fake = fake_postgres_connection(monkeypatch, parent_exists=True, counter_value=5)

    comment_id = repository.create_comment(comment_payload(1))

    assert comment_id == 4  # counter_value - 1
    statements = [sql for sql, _ in fake.calls]
    check = next(i for i, sql in enumerate(statements) if "SELECT id FROM cards" in sql)
    insert = next(i for i, sql in enumerate(statements) if "INSERT INTO comments" in sql)
    assert check < insert
    assert "FOR UPDATE" in statements[check]
    # PostgreSQL relies on the row lock, never SQLite's BEGIN IMMEDIATE or
    # pragma, and never re-reads the cache.
    assert not any("BEGIN IMMEDIATE" in sql for sql in statements)
    assert not any("PRAGMA" in sql.upper() for sql in statements)
    assert fake.commits == 1
    assert fake.rollbacks == 0
    assert fake.closed is True


def test_postgresql_missing_parent_rolls_back_without_inserting(monkeypatch):
    fake = fake_postgres_connection(monkeypatch, parent_exists=False)

    assert repository.create_comment(comment_payload(42)) is None

    statements = [sql for sql, _ in fake.calls]
    assert not any("INSERT INTO comments" in sql for sql in statements)
    assert not any("UPDATE counters" in sql for sql in statements)
    assert fake.commits == 0
    assert fake.rollbacks == 1
    assert fake.closed is True


def test_postgresql_foreign_key_violation_maps_to_a_miss(monkeypatch):
    fake = fake_postgres_connection(monkeypatch, parent_exists=True, fail_on="fk")

    # A FK failure is treated like a gone parent: None, rolled back, no 500.
    assert repository.create_comment(comment_payload(1)) is None

    assert fake.commits == 0
    assert fake.rollbacks == 1
    assert fake.closed is True


def test_postgresql_non_foreign_key_error_is_not_swallowed(monkeypatch):
    fake = fake_postgres_connection(monkeypatch, fail_on="check")

    # An unrelated database failure must still propagate (so it is a 500, not a
    # misleading 404).
    with pytest.raises(RuntimeError, match="simulated failure at the parent check"):
        repository.create_comment(comment_payload(1))

    assert fake.rollbacks == 1
    assert fake.closed is True
