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

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth import get_current_user, require_admin
from app.cards import service as card_service
from app.models import CardCreate, CardRead, CardUpdate
from app.security_logging import log_security_event


router = APIRouter()


@router.post(
    "/cards",
    response_model=CardRead,
    status_code=status.HTTP_201_CREATED
)
def create_card(
    card: CardCreate,
    _user: dict = Depends(get_current_user),
):
    return card_service.create_card(card)


@router.get("/cards", response_model=list[CardRead])
def list_cards(
    _user: dict = Depends(get_current_user),
):
    return card_service.list_cards()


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
        404: {"description": "Card not found"},
        409: {"description": "Illegal card status transition"},
        422: {"description": "Invalid request data"}
    }
)
def update_card(
    card_id: int,
    update: CardUpdate,
    _user: dict = Depends(get_current_user),
):
    try:
        return card_service.update_card(card_id, update)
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
