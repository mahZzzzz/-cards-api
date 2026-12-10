# Duplicate-Detection Evaluation (Phase 1A + 1B)

This directory holds the measurement infrastructure for the instructor's
second recommendation: evaluate the existing duplicate-detection feature
before changing it.

It also holds the offline PRD-breakdown evaluation infrastructure described
under "PRD breakdown evaluation (Phase 2A + Phase 4)" at the end of this file. Neither
offline tool calls Groq, downloads a model, installs a package or uses the
network; the PRD runner reaches a provider only with explicit `--live`.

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
- **The report commit predates the runner commit.** The report records branch
  `eval/duplicate-baseline` and commit `9eeacc3...`; the Phase 1B runner and
  tests were committed afterwards in `3e0c991`. The dataset hash pins the data,
  and the code is reproducible from that later commit.
- **Phase 1B scope.** No similarity score is displayed in the UI, no production
  threshold or prompt changed, and no CRUD, PRD, authentication, security, or
  architecture file was modified.

---

# PRD breakdown evaluation (Phase 2A + Phase 4)

Status: **evaluation infrastructure, six saved live runs and an offline
re-score.** The scorer is at version `2.0`, two dimensions were added, and the
saved candidates were re-scored into
`evals/results/prd_rescore_20261210/`. The labels remain synthetic and
unreviewed, the samples are small and each case was run once, so the numbers are
preliminary evidence, not a benchmark.

## Files

- `evals/prd_cases.jsonl` — 18 synthetic PRD cases (12 English, 6 Persian).
- `evals/prd_eval.py` — offline JSONL loader, validator, mocked runner, run
  comparison guard and CLI.
- `evals/prd_scoring.py` — deterministic scorer (`SCORER_VERSION = "2.0"`); no
  model, database or network.
- `evals/prd_rescore.py` — offline re-scoring of saved runs and report builder.
- `prd_prompt.py` — pure production prompt builder shared with `prd_service.py`.
- `tests/test_prd_eval_dataset.py` — dataset shape and page-reference checks.
- `tests/test_prd_scoring.py` — scorer contract tests and lexical regression
  tests (substring, numeric-boundary, paraphrase cases).
- `tests/test_prd_scoring_metrics.py` — `language_fidelity` and `atomicity`.
- `tests/test_prd_runner.py` — mocked runner and CLI safety tests.
- `tests/test_prd_prompt.py` — golden check that the production prompt did not
  change (`tests/fixtures/prd_prompt_golden.json`).
- `tests/test_prd_prompt_variants.py` — deterministic BEFORE/AFTER checks for
  the baseline and experimental prompts and identical runner settings.
- `tests/test_prd_comparison.py` — `assert_comparable` contract tests.
- `tests/test_prd_rescore.py` — re-scoring provenance and report tests.
- `evals/results/prd_baseline_pilot_report.md` — short report built from the
  two saved baseline pilot files (two cases per model).
- `evals/results/prd_before_after_report.md` — the original two-case
  BEFORE/AFTER write-up. Its numbers predate scorer `2.0`; use the re-scoring
  report for current values.
- `evals/results/prd_rescore_20261210/` — re-scored runs plus `report.md`.

## Saved runs

| Directory | Model | Prompt | Cases |
|---|---|---|---|
| `prd_20b_pilot` | `openai/gpt-oss-20b` | baseline | `PRD-EN-01`, `PRD-EN-02` |
| `prd_20b_experimental_pilot` | `openai/gpt-oss-20b` | experimental | `PRD-EN-01`, `PRD-EN-02` |
| `prd_120b_pilot` | `openai/gpt-oss-120b` | baseline | `PRD-EN-01`, `PRD-EN-02` |
| `prd_120b_experimental_pilot` | `openai/gpt-oss-120b` | experimental | `PRD-EN-01`, `PRD-EN-02` |
| `prd_20b_multireq_baseline` | `openai/gpt-oss-20b` | baseline | `PRD-FA-04`, `PRD-EN-06` |
| `prd_20b_multireq_experimental` | `openai/gpt-oss-20b` | experimental | `PRD-FA-04`, `PRD-EN-06` |

Each run has one repeat per case and `retries: 0`. The two oldest files
(`prd_20b_pilot`, `prd_120b_pilot`) predate `config.prompt_variant`; they are
baseline according to `metadata.prompt_source`. No 120B multi-requirement run
exists, so 120B and 20B are not comparable on `PRD-FA-04` or `PRD-EN-06`.

Production `prd_service.py`, `schemas.py`, the prompt, the API, the frontend and
the database were not changed.

## Dataset composition

| Category | English | Persian | Total |
|---|---:|---:|---:|
| `single_requirement` | 5 | 3 | 8 |
| `multi_requirement` | 4 | 1 | 5 |
| `ambiguous` | 2 | 1 | 3 |
| `boundary` | 1 | 1 | 2 |
| **Total** | **12** | **6** | **18** |

Every case has one or more pages, a labelled requirement list, an inclusive
card-count range, and—for ambiguous cases—expected ambiguity topics. The
English and Persian cases both cover explicit requirements, multi-requirement
pages, vague claims and numeric limits.

Each JSONL record uses this shape:

```json
{
  "id": "PRD-EN-01",
  "language": "en",
  "category": "single_requirement",
  "pages": [
    {"page": 1, "heading": "1. Account Recovery", "text": "..."}
  ],
  "requirements": [
    {
      "id": "R1",
      "summary": "Request a password reset link that expires",
      "must_have": true,
      "pages": [1],
      "keyword_groups": [
        ["password reset", "reset password"],
        ["email", "link"],
        ["expire", "30 minutes"]
      ]
    }
  ],
  "card_count": {"min": 1, "max": 2},
  "expected_ambiguities": [],
  "notes": "Single explicit recovery requirement with a time limit.",
  "synthetic": true,
  "label_status": "synthetic-unreviewed"
}
```

## Labelling guidance

Label the **requirement**, not the model's wording. For each case, decide what
the PRD actually asks for and record it independently of any generated draft.

### Requirements

- One requirement entry for one independently useful outcome.
- `summary` is a short human-readable statement, not a keyword list.
- `must_have` is `true` when a correct breakdown must cover the requirement.
  Use `false` when the PRD is too vague or contradictory to turn into a card
  without clarification.
- `pages` lists every page that supports the requirement. Page numbers are
  1-based and must exist in the case.
- `keyword_groups` is the lexical matching aid. Each group is an OR-list of
  synonyms; **every group** must match before the requirement counts as
  covered. Use distinctive terms, not generic words such as "the" or "user".
- At least one term in every keyword group must appear on at least one of the
  requirement's pages. The validator enforces this so page references cannot
  silently drift.

### Page references

- A card must cite an explicit page, for example `Page 2`, `[Page 2]` or
  `صفحه ۲`.
- A section number such as `Section 2.1` is **not** a page citation for this
  scorer.
- The expected page is the page recorded on the matched requirement. A card
  that cites a different page is attributed incorrectly even when the prose
  also mentions the right topic.

### Card-count ranges

- `min` and `max` are inclusive. They describe the number of draft cards a
  correct breakdown may produce, not a target for every model.
- Single-requirement cases usually allow 1–2 cards because a clean split into
  implementation and validation work is acceptable.
- Ambiguous cases may allow 0 cards because flagging the ambiguity can be the
  correct outcome.
- Do not widen a range after seeing a model's output. Change it only when the
  PRD genuinely supports a different decomposition, and record why.

### Ambiguities

`expected_ambiguities` is a list of topics that a correct breakdown should
flag for an `ambiguous` case. Each entry has:

- `id` — stable identifier such as `A1`.
- `topic` — short human label.
- `keyword_groups` — the same all-groups-must-match rule used for requirements,
  applied to the concatenated `ambiguities` list.

An ambiguity is covered when the draft names the problem (for example, a
missing latency budget or a conflict between 30 and 90 days). A draft that
silently invents a threshold does not cover the ambiguity.

### Categories

- `single_requirement` — one clear user-visible outcome on one or more pages.
- `multi_requirement` — several independently testable outcomes, usually on
  the same page.
- `ambiguous` — a vague, unmeasurable or contradictory requirement. The right
  answer may be zero cards plus an explicit ambiguity.
- `boundary` — an exact numeric, character or permission boundary where the
  off-by-one case matters.

### Review procedure

Before treating any score as evidence:

1. Two reviewers read the case without looking at model output.
2. Both write the requirements, pages, card range and ambiguities they expect.
3. Resolve disagreements on the PRD text alone.
4. Replace `"label_status": "synthetic-unreviewed"` with a reviewed status and
   record reviewers and date.
5. Keep the original labels in version control so changes remain auditable.

The `keyword_groups` are deliberately lexical. A reviewed paraphrase that the
groups miss is a dataset bug; fix the groups and re-run the dataset tests.

One such revision has been applied (2026-12-10, still
`synthetic-unreviewed`). `PRD-FA-04` gained Persian synonyms
(`اطلاع‌رسانی`, `اختصاص`) and English translations for the notification
requirements, and `PRD-EN-06` R3 gained `invalid credentials`,
`failed authentication` and `disclose`. Every original term is still first in
its group; no requirement, page reference, range or must-have flag changed. This
is why coverage for those cases must be quoted from scorer `2.0` onward.

## Scorer

`evals/prd_scoring.py` is pure standard-library Python except for importing the
production Pydantic `Breakdown` model read-only for schema validation. It does
not call a model. Public functions:

- `normalize_text(value)` — case-folds Latin text, maps Persian/Arabic-Indic
  digits to ASCII, folds Arabic yeh/kaf to Persian forms and removes ZWNJ.
- `extract_page_numbers(prd_section)`
- `validate_breakdown(candidate)`
- `match_requirements(case, cards)`
- `score_testability(cards)`
- `score_page_attribution(case, cards)`
- `score_card_count(case, cards)`
- `score_ambiguities(case, ambiguities)`
- `score_language_fidelity(case, cards)`
- `score_atomicity(case, cards)`
- `score_case(case, candidate)`
- `summarize_scores(results)`

`SCORER_VERSION` is `"2.0"`. It is written into every new `results.json` and
every re-scored file, so two runs are never compared across versions without
re-scoring the older one first.

### Dimensions

1. **Schema validity** — the candidate is validated against the production
   `schemas.Breakdown` model. Pydantic errors are reported with their field
   path. If the candidate is invalid, the other dimensions are scored as an
   empty breakdown rather than partially repaired.
2. **Requirement coverage** — only `must_have: true` requirements are in the
   denominator. A requirement is covered when some card's title, goal and
   acceptance criteria contain a match for every keyword group. Coverage is
   `covered / required`, or `None` when there are no required requirements.
   Matching is word-start based: `can` does not match `scan`, `رد` does not
   match `بردارد`, and a numeric term must be a whole token, so `100` does not
   match `1000`. Persian enclitics (`نظر` in `نظرات`) and English inflections in
   keyword groups (`login` in `logins`) still match.
3. **Testability heuristics** — for each card, three binary checks are averaged:
   at least one non-empty criterion, every criterion contains an action/modal
   marker or a measurable term, and no criterion uses only vague language.
   A vague word paired with a measurable bound (for example "fast ... under 2
   seconds") is not penalised. Latin markers accept a closed inflection set
   (`reject` matches `rejected`) but not arbitrary continuations (`show` does
   not match `showcase`).
4. **Page attribution** — each card's `prd_section` must contain a page marker,
   the page must exist in the case, and it must be one of the pages of the
   requirements matched by that card. If no requirement matches, any existing
   case page is accepted. Accuracy is `valid cards / cards`.
5. **Language fidelity** (new in `2.0`) — the share of characters written in
   the script the case uses. A Persian PRD answered in English scores `0.0`
   while its requirement coverage is judged on its own. The metric records the
   output-language defect that a lexical match cannot see; it never changes
   coverage. `None` when a card contains no letters.
6. **Atomicity** (new in `2.0`) — a card that satisfies two or more required
   requirements is reported as merged in `merged_cards`. The score is
   `1 - merged cards / cards`, so `1.0` means one requirement per card. This is
   the dimension that measures the split instruction without relying on the
   card-count range.

Two further dimensions are reported for dataset completeness:

- **Card count** — whether the draft count is inside the labelled inclusive
  range.
- **Ambiguity coverage** — whether expected ambiguity topics appear in the
  `ambiguities` list. It is `None` for cases with no expected ambiguities.

`score_case` returns every dimension plus the case id, language and category.
`summarize_scores` averages only defined values and never turns `None` into
zero.

## Reproduction

The dataset validator and the CLI need no model, API key, package installation
or network connection:

```bash
python -m evals.prd_eval
```

Expected summary:

```text
Cases: 18
Languages: {'en': 12, 'fa': 6}
Categories: {'ambiguous': 3, 'boundary': 2, 'multi_requirement': 5, 'single_requirement': 8}
```

Run the PRD tests only:

```bash
python -m pytest tests/test_prd_eval_dataset.py tests/test_prd_scoring.py -q
```

To score a draft that was produced elsewhere, save the `Breakdown` JSON and
pass it explicitly. The scorer never generates the draft itself:

```bash
python -m evals.prd_eval \
  --score-case PRD-EN-01 \
  --candidate path/to/breakdown.json \
  --output path/to/score.json
```

Optional flags:

- `--dataset PATH` — use another validated JSONL case file.
- `--output PATH` — also write the score JSON to a file.

### Mocked evaluation runner

The runner reuses the exact production prompt through
`prd_prompt.build_prd_messages` (also used by `prd_service.py`) and scores each
output with `evals.prd_scoring.score_case`. It is offline by default: the
default model is the deterministic mock, and no model or API call occurs.

```bash
python -m evals.prd_eval --run
```

Bounded options:

- `--dataset PATH` — validated JSONL case file.
- `--case-id ID` — run one case; repeat to select several.
- `--limit N` — at most 100 selected cases.
- `--repeats N` — 1–5 runs per case.
- `--retries N` — 0–5 retries for exceptions or invalid schema output.
- `--model ID` — explicit model id (mock default: `mock/deterministic`).
- `--output-dir PATH` — directory for `results.json`; defaults to
  `evals/results/prd-<mode>-<timestamp>/`.

Example mocked run:

```bash
python -m evals.prd_eval --run \
  --case-id PRD-EN-01 \
  --repeats 2 \
  --output-dir evals/results/prd-mock-local
```

`results.json` records the dataset SHA-256, selected case ids, repeats, retries,
model id, per-case prompt hash, candidate, attempt count, error type and score,
plus aggregate metrics. API keys and exception messages are never written.

### Prompt variants (BEFORE/AFTER experiment)

Select the prompt under test explicitly with
`--prompt-variant {baseline,experimental}`. The flag defaults to `baseline`, so
normal runner use still exercises the unchanged production prompt.

- `baseline` uses `prd_prompt.build_prd_messages` unchanged.
- `experimental` starts from that exact prompt and replaces only the instruction
  `Keep cards small and independently testable.` with a stronger instruction
  about creating a separate card for each independently testable requirement.
  No other instruction, model id, case, scorer, repeat, retry, temperature or
  token limit changes.

Run matching mock BEFORE/AFTER jobs:

```bash
python -m evals.prd_eval --run \
  --case-id PRD-EN-01 \
  --prompt-variant baseline \
  --output-dir evals/results/prd-baseline-mock

python -m evals.prd_eval --run \
  --case-id PRD-EN-01 \
  --prompt-variant experimental \
  --output-dir evals/results/prd-experimental-mock
```

The result JSON records `config.prompt_variant` and `metadata.prompt_source`.
`results[].prompt_sha256` changes only when the selected prompt changes.

Both models now have a saved baseline and a saved experimental pilot on
`PRD-EN-01` and `PRD-EN-02`, and `openai/gpt-oss-20b` has a saved
baseline/experimental pair on the two multi-requirement cases. See "Saved runs"
above for the inventory. The older two-case write-up in
`evals/results/prd_before_after_report.md` predates scorer `2.0`; current
numbers live in `evals/results/prd_rescore_20261210/report.md`.

### Comparing two runs

`evals.prd_eval.assert_comparable(first, second)` raises `ValueError` unless the
two runs form a pair. A pair requires:

- the **same case set** — exact membership of `config.case_ids`, compared as a
  set, so a 2-case English pilot is never compared with a 2-case
  multi-requirement run; and
- the **same model id** — `metadata.model_id`, so baseline and experimental are
  comparable while 20B and 120B are not.

Case ids are the only valid comparability key. `metadata.dataset_sha256` hashes
the whole 18-case file even when two cases ran, so a shared hash does not prove
a shared selection.

Bounded live experimental pilot (requires separate approval and
`GROQ_API_KEY`):

```bash
python -m evals.prd_eval --run --live \
  --model openai/gpt-oss-20b \
  --case-id PRD-EN-01 \
  --case-id PRD-EN-02 \
  --repeats 1 \
  --retries 0 \
  --prompt-variant experimental \
  --output-dir evals/results/prd_20b_experimental_pilot
```

Re-run the baseline for the same bounded selection only if a fresh comparison
is needed:

```bash
python -m evals.prd_eval --run --live \
  --model openai/gpt-oss-20b \
  --case-id PRD-EN-01 \
  --case-id PRD-EN-02 \
  --repeats 1 \
  --retries 0 \
  --prompt-variant baseline \
  --output-dir evals/results/prd_20b_baseline_recheck
```

A real provider call requires all of `--run --live --model <id>` and a
`GROQ_API_KEY` in the environment. **Do not run `--live` without separate
approval.** The runner does not start the API or write `cards.db`.

### Re-scoring saved runs (offline)

`evals/prd_rescore.py` re-scores already saved candidates with the current
scorer and labels. It reads a `results.json`, never writes to the source file,
never calls a model and writes a new directory:

```bash
python -m evals.prd_rescore \
  --source evals/results/prd_20b_multireq_baseline \
  --source evals/results/prd_20b_multireq_experimental \
  --output-dir evals/results/prd_rescore_20261210
```

`--source` repeats for each run and accepts a run directory or a `results.json`.
Each output `results.json` keeps the original candidate and scores under
`results[].historical_score`, and records:

- `mode: "rescore"` and `config` copied from the source;
- `metadata.scorer_version` (`2.0`), `metadata.source_scorer_version` (the
  version that produced the file, or `unversioned (pre-2.0)`);
- `metadata.dataset_sha256` (current) and `metadata.source_dataset_sha256`;
- `metadata.source_run`, `metadata.rescored_at` and
  `metadata.revised_labels` with `label_revision_status`;
- `historical_aggregate` beside the new `aggregate`.

The directory also receives `report.md`, which separates the two effects:

1. **Scoring effect** — the same candidates scored by the old and the revised
   scorer. These differences come from the scorer and the label revision only;
   they are not model improvements.
2. **Prompt effect** — baseline versus experimental for one model on one case
   set, under the revised scorer. Only here is a delta attributable to the
   prompt.
3. **Notable per-case results** — cases with any dimension below `1.0`, so an
   aggregate cannot hide one bad case (for example a `0.0` language fidelity).

The saved `prd_rescore_20261210` re-score is the reference for all current
numbers. Scorer `2.0` changed results only for `PRD-FA-04` and `PRD-EN-06`
coverage and for one substring testability false positive on 120B `PRD-EN-01`.

Run the PRD tests (all model responses are local mocks):

```bash
python -m pytest \
  tests/test_prd_eval_dataset.py \
  tests/test_prd_scoring.py \
  tests/test_prd_scoring_metrics.py \
  tests/test_prd_runner.py \
  tests/test_prd_prompt.py \
  tests/test_prd_prompt_variants.py \
  tests/test_prd_comparison.py \
  tests/test_prd_rescore.py -q
```

Run the full suite from the repository root:

```bash
python -m pytest -q
```

## Limitations

- **The samples are pilots, not a benchmark.** Every saved run covers two cases
  with one repeat per case. Mock output is a plumbing check, not a quality
  measurement. Do not quote a score as a general quality claim.
- **Labels are synthetic and unreviewed.** They were written for category and
  language coverage, not sampled from real PRDs. Every record carries
  `"synthetic": true` and `"label_status": "synthetic-unreviewed"`, including
  after the 2026-12-10 synonym revision.
- **Requirement coverage is lexical.** It misses valid paraphrases that avoid
  the keyword groups and can match incidental words. The groups are a stable
  test fixture, not a semantic judge. The revision fixed the phrasing seen in
  these pilots, not paraphrase in general.
- **Testability is a heuristic.** It rewards action markers and measurable
  terms; it cannot prove that a criterion is meaningful, complete or correctly
  scoped.
- **Page attribution requires explicit page markers.** `Section 2.1`,
  headings and bare section numbers are not treated as pages. This is
  deliberate: the production prompt asks for a page or section, but this
  scorer measures page attribution only.
- **The sample is small.** Eighteen cases, with five multi-requirement and
  three ambiguous cases, cannot support a general quality claim. Ranges and
  keyword groups should be reviewed before the dataset is used for a decision.
- **The scorer imports the production schema.** That keeps schema validity
  aligned with the API, but a future production schema change will require
  re-running these tests and possibly relabelling cases.
- **Only one repeat per case.** No run-to-run variance is measured, so a single
  observation is all any delta rests on.
- **The Persian output-language issue is unresolved.** `openai/gpt-oss-20b`
  answers the Persian case `PRD-FA-04` in English in both prompt variants:
  `language_fidelity` is `0.0` while coverage is now `1.0`. The experimental
  prompt did not fix this, and no production prompt change was made. Treat
  Persian coverage and Persian output language as two separate results.
- **`language_fidelity` measures script, not language quality.** It counts
  characters in the expected script; a Persian sentence of nonsense still
  scores `1.0`. It also gives an aggregate of `0.5` on a mixed English/Persian
  case set, so read it per case.
- **`atomicity` does not catch the opposite failure.** A card is merged when it
  satisfies two required requirements lexically. One requirement split across
  two cards is not flagged; it shows up as missing coverage instead.
- **The two new dimensions have no history.** `language_fidelity` and
  `atomicity` did not exist before scorer `2.0`, so their re-scored values
  cannot be compared with the historical files.
- **Re-scoring is not re-running.** A `rescore` file reuses the saved
  candidate. It cannot show how a model would behave today, and it does not
  remove the one-candidate-per-case limitation.
- **No production behaviour changed.** The PRD prompt, `prd_service.py`, the
  API schema, duplicate detection, security and architecture are untouched.
