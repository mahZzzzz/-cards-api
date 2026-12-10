"""Tests for the deterministic PRD breakdown scorer.

Every test uses hand-written candidate drafts. No test calls Groq, loads a
model, reads the application database or touches the network.
"""

import copy

import pytest

from evals import prd_eval, prd_scoring


def sample_case():
    return {
        "id": "PRD-TEST-01",
        "language": "en",
        "category": "multi_requirement",
        "pages": [
            {
                "page": 1,
                "heading": "1. Authentication",
                "text": (
                    "Users must register with email and password. "
                    "Users must log in with those credentials."
                ),
            },
            {
                "page": 2,
                "heading": "2. Card management",
                "text": (
                    "Only admins can delete cards. "
                    "Users can export cards to CSV."
                ),
            },
        ],
        "requirements": [
            {
                "id": "R1",
                "summary": "Register with email and password",
                "must_have": True,
                "pages": [1],
                "keyword_groups": [
                    ["register", "registration"],
                    ["email"],
                    ["password"],
                ],
            },
            {
                "id": "R2",
                "summary": "Admins delete cards",
                "must_have": True,
                "pages": [2],
                "keyword_groups": [["delete"], ["admin"]],
            },
            {
                "id": "R3",
                "summary": "Optional CSV export",
                "must_have": False,
                "pages": [2],
                "keyword_groups": [["export"], ["csv"]],
            },
        ],
        "card_count": {"min": 1, "max": 3},
        "expected_ambiguities": [
            {
                "id": "A1",
                "topic": "performance target",
                "keyword_groups": [
                    ["load", "quick"],
                    ["latency", "seconds", "budget"],
                ],
            }
        ],
        "notes": "Synthetic scoring fixture.",
        "synthetic": True,
        "label_status": "synthetic-unreviewed",
    }


def card(
    title,
    goal,
    criteria,
    prd_section="Page 1",
    dependencies=None,
    possible_duplicate=False,
):
    return {
        "title": title,
        "goal": goal,
        "acceptance_criteria": list(criteria),
        "dependencies": list(dependencies or []),
        "prd_section": prd_section,
        "possible_duplicate": possible_duplicate,
    }


def breakdown(*cards, ambiguities=None):
    return {
        "cards": list(cards),
        "ambiguities": list(ambiguities or []),
    }


def register_card():
    return card(
        "Register users",
        "Allow account registration",
        [
            "Users can register with email and password.",
            "Invalid email is rejected with 422.",
        ],
        "Page 1",
    )


def delete_card():
    return card(
        "Delete cards",
        "Let admins remove cards",
        [
            "Admins can delete a card.",
            "Members receive 403.",
        ],
        "Page 2",
    )


# ---------------------------------------------------------------------------
# Normalisation and page references
# ---------------------------------------------------------------------------


def test_normalize_text_handles_case_punctuation_and_spacing():
    assert prd_scoring.normalize_text("  Hello,   WORLD! ") == "hello world"


def test_normalize_text_handles_persian_variants_and_digits():
    assert prd_scoring.normalize_text("کارت‌ها") == "کارتها"
    assert prd_scoring.normalize_text("مي‌خواهم") == prd_scoring.normalize_text(
        "میخواهم"
    )
    assert prd_scoring.normalize_text("كتاب") == prd_scoring.normalize_text(
        "کتاب"
    )
    assert prd_scoring.normalize_text("صفحه ۱۲") == "صفحه 12"


def test_extract_page_numbers_reads_english_and_persian_references():
    assert prd_scoring.extract_page_numbers("Page 3") == [3]
    assert prd_scoring.extract_page_numbers("[Page 2]") == [2]
    assert prd_scoring.extract_page_numbers("Page 1 and page 2") == [1, 2]
    assert prd_scoring.extract_page_numbers("صفحه ۱") == [1]
    assert prd_scoring.extract_page_numbers("صفحه ۲، بخش ۳") == [2]


def test_extract_page_numbers_ignores_section_numbers():
    assert prd_scoring.extract_page_numbers(
        "Section 2.1 - User Authentication"
    ) == []


# ---------------------------------------------------------------------------
# Schema validity
# ---------------------------------------------------------------------------


def test_valid_breakdown_passes_schema_validation():
    result = prd_scoring.validate_breakdown(
        breakdown(register_card())
    )

    assert result["valid"] is True
    assert result["errors"] == []


def test_overlong_title_fails_schema_validation():
    invalid = card("x" * 101, "Goal", ["Users can register."])
    result = prd_scoring.validate_breakdown(breakdown(invalid))

    assert result["valid"] is False
    assert any("title" in error for error in result["errors"])


def test_empty_acceptance_criteria_fails_schema_validation():
    invalid = card("Register users", "Goal", [])
    result = prd_scoring.validate_breakdown(breakdown(invalid))

    assert result["valid"] is False
    assert any("acceptance_criteria" in error for error in result["errors"])


def test_non_object_candidate_fails_schema_validation():
    result = prd_scoring.validate_breakdown(["not", "an", "object"])

    assert result["valid"] is False
    assert any("object" in error for error in result["errors"])


# ---------------------------------------------------------------------------
# Requirement coverage
# ---------------------------------------------------------------------------


def test_requirement_coverage_reports_covered_and_missing_requirements():
    result = prd_scoring.match_requirements(
        sample_case(),
        [register_card()],
    )

    assert result["expected"] == ["R1", "R2"]
    assert result["covered"] == ["R1"]
    assert result["missing"] == ["R2"]
    assert result["coverage"] == pytest.approx(0.5)


def test_requirement_coverage_reaches_one_when_all_required_are_present():
    result = prd_scoring.match_requirements(
        sample_case(),
        [register_card(), delete_card()],
    )

    assert result["coverage"] == pytest.approx(1.0)
    assert result["missing"] == []


def test_requirement_coverage_is_undefined_without_required_requirements():
    case = sample_case()
    for requirement in case["requirements"]:
        requirement["must_have"] = False

    result = prd_scoring.match_requirements(case, [register_card()])

    assert result["expected"] == []
    assert result["coverage"] is None


# ---------------------------------------------------------------------------
# Testability heuristics
# ---------------------------------------------------------------------------


def test_testability_accepts_measurable_criteria():
    result = prd_scoring.score_testability([register_card()])

    assert result["cards"] == 1
    assert result["average_score"] == pytest.approx(1.0)
    assert result["card_scores"][0]["vague_criteria"] == 0


def test_testability_penalises_vague_criteria():
    vague = card(
        "Load the board",
        "Make the board fast",
        ["The system must be fast."],
    )
    result = prd_scoring.score_testability([vague])

    assert result["average_score"] < 1.0
    assert result["card_scores"][0]["vague_criteria"] == 1


def test_testability_accepts_a_vague_word_with_a_measurable_bound():
    bounded = card(
        "Load the board",
        "Make the board fast",
        ["The board must load in under 2 seconds."],
    )
    result = prd_scoring.score_testability([bounded])

    assert result["average_score"] == pytest.approx(1.0)
    assert result["card_scores"][0]["vague_criteria"] == 0


def test_testability_is_undefined_without_cards():
    result = prd_scoring.score_testability([])

    assert result["cards"] == 0
    assert result["average_score"] is None


# ---------------------------------------------------------------------------
# Page attribution
# ---------------------------------------------------------------------------


def test_page_attribution_accepts_the_requirement_page():
    result = prd_scoring.score_page_attribution(
        sample_case(),
        [register_card()],
    )

    assert result["cards"] == 1
    assert result["attributed"] == 1
    assert result["valid"] == 1
    assert result["accuracy"] == pytest.approx(1.0)


def test_page_attribution_rejects_the_wrong_requirement_page():
    wrong_page = card(
        "Register users",
        "Allow account registration",
        ["Users can register with email and password."],
        "Page 2",
    )
    result = prd_scoring.score_page_attribution(
        sample_case(),
        [wrong_page],
    )

    assert result["valid"] == 0
    assert result["accuracy"] == pytest.approx(0.0)
    assert result["invalid"][0]["reason"] == "wrong page"


def test_page_attribution_rejects_a_missing_page_reference():
    no_page = card(
        "Register users",
        "Allow account registration",
        ["Users can register with email and password."],
        "Section 2.1 - Authentication",
    )
    result = prd_scoring.score_page_attribution(
        sample_case(),
        [no_page],
    )

    assert result["attributed"] == 0
    assert result["valid"] == 0
    assert result["invalid"][0]["reason"] == "missing page reference"


def test_page_attribution_accepts_a_persian_page_reference():
    persian_case = {
        "id": "PRD-FA-TEST",
        "pages": [
            {
                "page": 2,
                "heading": "۲. ورود",
                "text": "کاربران باید با ایمیل وارد شوند.",
            }
        ],
        "requirements": [
            {
                "id": "R1",
                "summary": "ورود با ایمیل",
                "must_have": True,
                "pages": [2],
                "keyword_groups": [["ورود"], ["ایمیل"]],
            }
        ],
    }
    persian_card = card(
        "ورود کاربران",
        "ورود با ایمیل",
        ["کاربر می‌تواند وارد شود."],
        "صفحه ۲",
    )
    result = prd_scoring.score_page_attribution(
        persian_case,
        [persian_card],
    )

    assert result["attributed"] == 1
    assert result["valid"] == 1
    assert result["accuracy"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# Card count and ambiguity coverage
# ---------------------------------------------------------------------------


def test_card_count_reports_whether_the_range_is_met():
    case = sample_case()

    inside = prd_scoring.score_card_count(case, [register_card()])
    outside = prd_scoring.score_card_count(case, [])

    assert inside == {"actual": 1, "min": 1, "max": 3, "in_range": True}
    assert outside == {"actual": 0, "min": 1, "max": 3, "in_range": False}


def test_ambiguity_coverage_matches_expected_topics():
    candidate = breakdown(
        register_card(),
        ambiguities=[
            "The PRD does not define a latency budget for 'load quickly'."
        ],
    )
    result = prd_scoring.score_ambiguities(
        sample_case(),
        candidate["ambiguities"],
    )

    assert result["expected"] == ["A1"]
    assert result["covered"] == ["A1"]
    assert result["coverage"] == pytest.approx(1.0)


def test_ambiguity_coverage_is_zero_when_nothing_is_flagged():
    result = prd_scoring.score_ambiguities(sample_case(), [])

    assert result["covered"] == []
    assert result["coverage"] == pytest.approx(0.0)


def test_ambiguity_coverage_is_undefined_without_expectations():
    case = sample_case()
    case["expected_ambiguities"] = []

    result = prd_scoring.score_ambiguities(case, [])

    assert result["coverage"] is None


# ---------------------------------------------------------------------------
# Case scoring and aggregation
# ---------------------------------------------------------------------------


def test_score_case_reports_every_dimension():
    candidate = breakdown(
        register_card(),
        ambiguities=[
            "The PRD does not define a latency budget for 'load quickly'."
        ],
    )
    result = prd_scoring.score_case(sample_case(), candidate)

    assert result["case_id"] == "PRD-TEST-01"
    assert result["language"] == "en"
    assert result["category"] == "multi_requirement"
    assert result["schema"]["valid"] is True
    assert result["card_count"]["in_range"] is True
    assert result["requirement_coverage"]["coverage"] == pytest.approx(0.5)
    assert result["testability"]["average_score"] == pytest.approx(1.0)
    assert result["page_attribution"]["accuracy"] == pytest.approx(1.0)
    assert result["ambiguity"]["coverage"] == pytest.approx(1.0)


def test_score_case_marks_an_invalid_candidate_without_crashing():
    invalid = breakdown(card("", "", []))
    result = prd_scoring.score_case(sample_case(), invalid)

    assert result["schema"]["valid"] is False
    assert result["card_count"]["actual"] == 0
    assert result["card_count"]["in_range"] is False
    assert result["requirement_coverage"]["coverage"] == pytest.approx(0.0)
    assert result["testability"]["average_score"] is None
    assert result["page_attribution"]["accuracy"] is None


def test_summarize_scores_averages_defined_dimensions():
    case = sample_case()
    good = prd_scoring.score_case(case, breakdown(register_card()))
    bad = prd_scoring.score_case(case, breakdown(card("", "", [])))

    summary = prd_scoring.summarize_scores([good, bad])

    assert summary["cases"] == 2
    assert summary["schema_valid"] == 1
    assert summary["schema_valid_rate"] == pytest.approx(0.5)
    assert summary["requirement_coverage"] == pytest.approx(0.25)
    assert summary["testability"] == pytest.approx(1.0)
    assert summary["page_attribution"] == pytest.approx(1.0)
    assert summary["card_count_in_range"] == 1
    assert summary["card_count_in_range_rate"] == pytest.approx(0.5)


def test_score_case_does_not_mutate_the_inputs():
    case = sample_case()
    candidate = breakdown(register_card())
    original_case = copy.deepcopy(case)
    original_candidate = copy.deepcopy(candidate)

    prd_scoring.score_case(case, candidate)

    assert case == original_case
    assert candidate == original_candidate


# ---------------------------------------------------------------------------
# Regression coverage for lexical matching reliability
#
# The tests below encode behaviour the scorer does not implement yet. They are
# expected to fail until the matching work and the label revision land, so they
# are kept separate from the contract tests above. Candidate drafts are written
# by hand; the paraphrase tests read the labelled case from
# ``evals/prd_cases.jsonl`` so the dataset, not a test-local copy, decides.
# No test calls a model, the application database or the network.
# ---------------------------------------------------------------------------


def numeric_limit_case():
    return {
        "id": "PRD-TEST-NUM",
        "language": "en",
        "category": "boundary",
        "requirements": [
            {
                "id": "R1",
                "summary": "Title is limited to 100 characters",
                "must_have": True,
                "pages": [1],
                "keyword_groups": [["100"], ["character", "characters"]],
            }
        ],
    }


def dataset_case(case_id):
    """Return one labelled case from ``evals/prd_cases.jsonl``.

    The paraphrase tests must judge the real labels: a test-local copy of the
    keyword groups would pass or fail independently of the dataset.
    """

    for case in prd_eval.load_cases():
        if case["id"] == case_id:
            return case

    raise AssertionError(f"unknown dataset case: {case_id}")


def titles_to_cards(*titles):
    return [
        {"title": title, "goal": "", "acceptance_criteria": []}
        for title in titles
    ]


@pytest.mark.parametrize(
    "criterion",
    [
        "Scan the barcode.",
        "Showcase the annual report.",
        "American English is used.",
    ],
)
def test_testability_marker_must_start_a_word(criterion):
    """An action marker hidden inside a longer word is not an action."""

    result = prd_scoring.score_testability(
        [card("Incidental marker", "No real action", [criterion])]
    )

    assert result["card_scores"][0]["testable_criteria"] == 0
    assert result["card_scores"][0]["flags"]["checkable_actions"] is False


@pytest.mark.parametrize(
    "criterion",
    [
        "این مورد را بپردازد.",
        "کارت را بردارد.",
    ],
)
def test_persian_marker_must_start_a_word(criterion):
    """A Persian marker hidden inside a longer word is not an action."""

    result = prd_scoring.score_testability(
        [card("Incidental marker", "No real action", [criterion])]
    )

    assert result["card_scores"][0]["testable_criteria"] == 0


def test_persian_marker_matches_a_whole_word():
    result = prd_scoring.score_testability(
        [card("Rejection", "Reject the request", ["این درخواست رد شود."])]
    )

    assert result["card_scores"][0]["testable_criteria"] == 1


def test_numeric_keyword_does_not_match_a_longer_number():
    """``100`` must not be satisfied by a ``1000``-character limit."""

    candidate = breakdown(
        card(
            "Title limit",
            "Cap the title length",
            ["A title may not exceed 1000 characters."],
        )
    )

    result = prd_scoring.match_requirements(
        numeric_limit_case(),
        candidate["cards"],
    )

    assert result["covered"] == []
    assert result["missing"] == ["R1"]


def test_numeric_keyword_matches_its_exact_value():
    candidate = breakdown(
        card(
            "Title limit",
            "Cap the title length",
            ["A title may not exceed 100 characters."],
        )
    )

    result = prd_scoring.match_requirements(
        numeric_limit_case(),
        candidate["cards"],
    )

    assert result["covered"] == ["R1"]


def test_requirement_coverage_accepts_a_faithful_cross_language_draft():
    """A Persian PRD answered faithfully in English still meets the requirement."""

    candidate = breakdown(
        *titles_to_cards(
            "Email notification for card assignment",
            "Email notification for new comments",
            "Choose immediate or daily summary sending mode",
        )
    )

    result = prd_scoring.match_requirements(
        dataset_case("PRD-FA-04"),
        candidate["cards"],
    )

    assert result["missing"] == []
    assert result["coverage"] == pytest.approx(1.0)


def test_requirement_coverage_accepts_a_persian_synonym_draft():
    """``اطلاع‌رسانی`` is a correct Persian wording of ``اعلان``."""

    candidate = breakdown(
        *titles_to_cards(
            "اطلاع‌رسانی ایمیلی هنگام تخصیص کارت",
            "اطلاع‌رسانی ایمیلی برای نظرات جدید",
            "انتخاب بین ارسال فوری یا خلاصه روزانه",
        )
    )

    result = prd_scoring.match_requirements(
        dataset_case("PRD-FA-04"),
        candidate["cards"],
    )

    assert result["missing"] == []
    assert result["coverage"] == pytest.approx(1.0)


def test_requirement_coverage_accepts_an_english_paraphrase():
    """``invalid credentials ... disclose`` states the ``failed login ... reveal`` rule."""

    candidate = breakdown(
        card(
            "Log in with secure error handling",
            "Authenticate registered users",
            [
                "Invalid credentials result in an error message.",
                "The error message does not disclose whether the email exists.",
            ],
        )
    )

    result = prd_scoring.match_requirements(
        dataset_case("PRD-EN-06"),
        candidate["cards"],
    )

    assert "R3" in result["covered"]
    assert "R3" not in result["missing"]
