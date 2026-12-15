"""Batch D2: card updates and deletes are database-authoritative.

``app/state.py`` is a per-process cache, so in a multi-worker deployment its
mirror is routinely stale or missing: another worker may have created, changed
or deleted a card that this worker's ``state.cards`` never saw or still holds
from before. D1 made *reads* follow the durable rows; D2 makes *writes* do the
same. A PATCH validates and writes through an atomic ``UPDATE`` (never
``save_card``'s UPSERT), so a deleted card cannot be resurrected and a status
transition is checked against the persisted status, not a stale cached one. A
DELETE reports its result from the real ``DELETE`` rowcount. Each test simulates
a second worker by committing on an **independent connection**, leaving this
process cache deliberately out of date.

Scope is card update/delete only. Comments (D3) and the pure read path are not
repeated here. Existing suites already pin what must not change, so nothing
duplicates them:

* ``test_cards_service.py`` / ``test_cards.py`` / ``test_blank_text_validation.py``:
  validation, null-field, workflow transitions and the unchanged HTTP contract.
* ``test_cards_repository.py``: ``save_card`` UPSERT and cascade-delete
  semantics, which D2 keeps but no longer routes card updates through.
* ``test_event_loop_nonblocking.py``: single-process thread contention and the
  concurrent update-vs-delete no-resurrection invariant.
"""

import inspect
import threading

import pytest

import database
from app import state
from app.cards import repository, service
from app.models import CardCreate, CardStatus, CardUpdate
from app.sql import execute as execute_sql


def commit_like_other_worker(sql: str, params: tuple) -> None:
    """Run one write on a separate connection, bypassing service and cache.

    Every repository operation opens its own connection, so this is exactly what
    a second worker process commits: the change is durable in the database and
    invisible to this process cache.
    """

    connection = database.get_connection()

    try:
        with connection:
            execute_sql(connection, sql, params)
    finally:
        connection.close()


def create(title="D2 card", **overrides):
    return service.create_card(CardCreate(title=title, **overrides))


# ---------------------------------------------------------------------------
# Updates read the persisted row, not the stale cache
# ---------------------------------------------------------------------------


def test_update_reads_the_persisted_row_not_the_stale_cache():
    card = create("Stale cache card")

    # Another worker advanced the card to in_progress; our cache still says spec.
    commit_like_other_worker(
        "UPDATE cards SET status = ? WHERE id = ?",
        ("in_progress", card.id),
    )
    assert state.cards[card.id].status is CardStatus.SPEC

    # ``review`` is legal only from ``in_progress`` (what the database holds),
    # so validating against the cache would wrongly reject it.
    updated = service.update_card(card.id, CardUpdate(status="review"))

    assert updated.status is CardStatus.REVIEW
    assert repository.get_card(card.id)["status"] == "review"
    assert state.cards[card.id].status is CardStatus.REVIEW


def test_update_rejects_transition_illegal_for_the_persisted_row():
    card = create("Stale approval card")
    commit_like_other_worker(
        "UPDATE cards SET status = ? WHERE id = ?",
        ("done", card.id),
    )

    # The stale cache would approve ready (spec -> ready); the durable row is
    # done, which allows no transition at all.
    assert state.cards[card.id].status is CardStatus.SPEC

    with pytest.raises(service.IllegalTransition):
        service.update_card(card.id, CardUpdate(status="ready"))

    # The rejected transition rolled the transaction back: row and cache stand.
    assert repository.get_card(card.id)["status"] == "done"
    assert state.cards[card.id].status is CardStatus.SPEC


def test_update_preserves_untouched_fields_from_the_database():
    card = create("Old title", description="Old description")

    # Another worker rewrote the fields this PATCH does not touch; our cache is
    # still holding the original values.
    commit_like_other_worker(
        "UPDATE cards SET title = ?, description = ? WHERE id = ?",
        ("Other title", "Other description", card.id),
    )
    assert state.cards[card.id].description == "Old description"

    # Updating only the assignee must merge onto the persisted row, not the
    # cached one: a cache merge would have written "Old description" back.
    updated = service.update_card(card.id, CardUpdate(assignee="Robin"))

    assert updated.title == "Other title"
    assert updated.description == "Other description"
    assert updated.assignee == "Robin"

    row = repository.get_card(card.id)
    assert row["description"] == "Other description"
    assert row["assignee"] == "Robin"


# ---------------------------------------------------------------------------
# Updates use UPDATE and never resurrect a deleted card
# ---------------------------------------------------------------------------


def test_update_after_another_worker_deleted_the_card_does_not_resurrect_it():
    card = create("Doomed card")

    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card.id,))

    # The stale mirror still holds the card; the update path must ignore it.
    assert card.id in state.cards

    with pytest.raises(service.CardNotFound):
        service.update_card(card.id, CardUpdate(title="Revived"))

    assert repository.get_card(card.id) is None
    assert card.id not in {row["id"] for row in repository.load_cards()}


def test_update_path_uses_update_never_the_save_card_upsert(monkeypatch):
    card = create("UPSERT guard")

    def explode(*_args, **_kwargs):
        raise AssertionError("card updates must not use save_card's UPSERT")

    monkeypatch.setattr(repository, "save_card", explode)

    # A successful update that the old code would have routed through save_card.
    updated = service.update_card(card.id, CardUpdate(status="ready"))
    assert updated.status is CardStatus.READY

    # A repository-level update whose target row has vanished must report None
    # and stay absent -- an UPSERT would have re-inserted it.
    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card.id,))

    assert repository.update_card(
        card.id, lambda row: {**row, "title": "ghost"}
    ) is None
    assert repository.get_card(card.id) is None
    assert card.id not in {row["id"] for row in repository.load_cards()}


def test_repository_update_is_concurrency_guarded_for_both_backends():
    source = inspect.getsource(repository.update_card)

    # The atomic section takes the write lock (SQLite) / row lock (PostgreSQL)
    # and writes with a plain UPDATE -- never the save_card UPSERT.
    assert "BEGIN IMMEDIATE" in source
    assert "FOR UPDATE" in source
    assert "UPDATE cards" in source
    assert "ON CONFLICT" not in source
    assert "save_card(" not in source


# ---------------------------------------------------------------------------
# Deletion is authoritative from the DELETE rowcount
# ---------------------------------------------------------------------------


def test_delete_is_authoritative_for_a_card_the_cache_never_saw():
    # A card committed by another worker that never entered this cache.
    external_id = repository.create_card(
        {
            "id": state.next_card_id,
            "title": "Created elsewhere",
            "description": "Never cached here",
            "status": "spec",
            "assignee": None,
        }
    )
    assert external_id not in state.cards

    # The old cache-membership check would have raised a spurious 404; the
    # rowcount path deletes the durable row.
    service.delete_card(external_id)

    assert repository.get_card(external_id) is None
    assert external_id not in {row["id"] for row in repository.load_cards()}


def test_delete_reports_not_found_when_only_the_cache_holds_the_card():
    card = create("Already gone")

    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card.id,))
    assert card.id in state.cards

    with pytest.raises(service.CardNotFound):
        service.delete_card(card.id)

    # A rowcount of zero is authoritative: no bogus success, and the stale
    # mirror is evicted so it cannot linger as a ghost.
    assert card.id not in state.cards
    assert repository.get_card(card.id) is None


# ---------------------------------------------------------------------------
# Concurrent update / delete stays coherent
# ---------------------------------------------------------------------------


def test_concurrent_update_and_delete_never_leaves_cache_and_database_disagreeing():
    card = create("Race card")

    writers = 4
    deleters = 2
    barrier = threading.Barrier(writers + deleters)
    outcomes = []
    errors = []

    def worker(kind):
        try:
            barrier.wait(5.0)

            if kind == "update":
                try:
                    service.update_card(card.id, CardUpdate(title="edited"))
                    outcomes.append("update")
                except service.CardNotFound:
                    # Lost the race to a delete: an authoritative miss, not an
                    # error. The update path must not resurrect the row.
                    outcomes.append("update-miss")
            else:
                try:
                    service.delete_card(card.id)
                    outcomes.append("delete")
                except service.CardNotFound:
                    outcomes.append("delete-miss")
        except Exception as error:  # noqa: BLE001 - reported below
            errors.append(error)

    threads = [
        threading.Thread(target=worker, args=("update",))
        for _ in range(writers)
    ]
    threads += [
        threading.Thread(target=worker, args=("delete",))
        for _ in range(deleters)
    ]

    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20.0)
        assert not thread.is_alive()

    assert errors == []
    assert "delete" in outcomes  # exactly one deleter saw the row

    persisted = repository.get_card(card.id)

    if persisted is None:
        # Deleted (or never resurrected): the cache must not hold a ghost.
        assert card.id not in state.cards
    else:
        # A single durable row, and the cache mirrors it -- never a stale value.
        stored_ids = [row["id"] for row in repository.load_cards()]
        assert stored_ids.count(card.id) == 1
        assert state.cards[card.id].title == persisted["title"]
        assert state.cards[card.id].status.value == persisted["status"]


# ---------------------------------------------------------------------------
# The HTTP contract follows the persisted row too
# ---------------------------------------------------------------------------


def test_update_and_delete_endpoints_follow_the_persisted_row(admin_client):
    created = admin_client.post("/cards", json={"title": "HTTP D2"})
    assert created.status_code == 201
    card_id = created.json()["id"]

    # Another worker advances the card; this cache still reads spec.
    commit_like_other_worker(
        "UPDATE cards SET status = ? WHERE id = ?",
        ("in_progress", card_id),
    )
    assert admin_client.get(f"/cards/{card_id}").json()["status"] == "in_progress"

    # PATCH validates against the persisted status: in_progress -> review.
    response = admin_client.patch(
        f"/cards/{card_id}", json={"status": "review"}
    )
    assert response.status_code == 200
    assert response.json()["status"] == "review"

    # review -> spec is illegal from the durable row: unchanged 409 detail.
    response = admin_client.patch(f"/cards/{card_id}", json={"status": "spec"})
    assert response.status_code == 409
    assert response.json() == {"detail": "Illegal card status transition"}
    assert admin_client.get(f"/cards/{card_id}").json()["status"] == "review"

    # Deleting a row another worker already removed is an authoritative 404.
    second = admin_client.post("/cards", json={"title": "Second"}).json()["id"]
    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (second,))

    response = admin_client.delete(f"/cards/{second}")
    assert response.status_code == 404
    assert response.json() == {"detail": "Card not found"}
