# PRD Breakdown Baseline Pilot Report

> **PILOT ONLY: each model was evaluated on only two cases (both English
> `single_requirement` cases), with one repeat per case. This is not a
> benchmark and does not represent the 18-case dataset. Labels are
> synthetic and unreviewed. No experimental prompt result exists yet, so this
> report must not be read as a BEFORE/AFTER comparison.**

This report summarises the two saved baseline result files only. No new model
calls were made.

## Sources

| Result file | Model | Generated (UTC) | Cases | Repeats | Retries |
|---|---|---|---:|---:|---:|
| `evals/results/prd_20b_pilot/results.json` | `openai/gpt-oss-20b` | 2026-12-09T18:46:36+00:00 | 2 | 1 | 0 |
| `evals/results/prd_120b_pilot/results.json` | `openai/gpt-oss-120b` | 2026-12-09T18:48:03+00:00 | 2 | 1 | 0 |

Both runs used `mode: live`, dataset SHA-256
`823e503f1dfbb91e1e275162337c9001712c2cb11d66fecf43392ab861f82179`,
case ids `PRD-EN-01` and `PRD-EN-02`, temperature `0`,
`max_completion_tokens: 8192`, and prompt source
`prd_prompt.build_prd_messages` (the production baseline prompt).

The per-case baseline prompt hashes are identical across both models:

| Case | Prompt SHA-256 |
|---|---|
| `PRD-EN-01` | `ac4d6a1f55ac5095a86a32183f8ad29acc54087aa5fa45814fe02ba618787fb2` |
| `PRD-EN-02` | `871d987c19697af2ea6e53a4dfc23b180155ff45136a69e648519633d6826bcb` |

## Baseline aggregate

| Model | Cases | Schema valid | Requirement coverage | Testability | Page attribution | Ambiguity | Card count in range |
|---|---:|---:|---:|---:|---:|---:|---:|
| `openai/gpt-oss-20b` | 2 | 2/2 | 1.0000 | 0.9028 | 1.0000 | n/a | 1/2 |
| `openai/gpt-oss-120b` | 2 | 2/2 | 1.0000 | 0.9000 | 1.0000 | n/a | 1/2 |

`Ambiguity` is `n/a` because neither selected case declares an expected
ambiguity. Aggregate values are the means reported by
`evals.prd_scoring.summarize_scores`.

## Baseline per-case details

| Model | Case | Cards | Allowed range | In range | Requirement coverage | Testability | Page attribution |
|---|---|---:|---:|---|---:|---:|---:|
| `openai/gpt-oss-20b` | `PRD-EN-01` | 4 | 1–2 | no | 1.0000 | 0.9445 | 1.0000 |
| `openai/gpt-oss-20b` | `PRD-EN-02` | 2 | 1–2 | yes | 1.0000 | 0.8611 | 1.0000 |
| `openai/gpt-oss-120b` | `PRD-EN-01` | 3 | 1–2 | no | 1.0000 | 0.9111 | 1.0000 |
| `openai/gpt-oss-120b` | `PRD-EN-02` | 2 | 1–2 | yes | 1.0000 | 0.8889 | 1.0000 |

Both models over-split `PRD-EN-01` relative to the labelled range. That is the
only card-count miss in these two cases. It is a single observation per model,
not evidence that the production prompt or either model is generally correct
or incorrect.

## Limitations

- **Two cases per model only.** Both are English `single_requirement` cases;
  no Persian, `multi_requirement`, `ambiguous` or `boundary` case was run.
- **One repeat per case.** There is no measure of run-to-run variance.
- **Labels are synthetic and unreviewed.** Scores are lexical heuristics, not
  human quality judgements.
- **Baseline only.** No experimental prompt result is included or implied here.
- **No production change.** The production prompt, API, database and frontend
  were not modified by this evaluation work.

## Reproduction

All historical result files are read-only inputs. The report can be audited by
re-reading the two JSON files above; no report generator or model call is
required.

The equivalent baseline and experimental commands for a future bounded pilot
are listed in `evals/README.md`. Any live command needs separate approval and a
`GROQ_API_KEY` in the environment.
