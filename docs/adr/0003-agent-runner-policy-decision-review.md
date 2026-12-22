# ADR 0003: Agent Runner C1c policy decision review (C1c-1 requirement alignment)

- **Status:** Draft decision record for human/instructor review, updated by
  C1c-1 to align with the provided instructor requirements — **no
  engineering recommendation in this document is accepted or implemented;
  nothing in this document enables execution.**
- **Date:** 2026-12-22
- **Branch:** `feature/agent-runner` (C1c-1 expected HEAD `56b149b`)
- **Scope:** Documentation only (C1c-1). Reconciles P1–P13 and the Runner
  policy with the instructor's Zero Magic Internship Plan and supporting
  teaching materials as provided in the C1c-1 prompt summaries. It does not
  modify C1a/C1b behavior, code, schema, endpoints, tests, configuration,
  state machine, or CI.
- **Related:** `docs/adr/0002-agent-runner-contract.md`,
  `docs/adr/0004-agent-runner-requirements-traceability.md`,
  `app/agent_runner.py`, `tests/test_agent_runner_safety.py`,
  `tests/test_agent_runner_lifecycle.py`, `app/auth.py`, `app/models.py`,
  `app/cards/service.py`, `app/cards/repository.py`,
  `app/security_logging.py`, `spec.md`, `architecture.md` §9/§18–§21,
  `tests/test_agent_authorization.py`, `tests/test_agent_role.py`,
  `tests/test_concurrency_safety.py`.

## 1. Status, source basis, and reading guide

This record separates four categories:

1. **Established baseline in the repository** — C1a disabled boundary, C1b
   pure request/approval contract, Batch D agent transition gate, N-7
   confirmed product decisions, sanitized `cards.security` logging, and the
   ADR 0002 guardrails.
2. **Instructor-established requirements (R1–R16)** — the requirement
   summaries provided in the C1c-1 task prompt, attributed to the Zero Magic
   Internship Plan and teaching slides. The original HTML materials were not
   found as tracked files in this repository, so **source verification is
   pending**; no slide number, path, quotation, or HTML detail is fabricated.
3. **Genuinely unanswered product requirements** — choices not settled by the
   provided summaries and requiring an explicit human/instructor decision.
4. **Engineering recommendations** — conservative proposals for review,
   clearly labeled as **not instructor-approved**; each requires approval
   unless it merely restates an established requirement.

The full R1–R16 traceability matrix with source keys and the five-stage versus
six-stage mismatch table is in
`docs/adr/0004-agent-runner-requirements-traceability.md`.

### C1c-1 corrections in one place

- **Six-stage target workflow:** Spec → Ready → Building → Checks →
  Validation → Done. The repository currently implements five stages
  (`spec → ready → in_progress → review → done`) and forbids backward moves
  and rework. The mismatch, including R10 "returns the work for correction"
  versus N-7 decision 3, is documented; **the state machine is not modified
  in C1c-1.**
- **No mandatory extra per-run approval:** human-written/human-approved specs
  before `Ready` are the established eligibility gate and the Runner picks up
  eligible `Ready` cards (R2–R3). The previous assumption that every Runner
  execution requires a separate admin-only approval is corrected. The C1b
  approval model is preserved as an **available pure contract**, not required
  for every run unless a documented product decision adopts it.
- **Scoped Git automation is eventual requirement:** dedicated branch, commit,
  pushed branch, and PR creation on successful work (R7) are eventual Runner
  requirements, not prohibited. **Autonomous merge remains prohibited**
  (R11); CI plus a separate reviewer agent check the PR (R8), the coding
  agent cannot validate its own work (R9), and a human reviews the diff and
  authorizes merge or returns for correction (R10).
- **Required design capabilities promoted:** atomic card claiming with
  exactly one winner (R12), idempotent retries/duplicate requests/webhooks
  (R14), transactional run-related database changes (R13), safe recovery, and
  traceable sanitized logs/clear failure handling/bounded resource usage
  (R15). They are no longer deferrable implementation details.
- **Gitea versus GitHub:** the instructor materials describe Gitea as the Git
  source of truth while this repository uses GitHub. This is an infrastructure
  alignment decision, **not a completed migration**; no network, credential,
  CI, or remote change was made.

### Relevant existing evidence

- `app/agent_runner.py` implements only the disabled-by-default configuration
  boundary and the pure, in-memory C1b model (`ExecutionRequestRecord`,
  `ApprovalRecord`, `transition_execution_request`, `expire_execution_request`,
  `is_execution_approved`, `AgentRunner.request_execution`). There is no
  persistence, endpoint, worker, sandbox, Git, network, or credential code.
- `tests/test_agent_runner_safety.py` blocks process and credential primitives,
  asserts no database/process/thread side effects, and uses an AST import guard
  that excludes execution, Git, network, and credential modules from
  `app/agent_runner.py`.
- `tests/test_agent_runner_lifecycle.py` covers the six non-executable states
  (`requested`, `awaiting_approval`, `approved`, `rejected`, `cancelled`,
  `expired`), explicit human approval binding/expiry/replay checks, and
  refusal of approved records by the disabled/unavailable boundary. Its default
  test data uses `requested_by=30` and `approver_id=30`, and accepts `member`
  as an approver/cancel actor — showing the pure model deliberately does not
  choose production independence, roles, or cancellation policy.
- `app/models.py:AGENT_FORBIDDEN_TRANSITIONS` and
  `app/cards/service.py:_validated_update` enforce only the two Batch D
  denials (`spec → ready`, `review → done`) for the `agent` role inside the
  card-update transaction. No ownership, assignee-scope, claiming, run, or
  per-card ACL check exists.
- `app/models.py:CardStatus`/`ALLOWED_TRANSITIONS` implement the current
  five-stage workflow and forbid backward moves/rework (`spec.md`).
- `app/auth.py` uses opaque bearer tokens with server-side hashed sessions,
  an 8-hour TTL (`TOKEN_TTL_SECONDS`), role-only authorization
  (`get_current_user`, `require_admin`), and no token scopes, per-run tokens,
  or card-level restrictions.
- `app/cards/repository.py` and `tests/test_concurrency_safety.py` show the
  project's existing transactional/locked-write, atomic-counter, and rollback
  patterns; they are a precedent for run/claim transactions, not a claim
  implementation.
- `app/security_logging.py:log_security_event` emits bounded JSON on
  `cards.security` (64-character fields, at most 8 metadata fields, control
  characters stripped, actor ID only, no passwords/tokens/card content).
  `architecture.md` §9 records that logs are process-local with no shipping,
  retention policy, alerting, or correlation ID.
- `spec.md` and `architecture.md` §18–§19 state that agent
  ownership/assignment scope, human independent validation, and agent
  credential provisioning remain open decisions; real agent credentials must
  stay unissued outside isolated tests.

## 2. Policy decisions P1–P13 (C1c-1 review)

Each item records the question, instructor-established points, remaining
choice type, evidence, a conservative **engineering recommendation** (not
instructor approval), and current approval status.

### P1. Agent access scope and Runner eligibility: assigned cards versus shared board

- **Question:** May an `agent` token read/edit/move only cards assigned to that
  agent (`cards.assignee_id == agent_id`), or does it keep the current
  member-level shared-board surface? Which `Ready` cards are eligible for
  Runner pickup/claim and must the target card be assigned to the target
  agent?
- **Instructor-established:** human-approved `Ready` cards are eligible for
  Runner pickup (R2–R3); claiming must be concurrency-safe (R12). The provided
  summaries do not establish whether agent HTTP access or Runner eligibility
  requires `assignee_id == agent_id`.
- **Remaining choice:** **unanswered product requirement** (eligibility/ACL
  rule); implementation of enforcement is engineering.
- **Evidence:** `spec.md` (Authentication and Roles; Assignment; Current
  Implemented Behavior — Permissions) and `architecture.md` §18–§19 state the
  shared board has no ownership/ACL (N-7 decisions 1–2) while agent
  ownership/assignment scope remains open. `app/cards/service.py`
  (`_validated_update`, `list_cards`, `get_card`) has no actor-based ownership
  check; only `require_admin` and the Batch D transition gate restrict agents.
- **Alternatives:** (a) keep member-level shared-board access; (b) restrict
  agent reads and writes to assigned cards; (c) full read visibility but write
  only on assigned cards; (d) scope only Runner eligibility/claiming to
  assigned cards while leaving existing HTTP card permissions unchanged until
  a separate decision.
- **Trade-offs:** Full board access matches N-7 and avoids new ACL work but
  widens blast radius and card-content exposure. Assignment-only scoping
  reduces risk but changes existing API behavior and complicates legacy
  free-text `assignee` rows and multi-human workflows. Option (d) is a narrow
  Runner safety gate that avoids silently changing the board API.
- **Engineering recommendation (not instructor-approved):** for Runner
  eligibility, require `card.status == ready` after human spec approval and
  `card.assignee_id == target_agent_id` at claim time; re-check inside the
  atomic claim transaction; fail closed if assignment is absent or changes.
  Keep existing card HTTP visibility unchanged until the instructor separately
  approves an ownership/ACL change.
- **Approval status:** **Product decision required for Runner eligibility
  rule** (hard blocker before worker claiming); any broad HTTP ACL change stays
  deferred.

### P2. Requester self-approval of optional execution requests

- **Question:** If an optional separate per-run approval gate is ever adopted,
  may the human who requested execution approve that same execution request?
- **Instructor-established / correction:** a separate per-run approval is
  **not** required for every Runner execution; human spec approval before
  `Ready` plus human diff/merge review are established. The coding agent
  cannot validate its own work (R9). Provided requirements do not mandate a
  per-run request approval flow.
- **Remaining choice:** **conditional unanswered product requirement** only if
  an optional per-run approval gate is adopted; not a blocker for the default
  Runner flow.
- **Evidence:** `app/agent_runner.py:_validate_approval_decision` enforces
  that the approver is not the target agent but does not compare `approver_id`
  with `requested_by`; `tests/test_agent_runner_lifecycle.py` default fixture
  has `requested_by=30` and `approver_id=30` and passes. ADR 0002 C1c-1
  corrects the earlier mandatory-gate assumption.
- **Alternatives (if a gate is adopted):** (a) allow requester self-approval
  (current pure-model behavior); (b) require an independent human; (c) allow
  self-approval only for admins or single-operator setups; (d) require two
  distinct humans.
- **Engineering recommendation (not instructor-approved):** do **not** make a
  per-run approval mandatory. If one is adopted later, forbid requester
  self-approval: the approver must be a human whose user ID differs from
  `requested_by` and the target `agent_id`. Keep the C1b pure model unchanged
  until an approved code change narrows it.
- **Approval status:** **Not a default blocker.** Decision required only if
  the product adopts an optional per-run approval gate.

### P3. Human roles allowed to approve or reject optional execution requests

- **Question:** If an optional per-run approval gate is adopted, may both
  `admin` and `member` approve/reject, or only `admin`?
- **Instructor-established:** humans write and approve specifications before
  `Ready` (R2); a human reviews the diff and authorizes merge or returns work
  for correction (R10). The summaries do not establish a separate per-run
  approval role set.
- **Remaining choice:** **conditional unanswered product requirement** if a
  gate is adopted; not a blocker for the default Runner flow.
- **Evidence:** `app/agent_runner.py:HUMAN_APPROVER_ROLES` accepts
  `{"admin", "member"}` and rejects `agent`/unknown roles; tests confirm both
  human roles can approve in the pure model. Existing card workflow allows
  both human roles (`spec.md`). `app/auth.py:require_admin` shows the
  existing admin-only pattern.
- **Alternatives (if a gate is adopted):** (a) `admin` and `member`;
  (b) `admin` only; (c) card assignee if human plus `admin`; (d) role-specific
  rule.
- **Engineering recommendation (not instructor-approved):** if a separate
  per-run approval gate is adopted, allow only `admin` at the production
  persistence/endpoint boundary until decided; deny `member`, `agent`, and
  unknown roles with `403` and one sanitized audit event. Keep the C1b pure
  model unchanged.
- **Approval status:** **Conditional, not a default blocker.**

### P4. Cancellation authority, allowed states, and partial work

- **Question:** Who may cancel a request/run (requester, card assignee, any
  member, admin only, target agent, or other role), at which states, and what
  happens to partial work?
- **Instructor-established:** runs need clear failure handling and bounded
  resource usage (R15); successful work is delivered via commit/pushed branch/
  PR (R7); no autonomous merge (R11). Cancellation authority and partial-work
  retention are not specified in the provided summaries.
- **Remaining choice:** **unanswered product requirement** (authority and
  partial-work policy); clean process/workspace teardown mechanics are
  engineering.
- **Evidence:** `app/agent_runner.py:ALLOWED_EXECUTION_REQUEST_TRANSITIONS`
  permits `requested|awaiting_approval|approved → cancelled`; the pure
  transition validates actor ID/role shape only and grants no production
  authority. `tests/test_agent_runner_lifecycle.py` exercises cancellation with
  a `member` actor. There is no `running` state in C1b and no run/claim state.
- **Alternatives:** (a) any authenticated member may cancel non-terminal
  requests; (b) original human requester or any admin; (c) admin only;
  (d) also allow card human assignee or target agent. For running work: stop
  and delete workspace, retain bounded sanitized artifact, or keep partial
  work for review.
- **Engineering recommendation (not instructor-approved):** at C1b states,
  allow cancellation only by the original human requester (`requested_by`) or
  an `admin`; deny `agent` and unrelated members. Cancellation is terminal.
  For a future running state, require authorized cancellation with
  process-tree stop and workspace/worktree cleanup; do not auto-merge, and do
  not push partial work unless a separate bounded-artifact/PR policy is
  approved.
- **Approval status:** **Product decision required before cancellation
  endpoint/worker cancellation; not a C1c persistence blocker, but required
  before execution.**

### P5. Persistence, transactional run records, and audit traceability

- **Question:** What run/claim/approval state must be persisted, how are
  run-related database changes kept transactionally consistent, and what
  sanitized audit records are required?
- **Instructor-established:** run-related database changes must preserve
  transactional consistency (R13); runs need traceability and sanitized logs
  (R15); retries/duplicate requests/webhooks must be idempotent (R14); atomic
  claiming exactly one winner (R12). Separate per-run approval records are
  **not** mandatory unless an optional gate is adopted; approval-specific
  persistence is conditional.
- **Remaining choice:** **schema/table/transaction design and retention are
  engineering decisions requiring schema review**; whether any automated
  alerting/retention duration is required is product/operations policy.
- **Evidence:** C1b's `ApprovalRecord`/`ExecutionRequestRecord` are immutable
  in-memory dataclasses only; `app/agent_runner.py` imports no database
  module (pinned by AST guard). Existing `cards.security` events are
  process-local logs (`architecture.md` §9) with no shipping/retention.
  Existing card writes/counters use locked transactions
  (`app/cards/repository.py`, `tests/test_concurrency_safety.py`).
- **Alternatives:** (a) rely only on card `ready` status and process logs;
  (b) dedicated transactional run/claim/idempotency tables with sanitized
  append-only lifecycle/audit records and optional approval records;
  (c) columns updated in place; (d) external store/queue.
- **Engineering recommendation (not instructor-approved):** require
  persisted, transactional run/claim/idempotency records with an additive
  reviewed migration; enforce unique/transactional single-winner claiming and
  idempotent replay; emit one sanitized `cards.security` event per accepted/
  denied lifecycle transition, claim conflict, retry/replay, and recovery.
  Persist immutable approval records only if an optional approval gate is
  adopted. Card `ready` is eligibility after human spec approval, not a
  substitute for run/claim traceability. Schema/migration design requires
  separate review; C1c-1 adds neither.
- **Approval status:** **Required capability (R12–R15); concrete schema,
  migration, and retention policy need review/approval. Hard blocker before
  persistence implementation.**

### P6. Optional approval expiry and revocation

- **Question:** If an optional per-run approval gate is adopted, how long is
  an approval valid, how is it consumed, who may revoke it, and what does
  revocation do?
- **Instructor-established:** per-run scoped token, turn limit, and budget cap
  are required (R5); no separate per-run approval gate is required by default.
- **Remaining choice:** **conditional unanswered product requirement** if the
  optional gate is adopted; per-run credential TTL is an engineering/security
  decision under P8.
- **Evidence:** C1b already requires `ApprovalRecord.expires_at` and makes
  `is_execution_approved` fail closed when `now >= approval.expires_at`
  (`tests/test_agent_runner_lifecycle.py`). There is no revocation operation
  or `revoked` state in `app/agent_runner.py`.
- **Alternatives (if a gate is adopted):** (a) long-lived/non-expiring
  approval; (b) short fixed TTL; (c) single-use approval requiring re-approval
  for a new attempt; (d) revocation represented as cancellation or a new
  `revoked` state.
- **Engineering recommendation (not instructor-approved):** if the optional
  gate is adopted, require a server-evaluated short TTL (proposed starting
  value 15 minutes), single-use, bound to the same request/card/agent; reject
  expiry/replay; allow `admin` (and optionally original approver) to revoke
  before execution starts, representing revocation as audited
  `approved → cancelled` unless a new state is explicitly approved. No renewed
  request inherits an old approval.
- **Approval status:** **Conditional, not a default blocker.** TTL/revoker
  decisions apply only if the optional gate is adopted.

### P7. Task claiming, idempotency, transactional consistency, leases, and recovery

- **Question:** How are eligible `Ready` cards claimed, how are retries/
  duplicate requests/webhooks deduplicated, how are run writes kept
  transactional, and what concurrency/lease/recovery rules apply?
- **Instructor-established:** Runner picks up eligible Ready cards (R3);
  claiming must be concurrency-safe with exactly one claimant winning (R12);
  run-related database changes must preserve transactional consistency (R13);
  retries, duplicate requests, and webhooks must be handled idempotently
  (R14); clear failure handling and safe traceable recovery are required
  (R15). These are **required Runner design capabilities**, not deferrable
  options.
- **Remaining choice:** **engineering choice** for claim SQL/compare-and-set/
  unique constraints, lease/heartbeat/fencing mechanism, idempotency key
  scope/TTL, and recovery algorithm; **product/ops choice** for concurrency
  caps and whether stale-claim recovery requires re-approval vs automated
  safe retry.
- **Evidence:** ADR 0002 previously deferred full claim/lease mechanics and
  assumed explicit human requests; C1b has no worker, claiming, lease, or
  running state. `tests/test_concurrency_safety.py` demonstrates existing
  transactional concurrency tests against isolated SQLite; no run tables
  exist.
- **Alternatives:** (a) single sequential worker with no lease; (b)
  database-backed atomic claim/lease with owner, acquisition time,
  expiry/heartbeat, compare-and-set/fencing, and unique active-run constraint;
  (c) optimistic version column without lease expiry; (d) coding-agent
  self-claim from the board (not recommended: bypasses central eligibility/
  authorization).
- **Trade-offs:** A single worker is simplest but does not scale and still
  needs atomic claim/idempotency. Leases need clock handling, stale-worker
  fencing, and fail-closed recovery. Optimistic version checks prevent lost
  updates but alone do not stop duplicate running processes or duplicate
  webhooks.
- **Engineering recommendation (not instructor-approved):** central Runner
  worker claims are server-authorized and atomic; coding agents do not pick
  arbitrary cards. Starting proposed limits are one active/non-terminal run
  per card, one per agent, and one active execution globally (configurable,
  values not fixed by SRC-C1c1). Use a persisted claim with unique/transactional
  single-winner semantics, lease expiry and fencing; looped retries/replayed
  requests/webhooks must return the same run/result by idempotency key, never
  create a second active run; expired lease/failure recovery fails closed and
  requires explicit audited transition or human decision, never silent
  duplicate execution. C1c-1 implements none of this.
- **Approval status:** **Required capabilities established (R12–R14);
  concrete design/config requires engineering review and approval. Hard
  blocker before worker claiming.**

### P8. Agent credentials and per-run scoped token

- **Question:** What credentials may an agent use, how are they provisioned,
  what scope/TTL do they have, and how are they revoked?
- **Instructor-established:** every run has its own **scoped token** and
  isolated execution environment (R4–R5). Exact token format, TTL, storage,
  rotation, and provisioning workflow are not fixed by the provided summaries.
- **Remaining choice:** **security/engineering design** plus operator/product
  decision on real agent account provisioning; scope boundary is a product/
  security decision.
- **Evidence:** `app/auth.py` issues 8-hour opaque bearer tokens with
  server-side hashed sessions and role-only authorization; there are no
  scopes, per-run tokens, or task-scoped credentials. `spec.md` and
  `architecture.md` §18 require real agent credentials to remain unissued
  outside isolated tests. ADR 0002 forbids creating credentials now and
  requires per-run scoped, short-lived, least-privilege, redacted credentials.
- **Alternatives:** (a) reuse normal 8-hour agent login sessions (not suitable
  for per-run scoping); (b) per-run short-lived bearer/session token limited
  to the run/card/agent; (c) separate service account per agent/workspace;
  (d) no credentials in C1c-1 and no production agent accounts yet.
- **Engineering recommendation (not instructor-approved):** keep **no real
  agent credentials/accounts provisioned** now and keep any future metadata
  endpoints human-session-only until decided. For execution, use a
  separately approved per-run, short-lived, least-privilege credential bound
  to the run/card/agent, server-hashed where stored, revocable, never placed
  in logs/workspace/host environment, and never a human admin token. Do not
  inherit host environment secrets.
- **Approval status:** **Required capability (R5); provisioning/scope/TTL/
  storage/revocation require security approval. Blocker before execution.**

### P9. Workspace, Git worktrees, branch/commit/push/PR, CI/reviewer, and merge boundaries

- **Question:** What may a runner do with containers, worktrees, branches,
  commits, pushes, PRs, CI, reviewer agents, and merges, and who authorizes
  them? Which Git host is the source of truth?
- **Instructor-established:** headless coding agent on a dedicated branch and
  isolated environment (R4); per-run container (R5); Git worktrees isolate
  development (R6); successful work produces a commit, pushed branch, and PR
  (R7); CI and a separate reviewer agent check PR against acceptance criteria
  (R8); coding agent cannot validate own work (R9); human reviews diff and
  authorizes merge or returns work for correction (R10); no autonomous merge
  (R11). Instructor materials describe **Gitea** as the Git source of truth
  while this repository uses **GitHub** — an infrastructure alignment
  decision, not a completed migration.
- **Remaining choice:** **infrastructure/product decisions**: Gitea vs GitHub
  alignment; branch naming/protected branch targets/PR template; reviewer
  agent identity/permissions; structured acceptance-criteria source; review/
  correction workflow; which human role(s) authorize merge. **Engineering
  choice:** container runtime/image, worktree layout, scoped Git credential
  mechanics, CI integration details.
- **Evidence:** ADR 0002 previously prohibited push/PR in the initial phase
  and required separate approval; C1c-1 corrects this to required eventual
  scoped automation while keeping autonomous merge prohibited. C1a/C1b
  perform no Git/workspace operation (`app/agent_runner.py` AST guard excludes
  Git/subprocess/network modules). Cards have no dedicated structured
  acceptance-criteria field (`spec.md`); CI is `.github/workflows/tests.yml`.
- **Alternatives:** (a) no Git at all; (b) local-only work (contradicts R7
  eventual requirements); (c) scoped task branch/worktree + commit/push/PR
  with CI/reviewer and human merge (target); (d) allow merge/deploy
  (prohibited by R11).
- **Trade-offs:** Scoped branch push/PR enables required review workflow but
  needs short-lived Git credentials, protected-branch enforcement, remote/CI
  alignment, and strict human review. Workspace isolation must prevent path
  traversal/symlink escapes and access to `cards.db`, `.env`, and host
  credentials.
- **Engineering recommendation (not instructor-approved):** C1c-1 performs no
  Git/filesystem/container operations. Future Runner: fresh per-run container
  + isolated clone/worktree outside the application repo/data/secrets on a
  dedicated non-protected branch; scoped short-lived Git credential;
  automated branch creation, commit, push, and PR creation are allowed scoped
  delivery steps (R7); CI plus separate reviewer agent check acceptance
  criteria; coding agent cannot validate own work; human reviews diff and
  authorizes merge or returns for correction; autonomous merge, force-push,
  branch deletion, protected-branch writes, and deploy stay forbidden.
  Resolve Gitea vs GitHub alignment before remote integration; do not claim a
  migration happened.
- **Approval status:** **Requirements R4–R11 established, not open whether;
  Gitea/GitHub alignment, protected-branch/PR policy, reviewer identity/
  acceptance criteria, correction/rework path, and merge-role details require
  product/infrastructure approval before execution.**

### P10. Network access and allowed external services

- **Question:** May the runner access any network, and which external
  services/mirrors/model providers (if any) are allowed?
- **Instructor-established:** isolated execution environment (R4), per-run
  scoped token (R5), and bounded resource/credential practices (R15); the
  provided summaries do not specify network allow-lists.
- **Remaining choice:** **security/infrastructure decision**, with deny-all as
  a conservative engineering default; provider/mirror access requires explicit
  approval.
- **Evidence:** ADR 0002 records deny-all egress default with reviewed
  allow-list/offline mirror and blocks loopback/metadata/production database.
  C1a/C1b make no network calls; AST guard excludes `httpx`, `requests`,
  `socket`, `urllib`, and related modules from `app/agent_runner.py`.
- **Alternatives:** (a) deny all egress (offline dependencies pre-provisioned);
  (b) allow-list specific package/model endpoints through controlled proxy;
  (c) unrestricted egress (unsafe); (d) offline internal mirror.
- **Engineering recommendation (not instructor-approved):** keep **deny all
  network egress by default**, block loopback/link-local/cloud-metadata/
  internal database endpoints, and require explicit approval for each external
  service/domain/protocol/credential; use an offline dependency cache/mirror
  where execution needs packages. No network access/imports in C1c-1.
- **Approval status:** **Deny-all is an engineering/security recommendation;
  any allow-list/service exception requires explicit approval. Blocker before
  execution if network is required.**

### P11. Turn limit, budget cap, time, memory, disk, output, and API usage limits

- **Question:** What turn limit, budget cap, wall-clock/CPU/memory/disk/
  process/file/output limits, concurrency, and per-user/agent/API quotas
  apply, and how are they configured?
- **Instructor-established:** every run has its own turn limit and budget cap
  (R5); runs require bounded resource usage and clear failure handling (R15).
  **Exact numeric values are not automatically fixed by teaching examples**;
  "30 maximum turns" is illustrative, not a mandatory fixed value. Specific
  CLI commands and exact infrastructure settings are likewise illustrative.
- **Remaining choice:** **engineering/configuration choice** for configurable
  limits, validation, enforcement mechanism, and proposed defaults; **product/
  ops policy** for whether operators may tune values and what budget/quota
  caps are acceptable.
- **Evidence:** ADR 0002 requires timeout, process-tree kill, concurrency caps,
  bounded resources, quotas, fail-closed enforcement, but states numeric values
  require approval. Existing AI quotas (`spec.md` Assistant/PRD preview;
  `architecture.md` §8/§9) show the bounded-quota pattern; there is no Runner
  limit implementation in `app/agent_runner.py`.
- **Alternatives:** (a) no numeric limits yet (unsafe for execution);
  (b) strict conservative fixed limits; (c) validated configurable
  environment limits with conservative defaults; (d) per-request negotiated
  limits (not recommended without strong validation).
- **Engineering recommendation (not instructor-approved; all numbers are
  proposals, not instructor-fixed):** enforce per-run turn limit and budget
  cap plus wall-clock timeout (proposed 10 minutes) with whole-process-tree
  termination; proposed CPU 5 minutes, memory 1 GiB, workspace disk 1 GiB,
  captured stdout/stderr 256 KiB each (truncate/mark; never log unbounded raw
  output), child processes 32, open files 256; concurrency 1 global / 1 per
  card / 1 per agent; proposed execution quota 10 requests/hour and 50/day per
  agent/user. Configure via fail-closed validation similar to
  `AGENT_RUNNER_ENABLED`; fail closed on any limit, budget, turn, or cleanup
  failure. Do not hard-code the illustrative 30 turns as mandatory.
- **Approval status:** **Capabilities required (R5, R15); numeric values and
  configuration authority are proposals requiring review before execution.**

### P12. Logging, retention, redaction, and incident response

- **Question:** Which runner events are recorded, where, for how long, with
  what redaction, and what happens on suspected compromise/failure?
- **Instructor-established:** runs need **traceability**, **sanitized logs**,
  and **clear failure handling** (R15); run-related database changes must be
  transactional (R13); retries/webhooks idempotent (R14).
- **Remaining choice:** **sanitization allow-list and traceable event model
  are required/engineering safety baseline**; **retention duration, external
  shipping/SIEM, alerting, and formal incident-runbook ownership are product/
  operations decisions**.
- **Evidence:** `app/security_logging.py` provides bounded sanitized JSON
  events with safe metadata only; ADR 0002 requires sanitized events for
  denial/authorization/start/cancel/completion/failure/timeout/limit/cleanup/
  Git/network actions and forbids credentials, card content, or raw exception
  text. `architecture.md` §9 records no log shipping, retention policy,
  alerting, or correlation ID.
- **Alternatives:** (a) process-local `cards.security` logs only; (b) persist
  sanitized lifecycle/audit rows alongside run state plus structured events;
  (c) external SIEM (not needed for C1c); (d) raw command output (prohibited).
- **Engineering recommendation (not instructor-approved):** use an allow-list
  of safe metadata only: event name, outcome, actor ID, run/request/card/agent
  IDs, enum states, fixed reason codes, timestamps, counts/duration, truncated
  status indicators; never card text, prompts, instructions, commands, raw
  paths, environment values, tokens, secrets, or raw exception text. Emit one
  sanitized `cards.security` event per lifecycle transition/refusal/claim
  conflict/retry/replay/recovery. Persist immutable sanitized lifecycle/audit
  rows if P5 schema is approved. Proposed retention 90 days with explicit
  deletion/legal-hold rules; keep redaction tests at every layer. Define a
  manual fail-closed incident runbook (revoke per-run tokens/leases, cancel,
  isolate/delete workspace, preserve sanitized audit, rotate secrets, notify
  admin); do not claim automated alerting exists. C1c-1 implements none.
- **Approval status:** **Sanitization/traceability are required baseline
  capabilities; retention/shipping/alerting/incident policy require approval
  (minimum redaction/audit design is a blocker before persistence).**

### P13. Workflow stages, human validation, Runner pickup, and execution trigger

- **Question:** How do the six target stages map to the current five stages;
  what triggers Runner pickup/execution; which human approvals and validation
  apply; and how does return-for-correction work?
- **Instructor-established:** target workflow has six stages Spec → Ready →
  Building → Checks → Validation → Done (R1); humans write and approve specs
  before Ready (R2); Runner picks up eligible Ready cards (R3); CI and
  separate reviewer agent check PR against acceptance criteria (R8); coding
  agent cannot validate own work (R9); human reviews diff and authorizes merge
  or returns work for correction (R10); no autonomous merge (R11); live
  demonstration of full workflow (R16).
- **Correction to prior ADR 0003 assumption:** the previous wording required
  execution to be initiated only by an explicit human execution request and
  "never derived from card status" and treated a separate per-run approval as
  a hard blocker by default. With R2–R3, human-approved Ready status is the
  established eligibility point and the Runner picks up eligible Ready cards.
  A separate per-run approval must **not** be mandatory without a documented
  product decision. The C1b pure approval model remains available.
- **Remaining choice:** **unanswered product requirements**: six-stage naming/
  mapping and `Checks`/`Validation` semantics; return-for-correction/rework
  path versus N-7 decision 3 no-backward rule; independent-human spec
  approval; structured acceptance criteria source; reviewer identity; which
  human roles authorize merge. **Engineering choice**: pickup mechanism
  (worker polling/queue/explicit dispatch), schedule, and worker loop details.
- **Evidence:** `spec.md` status transitions and N-7 decisions confirm current
  five stages, human roles, no independent-human rule, and no rework path;
  `app/models.py:ALLOWED_TRANSITIONS` forbids backward moves. Batch D denies
  agents `spec → ready` and `review → done`. ADR 0002 C1c-1 documents the
  mismatch and corrects mandatory per-run approval. No state-machine change
  was made in C1c-1.
- **Alternatives:** (a) keep current five-stage/human workflow unchanged and
  implement Runner against it (would not meet R1 target); (b) adopt an
  explicit six-stage mapping and rework/correction path in a separately
  approved phase; (c) allow card status alone to bypass eligibility/claim
  (unsafe/uncontrolled); (d) require a mandatory separate per-run approval
  (not supported by R2–R3; rejected as default).
- **Engineering recommendation (not instructor-approved):** preserve current
  five-stage behavior now; record and approve an explicit six-stage mapping
  plus correction transition before changing the state machine/API/frontend.
  Runner may pick up eligible Ready cards through a central atomic claim; a
  separate per-run approval is optional only. Keep human spec approval and
  human diff/merge authorization; coding agent never validates own work.
- **Approval status:** **Workflow mapping/rework and reviewer/acceptance
  criteria decisions are hard blockers before claiming/execution changes;
  explicit human spec approval, Runner Ready pickup, separate reviewer, human
  merge review, and no autonomous merge are established requirements.**

## 3. Decision matrix

| ID | Decision | Established by instructor? | Remaining choice | Engineering recommendation (not approved) | Approval needed / relevance |
|---|---|---|---|---|---|
| P1 | Agent access / Runner eligibility | Ready after human spec approval is eligibility; assignment scope not stated | Product: `assignee_id == agent_id` rule / HTTP ACL | Scope Runner eligibility to assigned agent; keep HTTP unchanged | **Yes — before worker claiming**; HTTP ACL can defer |
| P2 | Requester self-approval | No mandatory per-run approval; coding agent cannot self-validate | Conditional product only if optional gate adopted | Do not mandate gate; if adopted forbid self-approval | Conditional only |
| P3 | Approver roles for optional gate | Human spec approval + human merge review exist; per-run gate not mandated | Conditional product only if gate adopted | Admin-only if gate adopted | Conditional only |
| P4 | Cancellation authority/partial work | Clear failure handling required (R15); authority not specified | Product: who/which states/partial work | Requester/admin; terminal; cleanup workspace; no auto-push | Yes — before cancellation/execution |
| P5 | Persistence/transaction/audit | Transactional run records + traceability + sanitized logs required (R13–R15) | Engineering schema/migration; ops retention | Persist transactional run/claim/idempotency records; approval records only if gate adopted; sanitized audit per transition | **Yes — schema review before persistence** |
| P6 | Optional approval expiry/revocation | No separate per-run gate required; per-run scoped token required (R5) | Conditional product only if gate adopted | If adopted: short server TTL/single-use; revoke via audited cancel | Conditional only |
| P7 | Claiming/idempotency/transaction/recovery | **Required** atomic claim single winner, idempotency, transactional consistency, safe recovery (R12–R14) | Engineering mechanism; ops concurrency caps/retry policy | Unique/transactional claim + lease/fencing; idempotency keys; fail-closed audited recovery; caps 1/1/1 proposal | **Required capabilities; design approval before worker claiming** |
| P8 | Credentials/scoped token | **Required** per-run scoped token (R5) | Security/engineering provisioning, TTL, storage, revocation | Per-run short-lived least-privilege server-hashed revocable token; no current credentials | **Yes — before execution** |
| P9 | Worktree/Git/PR/CI/reviewer/merge | **Required** worktree, dedicated branch, commit/push/PR, CI+reviewer, no autonomous merge (R4, R6–R11); Gitea vs GitHub alignment pending | Infrastructure/product: Gitea/GitHub, branches/PR, reviewer identity, acceptance criteria, merge role/rework | Per-run container+worktree, scoped branch/commit/push/PR, CI+reviewer, human merge/correction; no merge/force-push/deploy; resolve source-of-truth alignment | **Yes — alignment/policy before execution** |
| P10 | Network/allowed services | Isolated environment required (R4); allow-list not specified | Security/infra decision | Deny-all egress default, block metadata/internal endpoints; explicit allow-list/offline mirror only | **Yes for exceptions; before execution** |
| P11 | Turn limit/budget/resource limits | **Capabilities required**: per-run turn limit, budget cap, bounded usage (R5, R15); examples like 30 turns illustrative | Engineering/config defaults; product/ops acceptance | Configurable fail-closed limits; proposed numeric values only (not instructor-fixed) | **Defaults/config policy before execution** |
| P12 | Logging/retention/redaction/incident | **Required** traceability + sanitized logs + clear failure handling (R15) | Engineering redaction allow-list; product/ops retention/shipping/incident | Safe metadata allow-list; one sanitized event per transition/refusal; 90-day retention proposal; manual runbook | **Minimum redaction/audit design before persistence; rest before execution** |
| P13 | Workflow stages/human validation/trigger | **Six stages, human spec approval, Ready pickup, reviewer, human merge/correction, no merge, demo** (R1–R3, R8–R11, R16) | Product: six-stage mapping/rework/acceptance criteria/independent human; engineering pickup mechanism | Keep five-stage now; approve mapping/rework first; central atomic Ready pickup; optional per-run approval only | **Yes — stage/rework mapping before claiming/execution** |

## 4. Hard blockers and minimum decisions

### 4.1 Established requirements (not open)

R1–R16 as summarized in ADR 0004 section 3.1, including R12–R15 required
design capabilities. These must not be downgraded to optional/deferrable
engineering ideas.

### 4.2 Minimum decisions before persistence implementation

- **D1 — workflow mapping:** six-stage mapping (`Checks`/`Validation`) and
  return-for-correction/rework semantics versus existing five-stage/no-backward
  rule. Product requirement.
- **D2 — run/claim/idempotency schema:** minimal tables/statuses/constraints,
  relation to card/agent/actor, additive migration review (D1 may narrow the
  phase if card status is untouched). Engineering + schema approval.
- **D3 — Runner eligibility/assignment:** which Ready cards are eligible and
  whether `assignee_id == agent_id` is required. Product requirement.
- **D4 — retention/redaction minimum:** safe metadata allow-list and minimal
  persisted lifecycle/audit rows/retention. Ops/security.

### 4.3 Minimum decisions before worker claiming

- **D5 — claim/lease/recovery design:** atomic single-winner claim mechanism,
  lease/fencing/heartbeat, stale-claim/failure recovery, retry behavior.
  Engineering.
- **D6 — idempotency contract:** key scope/TTL, duplicate request/webhook
  behavior and deterministic responses. Engineering.
- **D7 — concurrency caps/config:** per-card/per-agent/global caps and
  fail-closed configuration policy. Product/ops + engineering.

### 4.4 Minimum decisions before execution

- **D8 — reviewer agent and acceptance criteria:** reviewer identity/
  permissions separated from coding agent, non-self-validation enforcement,
  structured acceptance-criteria source. Product requirement.
- **D9 — Git source-of-truth and delivery policy:** Gitea vs GitHub alignment;
  branch naming/protected branches/PR template/CI integration. Infrastructure/
  product.
- **D10 — credential provisioning:** per-run scoped token/agent credential
  issuance, storage, TTL, revocation, operator workflow. Security/engineering.
- **D11 — human decision authority:** human merge authorization role(s),
  cancellation authority/partial work, and correction-return authority.
  Product requirement.
- **D12 — operational limits/policy:** numeric limit/budget defaults and
  configuration authority, network/model allow-list/offline mirror, retention/
  alerting/incident policy. Product/ops + engineering.

A separate per-run approval gate is deliberately **not** on the minimum list:
R2–R3 make human-approved `Ready` the eligibility point and do not mandate an
extra admin-only approval. The C1b contract remains available if a documented
product decision later adopts one.

### 4.5 Can remain deferred until a later execution phase

- Broad agent HTTP ownership/ACL changes (P1 HTTP half) — existing shared-board
  policy stays until decided.
- Optional per-run approval model adoption (P2/P3/P6) — not mandatory;
  C1b pure contract remains.
- External log shipping/SIEM/automated alerting and full incident automation
  (P12 full) — minimum sanitization/traceability is required earlier.
- Full container/runtime/image/CLI/model specifics (R4, R5 examples) — exact
  infrastructure configuration is illustrative until approved.

## 5. Proposed next small test-first implementation phase

C1c-1 approves **no code** and changes neither `app/agent_runner.py` nor the
card state machine. Recommended next phase after the minimum decisions above
are recorded:

**C1d-1 — persisted run records and atomic single-winner claim contract, with
execution still disabled.**

Scope and acceptance criteria:

1. Start only after D1–D7 (or an explicitly narrowed D1 scope that forbids
   card-status changes) are recorded; no unresolved decision is treated as
   accepted by silence.
2. Write failing-first tests against the pre-change tree for additive
   run/claim/idempotency persistence using isolated temporary SQLite; never
   touch real `cards.db`, `.env`, PostgreSQL, or network.
3. Concurrent claim test: N concurrent claims for one eligible `Ready` card
   produce exactly one winner; all others get a deterministic conflict or
   idempotent result; at most one active run per card; failed claim rolls back
   all rows (transactional consistency).
4. Idempotency test: duplicate requests/retries/webhook replays with the same
   idempotency key return the same run/result without creating a second run or
   duplicate side effect; key collisions across actors/cards are rejected.
5. Safe recovery test: stale lease/claim cannot be silently double-claimed or
   re-executed; recovery requires an explicit audited transition with fencing,
   and failure paths fail closed.
6. Schema/migration test: additive reviewed migration, existing rows preserved,
   SQLite bootstrap/Alembic parity, existing revisions unmodified, PostgreSQL
   offline SQL only if approved; existing tests remain green.
7. Execution stays impossible: `AGENT_RUNNER_ENABLED` default-disabled,
   `AgentRunner.request_execution` still refuses unconditionally even with an
   approved C1b record; no subprocess/process/thread, container, worktree, Git,
   network, credential provisioning, background worker, or automatic card
   status change is added.
8. Audit tests: claim/conflict/idempotent replay/recovery/denial events use
   allow-listed safe metadata on `cards.security` and never include card
   content, prompts, commands, paths, tokens, secrets, or raw exception text.
9. Six-stage workflow changes, container/worktree execution, branch/commit/
   push/PR automation, CI/reviewer agent integration, and real credentials
   remain separate later approved phases.

## 6. Approval record template (to be completed by the instructor/human reviewer)

- Reviewer:
- Date:
- Source verification of instructor HTML materials completed? (yes/no + reference):
- Decision for D1–D12 / P1–P13 (accept / amend / reject, per item):
- Explicit confirmation: separate per-run approval required? (default: no)
- Accepted workflow mapping/rework path:
- Accepted Gitea/GitHub alignment:
- Accepted limits, roles, retention, network, credential policy (where applicable):
- Approved C1d scope and migration review reference:
- Explicit statement of what remains deferred:

**Current approval state: pending — C1c-1 records alignment and
recommendations only; no instructor approval is claimed and no Runner
behavior is enabled.**
