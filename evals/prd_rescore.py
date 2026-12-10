"""Offline re-scoring of saved PRD evaluation runs.

Re-scoring reads a saved ``results.json``, re-scores the stored candidates with
the current scorer and labels, and writes a separate directory. Historical
files are read-only inputs: nothing here rewrites them, and nothing calls a
model, the API, the database or the network.

Run from the repository root:

    python -m evals.prd_rescore \
        --source evals/results/prd_20b_multireq_baseline \
        --source evals/results/prd_20b_multireq_experimental \
        --output-dir evals/results/prd_rescore_20261210
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


from evals.prd_eval import (  # noqa: E402
    DEFAULT_DATASET,
    RESULTS_DIR,
    dataset_sha256,
    load_cases,
)
from evals.prd_scoring import (  # noqa: E402
    SCORER_VERSION,
    score_case,
    summarize_scores,
)


# The label revision that changed scoring outcomes, recorded so a re-scored
# file never looks like a fresh model run.
LABEL_REVISION = {
    "date": "2026-12-10",
    "status": "synthetic-unreviewed",
    "cases": {
        "PRD-FA-04": (
            "notification terminology aliases: Persian synonyms "
            "(اطلاع‌رسانی, اختصاص) and English translations"
        ),
        "PRD-EN-06": (
            "R3 aliases for invalid credentials, failed authentication "
            "and non-disclosure wording"
        ),
    },
}


def _prompt_variant(run: dict) -> str:
    """Resolve the prompt variant, including legacy files without the field."""

    config = run.get("config") or {}
    variant = config.get("prompt_variant")

    if variant:
        return variant

    source = str((run.get("metadata") or {}).get("prompt_source", ""))

    return "experimental" if "experimental" in source else "baseline"


def _format(value) -> str:
    if value is None:
        return "n/a"

    if isinstance(value, bool):
        return "yes" if value else "no"

    if isinstance(value, float):
        return f"{value:.4f}"

    return str(value)


def rescore_run(
    result: dict,
    *,
    cases: list[dict] | None = None,
    source_name: str | None = None,
    dataset_path: str | Path = DEFAULT_DATASET,
    generated_at: str | None = None,
) -> dict:
    """Return a re-scored copy of one saved run."""

    if not isinstance(result, dict):
        raise ValueError("saved run must be a JSON object")

    records = result.get("results")

    if not isinstance(records, list) or not records:
        raise ValueError("saved run has no results to re-score")

    by_id = {case["id"]: case for case in (cases or load_cases(dataset_path))}
    unknown = sorted({
        record.get("case_id")
        for record in records
        if record.get("case_id") not in by_id
    })

    if unknown:
        raise ValueError(
            "saved run references unknown case id(s): " + ", ".join(unknown)
        )

    if generated_at is None:
        generated_at = datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        )

    rescored_records = []
    scores = []

    for record in records:
        score = score_case(
            by_id[record["case_id"]],
            record.get("candidate"),
        )
        scores.append(score)
        rescored_records.append({
            **record,
            "score": score,
            "historical_score": record.get("score"),
        })

    metadata = dict(result.get("metadata") or {})
    metadata.update({
        "source_run": source_name,
        "source_dataset_sha256": metadata.get("dataset_sha256"),
        "dataset_path": str(dataset_path),
        "dataset_sha256": dataset_sha256(dataset_path),
        "scorer_version": SCORER_VERSION,
        "source_scorer_version": (
            metadata.get("scorer_version") or "unversioned (pre-2.0)"
        ),
        "label_revision_status": LABEL_REVISION["status"],
        "revised_labels": LABEL_REVISION,
        "rescored_at": generated_at,
    })

    return {
        **result,
        "mode": "rescore",
        "generated_at": generated_at,
        "metadata": metadata,
        "prompt_variant": _prompt_variant(result),
        "results": rescored_records,
        "historical_aggregate": result.get("aggregate"),
        "aggregate": summarize_scores(scores),
    }


def write_rescore_output(run: dict, output_dir: str | Path) -> Path:
    """Write ``<output_dir>/<source run>/results.json`` and return the path."""

    source_name = (run.get("metadata") or {}).get("source_run")

    if not source_name:
        raise ValueError("re-scored run has no metadata.source_run")

    directory = Path(output_dir) / source_name
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "results.json"
    path.write_text(
        json.dumps(run, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    return path


def _scoring_effect_rows(runs: list[dict]) -> list[tuple[str, str, str, str, str]]:
    """Rows where the revised scorer changed a result for the same candidate."""

    rows = []

    for run in runs:
        run_name = (run.get("metadata") or {}).get("source_run") or "?"

        for record in run["results"]:
            old = record.get("historical_score") or {}
            new = record["score"]
            comparisons = (
                (
                    "requirement coverage",
                    (old.get("requirement_coverage") or {}).get("coverage"),
                    new["requirement_coverage"]["coverage"],
                ),
                (
                    "testability",
                    (old.get("testability") or {}).get("average_score"),
                    new["testability"]["average_score"],
                ),
                (
                    "page attribution",
                    (old.get("page_attribution") or {}).get("accuracy"),
                    new["page_attribution"]["accuracy"],
                ),
            )

            for label, before, after in comparisons:
                if before != after:
                    rows.append((
                        run_name,
                        record["case_id"],
                        label,
                        _format(before),
                        _format(after),
                    ))

    return rows


def _pairs(runs: list[dict]) -> list[tuple[dict, dict]]:
    """Pair a baseline and an experimental run with one model and case set."""

    pairs = []
    used = set()

    for index, first in enumerate(runs):
        if index in used:
            continue

        for other_index in range(index + 1, len(runs)):
            second = runs[other_index]

            if other_index in used:
                continue

            same_model = (
                (first.get("metadata") or {}).get("model_id")
                == (second.get("metadata") or {}).get("model_id")
            )
            same_cases = set(
                (first.get("config") or {}).get("case_ids") or []
            ) == set((second.get("config") or {}).get("case_ids") or [])
            variants = {first["prompt_variant"], second["prompt_variant"]}

            if same_model and same_cases and variants == {
                "baseline",
                "experimental",
            }:
                baseline = (
                    first
                    if first["prompt_variant"] == "baseline"
                    else second
                )
                experimental = (
                    second
                    if baseline is first
                    else first
                )
                pairs.append((baseline, experimental))
                used.update({index, other_index})
                break

    return pairs


def _metric_value(aggregate: dict, key: str):
    return (aggregate or {}).get(key)


def build_report(runs: list[dict]) -> str:
    """Build a markdown report that separates scoring from prompt effects."""

    lines = [
        "# PRD re-scoring report",
        "",
        "Offline re-score of saved candidates. No model was called: every "
        "number below comes from an existing saved draft.",
        "",
        "## Provenance",
        "",
        f"- Scorer version: `{SCORER_VERSION}`",
        f"- Dataset SHA-256: `{dataset_sha256()}`",
        f"- Label revision ({LABEL_REVISION['date']}, "
        f"{LABEL_REVISION['status']}):",
    ]

    for case_id, note in LABEL_REVISION["cases"].items():
        lines.append(f"  - `{case_id}`: {note}")

    lines.extend([
        "",
        "## 1. Scoring effect (same candidates, old scorer vs revised scorer)",
        "",
        "These differences are produced by the scorer and labels only. They are "
        "not model improvements.",
        "",
        "| Run | Case | Metric | Historical | Revised |",
        "|---|---|---|---:|---:|",
    ])

    rows = _scoring_effect_rows(runs)

    if rows:
        lines.extend(
            f"| `{run}` | `{case}` | {metric} | {before} | {after} |"
            for run, case, metric, before, after in rows
        )
    else:
        lines.append("| — | — | no change | — | — |")

    lines.extend([
        "",
        "## 2. Prompt effect (revised scorer, baseline vs experimental)",
        "",
        "Only runs with the same model and the same case set are paired. A "
        "delta here is the prompt's effect under the current scoring rules.",
        "",
    ])

    pairs = _pairs(runs)

    if not pairs:
        lines.append(
            "No paired baseline/experimental run exists in this re-score: "
            "no paired baseline is available, so no delta is reported."
        )
    else:
        metrics = (
            ("requirement coverage", "requirement_coverage"),
            ("testability", "testability"),
            ("page attribution", "page_attribution"),
            ("atomicity", "atomicity"),
            ("language fidelity", "language_fidelity"),
            ("card count in range", "card_count_in_range_rate"),
        )

        for baseline, experimental in pairs:
            model = baseline["metadata"].get("model_id")
            case_ids = ", ".join(sorted(baseline["config"]["case_ids"]))
            lines.extend([
                f"### `{model}` on {case_ids}",
                "",
                "| Metric | Baseline | Experimental | Delta |",
                "|---|---:|---:|---:|",
            ])

            for label, key in metrics:
                before = _metric_value(baseline["aggregate"], key)
                after = _metric_value(experimental["aggregate"], key)
                delta = (
                    f"{after - before:+.4f}"
                    if isinstance(before, (int, float))
                    and isinstance(after, (int, float))
                    else "n/a"
                )
                lines.append(
                    f"| {label} | {_format(before)} | {_format(after)} "
                    f"| {delta} |"
                )

            lines.append("")

    lines.extend([
        "## 3. Notable per-case results (revised scorer)",
        "",
        "Only cases where a dimension is below 1.0 are listed, so the aggregate "
        "cannot hide a single bad case.",
        "",
        "| Run | Case | Coverage | Testability | Atomicity | Language fidelity |",
        "|---|---|---:|---:|---:|---:|",
    ])

    notable = []

    for run in runs:
        run_name = (run.get("metadata") or {}).get("source_run") or "?"

        for record in run["results"]:
            score = record["score"]
            coverage = score["requirement_coverage"]["coverage"]
            testability = score["testability"]["average_score"]
            atomicity = score["atomicity"]["score"]
            language = score["language_fidelity"]["score"]

            if any(
                value is not None and value < 1.0
                for value in (coverage, testability, atomicity, language)
            ):
                notable.append(
                    f"| `{run_name}` | `{record['case_id']}` "
                    f"| {_format(coverage)} | {_format(testability)} "
                    f"| {_format(atomicity)} | {_format(language)} |"
                )

    lines.extend(notable or ["| — | — | — | — | — | — |"])

    lines.extend([
        "",
        "## Limitations",
        "",
        "- One repeat per case: no run-to-run variance is measured.",
        "- Labels remain synthetic and unreviewed.",
        "- Requirement coverage is lexical; the synonyms were added by hand.",
        "- `language_fidelity` and `atomicity` are new, so they have no "
        "historical value to compare against.",
        "- A changed model identifier cannot be distinguished from a changed "
        "provider build; the id is recorded exactly as saved.",
        "",
    ])

    return "\n".join(lines)


def _write_report(runs: list[dict], output_dir: str | Path) -> Path:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "report.md"
    path.write_text(build_report(runs), encoding="utf-8")
    return path


def _run_path(value: str) -> Path:
    path = Path(value)

    if path.is_dir():
        path = path / "results.json"

    return path


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Re-score saved PRD evaluation runs offline and write a new "
            "results directory plus a report."
        )
    )
    parser.add_argument(
        "--source",
        action="append",
        required=True,
        help="Saved run directory or results.json; repeat for several runs",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help="New directory for re-scored results and report.md",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET,
        help="JSONL case dataset (default: evals/prd_cases.jsonl)",
    )

    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    arguments = _parse_args(argv)

    try:
        cases = load_cases(arguments.dataset)
    except (OSError, ValueError) as error:
        print(f"Dataset validation failed: {error}", file=sys.stderr)
        return 1

    output_dir = arguments.output_dir or (
        RESULTS_DIR
        / f"prd-rescore-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    )

    runs = []

    for source in arguments.source:
        path = _run_path(source)

        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            print(f"Could not read {path}: {error}", file=sys.stderr)
            return 1

        try:
            run = rescore_run(
                saved,
                cases=cases,
                source_name=path.parent.name,
                dataset_path=arguments.dataset,
            )
        except ValueError as error:
            print(f"Could not re-score {path}: {error}", file=sys.stderr)
            return 1

        written = write_rescore_output(run, output_dir)
        print(f"Re-scored: {written}")
        runs.append(run)

    report_path = _write_report(runs, output_dir)
    print(f"Report: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
