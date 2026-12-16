import logging
import os
import re
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from app.auth import (
    ensure_bootstrap_admin,
    get_current_user,
    router as auth_router,
)
from app.models import CommentCreate, CommentRead
from app.cards import repository as card_repository
from app.cards.router import router as cards_router
from fastapi.middleware.cors import CORSMiddleware

import tempfile
from pathlib import Path

from fastapi import File, UploadFile
from starlette.concurrency import run_in_threadpool

import database
from app import state
from app.security_logging import (
    configure_security_logging,
    log_security_event,
)
from importer import (
    MAX_OCR_PDF_PAGES,
    MAX_PDF_PAGES,
    OcrUnavailableError,
    PdfLimitError,
    pdf_page_count,
)
from prd_service import generate_prd_breakdown
from schemas import Breakdown, BreakdownPreview

from pydantic import BaseModel, Field
from assistant_service import answer_board_request


logger = logging.getLogger(__name__)


# AI quotas are per authenticated user and independent of login lockouts.
ASSISTANT_RATE_LIMIT = 10
ASSISTANT_RATE_WINDOW_SECONDS = 60
PRD_RATE_LIMIT = 5
PRD_OCR_RATE_LIMIT = 3
PRD_RATE_WINDOW_SECONDS = 60 * 60


def _enforce_ai_quota(
    user: dict,
    quotas: list[tuple[str, int, int]],
):
    """Reject the request with 429 before any expensive AI work."""

    retry_after = database.consume_ai_quotas(
        user["id"],
        quotas,
        datetime.now(timezone.utc),
    )

    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail="Too many AI requests. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )


@asynccontextmanager
async def lifespan(_app):
    configure_security_logging()
    initialize_storage()
    yield


DEVELOPMENT = "development"
TEST = "test"
PRODUCTION = "production"
ALLOWED_ENVIRONMENTS = frozenset({DEVELOPMENT, TEST, PRODUCTION})

SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}

# The API serves JSON only, so nothing needs to be loadable or embeddable.
# Swagger UI is disabled in production, so it does not need CSP exceptions.
PRODUCTION_CONTENT_SECURITY_POLICY = (
    "default-src 'none'; frame-ancestors 'none'"
)

# The only client-visible text for an unhandled exception. Exception
# messages, SQL, paths and tracebacks must never appear in this body.
INTERNAL_ERROR_DETAIL = "Internal server error."

# M-13 Build B: /prd/preview answers exception paths only with fixed,
# explicitly specified text. The set below is the complete allow-list of
# user-safe validation messages that importer.py and prd_service.py
# explicitly raise; any other exception text is replaced by one of the
# generic fallbacks so parser wording, SQL, file paths or credentials can
# never be echoed, while expected PDF validation errors stay distinct from
# unexpected processing failures.
PRD_INVALID_PDF_DETAIL = "Invalid PDF file."
PRD_PROCESSING_ERROR_DETAIL = (
    "The PRD could not be processed. Please try again."
)
PRD_LIMIT_ERROR_DETAIL = "PDF exceeds the allowed processing limits."

PRD_VALIDATION_DETAILS = frozenset({
    "Only PDF files are supported",
    PRD_INVALID_PDF_DETAIL,
    "Password-protected PDF is not supported",
    "No extractable text found. This PDF may require OCR.",
    "OCR could not extract text from PDF",
    "No readable sections found in PDF",
    "No draft cards were generated from the PRD",
})

# The two PdfLimitError templates are the only limit wording in the code
# base; their dynamic parts are plain integers. Rebuilding the message from
# regex-matched digits keeps the established detail byte-identical without
# ever echoing the exception string itself.
_PDF_PAGE_LIMIT_DETAIL = re.compile(
    r"^PDF has (\d+) pages\. Maximum is (\d+)\.$"
)
_PDF_TEXT_LIMIT_DETAIL = re.compile(
    r"^PDF text exceeds the (\d[\d,]*)-character limit\.$"
)


def _prd_validation_detail(message: str) -> str | None:
    """Return the message only if it is an explicitly specified one."""

    return message if message in PRD_VALIDATION_DETAILS else None


def _prd_limit_detail(message: str) -> str | None:
    """Rebuild a fixed limit detail, or ``None`` when the message is foreign."""

    match = _PDF_PAGE_LIMIT_DETAIL.fullmatch(message)

    if match:
        return (
            f"PDF has {int(match.group(1))} pages. "
            f"Maximum is {int(match.group(2))}."
        )

    match = _PDF_TEXT_LIMIT_DETAIL.fullmatch(message)

    if match:
        limit = int(match.group(1).replace(",", ""))
        return f"PDF text exceeds the {limit:,}-character limit."

    return None


def _record_unexpected_prd_failure(
    request: Request,
    actor: dict,
    error: Exception,
    status_code: int,
):
    """Log a sanitized PRD failure with the M-13 Build A conventions.

    The full traceback stays in the internal ``app.main`` log; the one audit
    event carries only the exception type name — never its message. The
    caller converts the failure into an HTTPException, so the catch-all
    handler stays silent and the request is never double-audited.
    """

    logger.exception(
        "Unexpected PRD preview failure during %s request",
        request.method,
    )

    log_security_event(
        "ai.prd.unexpected_failure",
        outcome="failure",
        request=request,
        actor=actor,
        status=status_code,
        level=logging.ERROR,
        error_type=type(error).__name__,
    )


def get_environment(value: str | None = None) -> str:
    """Return the validated runtime environment.

    APP_ENV defaults to development for local use only. Deployments must
    set APP_ENV=production explicitly; unknown values fail fast instead of
    silently falling back to development.
    """

    raw = value if value is not None else os.getenv("APP_ENV", DEVELOPMENT)
    environment = raw.strip()

    if environment not in ALLOWED_ENVIRONMENTS:
        raise RuntimeError(
            f"Invalid APP_ENV {raw!r}. Expected one of: "
            f"{', '.join(sorted(ALLOWED_ENVIRONMENTS))}."
        )

    return environment


def _docs_settings(environment: str) -> dict:
    if environment == PRODUCTION:
        return {
            "docs_url": None,
            "redoc_url": None,
            "openapi_url": None,
        }

    return {}


def _unhandled_error_headers(environment: str) -> dict:
    """Security headers for a response built outside the middleware stack.

    Starlette's ServerErrorMiddleware renders the catch-all handler's
    response after the HTTP middleware has already unwound with the
    exception, so ``add_security_headers`` never sees it. The same header
    set must therefore be attached directly, including the production CSP.
    """

    headers = dict(SECURITY_HEADERS)

    if environment == PRODUCTION:
        headers["Content-Security-Policy"] = PRODUCTION_CONTENT_SECURITY_POLICY

    return headers


def create_app(environment: str | None = None) -> FastAPI:
    """Build an application instance for the given runtime environment."""

    environment = get_environment(environment)

    application = FastAPI(
        title="Cards API",
        description="A REST API for managing cards",
        version="1.0.0",
        lifespan=lifespan,
        **_docs_settings(environment),
    )

    @application.middleware("http")
    async def add_security_headers(request, call_next):
        response = await call_next(request)

        for header, value in SECURITY_HEADERS.items():
            response.headers.setdefault(header, value)

        if environment == PRODUCTION:
            response.headers.setdefault(
                "Content-Security-Policy",
                PRODUCTION_CONTENT_SECURITY_POLICY,
            )

        return response

    application.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://localhost:5500",
            "http://127.0.0.1:5500",
        ],
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )

    # M-13 Build A: every unexpected exception fails closed. Starlette routes
    # only exceptions that no route or handled-error path consumed here, so
    # the existing 401/403/404/409/413/422/429/503 contracts are untouched.
    # The client gets one fixed generic body; the full traceback goes to the
    # internal application log; and exactly one audit event is emitted,
    # recording only the exception's type name — never its message (the N-2
    # llm.py convention, kept by log_security_event's bounds).
    @application.exception_handler(Exception)
    async def handle_unhandled_exception(request: Request, exc: Exception):
        logger.exception(
            "Unhandled exception during %s request", request.method
        )

        log_security_event(
            "request.unhandled_error",
            outcome="failure",
            request=request,
            status=500,
            level=logging.ERROR,
            error_type=type(exc).__name__,
        )

        return JSONResponse(
            status_code=500,
            content={"detail": INTERNAL_ERROR_DETAIL},
            headers=_unhandled_error_headers(environment),
        )

    return application


APP_ENV = get_environment()
app = create_app(APP_ENV)

app.include_router(auth_router)


# Compatibility aliases over the shared state in app.state. These must stay
# bound to the same objects: tests and routes mutate them in place.
cards = state.cards
comments = state.comments

# Aliases for compatibility with different storage naming conventions
card_comments = comments
comment_store = comments
comments_store = comments

# Legacy read-only mirrors for callers that inspect these module attributes.
# The authoritative counters live in the database counters table; app.state
# and these module attributes are per-process mirrors refreshed by
# reload_storage_from_db() (and by the comment route still defined here).
next_card_id = state.next_card_id
next_comment_id = state.next_comment_id


def reload_storage_from_db():
    """Reload the shared cache and resync the compatibility counters."""

    global next_card_id, next_comment_id

    next_card_id, next_comment_id = state.reload()


def initialize_storage():
    """Create the database if needed and hydrate the in-memory cache."""

    database.initialize_database()
    ensure_bootstrap_admin()
    reload_storage_from_db()


@app.get("/")
async def root():
    return {"message": "Cards API is running"}


@app.get("/health")
async def health_check():
    return {"status": "ok"}


# Registered here, next to the other module-level routes, so create_app()
# keeps its current behaviour (app factory builds no feature routes).
app.include_router(cards_router)


@app.post(
    "/cards/{card_id}/comments",
    response_model=CommentRead,
    status_code=status.HTTP_201_CREATED,
    responses={
        404: {"description": "Card not found"}
    }
)
def create_comment(
    card_id: int,
    comment: CommentCreate,
    request: Request,
    user: dict = Depends(get_current_user),
):
    global next_comment_id

    # The parent-card existence check and the INSERT now happen together,
    # inside one locked transaction in the repository, so the committed
    # database—not this process's cache—decides whether the card is there. A
    # stale cache can no longer reject a card that exists in the database, and
    # a card another worker deleted can no longer let the INSERT through to
    # trip the foreign key (a 500): a gone parent yields ``None`` and maps to
    # the existing 404. The whole check-persist-publish section stays under the
    # shared lock so this process's write-through mirror cannot tear or be
    # overwritten out of order by a concurrent delete, matching the card
    # routes; the transaction supplies the cross-worker guarantee.
    with state.lock:
        comment_id = database.create_comment(
            {
                "id": state.next_comment_id,
                "card_id": card_id,
                "author": user["username"],
                "text": comment.text,
            }
        )

        if comment_id is None:
            raise HTTPException(
                status_code=404,
                detail="Card not found"
            )

        new_comment = CommentRead(
            id=comment_id,
            card_id=card_id,
            author=user["username"],
            text=comment.text,
        )

        comments[new_comment.id] = new_comment
        state.next_comment_id = max(state.next_comment_id, new_comment.id) + 1
        next_comment_id = state.next_comment_id

    # M-13 Build C: exactly one success event per committed comment, emitted
    # after the write-through publish. The audit records the actor by ID, the
    # card ID and the comment ID; the comment text and the author username
    # never enter the log, and the 404 path above raises before this point.
    log_security_event(
        "comment.created",
        outcome="success",
        request=request,
        actor=user,
        status=201,
        card_id=card_id,
        comment_id=new_comment.id,
    )

    return new_comment


@app.get(
    "/cards/{card_id}/comments",
    response_model=list[CommentRead],
    responses={
        404: {"description": "Card not found"}
    }
)
def list_comments(
    card_id: int,
    _user: dict = Depends(get_current_user),
):
    # The card-existence check and the comment read come from the database, so
    # a card created or deleted by another worker is handled correctly even
    # when this process cache is stale, and comments a different connection
    # committed are listed without a local mirror. Rows are read in ``id``
    # order, which is creation order because comment IDs are allocated
    # monotonically, preserving the insertion-order listing this endpoint has
    # always returned.
    if database.get_card(card_id) is None:
        raise HTTPException(
            status_code=404,
            detail="Card not found"
        )

    return [
        CommentRead.model_validate(row)
        for row in database.list_comments(card_id)
    ]



@app.post("/prd/preview", response_model=BreakdownPreview)
async def preview_prd(
    http_request: Request,
    file: UploadFile = File(...),
    use_ocr: bool = False,
    _user: dict = Depends(get_current_user),
):
    """Upload a PDF and generate draft cards without saving them."""

    max_file_size = 10 * 1024 * 1024  # 10 MB

    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(
            status_code=400,
            detail="Please upload a PDF file."
        )

    try:
        content = await file.read(max_file_size + 1)
    finally:
        await file.close()

    if len(content) > max_file_size:
        raise HTTPException(
            status_code=413,
            detail="PDF is too large. Maximum size is 10 MB."
        )

    if not content.startswith(b"%PDF-"):
        raise HTTPException(
            status_code=400,
            detail=PRD_INVALID_PDF_DETAIL
        )

    with tempfile.TemporaryDirectory() as temp_dir:
        pdf_path = Path(temp_dir) / "uploaded.pdf"
        pdf_path.write_bytes(content)

        page_limit = (
            MAX_OCR_PDF_PAGES if use_ocr else MAX_PDF_PAGES
        )

        try:
            page_count = await run_in_threadpool(
                pdf_page_count,
                str(pdf_path),
            )
        except ValueError as error:
            # M-13 Build B: only the explicitly specified validation
            # wording is user-safe; anything else from the parser is a
            # server-side surprise and must not reach the client.
            detail = _prd_validation_detail(str(error))

            if detail is None:
                _record_unexpected_prd_failure(
                    http_request,
                    _user,
                    error,
                    400,
                )
                detail = PRD_INVALID_PDF_DETAIL

            raise HTTPException(
                status_code=400,
                detail=detail,
            ) from error

        if page_count > page_limit:
            raise HTTPException(
                status_code=413,
                detail=(
                    f"PDF has {page_count} pages. "
                    f"Maximum is {page_limit}."
                ),
            )

        quotas = [
            ("prd_preview", PRD_RATE_LIMIT, PRD_RATE_WINDOW_SECONDS),
        ]

        if use_ocr:
            quotas.append(
                (
                    "prd_preview_ocr",
                    PRD_OCR_RATE_LIMIT,
                    PRD_RATE_WINDOW_SECONDS,
                )
            )

        # OCR counts against both the PRD and OCR quotas atomically. The
        # quota gate opens a database connection, so it runs on the
        # threadpool like every other blocking section.
        await run_in_threadpool(_enforce_ai_quota, _user, quotas)

        try:
            # Duplicate detection compares the drafts against the committed
            # board, not this worker's cache: cards another connection created
            # or deleted are reflected in ``possible_duplicate`` even when the
            # local mirror is stale. The read opens a database connection, so
            # it runs on the threadpool like every other blocking section.
            # Rows carry the same keys as the previously dumped ``CardRead``
            # models (id, title, description, status, assignee); the Batch B
            # ``assignee_id`` column is deliberately not part of the AI
            # context.
            existing_cards = await run_in_threadpool(
                card_repository.list_cards_for_ai_context
            )

            breakdown = await run_in_threadpool(
                generate_prd_breakdown,
                str(pdf_path),
                use_ocr,
                existing_cards=existing_cards,
            )

        except PdfLimitError as error:
            # M-13 Build B: rebuild the established limit message from
            # the fixed templates; foreign wording falls back to a safe
            # constant and is audited as unexpected.
            detail = _prd_limit_detail(str(error))

            if detail is None:
                _record_unexpected_prd_failure(
                    http_request,
                    _user,
                    error,
                    413,
                )
                detail = PRD_LIMIT_ERROR_DETAIL

            raise HTTPException(
                status_code=413,
                detail=detail,
            ) from error

        except OcrUnavailableError as error:
            raise HTTPException(
                status_code=503,
                detail="OCR service is unavailable.",
            ) from error

        except ValueError as error:
            # M-13 Build B: expected validation wording is allow-listed
            # verbatim; anything else (including pydantic
            # ValidationError text, which carries field paths, inputs and
            # doc URLs) is replaced by the generic safe detail and audited.
            detail = _prd_validation_detail(str(error))

            if detail is None:
                _record_unexpected_prd_failure(
                    http_request,
                    _user,
                    error,
                    422,
                )
                detail = PRD_PROCESSING_ERROR_DETAIL

            raise HTTPException(
                status_code=422,
                detail=detail
            ) from error

        except RuntimeError as error:
            log_security_event(
                "ai.prd.unavailable",
                outcome="failure",
                request=http_request,
                actor=_user,
                status=503,
                error_type="model_failure",
            )
            raise HTTPException(
                status_code=503,
                detail=(
                    "The PRD service is temporarily unavailable. "
                    "Please try again."
                ),
            ) from error

    # B1.1: the endpoint answers with the additive preview contract. The
    # generation result is unchanged; cards simply gain the defaulted
    # ``duplicate_matches`` list until detection starts populating it.
    return BreakdownPreview.model_validate(breakdown.model_dump())


class AssistantMessage(BaseModel):
    message: str = Field(max_length=4000)


class AssistantReply(BaseModel):
    reply: str
    proposal: dict | None = None


@app.post(
    "/assistant/chat",
    response_model=AssistantReply,
    response_model_exclude_none=True,
)
async def assistant_chat(
    http_request: Request,
    payload: AssistantMessage,
    _user: dict = Depends(get_current_user),
):
    if not payload.message.strip():
        raise HTTPException(
            status_code=422,
            detail="Message cannot be empty",
        )

    # The quota gate hits the database; keep it off the event loop like the
    # provider call below it.
    await run_in_threadpool(
        _enforce_ai_quota,
        _user,
        [
            (
                "assistant_chat",
                ASSISTANT_RATE_LIMIT,
                ASSISTANT_RATE_WINDOW_SECONDS,
            )
        ],
    )

    # The board context comes from the database, not this process's cache, so
    # what the assistant answers from and validates proposals against is the
    # committed state, including writes made by other workers. The read opens
    # a database connection, so it runs on the threadpool; the rows carry the
    # same keys the previously dumped ``CardRead`` models produced (the Batch B
    # ``assignee_id`` column is deliberately kept out of the prompt).
    current_cards = await run_in_threadpool(
        card_repository.list_cards_for_ai_context
    )

    try:
        reply, proposal = await run_in_threadpool(
            answer_board_request,
            payload.message,
            current_cards,
            _user["username"],
        )

    except Exception as error:
        log_security_event(
            "ai.assistant.unavailable",
            outcome="failure",
            request=http_request,
            actor=_user,
            status=503,
            error_type="model_failure",
        )
        raise HTTPException(
            status_code=503,
            detail=(
                "The assistant is temporarily unavailable. "
                "Please try again."
            ),
        ) from error

    return AssistantReply(reply=reply, proposal=proposal)

