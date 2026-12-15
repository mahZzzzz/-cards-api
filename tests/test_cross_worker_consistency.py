"""Batch D4: cross-worker database consistency on SQLite.

D1–D3 proved the *inbound* direction: a write committed on an independent
connection (a second worker) is followed by this process's reads, updates,
validations and deletes. This module pins what those suites still lacked:

* **Durability outward** -- a create, a transition chain, a cascade delete and
  a route comment written by *this* worker are re-read through a freshly
  opened independent connection, proving every path actually commits (not just
  publishes to the per-process cache) so other workers observe it.
* **Cross-connection concurrency at the repository layer** -- the service
  serialises its sections under ``state.lock``, so a threaded service race
  never exercises the database transaction machinery. A second worker *process*
  has no shared RLock: the races here call ``app.cards.repository`` directly
  (each call opens its own connection) so SQLite's ``BEGIN IMMEDIATE`` write
  lock -- not Python -- decides the interleaving.
* **Deterministic forced overlap** -- two tests park a writer *inside* its open
  transaction on an event and start the competing worker only while the lock is
  held, so the serialization order is proven by event ordering rather than
  timing luck (no sleeps). These are seams like the D3 follow-up's PostgreSQL
  race test, extended to update-vs-delete and to the SQLite backend.
* **HTTP 422 rollback across workers** -- a rejected null-field PATCH after an
  independent connection rewrote the row must leave the other worker's
  committed values intact, not a stale-cache write-back.

Deliberately not repeated here (existing coverage):

* ``test_db_backed_card_reads.py`` / ``test_db_backed_card_writes.py`` /
  ``test_db_backed_comments.py``: independent-connection writes followed by
  service/HTTP reads, stale-cache transitions, sequential delete-then-update
  no-resurrection, comment-on-gone-parent 404s, source guards, PG fakes.
* ``test_concurrency_safety.py``: ID-allocation bursts, quotas, counters.
* ``test_event_loop_nonblocking.py``: service-level threaded races that the
  shared ``state.lock`` serialises (cache-vs-database agreement).
* ``test_cards.py``: the single-process 422 null-field contract.

SQLite-only: every connection comes from ``database.get_connection()`` against
the isolated temporary database from ``conftest.py``; the real ``cards.db`` is
never touched.
"""

import threading

import pytest

import database
from app import state
from app.cards import repository, service
from app.models import CardCreate, CardStatus, CardUpdate
from conftest import TEST_ADMIN_USERNAME

# Reuse the D1/D2 independent-connection write helper instead of duplicating it.
from test_db_backed_card_writes import commit_like_other_worker

# Bounded waits only: a parked section is released by the test itself, so no
# test depends on wall-clock scheduling except through these generous ceilings.
HOLD = 10.0
JOIN = 20.0


def read_like_other_worker(sql: str, params: tuple | None = None) -> list[dict]:
    """Run one read on a freshly opened connection, bypassing every cache.

    This simulates a second worker process observing this worker's committed
    state: no shared cache, no shared transaction, a brand-new connection.
    """

    connection = database.get_connection()

    try:
        cursor = (
            connection.execute(sql)
            if params is None
            else connection.execute(sql, params)
        )
        rows = cursor.fetchall()
    finally:
        connection.close()

    return [dict(row) for row in rows]


def create_card(title: str = "D4 card", **overrides) -> int:
    return service.create_card(CardCreate(title=title, **overrides)).id


def comment_payload(card_id: int, text: str = "note", candidate_id: int = 1):
    return {
        "id": candidate_id,
        "card_id": card_id,
        "author": "worker",
        "text": text,
    }


def transition(card_id: int, target: CardStatus):
    """One locked read-validate-update, bypassing ``state.lock``.

    This is exactly what another worker process runs: the repository opens its
    own connection and the service's persisted-row validation runs as the
    in-transaction transform, so SQLite's write lock alone serialises racing
    workers.
    """

    changes = CardUpdate(status=target).model_dump(exclude_unset=True)

    return repository.update_card(
        card_id, lambda row: service._validated_update(row, changes)
    )


# ---------------------------------------------------------------------------
# Durability outward: this worker's writes are visible on an independent
# connection (the state a second worker would load).
# ---------------------------------------------------------------------------


def test_card_created_through_the_service_is_visible_on_an_independent_connection():
    before_card, _ = database.get_next_ids()

    card_id = service.create_card(
        CardCreate(
            title="Visible elsewhere",
            description="Committed, not just cached",
            assignee="Robin",
        )
    ).id

    # A raw SELECT on a fresh connection must see the full committed row: the
    # route commits, it does not merely publish to the cache.
    assert read_like_other_worker(
        "SELECT id, title, description, status, assignee FROM cards WHERE id = ?",
        (card_id,),
    ) == [
        {
            "id": card_id,
            "title": "Visible elsewhere",
            "description": "Committed, not just cached",
            "status": "spec",
            "assignee": "Robin",
        }
    ]

    # The counter advance is durable too (get_next_ids opens its own
    # connection) and exactly one row landed.
    assert database.get_next_ids()[0] == before_card + 1
    assert len(read_like_other_worker("SELECT id FROM cards")) == 1


def test_status_transitions_committed_through_the_service_are_durable():
    card_id = create_card("Chain card")

    # Walk the whole legal chain; an independent connection observes each step.
    for status in ("ready", "in_progress", "review", "done"):
        service.update_card(card_id, CardUpdate(status=status))
        assert read_like_other_worker(
            "SELECT status FROM cards WHERE id = ?", (card_id,)
        ) == [{"status": status}]

    # A rejected transition -- an illegal status change bundled with an
    # otherwise valid field change -- raises inside the transaction, which
    # rolls back: the independent connection shows the row untouched, so the
    # rejected title edit never reached the file either.
    with pytest.raises(service.IllegalTransition):
        service.update_card(
            card_id, CardUpdate(title="Must not persist", status="ready")
        )

    assert read_like_other_worker(
        "SELECT id, title, description, status, assignee FROM cards WHERE id = ?",
        (card_id,),
    ) == [
        {
            "id": card_id,
            "title": "Chain card",
            "description": "",
            "status": "done",
            "assignee": None,
        }
    ]


def test_api_delete_cascades_comments_on_an_independent_connection(admin_client):
    card_id = admin_client.post(
        "/cards", json={"title": "Cascaded"}
    ).json()["id"]

    # One comment through the route, one committed by a second worker.
    http_comment = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "via route"}
    ).json()["id"]
    worker_comment = repository.create_comment(
        comment_payload(card_id, text="via other worker")
    )

    assert read_like_other_worker(
        "SELECT id FROM comments WHERE card_id = ? ORDER BY id", (card_id,)
    ) == [{"id": http_comment}, {"id": worker_comment}]

    assert admin_client.delete(f"/cards/{card_id}").status_code == 204

    # Both rows are gone for every other worker: the route delete commits and
    # the cascade reaches the durable table, not just the cache.
    assert read_like_other_worker(
        "SELECT id FROM cards WHERE id = ?", (card_id,)
    ) == []
    assert read_like_other_worker(
        "SELECT id FROM comments WHERE card_id = ?", (card_id,)
    ) == []


def test_comment_created_through_the_route_is_durable_on_an_independent_connection(
    admin_client,
):
    card_id = create_card("Durable host")

    comment_id = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "committed note"}
    ).json()["id"]

    # Author comes from the session, and the row is committed for other
    # workers to list.
    assert read_like_other_worker(
        "SELECT id, card_id, author, text FROM comments WHERE id = ?",
        (comment_id,),
    ) == [
        {
            "id": comment_id,
            "card_id": card_id,
            "author": TEST_ADMIN_USERNAME,
            "text": "committed note",
        }
    ]


# ---------------------------------------------------------------------------
# HTTP 422 under a stale cache: the rejected write must clobber nothing
# ---------------------------------------------------------------------------


def test_http_422_rejected_update_cannot_clobber_another_workers_row(admin_client):
    card_id = admin_client.post("/cards", json={"title": "Original"}).json()["id"]

    # A second worker rewrites the row; this process cache is still stale.
    commit_like_other_worker(
        "UPDATE cards SET title = ?, description = ?, status = ? WHERE id = ?",
        ("Worker title", "Worker description", "in_progress", card_id),
    )
    assert state.cards[card_id].title == "Original"

    rejected = admin_client.patch(f"/cards/{card_id}", json={"title": None})

    assert rejected.status_code == 422
    assert rejected.json() == {"detail": "Title cannot be null"}

    # The rejected request wrote nothing: the other worker's durable row and
    # this process's stale mirror both stand untouched. A rollback-free or
    # cache-merge implementation would have written "Original" back.
    assert read_like_other_worker(
        "SELECT title, description, status FROM cards WHERE id = ?", (card_id,)
    ) == [
        {
            "title": "Worker title",
            "description": "Worker description",
            "status": "in_progress",
        }
    ]
    assert state.cards[card_id].title == "Original"


# ---------------------------------------------------------------------------
# Concurrent transitions through the database lock, not the process RLock
# ---------------------------------------------------------------------------


def test_concurrent_status_transitions_from_independent_workers_stay_consistent():
    card_id = create_card("Transition race")

    # Two workers race to land spec -> ready, two race for ready ->
    # in_progress. None of them knows the persisted status in advance.
    barrier = threading.Barrier(4)
    outcomes = {}
    errors = {}

    def worker(index: int, target: CardStatus):
        try:
            barrier.wait(5.0)
            persisted = transition(card_id, target)
            outcomes[index] = "accepted" if persisted is not None else "miss"
        except service.IllegalTransition:
            outcomes[index] = "rejected"
        except Exception as error:  # noqa: BLE001 - reported below
            errors[index] = error

    threads = [
        threading.Thread(target=worker, args=(0, CardStatus.READY)),
        threading.Thread(target=worker, args=(1, CardStatus.READY)),
        threading.Thread(target=worker, args=(2, CardStatus.IN_PROGRESS)),
        threading.Thread(target=worker, args=(3, CardStatus.IN_PROGRESS)),
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN)
        assert not thread.is_alive()

    assert errors == {}
    assert set(outcomes) == {0, 1, 2, 3}

    # The card exists for the whole burst, so a serialized worker either
    # validates against the persisted row or gets an authoritative rejection
    # -- never a miss, never an unexpected error.
    assert "miss" not in outcomes.values()

    ready_wins = outcomes[0] == "accepted" or outcomes[1] == "accepted"
    in_progress_wins = outcomes[2] == "accepted" or outcomes[3] == "accepted"

    # Every serialization obeys the linear chain spec -> ready -> in_progress:
    # in_progress can only be the outcome if a ready write committed first,
    # and a late ready writer can never overwrite a committed in_progress
    # back (stale-cache validation would have allowed exactly that lost
    # update).
    final = read_like_other_worker(
        "SELECT status FROM cards WHERE id = ?", (card_id,)
    )

    assert ready_wins, "the first writer cannot be rejected against a spec row"

    if in_progress_wins:
        assert final == [{"status": "in_progress"}]
    else:
        assert final == [{"status": "ready"}]

    # Exactly one durable row -- no duplicate created by the losing writers.
    assert len(read_like_other_worker("SELECT id FROM cards")) == 1


def test_concurrent_field_and_status_updates_never_lose_a_write():
    card_id = create_card("Merge race", description="Keep me")

    barrier = threading.Barrier(2)
    results = {}
    errors = {}

    def title_worker():
        try:
            barrier.wait(5.0)
            changes = CardUpdate(title="Renamed by A").model_dump(exclude_unset=True)
            results["title"] = repository.update_card(
                card_id, lambda row: service._validated_update(row, changes)
            )
        except Exception as error:  # noqa: BLE001 - reported below
            errors["title"] = error

    def status_worker():
        try:
            barrier.wait(5.0)
            changes = CardUpdate(status="ready").model_dump(exclude_unset=True)
            results["status"] = repository.update_card(
                card_id, lambda row: service._validated_update(row, changes)
            )
        except Exception as error:  # noqa: BLE001 - reported below
            errors["status"] = error

    threads = [
        threading.Thread(target=title_worker),
        threading.Thread(target=status_worker),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN)
        assert not thread.is_alive()

    assert errors == {}
    assert results["title"] is not None
    assert results["status"] is not None

    # Both updates read and merge the persisted row inside their own locked
    # transaction, so whichever committed second preserved the first one's
    # change instead of writing a stale mirror back. Whichever serialization
    # SQLite chose, the durable result must be the merge of both.
    assert read_like_other_worker(
        "SELECT title, description, status FROM cards WHERE id = ?", (card_id,)
    ) == [
        {
            "title": "Renamed by A",
            "description": "Keep me",
            "status": "ready",
        }
    ]


def test_update_holding_the_transaction_serializes_a_concurrent_delete():
    """Forced overlap: the delete starts while the update's lock is held.

    The update parks *inside* its open transaction (after the locked SELECT,
    before the UPDATE). The deleter starts only once the park proves the lock
    is held, so SQLite must queue the delete behind the update commit: the
    update fully lands, the delete fully lands after it, and the row stays
    deleted -- an update replayed over the delete (a resurrection) is
    impossible under this serialization. Event ordering, not timing, pins the
    interleaving.
    """

    card_id = create_card("Seam race")

    locked = threading.Event()
    release = threading.Event()
    deleter_started = threading.Event()
    outcomes = {}
    errors = []

    def parking_transform(row):
        locked.set()
        assert release.wait(HOLD), "the parked update was never released"
        return {**row, "title": "Updated under lock"}

    def updater():
        try:
            outcomes["update"] = repository.update_card(
                card_id, parking_transform
            )
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(("update", error))
        finally:
            release.set()  # never leave the deleter waiting

    def deleter():
        deleter_started.set()
        try:
            outcomes["delete"] = repository.delete_card(card_id)
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(("delete", error))

    update_thread = threading.Thread(target=updater)
    delete_thread = threading.Thread(target=deleter)

    update_thread.start()
    assert locked.wait(HOLD), "the update never reached its locked section"

    delete_thread.start()
    assert deleter_started.wait(HOLD)
    # The delete was submitted while the update still held the write lock;
    # releasing lets it proceed strictly afterwards.
    release.set()

    for thread in (update_thread, delete_thread):
        thread.join(JOIN)
        assert not thread.is_alive()

    assert errors == []
    assert outcomes["update"]["title"] == "Updated under lock"
    assert outcomes["delete"] is True

    # The durable state visible to any other worker: the update landed, then
    # the delete landed, and the row is gone -- never resurrected.
    assert read_like_other_worker(
        "SELECT id FROM cards WHERE id = ?", (card_id,)
    ) == []
    assert repository.get_card(card_id) is None


# ---------------------------------------------------------------------------
# Comments across independent connections
# ---------------------------------------------------------------------------


def test_concurrent_comment_creation_from_independent_connections_is_fully_visible():
    card_id = create_card("Comment burst host")
    commenters = 6

    barrier = threading.Barrier(commenters)
    created = {}
    errors = []

    def commenter(index: int):
        try:
            barrier.wait(5.0)
            created[index] = repository.create_comment(
                comment_payload(card_id, text=f"burst {index}", candidate_id=index)
            )
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [
        threading.Thread(target=commenter, args=(index,))
        for index in range(commenters)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(JOIN)
        assert not thread.is_alive()

    assert errors == []
    assert len(created) == commenters

    # Every connection won a distinct, durably allocated ID...
    ids = [created[index] for index in range(commenters)]
    assert all(isinstance(comment_id, int) for comment_id in ids)
    assert len(set(ids)) == commenters
    assert database.get_next_ids()[1] > max(ids)

    # ...and an independent connection lists every one of them, in creation
    # (ID) order, with the text each worker wrote. The D3 race test always
    # ended in a delete; this pins the surviving-card outcome.
    rows = repository.list_comments(card_id)
    assert sorted(row["id"] for row in rows) == sorted(ids)
    assert [row["id"] for row in rows] == sorted(ids)
    assert {row["text"] for row in rows} == {
        f"burst {index}" for index in range(commenters)
    }


def test_comment_listed_over_http_matches_the_independent_connection(admin_client):
    card_id = create_card("Listing parity host")

    external_ids = [
        repository.create_comment(
            comment_payload(card_id, text=f"external {index}", candidate_id=index)
        )
        for index in range(3)
    ]
    route_id = admin_client.post(
        f"/cards/{card_id}/comments", json={"text": "via route"}
    ).json()["id"]

    # Mixed provenance (three second-worker comments plus one route comment)
    # lists exactly once per row, in creation order, over HTTP and over a
    # fresh database connection alike.
    listed = admin_client.get(f"/cards/{card_id}/comments").json()

    assert [comment["id"] for comment in listed] == sorted([*external_ids, route_id])
    assert [row["id"] for row in repository.list_comments(card_id)] == [
        comment["id"] for comment in listed
    ]


def test_comment_committed_mid_delete_cascades_cleanly_on_sqlite(monkeypatch):
    """SQLite counterpart of the D3 live seam test, deterministic by events.

    The comment writer parks inside its locked transaction (between the parent
    check and the INSERT -- the exact seam the D3 PostgreSQL race test used
    via ``allocate_counter``). The deleter starts while that transaction holds
    the write lock, so the comment is *forced* to commit between the delete's
    start and its card removal. The delete must still succeed (cascade), never
    surface a foreign-key error, and no orphan comment may remain visible on
    an independent connection.
    """

    card_id = create_card("Seam comment host")
    doomed_comment = repository.create_comment(comment_payload(card_id, "already in"))
    assert doomed_comment is not None

    locked = threading.Event()
    release = threading.Event()
    deleter_started = threading.Event()
    outcomes = {}
    errors = []

    original_allocate = database.allocate_counter

    def gated_allocate(connection, name, table):
        if name == database.COMMENT_COUNTER and not locked.is_set():
            locked.set()
            assert release.wait(HOLD), "the parked comment writer was never released"
        return original_allocate(connection, name, table)

    def commenter():
        try:
            outcomes["comment"] = repository.create_comment(
                comment_payload(card_id, text="raced", candidate_id=99)
            )
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(("comment", error))
        finally:
            release.set()

    def deleter():
        deleter_started.set()
        try:
            outcomes["delete"] = repository.delete_card(card_id)
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(("delete", error))

    monkeypatch.setattr(database, "allocate_counter", gated_allocate)

    comment_thread = threading.Thread(target=commenter)
    delete_thread = threading.Thread(target=deleter)

    comment_thread.start()
    assert locked.wait(HOLD), "create_comment never reached its locked insert"

    delete_thread.start()
    assert deleter_started.wait(HOLD)
    release.set()

    for thread in (comment_thread, delete_thread):
        thread.join(JOIN)
        assert not thread.is_alive()

    assert errors == []
    assert isinstance(outcomes["comment"], int), (
        "the comment held the lock first, so it must have committed"
    )
    assert outcomes["delete"] is True

    # Durable, cross-connection end state: card gone, both comments cascaded,
    # nothing referencing the card anywhere.
    assert read_like_other_worker(
        "SELECT id FROM cards WHERE id = ?", (card_id,)
    ) == []
    assert read_like_other_worker(
        "SELECT id FROM comments WHERE card_id = ?", (card_id,)
    ) == []
    assert not any(row["card_id"] == card_id for row in repository.load_comments())
