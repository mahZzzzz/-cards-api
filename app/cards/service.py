"""Cards business rules.

This module deliberately has no HTTP imports: it raises small domain errors
that the router maps to the existing status codes and detail strings. Card
reads (``get_card`` and ``list_cards``) and card mutations (``update_card`` and
``delete_card``) all work from the persisted rows, so they stay correct across
independent workers even when this process cache is stale. An update validates
and writes back through :func:`app.cards.repository.update_card`, an atomic
UPDATE that never resurrects a deleted card; a delete reports success only from
the real ``DELETE`` rowcount. The cache is still updated write-through after a
successful write, but since Batch D5 it is not read for any decision: the
comment, PRD and assistant paths build their state from the persisted rows.
Retiring the mirror is an open cleanup (architecture.md §5).
"""

from app import state
from app.cards import repository
from app.models import (
    AGENT_FORBIDDEN_TRANSITIONS,
    ALLOWED_TRANSITIONS,
    CardCreate,
    CardRead,
    CardStatus,
    CardUpdate,
)


# The account role restricted by the Batch D approval gates. The role value
# matches the users.role CHECK constraint widened by migration 0002.
AGENT_ROLE = "agent"


class CardNotFound(Exception):
    """The requested card does not exist."""


class IllegalTransition(Exception):
    """The requested status change is not allowed by the workflow."""


class ForbiddenTransition(Exception):
    """The transition is legal for humans but denied for the actor's role.

    Carries the committed statuses so the router can audit the denial with
    enum values only (never card content).
    """

    def __init__(self, from_status: CardStatus, to_status: CardStatus):
        super().__init__(f"{from_status.value} -> {to_status.value}")
        self.from_status = from_status
        self.to_status = to_status


class NullFieldError(Exception):
    """A field that may not be null was explicitly set to null."""

    def __init__(self, field: str):
        super().__init__(field)
        self.field = field


class AssigneeNotFound(Exception):
    """Batch B: assignee_id does not reference an existing user.

    Carries no user data; the router answers the fixed sanitized 422
    detail for both the plain unknown-id case and the deleted-in-the-race
    case (the foreign-key violation raised by the repository is mapped
    here so no driver error detail escapes).
    """

    def __init__(self, assignee_id: int):
        super().__init__(assignee_id)
        self.assignee_id = assignee_id


def create_card(payload: CardCreate) -> CardRead:
    """Create a spec card, persist it, then publish it in the cache.

    The repository allocates the ID atomically from the persistent counter.
    The candidate ID only keeps the serialized payload backward compatible.
    The whole persist-then-publish section runs under the shared state lock
    because routes execute on the threadpool; the lock restores the total
    ordering the event loop used to provide implicitly.

    Batch B: a non-null ``assignee_id`` (the model already guarantees it is
    the only assignment form set) must reference an existing user. The
    pre-check answers unknown ids with ``AssigneeNotFound`` and the
    foreign-key violation raised inside the insert transaction maps to the
    same error, so a race never reaches the client as a 500.
    """

    if (
        payload.assignee_id is not None
        and not repository.user_exists(payload.assignee_id)
    ):
        raise AssigneeNotFound(payload.assignee_id)

    with state.lock:
        try:
            card_id = repository.create_card(
                {
                    "id": state.next_card_id,
                    "title": payload.title,
                    "description": payload.description,
                    "status": CardStatus.SPEC.value,
                    "assignee": payload.assignee,
                    "assignee_id": payload.assignee_id,
                }
            )
        except repository.AssigneeReferenceViolation as error:
            raise AssigneeNotFound(payload.assignee_id) from error

        new_card = CardRead(
            id=card_id,
            title=payload.title,
            description=payload.description,
            status=CardStatus.SPEC,
            assignee=payload.assignee,
            assignee_id=payload.assignee_id,
        )

        state.cards[new_card.id] = new_card
        state.next_card_id = max(state.next_card_id, new_card.id) + 1

    return new_card


def list_cards(assignee_id: int | None = None) -> list[CardRead]:
    """Return the persisted cards in creation order.

    The database is authoritative, so a card committed by another connection
    or process is listed even when this process cache has never seen it.

    Batch C: passing ``assignee_id`` filters to the cards whose identity
    reference equals it (My Cards); the ordering and row shape are
    identical, and ``None`` keeps the existing full-board query untouched.
    """

    if assignee_id is None:
        rows = repository.list_cards()
    else:
        rows = repository.list_cards_by_assignee(assignee_id)

    return [CardRead.model_validate(row) for row in rows]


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


def _validated_update(row: dict, changes: dict, actor: dict | None = None) -> dict:
    """Validate a partial update against the persisted row, then build the next.

    The same null-field and workflow rules the cache-based path enforced are now
    applied to the durable row read inside the update transaction: an explicit
    null still raises ``NullFieldError``, and a status change is checked against
    the current persisted status so a stale transition is rejected with
    ``IllegalTransition``. The router maps both errors to the existing 422/409
    responses. Returning the values in ``json`` mode keeps the persisted shape
    identical to the previous UPSERT.

    Batch D adds the agent role gate after the legality check, so a skipped or
    backward move stays 409 for every role and only a workflow-legal approval
    (``spec -> ready``) or completion (``review -> done``) attempted by an
    ``agent`` raises ``ForbiddenTransition`` (403). Because this runs inside the
    repository's locked transaction, a denial rolls the whole UPDATE back: no
    field of the card changes, and the decision uses the same committed status
    a concurrent worker would see. ``actor`` is the authenticated user dict;
    ``None`` (internal legacy wrapper callers only) skips the role gate — every
    HTTP route passes the actor.
    """

    current_card = CardRead.model_validate(row)

    if "status" in changes:
        new_status = changes["status"]

        if new_status is None:
            raise NullFieldError("status")

        if new_status != current_card.status:
            allowed = ALLOWED_TRANSITIONS[current_card.status]

            if new_status not in allowed:
                raise IllegalTransition(new_status)

            if (
                actor is not None
                and actor.get("role") == AGENT_ROLE
                and (current_card.status, new_status)
                in AGENT_FORBIDDEN_TRANSITIONS
            ):
                raise ForbiddenTransition(current_card.status, new_status)

    if "title" in changes and changes["title"] is None:
        raise NullFieldError("title")

    if "description" in changes and changes["description"] is None:
        raise NullFieldError("description")

    # Batch B: a non-null assignee_id must reference an existing user
    # (human or agent). The foreign key stays the authority against a race
    # with a concurrent operator delete; this pre-check is what answers the
    # plain unknown-id request with the sanitized 422 before any write.
    # The model validator already rejected payloads carrying both
    # non-null assignment forms, so exactly one side can be set here.
    if changes.get("assignee_id") is not None:
        if not repository.user_exists(changes["assignee_id"]):
            raise AssigneeNotFound(changes["assignee_id"])

    updated_data = current_card.model_dump()
    updated_data.update(changes)

    # Deterministic single-representation switching: setting one assignment
    # form clears the other, while an explicit null clears only its own.
    if changes.get("assignee_id") is not None:
        updated_data["assignee"] = None
    elif changes.get("assignee") is not None:
        updated_data["assignee_id"] = None

    return CardRead.model_validate(updated_data).model_dump(mode="json")


def update_card(
    card_id: int,
    update: CardUpdate,
    *,
    previous_values: dict | None = None,
    actor: dict | None = None,
) -> CardRead:
    """Apply a partial update to the persisted card, not the process cache.

    The whole read → validate → update sequence runs inside
    :func:`app.cards.repository.update_card` as a single ``UPDATE``
    transaction, so the outcome is decided by the durable row and stays safe
    across independent workers rather than relying only on ``state.lock``.
    Because the write is an ``UPDATE`` (never ``save_card``'s UPSERT), a card
    another worker deleted is reported as missing instead of being resurrected,
    and a transition is validated against the current persisted status, never a
    stale cached one. The cache publish stays under the lock so this process's
    mirror cannot tear or be overwritten out of order by a concurrent delete.

    A validation error propagates after the transaction has rolled back, so the
    persisted row and the cache are left untouched.

    When the caller supplies ``previous_values``, it receives the persisted row
    exactly as the write transaction found it, captured inside that same
    locked transaction. This gives an audit caller the true committed pre-image
    even when an independent connection commits a competing update before this
    one (M-13 Build C follow-up); no separate pre-read can go stale.
    """

    changes = update.model_dump(exclude_unset=True)

    def _capture_and_validate(row: dict) -> dict:
        if previous_values is not None:
            previous_values.update(row)

        return _validated_update(row, changes, actor)

    with state.lock:
        try:
            persisted = repository.update_card(card_id, _capture_and_validate)
        except repository.AssigneeReferenceViolation as error:
            # The referenced user disappeared between the transaction's
            # existence check and the UPDATE; the FK rolled the write back
            # (no field changed) and the card keeps its previous row.
            raise AssigneeNotFound(changes.get("assignee_id")) from error

        if persisted is None:
            raise CardNotFound(card_id)

        updated_card = CardRead.model_validate(persisted)
        state.cards[card_id] = updated_card

    return updated_card


def delete_card(card_id: int) -> None:
    """Delete the card and its comments, trusting the database rowcount.

    The result comes from the actual ``DELETE`` the repository reports, not
    from this process's cache membership: a card another worker already removed
    is reported missing (so the route answers 404) instead of returning a
    misleading success, and a card this process never cached still deletes. The
    cache eviction is kept, under the lock, for the comment, PRD and assistant
    paths that still read it, and a stale mirror of an already-gone card is
    evicted so it cannot linger as a ghost.
    """

    with state.lock:
        deleted = repository.delete_card(card_id)

        # Evict the write-through mirror whether or not this call removed the
        # row: a zero rowcount means the durable card is already gone, so a
        # stale local copy (and any cached comments for it) must not linger as
        # a ghost. An exception from the repository never reaches this point,
        # so a failed delete leaves the cache untouched.
        state.cards.pop(card_id, None)

        to_delete = [
            comment_id
            for comment_id, comment in state.comments.items()
            if comment.card_id == card_id
        ]

        for comment_id in to_delete:
            del state.comments[comment_id]

        if not deleted:
            raise CardNotFound(card_id)
