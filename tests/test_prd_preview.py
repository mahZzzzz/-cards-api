import fitz
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import importer
import prd_service
from schemas import Breakdown, CardDraft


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

    assert response.status_code == 422
    assert "cards.0" in response.json()["detail"]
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
