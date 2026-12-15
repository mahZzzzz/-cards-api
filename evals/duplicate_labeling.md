# Duplicate-Pair Labelling Guide

Status: **synthetic, initial labels — not validated real-board data.**

Every record in `duplicate_pairs.jsonl` carries `"synthetic": true` and
`"label_status": "synthetic-unreviewed"`. These labels were written to make the
scoring pipeline testable. They are not ground truth and must not be quoted as
an evaluation result. No embedding model has been run against this dataset.

## Unit of judgement

Label the pair, not the wording. Ask:

> If the existing card already exists on the board, would adding the new card
> create a distinct, independently useful piece of work?

- `label: 1` — the new card expresses the **same requirement with the same
  scope** as the existing card. Different wording, language, or spelling does
  not make it a different requirement.
- `label: 0` — the new card describes a **different action, object, trigger,
  limit, policy, format, or responsibility**. Sharing a domain or a verb is not
  enough.

A card that covers a strict subset of an existing card without adding new work
is a duplicate (`1`). A card that adds a distinct user-visible outcome is not
(`0`), even when it is closely related.

## Categories

### True duplicates

Same requirement and scope, expressed differently.

- `true_duplicate_en`: English paraphrase.
  Example: "Create a user login page" vs "Build the login screen".
- `true_duplicate_fa`: Persian paraphrase.
  Example: "ساخت صفحه ورود کاربران" vs "ایجاد صفحهٔ ورود".

### Non-duplicates

- `unrelated_negative`: no meaningful shared requirement, even if the cards
  belong to the same product. Example: login versus upload size limits.

### Hard negatives

These are the cases that a title-only cosine score is most likely to get
wrong. They are labelled `0` because the underlying work differs.

- `same_domain_hard_negative`: same feature area, different capability.
  Examples: search vs search filters; login vs password reset; forward-only
  transitions vs backward transitions.
- `near_miss_hard_negative`: almost identical wording, different requirement.
  Subtypes included in the dataset:
  - different number: "Support 10 users" vs "Support 100 users"
  - different object: comments on cards vs comments on PRD drafts
  - different trigger: notification on assignment vs on a new comment
  - different format: export to CSV vs JSON
  - different unit: 10 MB vs 10 pages
  - different limit type: one proposal vs three model turns

### Persian spelling and ZWNJ variants

Persian text can express the same word with different Unicode forms. These are
**presentation variants**, not different requirements, so a spelling-variant
pair is labelled `1` only when the underlying requirement is identical.

Variants represented in this dataset:

- ZWNJ (`U+200C`) versus a space or no separator, e.g. `کارت‌ها` vs `کارتها`.
- Arabic yeh `ي` (`U+064A`) versus Persian yeh `ی` (`U+06CC`).
- Arabic kaf `ك` (`U+0643`) versus Persian kaf `ک` (`U+06A9`).

Do not assume that a string-level normalizer is already applied. The current
production duplicate path (`embeddings.py`) compares raw titles; the assistant
search normalizer is separate and is not used here. These pairs exist to
measure whether the embedding model is robust to the variants on its own.

A spelling difference between **different** requirements is still a negative.
Variant characters alone never justify `label: 1`.

### Cross-language duplicates

`true_duplicate_cross_language` pairs express the same requirement in English
and Persian. They are labelled `1` for this experiment because the multilingual
model is expected to support that comparison, but this is a **product-policy
assumption**, not a settled fact. Cross-language results must be reported as a
separate subset and must not be mixed into the headline threshold decision.

## Splits

- `dev` — 30 pairs; 12 positives and 18 negatives.
- `confirmation` — 10 pairs; 4 positives and 6 negatives.

Both splits contain positives and negatives. Threshold selection must use the
`dev` split only. The confirmation split is held back until a threshold and
text representation have been chosen. Do not relabel pairs after seeing model
scores.

## Review procedure

Before any result is treated as evidence:

1. Two reviewers independently label each pair as `0` or `1`.
2. Reviewers record their rationale for disagreements.
3. Resolve disagreements without looking at model predictions.
4. Replace `"label_status": "synthetic-unreviewed"` with a reviewed status and
   note the reviewers, date, and any changed labels.
5. Keep the original labels in version control so changes are auditable.

At least 10 pairs should be double-labelled before this dataset is used for a
reported threshold decision.
