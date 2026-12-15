"""M-13 Build B: PRD Preview error responses never echo exception text.

``architecture.md`` §9 and §13 recorded that three ``/prd/preview`` handlers in
``app/main.py`` returned ``detail=str(error)``: the ``pdf_page_count``
``ValueError``, the ``PdfLimitError`` and the breakdown ``ValueError``. Every
message raised inside those calls — parser internals, pydantic validation text
with field paths, database paths or provider credentials echoed by a dependency
— reached the client unchanged. The handlers must now answer only with fixed,
explicitly specified user-safe messages: established validation strings stay
byte-identical, expected PDF validation errors stay distinct from unexpected
processing failures, statuses keep their codes, and an unexpected failure is
audited exactly once under the M-13 Build A conventions.
"""

import logging

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import prd_service
from app.main import (
    INTERNAL_ERROR_DETAIL,
    PRD_INVALID_PDF_DETAIL,
    PRD_LIMIT_ERROR_DETAIL,
    PRD_PROCESSING_ERROR_DETAIL,
    SECURITY_HEADERS,
)
from importer import PdfLimitError
from schemas import Breakdown


LEAK_PATH = "/srv/private/db/cards-prod.db"
LEAK_SQL = "SELECT * FROM cards WHERE assignee='victim'"
LEAK_SECRET = "sk-live-m13b-do-not-disclose"
LEAK_MESSAGE = (
    f"parser aborted for {LEAK_PATH}: {LEAK_SQL} (key={LEAK_SECRET})"
)

PDF_BODY = b"%PDF-1.4 minimal"


@pytest.fixture
def prd_client(admin_token, seeded_users):
    """A client that reports server errors as responses, as admin."""

    client = TestClient(
        main_module.app,
        raise_server_exceptions=False,
    )
    client.headers["Authorization"] = f"Bearer {admin_token}"
    return client


def post_pdf(client, content=PDF_BODY, filename="prd.pdf"):
    return client.post(
        "/prd/preview",
        params={"use_ocr": "false"},
        files={"file": (filename, content, "application/pdf")},
    )


def audit_events(caplog, event):
    return [
        record.security
        for record in caplog.records
        if getattr(record, "security", None) is not None
        and record.security["event"] == event
    ]


def audit_record_text(caplog):
    """Text of the audit stream only, never the internal traceback log."""

    return "\n".join(
        record.getMessage()
        for record in caplog.records
        if getattr(record, "security", None) is not None
    )


def pass_page_count(monkeypatch, pages=1):
    monkeypatch.setattr(main_module, "pdf_page_count", lambda path: pages)


def fail_breakdown(monkeypatch, error):
    """Make the breakdown call raise the given error (post-quota gate)."""

    def raiser(*args, **kwargs):
        raise error

    monkeypatch.setattr(main_module, "generate_prd_breakdown", raiser)


def assert_body_is_clean(response, *extra_fragments):
    """No exception wording, SQL, paths or credentials in the client body."""

    body = response.text

    assert LEAK_MESSAGE not in body
    assert LEAK_PATH not in body
    assert LEAK_SQL not in body
    assert LEAK_SECRET not in body
    assert "Traceback" not in body

    for fragment in extra_fragments:
        assert fragment not in body


# ---------------------------------------------------------------------------
# Leak reproduction: each of the three str(error) paths must be sanitized.
# ---------------------------------------------------------------------------


def test_page_count_value_error_is_not_echoed(
    prd_client,
    monkeypatch,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")

    def leaky_page_count(path):
        raise ValueError(LEAK_MESSAGE)

    monkeypatch.setattr(main_module, "pdf_page_count", leaky_page_count)

    response = post_pdf(prd_client)

    assert response.status_code == 400
    assert response.json() == {"detail": PRD_INVALID_PDF_DETAIL}
    assert_body_is_clean(response, "ValueError")

    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value


def test_unexpected_pdf_limit_error_is_not_echoed(
    prd_client,
    monkeypatch,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    pass_page_count(monkeypatch)
    fail_breakdown(monkeypatch, PdfLimitError(LEAK_MESSAGE))

    response = post_pdf(prd_client)

    assert response.status_code == 413
    assert response.json() == {"detail": PRD_LIMIT_ERROR_DETAIL}
    assert_body_is_clean(response, "PdfLimitError")


def test_breakdown_value_error_is_not_echoed(
    prd_client,
    monkeypatch,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    pass_page_count(monkeypatch)
    fail_breakdown(monkeypatch, ValueError(LEAK_MESSAGE))

    response = post_pdf(prd_client)

    assert response.status_code == 422
    assert response.json() == {"detail": PRD_PROCESSING_ERROR_DETAIL}
    assert_body_is_clean(response, "ValueError")

    # The generic 422 stays distinct from the 500 and the 503 bodies.
    assert response.json()["detail"] != INTERNAL_ERROR_DETAIL
    assert response.json()["detail"] != (
        "The PRD service is temporarily unavailable. Please try again."
    )


def test_invalid_draft_validation_error_is_not_echoed(
    prd_client,
    monkeypatch,
    caplog,
):
    """Pydantic ValidationError text (field paths, inputs, doc URLs) leaks."""

    caplog.set_level(logging.DEBUG, logger="cards.security")
    pass_page_count(monkeypatch)
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: [
            {"heading": "Page 1", "page": 1, "text": "Some requirement."}
        ],
    )

    def invalid_structured_completion(**kwargs):
        return Breakdown.model_validate({
            "cards": [
                {
                    "title": "",
                    "goal": "",
                    "acceptance_criteria": [],
                    "dependencies": [],
                    "prd_section": "",
                }
            ],
            "ambiguities": [],
        })

    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        invalid_structured_completion,
    )

    response = post_pdf(prd_client)

    assert response.status_code == 422
    assert response.json() == {"detail": PRD_PROCESSING_ERROR_DETAIL}

    body = response.text
    assert "cards.0" not in body
    assert "pydantic" not in body.lower()
    assert "validation error" not in body.lower()
    assert "Traceback" not in body


# ---------------------------------------------------------------------------
# Established contracts: explicit validation strings and limit messages stay
# byte-identical, and they are expected user errors, not audit events.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "Only PDF files are supported",
        "Invalid PDF file.",
        "Password-protected PDF is not supported",
        "No extractable text found. This PDF may require OCR.",
        "OCR could not extract text from PDF",
        "No readable sections found in PDF",
        "No draft cards were generated from the PRD",
    ],
)
def test_explicit_pdf_validation_messages_are_preserved(
    prd_client,
    monkeypatch,
    caplog,
    message,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    pass_page_count(monkeypatch)
    fail_breakdown(monkeypatch, ValueError(message))

    response = post_pdf(prd_client)

    assert response.status_code == 422
    assert response.json() == {"detail": message}

    # Expected validation errors are user errors: they are not audited as
    # unexpected failures and never reach the catch-all handler.
    assert audit_events(caplog, "ai.prd.unexpected_failure") == []
    assert audit_events(caplog, "request.unhandled_error") == []


@pytest.mark.parametrize(
    "message",
    [
        "PDF has 87 pages. Maximum is 50.",
        "PDF text exceeds the 50,000-character limit.",
    ],
)
def test_established_pdf_limit_messages_are_preserved(
    prd_client,
    monkeypatch,
    caplog,
    message,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    pass_page_count(monkeypatch)
    fail_breakdown(monkeypatch, PdfLimitError(message))

    response = post_pdf(prd_client)

    assert response.status_code == 413
    assert response.json() == {"detail": message}
    assert audit_events(caplog, "ai.prd.unexpected_failure") == []


def test_corrupted_pdf_still_returns_the_established_400_detail(
    prd_client,
    caplog,
):
    """The real parser failure keeps its explicit message, unaudited."""

    caplog.set_level(logging.DEBUG, logger="cards.security")

    response = post_pdf(
        prd_client,
        content=b"%PDF-1.4\nthis is not a real pdf body",
    )

    assert response.status_code in (400, 422)
    assert response.json()["detail"] in {
        PRD_INVALID_PDF_DETAIL,
        "No readable sections found in PDF",
    }
    assert audit_events(caplog, "ai.prd.unexpected_failure") == []


# ---------------------------------------------------------------------------
# Build A conventions: one sanitized audit event, internal traceback only.
# ---------------------------------------------------------------------------


def test_unexpected_breakdown_failure_is_audited_exactly_once(
    prd_client,
    monkeypatch,
    seeded_users,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    pass_page_count(monkeypatch)
    fail_breakdown(monkeypatch, ValueError(LEAK_MESSAGE))

    assert post_pdf(prd_client).status_code == 422

    events = audit_events(caplog, "ai.prd.unexpected_failure")
    assert len(events) == 1

    event = events[0]
    assert event["outcome"] == "failure"
    assert event["status"] == 422
    assert event["route"] == "/prd/preview"
    assert event["method"] == "POST"
    assert event["actor_id"] == seeded_users["admin"]["id"]
    assert event["error_type"] == "ValueError"

    # Exactly one event: the sanitized HTTPException never reaches the
    # Build A catch-all, so nothing is double-audited.
    assert audit_events(caplog, "request.unhandled_error") == []

    # The audit stream carries only the type name, never the message.
    text = audit_record_text(caplog)
    assert LEAK_MESSAGE not in text
    assert LEAK_PATH not in text
    assert LEAK_SQL not in text
    assert LEAK_SECRET not in text
    assert "Traceback" not in text


def test_unexpected_breakdown_failure_keeps_traceback_internal(
    prd_client,
    monkeypatch,
    caplog,
):
    caplog.set_level(logging.DEBUG)
    pass_page_count(monkeypatch)
    fail_breakdown(monkeypatch, ValueError(LEAK_MESSAGE))

    assert post_pdf(prd_client).status_code == 422

    error_records = [
        record
        for record in caplog.records
        if record.name == "app.main"
        and record.levelno == logging.ERROR
        and record.exc_info
    ]

    assert len(error_records) == 1
    assert error_records[0].exc_info[1].args[0] == LEAK_MESSAGE

    formatted = logging.Formatter().format(error_records[0])
    assert "Traceback (most recent call last)" in formatted
    assert LEAK_MESSAGE in formatted


def test_expected_validation_paths_emit_no_new_audit_events(
    prd_client,
    caplog,
):
    """Preserved user-error paths stay silent, like every other 4xx."""

    caplog.set_level(logging.DEBUG, logger="cards.security")

    response = post_pdf(prd_client, filename="notes.txt")

    assert response.status_code == 400
    assert response.json() == {"detail": "Please upload a PDF file."}
    assert audit_events(caplog, "ai.prd.unexpected_failure") == []
    assert audit_events(caplog, "request.unhandled_error") == []
