"""Step 1 refactor: shared in-memory state lives in ``app.state``.

The route modules and legacy tests still reach for ``app.main.cards`` and the
``next_*_id`` counters, so those aliases must stay bound to the shared objects
and never become an independent source of truth.
"""

import app.main as main_module
from app import state


def test_main_aliases_share_state_objects():
    assert main_module.cards is state.cards
    assert main_module.comments is state.comments


def test_clearing_cards_resets_the_comment_counter():
    state.next_comment_id = 7

    main_module.cards.clear()

    assert state.next_comment_id == 1


def test_create_card_advances_shared_counter_and_mirror(admin_client):
    before = state.next_card_id

    response = admin_client.post(
        "/cards",
        json={"title": "Step 1 counter"},
    )

    assert response.status_code == 201
    assert response.json()["id"] == before
    assert state.next_card_id == before + 1

    # The legacy mirror is refreshed from the authoritative state on reload.
    main_module.reload_storage_from_db()
    assert main_module.next_card_id == state.next_card_id


def test_create_comment_advances_shared_counter_and_mirror(admin_client):
    card_id = admin_client.post(
        "/cards",
        json={"title": "Step 1 comments"},
    ).json()["id"]
    before = state.next_comment_id

    response = admin_client.post(
        f"/cards/{card_id}/comments",
        json={"text": "Shared counter comment"},
    )

    assert response.status_code == 201
    assert response.json()["id"] == before
    assert state.next_comment_id == before + 1
    assert main_module.next_comment_id == state.next_comment_id
