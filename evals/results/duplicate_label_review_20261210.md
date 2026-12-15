# Duplicate Detection - Label Review

Date: 2026-12-10
Status: Preliminary / not independently validated

## Review policy
Two cards are exact duplicates only when their requirements
and implementation scope are effectively the same.
Partial overlap is not treated as an exact duplicate.

## Dataset revision
Original: evals/duplicate_pairs.jsonl
Draft: evals/duplicate_pairs_reviewed_draft.jsonl

40 pairs preserved.
D-FA-03 changed from label 1 to 0.
Reason: title-only search is a subset of title-and-description
search, not an exact-scope duplicate.

## Recalculated Dev results

| Method | Threshold | Recall |
|---|---|---|
| A | 0.81 | 0.182 |
| B | 0.78 | 0.182 |
| C | 0.87 | 0.182 |

Thresholds are unchanged.
The recall change reflects relabelling, not model improvement.
Confirmation results are unchanged.

## Limitations
- Synthetic dataset; no independent reviewer approval.
- Small confirmation sample.
- No production threshold change.
- Real board examples are still needed.
