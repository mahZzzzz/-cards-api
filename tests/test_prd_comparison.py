"""Tests for comparing saved PRD evaluation runs.

A paired comparison is only valid inside one model and one case set: the same
cases let the scores be compared, and the same model keeps the prompt variant
the only intended difference. Reading the saved JSON is the only I/O here: no
test calls a model, starts the API or touches the network.
"""

import json
from pathlib import Path

import pytest

import evals.prd_eval as prd_eval


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evals" / "results"


def load_result(name):
    path = RESULTS / name / "results.json"
    return json.loads(path.read_text(encoding="utf-8"))


def comparison_guard():
    guard = getattr(prd_eval, "assert_comparable", None)

    if guard is None:
        pytest.fail(
            "evals.prd_eval.assert_comparable() is not implemented yet: "
            "runs over different case sets or models must not be compared."
        )

    return guard


def test_saved_runs_have_the_documented_case_sets():
    """The fixture assumptions for the mismatch tests are checked separately."""

    pilot = load_result("prd_120b_pilot")
    multireq = load_result("prd_20b_multireq_baseline")

    assert pilot["config"]["case_ids"] == ["PRD-EN-01", "PRD-EN-02"]
    assert set(multireq["config"]["case_ids"]) == {"PRD-FA-04", "PRD-EN-06"}
    assert pilot["config"]["case_ids"] != multireq["config"]["case_ids"]


def test_comparison_accepts_same_model_and_case_set():
    """Baseline and experimental for one model on the same cases are comparable."""

    baseline = load_result("prd_20b_pilot")
    experimental = load_result("prd_20b_experimental_pilot")

    assert same_model_and_cases(baseline, experimental)
    assert comparison_guard()(baseline, experimental) is None


def same_model_and_cases(first, second):
    return (
        first["metadata"]["model_id"] == second["metadata"]["model_id"]
        and set(first["config"]["case_ids"]) == set(second["config"]["case_ids"])
    )


def test_comparison_rejects_mismatched_case_ids():
    """A 2-case English pilot must not be compared with a 2-case multi-requirement run."""

    pilot = load_result("prd_120b_pilot")
    multireq = load_result("prd_20b_multireq_baseline")

    with pytest.raises(ValueError, match="case"):
        comparison_guard()(pilot, multireq)


def test_comparison_rejects_mismatched_model_ids():
    """Two different models are not a paired comparison, even on the same cases."""

    twenty = load_result("prd_20b_pilot")
    hundred = load_result("prd_120b_pilot")

    assert set(twenty["config"]["case_ids"]) == set(hundred["config"]["case_ids"])

    with pytest.raises(ValueError, match="model"):
        comparison_guard()(twenty, hundred)
