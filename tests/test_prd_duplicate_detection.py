"""B1.2: advisory duplicate hints for PRD preview.

No model is loaded here: the embedding model and ``similar_cards`` are
replaced by fakes, so the tests cover text composition, the provisional
threshold and the preview wiring only.
"""

import inspect

import embeddings
import prd_service
from schemas import Breakdown, BreakdownPreview, CardDraft, DuplicateMatch


def make_draft(title="Add comments", goal="Users discuss cards."):
    return CardDraft(
        title=title,
        goal=goal,
        acceptance_criteria=["Comments are stored."],
        dependencies=[],
        prd_section="Page 1",
    )


def run_generation(monkeypatch, cards, matches_by_text, existing_cards):
    calls = []

    def fake_similar_cards(text, existing_cards, threshold=0.50):
        calls.append(
            {
                "text": text,
                "existing_cards": existing_cards,
                "threshold": threshold,
            }
        )
        return matches_by_text.get(text, [])

    monkeypatch.setattr(
        prd_service,
        "extract_pdf_sections",
        lambda *args, **kwargs: [
            {"heading": "Page 1", "page": 1, "text": "Source text."}
        ],
    )
    monkeypatch.setattr(
        prd_service,
        "structured_completion",
        lambda **kwargs: Breakdown(cards=cards, ambiguities=[]),
    )
    monkeypatch.setattr(prd_service, "similar_cards", fake_similar_cards)

    result = prd_service.generate_prd_breakdown(
        "ignored.pdf",
        existing_cards=existing_cards,
    )

    return result, calls


# --- embeddings: title + description, Persian preserved -------------------


def test_similar_cards_compares_title_plus_description(monkeypatch):
    seen = {}

    class FakeModel:
        def encode(self, texts, **kwargs):
            seen["texts"] = list(texts)
            return ["query", "first", "second", "third"]

    monkeypatch.setattr(
        embeddings,
        "get_embedding_model",
        lambda: FakeModel(),
    )
    monkeypatch.setattr(
        embeddings.util,
        "cos_sim",
        lambda query, candidates: [[0.90, 0.87, 0.86]],
    )

    matches = embeddings.similar_cards(
        text="Add comments\nUsers discuss cards.",
        existing_cards=[
            {
                "id": 1,
                "title": "Card comments",
                "description": "Users post comments.",
            },
            {
                "id": 2,
                "title": "Card comments",
                "description": "   ",
            },
            {
                "id": 3,
                "title": "Card comments",
            },
        ],
        threshold=0.87,
    )

    assert seen["texts"] == [
        "Add comments\nUsers discuss cards.",
        "Card comments\nUsers post comments.",
        "Card comments",
        "Card comments",
    ]
    # The threshold is inclusive; 0.86 is filtered out.
    assert matches == [
        {"id": 1, "title": "Card comments", "similarity": 0.9},
        {"id": 2, "title": "Card comments", "similarity": 0.87},
    ]


def test_similar_cards_preserves_persian_text(monkeypatch):
    seen = {}

    class FakeModel:
        def encode(self, texts, **kwargs):
            seen["texts"] = list(texts)
            return ["query", "candidate"]

    monkeypatch.setattr(
        embeddings,
        "get_embedding_model",
        lambda: FakeModel(),
    )
    monkeypatch.setattr(
        embeddings.util,
        "cos_sim",
        lambda query, candidates: [[0.95]],
    )

    matches = embeddings.similar_cards(
        text="افزودن نظر\nکاربران زیر کارت نظر بنویسند.",
        existing_cards=[
            {
                "id": 2102,
                "title": "پیاده‌سازی کامنت برای کارت‌ها",
                "description": "ثبت و نمایش نظرهای کاربران زیر هر کارت.",
            }
        ],
    )

    assert seen["texts"] == [
        "افزودن نظر\nکاربران زیر کارت نظر بنویسند.",
        "پیاده‌سازی کامنت برای کارت‌ها\nثبت و نمایش نظرهای کاربران زیر هر کارت.",
    ]
    assert matches == [
        {
            "id": 2102,
            "title": "پیاده‌سازی کامنت برای کارت‌ها",
            "similarity": 0.95,
        }
    ]


def test_similar_cards_keeps_its_signature_and_default_threshold():
    signature = inspect.signature(embeddings.similar_cards)

    assert list(signature.parameters) == ["text", "existing_cards", "threshold"]
    assert signature.parameters["threshold"].default == 0.50


# --- prd_service: query, threshold, advisory wiring -----------------------


def test_draft_query_combines_title_and_goal_with_provisional_threshold(
    monkeypatch,
):
    existing = [{"id": 7, "title": "Existing", "description": "Desc."}]
    result, calls = run_generation(
        monkeypatch,
        [make_draft()],
        matches_by_text={},
        existing_cards=existing,
    )

    assert isinstance(result, BreakdownPreview)
    assert len(calls) == 1
    assert calls[0]["text"] == "Add comments\nUsers discuss cards."
    assert calls[0]["threshold"] == prd_service.PRD_PREVIEW_DUPLICATE_THRESHOLD
    assert calls[0]["threshold"] == 0.87
    assert calls[0]["existing_cards"] == existing


def test_matches_are_attached_and_possible_duplicate_follows_them(monkeypatch):
    matched = make_draft()
    unmatched = make_draft(title="Export cards", goal="Download a CSV.")
    match = {"id": 7, "title": "Existing comments", "similarity": 0.91}

    result, _ = run_generation(
        monkeypatch,
        [matched, unmatched],
        matches_by_text={"Add comments\nUsers discuss cards.": [match]},
        existing_cards=[{"id": 7, "title": "Existing comments"}],
    )

    assert len(result.cards) == 2  # advisory: nothing is filtered out
    first, second = result.cards

    assert first.possible_duplicate is True
    assert first.duplicate_matches == [
        DuplicateMatch(id=7, title="Existing comments", similarity=0.91)
    ]

    assert second.possible_duplicate is False
    assert second.duplicate_matches == []


def test_persian_draft_query_and_match_title_are_preserved(monkeypatch):
    persian_title = "افزودن امکان ثبت نظر روی کارت‌ها"
    persian_goal = "کاربران زیر هر کارت نظر بنویسند و نظرها نمایش داده شوند."
    persian_existing_title = "پیاده‌سازی کامنت برای کارت‌ها"

    result, calls = run_generation(
        monkeypatch,
        [make_draft(title=persian_title, goal=persian_goal)],
        matches_by_text={
            f"{persian_title}\n{persian_goal}": [
                {
                    "id": 2102,
                    "title": persian_existing_title,
                    "similarity": 0.89,
                }
            ]
        },
        existing_cards=[{"id": 2102, "title": persian_existing_title}],
    )

    assert calls[0]["text"] == f"{persian_title}\n{persian_goal}"
    card = result.cards[0]
    assert card.title == persian_title
    assert card.goal == persian_goal
    assert card.possible_duplicate is True
    assert card.duplicate_matches == [
        DuplicateMatch(
            id=2102,
            title=persian_existing_title,
            similarity=0.89,
        )
    ]


def test_missing_existing_cards_still_returns_every_draft(monkeypatch):
    result, calls = run_generation(
        monkeypatch,
        [make_draft(), make_draft(title="Export cards", goal="Download a CSV.")],
        matches_by_text={},
        existing_cards=None,
    )

    assert calls[0]["existing_cards"] == []
    assert len(result.cards) == 2
    assert all(card.possible_duplicate is False for card in result.cards)
    assert all(card.duplicate_matches == [] for card in result.cards)
