"""Offline duplicate-detection evaluation for the PRD draft flag.

This module is deliberately separate from the application runtime:

- It never writes to ``cards.db``.
- It never calls Groq or any HTTP API.
- It loads the configured sentence-transformer with
  ``local_files_only=True`` and sets Hugging Face offline flags, so a missing
  cache produces a blocker instead of an implicit download.
- Results are preliminary because the dataset labels are synthetic and
  unreviewed.

Run from the repository root:

    python evals/duplicate_eval.py

or:

    python -m evals.duplicate_eval
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import platform
import subprocess
import sys
from collections import Counter
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# Support both ``python evals/duplicate_eval.py`` and
# ``python -m evals.duplicate_eval`` from the repository root.
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from evals.scoring import (  # noqa: E402
    DEFAULT_THRESHOLDS,
    evaluate,
    select_threshold,
    sweep_thresholds,
)


DEFAULT_DATASET = ROOT / "evals" / "duplicate_pairs.jsonl"
RESULTS_DIR = ROOT / "evals" / "results"
BASELINE_THRESHOLD = 0.50
DEFAULT_MAX_FPR = 0.05

CONDITIONS = {
    "A": {
        "name": "title_only",
        "description": "new title vs existing title",
    },
    "B": {
        "name": "title_plus_goal",
        "description": "new title + goal vs existing title",
    },
    "C": {
        "name": "title_plus_goal_vs_title_plus_description",
        "description": (
            "new title + goal vs existing title + description"
        ),
    },
}

REQUIRED_PAIR_FIELDS = {
    "id",
    "split",
    "language",
    "category",
    "new",
    "existing",
    "label",
}

DOWNLOAD_COMMAND_PREFIX = (
    'python -c "from sentence_transformers import SentenceTransformer;'
)

DISCLAIMER = (
    "PRELIMINARY: the labels are synthetic and unreviewed. These are not "
    "independently validated real-world ground-truth measurements, and the "
    "production duplicate behaviour is unchanged."
)


class ModelUnavailableError(RuntimeError):
    """The configured model is not present in the local cache."""

    def __init__(self, model_name: str, cause: Exception | None = None):
        command = download_command(model_name)
        message = (
            f"Sentence-transformer model {model_name!r} is not available in "
            "the local cache. The evaluation runner loads with "
            "local_files_only=True and never downloads weights automatically.\n"
            "For a separately approved download, run:\n"
            f"  {command}"
        )

        if cause is not None:
            message += f"\nCause: {type(cause).__name__}: {cause}"

        super().__init__(message)


def download_command(model_name: str) -> str:
    """Return the exact command that would populate the local cache."""

    return (
        f"{DOWNLOAD_COMMAND_PREFIX} "
        f"SentenceTransformer('{model_name}')"
        '"'
    )


# ---------------------------------------------------------------------------
# Dataset
# ---------------------------------------------------------------------------


def load_pairs(path: str | Path = DEFAULT_DATASET) -> list[dict]:
    """Load and validate labelled pairs from JSONL."""

    dataset_path = Path(path)
    pairs = []
    seen_ids = set()

    with dataset_path.open(encoding="utf-8") as handle:
        for line_number, raw_line in enumerate(handle, start=1):
            line = raw_line.strip()

            if not line:
                continue

            try:
                pair = json.loads(line)
            except json.JSONDecodeError as error:
                raise ValueError(
                    f"line {line_number}: invalid JSON: {error.msg}"
                ) from error

            if not isinstance(pair, dict):
                raise ValueError(
                    f"line {line_number}: each record must be an object"
                )

            missing = REQUIRED_PAIR_FIELDS - pair.keys()

            if missing:
                raise ValueError(
                    f"line {line_number}: missing required fields: "
                    + ", ".join(sorted(missing))
                )

            _validate_pair(pair, line_number)

            pair_id = pair["id"]

            if pair_id in seen_ids:
                raise ValueError(
                    f"line {line_number}: duplicate id {pair_id!r}"
                )

            seen_ids.add(pair_id)
            pairs.append(pair)

    return pairs


def _validate_pair(pair: dict, line_number: int) -> None:
    if pair["split"] not in {"dev", "confirmation"}:
        raise ValueError(
            f"line {line_number}: split must be dev or confirmation"
        )

    if pair["label"] not in (0, 1):
        raise ValueError(f"line {line_number}: label must be 0 or 1")

    if not isinstance(pair["new"], dict) or not isinstance(
        pair["existing"], dict
    ):
        raise ValueError(
            f"line {line_number}: new and existing must be objects"
        )

    new = pair["new"]
    existing = pair["existing"]

    if not str(new.get("title", "")).strip():
        raise ValueError(f"line {line_number}: new.title is required")

    if not str(new.get("goal", "")).strip():
        raise ValueError(f"line {line_number}: new.goal is required")

    if not str(existing.get("title", "")).strip():
        raise ValueError(f"line {line_number}: existing.title is required")

    if "description" not in existing:
        raise ValueError(
            f"line {line_number}: existing.description is required"
        )


def dataset_sha256(path: str | Path = DEFAULT_DATASET) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def summarize_dataset(pairs: list[dict]) -> dict:
    splits = Counter(pair["split"] for pair in pairs)
    languages = Counter(pair["language"] for pair in pairs)
    categories = Counter(pair["category"] for pair in pairs)
    labels = Counter(pair["label"] for pair in pairs)

    return {
        "pairs": len(pairs),
        "splits": dict(sorted(splits.items())),
        "languages": dict(sorted(languages.items())),
        "categories": dict(sorted(categories.items())),
        "labels": {
            "positive": labels.get(1, 0),
            "negative": labels.get(0, 0),
        },
    }


# ---------------------------------------------------------------------------
# Text construction and scoring
# ---------------------------------------------------------------------------


def _clean(value: object) -> str:
    return str(value or "").strip()


def _join(parts: list[object]) -> str:
    return "\n".join(part for part in (_clean(item) for item in parts) if part)


def build_texts(pair: dict, condition: str) -> tuple[str, str]:
    """Return ``(new_text, existing_text)`` for one comparison condition."""

    if condition not in CONDITIONS:
        raise ValueError(
            "condition must be one of: " + ", ".join(sorted(CONDITIONS))
        )

    new = pair["new"]
    existing = pair["existing"]

    if condition == "A":
        return _clean(new["title"]), _clean(existing["title"])

    if condition == "B":
        return (
            _join([new["title"], new["goal"]]),
            _clean(existing["title"]),
        )

    return (
        _join([new["title"], new["goal"]]),
        _join([existing["title"], existing.get("description")]),
    )


def _cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise ValueError("embedding dimensions do not match")

    dot = sum(
        float(a) * float(b)
        for a, b in zip(left, right)
    )
    left_norm = math.sqrt(sum(float(value) ** 2 for value in left))
    right_norm = math.sqrt(sum(float(value) ** 2 for value in right))

    if left_norm == 0 or right_norm == 0:
        return 0.0

    return dot / (left_norm * right_norm)


def score_pairs(
    pairs: list[dict],
    model,
    condition: str,
) -> list[dict]:
    """Embed every pair once and return labelled cosine scores."""

    if condition not in CONDITIONS:
        raise ValueError(
            "condition must be one of: " + ", ".join(sorted(CONDITIONS))
        )

    if not pairs:
        return []

    new_texts = []
    existing_texts = []

    for pair in pairs:
        new_text, existing_text = build_texts(pair, condition)
        new_texts.append(new_text)
        existing_texts.append(existing_text)

    vectors = model.encode(
        new_texts + existing_texts,
        convert_to_tensor=False,
        normalize_embeddings=True,
    )

    if hasattr(vectors, "tolist"):
        vectors = vectors.tolist()

    vectors = [
        [float(value) for value in vector]
        for vector in vectors
    ]

    if len(vectors) != len(pairs) * 2:
        raise ValueError(
            "the embedding model returned an unexpected number of vectors"
        )

    split_at = len(pairs)
    records = []

    for index, pair in enumerate(pairs):
        score = _cosine(vectors[index], vectors[split_at + index])

        records.append({
            "id": pair["id"],
            "split": pair["split"],
            "language": pair["language"],
            "category": pair["category"],
            "label": pair["label"],
            "score": round(score, 6),
            "condition": condition,
        })

    return records


# ---------------------------------------------------------------------------
# Summaries and split isolation
# ---------------------------------------------------------------------------


def _records_for_split(records: list[dict], split: str) -> list[dict]:
    return [record for record in records if record["split"] == split]


def _metrics_for_records(records: list[dict], threshold: float) -> dict:
    return evaluate(
        [record["label"] for record in records],
        [record["score"] for record in records],
        threshold,
    )


def summarize_by_language(
    records: list[dict],
    threshold: float,
) -> dict[str, dict]:
    """Evaluate English, Persian and cross-language subsets separately."""

    grouped = {}

    for record in records:
        grouped.setdefault(record["language"], []).append(record)

    ordered_languages = [
        language
        for language in ("en", "fa", "mixed")
        if language in grouped
    ]
    ordered_languages += sorted(set(grouped) - set(ordered_languages))

    return {
        language: _metrics_for_records(grouped[language], threshold)
        for language in ordered_languages
    }


def summarize_condition(
    records: list[dict],
    condition: str,
    max_fpr: float = DEFAULT_MAX_FPR,
) -> dict:
    """Select on dev only, then report confirmation at that threshold."""

    if condition not in CONDITIONS:
        raise ValueError(
            "condition must be one of: " + ", ".join(sorted(CONDITIONS))
        )

    dev = _records_for_split(records, "dev")
    confirmation = _records_for_split(records, "confirmation")

    selection = select_threshold(
        [record["label"] for record in dev],
        [record["score"] for record in dev],
        thresholds=DEFAULT_THRESHOLDS,
        max_fpr=max_fpr,
    )

    selected_threshold = (
        selection["threshold"] if selection is not None else None
    )

    confirmation_selected = (
        _metrics_for_records(confirmation, selected_threshold)
        if selected_threshold is not None
        else None
    )

    selected_breakdown = (
        summarize_by_language(confirmation, selected_threshold)
        if selected_threshold is not None
        else None
    )

    return {
        "condition": condition,
        "name": CONDITIONS[condition]["name"],
        "description": CONDITIONS[condition]["description"],
        "dev": {
            "baseline": _metrics_for_records(dev, BASELINE_THRESHOLD),
            "sweep": sweep_thresholds(
                [record["label"] for record in dev],
                [record["score"] for record in dev],
                DEFAULT_THRESHOLDS,
            ),
            "selection": selection,
            "selected": selection,
            "by_language": {
                "baseline": summarize_by_language(dev, BASELINE_THRESHOLD),
                "selected": (
                    summarize_by_language(dev, selected_threshold)
                    if selected_threshold is not None
                    else None
                ),
            },
        },
        "confirmation": {
            "baseline": _metrics_for_records(
                confirmation,
                BASELINE_THRESHOLD,
            ),
            "selected": confirmation_selected,
            "by_language": {
                "baseline": summarize_by_language(
                    confirmation,
                    BASELINE_THRESHOLD,
                ),
                "selected": selected_breakdown,
            },
        },
    }


# ---------------------------------------------------------------------------
# Metadata and result assembly
# ---------------------------------------------------------------------------


def _git_value(*arguments: str) -> str:
    try:
        completed = subprocess.run(
            ["git", *arguments],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"

    value = completed.stdout.strip()

    if completed.returncode != 0 or not value:
        return "unknown"

    return value


def _package_version(package_name: str) -> str | None:
    try:
        return importlib_metadata.version(package_name)
    except importlib_metadata.PackageNotFoundError:
        return None


def collect_metadata(
    model_name: str,
    dataset_path: str | Path = DEFAULT_DATASET,
) -> dict:
    return {
        "dataset_path": str(dataset_path),
        "dataset_sha256": dataset_sha256(dataset_path),
        "model_id": model_name,
        "branch": _git_value("rev-parse", "--abbrev-ref", "HEAD"),
        "commit": _git_value("rev-parse", "HEAD"),
        "python_version": platform.python_version(),
        "sentence_transformers_version": _package_version(
            "sentence-transformers"
        ),
    }


def run_evaluation(
    pairs: list[dict],
    model,
    dataset_path: str | Path = DEFAULT_DATASET,
    metadata: dict | None = None,
    max_fpr: float = DEFAULT_MAX_FPR,
    generated_at: str | None = None,
    model_name: str | None = None,
) -> dict:
    """Score all three conditions and build a serialisable result."""

    if generated_at is None:
        generated_at = datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )

    if metadata is None:
        metadata = collect_metadata(
            model_name or "unknown",
            dataset_path,
        )
    else:
        metadata = dict(metadata)
        metadata.setdefault("dataset_path", str(dataset_path))
        metadata.setdefault(
            "dataset_sha256",
            dataset_sha256(dataset_path),
        )

    predictions = {}
    conditions = {}

    for condition in CONDITIONS:
        records = score_pairs(pairs, model, condition)
        predictions[condition] = records
        conditions[condition] = summarize_condition(
            records,
            condition,
            max_fpr=max_fpr,
        )

    return {
        "preliminary": True,
        "label_status": "synthetic-unreviewed",
        "disclaimer": DISCLAIMER,
        "generated_at": generated_at,
        "metadata": metadata,
        "config": {
            "conditions": {
                key: dict(value)
                for key, value in CONDITIONS.items()
            },
            "thresholds": list(DEFAULT_THRESHOLDS),
            "baseline_threshold": BASELINE_THRESHOLD,
            "max_fpr": max_fpr,
            "normalized_embeddings": True,
            "model_loading": "local_files_only",
            "selection_policy": (
                "dev only; max recall under FPR <= max_fpr; "
                "ties go to the higher threshold"
            ),
            "confirmation_policy": (
                "untouched until a dev threshold is selected"
            ),
        },
        "dataset": summarize_dataset(pairs),
        "conditions": conditions,
        "predictions": predictions,
    }


# ---------------------------------------------------------------------------
# Markdown report
# ---------------------------------------------------------------------------


def _fmt(value) -> str:
    if value is None:
        return "n/a"

    if isinstance(value, float):
        return f"{value:.3f}"

    return str(value)


def _metrics_row(label: str, metrics: dict) -> str:
    return (
        f"| {label} | {metrics['threshold']:.2f} "
        f"| {metrics['tp']} | {metrics['fp']} "
        f"| {metrics['fn']} | {metrics['tn']} "
        f"| {_fmt(metrics['precision'])} "
        f"| {_fmt(metrics['recall'])} "
        f"| {_fmt(metrics['false_positive_rate'])} "
        f"| {_fmt(metrics['f1'])} "
        f"| {_fmt(metrics['flag_rate'])} |"
    )


def _language_table(
    breakdown: dict[str, dict] | None,
    threshold_label: str,
) -> list[str]:
    lines = [
        f"#### Confirmation by language ({threshold_label})",
        "",
        (
            "| Language | n | Positive | Negative | TP | FP | FN | TN "
            "| Precision | Recall | FPR | F1 | Flag rate |"
        ),
        (
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
        ),
    ]

    if not breakdown:
        lines.append(
            "| n/a | 0 | 0 | 0 | 0 | 0 | 0 | 0 "
            "| n/a | n/a | n/a | n/a | n/a |"
        )
        return lines

    for language, metrics in breakdown.items():
        lines.append(
            f"| {language} | {metrics['support']} "
            f"| {metrics['positives']} | {metrics['negatives']} "
            f"| {metrics['tp']} | {metrics['fp']} "
            f"| {metrics['fn']} | {metrics['tn']} "
            f"| {_fmt(metrics['precision'])} "
            f"| {_fmt(metrics['recall'])} "
            f"| {_fmt(metrics['false_positive_rate'])} "
            f"| {_fmt(metrics['f1'])} "
            f"| {_fmt(metrics['flag_rate'])} |"
        )

    return lines


def build_report(result: dict) -> str:
    metadata = result.get("metadata", {})
    dataset = result.get("dataset", {})

    lines = [
        "# Duplicate-Detection Evaluation",
        "",
        f"> **{result.get('disclaimer', DISCLAIMER)}**",
        "",
        f"Generated: `{result.get('generated_at', 'unknown')}`",
        "",
        "## Metadata",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Dataset | `{metadata.get('dataset_path', 'unknown')}` |",
        f"| Dataset SHA-256 | `{metadata.get('dataset_sha256', 'unknown')}` |",
        f"| Model | `{metadata.get('model_id', 'unknown')}` |",
        f"| Branch | `{metadata.get('branch', 'unknown')}` |",
        f"| Commit | `{metadata.get('commit', 'unknown')}` |",
        f"| Python | `{metadata.get('python_version', 'unknown')}` |",
        (
            "| sentence-transformers | "
            f"`{metadata.get('sentence_transformers_version', 'unknown')}` |"
        ),
        "",
        "## Dataset",
        "",
        (
            f"- Pairs: **{dataset.get('pairs', 0)}** "
            f"({dataset.get('labels', {}).get('positive', 0)} positive, "
            f"{dataset.get('labels', {}).get('negative', 0)} negative)"
        ),
        f"- Splits: `{dataset.get('splits', {})}`",
        f"- Languages: `{dataset.get('languages', {})}`",
        f"- Categories: `{dataset.get('categories', {})}`",
        "",
        "## Method",
        "",
        (
            "Each pair is embedded with the configured multilingual "
            "sentence-transformer, using normalized embeddings and cosine "
            "similarity. Thresholds are swept from 0.30 to 0.90. A candidate "
            "is selected on the **dev** split only using the pre-registered "
            "rule: keep FPR at or below "
            f"{result.get('config', {}).get('max_fpr', DEFAULT_MAX_FPR):.2f}, "
            "maximise recall, then break ties toward the higher threshold. "
            "The confirmation split is evaluated only after selection."
        ),
        "",
    ]

    for condition_key in ("A", "B", "C"):
        condition = result.get("conditions", {}).get(condition_key)

        if condition is None:
            continue

        dev = condition["dev"]
        confirmation = condition["confirmation"]
        selection = dev.get("selection")
        selected_threshold = (
            selection["threshold"] if selection is not None else None
        )

        lines.extend([
            f"### Condition {condition_key} — {condition['description']}",
            "",
            f"Selected on dev: **{_fmt(selected_threshold)}**",
            "",
            (
                "| Split | Threshold | TP | FP | FN | TN | Precision "
                "| Recall | FPR | F1 | Flag rate |"
            ),
            (
                "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"
            ),
            _metrics_row("Dev baseline", dev["baseline"]),
        ])

        if dev.get("selected") is not None:
            lines.append(_metrics_row("Dev selected", dev["selected"]))

        lines.append(
            _metrics_row("Confirmation baseline", confirmation["baseline"])
        )

        if confirmation.get("selected") is not None:
            lines.append(
                _metrics_row(
                    "Confirmation selected",
                    confirmation["selected"],
                )
            )
        else:
            lines.append(
                "| Confirmation selected | n/a | n/a | n/a | n/a | n/a "
                "| n/a | n/a | n/a | n/a | n/a |"
            )

        lines.append("")

        if confirmation.get("selected") is not None:
            lines.extend(
                _language_table(
                    confirmation["by_language"]["selected"],
                    f"selected threshold {_fmt(selected_threshold)}",
                )
            )
        else:
            lines.extend(
                _language_table(
                    confirmation["by_language"]["baseline"],
                    "baseline threshold 0.50; no dev candidate",
                )
            )

        lines.append("")

    lines.extend([
        "## Limitations",
        "",
        "- The labels are synthetic and unreviewed; they were written for "
        "coverage, not collected from a real board.",
        "- The dataset has only 40 pairs. With 24 negatives, one false "
        "positive moves FPR by roughly 4.2 percentage points.",
        "- The cross-language subset encodes a product-policy assumption and "
        "should be interpreted separately from English and Persian results.",
        "- The evaluation uses the configured model but does not prove that "
        "the production threshold should change.",
        "- Production duplicate detection remains title-only at threshold "
        "0.50 under `embeddings.py`; this runner does not modify it.",
        "",
        "## Reproduction",
        "",
        "```bash",
        "python evals/duplicate_eval.py",
        "```",
        "",
        "The runner loads the model with `local_files_only=True`. If weights "
        "are absent it stops with a blocker and a separate download command.",
        "",
    ])

    return "\n".join(lines)


def write_reports(result: dict, output_dir: str | Path) -> tuple[Path, Path]:
    """Write ``results.json`` and ``report.md`` and return their paths."""

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)

    json_path = directory / "results.json"
    markdown_path = directory / "report.md"

    json_path.write_text(
        json.dumps(
            result,
            ensure_ascii=False,
            indent=2,
            allow_nan=False,
        )
        + "\n",
        encoding="utf-8",
    )
    markdown_path.write_text(
        build_report(result) + "\n",
        encoding="utf-8",
    )

    return json_path, markdown_path


# ---------------------------------------------------------------------------
# Local model loading
# ---------------------------------------------------------------------------


def resolve_model_name() -> str:
    """Read the model ID from the production embedding module."""

    from embeddings import MODEL_NAME

    return MODEL_NAME


def _load_sentence_transformer(model_name: str):
    """Load the configured model from cache only, with networking disabled."""

    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"

    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(
        model_name,
        local_files_only=True,
    )


def load_local_model(
    model_name: str | None = None,
    loader=None,
):
    """Load the model from the local cache, or raise a clear blocker."""

    name = model_name or resolve_model_name()
    choose_loader = loader or _load_sentence_transformer

    try:
        return choose_loader(name)
    except Exception as error:
        raise ModelUnavailableError(name, cause=error) from error


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Run the offline duplicate-detection evaluation. "
            "No model download and no API call."
        )
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
        help="JSONL pair dataset (default: evals/duplicate_pairs.jsonl)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="Directory for results.json and report.md",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="Override the configured sentence-transformer model ID",
    )
    parser.add_argument(
        "--max-fpr",
        type=float,
        default=DEFAULT_MAX_FPR,
        help="FPR budget for dev threshold selection (default: 0.05)",
    )

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        model_name = arguments.model or resolve_model_name()
        model = load_local_model(model_name)
    except ModelUnavailableError as error:
        print(f"Model unavailable: {error}", file=sys.stderr)
        print(
            "No download was attempted. Run the printed command only after "
            "a separate download approval.",
            file=sys.stderr,
        )
        return 2

    try:
        pairs = load_pairs(arguments.dataset)
        metadata = collect_metadata(model_name, arguments.dataset)
        result = run_evaluation(
            pairs,
            model,
            dataset_path=arguments.dataset,
            metadata=metadata,
            max_fpr=arguments.max_fpr,
            model_name=model_name,
        )
        output_dir = arguments.output_dir or (
            RESULTS_DIR
            / f"duplicate-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')}"
        )
        json_path, markdown_path = write_reports(result, output_dir)
    except (OSError, ValueError) as error:
        print(f"Evaluation failed: {error}", file=sys.stderr)
        return 1

    print(f"Model: {model_name}")
    print(f"Dataset: {arguments.dataset} ({len(pairs)} pairs)")

    for condition_key in ("A", "B", "C"):
        summary = result["conditions"][condition_key]
        selection = summary["dev"]["selection"]
        threshold = selection["threshold"] if selection is not None else None
        print(
            f"Condition {condition_key} selected threshold: "
            f"{_fmt(threshold)}"
        )

    print(f"JSON report: {json_path}")
    print(f"Markdown report: {markdown_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
