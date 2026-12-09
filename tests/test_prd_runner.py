"""Tests for the mocked PRD evaluation runner.

Every model response here is a local Python function. No test calls Groq,
loads a model, reads the application database or touches the network.
"""

import ast
import copy
import json
import os
from pathlib import Path

import pytest

from evals import prd_eval


ROOT = Path(__file__).resolve().parents[1]


def make_case(case_id="PRD-TEST-01"):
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
        "notes": "Synthetic runner fixture.",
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


def valid_candidate(case):
    return prd_eval.mock_completion(case)


def test_select_cases_filters_ids_then_applies_a_bounded_limit():
    cases = [make_case("A"), make_case("B"), make_case("C")]

    selected = prd_eval.select_cases(
        cases,
        case_ids=["C", "A"],
        limit=1,
    )

    assert [case["id"] for case in selected] == ["C"]


def test_select_cases_rejects_unknown_ids_and_unbounded_limits():
    cases = [make_case("A")]

    with pytest.raises(ValueError, match="unknown case"):
        prd_eval.select_cases(cases, case_ids=["MISSING"])

    with pytest.raises(ValueError, match="limit"):
        prd_eval.select_cases(cases, limit=0)

    with pytest.raises(ValueError, match="limit"):
        prd_eval.select_cases(cases, limit=prd_eval.MAX_CASES + 1)


def test_runner_scores_repeats_and_writes_an_aggregate(tmp_path):
    cases = [make_case("PRD-A"), make_case("PRD-B")]
    dataset = write_dataset(tmp_path, cases)

    result = prd_eval.run_evaluation(
        cases,
        model_id="mock/test",
        repeats=2,
        retries=0,
        dataset_path=dataset,
        generated_at="2026-01-01T00:00:00+00:00",
    )

    assert result["mode"] == "mock"
    assert len(result["results"]) == 4
    assert result["aggregate"]["cases"] == 4
    assert result["aggregate"]["schema_valid"] == 4
    assert result["metadata"]["model_id"] == "mock/test"
    assert result["metadata"]["dataset_sha256"] == prd_eval.dataset_sha256(
        dataset
    )

    for record in result["results"]:
        assert record["candidate"] is not None
        assert record["attempts"] == 1
        assert record["error_type"] is None
        assert record["score"]["schema"]["valid"] is True
        assert record["score"]["case_id"] == record["case_id"]


def test_runner_uses_the_production_prompt_and_records_its_hash(tmp_path):
    case = make_case()
    dataset = write_dataset(tmp_path, [case])
    captured = {}

    def complete(*, messages, case):
        captured["messages"] = messages
        return valid_candidate(case)

    result = prd_eval.run_evaluation(
        [case],
        model_id="mock/test",
        completer=complete,
        dataset_path=dataset,
        generated_at="2026-01-01T00:00:00+00:00",
    )

    expected = prd_eval.build_case_messages(case)

    assert captured["messages"] == expected
    assert "[Page 1]" in captured["messages"][1]["content"]
    assert result["results"][0]["prompt_sha256"] == (
        prd_eval.messages_sha256(expected)
    )


def test_runner_retries_an_invalid_schema_then_succeeds(tmp_path):
    case = make_case()
    dataset = write_dataset(tmp_path, [case])
    calls = []

    def complete(*, messages, case):
        calls.append(messages)
        if len(calls) == 1:
            return {"cards": [{"title": ""}], "ambiguities": []}
        return valid_candidate(case)

    result = prd_eval.run_evaluation(
        [case],
        model_id="mock/test",
        completer=complete,
        retries=1,
        dataset_path=dataset,
        generated_at="2026-01-01T00:00:00+00:00",
    )

    record = result["results"][0]

    assert record["attempts"] == 2
    assert record["error_type"] is None
    assert record["score"]["schema"]["valid"] is True
    assert len(calls) == 2


def test_runner_records_error_type_only_and_never_the_message(tmp_path):
    secret = "sk-test-never-store-this"
    case = make_case()
    dataset = write_dataset(tmp_path, [case])

    def complete(*, messages, case):
        raise RuntimeError(f"provider failed with {secret}")

    result = prd_eval.run_evaluation(
        [case],
        model_id="mock/test",
        completer=complete,
        retries=2,
        dataset_path=dataset,
        generated_at="2026-01-01T00:00:00+00:00",
    )

    record = result["results"][0]
    payload = json.dumps(result, ensure_ascii=False)

    assert record["attempts"] == 3
    assert record["error_type"] == "RuntimeError"
    assert record["candidate"] is None
    assert record["score"]["schema"]["valid"] is False
    assert secret not in payload


def test_runner_rejects_unbounded_repeats_and_retries(tmp_path):
    case = make_case()
    dataset = write_dataset(tmp_path, [case])

    for kwargs in (
        {"repeats": 0},
        {"repeats": prd_eval.MAX_REPEATS + 1},
        {"retries": -1},
        {"retries": prd_eval.MAX_RETRIES + 1},
    ):
        with pytest.raises(ValueError):
            prd_eval.run_evaluation(
                [case],
                model_id="mock/test",
                dataset_path=dataset,
                **kwargs,
            )


def test_cli_defaults_to_mock_and_writes_results(tmp_path, monkeypatch):
    case = make_case()
    dataset = write_dataset(tmp_path, [case])
    output_dir = tmp_path / "out"
    monkeypatch.setenv("GROQ_API_KEY", "sk-test-never-store-this")

    def fail_live(*args, **kwargs):
        raise AssertionError("live model must not be called")

    monkeypatch.setattr(prd_eval, "make_live_completer", fail_live)

    exit_code = prd_eval.main([
        "--run",
        "--dataset",
        str(dataset),
        "--output-dir",
        str(output_dir),
        "--limit",
        "1",
        "--repeats",
        "1",
    ])

    assert exit_code == 0

    payload = json.loads(
        (output_dir / "results.json").read_text(encoding="utf-8")
    )
    text = json.dumps(payload, ensure_ascii=False)

    assert payload["mode"] == "mock"
    assert payload["metadata"]["model_id"] == prd_eval.MOCK_MODEL_ID
    assert len(payload["results"]) == 1
    assert payload["aggregate"]["cases"] == 1
    assert "sk-test-never-store-this" not in text
    assert "GROQ_API_KEY" not in text


def test_cli_live_requires_an_explicit_model(tmp_path, monkeypatch):
    dataset = write_dataset(tmp_path, [make_case()])
    output_dir = tmp_path / "out"

    def fail_live(*args, **kwargs):
        raise AssertionError("live model must not be called")

    monkeypatch.setattr(prd_eval, "make_live_completer", fail_live)

    exit_code = prd_eval.main([
        "--run",
        "--live",
        "--dataset",
        str(dataset),
        "--output-dir",
        str(output_dir),
    ])

    assert exit_code == 2
    assert not output_dir.exists()


def test_cli_rejects_runner_options_without_run(tmp_path):
    dataset = write_dataset(tmp_path, [make_case()])

    assert prd_eval.main([
        "--live",
        "--dataset",
        str(dataset),
    ]) == 2


def test_cli_rejects_unbounded_options(tmp_path):
    dataset = write_dataset(tmp_path, [make_case()])

    common = [
        "--run",
        "--dataset",
        str(dataset),
        "--output-dir",
        str(tmp_path / "out"),
    ]

    for extra in (
        ["--limit", "0"],
        ["--repeats", "99"],
        ["--retries", "-1"],
        ["--model", "x" * (prd_eval.MAX_MODEL_ID_LENGTH + 1)],
        ["--case-id", "UNKNOWN-CASE"],
    ):
        assert prd_eval.main(common + extra) == 2


def test_live_completer_selects_one_model_and_restores_environment(
    monkeypatch,
):
    import llm

    seen = {}

    def fake_structured_completion(**kwargs):
        seen["model_env"] = os.environ.get("GROQ_MODELS")
        seen["kwargs"] = kwargs
        return valid_candidate(make_case())

    monkeypatch.setattr(
        llm,
        "structured_completion",
        fake_structured_completion,
    )
    monkeypatch.setenv("GROQ_MODELS", "original/configured")

    complete = prd_eval.make_live_completer("explicit/model")
    candidate = complete(messages=[], case=make_case())

    assert candidate["cards"]
    assert seen["model_env"] == "explicit/model"
    assert seen["kwargs"]["max_retries"] == 0
    assert seen["kwargs"]["temperature"] == 0
    assert os.environ["GROQ_MODELS"] == "original/configured"


def test_runner_does_not_mutate_cases(tmp_path):
    cases = [make_case("A"), make_case("B")]
    dataset = write_dataset(tmp_path, cases)
    original = copy.deepcopy(cases)

    prd_eval.run_evaluation(
        cases,
        model_id="mock/test",
        dataset_path=dataset,
        generated_at="2026-01-01T00:00:00+00:00",
    )

    assert cases == original


def test_runner_module_has_no_runtime_or_network_imports_at_import_time():
    tree = ast.parse(
        (ROOT / "evals" / "prd_eval.py").read_text(encoding="utf-8")
    )
    imported = set()

    for node in tree.body:
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])

    forbidden = {"llm", "database", "app", "embeddings", "groq", "openai"}

    assert not (imported & forbidden), sorted(imported & forbidden)


def test_prompt_helper_imports_are_side_effect_free():
    tree = ast.parse(
        (ROOT / "prd_prompt.py").read_text(encoding="utf-8")
    )
    imported = set()

    for node in tree.body:
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])

    assert imported == {"json", "pathlib", "schemas"}
