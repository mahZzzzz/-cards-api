"""Pure scoring functions for duplicate-detection evaluation.

Nothing in this module loads an embedding model, reads a dataset or performs
network I/O. It only turns labelled scores into counts and metrics so the
scoring logic can be unit-tested without any AI call.
"""

from collections.abc import Sequence


# Pre-registered sweep range from the December evaluation plan.
DEFAULT_THRESHOLDS = tuple(
    round(0.30 + index * 0.01, 2)
    for index in range(61)
)


def _validate_inputs(
    labels: Sequence[int],
    scores: Sequence[float],
    threshold: float,
) -> None:
    if len(labels) != len(scores):
        raise ValueError("labels and scores must have the same length")

    if not 0.0 <= threshold <= 1.0:
        raise ValueError("threshold must be between 0.0 and 1.0")

    for label in labels:
        if label not in (0, 1):
            raise ValueError("labels must be 0 or 1")


def confusion_matrix(
    labels: Sequence[int],
    scores: Sequence[float],
    threshold: float,
) -> dict[str, int]:
    """Count pairs at or above ``threshold`` as predicted duplicates."""

    _validate_inputs(labels, scores, threshold)

    tp = fp = fn = tn = 0

    for label, score in zip(labels, scores):
        predicted_duplicate = score >= threshold

        if label == 1 and predicted_duplicate:
            tp += 1
        elif label == 1:
            fn += 1
        elif predicted_duplicate:
            fp += 1
        else:
            tn += 1

    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn}


def precision(tp: int, fp: int) -> float | None:
    """Positive predictive value, or ``None`` when nothing was flagged."""

    total = tp + fp
    return None if total == 0 else tp / total


def recall(tp: int, fn: int) -> float | None:
    """Sensitivity, or ``None`` when there are no positive labels."""

    total = tp + fn
    return None if total == 0 else tp / total


def false_positive_rate(fp: int, tn: int) -> float | None:
    """FP / (FP + TN), or ``None`` when there are no negative labels."""

    total = fp + tn
    return None if total == 0 else fp / total


def f1_score(
    precision_value: float | None,
    recall_value: float | None,
) -> float | None:
    """Harmonic mean of precision and recall.

    ``None`` propagates because an undefined component makes the score
    meaningless. A real 0/0 case (both components zero) returns ``0.0``.
    """

    if precision_value is None or recall_value is None:
        return None

    total = precision_value + recall_value

    if total == 0:
        return 0.0

    return (
        2 * precision_value * recall_value / total
    )


def evaluate(
    labels: Sequence[int],
    scores: Sequence[float],
    threshold: float,
) -> dict:
    """Return counts and metrics for one operating threshold."""

    matrix = confusion_matrix(labels, scores, threshold)
    tp = matrix["tp"]
    fp = matrix["fp"]
    fn = matrix["fn"]
    tn = matrix["tn"]

    precision_value = precision(tp, fp)
    recall_value = recall(tp, fn)
    support = len(labels)

    return {
        "threshold": float(threshold),
        "support": support,
        "positives": tp + fn,
        "negatives": fp + tn,
        **matrix,
        "precision": precision_value,
        "recall": recall_value,
        "false_positive_rate": false_positive_rate(fp, tn),
        "f1": f1_score(precision_value, recall_value),
        "flag_rate": (tp + fp) / support if support else None,
    }


def sweep_thresholds(
    labels: Sequence[int],
    scores: Sequence[float],
    thresholds: Sequence[float] | None = None,
) -> list[dict]:
    """Evaluate every threshold, preserving the supplied order."""

    chosen_thresholds = (
        DEFAULT_THRESHOLDS if thresholds is None else thresholds
    )

    return [
        evaluate(labels, scores, threshold)
        for threshold in chosen_thresholds
    ]


def select_threshold(
    labels: Sequence[int],
    scores: Sequence[float],
    thresholds: Sequence[float] | None = None,
    max_fpr: float = 0.05,
) -> dict | None:
    """Pick a threshold under an FPR budget.

    Selection rule from the plan: keep thresholds whose false-positive rate
    is at most ``max_fpr``, then maximise recall. Ties go to the higher
    threshold so fewer advisory duplicate warnings are raised.

    Returns ``None`` when the data has no positives or no threshold fits the
    FPR budget; callers must not fall back to a new default in that case.
    """

    if not 0.0 <= max_fpr <= 1.0:
        raise ValueError("max_fpr must be between 0.0 and 1.0")

    results = sweep_thresholds(labels, scores, thresholds)

    if not results:
        return None

    if results[0]["positives"] == 0:
        return None

    eligible = [
        result
        for result in results
        if (
            result["false_positive_rate"] is not None
            and result["false_positive_rate"] <= max_fpr
        )
    ]

    if not eligible:
        return None

    return max(
        eligible,
        key=lambda result: (result["recall"], result["threshold"]),
    )
