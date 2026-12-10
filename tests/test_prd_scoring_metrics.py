"""Tests for the Phase 4 reliability metrics added to the PRD scorer.

``language_fidelity`` reports whether a draft uses the script the PRD uses.
``atomicity`` reports how often one card carries more than one requirement.
Both are additive: every pre-existing score key keeps its name and meaning.
"""

import pytest

from evals import prd_scoring


def card(title, goal, criteria, prd_section="Page 1"):
    return {
        "title": title,
        "goal": goal,
        "acceptance_criteria": list(criteria),
        "dependencies": [],
        "prd_section": prd_section,
        "possible_duplicate": False,
    }


def english_case():
    return {
        "id": "PRD-TEST-EN",
        "language": "en",
        "category": "multi_requirement",
        "requirements": [
            {
                "id": "R1",
                "summary": "Register with email",
                "must_have": True,
                "pages": [1],
                "keyword_groups": [["register"], ["email"]],
            },
            {
                "id": "R2",
                "summary": "Admins delete cards",
                "must_have": True,
                "pages": [1],
                "keyword_groups": [["delete"], ["admin"]],
            },
        ],
    }


def persian_case():
    return {
        "id": "PRD-TEST-FA",
        "language": "fa",
        "category": "single_requirement",
        "requirements": [
            {
                "id": "R1",
                "summary": "Email notification for card assignment",
                "must_have": True,
                "pages": [2],
                "keyword_groups": [["اعلان"], ["تخصیص"]],
            }
        ],
    }


def register_card():
    return card("Register users", "Allow sign up", ["Users can register with email."])


def delete_card():
    return card("Delete cards", "Admins remove cards", ["Admins can delete a card."])


def merged_card():
    return card(
        "Register and delete",
        "Accounts and removal",
        ["Users can register with email.", "Admins can delete a card."],
    )


# ---------------------------------------------------------------------------
# language_fidelity
# ---------------------------------------------------------------------------


def test_language_fidelity_is_full_for_a_matching_script():
    result = prd_scoring.score_language_fidelity(
        english_case(),
        [register_card()],
    )

    assert result["expected_language"] == "en"
    assert result["cards"] == 1
    assert result["score"] == pytest.approx(1.0)


def test_language_fidelity_is_zero_for_a_cross_language_draft():
    result = prd_scoring.score_language_fidelity(
        persian_case(),
        [register_card()],
    )

    assert result["expected_language"] == "fa"
    assert result["score"] == pytest.approx(0.0)
    assert result["card_scores"][0]["persian_letters"] == 0


def test_language_fidelity_is_full_for_a_persian_draft_of_a_persian_case():
    result = prd_scoring.score_language_fidelity(
        persian_case(),
        [card("اعلان تخصیص", "اطلاع دادن", ["اعلان ایمیلی ارسال شود."])],
    )

    assert result["score"] == pytest.approx(1.0)


def test_language_fidelity_is_undefined_without_letters():
    result = prd_scoring.score_language_fidelity(
        english_case(),
        [card("123", "404", ["500"])],
    )

    assert result["cards"] == 1
    assert result["score"] is None


def test_language_fidelity_is_undefined_without_cards():
    result = prd_scoring.score_language_fidelity(english_case(), [])

    assert result["cards"] == 0
    assert result["score"] is None


# ---------------------------------------------------------------------------
# atomicity
# ---------------------------------------------------------------------------


def test_atomicity_accepts_one_requirement_per_card():
    result = prd_scoring.score_atomicity(
        english_case(),
        [register_card(), delete_card()],
    )

    assert result["merged_cards"] == []
    assert result["max_requirements_per_card"] == 1
    assert result["score"] == pytest.approx(1.0)


def test_atomicity_flags_a_merged_card():
    result = prd_scoring.score_atomicity(
        english_case(),
        [merged_card()],
    )

    assert len(result["merged_cards"]) == 1
    assert result["merged_cards"][0]["card_index"] == 0
    assert result["merged_cards"][0]["requirement_ids"] == ["R1", "R2"]
    assert result["max_requirements_per_card"] == 2
    assert result["score"] == pytest.approx(0.0)


def test_atomicity_ignores_optional_requirements():
    case = english_case()
    case["requirements"][1]["must_have"] = False

    result = prd_scoring.score_atomicity(case, [merged_card()])

    assert result["merged_cards"] == []
    assert result["score"] == pytest.approx(1.0)


def test_atomicity_is_undefined_without_cards():
    result = prd_scoring.score_atomicity(english_case(), [])

    assert result["cards"] == 0
    assert result["score"] is None


# ---------------------------------------------------------------------------
# Integration with score_case and summarize_scores
# ---------------------------------------------------------------------------


def test_score_case_keeps_existing_keys_and_adds_the_new_metrics():
    result = prd_scoring.score_case(
        english_case(),
        {"cards": [register_card()], "ambiguities": []},
    )

    assert set(result) == {
        "case_id",
        "language",
        "category",
        "schema",
        "card_count",
        "requirement_coverage",
        "testability",
        "page_attribution",
        "ambiguity",
        "language_fidelity",
        "atomicity",
    }
    assert result["language_fidelity"]["score"] == pytest.approx(1.0)
    assert result["atomicity"]["score"] == pytest.approx(1.0)


def test_summarize_scores_keeps_existing_keys_and_averages_the_new_metrics():
    case = english_case()
    good = prd_scoring.score_case(
        case,
        {"cards": [register_card(), delete_card()], "ambiguities": []},
    )
    merged = prd_scoring.score_case(
        case,
        {"cards": [merged_card()], "ambiguities": []},
    )

    summary = prd_scoring.summarize_scores([good, merged])

    assert "language_fidelity" in summary
    assert "atomicity" in summary
    assert summary["language_fidelity"] == pytest.approx(1.0)
    assert summary["atomicity"] == pytest.approx(0.5)
    for key in (
        "cases",
        "schema_valid",
        "schema_valid_rate",
        "requirement_coverage",
        "testability",
        "page_attribution",
        "ambiguity",
        "card_count_in_range",
        "card_count_in_range_rate",
    ):
        assert key in summary
