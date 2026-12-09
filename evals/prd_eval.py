"""Offline loader and validator for the synthetic PRD evaluation cases.

This module never calls Groq, loads a model, reads the application database or
touches the network. It validates ``evals/prd_cases.jsonl`` and can score a
candidate ``Breakdown`` JSON file that was produced separately.

Run from the repository root:

    python -m evals.prd_eval

or score one saved candidate:

    python -m evals.prd_eval --score-case PRD-EN-01 --candidate draft.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# Support both ``python evals/prd_eval.py`` and ``python -m evals.prd_eval``.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from evals.prd_scoring import normalize_text, score_case  # noqa: E402


DEFAULT_DATASET = ROOT / "evals" / "prd_cases.jsonl"

LANGUAGES = {"en", "fa"}
CATEGORIES = {
    "single_requirement",
    "multi_requirement",
    "ambiguous",
    "boundary",
}

REQUIRED_CASE_FIELDS = {
    "id",
    "language",
    "category",
    "pages",
    "requirements",
    "card_count",
    "expected_ambiguities",
    "notes",
    "synthetic",
    "label_status",
}
REQUIRED_REQUIREMENT_FIELDS = {
    "id",
    "summary",
    "must_have",
    "pages",
    "keyword_groups",
}
REQUIRED_AMBIGUITY_FIELDS = {
    "id",
    "topic",
    "keyword_groups",
}
LABEL_STATUS = "synthetic-unreviewed"


def _require_text(value: object, label: str, case_id: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{case_id}: {label} must be a non-empty string")

    return value


def _require_page_list(
    value: object,
    label: str,
    case_id: str,
    known_pages: set[int],
) -> list[int]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{case_id}: {label} must be a non-empty list")

    pages = []

    for page in value:
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            raise ValueError(
                f"{case_id}: {label} must contain positive page numbers"
            )

        if page not in known_pages:
            raise ValueError(
                f"{case_id}: {label} references unknown page {page}"
            )

        pages.append(page)

    if len(set(pages)) != len(pages):
        raise ValueError(f"{case_id}: {label} contains duplicate pages")

    return pages


def _require_keyword_groups(
    value: object,
    label: str,
    case_id: str,
) -> list[list[str]]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"{case_id}: {label} must be a non-empty list")

    groups = []

    for group in value:
        if not isinstance(group, list) or not group:
            raise ValueError(
                f"{case_id}: {label} groups must be non-empty lists"
            )

        terms = []

        for term in group:
            if not isinstance(term, str) or not term.strip():
                raise ValueError(
                    f"{case_id}: {label} terms must be non-empty strings"
                )

            terms.append(term)

        groups.append(terms)

    return groups


def validate_case(case: dict) -> None:
    """Raise ``ValueError`` when a case is malformed or unsupported."""

    if not isinstance(case, dict):
        raise ValueError("each case must be an object")

    missing = REQUIRED_CASE_FIELDS - case.keys()

    if missing:
        raise ValueError(
            "missing required fields: " + ", ".join(sorted(missing))
        )

    case_id = _require_text(case["id"], "id", "case")
    language = _require_text(case["language"], "language", case_id)

    if language not in LANGUAGES:
        raise ValueError(
            f"{case_id}: language must be one of "
            + ", ".join(sorted(LANGUAGES))
        )

    category = _require_text(case["category"], "category", case_id)

    if category not in CATEGORIES:
        raise ValueError(
            f"{case_id}: category must be one of "
            + ", ".join(sorted(CATEGORIES))
        )

    pages = case["pages"]

    if not isinstance(pages, list) or not pages:
        raise ValueError(f"{case_id}: pages must be a non-empty list")

    page_numbers = set()
    page_texts = {}

    for page in pages:
        if not isinstance(page, dict):
            raise ValueError(f"{case_id}: each page must be an object")

        page_number = page.get("page")

        if (
            not isinstance(page_number, int)
            or isinstance(page_number, bool)
            or page_number < 1
        ):
            raise ValueError(
                f"{case_id}: page numbers must be positive integers"
            )

        if page_number in page_numbers:
            raise ValueError(
                f"{case_id}: duplicate page number {page_number}"
            )

        _require_text(page.get("heading"), f"page {page_number} heading", case_id)
        text = _require_text(
            page.get("text"),
            f"page {page_number} text",
            case_id,
        )

        page_numbers.add(page_number)
        page_texts[page_number] = normalize_text(text)

    requirements = case["requirements"]

    if not isinstance(requirements, list) or not requirements:
        raise ValueError(f"{case_id}: requirements must be a non-empty list")

    requirement_ids = set()

    for requirement in requirements:
        if not isinstance(requirement, dict):
            raise ValueError(
                f"{case_id}: each requirement must be an object"
            )

        missing = REQUIRED_REQUIREMENT_FIELDS - requirement.keys()

        if missing:
            raise ValueError(
                f"{case_id}: requirement is missing fields: "
                + ", ".join(sorted(missing))
            )

        requirement_id = _require_text(
            requirement["id"],
            "requirement id",
            case_id,
        )

        if requirement_id in requirement_ids:
            raise ValueError(
                f"{case_id}: duplicate requirement id {requirement_id}"
            )

        requirement_ids.add(requirement_id)
        _require_text(
            requirement["summary"],
            f"requirement {requirement_id} summary",
            case_id,
        )

        if not isinstance(requirement["must_have"], bool):
            raise ValueError(
                f"{case_id}: requirement {requirement_id} must_have "
                "must be a boolean"
            )

        requirement_pages = _require_page_list(
            requirement["pages"],
            f"requirement {requirement_id} pages",
            case_id,
            page_numbers,
        )
        groups = _require_keyword_groups(
            requirement["keyword_groups"],
            f"requirement {requirement_id} keyword_groups",
            case_id,
        )

        supported_text = " ".join(
            page_texts[page] for page in requirement_pages
        )

        for group in groups:
            if not any(
                normalize_text(term) in supported_text
                for term in group
            ):
                raise ValueError(
                    f"{case_id}: requirement {requirement_id} keyword group "
                    f"is not supported by pages {requirement_pages}: {group}"
                )

    card_count = case["card_count"]

    if not isinstance(card_count, dict):
        raise ValueError(f"{case_id}: card_count must be an object")

    minimum = card_count.get("min")
    maximum = card_count.get("max")

    for name, value in (("min", minimum), ("max", maximum)):
        if (
            not isinstance(value, int)
            or isinstance(value, bool)
            or value < 0
        ):
            raise ValueError(
                f"{case_id}: card_count.{name} must be a non-negative integer"
            )

    if minimum > maximum:
        raise ValueError(
            f"{case_id}: card_count.min must not exceed card_count.max"
        )

    ambiguities = case["expected_ambiguities"]

    if not isinstance(ambiguities, list):
        raise ValueError(
            f"{case_id}: expected_ambiguities must be a list"
        )

    ambiguity_ids = set()

    for ambiguity in ambiguities:
        if not isinstance(ambiguity, dict):
            raise ValueError(
                f"{case_id}: each expected ambiguity must be an object"
            )

        missing = REQUIRED_AMBIGUITY_FIELDS - ambiguity.keys()

        if missing:
            raise ValueError(
                f"{case_id}: expected ambiguity is missing fields: "
                + ", ".join(sorted(missing))
            )

        ambiguity_id = _require_text(
            ambiguity["id"],
            "ambiguity id",
            case_id,
        )

        if ambiguity_id in ambiguity_ids:
            raise ValueError(
                f"{case_id}: duplicate ambiguity id {ambiguity_id}"
            )

        ambiguity_ids.add(ambiguity_id)
        _require_text(
            ambiguity["topic"],
            f"ambiguity {ambiguity_id} topic",
            case_id,
        )
        _require_keyword_groups(
            ambiguity["keyword_groups"],
            f"ambiguity {ambiguity_id} keyword_groups",
            case_id,
        )

    _require_text(case["notes"], "notes", case_id)

    if case["synthetic"] is not True:
        raise ValueError(f"{case_id}: synthetic must be true")

    if case["label_status"] != LABEL_STATUS:
        raise ValueError(
            f"{case_id}: label_status must be {LABEL_STATUS!r}"
        )


def load_cases(path: str | Path = DEFAULT_DATASET) -> list[dict]:
    """Load, validate and return cases from JSONL."""

    dataset_path = Path(path)
    cases = []
    seen_ids = set()

    with dataset_path.open(encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()

            if not line:
                continue

            try:
                case = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"line {line_number}: invalid JSON: {error.msg}"
                ) from error

            if not isinstance(case, dict):
                raise ValueError(
                    f"line {line_number}: each record must be an object"
                )

            missing = REQUIRED_CASE_FIELDS - case.keys()

            if missing:
                raise ValueError(
                    f"line {line_number}: missing required fields: "
                    + ", ".join(sorted(missing))
                )

            try:
                validate_case(case)
            except ValueError as error:
                raise ValueError(
                    f"line {line_number}: {error}"
                ) from error

            case_id = case["id"]

            if case_id in seen_ids:
                raise ValueError(
                    f"line {line_number}: duplicate id {case_id!r}"
                )

            seen_ids.add(case_id)
            cases.append(case)

    return cases


def dataset_sha256(path: str | Path = DEFAULT_DATASET) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def summarize_cases(cases: list[dict]) -> dict:
    languages = Counter(case["language"] for case in cases)
    categories = Counter(case["category"] for case in cases)

    return {
        "cases": len(cases),
        "languages": dict(sorted(languages.items())),
        "categories": dict(sorted(categories.items())),
    }


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Validate the synthetic PRD cases and optionally score a saved "
            "Breakdown JSON file. No model call and no network access."
        )
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
        help="JSONL case dataset (default: evals/prd_cases.jsonl)",
    )
    parser.add_argument(
        "--score-case",
        default=None,
        help="Case id to score against --candidate",
    )
    parser.add_argument(
        "--candidate",
        type=Path,
        default=None,
        help="Saved Breakdown JSON produced outside this scorer",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional path for the JSON score output",
    )

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        cases = load_cases(arguments.dataset)
    except (OSError, ValueError) as error:
        print(f"Dataset validation failed: {error}", file=sys.stderr)
        return 1

    summary = summarize_cases(cases)
    print(f"Dataset: {arguments.dataset}")
    print(f"Cases: {summary['cases']}")
    print(f"Languages: {summary['languages']}")
    print(f"Categories: {summary['categories']}")

    if arguments.score_case is None:
        return 0

    if arguments.candidate is None:
        print(
            "--candidate is required with --score-case",
            file=sys.stderr,
        )
        return 2

    selected = [
        case for case in cases if case["id"] == arguments.score_case
    ]

    if not selected:
        print(
            f"Unknown case id: {arguments.score_case}",
            file=sys.stderr,
        )
        return 1

    try:
        candidate = json.loads(
            arguments.candidate.read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError) as error:
        print(
            f"Could not read candidate JSON: {error}",
            file=sys.stderr,
        )
        return 1

    result = score_case(selected[0], candidate)
    payload = json.dumps(
        result,
        ensure_ascii=False,
        indent=2,
        allow_nan=False,
    )

    if arguments.output is not None:
        try:
            arguments.output.write_text(
                payload + "\n",
                encoding="utf-8",
            )
        except OSError as error:
            print(
                f"Could not write score output: {error}",
                file=sys.stderr,
            )
            return 1

    print(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
