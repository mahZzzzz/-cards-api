# Duplicate-Detection Evaluation (Phase 1A + 1B)

This directory holds the measurement infrastructure for the instructor's
second recommendation: evaluate the existing duplicate-detection feature
before changing it.

## Status

- **One local preliminary run has been completed** for conditions A, B and C.
  See "Latest local run" below and the generated report under
  `evals/results/duplicate-20261209T174409486030Z/`.
- The run used the configured model from the local cache. No Groq API call,
  package installation, or external network call was made.
- All 40 pair labels are synthetic and unreviewed. The numbers are
  **preliminary**, not independently validated real-world ground truth.
- `embeddings.py`, `prd_service.py`, the API, and the frontend are unchanged.
  The production threshold remains title-only at `0.50`.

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

## Offline evaluation runner

`evals/duplicate_eval.py` loads the dataset, scores conditions A/B/C with the
configured multilingual sentence-transformer, selects on `dev`, evaluates the
untouched `confirmation` split, and writes `results.json` plus `report.md`.

Run from the repository root:

```bash
python evals/duplicate_eval.py
```

or:

```bash
python -m evals.duplicate_eval
```

Options:

```bash
python evals/duplicate_eval.py \
  --dataset evals/duplicate_pairs.jsonl \
  --output-dir evals/results/duplicate-manual
```

The runner sets `HF_HUB_OFFLINE=1` and `TRANSFORMERS_OFFLINE=1` and calls
`SentenceTransformer(..., local_files_only=True)`. It never downloads weights.
If the model is missing from the cache, it exits with a blocker and prints the
separate download command. That command is **not** run automatically:

```bash
python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2')"
```

Run the runner tests without any model or network access:

```bash
python -m pytest tests/test_duplicate_eval.py -q
```

## Latest local run (preliminary)

Run on 2026-12-09 with dataset SHA-256
`67af51716461ff94e5b5f9e01f118033b13aac2801f5207a0c539766518e6706`,
model `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2`, on branch
`eval/duplicate-baseline`.

Selected on `dev` under the FPR ≤ 0.05 rule:

| Condition | Dev-selected threshold | Confirmation TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A: title only | 0.81 | 1 | 1 | 3 | 5 | 0.500 | 0.250 | 0.167 | 0.333 | 0.200 |
| B: title + goal | 0.78 | 0 | 0 | 4 | 6 | n/a | 0.000 | 0.000 | n/a | 0.000 |
| C: title + goal vs title + description | 0.87 | 2 | 0 | 2 | 6 | 1.000 | 0.500 | 0.000 | 0.667 | 0.200 |

For reference, the existing production point (title-only, threshold `0.50`)
on the same confirmation split:

| Condition | Threshold | TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| A: title only | 0.50 | 4 | 2 | 0 | 4 | 0.667 | 1.000 | 0.333 | 0.800 | 0.600 |
| B: title + goal | 0.50 | 3 | 3 | 1 | 3 | 0.500 | 0.750 | 0.500 | 0.600 | 0.600 |
| C: title + goal vs title + description | 0.50 | 4 | 3 | 0 | 3 | 0.571 | 1.000 | 0.500 | 0.727 | 0.700 |

**Do not treat these as a verdict on any condition.** The dev split has only
12 positives and 18 negatives, so an FPR budget of 0.05 permits essentially
zero false positives and selects very conservative thresholds. On this small
synthetic set, every selected threshold had low confirmation recall, and
Condition B flagged nothing. The full sweep, per-language breakdown, and
baseline rows are in the generated report. Reaching a defensible threshold
decision requires human-reviewed labels and a larger dataset.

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
python -m pytest tests/test_duplicate_scoring.py tests/test_duplicate_dataset.py tests/test_duplicate_eval.py -q
```

## Limitations

- **Results are preliminary, not validated.** One local run exists, but the
  labels are synthetic and unreviewed. The numbers must not be presented as
  real-world ground truth.
- **The selection rule is harsh on this sample.** With 18 dev negatives, FPR
  ≤ 0.05 allows at most 0.9 false positives, effectively forcing zero. That
  produced conservative thresholds with low confirmation recall. Do not relax
  the rule after seeing results; treat this as evidence that the dataset and
  FPR budget need review before any production decision.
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
- **No Groq API call or package installation occurred.** The embedding model
  was loaded from the existing local cache with networking disabled; no weights
  were downloaded during the run.
- **The report commit predates these uncommitted files.** The report records
  branch `eval/duplicate-baseline` and commit `9eeacc3...`, but the Phase 1B
  runner and tests are not committed (by constraint). The dataset hash pins
  the data; the code is only reproducible from the working tree until a
  separate commit is approved.
- **Phase 1B scope.** No similarity score is displayed in the UI, no production
  threshold or prompt changed, and no CRUD, PRD, authentication, security, or
  architecture file was modified.
