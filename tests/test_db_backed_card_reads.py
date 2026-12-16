"""Batch D1: card reads come from persisted rows, not the process cache.

``app/state.py`` is per-process, so in a multi-worker deployment its mirror is
routinely stale: another worker may have created, changed or deleted a card
that this worker's ``state.cards`` has never seen. Each test below simulates
that second worker by committing on an **independent connection** and then
proves the read path (service and HTTP) follows the database while the local
cache deliberately keeps the old view.

Reads only. Mutation semantics (D2) and comments (D3) are out of scope, and
the existing suites already pin them, so nothing here repeats:

* ``test_cards_service.py`` / ``test_cards_repository.py``: write-through
  ordering, counters and UPSERT semantics.
* ``test_event_loop_nonblocking.py``: single-process thread contention.
* ``test_persistence.py``: restart hydration through ``reload_storage_from_db``.
"""

import pytest

import database
from app import state
from app.cards import repository, service
from app.models import CardCreate, CardRead, CardStatus
from app.sql import execute as execute_sql


def commit_like_other_worker(sql: str, params: tuple | None = None) -> None:
    """Run one write on a separate connection, bypassing service and cache.

    Every repository operation opens its own connection, so this is exactly
    what a second worker process commits: the change is durable in the
    database and invisible to this process cache.
    """

    connection = database.get_connection()

    try:
        with connection:
            if params is None:
                execute_sql(connection, sql)
            else:
                execute_sql(connection, sql, params)
    finally:
        connection.close()


def create(title: str = "D1 card", **overrides) -> CardRead:
    return service.create_card(CardCreate(title=title, **overrides))


def test_get_card_returns_the_persisted_row_not_the_cached_mirror():
    card = create("Cached title", description="Stored", assignee="Alex")

    commit_like_other_worker(
        "UPDATE cards SET title = ?, status = ?, assignee = ? WHERE id = ?",
        ("Other worker title", "ready", "Robin", card.id),
    )

    # The stale mirror is still in place: reads must not consult it.
    assert state.cards[card.id].title == "Cached title"
    assert state.cards[card.id].status is CardStatus.SPEC

    assert service.get_card(card.id) == CardRead(
        id=card.id,
        title="Other worker title",
        description="Stored",
        status=CardStatus.READY,
        assignee="Robin",
    )


def test_get_card_is_not_found_when_only_the_cache_still_holds_the_card():
    card = create("Deleted by another worker")

    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card.id,))

    assert card.id in state.cards

    with pytest.raises(service.CardNotFound):
        service.get_card(card.id)


def test_list_cards_includes_rows_the_cache_never_saw():
    first = create("First")

    # A committed card that was never published into this process cache.
    external_id = repository.create_card(
        {
            "id": state.next_card_id,
            "title": "Created by another worker",
            "description": "Never cached here",
            "status": "spec",
            "assignee": None,
        }
    )
    assert external_id not in state.cards

    listed = service.list_cards()

    assert all(isinstance(card, CardRead) for card in listed)
    assert [card.id for card in listed] == [first.id, external_id]
    assert [card.title for card in listed] == [
        "First",
        "Created by another worker",
    ]


def test_list_cards_drops_rows_another_worker_deleted():
    survivor = create("Survivor")
    doomed = create("Doomed")

    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (doomed.id,))

    assert doomed.id in state.cards

    assert [card.id for card in service.list_cards()] == [survivor.id]


def test_card_read_endpoints_serve_the_persisted_rows(admin_client):
    created = admin_client.post(
        "/cards",
        json={"title": "Endpoint card", "description": "Stored"},
    )

    assert created.status_code == 201
    card_id = created.json()["id"]

    commit_like_other_worker(
        "UPDATE cards SET title = ? WHERE id = ?",
        ("Renamed elsewhere", card_id),
    )

    single = admin_client.get(f"/cards/{card_id}")

    assert single.status_code == 200
    # The CardRead response shape (Batch B adds assignee_id additively;
    # the legacy assignee field and every prior key are preserved).
    assert single.json() == {
        "id": card_id,
        "title": "Renamed elsewhere",
        "description": "Stored",
        "status": "spec",
        "assignee": None,
        "assignee_id": None,
    }

    listing = admin_client.get("/cards")

    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [card_id]

    commit_like_other_worker("DELETE FROM cards WHERE id = ?", (card_id,))

    missing = admin_client.get(f"/cards/{card_id}")

    assert missing.status_code == 404
    assert missing.json() == {"detail": "Card not found"}
