import logging

import fitz
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import importer
import prd_service
from schemas import (
    Breakdown,
    BreakdownPreview,
    CardDraft,
    CardDraftPreview,
    DuplicateMatch,
)


client = TestClient(main_module.app)


def make_pdf_bytes(page_count=1, text="Users must be able to log in."):
    document = fitz.open()

    for _ in range(page_count):
        page = document.new_page()
        page.insert_text((72, 72), text)

    content = document.tobytes()
    document.close()
    return content


PDF_BYTES = make_pdf_bytes()


@pytest.fixture(autouse=True)
def authenticate_admin(admin_token):
    client.headers["Authorization"] = f"Bearer {admin_token}"
    yield
    client.headers.pop("Authorization", None)


@pytest.fixture(autouse=True)
def mock_ai(monkeypatch):
    """Block real LLM and embedding work unless a test overrides it."""

    def fail_llm(*args, **kwargs):
        raise AssertionError("LLM must not be called during this test")

    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        fail_llm,
    )
    monkeypatch.setattr(
        prd_service,
        "similar_cards",
        lambda *args, **kwargs: [],
    )


def pdf_sections():
    return [
        {
            "heading": "Page 1",
            "page": 1,
            "text": "Users must be able to log in.",
        }
    ]


def make_breakdown():
    return Breakdown(
        cards=[
            CardDraft(
                title="Build Login",
                goal="Allow users to sign in.",
                acceptance_criteria=[
                    "Valid credentials are accepted.",
                ],
                dependencies=[],
                prd_section="Page 1",
                possible_duplicate=False,
            )
        ],
        ambiguities=[
            "Session timeout is not specified.",
        ],
    )


def post_pdf(filename="prd.pdf", content=PDF_BYTES, use_ocr=False):
    return client.post(
        "/prd/preview",
        params={"use_ocr": str(use_ocr).lower()},
        files={
            "file": (
                filename,
                content,
                "application/pdf",
            )
        },
    )


def test_successful_pdf_preview_with_mocked_ai(monkeypatch):
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: pdf_sections(),
    )
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        lambda **kwargs: make_breakdown(),
    )

    response = post_pdf()

    assert response.status_code == 200

    body = response.json()
    assert body["ambiguities"] == [
        "Session timeout is not specified.",
    ]
    assert body["cards"] == [
        {
            "title": "Build Login",
            "goal": "Allow users to sign in.",
            "acceptance_criteria": [
                "Valid credentials are accepted.",
            ],
            "dependencies": [],
            "prd_section": "Page 1",
            "possible_duplicate": False,
            "duplicate_matches": [],
        }
    ]

    assert client.get("/cards").json() == []


# B1.1: the preview response is additive only. Cards keep every legacy field
# and gain a defaulted ``duplicate_matches`` list; the generation models used
# for the LLM prompt are untouched.


def test_preview_keeps_legacy_fields_and_defaults_duplicate_matches(monkeypatch):
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: pdf_sections(),
    )
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        lambda **kwargs: Breakdown(
            cards=[
                CardDraft(
                    title="Build Login",
                    goal="Allow users to sign in.",
                    acceptance_criteria=["Valid credentials are accepted."],
                    dependencies=[],
                    prd_section="Page 1",
                    possible_duplicate=True,
                )
            ],
            ambiguities=[],
        ),
    )

    response = post_pdf()

    assert response.status_code == 200
    card = response.json()["cards"][0]
    assert set(card) == {
        "title",
        "goal",
        "acceptance_criteria",
        "dependencies",
        "prd_section",
        "possible_duplicate",
        "duplicate_matches",
    }
    assert card["possible_duplicate"] is False
    assert card["duplicate_matches"] == []


def test_preview_models_serialize_duplicate_matches():
    preview = BreakdownPreview.model_validate(
        {
            "cards": [
                {
                    "title": "Build Login",
                    "goal": "Allow users to sign in.",
                    "acceptance_criteria": ["Valid credentials are accepted."],
                    "dependencies": [],
                    "prd_section": "Page 1",
                    "possible_duplicate": True,
                    "duplicate_matches": [
                        {
                            "id": 42,
                            "title": "Existing login screen",
                            "similarity": 0.87,
                        }
                    ],
                }
            ],
            "ambiguities": [],
        }
    )

    match = preview.cards[0].duplicate_matches[0]
    assert (match.id, match.title, match.similarity) == (
        42,
        "Existing login screen",
        0.87,
    )
    assert preview.cards[0].possible_duplicate is True
    dumped = preview.model_dump()
    assert dumped["cards"][0]["possible_duplicate"] is True
    assert dumped["cards"][0]["duplicate_matches"] == [
        {
            "id": 42,
            "title": "Existing login screen",
            "similarity": 0.87,
        }
    ]


def test_preview_models_leave_the_generation_schema_unchanged():
    generation_fields = CardDraft.model_json_schema()["properties"]
    preview_fields = CardDraftPreview.model_json_schema()["properties"]

    assert "duplicate_matches" not in generation_fields
    assert "duplicate_matches" not in Breakdown.model_json_schema()["properties"]
    assert "duplicate_matches" in preview_fields

    defaulted = CardDraftPreview(
        title="Build Login",
        goal="Allow users to sign in.",
        acceptance_criteria=["Valid credentials are accepted."],
        dependencies=[],
        prd_section="Page 1",
    )
    assert defaulted.possible_duplicate is False
    assert defaulted.duplicate_matches == []


def test_duplicate_match_id_is_optional():
    match = DuplicateMatch(title="Existing card", similarity=0.5)

    assert match.id is None
    assert match.model_dump() == {
        "id": None,
        "title": "Existing card",
        "similarity": 0.5,
    }


def test_preview_returns_advisory_duplicate_matches(monkeypatch):
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: pdf_sections(),
    )
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        lambda **kwargs: make_breakdown(),
    )
    monkeypatch.setattr(
        prd_service,
        "similar_cards",
        lambda *args, **kwargs: [
            {
                "id": 7,
                "title": "Existing login screen",
                "similarity": 0.91,
            }
        ],
    )

    response = post_pdf()

    assert response.status_code == 200
    cards = response.json()["cards"]

    # Advisory only: the draft is still returned, with the match attached.
    assert len(cards) == 1
    card = cards[0]
    assert card["possible_duplicate"] is True
    assert card["duplicate_matches"] == [
        {
            "id": 7,
            "title": "Existing login screen",
            "similarity": 0.91,
        }
    ]
    assert client.get("/cards").json() == []


def test_non_pdf_upload_is_rejected():
    response = post_pdf(
        filename="notes.txt",
        content=b"this is not a pdf",
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Please upload a PDF file."
    }


def test_invalid_pdf_content_is_rejected():
    response = post_pdf(
        filename="fake.pdf",
        content=b"this is not a pdf",
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Invalid PDF file."
    }


def test_empty_pdf_upload_is_rejected():
    response = post_pdf(
        filename="empty.pdf",
        content=b"",
    )

    assert response.status_code == 400
    assert response.json() == {
        "detail": "Invalid PDF file."
    }


def test_unreadable_pdf_returns_422(monkeypatch):
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: [],
    )

    response = post_pdf()

    assert response.status_code == 422
    assert response.json() == {
        "detail": "No readable sections found in PDF"
    }


def test_oversized_pdf_is_rejected():
    oversized = b"%PDF-" + b"0" * (10 * 1024 * 1024)

    response = post_pdf(
        filename="large.pdf",
        content=oversized,
    )

    assert response.status_code == 413
    assert response.json() == {
        "detail": "PDF is too large. Maximum size is 10 MB."
    }


def test_invalid_generated_drafts_return_422(monkeypatch):
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: pdf_sections(),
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

    response = post_pdf()

    # M-13 Build B: the 422 status is preserved, but the raw pydantic
    # validation text (field paths like "cards.0", inputs and doc URLs)
    # is replaced by the fixed user-safe detail.
    assert response.status_code == 422
    assert response.json() == {
        "detail": main_module.PRD_PROCESSING_ERROR_DETAIL
    }
    assert "cards.0" not in response.text
    assert "pydantic" not in response.text.lower()
    assert client.get("/cards").json() == []


def test_preview_does_not_create_board_cards(monkeypatch):
    existing = client.post(
        "/cards",
        json={
            "title": "Existing card",
            "description": "Must remain the only card",
        },
    ).json()

    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: pdf_sections(),
    )
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        lambda **kwargs: Breakdown(
            cards=[
                CardDraft(
                    title="Suggested card one",
                    goal="First suggested goal.",
                    acceptance_criteria=["First criterion."],
                    dependencies=[],
                    prd_section="Page 1",
                    possible_duplicate=False,
                ),
                CardDraft(
                    title="Suggested card two",
                    goal="Second suggested goal.",
                    acceptance_criteria=["Second criterion."],
                    dependencies=[],
                    prd_section="Page 1",
                    possible_duplicate=False,
                ),
            ],
            ambiguities=[],
        ),
    )

    before = client.get("/cards").json()
    response = post_pdf()
    after = client.get("/cards").json()

    assert response.status_code == 200
    assert after == before
    assert [card["id"] for card in after] == [existing["id"]]


def test_corrupted_pdf_returns_safe_400():
    response = post_pdf(
        filename="corrupt.pdf",
        content=b"%PDF-1.4\nthis is not a real pdf body",
    )

    assert response.status_code in (400, 422)
    detail = response.json()["detail"]
    assert detail in {
        "Invalid PDF file.",
        "No readable sections found in PDF",
    }
    assert "Traceback" not in detail
    assert "corrupt.pdf" not in detail


def test_missing_ocr_binary_returns_503(monkeypatch, tmp_path):
    missing = tmp_path / "missing-tesseract"
    monkeypatch.setenv("TESSERACT_CMD", str(missing))

    response = post_pdf(use_ocr=True)

    assert response.status_code == 503
    assert response.json() == {
        "detail": "OCR service is unavailable."
    }
    assert str(missing) not in response.text


def test_working_ocr_uses_mocked_tesseract(monkeypatch):
    calls = []

    class Result:
        stdout = "Users must be able to log in."

    def fake_run(args, **kwargs):
        calls.append(args)
        return Result()

    monkeypatch.setenv("TESSERACT_CMD", "mocked-tesseract")
    monkeypatch.setattr(
        importer,
        "_resolve_tesseract",
        lambda: "mocked-tesseract",
    )
    monkeypatch.setattr(importer.subprocess, "run", fake_run)
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        lambda **kwargs: make_breakdown(),
    )

    response = post_pdf(use_ocr=True)

    assert response.status_code == 200
    assert len(calls) == 1
    assert "fas" in calls[0]
    assert response.json()["cards"][0]["title"] == "Build Login"


def test_ocr_without_text_returns_422(monkeypatch):
    class Result:
        stdout = ""

    monkeypatch.setattr(
        importer,
        "_resolve_tesseract",
        lambda: "mocked-tesseract",
    )
    monkeypatch.setattr(
        importer.subprocess,
        "run",
        lambda *args, **kwargs: Result(),
    )

    response = post_pdf(use_ocr=True)

    assert response.status_code == 422
    assert response.json() == {
        "detail": "OCR could not extract text from PDF"
    }


# N-2 regression tests: a model failure must surface as a generic 503, must
# never disclose internal details, and must be audited exactly once.

N2_SECRET = "sk-live-n2-do-not-disclose"
N2_DOCUMENT_TEXT = "Users must be able to log in."
PRD_UNAVAILABLE_DETAIL = (
    "The PRD service is temporarily unavailable. Please try again."
)


def post_pdf_as(target_client, filename="prd.pdf", content=PDF_BYTES,
                use_ocr=False):
    return target_client.post(
        "/prd/preview",
        params={"use_ocr": str(use_ocr).lower()},
        files={
            "file": (
                filename,
                content,
                "application/pdf",
            )
        },
    )


def unhandled_exceptions_as_responses(admin_token):
    """Return a client that reports an unhandled 500 as a response."""

    test_client = TestClient(
        main_module.app,
        raise_server_exceptions=False,
    )
    test_client.headers["Authorization"] = f"Bearer {admin_token}"
    return test_client


def fail_model_with_leaky_message(monkeypatch):
    """Make the model call fail with secrets and document text inside."""

    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: pdf_sections(),
    )

    def fail_structured_completion(**kwargs):
        raise RuntimeError(
            "All configured models failed:\n"
            f"model-a: 401 invalid_api_key={N2_SECRET} "
            f"while reading <prd_document>{N2_DOCUMENT_TEXT}</prd_document>"
        )

    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        fail_structured_completion,
    )


def audit_payloads(caplog, event=None):
    payloads = [
        record.security
        for record in caplog.records
        if getattr(record, "security", None) is not None
    ]

    if event is not None:
        payloads = [
            payload for payload in payloads
            if payload["event"] == event
        ]

    return payloads


def test_prd_model_failure_returns_generic_503(monkeypatch, admin_token):
    fail_model_with_leaky_message(monkeypatch)
    test_client = unhandled_exceptions_as_responses(admin_token)

    before = test_client.get("/cards").json()
    response = post_pdf_as(test_client)

    assert response.status_code == 503
    assert response.json() == {"detail": PRD_UNAVAILABLE_DETAIL}

    body = response.text
    assert N2_SECRET not in body
    assert N2_DOCUMENT_TEXT not in body
    assert "All configured models failed" not in body
    assert "invalid_api_key" not in body
    assert "RuntimeError" not in body
    assert "Traceback" not in body

    assert test_client.get("/cards").json() == before == []


def test_prd_model_failure_is_logged_once_without_details(
    monkeypatch,
    admin_token,
    seeded_users,
    caplog,
):
    caplog.set_level(logging.DEBUG, logger="cards.security")
    fail_model_with_leaky_message(monkeypatch)
    test_client = unhandled_exceptions_as_responses(admin_token)

    response = post_pdf_as(test_client)

    assert response.status_code == 503

    events = audit_payloads(caplog, "ai.prd.unavailable")
    assert len(events) == 1

    event = events[0]
    assert event["outcome"] == "failure"
    assert event["status"] == 503
    assert event["route"] == "/prd/preview"
    assert event["method"] == "POST"
    assert event["actor_id"] == seeded_users["admin"]["id"]

    text = caplog.text
    assert N2_SECRET not in text
    assert N2_DOCUMENT_TEXT not in text
    assert "All configured models failed" not in text
    assert "invalid_api_key" not in text
    assert "Traceback" not in text


def test_ocr_unavailable_503_detail_is_unchanged(monkeypatch, tmp_path):
    """Guard the except-order change: OCR keeps its specific message."""

    missing = tmp_path / "missing-tesseract"
    monkeypatch.setenv("TESSERACT_CMD", str(missing))

    response = post_pdf(use_ocr=True)

    assert response.status_code == 503
    assert response.json() == {
        "detail": "OCR service is unavailable."
    }
    assert response.json()["detail"] != PRD_UNAVAILABLE_DETAIL
