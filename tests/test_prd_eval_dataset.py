"""Structural checks for the synthetic PRD breakdown cases.

These tests verify the dataset shape, composition and page references only.
They do not run a language model and say nothing about real PRD accuracy.
"""

import copy
import json
from collections import Counter
from pathlib import Path

import pytest

import evals.prd_eval as prd_eval
from evals.prd_scoring import normalize_text


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "prd_cases.jsonl"

EXPECTED_CATEGORIES = {
    "single_requirement": 8,
    "multi_requirement": 5,
    "ambiguous": 3,
    "boundary": 2,
}


def load_cases():
    assert DATASET.is_file(), f"missing dataset: {DATASET}"
    lines = DATASET.read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def valid_case(**overrides):
    case = {
        "id": "PRD-TEST-01",
        "language": "en",
        "category": "single_requirement",
        "pages": [
            {
                "page": 1,
                "heading": "1. Login",
                "text": "Users must log in with email and password.",
            }
        ],
        "requirements": [
            {
                "id": "R1",
                "summary": "Users log in with email and password",
                "must_have": True,
                "pages": [1],
                "keyword_groups": [["log in"], ["password"]],
            }
        ],
        "card_count": {"min": 1, "max": 2},
        "expected_ambiguities": [],
        "notes": "Synthetic test case.",
        "synthetic": True,
        "label_status": "synthetic-unreviewed",
    }
    case.update(overrides)
    return case


def write_cases(tmp_path, cases):
    path = tmp_path / "cases.jsonl"
    path.write_text(
        "\n".join(json.dumps(case, ensure_ascii=False) for case in cases) + "\n",
        encoding="utf-8",
    )
    return path


def test_dataset_has_eighteen_unique_cases():
    cases = load_cases()

    assert len(cases) == 18
    assert len({case["id"] for case in cases}) == 18


def test_language_counts_are_twelve_english_and_six_persian():
    cases = load_cases()
    languages = Counter(case["language"] for case in cases)

    assert languages == {"en": 12, "fa": 6}


def test_category_counts_match_the_plan():
    cases = load_cases()
    categories = Counter(case["category"] for case in cases)

    assert categories == EXPECTED_CATEGORIES


def test_every_case_matches_the_documented_shape():
    for case in load_cases():
        prd_eval.validate_case(case)

        assert case["synthetic"] is True, case["id"]
        assert case["label_status"] == "synthetic-unreviewed", case["id"]
        assert case["notes"].strip(), case["id"]
        assert case["pages"], case["id"]
        assert case["requirements"], case["id"]
        assert case["card_count"]["min"] <= case["card_count"]["max"]


def test_every_requirement_page_reference_exists():
    for case in load_cases():
        pages = {page["page"] for page in case["pages"]}

        for requirement in case["requirements"]:
            assert requirement["pages"], case["id"]
            assert set(requirement["pages"]) <= pages, case["id"]

            for page in requirement["pages"]:
                assert page >= 1, case["id"]


def test_every_requirement_keyword_is_supported_by_its_pages():
    for case in load_cases():
        page_texts = {
            page["page"]: normalize_text(page["text"])
            for page in case["pages"]
        }

        for requirement in case["requirements"]:
            supported_text = " ".join(
                page_texts[page] for page in requirement["pages"]
            )

            for group in requirement["keyword_groups"]:
                assert any(
                    normalize_text(term) in supported_text
                    for term in group
                ), (case["id"], requirement["id"], group)


def test_ambiguous_cases_declare_expected_ambiguities():
    ambiguous = [
        case
        for case in load_cases()
        if case["category"] == "ambiguous"
    ]

    assert len(ambiguous) == 3

    for case in ambiguous:
        assert case["expected_ambiguities"], case["id"]

        for ambiguity in case["expected_ambiguities"]:
            assert ambiguity["topic"].strip(), case["id"]
            assert ambiguity["keyword_groups"], case["id"]


def test_english_and_persian_cases_use_the_expected_script():
    def contains_persian(value):
        return any("\u0600" <= character <= "\u06ff" for character in value)

    for case in load_cases():
        page_text = " ".join(page["text"] for page in case["pages"])
        summary_text = " ".join(
            requirement["summary"]
            for requirement in case["requirements"]
        )

        if case["language"] == "en":
            assert not contains_persian(page_text), case["id"]
            assert not contains_persian(summary_text), case["id"]
        else:
            assert contains_persian(page_text), case["id"]
            assert contains_persian(summary_text), case["id"]


def test_dataset_hash_is_stable_and_sha256_shaped():
    first = prd_eval.dataset_sha256(DATASET)
    second = prd_eval.dataset_sha256(DATASET)

    assert first == second
    assert len(first) == 64
    assert all(character in "0123456789abcdef" for character in first)


def test_summary_counts_languages_and_categories():
    summary = prd_eval.summarize_cases(load_cases())

    assert summary["cases"] == 18
    assert summary["languages"] == {"en": 12, "fa": 6}
    assert summary["categories"] == EXPECTED_CATEGORIES


def test_load_cases_rejects_malformed_json(tmp_path):
    path = tmp_path / "broken.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="line 1"):
        prd_eval.load_cases(path)


def test_load_cases_rejects_missing_fields(tmp_path):
    path = tmp_path / "incomplete.jsonl"
    path.write_text(json.dumps({"id": "PRD-X"}) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="missing required fields"):
        prd_eval.load_cases(path)


def test_load_cases_rejects_duplicate_ids(tmp_path):
    case = valid_case(id="DUPLICATE")
    path = write_cases(tmp_path, [case, copy.deepcopy(case)])

    with pytest.raises(ValueError, match="duplicate id"):
        prd_eval.load_cases(path)


def test_validate_case_rejects_an_inverted_card_range():
    case = valid_case(card_count={"min": 3, "max": 1})

    with pytest.raises(ValueError, match="card_count"):
        prd_eval.validate_case(case)


def test_validate_case_rejects_an_unknown_requirement_page():
    case = valid_case()
    case["requirements"][0]["pages"] = [2]

    with pytest.raises(ValueError, match="page"):
        prd_eval.validate_case(case)


def test_validate_case_rejects_an_unsupported_keyword_group():
    case = valid_case()
    case["requirements"][0]["keyword_groups"] = [["not in the text"]]

    with pytest.raises(ValueError, match="keyword group"):
        prd_eval.validate_case(case)
