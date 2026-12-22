# Record 0004: Agent Runner C1c-1 requirements-to-policy traceability

- **Status:** Draft supporting record for human/instructor review —
  **documentation only; no policy is accepted here and nothing here enables
  execution.**
- **Date:** 2026-12-22
- **Branch:** `feature/agent-runner` (expected HEAD `56b149b`)
- **Scope:** C1c-1 alignment of ADR 0002 and ADR 0003 with the provided
  Zero Magic Internship Plan and teaching-slide requirements. No code, test,
  schema, endpoint, configuration, CI, or state-machine change.
- **Related:** `docs/adr/0002-agent-runner-contract.md`,
  `docs/adr/0003-agent-runner-policy-decision-review.md`, `spec.md`,
  `architecture.md`, `AGENTS.md`, `app/agent_runner.py`,
  `tests/test_agent_runner_safety.py`,
  `tests/test_agent_runner_lifecycle.py`.

## 1. Source basis and verification limitation

References use these citation keys:

- **SRC-C1c1 (R1–R16):** the C1c-1 task prompt dated 2026-12-22, which provides
  the requirement summaries attributed to the instructor's Zero Magic
  Internship Plan and teaching slides.
- **ADR-0002**, **ADR-0003 Pn**, **spec.md**, **architecture.md §n**, and code
  symbols already in this repository.

**Source verification is pending.** The original instructor HTML teaching
materials were not found as tracked files in this repository, and C1c-1 did not
access external network sources. Requirements R1–R16 below are therefore cited
only as the prompt-provided source summaries. No slide number, file path,
quotation, or HTML detail is invented or claimed as independently verified.
When the original materials become available, a later review must verify these
summaries against them.

### Binding requirements versus illustrative examples

R1–R16 are treated as the binding instructor requirement set for the target
workflow. Within them, **capabilities** are binding while **concrete
illustrative values and infrastructure choices are not automatically fixed**:

- A per-run turn limit and budget cap are required (R5), but the example
  "30 maximum turns" is illustrative, not a mandated fixed value.
- Specific CLI commands, image names, model names, container-runtime settings,
  timeout numbers, and other exact infrastructure settings are illustrative
  choices unless separately approved.
- **Gitea versus GitHub:** the provided instructor materials describe Gitea as
  the Git source of truth, while this repository currently uses GitHub
  (`.github/workflows/tests.yml`). This is recorded as an **infrastructure
  alignment decision**, not as a completed migration. No migration, remote
  access, credential change, or CI change was performed.

## 2. Requirements-to-policy traceability matrix

Legend: **Established** = instructor requirement from SRC-C1c1; **Mismatch** =
current repository behavior conflicts with the target; **Required capability**
= binding design capability not yet implemented; **Open** = genuinely
unanswered product requirement; **Eng.** = engineering/configuration choice
with a clearly labeled recommendation, not instructor approval.

| ID | Provided requirement summary (SRC-C1c1) | Classification | Current repo/policy mapping | Gap or needed decision |
|---|---|---|---|---|
| **R1** | Target workflow has six stages: Spec → Ready → Building → Checks → Validation → Done. | Established target; **Mismatch** | Current five stages `spec → ready → in_progress → review → done` (`app/models.py:CardStatus`, `ALLOWED_TRANSITIONS`, `spec.md`). | Six-stage mapping, stage meaning, API/frontend/test impact, and migration are an open product decision. **No state-machine change in C1c-1.** |
| **R2** | Humans write and approve card specifications before Ready. | Established | Humans (`admin`/`member`) create cards and perform `spec → ready`; `agent` is denied `spec → ready` with `403` (`app/models.py:AGENT_FORBIDDEN_TRANSITIONS`, `app/cards/service.py:_validated_update`, Batch D). | Mostly aligned. Whether a *different* human must approve the spec remains an open product decision; existing N-7 rule imposes no independent-human rule. |
| **R3** | The Runner picks up eligible Ready cards. | Established target; corrects earlier approval assumption | ADR-0002 currently says execution must be triggered by an explicit human action and never automatically by card status. C1a/C1b implement no pickup or worker. | Card `ready` after human spec approval is the established eligibility point. A separate per-run approval is **not** established as mandatory; pickup mechanism (poll/queue/dispatch) is an engineering/open decision. |
| **R4** | A coding agent works headlessly on a dedicated branch and in an isolated execution environment. | Established target | ADR-0002 workspace/sandbox guardrails; no executor, container, branch, or worktree exists. | Required eventual Runner capability. Isolation implementation is an engineering choice; no implementation in C1a/C1b/C1c-1. |
| **R5** | Every run has its own container, scoped token, turn limit, and budget cap. | Established capabilities; illustrative values | ADR-0002 requires task-scoped credentials and bounded resources; no run exists. | Per-run container/scoped token/turn limit/budget cap are required. Exact limits (e.g. 30 turns), images, and token TTL are illustrative until decided. |
| **R6** | Git worktrees isolate development work. | Established capability | ADR-0002 permits future isolated clone/worktree; no Git operation exists. | Required eventual worktree isolation; layout/branch naming/protected-branch rules are engineering choices. |
| **R7** | Successful agent work produces a commit, a pushed branch, and a pull request. | Established eventual requirement | ADR-0002/P9 previously proposed local-only work with no push/PR in the initial phase. C1a/C1b perform no Git operations. | **Correction:** scoped automated branch creation, commit, push, and PR creation are eventual Runner requirements, not prohibited or merely optional. Autonomous merge remains prohibited (R11). |
| **R8** | CI and a separate reviewer agent check the PR against acceptance criteria. | Established target | CI exists as GitHub Actions (`tests.yml`); no Runner PR, CI integration, or reviewer agent exists. Cards have no structured `acceptance_criteria` field (`spec.md` card fields; PRD drafts fold criteria into description). | CI + separate reviewer agent are required. Reviewer-agent identity/permissions and how acceptance criteria are supplied/stored are open product/design decisions. |
| **R9** | The coding agent cannot validate its own work. | Established | Batch D denies `agent` `review → done` (`app/models.py:AGENT_FORBIDDEN_TRANSITIONS`); one shared `agent` role cannot distinguish coding vs reviewer identity. | Required separation. Whether a separate reviewer account/role or per-run capability boundary is used is an open design/product decision. |
| **R10** | A human reviews the diff and authorizes merge or returns the work for correction. | Established; partial **Mismatch** | Human roles exist; `review → done` is human-authorized in the five-stage model. N-7 decision 3 forbids backward moves and says no rework path is approved (`spec.md`). | Human diff review and merge authorization are established. "Returns the work for correction" conflicts with the current no-backward/no-rework rule and needs an approved workflow decision. No autonomous merge (R11). |
| **R11** | No autonomous merge is permitted. | Established prohibition | ADR-0002/P9 prohibit autonomous merge/deploy; no Git code exists. | Must remain prohibited in every future phase. Merge is human-authorized after review (R10). |
| **R12** | Claiming a card must be concurrency-safe; exactly one claimant wins. | Established required design capability | C1b has no persistence/worker/claiming; P7 previously deferred full mechanics. | Promoted to required Runner design capability now: atomic single-winner claim, transactional, unique/compare-and-set protected. Implementation mechanism is engineering. |
| **R13** | Run-related database changes must preserve transactional consistency. | Established required design capability | Existing project has transactional card writes/counters (`app/cards/repository.py`, `tests/test_concurrency_safety.py`); no run tables exist. | Required for run/claim/idempotency/audit records; schema and transaction design need review (P5/P7). |
| **R14** | Retries, duplicate requests, and webhooks must be handled idempotently. | Established required design capability | No run/webhook/retry system exists; AI quota paths are transactional but not an idempotency contract. | Required idempotency keys/deduplication for request creation, claim, retries, webhook events; exact key scope/TTL is an engineering decision. |
| **R15** | Runs need traceability, sanitized logs, clear failure handling, and bounded resource usage. | Established required capability | `app/security_logging.py` provides bounded sanitized `cards.security` events; ADR-0002 requires audit/resource limits; no runner implementation. | Required. Numeric limits/retention/alerting are open configuration/ops decisions; sanitization and boundedness are required baseline capabilities. |
| **R16** | Final product must support a live demonstration of a card progressing through the full workflow. | Established acceptance goal | Current demo can cover only the five-stage human workflow; Agent Runner execution is disabled; six-stage workflow is not present. | Demo requires resolved workflow mapping, implementation phases, and an approved execution boundary later. No functional capability is added by C1c-1. |

## 3. Established instructor requirements versus remaining choices

### 3.1 Policies established by the instructor requirements

1. Six-stage target workflow (R1).
2. Humans write and approve specifications before `Ready` (R2).
3. Runner pickup of eligible `Ready` cards (R3); no mandatory extra
   admin-only per-run approval follows from the provided summary.
4. Headless coding agent on a dedicated branch in an isolated environment (R4).
5. Per-run container, scoped token, turn limit, and budget cap (R5).
6. Git worktree isolation (R6).
7. Commit, pushed branch, and pull request on successful work (R7).
8. CI plus a separate reviewer agent against acceptance criteria (R8).
9. Coding agent cannot validate its own work (R9).
10. Human diff review and merge authorization, or return for correction (R10).
11. No autonomous merge (R11).
12. Concurrency-safe atomic claiming with exactly one winner (R12).
13. Transactional consistency for run-related database changes (R13).
14. Idempotent retries, duplicate requests, and webhooks (R14).
15. Traceability, sanitized logs, clear failure handling, bounded resource
    usage (R15).
16. Live demonstration through the full workflow (R16).

### 3.2 Genuinely unanswered product requirements

These are **not** settled by the provided summaries and must not be invented:

- Exact mapping/names for the six stages, especially `Checks` and
  `Validation`, and the rework/return-for-correction path versus the current
  no-backward-transition rule (R1, R10; N-7 decision 3).
- Whether agent HTTP/board access or Runner eligibility is limited to cards
  assigned to that agent (`assignee_id == agent_id`); existing N-7 shared-board
  policy remains unchanged until decided (P1).
- Whether a separate per-run approval gate is ever adopted. It must **not** be
  made mandatory by default; if adopted later, requester independence,
  approver roles, TTL/revocation, and cancellation semantics need decisions
  (P2, P3, P6).
- Cancellation authority and handling of partial work (P4).
- Reviewer-agent identity/account/role model and authority boundaries; how
  structured acceptance criteria are supplied; which human role(s) authorize
  merge (R8–R10).
- Gitea versus GitHub as Git source of truth and CI/PR platform alignment
  (infrastructure alignment decision, not a completed migration).
- Retention duration, alerting/shipping expectations, and incident ownership
  (P12); whether numeric limits/quota defaults are product-fixed or
  operator-configurable (P11).
- Whether additional human approval roles beyond existing `admin`/`member` are
  needed for spec approval (R2).

### 3.3 Engineering choices and conservative recommendations (not instructor-approved)

All recommendations below are **proposals for review**, not accepted policy:

- **Persistence/claiming (P5, P7):** add reviewed additive run/claim/idempotency
  tables; enforce one active run per card with unique/transactional constraint;
  atomic compare-and-set/lease with fencing; idempotency keys bounded in scope
  and retention; safe recovery requires explicit audited transition, never
  silent duplicate execution.
- **Approval model (P2, P3, P6):** preserve the C1b pure model as an optional
  contract; do **not** require it for every run. If a gate is later adopted,
  forbid requester self-approval, restrict production approval to a documented
  role set, and use a short single-use server-evaluated approval.
- **Workspace/Git (P9):** per-run container plus fresh worktree/clone outside
  the application repo and secrets; dedicated non-protected branch; scoped
  short-lived Git credential; commit/push/PR only on that branch; no force
  push, branch deletion, protected-branch write, deploy, or merge; CI and a
  separate reviewer agent before human review.
- **Credentials/network/limits (P8, P10, P11):** per-run short-lived
  least-privilege server-hashed revocable token; deny-all egress by default
  with reviewed offline mirror/allow-list; configurable bounded limits with
  fail-closed validation. Illustrative starting values (e.g. 10 minutes, 1 GiB,
  caps in the old P11 table, or 30 turns from teaching examples) are **not**
  instructor-mandated values.
- **Logging/retention (P12):** safe allow-listed metadata only, one sanitized
  `cards.security` event per transition/refusal/claim/retry/cleanup, no raw
  commands/output/card content/secrets; persist lifecycle audit rows if P5
  schema is approved; 90-day retention and manual incident runbook are
  proposals only.

## 4. Five-stage versus six-stage workflow mismatch

| Target (SRC-C1c1 R1) | Current repository (`spec.md`, `app/models.py`) | Status |
|---|---|---|
| Spec | `spec` | Name differs in case only; human drafting/approval semantics partly align. |
| Ready | `ready` | Aligns at a high level; Runner eligibility/assignment rules still need decision. |
| Building | `in_progress` | Closest current analog; rename/semantics/API mapping unapproved. |
| Checks | *(no stage)* | Missing; CI/automated checks placement and gating unapproved. |
| Validation | `review` | Closest current analog, but separate reviewer agent/CI and validation meaning are unapproved. |
| Done | `done` | Existing `review → done` is human-authorized; agent denied. |

Additional mismatches:

- `R10` "returns the work for correction" conflicts with N-7 decision 3 and
  `ALLOWED_TRANSITIONS`, which forbid backward moves and declare no rework path
  approved.
- Existing card fields do not include a structured acceptance-criteria field
  (`spec.md`); PRD preview drafts carry `acceptance_criteria` but card creation
  folds them into `description`.
- Adding stages or rework changes the Pydantic enum, transition table,
  database CHECK/status storage if applicable, API contracts, assistant move
  proposals, frontend controls, and tests. **C1c-1 changes none of them.**

## 5. Required Runner design capabilities promoted in C1c-1

These move from "deferrable/open implementation detail" to **required design
capabilities** for any future Runner implementation:

1. Atomic card claiming with exactly one winning claimant (R12).
2. Idempotent handling of retries, duplicate requests, and webhooks (R14).
3. Transactional run/claim/approval/idempotency database changes (R13).
4. Safe recovery from crashes, stale claims/leases, and partial failures
   without silent duplicate execution (R14, R15).
5. Traceable sanitized lifecycle/audit records and bounded resource usage (R15).
6. Per-run isolated container/worktree, scoped token, turn limit, budget cap
   (R4–R6).
7. Scoped automated branch creation, commit, push, and PR creation on success
   (R7), with CI and separate reviewer-agent validation (R8–R9).
8. Human diff review/merge authorization or correction return, with no
   autonomous merge (R10–R11).

None of these capabilities is implemented or enabled by C1c-1. C1a/C1b remain
the accepted code baseline: execution is disabled by default and
`AgentRunner.request_execution` refuses every call.

## 6. Minimum remaining decisions before persistence, claiming, and execution

### Before persistence

| ID | Decision | Type | Conservative recommendation |
|---|---|---|---|
| D1 | Six-stage workflow mapping, including `Checks`/`Validation` and return-for-correction/rework semantics. | Unanswered product requirement | Do not alter the five-stage state machine until the mapping and rework path are explicitly approved. |
| D2 | Minimal run/claim/idempotency record model, statuses, constraints, and schema/migration review. | Engineering choice + schema approval | Additive reviewed migration; link runs to card/agent/actor; store only safe metadata; keep approval records optional unless a gate is adopted. |
| D3 | Runner eligibility and assignment scope for `Ready` cards. | Unanswered product requirement | Require `card.assignee_id == target_agent_id` for Runner eligibility while leaving existing HTTP board policy unchanged; fail closed if absent/changed. |
| D4 | Retention/redaction minimum and persistence of sanitized audit/lifecycle rows. | Product/ops + security | Allow-listed metadata only; persist minimal lifecycle/audit rows if D2 approved; 90-day proposal pending approval. |

### Before worker claiming

| ID | Decision | Type | Conservative recommendation |
|---|---|---|---|
| D5 | Claim transaction semantics, lease/heartbeat/fencing, stale-claim recovery and retry policy. | Engineering choice | Single transaction compare-and-set/unique active-run constraint; expired lease fails closed and requires explicit audited recovery, never duplicate concurrent execution. |
| D6 | Idempotency key scope/TTL and duplicate request/webhook behavior. | Engineering choice | Idempotency keyed to authenticated actor + card + normalized request or webhook event ID; replay returns same result, no second run; bounded retention. |
| D7 | Concurrency caps and operator configuration policy. | Product/ops + engineering | Initial proposed cap 1 global / 1 per card / 1 per agent; configurable, fail-closed parsing; values not fixed by SRC-C1c1. |

### Before execution

| ID | Decision | Type | Conservative recommendation |
|---|---|---|---|
| D8 | Reviewer-agent identity/permissions and acceptance-criteria source. | Unanswered product requirement | Separate reviewer identity from coding agent; reviewer cannot approve its own coding work or merge; structured acceptance criteria source requires product decision. |
| D9 | Git source-of-truth alignment (Gitea vs GitHub), branch/protected-branch/PR/CI workflow. | Infrastructure alignment decision | Decide alignment before building remote integration; no migration yet; target only non-protected task branches; human merge only. |
| D10 | Scoped token/agent credential provisioning, storage, TTL, revocation, and operator workflow. | Security/product + engineering | Per-run short-lived least-privilege server-hashed revocable token; no host secrets/admin tokens; no real credentials before approval. |
| D11 | Human merge authority, cancellation authority, and correction-return authority. | Unanswered product requirement | Reuse documented human roles after explicit approval; requester/admin cancellation proposal; never allow autonomous merge or agent validation. |
| D12 | Numeric limits/budget defaults, network/model allow-list, retention/alerting/incident policy. | Product/ops + engineering | Configurable limits with fail-closed defaults; deny-all egress default; illustrative 30-turn example is not mandatory; manual incident runbook. |

A separate per-run approval gate is **not** on this minimum list because the
provided instructor requirements make human-approved `Ready` cards the Runner
eligibility point and do not mandate an additional admin-only approval. The
C1b contract remains available if a documented product decision later adopts
such a gate (P2, P3, P6).

## 7. Proposed next small test-first implementation phase

**Proposed phase (recommended, not approved or implemented here): C1d-1 —
run-record persistence and atomic single-winner claim contract, with execution
still disabled and no worker/container/Git/network/credential side effects.**

Start only after the persistence/claim blockers D1–D7 are recorded (or D1 is
explicitly deferred by narrowing the phase so it cannot change card status).
Acceptance criteria:

1. **Failing-first tests exist before implementation** for additive run-record,
   claim, and idempotency persistence on isolated temporary SQLite; no test
   touches real `cards.db`, `.env`, PostgreSQL, or network.
2. **Concurrent claiming test:** N concurrent claim attempts on one eligible
   `Ready` card produce exactly one winner; all others receive a deterministic
   conflict/idempotent result, one active run maximum per card, and no partial
   claim/audit rows on failure (transactional rollback).
3. **Idempotency test:** repeated request creation/claim with the same
   idempotency key returns the same run/result without creating a second run;
   different actors/keys cannot collide; retries/webhook duplicates are safe.
4. **Safe recovery test:** stale claim/lease cannot be silently double-claimed;
   recovery requires an explicit audited transition and never creates a second
   concurrent execution or duplicate side effect.
5. **Schema/migration review test:** migration is additive, preserves all
   existing rows, matches SQLite bootstrap/Alembic parity, and does not modify
   existing revisions; PostgreSQL offline SQL only if schema changes are
   approved.
6. **Safety boundary preserved:** `AGENT_RUNNER_ENABLED` remains
   default-disabled; `AgentRunner.request_execution` still refuses
   unconditionally even with an approved C1b record; no subprocess, process or
   thread start, container, worktree, Git command, network call, background
   worker, credential provisioning, or automatic card-status mutation is
   added.
7. **Audit tests:** claim/conflict/idempotent replay/recovery/denial events use
   only allow-listed safe metadata on `cards.security` and never include card
   content, prompts, commands, paths, tokens, secrets, or raw exception text.
8. **Core contracts green:** all existing C1a/C1b and agent authorization tests
   remain green; six-stage workflow changes, if any, occur only in a separate
   explicitly approved phase.

## 8. Approval state

**Approval state: pending — C1c-1 records requirements and corrections only; no
instructor approval is claimed for any engineering recommendation, and no
Runner behavior is enabled.**
