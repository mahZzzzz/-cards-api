"""Deterministic, offline scoring for PRD breakdown drafts.

The scorer never calls a language model, loads an embedding model, reads the
application database or touches the network. It compares a candidate
``Breakdown`` object with one labelled case from ``evals/prd_cases.jsonl``.

The requirement and page checks are lexical heuristics, not semantic
judgements. Their limitations are documented in ``evals/README.md``.
"""

from __future__ import annotations

import re
import statistics
import unicodedata
from functools import lru_cache


# Bumped whenever the scoring rules change. Saved result files record the
# version that produced them, so two runs are never compared across versions
# without re-scoring the older one first.
SCORER_VERSION = "2.0"

_PERSIAN_DIGITS = "۰۱۲۳۴۵۶۷۸۹"
_ARABIC_INDIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
_DIGIT_TRANSLATION = str.maketrans(
    _PERSIAN_DIGITS + _ARABIC_INDIC_DIGITS,
    "0123456789" * 2,
)

_PAGE_PATTERN = re.compile(r"\b(?:page|p|صفحه)\b\s*#?\s*(\d+)")

_TESTABILITY_MARKERS = (
    "must",
    "can",
    "cannot",
    "should",
    "return",
    "returns",
    "show",
    "shows",
    "display",
    "displays",
    "reject",
    "rejects",
    "accept",
    "accepts",
    "allow",
    "allows",
    "require",
    "requires",
    "fail",
    "fails",
    "when",
    "after",
    "before",
    "within",
    "only",
    "at least",
    "at most",
    "maximum",
    "minimum",
    "support",
    "supports",
    "باید",
    "میتواند",
    "می تواند",
    "نمایش",
    "برگرداند",
    "دریافت",
    "پذیرفته",
    "رد",
    "فقط",
    "حداکثر",
    "حداقل",
    "پس از",
    "در صورت",
    "قابل",
)

_MEASURABLE_TERMS = (
    "http",
    "status",
    "json",
    "csv",
    "email",
    "minute",
    "minutes",
    "second",
    "seconds",
    "day",
    "days",
    "hour",
    "hours",
    "character",
    "characters",
    "percent",
    "mb",
    "gb",
    "kb",
    "مگابایت",
    "گیگابایت",
    "دقیقه",
    "ثانیه",
    "روز",
    "ساعت",
    "نویسه",
    "درصد",
    "ایمیل",
)

_VAGUE_TERMS = (
    "fast",
    "quick",
    "quickly",
    "slow",
    "user friendly",
    "intuitive",
    "easy",
    "better",
    "best",
    "nice",
    "good",
    "simple",
    "efficient",
    "modern",
    "سریع",
    "خوب",
    "بهتر",
    "آسان",
    "ساده",
    "کاربرپسند",
    "زیبا",
    "مناسب",
)


def normalize_text(value: object) -> str:
    """Fold Persian variants, digits, case and punctuation for matching."""

    text = unicodedata.normalize("NFKC", str(value or ""))
    text = text.translate(_DIGIT_TRANSLATION)
    text = text.replace("\u200c", "")
    text = text.replace("\u064a", "\u06cc")
    text = text.replace("\u0643", "\u06a9")
    text = text.casefold()
    text = text.replace("_", " ")
    text = re.sub(r"[^\w]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


_NORMALIZED_MARKERS = tuple(
    marker for marker in (normalize_text(item) for item in _TESTABILITY_MARKERS)
    if marker
)
_NORMALIZED_MEASURABLE = tuple(
    term for term in (normalize_text(item) for item in _MEASURABLE_TERMS)
    if term
)
_NORMALIZED_VAGUE = tuple(
    term for term in (normalize_text(item) for item in _VAGUE_TERMS)
    if term
)

_NUMERIC_TERM = re.compile(r"[0-9]+")
_UNICODE_LETTER = r"\w"
_LATIN_INFLECTION = r"(?:s|es|ed|d|ing|ion)?"


@lru_cache(maxsize=2048)
def _term_pattern(term: str, inflect: bool = False) -> re.Pattern | None:
    """Compile ``term`` to a word-boundary pattern, or ``None`` when empty.

    A match must begin a word, so ``can`` no longer matches ``scan`` and ``رد``
    no longer matches ``بردارد``. A numeric term must also end a word, so
    ``100`` no longer matches ``1000``.

    Three tolerances are kept, because each one is required by real text:

    - Unbounded suffix tolerance for non-Latin terms, where enclitics attach
      without a space (``نظر`` in ``نظرات``, ``اعلان`` in ``اعلانها``).
    - Unbounded suffix tolerance for keyword groups, which are shortened
      stems (``login`` in ``logins``, ``admin`` in ``admins``).
    - A closed set of Latin inflections for marker terms, so ``reject`` still
      matches ``rejected`` and ``display`` matches ``displayed`` while ``show``
      no longer matches ``showcase``.
    """

    normalized = normalize_text(term)

    if not normalized:
        return None

    if _NUMERIC_TERM.fullmatch(normalized):
        tail = rf"(?!{_UNICODE_LETTER})"
    elif inflect and normalized.isascii():
        tail = _LATIN_INFLECTION + rf"(?!{_UNICODE_LETTER})"
    else:
        tail = ""

    return re.compile(
        rf"(?<!{_UNICODE_LETTER}){re.escape(normalized)}{tail}"
    )


def _contains_term(text: str, term: str, inflect: bool = False) -> bool:
    """Return ``True`` when ``term`` matches at a word boundary in ``text``."""

    pattern = _term_pattern(term, inflect)
    return pattern is not None and pattern.search(text) is not None


def extract_page_numbers(prd_section: object) -> list[int]:
    """Return page numbers cited by ``prd_section``, preserving order.

    Only explicit page markers count. A section number such as ``Section 2.1``
    is not treated as a page reference.
    """

    text = normalize_text(prd_section)
    pages = [int(match) for match in _PAGE_PATTERN.findall(text)]
    return list(dict.fromkeys(pages))


def _validated_model(candidate):
    """Return ``(model, errors)`` using the production Breakdown schema."""

    from pydantic import ValidationError

    from schemas import Breakdown

    if isinstance(candidate, Breakdown):
        return candidate, []

    if not isinstance(candidate, dict):
        return None, ["candidate must be a JSON object"]

    try:
        return Breakdown.model_validate(candidate), []
    except ValidationError as error:
        errors = []

        for item in error.errors():
            location = ".".join(str(part) for part in item["loc"])
            errors.append(f"{location}: {item['msg']}")

        return None, errors


def validate_breakdown(candidate) -> dict:
    """Check a candidate against the production ``Breakdown`` schema."""

    model, errors = _validated_model(candidate)
    return {"valid": model is not None, "errors": errors}


def _card_text(card: dict) -> str:
    parts = [card.get("title", ""), card.get("goal", "")]
    criteria = card.get("acceptance_criteria") or []

    if isinstance(criteria, list):
        parts.extend(str(item) for item in criteria)

    return normalize_text(" ".join(str(part) for part in parts))


def _matches_groups(text: str, groups: list[list[str]]) -> bool:
    for group in groups:
        if not any(_contains_term(text, term) for term in group):
            return False

    return True


def _requirement_matches(case: dict, cards: list[dict]) -> list[dict]:
    card_texts = [_card_text(card) for card in cards]
    matches = []

    for requirement in case.get("requirements", []):
        groups = requirement.get("keyword_groups", [])
        card_indexes = [
            index
            for index, text in enumerate(card_texts)
            if _matches_groups(text, groups)
        ]
        matches.append({
            "requirement_id": requirement.get("id"),
            "must_have": bool(requirement.get("must_have", True)),
            "pages": list(requirement.get("pages", [])),
            "card_indexes": card_indexes,
            "covered": bool(card_indexes),
        })

    return matches


def match_requirements(case: dict, cards: list[dict]) -> dict:
    """Match expected requirements to cards using keyword groups."""

    matches = _requirement_matches(case, cards)
    required = [match for match in matches if match["must_have"]]
    covered = [
        match["requirement_id"]
        for match in required
        if match["covered"]
    ]
    missing = [
        match["requirement_id"]
        for match in required
        if not match["covered"]
    ]

    return {
        "expected": [match["requirement_id"] for match in required],
        "covered": covered,
        "missing": missing,
        "coverage": (
            len(covered) / len(required) if required else None
        ),
        "details": matches,
    }


def _has_measurable(text: str) -> bool:
    return bool(re.search(r"\d", text)) or any(
        term in text for term in _NORMALIZED_MEASURABLE
    )


def _criterion_is_testable(criterion: str) -> bool:
    text = normalize_text(criterion)
    return (
        any(
            _contains_term(text, marker, inflect=True)
            for marker in _NORMALIZED_MARKERS
        )
        or _has_measurable(text)
    )


def _criterion_is_vague(criterion: str) -> bool:
    text = normalize_text(criterion)
    return (
        any(term in text for term in _NORMALIZED_VAGUE)
        and not _has_measurable(text)
    )


def score_testability(cards: list[dict]) -> dict:
    """Score acceptance criteria with deterministic, lexical heuristics."""

    card_scores = []

    for index, card in enumerate(cards):
        raw_criteria = card.get("acceptance_criteria") or []

        if not isinstance(raw_criteria, list):
            raw_criteria = []

        criteria = [
            str(item).strip()
            for item in raw_criteria
            if str(item).strip()
        ]
        testable = [
            criterion
            for criterion in criteria
            if _criterion_is_testable(criterion)
        ]
        vague = [
            criterion
            for criterion in criteria
            if _criterion_is_vague(criterion)
        ]

        presence = 1.0 if criteria else 0.0
        testable_ratio = (
            len(testable) / len(criteria) if criteria else 0.0
        )
        specificity = 1.0 if criteria and not vague else 0.0
        score = round(
            (presence + testable_ratio + specificity) / 3,
            4,
        )

        card_scores.append({
            "card_index": index,
            "score": score,
            "criteria_count": len(criteria),
            "testable_criteria": len(testable),
            "vague_criteria": len(vague),
            "flags": {
                "checkable_actions": bool(testable),
                "measurable_language": all(
                    _has_measurable(normalize_text(criterion))
                    for criterion in criteria
                ) if criteria else False,
                "no_vague_terms": not vague,
            },
        })

    average = (
        round(statistics.fmean(item["score"] for item in card_scores), 4)
        if card_scores
        else None
    )

    return {
        "cards": len(card_scores),
        "average_score": average,
        "card_scores": card_scores,
    }


def _case_page_numbers(case: dict) -> set[int]:
    return {
        page["page"]
        for page in case.get("pages", [])
        if isinstance(page, dict) and isinstance(page.get("page"), int)
    }


def score_page_attribution(case: dict, cards: list[dict]) -> dict:
    """Check that each card cites a page allowed by its requirement."""

    case_pages = _case_page_numbers(case)
    invalid = []
    attributed = 0
    valid = 0

    for index, card in enumerate(cards):
        cited_pages = extract_page_numbers(card.get("prd_section", ""))
        matched_pages = sorted({
            page
            for match in _requirement_matches(case, [card])
            if match["covered"]
            for page in match["pages"]
        })
        allowed_pages = matched_pages or sorted(case_pages)

        if cited_pages:
            attributed += 1

        reason = None

        if not cited_pages:
            reason = "missing page reference"
        elif any(page not in case_pages for page in cited_pages):
            reason = "unknown page"
        elif any(page not in allowed_pages for page in cited_pages):
            reason = "wrong page"

        if reason is None:
            valid += 1
        else:
            invalid.append({
                "card_index": index,
                "prd_section": card.get("prd_section", ""),
                "cited_pages": cited_pages,
                "allowed_pages": allowed_pages,
                "reason": reason,
            })

    card_count = len(cards)

    return {
        "cards": card_count,
        "attributed": attributed,
        "valid": valid,
        "accuracy": valid / card_count if card_count else None,
        "citation_coverage": (
            attributed / card_count if card_count else None
        ),
        "invalid": invalid,
    }


def score_card_count(case: dict, cards: list[dict]) -> dict:
    """Compare the draft count with the labelled range."""

    limits = case.get("card_count", {})
    minimum = int(limits.get("min", 0))
    maximum = int(limits.get("max", 0))
    actual = len(cards)

    return {
        "actual": actual,
        "min": minimum,
        "max": maximum,
        "in_range": minimum <= actual <= maximum,
    }


def score_ambiguities(case: dict, ambiguities: list[str]) -> dict:
    """Match declared ambiguities against the expected topics."""

    expected = case.get("expected_ambiguities") or []
    text = normalize_text(" ".join(str(item) for item in ambiguities))
    details = []
    covered = []

    for ambiguity in expected:
        is_covered = _matches_groups(
            text,
            ambiguity.get("keyword_groups", []),
        )
        details.append({
            "ambiguity_id": ambiguity.get("id"),
            "topic": ambiguity.get("topic"),
            "covered": is_covered,
        })

        if is_covered:
            covered.append(ambiguity.get("id"))

    missing = [
        item["ambiguity_id"]
        for item in details
        if not item["covered"]
    ]

    return {
        "expected": [item["id"] for item in expected],
        "covered": covered,
        "missing": missing,
        "coverage": (
            len(covered) / len(expected) if expected else None
        ),
        "details": details,
    }


def _script_counts(text: str) -> tuple[int, int]:
    """Return ``(persian_letters, latin_letters)`` in already-normalized text."""

    persian = len(re.findall(r"[\u0600-\u06FF]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return persian, latin


def score_language_fidelity(case: dict, cards: list[dict]) -> dict:
    """Share of characters written in the script the PRD uses.

    A Persian PRD answered in English scores ``0.0`` here while its requirement
    coverage is judged separately. The metric never changes coverage: it records
    the language defect that a lexical keyword match cannot see.
    """

    expected = "fa" if case.get("language") == "fa" else "en"
    card_scores = []

    for index, card in enumerate(cards):
        persian, latin = _script_counts(_card_text(card))
        total = persian + latin

        if not total:
            score = None
        elif expected == "fa":
            score = round(persian / total, 4)
        else:
            score = round(latin / total, 4)

        card_scores.append({
            "card_index": index,
            "score": score,
            "persian_letters": persian,
            "latin_letters": latin,
        })

    scores = [
        item["score"] for item in card_scores if item["score"] is not None
    ]

    return {
        "expected_language": expected,
        "cards": len(card_scores),
        "score": round(statistics.fmean(scores), 4) if scores else None,
        "card_scores": card_scores,
    }


def score_atomicity(case: dict, cards: list[dict]) -> dict:
    """How many required requirements each card carries.

    The split experiment asks for one independently testable requirement per
    card. A card that satisfies two required requirements is reported as
    merged, so the hypothesis has a measurable outcome that does not depend on
    the card-count range.
    """

    merged_cards = []
    max_per_card = 0

    for index, card in enumerate(cards):
        requirement_ids = [
            match["requirement_id"]
            for match in _requirement_matches(case, [card])
            if match["must_have"] and match["covered"]
        ]
        max_per_card = max(max_per_card, len(requirement_ids))

        if len(requirement_ids) > 1:
            merged_cards.append({
                "card_index": index,
                "requirement_ids": requirement_ids,
            })

    card_count = len(cards)

    return {
        "cards": card_count,
        "merged_cards": merged_cards,
        "merged_card_count": len(merged_cards),
        "max_requirements_per_card": max_per_card,
        "score": (
            round(1 - len(merged_cards) / card_count, 4)
            if card_count
            else None
        ),
    }


def score_case(case: dict, candidate) -> dict:
    """Score one candidate breakdown against one labelled case."""

    model, errors = _validated_model(candidate)

    if model is None:
        cards = []
        ambiguities = []
    else:
        dumped = model.model_dump()
        cards = dumped.get("cards", [])
        ambiguities = dumped.get("ambiguities", [])

    return {
        "case_id": case.get("id"),
        "language": case.get("language"),
        "category": case.get("category"),
        "schema": {
            "valid": model is not None,
            "errors": errors,
        },
        "card_count": score_card_count(case, cards),
        "requirement_coverage": match_requirements(case, cards),
        "testability": score_testability(cards),
        "page_attribution": score_page_attribution(case, cards),
        "ambiguity": score_ambiguities(case, ambiguities),
        "language_fidelity": score_language_fidelity(case, cards),
        "atomicity": score_atomicity(case, cards),
    }


def _mean_defined(values: list[float | None]) -> float | None:
    defined = [value for value in values if value is not None]
    return round(statistics.fmean(defined), 4) if defined else None


def summarize_scores(results: list[dict]) -> dict:
    """Aggregate per-case scores without inventing missing dimensions."""

    total = len(results)
    schema_valid = sum(
        1 for result in results if result["schema"]["valid"]
    )
    in_range = sum(
        1
        for result in results
        if result["card_count"]["in_range"]
    )

    return {
        "cases": total,
        "schema_valid": schema_valid,
        "schema_valid_rate": schema_valid / total if total else None,
        "requirement_coverage": _mean_defined([
            result["requirement_coverage"]["coverage"]
            for result in results
        ]),
        "testability": _mean_defined([
            result["testability"]["average_score"]
            for result in results
        ]),
        "page_attribution": _mean_defined([
            result["page_attribution"]["accuracy"]
            for result in results
        ]),
        "ambiguity": _mean_defined([
            result["ambiguity"]["coverage"]
            for result in results
        ]),
        "language_fidelity": _mean_defined([
            result["language_fidelity"]["score"]
            for result in results
        ]),
        "atomicity": _mean_defined([
            result["atomicity"]["score"]
            for result in results
        ]),
        "card_count_in_range": in_range,
        "card_count_in_range_rate": (
            in_range / total if total else None
        ),
    }
