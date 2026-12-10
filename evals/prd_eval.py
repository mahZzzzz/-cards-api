"""Offline loader, validator and evaluation runner for the PRD cases.

This module never calls Groq, loads a model, reads the application database or
touches the network unless ``--live`` is passed explicitly. It validates
``evals/prd_cases.jsonl``, scores a saved ``Breakdown`` JSON file, and can run
a bounded mock evaluation that reuses the production prompt and scorer.

Run from the repository root:

    python -m evals.prd_eval

Run the mocked evaluation:

    python -m evals.prd_eval --run

or score one saved candidate:

    python -m evals.prd_eval --score-case PRD-EN-01 --candidate draft.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# Support both ``python evals/prd_eval.py`` and ``python -m evals.prd_eval``.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from evals.prd_scoring import (  # noqa: E402
    SCORER_VERSION,
    normalize_text,
    score_case,
    summarize_scores,
    validate_breakdown,
)
from prd_prompt import build_prd_messages  # noqa: E402


DEFAULT_DATASET = ROOT / "evals" / "prd_cases.jsonl"
RESULTS_DIR = ROOT / "evals" / "results"
MOCK_MODEL_ID = "mock/deterministic"
MAX_CASES = 100
MAX_REPEATS = 5
MAX_RETRIES = 5
MAX_MODEL_ID_LENGTH = 200

PROMPT_VARIANTS = ("baseline", "experimental")
DEFAULT_PROMPT_VARIANT = "baseline"
BASELINE_SPLIT_INSTRUCTION = "Keep cards small and independently testable."
EXPERIMENTAL_SPLIT_INSTRUCTION = (
    "Create a separate card for each independently testable requirement; "
    "split requirements that contain multiple independently testable "
    "outcomes into separate cards."
)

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


def _run_identity(result: dict, label: str) -> tuple[tuple[str, ...], str]:
    """Return ``(case_ids, model_id)`` for one saved result file."""

    if not isinstance(result, dict):
        raise ValueError(f"{label} must be a results object")

    config = result.get("config") or {}
    metadata = result.get("metadata") or {}
    case_ids = config.get("case_ids")
    model_id = metadata.get("model_id")

    if not isinstance(case_ids, list) or not case_ids:
        raise ValueError(f"{label} is missing config.case_ids")

    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError(f"{label} is missing metadata.model_id")

    return tuple(case_ids), model_id


def assert_comparable(first: dict, second: dict) -> None:
    """Raise ``ValueError`` unless two runs form a paired comparison.

    A paired comparison needs the same cases (so the scores are comparable) and
    the same model (so the prompt variant is the only intended difference).
    """

    first_cases, first_model = _run_identity(first, "first result")
    second_cases, second_model = _run_identity(second, "second result")

    if set(first_cases) != set(second_cases):
        raise ValueError(
            "runs cover different case sets: "
            + ", ".join(sorted(set(first_cases)))
            + " vs "
            + ", ".join(sorted(set(second_cases)))
        )

    if first_model != second_model:
        raise ValueError(
            "runs use different models: "
            f"{first_model} vs {second_model}"
        )


def summarize_cases(cases: list[dict]) -> dict:
    languages = Counter(case["language"] for case in cases)
    categories = Counter(case["category"] for case in cases)

    return {
        "cases": len(cases),
        "languages": dict(sorted(languages.items())),
        "categories": dict(sorted(categories.items())),
    }


def select_cases(
    cases: list[dict],
    case_ids: list[str] | None = None,
    limit: int | None = None,
) -> list[dict]:
    """Return a bounded case selection, preserving explicit id order."""

    if limit is not None and (
        not isinstance(limit, int)
        or isinstance(limit, bool)
        or limit < 1
        or limit > MAX_CASES
    ):
        raise ValueError(
            f"limit must be an integer between 1 and {MAX_CASES}"
        )

    if case_ids:
        by_id = {case["id"]: case for case in cases}
        unknown = [case_id for case_id in case_ids if case_id not in by_id]

        if unknown:
            raise ValueError(
                "unknown case id(s): " + ", ".join(unknown)
            )

        selected = []
        seen = set()

        for case_id in case_ids:
            if case_id not in seen:
                selected.append(by_id[case_id])
                seen.add(case_id)
    else:
        selected = list(cases)

    if limit is not None:
        selected = selected[:limit]

    return selected


def case_sections(case: dict) -> list[dict]:
    """Convert one evaluation case to the production section shape."""

    return [
        {
            "page": page["page"],
            "heading": page.get("heading", ""),
            "text": page["text"],
        }
        for page in case["pages"]
    ]


def build_experimental_messages(sections: list[dict]) -> list[dict]:
    """Return the production prompt with only the split instruction changed.

    The baseline messages come from the production helper. They are copied and
    exactly one instruction is replaced, so the experiment cannot silently
    change any other part of the prompt.
    """

    baseline = build_prd_messages(sections)
    system = baseline[0]["content"]
    occurrences = system.count(BASELINE_SPLIT_INSTRUCTION)

    if occurrences != 1:
        raise ValueError(
            "baseline prompt must contain exactly one card-splitting "
            f"instruction, found {occurrences}"
        )

    experimental = [
        {"role": message["role"], "content": message["content"]}
        for message in baseline
    ]
    experimental[0]["content"] = system.replace(
        BASELINE_SPLIT_INSTRUCTION,
        EXPERIMENTAL_SPLIT_INSTRUCTION,
    )
    return experimental


PROMPT_BUILDERS = {
    "baseline": build_prd_messages,
    "experimental": build_experimental_messages,
}


def build_case_messages(
    case: dict,
    prompt_variant: str = DEFAULT_PROMPT_VARIANT,
) -> list[dict]:
    """Build the prompt for one evaluation case using the selected variant."""

    try:
        builder = PROMPT_BUILDERS[prompt_variant]
    except KeyError as error:
        raise ValueError(
            "prompt_variant must be one of: "
            + ", ".join(PROMPT_VARIANTS)
        ) from error

    return builder(case_sections(case))


def messages_sha256(messages: list[dict]) -> str:
    """Hash a prompt so results can be compared without storing it."""

    serialized = json.dumps(
        messages,
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _keywords(requirement: dict) -> str:
    terms = []

    for group in requirement.get("keyword_groups", []):
        if group:
            terms.append(str(group[0]))

    return ", ".join(dict.fromkeys(terms))


def mock_completion(case: dict) -> dict:
    """Return a deterministic candidate derived from the labelled case.

    This is a mock model response, not a generated result. It exists so the
    runner can be exercised offline and reproducibly.
    """

    cards = []

    for requirement in case.get("requirements", []):
        if not requirement.get("must_have", True):
            continue

        summary = str(requirement.get("summary", "")).strip()
        summary = summary or str(requirement.get("id", "Requirement"))
        pages = requirement.get("pages") or [
            case["pages"][0]["page"]
        ]
        page = pages[0]
        evidence = _keywords(requirement) or summary

        cards.append({
            "title": summary[:100],
            "goal": f"Deliver the requirement: {summary}",
            "acceptance_criteria": [
                f"Implementation covers {evidence} and is verified."
            ],
            "dependencies": [],
            "prd_section": f"Page {page}",
            "possible_duplicate": False,
        })

    ambiguities = []

    for ambiguity in case.get("expected_ambiguities", []):
        topic = str(ambiguity.get("topic", "")).strip()
        topic = topic or str(ambiguity.get("id", "Ambiguity"))
        evidence = _keywords(ambiguity)
        ambiguities.append(
            f"{topic}: {evidence}" if evidence else topic
        )

    return {"cards": cards, "ambiguities": ambiguities}


def make_mock_completer():
    """Return the offline, deterministic model stand-in."""

    def complete(*, messages: list[dict], case: dict):
        return mock_completion(case)

    return complete


def make_live_completer(model_id: str):
    """Return a completer that calls production ``llm`` for one model."""

    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("model_id must be a non-empty string")

    if len(model_id) > MAX_MODEL_ID_LENGTH:
        raise ValueError(
            f"model_id must be at most {MAX_MODEL_ID_LENGTH} characters"
        )

    def complete(*, messages: list[dict], case: dict):
        import llm
        from schemas import Breakdown

        previous = os.environ.get("GROQ_MODELS")
        os.environ["GROQ_MODELS"] = model_id

        try:
            return llm.structured_completion(
                messages=messages,
                response_model=Breakdown,
                max_retries=0,
                temperature=0,
                max_completion_tokens=8192,
            )
        finally:
            if previous is None:
                os.environ.pop("GROQ_MODELS", None)
            else:
                os.environ["GROQ_MODELS"] = previous

    return complete


def _as_candidate(output) -> dict | None:
    if isinstance(output, dict):
        return output

    dump = getattr(output, "model_dump", None)

    if callable(dump):
        return dump()

    return None


def _run_case(
    case: dict,
    complete,
    messages: list[dict],
    retries: int,
    repeat: int,
    prompt_hash: str,
) -> dict:
    attempts = 0
    candidate = None
    error_type = None

    for _ in range(retries + 1):
        attempts += 1

        try:
            output = complete(messages=messages, case=case)
        except Exception as error:
            candidate = None
            error_type = type(error).__name__ or "Exception"
            continue

        candidate = _as_candidate(output)

        if validate_breakdown(candidate)["valid"]:
            error_type = None
            break

        error_type = "InvalidSchema"

    return {
        "case_id": case["id"],
        "language": case["language"],
        "category": case["category"],
        "repeat": repeat,
        "attempts": attempts,
        "prompt_sha256": prompt_hash,
        "candidate": candidate,
        "error_type": error_type,
        "score": score_case(case, candidate),
    }


def _validate_run_options(
    model_id: str,
    repeats: int,
    retries: int,
    mode: str,
    cases: list[dict],
    prompt_variant: str = DEFAULT_PROMPT_VARIANT,
) -> None:
    if mode not in {"mock", "live"}:
        raise ValueError("mode must be 'mock' or 'live'")

    if prompt_variant not in PROMPT_VARIANTS:
        raise ValueError(
            "prompt_variant must be one of: "
            + ", ".join(PROMPT_VARIANTS)
        )

    if not isinstance(model_id, str) or not model_id.strip():
        raise ValueError("model_id must be a non-empty string")

    if len(model_id) > MAX_MODEL_ID_LENGTH:
        raise ValueError(
            f"model_id must be at most {MAX_MODEL_ID_LENGTH} characters"
        )

    if (
        not isinstance(repeats, int)
        or isinstance(repeats, bool)
        or repeats < 1
        or repeats > MAX_REPEATS
    ):
        raise ValueError(
            f"repeats must be an integer between 1 and {MAX_REPEATS}"
        )

    if (
        not isinstance(retries, int)
        or isinstance(retries, bool)
        or retries < 0
        or retries > MAX_RETRIES
    ):
        raise ValueError(
            f"retries must be an integer between 0 and {MAX_RETRIES}"
        )

    if not cases:
        raise ValueError("at least one case is required")


def run_evaluation(
    cases: list[dict],
    model_id: str,
    completer=None,
    repeats: int = 1,
    retries: int = 0,
    dataset_path: str | Path = DEFAULT_DATASET,
    mode: str = "mock",
    generated_at: str | None = None,
    prompt_variant: str = DEFAULT_PROMPT_VARIANT,
) -> dict:
    """Run selected cases against one model and aggregate the scores.

    ``completer`` is injected so tests never touch the network. When omitted,
    the deterministic mock completer is used. ``prompt_variant`` selects the
    production baseline prompt or the experimental split instruction.
    """

    _validate_run_options(
        model_id,
        repeats,
        retries,
        mode,
        cases,
        prompt_variant,
    )
    complete = completer or make_mock_completer()

    if generated_at is None:
        generated_at = datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )

    records = []

    for case in cases:
        messages = build_case_messages(case, prompt_variant)
        prompt_hash = messages_sha256(messages)

        for repeat in range(1, repeats + 1):
            records.append(
                _run_case(
                    case,
                    complete,
                    messages,
                    retries,
                    repeat,
                    prompt_hash,
                )
            )

    return {
        "evaluation": "prd-breakdown",
        "mode": mode,
        "label_status": LABEL_STATUS,
        "generated_at": generated_at,
        "metadata": {
            "dataset_path": str(dataset_path),
            "dataset_sha256": dataset_sha256(dataset_path),
            "model_id": model_id,
            "python_version": platform.python_version(),
            "scorer_version": SCORER_VERSION,
            "prompt_source": (
                "prd_prompt.build_prd_messages"
                if prompt_variant == "baseline"
                else "evals.prd_eval.build_experimental_messages"
            ),
        },
        "config": {
            "case_ids": [case["id"] for case in cases],
            "cases": len(cases),
            "repeats": repeats,
            "retries": retries,
            "temperature": 0,
            "max_completion_tokens": 8192,
            "prompt_variant": prompt_variant,
        },
        "results": records,
        "aggregate": summarize_scores(
            [record["score"] for record in records]
        ),
    }


def write_results(result: dict, output_dir: str | Path) -> Path:
    """Write the reproducible JSON result file and return its path."""

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "results.json"
    path.write_text(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Validate the synthetic PRD cases, optionally score a saved "
            "Breakdown JSON file, or run the mocked PRD evaluation. The "
            "runner is offline unless --live is passed explicitly."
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
    parser.add_argument(
        "--run",
        action="store_true",
        help="Run the evaluation runner (mock model by default)",
    )
    parser.add_argument(
        "--case-id",
        action="append",
        default=None,
        dest="case_ids",
        help="Run only this case id; repeat to select several",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help=f"Run at most N selected cases (1-{MAX_CASES})",
    )
    parser.add_argument(
        "--repeats",
        type=int,
        default=1,
        help=f"Repeat each case N times (1-{MAX_REPEATS})",
    )
    parser.add_argument(
        "--retries",
        type=int,
        default=0,
        help=f"Retry failed or invalid outputs N times (0-{MAX_RETRIES})",
    )
    parser.add_argument(
        "--model",
        default=None,
        help=(
            "Explicit model id for the run "
            f"(mock default: {MOCK_MODEL_ID})"
        ),
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for results.json",
    )
    parser.add_argument(
        "--prompt-variant",
        choices=PROMPT_VARIANTS,
        default=DEFAULT_PROMPT_VARIANT,
        help=(
            "Prompt under test (default: baseline; the production prompt "
            "is always baseline)"
        ),
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Call the configured model provider (requires --model)",
    )

    return parser.parse_args(argv)


def _runner_arguments_present(arguments: argparse.Namespace) -> bool:
    return any((
        arguments.live,
        arguments.model is not None,
        arguments.output_dir is not None,
        arguments.case_ids is not None,
        arguments.limit is not None,
        arguments.repeats != 1,
        arguments.retries != 0,
        arguments.prompt_variant != DEFAULT_PROMPT_VARIANT,
    ))


def _run(arguments: argparse.Namespace, cases: list[dict]) -> int:
    if arguments.live and not arguments.model:
        print(
            "--live requires an explicit --model id",
            file=sys.stderr,
        )
        return 2

    if arguments.live and not os.environ.get("GROQ_API_KEY"):
        print(
            "--live requires GROQ_API_KEY to be set in the environment",
            file=sys.stderr,
        )
        return 2

    model_id = arguments.model or MOCK_MODEL_ID
    mode = "live" if arguments.live else "mock"

    try:
        selected = select_cases(
            cases,
            case_ids=arguments.case_ids,
            limit=arguments.limit,
        )
        _validate_run_options(
            model_id,
            arguments.repeats,
            arguments.retries,
            mode,
            selected,
            arguments.prompt_variant,
        )
    except ValueError as error:
        print(f"Invalid runner options: {error}", file=sys.stderr)
        return 2

    completer = (
        make_live_completer(model_id)
        if mode == "live"
        else make_mock_completer()
    )

    try:
        result = run_evaluation(
            selected,
            model_id,
            completer=completer,
            repeats=arguments.repeats,
            retries=arguments.retries,
            dataset_path=arguments.dataset,
            mode=mode,
            prompt_variant=arguments.prompt_variant,
        )
        output_dir = arguments.output_dir or (
            RESULTS_DIR
            / (
                f"prd-{mode}-"
                + datetime.now(timezone.utc).strftime(
                    "%Y%m%dT%H%M%S%fZ"
                )
            )
        )
        path = write_results(result, output_dir)
    except (OSError, ValueError) as error:
        print(f"Evaluation failed: {error}", file=sys.stderr)
        return 1

    print(f"Mode: {mode}")
    print(f"Prompt variant: {arguments.prompt_variant}")
    print(f"Model: {model_id}")
    print(f"Selected cases: {len(selected)}")
    print(f"Runs: {len(result['results'])}")
    print(f"Aggregate: {result['aggregate']}")
    print(f"JSON results: {path}")
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    if not arguments.run and _runner_arguments_present(arguments):
        print(
            "Runner options require --run",
            file=sys.stderr,
        )
        return 2

    if arguments.run and arguments.score_case is not None:
        print(
            "--run cannot be combined with --score-case",
            file=sys.stderr,
        )
        return 2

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

    if arguments.run:
        return _run(arguments, cases)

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
