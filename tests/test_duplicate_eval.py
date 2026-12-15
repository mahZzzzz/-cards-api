"""Tests for the offline duplicate-detection evaluation runner.

Every test uses a fake embedding model. No test loads a real
sentence-transformer, downloads weights, calls an API or writes to the
application database.
"""

import copy
import json
from pathlib import Path

import pytest

import evals.duplicate_eval as duplicate_eval


ROOT = Path(__file__).resolve().parents[1]
DATASET = ROOT / "evals" / "duplicate_pairs.jsonl"


class FakeModel:
    """Deterministic stand-in for a SentenceTransformer."""

    def __init__(self, vectors=None):
        self.vectors = vectors or {}
        self.calls = []

    def encode(self, texts, **kwargs):
        self.calls.append((list(texts), dict(kwargs)))
        return [
            self.vectors.get(text, [1.0, 0.0])
            for text in texts
        ]


def make_record(
    pair_id,
    split,
    label,
    score,
    language="en",
    category="true_duplicate_en",
):
    return {
        "id": pair_id,
        "split": split,
        "language": language,
        "category": category,
        "label": label,
        "score": score,
    }


# ---------------------------------------------------------------------------
# Dataset parsing
# ---------------------------------------------------------------------------


def test_load_pairs_reads_the_full_dataset():
    pairs = duplicate_eval.load_pairs(DATASET)

    assert len(pairs) == 40
    assert {pair["split"] for pair in pairs} == {"dev", "confirmation"}


def test_load_pairs_rejects_malformed_json(tmp_path):
    path = tmp_path / "broken.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")

    with pytest.raises(ValueError, match="line 1"):
        duplicate_eval.load_pairs(path)


def test_load_pairs_rejects_missing_fields(tmp_path):
    path = tmp_path / "incomplete.jsonl"
    path.write_text(
        json.dumps({"id": "x", "split": "dev"}) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="missing required fields"):
        duplicate_eval.load_pairs(path)


def test_load_pairs_rejects_duplicate_ids(tmp_path):
    pair = {
        "id": "same-id",
        "split": "dev",
        "language": "en",
        "category": "true_duplicate_en",
        "new": {"title": "A", "goal": "B"},
        "existing": {"title": "C", "description": "D"},
        "label": 1,
        "notes": "E",
    }
    path = tmp_path / "duplicate.jsonl"
    path.write_text(
        json.dumps(pair) + "\n" + json.dumps(pair) + "\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate id"):
        duplicate_eval.load_pairs(path)


def test_dataset_hash_is_stable_and_sha256_shaped():
    first = duplicate_eval.dataset_sha256(DATASET)
    second = duplicate_eval.dataset_sha256(DATASET)

    assert first == second
    assert len(first) == 64
    assert all(character in "0123456789abcdef" for character in first)


def test_dataset_summary_counts_splits_classes_and_languages():
    summary = duplicate_eval.summarize_dataset(
        duplicate_eval.load_pairs(DATASET)
    )

    assert summary["pairs"] == 40
    assert summary["splits"] == {"dev": 30, "confirmation": 10}
    assert summary["labels"] == {"positive": 16, "negative": 24}
    assert summary["languages"] == {"en": 22, "fa": 15, "mixed": 3}


# ---------------------------------------------------------------------------
# Text construction
# ---------------------------------------------------------------------------


def sample_pair():
    return {
        "new": {"title": "  New title ", "goal": " New goal  "},
        "existing": {"title": " Old title ", "description": " Old desc  "},
    }


def test_condition_a_uses_titles_only():
    assert duplicate_eval.build_texts(sample_pair(), "A") == (
        "New title",
        "Old title",
    )


def test_condition_b_adds_the_new_goal():
    assert duplicate_eval.build_texts(sample_pair(), "B") == (
        "New title\nNew goal",
        "Old title",
    )


def test_condition_c_adds_goal_and_existing_description():
    assert duplicate_eval.build_texts(sample_pair(), "C") == (
        "New title\nNew goal",
        "Old title\nOld desc",
    )


def test_condition_c_omits_blank_description_cleanly():
    pair = sample_pair()
    pair["existing"]["description"] = "   "

    assert duplicate_eval.build_texts(pair, "C") == (
        "New title\nNew goal",
        "Old title",
    )


def test_unknown_condition_is_rejected():
    with pytest.raises(ValueError, match="condition"):
        duplicate_eval.build_texts(sample_pair(), "D")


# ---------------------------------------------------------------------------
# Scoring with a fake model
# ---------------------------------------------------------------------------


def test_score_pairs_uses_normalized_cosine_similarity():
    pairs = [
        {
            "id": "pos",
            "split": "dev",
            "language": "en",
            "category": "true_duplicate_en",
            "new": {"title": "dup one", "goal": "goal"},
            "existing": {"title": "dup two", "description": "desc"},
            "label": 1,
        },
        {
            "id": "neg",
            "split": "dev",
            "language": "en",
            "category": "unrelated_negative",
            "new": {"title": "different", "goal": "goal"},
            "existing": {"title": "dup two", "description": "desc"},
            "label": 0,
        },
    ]

    model = FakeModel(
        {
            "dup one": [1.0, 0.0],
            "dup two": [1.0, 0.0],
            "different": [0.0, 1.0],
        }
    )

    records = duplicate_eval.score_pairs(pairs, model, "A")

    assert [record["score"] for record in records] == [1.0, 0.0]
    assert [record["label"] for record in records] == [1, 0]
    assert all(record["condition"] == "A" for record in records)

    texts, kwargs = model.calls[0]
    assert texts == ["dup one", "different", "dup two", "dup two"]
    assert kwargs["normalize_embeddings"] is True
    assert kwargs["convert_to_tensor"] is False


def test_score_pairs_handles_unnormalized_vectors():
    pairs = [
        {
            "id": "pos",
            "split": "dev",
            "language": "en",
            "category": "true_duplicate_en",
            "new": {"title": "left", "goal": "g"},
            "existing": {"title": "right", "description": "d"},
            "label": 1,
        }
    ]
    model = FakeModel({"left": [2.0, 0.0], "right": [10.0, 0.0]})

    records = duplicate_eval.score_pairs(pairs, model, "A")

    assert records[0]["score"] == pytest.approx(1.0)


# ---------------------------------------------------------------------------
# Threshold selection and split isolation
# ---------------------------------------------------------------------------


def test_selection_uses_dev_only_and_confirmation_is_untouched():
    records = [
        make_record("d-pos-1", "dev", 1, 0.90),
        make_record("d-pos-2", "dev", 1, 0.80),
        make_record("d-neg-1", "dev", 0, 0.20),
        make_record("d-neg-2", "dev", 0, 0.10),
        make_record("c-pos-1", "confirmation", 1, 0.90),
        make_record("c-neg-1", "confirmation", 0, 0.10),
    ]

    result = duplicate_eval.summarize_condition(
        records,
        condition="A",
        max_fpr=0.0,
    )

    assert result["dev"]["selection"]["threshold"] == pytest.approx(0.80)
    assert result["confirmation"]["selected"]["threshold"] == pytest.approx(0.80)
    assert result["confirmation"]["selected"]["tp"] == 1
    assert result["confirmation"]["selected"]["tn"] == 1

    mutated = copy.deepcopy(records)
    for record in mutated:
        if record["split"] == "confirmation":
            record["score"] = 0.01

    mutated_result = duplicate_eval.summarize_condition(
        mutated,
        condition="A",
        max_fpr=0.0,
    )

    assert (
        mutated_result["dev"]["selection"]["threshold"]
        == result["dev"]["selection"]["threshold"]
    )
    assert mutated_result["confirmation"]["selected"]["tp"] == 0
    assert mutated_result["confirmation"]["selected"]["fn"] == 1


def test_no_eligible_dev_threshold_means_no_confirmation_candidate():
    records = [
        make_record("d-pos", "dev", 1, 0.90),
        make_record("d-neg", "dev", 0, 0.90),
        make_record("c-pos", "confirmation", 1, 0.90),
        make_record("c-neg", "confirmation", 0, 0.10),
    ]

    result = duplicate_eval.summarize_condition(
        records,
        condition="B",
        max_fpr=0.0,
    )

    assert result["dev"]["selection"] is None
    assert result["confirmation"]["selected"] is None
    assert result["confirmation"]["baseline"]["threshold"] == pytest.approx(0.50)


def test_language_breakdown_keeps_english_persian_and_mixed_separate():
    records = [
        make_record("en-pos", "confirmation", 1, 0.90, language="en"),
        make_record("en-neg", "confirmation", 0, 0.10, language="en"),
        make_record("fa-pos", "confirmation", 1, 0.80, language="fa"),
        make_record("fa-neg", "confirmation", 0, 0.20, language="fa"),
        make_record(
            "x-pos",
            "confirmation",
            1,
            0.70,
            language="mixed",
            category="true_duplicate_cross_language",
        ),
    ]

    breakdown = duplicate_eval.summarize_by_language(records, 0.50)

    assert set(breakdown) == {"en", "fa", "mixed"}
    assert breakdown["en"]["precision"] == pytest.approx(1.0)
    assert breakdown["fa"]["recall"] == pytest.approx(1.0)
    assert breakdown["mixed"]["false_positive_rate"] is None


# ---------------------------------------------------------------------------
# Model loading without downloads
# ---------------------------------------------------------------------------


def test_injected_loader_is_used_without_importing_a_model():
    sentinel = object()

    loaded = duplicate_eval.load_local_model(
        "fake-model",
        loader=lambda name: sentinel,
    )

    assert loaded is sentinel


def test_missing_cache_raises_a_blocker_with_the_download_command():
    def failing_loader(name):
        raise OSError("not in cache")

    with pytest.raises(duplicate_eval.ModelUnavailableError) as error:
        duplicate_eval.load_local_model("fake-model", loader=failing_loader)

    message = str(error.value)
    assert "local_files_only" in message
    assert "fake-model" in message
    assert "SentenceTransformer(" in message
    assert duplicate_eval.DOWNLOAD_COMMAND_PREFIX in message


# ---------------------------------------------------------------------------
# Report generation
# ---------------------------------------------------------------------------


def fake_result():
    pairs = duplicate_eval.load_pairs(DATASET)
    model = FakeModel()

    return duplicate_eval.run_evaluation(
        pairs,
        model,
        dataset_path=DATASET,
        metadata={
            "dataset_path": "evals/duplicate_pairs.jsonl",
            "dataset_sha256": duplicate_eval.dataset_sha256(DATASET),
            "model_id": "fake-model-for-tests",
            "branch": "test-branch",
            "commit": "0" * 40,
            "python_version": "3.12.0",
            "sentence_transformers_version": "test",
        },
        generated_at="2026-12-09T00:00:00+00:00",
    )


def test_run_evaluation_marks_results_preliminary_and_records_metadata():
    result = fake_result()

    assert result["preliminary"] is True
    assert result["label_status"] == "synthetic-unreviewed"
    assert result["metadata"]["model_id"] == "fake-model-for-tests"
    assert result["metadata"]["dataset_sha256"] == duplicate_eval.dataset_sha256(
        DATASET
    )
    assert set(result["conditions"]) == {"A", "B", "C"}
    assert set(result["predictions"]) == {"A", "B", "C"}
    assert len(result["predictions"]["A"]) == 40


def test_report_is_preliminary_and_contains_all_conditions():
    report = duplicate_eval.build_report(fake_result())

    assert "PRELIMINARY" in report
    assert "synthetic" in report.lower()
    assert "not independently validated" in report.lower()
    assert "Condition A" in report
    assert "Condition B" in report
    assert "Condition C" in report
    assert "Confirmation" in report
    assert "FPR" in report
    assert "Flag rate" in report


def test_write_reports_creates_json_and_markdown(tmp_path):
    json_path, markdown_path = duplicate_eval.write_reports(
        fake_result(),
        tmp_path,
    )

    assert json_path.is_file()
    assert markdown_path.is_file()

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["preliminary"] is True
    assert payload["metadata"]["dataset_sha256"]

    text = markdown_path.read_text(encoding="utf-8")
    assert text.startswith("# Duplicate-Detection Evaluation")
    assert tmp_path.joinpath("report.md") == markdown_path


def test_main_reports_a_model_blocker_without_writing_reports(
    tmp_path,
    monkeypatch,
    capsys,
):
    def fail(*args, **kwargs):
        raise duplicate_eval.ModelUnavailableError(
            "fake-model",
            cause=OSError("not cached"),
        )

    monkeypatch.setattr(duplicate_eval, "load_local_model", fail)
    output_dir = tmp_path / "reports"

    exit_code = duplicate_eval.main(
        [
            "--model",
            "fake-model",
            "--output-dir",
            str(output_dir),
        ]
    )

    assert exit_code == 2
    assert not output_dir.exists()

    captured = capsys.readouterr()
    assert "not cached" in (captured.out + captured.err).lower()
    assert "no download" in (captured.out + captured.err).lower()
