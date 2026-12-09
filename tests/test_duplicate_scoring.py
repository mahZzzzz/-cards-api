"""Unit tests for the pure duplicate-detection scoring functions.

These tests describe the contract for ``evals.scoring``. They use only
synthetic labels and scores; no embedding model, API call or dataset is
required.
"""

import pytest

from evals.scoring import (
    DEFAULT_THRESHOLDS,
    confusion_matrix,
    evaluate,
    f1_score,
    false_positive_rate,
    precision,
    recall,
    select_threshold,
    sweep_thresholds,
)


# ---------------------------------------------------------------------------
# Confusion matrix
# ---------------------------------------------------------------------------


def test_confusion_matrix_counts_matches_at_or_above_threshold():
    labels = [1, 1, 0, 0]
    scores = [0.90, 0.40, 0.80, 0.10]

    assert confusion_matrix(labels, scores, 0.50) == {
        "tp": 1,
        "fp": 1,
        "fn": 1,
        "tn": 1,
    }


def test_score_equal_to_threshold_is_a_match():
    assert confusion_matrix([1], [0.50], 0.50)["tp"] == 1
    assert confusion_matrix([1], [0.50], 0.50)["fn"] == 0

    assert confusion_matrix([0], [0.50], 0.50)["fp"] == 1
    assert confusion_matrix([0], [0.50], 0.50)["tn"] == 0


def test_score_just_below_threshold_is_not_a_match():
    assert confusion_matrix([1], [0.4999], 0.50)["fn"] == 1
    assert confusion_matrix([0], [0.4999], 0.50)["tn"] == 1


def test_confusion_matrix_rejects_mismatched_lengths():
    with pytest.raises(ValueError):
        confusion_matrix([1, 0], [0.9], 0.5)


def test_confusion_matrix_rejects_invalid_labels():
    with pytest.raises(ValueError):
        confusion_matrix([2], [0.9], 0.5)


def test_confusion_matrix_rejects_out_of_range_threshold():
    with pytest.raises(ValueError):
        confusion_matrix([1], [0.9], -0.1)

    with pytest.raises(ValueError):
        confusion_matrix([1], [0.9], 1.1)


# ---------------------------------------------------------------------------
# Component metrics
# ---------------------------------------------------------------------------


def test_precision_recall_fpr_and_f1_from_counts():
    assert precision(1, 1) == pytest.approx(0.5)
    assert recall(1, 1) == pytest.approx(0.5)
    assert false_positive_rate(1, 1) == pytest.approx(0.5)
    assert f1_score(0.5, 0.5) == pytest.approx(0.5)


def test_perfect_classification():
    assert precision(4, 0) == pytest.approx(1.0)
    assert recall(4, 0) == pytest.approx(1.0)
    assert false_positive_rate(0, 4) == pytest.approx(0.0)
    assert f1_score(1.0, 1.0) == pytest.approx(1.0)


def test_division_by_zero_returns_none_for_undefined_metrics():
    assert precision(0, 0) is None
    assert recall(0, 0) is None
    assert false_positive_rate(0, 0) is None


def test_f1_with_undefined_inputs_is_none():
    assert f1_score(None, 0.5) is None
    assert f1_score(0.5, None) is None
    assert f1_score(None, None) is None


def test_f1_with_zero_precision_and_recall_is_zero():
    assert f1_score(0.0, 0.0) == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# Aggregate evaluation
# ---------------------------------------------------------------------------


def test_evaluate_returns_counts_and_metrics():
    result = evaluate(
        labels=[1, 1, 0, 0],
        scores=[0.90, 0.40, 0.80, 0.10],
        threshold=0.50,
    )

    assert result["threshold"] == 0.50
    assert result["support"] == 4
    assert result["positives"] == 2
    assert result["negatives"] == 2
    assert (result["tp"], result["fp"], result["fn"], result["tn"]) == (1, 1, 1, 1)
    assert result["precision"] == pytest.approx(0.5)
    assert result["recall"] == pytest.approx(0.5)
    assert result["false_positive_rate"] == pytest.approx(0.5)
    assert result["f1"] == pytest.approx(0.5)
    assert result["flag_rate"] == pytest.approx(0.5)


def test_evaluate_on_empty_input_has_no_metrics():
    result = evaluate([], [], 0.50)

    assert result["support"] == 0
    assert (result["tp"], result["fp"], result["fn"], result["tn"]) == (0, 0, 0, 0)
    assert result["precision"] is None
    assert result["recall"] is None
    assert result["false_positive_rate"] is None
    assert result["f1"] is None
    assert result["flag_rate"] is None


def test_evaluate_flags_nothing_for_empty_class_sets():
    only_negatives = evaluate([0, 0], [0.1, 0.2], 0.5)
    assert only_negatives["recall"] is None
    assert only_negatives["precision"] is None
    assert only_negatives["false_positive_rate"] == pytest.approx(0.0)

    one_false_positive = evaluate([0, 0], [0.9, 0.2], 0.5)
    assert one_false_positive["precision"] == pytest.approx(0.0)
    assert one_false_positive["recall"] is None
    assert one_false_positive["false_positive_rate"] == pytest.approx(0.5)

    only_positives = evaluate([1, 1], [0.1, 0.2], 0.5)
    assert only_positives["precision"] is None
    assert only_positives["recall"] == pytest.approx(0.0)
    assert only_positives["false_positive_rate"] is None


# ---------------------------------------------------------------------------
# Threshold sweep and selection
# ---------------------------------------------------------------------------


def test_sweep_returns_one_result_per_threshold_in_order():
    labels = [1, 1, 0, 0]
    scores = [0.90, 0.60, 0.55, 0.20]
    thresholds = [0.50, 0.70, 0.95]

    results = sweep_thresholds(labels, scores, thresholds)

    assert [item["threshold"] for item in results] == thresholds
    assert [item["tp"] for item in results] == [2, 1, 0]
    assert [item["fp"] for item in results] == [1, 0, 0]


def test_sweep_recall_is_non_increasing_as_threshold_rises():
    labels = [1, 1, 1, 0, 0, 0]
    scores = [0.95, 0.75, 0.55, 0.85, 0.65, 0.45]

    results = sweep_thresholds(labels, scores, [0.50, 0.60, 0.70, 0.80, 0.90])
    recalls = [item["recall"] for item in results]

    assert all(
        later <= earlier
        for earlier, later in zip(recalls, recalls[1:])
    )


def test_default_threshold_grid_covers_the_planned_range():
    assert DEFAULT_THRESHOLDS[0] == pytest.approx(0.30)
    assert DEFAULT_THRESHOLDS[-1] == pytest.approx(0.90)
    assert len(DEFAULT_THRESHOLDS) == 61


def test_select_threshold_prefers_recall_under_fpr_constraint():
    labels = [1, 1, 0, 0]
    scores = [0.90, 0.60, 0.55, 0.20]

    selected = select_threshold(
        labels,
        scores,
        thresholds=[0.50, 0.70, 0.95],
        max_fpr=0.50,
    )

    assert selected is not None
    assert selected["threshold"] == 0.50
    assert selected["recall"] == pytest.approx(1.0)


def test_select_threshold_tie_breaks_toward_higher_threshold():
    labels = [1, 1, 0, 0]
    scores = [0.90, 0.80, 0.40, 0.30]

    selected = select_threshold(
        labels,
        scores,
        thresholds=[0.50, 0.70],
        max_fpr=0.0,
    )

    assert selected is not None
    assert selected["threshold"] == 0.70
    assert selected["precision"] == pytest.approx(1.0)
    assert selected["recall"] == pytest.approx(1.0)


def test_select_threshold_skips_thresholds_above_fpr_budget():
    labels = [1, 0, 0, 0]
    scores = [0.90, 0.80, 0.30, 0.10]

    selected = select_threshold(
        labels,
        scores,
        thresholds=[0.50, 0.85],
        max_fpr=0.0,
    )

    assert selected is not None
    assert selected["threshold"] == 0.85
    assert selected["false_positive_rate"] == pytest.approx(0.0)
    assert selected["recall"] == pytest.approx(1.0)


def test_select_threshold_returns_none_without_an_eligible_threshold():
    selected = select_threshold(
        labels=[0, 0],
        scores=[0.90, 0.80],
        thresholds=[0.50],
        max_fpr=0.0,
    )

    assert selected is None


def test_select_threshold_returns_none_when_there_are_no_positives():
    selected = select_threshold(
        labels=[0, 0],
        scores=[0.10, 0.20],
        thresholds=[0.50],
        max_fpr=0.05,
    )

    assert selected is None


def test_select_threshold_returns_none_for_empty_input():
    assert select_threshold([], [], thresholds=[0.5]) is None


def test_select_threshold_rejects_invalid_fpr_budget():
    with pytest.raises(ValueError):
        select_threshold([1], [0.9], thresholds=[0.5], max_fpr=-0.01)

    with pytest.raises(ValueError):
        select_threshold([1], [0.9], thresholds=[0.5], max_fpr=1.01)
