from types import SimpleNamespace

import fitz
import pytest

import assistant_service
import prd_service
from schemas import Breakdown, CardDraft


def make_pdf_bytes(page_count=1, text="Test requirement."):
    document = fitz.open()

    for _ in range(page_count):
        page = document.new_page()
        page.insert_text((72, 72), text)

    content = document.tobytes()
    document.close()
    return content


SMALL_PDF = make_pdf_bytes()


def pdf_sections(text="Users must be able to log in."):
    return [{"heading": "Page 1", "page": 1, "text": text}]


def make_breakdown():
    return Breakdown(
        cards=[
            CardDraft(
                title="Build Login",
                goal="Allow users to sign in.",
                acceptance_criteria=["Valid credentials are accepted."],
                dependencies=[],
                prd_section="Page 1",
                possible_duplicate=False,
            )
        ],
        ambiguities=[],
    )


def mock_assistant(monkeypatch):
    calls = []

    def fake_chat_completion(messages, **kwargs):
        calls.append(messages)
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content="ok",
                        tool_calls=[],
                    )
                )
            ]
        )

    monkeypatch.setattr(
        assistant_service,
        "chat_completion",
        fake_chat_completion,
    )
    return calls


def mock_prd(monkeypatch):
    calls = []

    def fake_extract(path, **kwargs):
        return pdf_sections()

    def fake_structured(**kwargs):
        calls.append(kwargs)
        return make_breakdown()

    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        fake_extract,
    )
    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections_ocr",
        fake_extract,
    )
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        fake_structured,
    )
    monkeypatch.setattr(
        prd_service,
        "similar_cards",
        lambda **kwargs: [],
    )
    return calls


def post_prd(client, content=SMALL_PDF, use_ocr=False):
    return client.post(
        "/prd/preview",
        params={"use_ocr": use_ocr},
        files={"file": ("prd.pdf", content, "application/pdf")},
    )


def test_assistant_rate_limit_returns_429_with_retry_after(
    admin_client,
    monkeypatch,
):
    calls = mock_assistant(monkeypatch)

    for _ in range(10):
        assert admin_client.post(
            "/assistant/chat",
            json={"message": "How many cards?"},
        ).status_code == 200

    response = admin_client.post(
        "/assistant/chat",
        json={"message": "How many cards?"},
    )

    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert len(calls) == 10


def test_assistant_rate_limit_is_per_user(
    admin_client,
    member_client,
    monkeypatch,
):
    mock_assistant(monkeypatch)

    for _ in range(10):
        assert admin_client.post(
            "/assistant/chat",
            json={"message": "Hello"},
        ).status_code == 200

    assert admin_client.post(
        "/assistant/chat",
        json={"message": "Hello"},
    ).status_code == 429

    assert member_client.post(
        "/assistant/chat",
        json={"message": "Hello"},
    ).status_code == 200


def test_empty_assistant_messages_do_not_consume_quota(
    admin_client,
    monkeypatch,
):
    calls = mock_assistant(monkeypatch)

    for _ in range(11):
        assert admin_client.post(
            "/assistant/chat",
            json={"message": "   "},
        ).status_code == 422

    for _ in range(10):
        assert admin_client.post(
            "/assistant/chat",
            json={"message": "Hello"},
        ).status_code == 200

    assert len(calls) == 10


def test_prd_preview_rate_limit_returns_429_with_retry_after(
    admin_client,
    monkeypatch,
):
    calls = mock_prd(monkeypatch)

    for _ in range(5):
        assert post_prd(admin_client).status_code == 200

    response = post_prd(admin_client)

    assert response.status_code == 429
    assert int(response.headers["retry-after"]) > 0
    assert len(calls) == 5


def test_ocr_consumes_overall_and_ocr_quotas(
    admin_client,
    monkeypatch,
):
    calls = mock_prd(monkeypatch)

    for _ in range(3):
        assert post_prd(admin_client, use_ocr=True).status_code == 200

    assert post_prd(admin_client, use_ocr=True).status_code == 429

    # Three OCR requests already used three of the five PRD requests.
    assert post_prd(admin_client).status_code == 200
    assert post_prd(admin_client).status_code == 200
    assert post_prd(admin_client).status_code == 429
    assert len(calls) == 5


def test_ocr_is_blocked_when_overall_prd_quota_is_exhausted(
    admin_client,
    monkeypatch,
):
    calls = mock_prd(monkeypatch)

    for _ in range(5):
        assert post_prd(admin_client).status_code == 200

    assert post_prd(admin_client, use_ocr=True).status_code == 429
    assert len(calls) == 5


def test_oversized_ocr_pdf_is_rejected_before_ocr_or_llm(
    admin_client,
    monkeypatch,
):
    calls = mock_prd(monkeypatch)
    ocr_calls = []

    def spy_ocr(path, **kwargs):
        ocr_calls.append(path)
        return pdf_sections()

    monkeypatch.setattr(prd_service, "extract_pdf_sections_ocr", spy_ocr)

    response = post_prd(
        admin_client,
        content=make_pdf_bytes(page_count=21),
        use_ocr=True,
    )

    assert response.status_code == 413
    assert ocr_calls == []
    assert calls == []

    # Rejected validation must not consume any OCR quota.
    for _ in range(3):
        assert post_prd(admin_client, use_ocr=True).status_code == 200

    assert len(ocr_calls) == 3


def test_oversized_text_pdf_is_rejected_before_llm(
    admin_client,
    monkeypatch,
):
    calls = mock_prd(monkeypatch)

    response = post_prd(
        admin_client,
        content=make_pdf_bytes(page_count=51),
    )

    assert response.status_code == 413
    assert calls == []


def test_extracted_text_limit_is_checked_before_llm(
    admin_client,
    monkeypatch,
):
    calls = mock_prd(monkeypatch)

    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda path, **kwargs: pdf_sections("x" * 50_001),
    )

    response = post_prd(admin_client)

    assert response.status_code == 413
    assert calls == []


@pytest.mark.parametrize(
    ("page_count", "use_ocr"),
    [(50, False), (20, True)],
)
def test_pdf_page_limit_boundaries_are_accepted(
    admin_client,
    monkeypatch,
    page_count,
    use_ocr,
):
    mock_prd(monkeypatch)

    response = post_prd(
        admin_client,
        content=make_pdf_bytes(page_count=page_count),
        use_ocr=use_ocr,
    )

    assert response.status_code == 200
