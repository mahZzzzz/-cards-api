"""Cards business rules.

This module deliberately has no HTTP imports: it raises small domain errors
that the router maps to the existing status codes and detail strings. Card
reads (``get_card`` and ``list_cards``) come from the persisted rows, so they
are correct even when this process cache is stale. Mutations still persist
before touching the cache, matching the previous route-level behaviour; the
cache stays a write-through mirror for the comment, PRD and assistant paths
until later batches retire it.
"""

from app import state
from app.cards import repository
from app.models import (
    ALLOWED_TRANSITIONS,
    CardCreate,
    CardRead,
    CardStatus,
    CardUpdate,
)


class CardNotFound(Exception):
    """The requested card does not exist."""


class IllegalTransition(Exception):
    """The requested status change is not allowed by the workflow."""


class NullFieldError(Exception):
    """A field that may not be null was explicitly set to null."""

    def __init__(self, field: str):
        super().__init__(field)
        self.field = field


def create_card(payload: CardCreate) -> CardRead:
    """Create a spec card, persist it, then publish it in the cache.

    The repository allocates the ID atomically from the persistent counter.
    The candidate ID only keeps the serialized payload backward compatible.
    The whole persist-then-publish section runs under the shared state lock
    because routes execute on the threadpool; the lock restores the total
    ordering the event loop used to provide implicitly.
    """

    with state.lock:
        card_id = repository.create_card(
            {
                "id": state.next_card_id,
                "title": payload.title,
                "description": payload.description,
                "status": CardStatus.SPEC.value,
                "assignee": payload.assignee,
            }
        )

        new_card = CardRead(
            id=card_id,
            title=payload.title,
            description=payload.description,
            status=CardStatus.SPEC,
            assignee=payload.assignee,
        )

        state.cards[new_card.id] = new_card
        state.next_card_id = max(state.next_card_id, new_card.id) + 1

    return new_card


def list_cards() -> list[CardRead]:
    """Return the persisted cards in creation order.

    The database is authoritative, so a card committed by another connection
    or process is listed even when this process cache has never seen it.
    """

    return [
        CardRead.model_validate(row) for row in repository.list_cards()
    ]


def get_card(card_id: int) -> CardRead:
    """Return one persisted card or raise CardNotFound.

    The row is read from the database rather than the cache, so a card that
    another connection deleted is reported missing instead of being served
    from a stale mirror.
    """

    row = repository.get_card(card_id)

    if row is None:
        raise CardNotFound(card_id)

    return CardRead.model_validate(row)


def update_card(card_id: int, update: CardUpdate) -> CardRead:
    """Apply a partial update after validating workflow and null rules.

    Validation, persistence and the cache publish share one locked section:
    without it a concurrent delete could be undone by the UPSERT, reviving
    the card, or two transitions could both validate against stale state.
    """

    with state.lock:
        current_card = state.cards.get(card_id)

        if current_card is None:
            raise CardNotFound(card_id)

        changes = update.model_dump(exclude_unset=True)

        if "status" in changes:
            new_status = changes["status"]

            if new_status is None:
                raise NullFieldError("status")

            if new_status != current_card.status:
                allowed = ALLOWED_TRANSITIONS[current_card.status]

                if new_status not in allowed:
                    raise IllegalTransition(new_status)

        if "title" in changes and changes["title"] is None:
            raise NullFieldError("title")

        if "description" in changes and changes["description"] is None:
            raise NullFieldError("description")

        updated_data = current_card.model_dump()
        updated_data.update(changes)

        updated_card = CardRead.model_validate(updated_data)
        repository.save_card(updated_card.model_dump(mode="json"))
        state.cards[card_id] = updated_card

    return updated_card


def delete_card(card_id: int) -> None:
    """Delete the card and its comments, persisting before evicting."""

    with state.lock:
        if card_id not in state.cards:
            raise CardNotFound(card_id)

        repository.delete_card(card_id)

        to_delete = [
            comment_id
            for comment_id, comment in state.comments.items()
            if comment.card_id == card_id
        ]

        for comment_id in to_delete:
            del state.comments[comment_id]

        del state.cards[card_id]
