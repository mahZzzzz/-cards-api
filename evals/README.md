# Duplicate-Detection Evaluation (Phase 1A)

This directory holds the **measurement infrastructure** for the instructor's
second recommendation: evaluate the existing duplicate-detection feature
before changing it.

## Status

- Infrastructure only. No embedding model has been run against the dataset.
- No precision, recall, FPR, F1, or threshold result exists yet.
- All 40 pair labels are synthetic and unreviewed. See
  `duplicate_labeling.md`.
- `embeddings.py`, `prd_service.py`, the API, and the frontend are unchanged.

## Current production baseline

Evidence:

- `embeddings.py:7` — `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`
- `embeddings.py:19` — default similarity threshold `0.50`
- `embeddings.py:32-35` — both sides are compared by **title only**
- `prd_service.py:134-141` — `possible_duplicate` becomes `bool(matches)` after
  generation; the similarity score is discarded
- `schemas.py:11` — the API exposes only a boolean flag

Baseline to compare against: **title-only similarity, threshold 0.50**.
Do not change that default until the dataset has been reviewed and measured.

## Dataset

`duplicate_pairs.jsonl` contains 40 synthetic pairs:

| Category | Count | Label |
|---|---:|---:|
| `true_duplicate_en` | 6 | 1 |
| `true_duplicate_fa` | 4 | 1 |
| `true_duplicate_cross_language` | 3 | 1 |
| `true_duplicate_spelling_variant` | 3 | 1 |
| `unrelated_negative` | 8 | 0 |
| `same_domain_hard_negative` | 8 | 0 |
| `near_miss_hard_negative` | 8 | 0 |
| **Total** | **40** | 16 positive / 24 negative |

Splits:

- `dev`: 30 pairs (12 positive, 18 negative)
- `confirmation`: 10 pairs (4 positive, 6 negative)

Each record uses this shape:

```json
{
  "id": "D-EN-01",
  "split": "confirmation",
  "language": "en",
  "category": "true_duplicate_en",
  "new": {"title": "...", "goal": "..."},
  "existing": {"id": 2001, "title": "...", "description": "..."},
  "label": 1,
  "notes": "...",
  "synthetic": true,
  "label_status": "synthetic-unreviewed"
}
```

Existing cards have no `goal` field (`app/models.py:100-107`). The planned
comparison conditions therefore are:

- **A (current):** new title vs existing title.
- **B:** new `title + "\n" + goal` vs existing title.
- **C (exploratory):** new `title + goal` vs existing `title + description`.

B isolates the draft-side change. C changes both sides and must be reported
separately.

## Metrics

For a threshold `t`, a pair is flagged when `score >= t`:

| | Predicted duplicate | Predicted non-duplicate |
|---|---|---|
| Actually duplicate | TP | FN |
| Actually non-duplicate | FP | TN |

- Precision = `TP / (TP + FP)`
- Recall = `TP / (TP + FN)`
- False-positive rate = `FP / (FP + TN)`
- F1 = `2PR / (P + R)`
- Flag rate = `(TP + FP) / N` (how often the UI warns)
- Support, positives, and negatives are reported with every threshold.

Undefined values are returned as `None`, never silently coerced to zero:

- no predicted positives → precision is undefined
- no positive labels → recall is undefined
- no negative labels → FPR is undefined

## Threshold selection

Pre-registered rule, to be applied to the `dev` split only:

1. Sweep `0.30` to `0.90` in `0.01` steps (`DEFAULT_THRESHOLDS`).
2. Keep thresholds with FPR at most `0.05`.
3. Among those, maximise recall.
4. Break ties toward the higher threshold.
5. Return `None` if there are no positives or no eligible threshold.

A new default may replace `0.50` only if it also performs on the
`confirmation` split according to the report's pre-registered promotion rule.
The current default stays in place otherwise. `select_threshold` implements
steps 1–5; it does not promote anything by itself.

## Scoring module

`evals/scoring.py` is pure standard-library Python. It does not load a model,
read a database, or make network calls. Public functions:

- `confusion_matrix(labels, scores, threshold)`
- `precision(tp, fp)`, `recall(tp, fn)`, `false_positive_rate(fp, tn)`,
  `f1_score(precision, recall)`
- `evaluate(labels, scores, threshold)`
- `sweep_thresholds(labels, scores, thresholds=None)`
- `select_threshold(labels, scores, thresholds=None, max_fpr=0.05)`

Run the contract tests with:

```bash
python -m pytest tests/test_duplicate_scoring.py tests/test_duplicate_dataset.py -q
```

## Limitations

- **No measurements exist.** This directory currently proves the scorer's
  arithmetic and the dataset's shape, nothing about the model.
- **Labels are synthetic and unreviewed.** They were written for coverage, not
  collected from a real board.
- **Small sample.** With 24 negatives, one false positive moves FPR by about
  4.2 percentage points. Precision and recall confidence intervals will be
  wide; do not over-tune a threshold on this set.
- **Cross-language labels encode a policy choice.** Report that subset
  separately; do not assume the multilingual model treats translations as
  duplicates.
- **No real-board distribution.** Existing descriptions are short synthetic
  text; real cards may contain jargon, mixed scripts, or filler.
- **No model or API run has occurred.** No Groq calls, no model download, no
  package installation, and no external network access were used to create
  this infrastructure.
- **Phase 1A only.** There is no embedding runner or report generator yet. A
  later phase will add those, run conditions A/B/C, and record results.
