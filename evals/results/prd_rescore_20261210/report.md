# PRD re-scoring report

Offline re-score of saved candidates. No model was called: every number below comes from an existing saved draft.

## Provenance

- Scorer version: `2.0`
- Dataset SHA-256: `dda763ceae7383e7192e4321c5641785c7d79b6030d0416e2072dd4cb5cc3006`
- Label revision (2026-12-10, synthetic-unreviewed):
  - `PRD-FA-04`: notification terminology aliases: Persian synonyms (اطلاع‌رسانی, اختصاص) and English translations
  - `PRD-EN-06`: R3 aliases for invalid credentials, failed authentication and non-disclosure wording

## 1. Scoring effect (same candidates, old scorer vs revised scorer)

These differences are produced by the scorer and labels only. They are not model improvements.

| Run | Case | Metric | Historical | Revised |
|---|---|---|---:|---:|
| `prd_120b_pilot` | `PRD-EN-01` | testability | 0.9111 | 0.8889 |
| `prd_20b_multireq_baseline` | `PRD-FA-04` | requirement coverage | 0.0000 | 1.0000 |
| `prd_20b_multireq_experimental` | `PRD-FA-04` | requirement coverage | 0.0000 | 1.0000 |
| `prd_20b_multireq_experimental` | `PRD-EN-06` | requirement coverage | 0.6667 | 1.0000 |

## 2. Prompt effect (revised scorer, baseline vs experimental)

Only runs with the same model and the same case set are paired. A delta here is the prompt's effect under the current scoring rules.

### `openai/gpt-oss-20b` on PRD-EN-01, PRD-EN-02

| Metric | Baseline | Experimental | Delta |
|---|---:|---:|---:|
| requirement coverage | 1.0000 | 1.0000 | +0.0000 |
| testability | 0.9028 | 0.9723 | +0.0695 |
| page attribution | 1.0000 | 1.0000 | +0.0000 |
| atomicity | 1.0000 | 1.0000 | +0.0000 |
| language fidelity | 1.0000 | 1.0000 | +0.0000 |
| card count in range | 0.5000 | 1.0000 | +0.5000 |

### `openai/gpt-oss-120b` on PRD-EN-01, PRD-EN-02

| Metric | Baseline | Experimental | Delta |
|---|---:|---:|---:|
| requirement coverage | 1.0000 | 1.0000 | +0.0000 |
| testability | 0.8889 | 0.9445 | +0.0556 |
| page attribution | 1.0000 | 1.0000 | +0.0000 |
| atomicity | 1.0000 | 1.0000 | +0.0000 |
| language fidelity | 1.0000 | 1.0000 | +0.0000 |
| card count in range | 0.5000 | 1.0000 | +0.5000 |

### `openai/gpt-oss-20b` on PRD-EN-06, PRD-FA-04

| Metric | Baseline | Experimental | Delta |
|---|---:|---:|---:|
| requirement coverage | 1.0000 | 1.0000 | +0.0000 |
| testability | 0.9548 | 0.9121 | -0.0427 |
| page attribution | 1.0000 | 1.0000 | +0.0000 |
| atomicity | 0.6459 | 0.5834 | -0.0625 |
| language fidelity | 0.5000 | 0.5000 | +0.0000 |
| card count in range | 0.5000 | 1.0000 | +0.5000 |

## 3. Notable per-case results (revised scorer)

Only cases where a dimension is below 1.0 are listed, so the aggregate cannot hide a single bad case.

| Run | Case | Coverage | Testability | Atomicity | Language fidelity |
|---|---|---:|---:|---:|---:|
| `prd_20b_pilot` | `PRD-EN-01` | 1.0000 | 0.9445 | 1.0000 | 1.0000 |
| `prd_20b_pilot` | `PRD-EN-02` | 1.0000 | 0.8611 | 1.0000 | 1.0000 |
| `prd_20b_experimental_pilot` | `PRD-EN-02` | 1.0000 | 0.9445 | 1.0000 | 1.0000 |
| `prd_120b_pilot` | `PRD-EN-01` | 1.0000 | 0.8889 | 1.0000 | 1.0000 |
| `prd_120b_pilot` | `PRD-EN-02` | 1.0000 | 0.8889 | 1.0000 | 1.0000 |
| `prd_120b_experimental_pilot` | `PRD-EN-01` | 1.0000 | 0.9445 | 1.0000 | 1.0000 |
| `prd_120b_experimental_pilot` | `PRD-EN-02` | 1.0000 | 0.9445 | 1.0000 | 1.0000 |
| `prd_20b_multireq_baseline` | `PRD-FA-04` | 1.0000 | 0.9097 | 0.6250 | 0.0000 |
| `prd_20b_multireq_baseline` | `PRD-EN-06` | 1.0000 | 1.0000 | 0.6667 | 1.0000 |
| `prd_20b_multireq_experimental` | `PRD-FA-04` | 1.0000 | 0.9630 | 0.6667 | 0.0000 |
| `prd_20b_multireq_experimental` | `PRD-EN-06` | 1.0000 | 0.8611 | 0.5000 | 1.0000 |

## Limitations

- One repeat per case: no run-to-run variance is measured.
- Labels remain synthetic and unreviewed.
- Requirement coverage is lexical; the synonyms were added by hand.
- `language_fidelity` and `atomicity` are new, so they have no historical value to compare against.
- A changed model identifier cannot be distinguished from a changed provider build; the id is recorded exactly as saved.
