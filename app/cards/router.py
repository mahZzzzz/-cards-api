"""HTTP endpoints for the Cards feature.

Only transport concerns live here: authentication, authorization, HTTP
status/detail mapping and security audit events. Business rules stay in
``app.cards.service`` and persistence in ``app.cards.repository``.

The handlers are deliberately synchronous ``def``: FastAPI runs sync routes
on the worker threadpool, so a slow SQLite or PostgreSQL call inside the
service/repository never blocks the event loop. None of them awaits, so the
conversion is a pure deployment change.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.auth import get_current_user, require_admin
from app.cards import service as card_service
from app.models import CardCreate, CardRead, CardUpdate
from app.security_logging import log_security_event


router = APIRouter()

# Batch D: the stable 403 body for an agent approval/completion attempt.
# Status enum values and IDs are the only card facts the denial audit may
# carry; titles, descriptions and assignees never reach the log.
AGENT_FORBIDDEN_DETAIL = "Agents cannot approve specs or move cards to done"

# Batch B: the stable 422 body for an assignee_id that does not reference
# an existing user. Unknown and raced-away ids answer identically, so the
# response never confirms whether an id ever existed.
UNKNOWN_ASSIGNEE_ID_DETAIL = "Assignee does not reference a known user"


@router.post(
    "/cards",
    response_model=CardRead,
    status_code=status.HTTP_201_CREATED
)
def create_card(
    card: CardCreate,
    request: Request,
    user: dict = Depends(get_current_user),
):
    try:
        new_card = card_service.create_card(card)
    except card_service.AssigneeNotFound:
        raise HTTPException(
            status_code=422,
            detail=UNKNOWN_ASSIGNEE_ID_DETAIL,
        ) from None

    # M-13 Build C: one success event per committed creation. The audit
    # names the actor by ID, the action and the new card ID, and never the
    # title, description or assignee. A failed create raises before this
    # point, so it is covered by the request-boundary handler alone and no
    # request is double-audited.
    log_security_event(
        "card.created",
        outcome="success",
        request=request,
        actor=user,
        status=201,
        card_id=new_card.id,
    )

    return new_card


@router.get("/cards", response_model=list[CardRead])
def list_cards(
    _user: dict = Depends(get_current_user),
    # Batch C (My Cards): filter by the identity-linked assignment column
    # (cards.assignee_id), never by the legacy free-text label. A positive
    # integer is required; anything else is the standard 422. An unknown
    # id is a valid empty filter, not a 404: this is a listing, and the
    # shared board keeps every card visible without the parameter.
    assignee: int | None = Query(default=None, ge=1),
):
    return card_service.list_cards(assignee_id=assignee)


@router.get(
    "/cards/{card_id}",
    response_model=CardRead,
    responses={
        404: {"description": "Card not found"}
    }
)
def read_card(
    card_id: int,
    _user: dict = Depends(get_current_user),
):
    try:
        return card_service.get_card(card_id)
    except card_service.CardNotFound:
        raise HTTPException(
            status_code=404,
            detail="Card not found"
        ) from None


@router.delete(
    "/cards/{card_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        404: {"description": "Card not found"}
    }
)
def delete_card(
    card_id: int,
    request: Request,
    user: dict = Depends(require_admin),
):
    try:
        card_service.delete_card(card_id)
    except card_service.CardNotFound:
        log_security_event(
            "card.delete.not_found",
            outcome="failure",
            request=request,
            actor=user,
            status=404,
            level=logging.WARNING,
            card_id=card_id,
        )
        raise HTTPException(
            status_code=404,
            detail="Card not found"
        ) from None

    log_security_event(
        "card.deleted",
        outcome="success",
        request=request,
        actor=user,
        status=204,
        card_id=card_id,
    )

    return None


@router.patch(
    "/cards/{card_id}",
    response_model=CardRead,
    responses={
        403: {"description": "Agents cannot approve specs or move cards to done"},
        404: {"description": "Card not found"},
        409: {"description": "Illegal card status transition"},
        422: {"description": "Invalid request data"}
    }
)
def update_card(
    card_id: int,
    update: CardUpdate,
    request: Request,
    user: dict = Depends(get_current_user),
):
    changes = update.model_dump(exclude_unset=True)

    # M-13 Build C follow-up: no separate pre-update read. The service
    # captures the persisted row inside the same locked transaction that
    # writes the card, so an independent connection's commit can never make
    # the audited ``from_status``/``status_changed`` describe a transition
    # that did not happen here. The transaction stays the sole authority on
    # the write; error paths (404/409/422) raise before any success event,
    # and the Batch D 403 denial emits exactly one authz.denied event
    # instead (never a card.updated).
    previous_values: dict = {}

    try:
        updated_card = card_service.update_card(
            card_id,
            update,
            previous_values=previous_values,
            actor=user,
        )
    except card_service.CardNotFound:
        raise HTTPException(
            status_code=404,
            detail="Card not found"
        ) from None
    except card_service.NullFieldError as error:
        detail = {
            "status": "Status cannot be null",
            "title": "Title cannot be null",
            "description": "Description cannot be null",
        }[error.field]
        raise HTTPException(
            status_code=422,
            detail=detail
        ) from None
    except card_service.IllegalTransition:
        raise HTTPException(
            status_code=409,
            detail="Illegal card status transition"
        ) from None
    except card_service.AssigneeNotFound:
        # Batch B: unknown or raced-away assignee_id. The transaction
        # rolled back, so no field changed and no success event follows.
        raise HTTPException(
            status_code=422,
            detail=UNKNOWN_ASSIGNEE_ID_DETAIL,
        ) from None
    except card_service.ForbiddenTransition as error:
        # Batch D: a workflow-legal move denied by the actor's role. The
        # service checked inside the update transaction, so nothing was
        # written; no card.updated event follows this denial. One
        # authz.denied event records actor ID, card ID and the two enum
        # values only, matching the require_admin denial convention and
        # the M-13 sanitization rules.
        log_security_event(
            "authz.denied",
            outcome="failure",
            request=request,
            actor=user,
            status=403,
            level=logging.WARNING,
            reason="agent_forbidden_transition",
            card_id=card_id,
            from_status=error.from_status.value,
            to_status=error.to_status.value,
        )
        raise HTTPException(
            status_code=403,
            detail=AGENT_FORBIDDEN_DETAIL,
        ) from None

    # One ``card.updated`` event covers an edit and a move alike, so a
    # transition is never double-audited as an update plus a separate move.
    # Only field names (never values) and the status enum strings are safe
    # to record; ``fields_changed`` can carry just the four schema keys.
    # The pre-image's status is the committed string the transaction read,
    # compared here against the committed result.
    previous_status = previous_values.get("status")
    moved = (
        previous_status is not None
        and previous_status != updated_card.status
    )

    log_security_event(
        "card.updated",
        outcome="success",
        request=request,
        actor=user,
        status=200,
        card_id=card_id,
        status_changed=moved,
        from_status=previous_status if moved else None,
        to_status=updated_card.status.value if moved else None,
        fields_changed=",".join(sorted(changes)) or None,
    )

    return updated_card
