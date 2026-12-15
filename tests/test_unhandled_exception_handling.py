"""M-13 Build A: unhandled exceptions fail closed.

``architecture.md`` §9 and the A10 row of §12 recorded that an unexpected
exception (a SQLite ``OperationalError``, a missing ``GROQ_API_KEY`` on
``/prd/preview``) unwound the middleware stack and reached the client as a
bare Starlette 500: no security headers, no audit event, and no traceback in
the application log. The catch-all handler registered in
``app.main.create_app`` must now return one fixed generic JSON 500 carrying
the security headers (including the production CSP), log the full traceback
internally, and emit exactly one sanitized audit event — while every already
handled error keeps its existing contract.
"""

import logging
import sqlite3

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.cards import repository as card_repository
from app.main import (
    INTERNAL_ERROR_DETAIL,
    PRODUCTION_CONTENT_SECURITY_POLICY,
    SECURITY_HEADERS,
    create_app,
)


LEAK_PATH = "/srv/private/db/cards-prod.db"
LEAK_SQL = "SELECT * FROM cards WHERE assignee='victim'"
LEAK_MESSAGE = f"database is locked (I/O failed for {LEAK_PATH}: {LEAK_SQL})"


def unhandled_as_response_client(admin_token):
    """Client on the real app that returns the server error as a response."""

    client = TestClient(
        main_module.app,
        raise_server_exceptions=False,
    )
    client.headers["Authorization"] = f"Bearer {admin_token}"
    return client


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


def fail_list_queries(*args, **kwargs):
    raise sqlite3.OperationalError(LEAK_MESSAGE)


def break_cards_queries(monkeypatch):
    # The route reads the board through repository.list_cards(), so this is
    # the unexpected database failure from architecture.md §9: it escapes
    # every except clause in the request path.
    monkeypatch.setattr(card_repository, "execute_sql", fail_list_queries)


def test_unexpected_database_error_returns_generic_sanitized_500(
    admin_token,
    seeded_users,
    monkeypatch,
):
    break_cards_queries(monkeypatch)
    client = unhandled_as_response_client(admin_token)

    response = client.get("/cards")

    assert response.status_code == 500
    assert response.json() == {"detail": INTERNAL_ERROR_DETAIL}

    body = response.text
    for leak in (
        LEAK_MESSAGE,
        LEAK_PATH,
        LEAK_SQL,
        "OperationalError",
        "Traceback",
    ):
        assert leak not in body

    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value


def test_missing_configuration_error_on_prd_preview_returns_generic_500(
    admin_token,
    seeded_users,
    monkeypatch,
):
    # Reproduces the documented repro: /prd/preview catches PdfLimitError,
    # OcrUnavailableError, ValueError and RuntimeError, but a KeyError for a
    # missing GROQ_API_KEY reaches the application boundary unchanged.
    monkeypatch.setattr(main_module, "pdf_page_count", lambda path: 1)

    def missing_key(*args, **kwargs):
        raise KeyError("GROQ_API_KEY")

    monkeypatch.setattr(main_module, "generate_prd_breakdown", missing_key)
    client = unhandled_as_response_client(admin_token)

    response = client.post(
        "/prd/preview",
        params={"use_ocr": "false"},
        files={"file": ("prd.pdf", b"%PDF-1.4 minimal", "application/pdf")},
    )

    assert response.status_code == 500
    assert response.json() == {"detail": INTERNAL_ERROR_DETAIL}

    body = response.text
    assert "GROQ_API_KEY" not in body
    assert "KeyError" not in body
    assert "Traceback" not in body

    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value


def _exploding_app(environment):
    application = create_app(environment)

    @application.get("/boom")
    async def boom():
        raise RuntimeError(LEAK_MESSAGE)

    return application


def test_production_unhandled_500_carries_every_security_header():
    client = TestClient(
        _exploding_app("production"),
        raise_server_exceptions=False,
    )

    response = client.get("/boom")

    assert response.status_code == 500
    assert response.json() == {"detail": INTERNAL_ERROR_DETAIL}

    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value
    assert (
        response.headers["Content-Security-Policy"]
        == PRODUCTION_CONTENT_SECURITY_POLICY
    )
    assert LEAK_MESSAGE not in response.text


@pytest.mark.parametrize("environment", ["development", "test"])
def test_non_production_unhandled_500_omits_csp_but_keeps_headers(
    environment,
):
    client = TestClient(
        _exploding_app(environment),
        raise_server_exceptions=False,
    )

    response = client.get("/boom")

    assert response.status_code == 500
    assert "Content-Security-Policy" not in response.headers

    for header, value in SECURITY_HEADERS.items():
        assert response.headers[header] == value


def test_unhandled_exception_emits_exactly_one_sanitized_audit_event(
    admin_token,
    seeded_users,
    monkeypatch,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    break_cards_queries(monkeypatch)
    client = unhandled_as_response_client(admin_token)

    assert client.get("/cards").status_code == 500

    events = audit_events(caplog, "request.unhandled_error")

    assert len(events) == 1
    event = events[0]
    assert event["outcome"] == "failure"
    assert event["status"] == 500
    assert event["method"] == "GET"
    assert event["route"] == "/cards"
    assert event["client"] == "testclient"
    # Only the exception type name is recorded; the actor identity is not
    # resolvable at the application boundary, so it stays null.
    assert event["error_type"] == "OperationalError"
    assert event["actor_id"] is None

    # The audit stream never carries the exception message or a traceback.
    text = audit_record_text(caplog)
    assert LEAK_MESSAGE not in text
    assert LEAK_PATH not in text
    assert LEAK_SQL not in text
    assert "Traceback" not in text


def test_unhandled_exception_logs_full_traceback_internally(
    admin_token,
    seeded_users,
    monkeypatch,
    caplog,
):
    caplog.set_level(logging.DEBUG)
    break_cards_queries(monkeypatch)
    client = unhandled_as_response_client(admin_token)

    assert client.get("/cards").status_code == 500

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
    assert "sqlite3.OperationalError" in formatted
    # The full detail stays in the internal log: that is exactly where the
    # sanitized client body and audit payload refuse to carry it.
    assert LEAK_MESSAGE in formatted


def test_handled_errors_keep_contracts_and_are_not_audited_as_unhandled(
    admin_token,
    seeded_users,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    client = unhandled_as_response_client(admin_token)

    card_id = client.post(
        "/cards",
        json={"title": "Lifecycle card"},
    ).json()["id"]

    missing = client.get("/cards/999999")
    assert missing.status_code == 404
    assert missing.json() == {"detail": "Card not found"}

    invalid = client.post("/cards", json={"title": ""})
    assert invalid.status_code == 422

    conflict = client.patch(
        f"/cards/{card_id}",
        json={"status": "done"},
    )
    assert conflict.status_code == 409
    assert conflict.json() == {"detail": "Illegal card status transition"}

    anonymous = TestClient(main_module.app)
    assert anonymous.get("/cards").status_code == 401

    assert audit_events(caplog, "request.unhandled_error") == []
    # The board is still healthy: nothing poisoned the application state.
    assert [card["id"] for card in client.get("/cards").json()] == [card_id]
