"""Step 3 refactor: card business rules live in ``app.cards.service``.

The service must validate and persist without any HTTP imports, and must
keep the cache unchanged whenever persistence fails.
"""

import pytest

from app import state
from app.cards import repository, service
from app.models import CardCreate, CardStatus, CardUpdate, CommentRead


def create(title="Service card", **overrides):
    payload = CardCreate(title=title, **overrides)
    return service.create_card(payload)


def test_create_assigns_sequential_ids_and_spec_status():
    first = create("First")
    second = create("Second")

    assert first.id == 1
    assert second.id == 2
    assert first.status is CardStatus.SPEC
    assert state.next_card_id == 3
    assert [card.id for card in service.list_cards()] == [1, 2]
    assert [row["id"] for row in repository.load_cards()] == [1, 2]


def test_create_preserves_description_and_assignee():
    card = create("Card", description="Some detail", assignee="Alex")

    assert card.description == "Some detail"
    assert card.assignee == "Alex"
    assert repository.load_cards()[0]["assignee"] == "Alex"


def test_get_missing_card_raises_not_found():
    with pytest.raises(service.CardNotFound):
        service.get_card(999)


def test_list_returns_cards_in_insertion_order():
    create("One")
    create("Two")
    create("Three")

    assert [card.title for card in service.list_cards()] == [
        "One",
        "Two",
        "Three",
    ]


def test_update_allows_legal_transition_and_persists():
    card = create()

    updated = service.update_card(card.id, CardUpdate(status="ready"))

    assert updated.status is CardStatus.READY
    assert state.cards[card.id].status is CardStatus.READY
    assert repository.load_cards()[0]["status"] == "ready"


def test_update_same_status_is_a_noop():
    card = create()
    service.update_card(card.id, CardUpdate(status="ready"))
    before = state.cards[card.id]

    updated = service.update_card(card.id, CardUpdate(status="ready"))

    assert updated == before
    assert state.cards[card.id] == before


def test_update_rejects_illegal_transition_without_changing_state():
    card = create()

    with pytest.raises(service.IllegalTransition):
        service.update_card(card.id, CardUpdate(status="done"))

    assert state.cards[card.id].status is CardStatus.SPEC
    assert repository.load_cards()[0]["status"] == "spec"


@pytest.mark.parametrize("field", ["status", "title", "description"])
def test_update_rejects_explicit_nulls(field):
    card = create()

    with pytest.raises(service.NullFieldError) as error:
        service.update_card(card.id, CardUpdate(**{field: None}))

    assert error.value.field == field
    assert service.get_card(card.id) == card


def test_update_missing_card_raises_not_found():
    with pytest.raises(service.CardNotFound):
        service.update_card(999, CardUpdate(title="Missing"))


def test_update_does_not_touch_cache_when_persistence_fails(monkeypatch):
    card = create()

    def fail(_card_id, _transform):
        raise RuntimeError("database write failed")

    monkeypatch.setattr(repository, "update_card", fail)

    with pytest.raises(RuntimeError):
        service.update_card(card.id, CardUpdate(status="ready"))

    assert state.cards[card.id].status is CardStatus.SPEC


def test_create_does_not_touch_cache_or_counter_when_persistence_fails(
    monkeypatch,
):
    def fail(_card):
        raise RuntimeError("database write failed")

    monkeypatch.setattr(repository, "create_card", fail)

    with pytest.raises(RuntimeError):
        create("Not stored")

    assert state.cards == {}
    assert state.next_card_id == 1


def test_delete_removes_card_and_cached_comments():
    card = create()
    repository.create_comment(
        {"id": 1, "card_id": card.id, "author": "Sam", "text": "Comment."}
    )
    state.comments[1] = CommentRead(
        id=1,
        card_id=card.id,
        author="Sam",
        text="Comment.",
    )

    service.delete_card(card.id)

    assert state.cards == {}
    assert state.comments == {}
    assert repository.load_cards() == []
    assert repository.load_comments() == []
    # Counters are never rewound.
    assert state.next_card_id == 2
    assert repository.get_next_ids() == (2, 2)


def test_delete_missing_card_raises_not_found():
    with pytest.raises(service.CardNotFound):
        service.delete_card(999)


def test_delete_keeps_cache_when_persistence_fails(monkeypatch):
    card = create()

    def fail(_card_id):
        raise RuntimeError("database delete failed")

    monkeypatch.setattr(repository, "delete_card", fail)

    with pytest.raises(RuntimeError):
        service.delete_card(card.id)

    assert state.cards[card.id] == card
