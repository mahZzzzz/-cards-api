# Duplicate-Detection Evaluation

> **PRELIMINARY: the labels are synthetic and unreviewed. These are not independently validated real-world ground-truth measurements, and the production duplicate behaviour is unchanged.**

Generated: `2026-12-09T17:44:06+00:00`

## Metadata

| Field | Value |
|---|---|
| Dataset | `C:\Users\Asus\Desktop\cards-api\evals\duplicate_pairs.jsonl` |
| Dataset SHA-256 | `67af51716461ff94e5b5f9e01f118033b13aac2801f5207a0c539766518e6706` |
| Model | `sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2` |
| Branch | `eval/duplicate-baseline` |
| Commit | `9eeacc3e678635cb4442209e8b6de7909c7ff8c1` |
| Python | `3.12.0` |
| sentence-transformers | `6.2.0` |

## Dataset

- Pairs: **40** (16 positive, 24 negative)
- Splits: `{'confirmation': 10, 'dev': 30}`
- Languages: `{'en': 22, 'fa': 15, 'mixed': 3}`
- Categories: `{'near_miss_hard_negative': 8, 'same_domain_hard_negative': 8, 'true_duplicate_cross_language': 3, 'true_duplicate_en': 6, 'true_duplicate_fa': 4, 'true_duplicate_spelling_variant': 3, 'unrelated_negative': 8}`

## Method

Each pair is embedded with the configured multilingual sentence-transformer, using normalized embeddings and cosine similarity. Thresholds are swept from 0.30 to 0.90. A candidate is selected on the **dev** split only using the pre-registered rule: keep FPR at or below 0.05, maximise recall, then break ties toward the higher threshold. The confirmation split is evaluated only after selection.

### Condition A — new title vs existing title

Selected on dev: **0.810**

| Split | Threshold | TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Dev baseline | 0.50 | 6 | 10 | 6 | 8 | 0.375 | 0.500 | 0.556 | 0.429 | 0.533 |
| Dev selected | 0.81 | 2 | 0 | 10 | 18 | 1.000 | 0.167 | 0.000 | 0.286 | 0.067 |
| Confirmation baseline | 0.50 | 4 | 2 | 0 | 4 | 0.667 | 1.000 | 0.333 | 0.800 | 0.600 |
| Confirmation selected | 0.81 | 1 | 1 | 3 | 5 | 0.500 | 0.250 | 0.167 | 0.333 | 0.200 |

#### Confirmation by language (selected threshold 0.810)

| Language | n | Positive | Negative | TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| en | 4 | 1 | 3 | 0 | 1 | 1 | 2 | 0.000 | 0.000 | 0.333 | 0.000 | 0.250 |
| fa | 5 | 2 | 3 | 1 | 0 | 1 | 3 | 1.000 | 0.500 | 0.000 | 0.667 | 0.200 |
| mixed | 1 | 1 | 0 | 0 | 0 | 1 | 0 | n/a | 0.000 | n/a | n/a | 0.000 |

### Condition B — new title + goal vs existing title

Selected on dev: **0.780**

| Split | Threshold | TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Dev baseline | 0.50 | 7 | 10 | 5 | 8 | 0.412 | 0.583 | 0.556 | 0.483 | 0.567 |
| Dev selected | 0.78 | 2 | 0 | 10 | 18 | 1.000 | 0.167 | 0.000 | 0.286 | 0.067 |
| Confirmation baseline | 0.50 | 3 | 3 | 1 | 3 | 0.500 | 0.750 | 0.500 | 0.600 | 0.600 |
| Confirmation selected | 0.78 | 0 | 0 | 4 | 6 | n/a | 0.000 | 0.000 | n/a | 0.000 |

#### Confirmation by language (selected threshold 0.780)

| Language | n | Positive | Negative | TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| en | 4 | 1 | 3 | 0 | 0 | 1 | 3 | n/a | 0.000 | 0.000 | n/a | 0.000 |
| fa | 5 | 2 | 3 | 0 | 0 | 2 | 3 | n/a | 0.000 | 0.000 | n/a | 0.000 |
| mixed | 1 | 1 | 0 | 0 | 0 | 1 | 0 | n/a | 0.000 | n/a | n/a | 0.000 |

### Condition C — new title + goal vs existing title + description

Selected on dev: **0.870**

| Split | Threshold | TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Dev baseline | 0.50 | 12 | 12 | 0 | 6 | 0.500 | 1.000 | 0.667 | 0.667 | 0.800 |
| Dev selected | 0.87 | 2 | 0 | 10 | 18 | 1.000 | 0.167 | 0.000 | 0.286 | 0.067 |
| Confirmation baseline | 0.50 | 4 | 3 | 0 | 3 | 0.571 | 1.000 | 0.500 | 0.727 | 0.700 |
| Confirmation selected | 0.87 | 2 | 0 | 2 | 6 | 1.000 | 0.500 | 0.000 | 0.667 | 0.200 |

#### Confirmation by language (selected threshold 0.870)

| Language | n | Positive | Negative | TP | FP | FN | TN | Precision | Recall | FPR | F1 | Flag rate |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| en | 4 | 1 | 3 | 1 | 0 | 0 | 3 | 1.000 | 1.000 | 0.000 | 1.000 | 0.250 |
| fa | 5 | 2 | 3 | 1 | 0 | 1 | 3 | 1.000 | 0.500 | 0.000 | 0.667 | 0.200 |
| mixed | 1 | 1 | 0 | 0 | 0 | 1 | 0 | n/a | 0.000 | n/a | n/a | 0.000 |

## Limitations

- The labels are synthetic and unreviewed; they were written for coverage, not collected from a real board.
- The dataset has only 40 pairs. With 24 negatives, one false positive moves FPR by roughly 4.2 percentage points.
- The cross-language subset encodes a product-policy assumption and should be interpreted separately from English and Persian results.
- The evaluation uses the configured model but does not prove that the production threshold should change.
- Production duplicate detection remains title-only at threshold 0.50 under `embeddings.py`; this runner does not modify it.

## Reproduction

```bash
python evals/duplicate_eval.py
```

The runner loads the model with `local_files_only=True`. If weights are absent it stops with a blocker and a separate download command.
