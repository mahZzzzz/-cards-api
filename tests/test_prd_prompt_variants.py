"""Deterministic BEFORE/AFTER tests for the PRD prompt variant.

Every model response is a local Python function. No test calls Groq, loads a
model, reads the application database or touches the network.
"""

import copy
import json
from pathlib import Path

import pytest

import prd_prompt
from evals import prd_eval


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests" / "fixtures" / "prd_prompt_golden.json"


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def make_case(case_id="PRD-VARIANT-01"):
    return {
        "id": case_id,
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
                "keyword_groups": [["log in"], ["email"], ["password"]],
            }
        ],
        "card_count": {"min": 1, "max": 2},
        "expected_ambiguities": [],
        "notes": "Synthetic prompt-variant fixture.",
        "synthetic": True,
        "label_status": "synthetic-unreviewed",
    }


def write_dataset(tmp_path, cases):
    path = tmp_path / "cases.jsonl"
    path.write_text(
        "\n".join(
            json.dumps(case, ensure_ascii=False) for case in cases
        )
        + "\n",
        encoding="utf-8",
    )
    return path


def test_baseline_variant_is_the_unchanged_production_prompt():
    fixture = load_fixture()
    case = make_case()

    assert prd_eval.DEFAULT_PROMPT_VARIANT == "baseline"
    assert prd_eval.PROMPT_BUILDERS["baseline"] is prd_prompt.build_prd_messages
    assert prd_prompt.build_prd_messages(fixture["sections"]) == fixture["messages"]
    assert prd_eval.build_case_messages(case) == prd_eval.build_case_messages(
        case,
        "baseline",
    )
    assert prd_eval.build_case_messages(case) == prd_prompt.build_prd_messages(
        prd_eval.case_sections(case)
    )


def test_experimental_variant_changes_exactly_one_system_instruction():
    case = make_case()
    baseline = prd_eval.build_case_messages(case, "baseline")
    experimental = prd_eval.build_case_messages(case, "experimental")

    assert len(baseline) == len(experimental) == 2
    assert baseline[0]["role"] == experimental[0]["role"] == "system"
    assert baseline[1] == experimental[1]

    baseline_lines = baseline[0]["content"].splitlines()
    experimental_lines = experimental[0]["content"].splitlines()

    assert len(baseline_lines) == len(experimental_lines)

    changed = [
        (before, after)
        for before, after in zip(baseline_lines, experimental_lines)
        if before != after
    ]

    assert changed == [
        (
            prd_eval.BASELINE_SPLIT_INSTRUCTION,
            prd_eval.EXPERIMENTAL_SPLIT_INSTRUCTION,
        )
    ]
    assert prd_eval.BASELINE_SPLIT_INSTRUCTION not in experimental[0]["content"]
    assert prd_eval.EXPERIMENTAL_SPLIT_INSTRUCTION in experimental[0]["content"]


def test_experimental_variant_does_not_mutate_its_inputs():
    case = make_case()
    original_case = copy.deepcopy(case)
    baseline = prd_eval.build_case_messages(case, "baseline")
    original_messages = copy.deepcopy(baseline)

    prd_eval.build_case_messages(case, "experimental")

    assert case == original_case
    assert baseline == original_messages


def test_runner_keeps_model_cases_scoring_and_retries_identical(tmp_path):
    case = make_case()
    dataset = write_dataset(tmp_path, [case])
    options = {
        "model_id": "mock/test",
        "repeats": 2,
        "retries": 1,
        "dataset_path": dataset,
        "mode": "mock",
        "generated_at": "2026-01-01T00:00:00+00:00",
    }

    def complete(*, messages, case):
        return prd_eval.mock_completion(case)

    baseline = prd_eval.run_evaluation(
        [case],
        completer=complete,
        prompt_variant="baseline",
        **options,
    )
    experimental = prd_eval.run_evaluation(
        [case],
        completer=complete,
        prompt_variant="experimental",
        **options,
    )

    assert baseline["metadata"]["model_id"] == experimental["metadata"]["model_id"]
    assert (
        baseline["metadata"]["dataset_sha256"]
        == experimental["metadata"]["dataset_sha256"]
    )

    baseline_config = {
        key: value
        for key, value in baseline["config"].items()
        if key != "prompt_variant"
    }
    experimental_config = {
        key: value
        for key, value in experimental["config"].items()
        if key != "prompt_variant"
    }

    assert baseline_config == experimental_config
    assert baseline["config"]["prompt_variant"] == "baseline"
    assert experimental["config"]["prompt_variant"] == "experimental"

    def without_prompt_hash(records):
        return [
            {
                key: value
                for key, value in record.items()
                if key != "prompt_sha256"
            }
            for record in records
        ]

    assert without_prompt_hash(baseline["results"]) == without_prompt_hash(
        experimental["results"]
    )
    assert [record["prompt_sha256"] for record in baseline["results"]] != [
        record["prompt_sha256"] for record in experimental["results"]
    ]
    assert baseline["aggregate"] == experimental["aggregate"]

    assert (
        baseline["metadata"]["prompt_source"]
        == "prd_prompt.build_prd_messages"
    )
    assert (
        experimental["metadata"]["prompt_source"]
        == "evals.prd_eval.build_experimental_messages"
    )


def test_unknown_prompt_variant_is_rejected(tmp_path):
    case = make_case()
    dataset = write_dataset(tmp_path, [case])

    with pytest.raises(ValueError, match="prompt_variant"):
        prd_eval.build_case_messages(case, "other")

    with pytest.raises(ValueError, match="prompt_variant"):
        prd_eval.run_evaluation(
            [case],
            model_id="mock/test",
            dataset_path=dataset,
            prompt_variant="other",
        )


def test_cli_selects_the_experimental_prompt_without_live_calls(
    tmp_path,
    monkeypatch,
):
    dataset = write_dataset(tmp_path, [make_case()])
    output_dir = tmp_path / "out"

    def fail_live(*args, **kwargs):
        raise AssertionError("live model must not be called")

    monkeypatch.setattr(prd_eval, "make_live_completer", fail_live)

    exit_code = prd_eval.main([
        "--run",
        "--dataset",
        str(dataset),
        "--output-dir",
        str(output_dir),
        "--prompt-variant",
        "experimental",
    ])

    assert exit_code == 0

    payload = json.loads(
        (output_dir / "results.json").read_text(encoding="utf-8")
    )

    assert payload["mode"] == "mock"
    assert payload["config"]["prompt_variant"] == "experimental"
    assert (
        payload["metadata"]["prompt_source"]
        == "evals.prd_eval.build_experimental_messages"
    )
    assert payload["metadata"]["model_id"] == prd_eval.MOCK_MODEL_ID
