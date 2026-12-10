"""Tests for offline re-scoring of saved PRD runs.

Re-scoring writes a new directory, keeps every historical file untouched and
records enough provenance to tell a scorer change apart from a prompt change.
No test calls a model or the network.
"""

import importlib
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "evals" / "results"
BASELINE_RUN = RESULTS / "prd_20b_multireq_baseline"
EXPERIMENTAL_RUN = RESULTS / "prd_20b_multireq_experimental"


def rescore_module():
    try:
        return importlib.import_module("evals.prd_rescore")
    except ModuleNotFoundError:
        pytest.fail("evals/prd_rescore.py is not implemented yet")


def load_run(directory):
    return json.loads((directory / "results.json").read_text(encoding="utf-8"))


def test_rescore_recomputes_coverage_with_the_revised_labels():
    module = rescore_module()
    source = load_run(EXPERIMENTAL_RUN)

    rescored = module.rescore_run(source, source_name=EXPERIMENTAL_RUN.name)
    by_case = {record["case_id"]: record for record in rescored["results"]}

    assert by_case["PRD-FA-04"]["score"]["requirement_coverage"]["coverage"] == (
        pytest.approx(1.0)
    )
    assert by_case["PRD-EN-06"]["score"]["requirement_coverage"]["coverage"] == (
        pytest.approx(1.0)
    )


def test_rescore_preserves_candidates_and_historical_scores():
    module = rescore_module()
    source = load_run(EXPERIMENTAL_RUN)

    rescored = module.rescore_run(source, source_name=EXPERIMENTAL_RUN.name)

    assert rescored["historical_aggregate"] == source["aggregate"]
    for old, new in zip(source["results"], rescored["results"]):
        assert new["candidate"] == old["candidate"]
        assert new["attempts"] == old["attempts"]
        assert new["historical_score"] == old["score"]


def test_rescore_records_scorer_version_dataset_hash_and_label_revision():
    module = rescore_module()
    source = load_run(EXPERIMENTAL_RUN)

    rescored = module.rescore_run(source, source_name=EXPERIMENTAL_RUN.name)
    metadata = rescored["metadata"]

    assert metadata["scorer_version"] == module.SCORER_VERSION
    assert metadata["dataset_sha256"] == module.dataset_sha256()
    assert metadata["source_run"] == EXPERIMENTAL_RUN.name
    assert set(metadata["revised_labels"]["cases"]) == {
        "PRD-FA-04",
        "PRD-EN-06",
    }
    assert metadata["label_revision_status"] == "synthetic-unreviewed"


def test_rescore_writes_a_new_directory_and_leaves_the_source_untouched(tmp_path):
    module = rescore_module()
    source_path = EXPERIMENTAL_RUN / "results.json"
    before = source_path.read_bytes()

    run = module.rescore_run(
        load_run(EXPERIMENTAL_RUN),
        source_name=EXPERIMENTAL_RUN.name,
    )
    written = module.write_rescore_output(run, tmp_path)

    assert written == tmp_path / EXPERIMENTAL_RUN.name / "results.json"
    assert written.is_file()
    assert json.loads(written.read_text(encoding="utf-8"))["mode"] == "rescore"
    assert source_path.read_bytes() == before


def test_report_separates_scoring_effects_from_prompt_effects():
    module = rescore_module()
    baseline = module.rescore_run(
        load_run(BASELINE_RUN),
        source_name=BASELINE_RUN.name,
    )
    experimental = module.rescore_run(
        load_run(EXPERIMENTAL_RUN),
        source_name=EXPERIMENTAL_RUN.name,
    )

    report = module.build_report([baseline, experimental])

    assert "# PRD re-scoring report" in report
    assert "Scoring effect" in report
    assert "Prompt effect" in report
    assert "PRD-FA-04" in report
    assert module.SCORER_VERSION in report
    assert module.dataset_sha256() in report


def test_report_marks_an_unpaired_run_instead_of_inventing_a_delta():
    module = rescore_module()
    only = module.rescore_run(
        load_run(EXPERIMENTAL_RUN),
        source_name=EXPERIMENTAL_RUN.name,
    )

    report = module.build_report([only])

    assert "no paired baseline" in report
