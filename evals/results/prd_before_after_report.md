# PRD Skill — Before/After Prompt Evaluation

## Objective
Evaluate whether a single prompt instruction change improves the decomposition of PRD requirements into independently testable cards.

## Method
- Models: `openai/gpt-oss-20b` and `openai/gpt-oss-120b`
- Cases: `PRD-EN-01`, `PRD-EN-02`
- Runs: One per case, per model and prompt variant
- Variants: Original production prompt (baseline) and experimental prompt
- Change: Stronger instruction to split independently testable requirements into separate cards
- Scoring: Deterministic offline PRD evaluation metrics

## Results

| Metric | 20B Before | 20B After | 120B Before | 120B After |
|---|---:|---:|---:|---:|
| Schema validity | 100% | 100% | 100% | 100% |
| Requirement coverage | 100% | 100% | 100% | 100% |
| Testability | 90.28% | 97.23% | 90.00% | 94.45% |
| Page attribution | 100% | 100% | 100% | 100% |
| Card count in expected range | 50% | 100% | 50% | 100% |

## Findings
Both models showed improved testability scores and card-count compliance with the experimental instruction. Schema validity, requirement coverage and page attribution remained unchanged.

## Limitations
- Only two synthetic, English-language PRD cases were evaluated per model and variant.
- Labels were not independently reviewed.
- Each case was executed once, with no repeat-variance analysis.
- Coverage and testability scores are heuristic and do not establish semantic correctness.
- Results are preliminary and cannot demonstrate general improvement across real PRDs.

## Conclusion
The experimental instruction produced promising improvements in this limited pilot. Further evaluation on independently reviewed English and Persian PRDs is required before changing the production prompt.

The original production prompt remains unchanged.