# ADR 0002: Agent Runner contract and disabled-by-default safety boundary

- **Status:** Contract accepted for C1a and C1b; C1c-1 documentation
  reconciles the contract/policy with the provided instructor requirements;
  execution **not implemented and disabled**
- **Date:** 2026-12-22
- **Branch:** `feature/agent-runner` (C1c-1 expected HEAD `56b149b`)
- **Scope:** Cards API (`cards-api`) — Agent Runner C1a/C1b contract plus
  C1c-1 documentation alignment only
- **Related:** `docs/adr/0001-router-service-repository.md`,
  `docs/adr/0003-agent-runner-policy-decision-review.md`,
  `docs/adr/0004-agent-runner-requirements-traceability.md`, `spec.md`,
  `architecture.md` §18–§21, `tests/test_agent_runner_safety.py`,
  `tests/test_agent_runner_lifecycle.py`

## Context

The 9 December 2026 instructor review identified **Agent Runner** and
**Runner Guardrails** as missing deliverables. The C0 repository audit
confirmed that the project already has:

- an `agent` account role in `users.role`, the Alembic head
  `0003_assignee_identity` (with `0002_agent_role`), and the data-migration
  validator (`app/data_migration/spec.py:USER_ROLES`);
- agent authentication through the normal bearer-token session flow
  (`app/auth.py`) with no admin rights;
- two server-enforced Batch D transition denials inside the single locked
  card-update transaction (`app/models.py:AGENT_FORBIDDEN_TRANSITIONS`,
  `app/cards/service.py:_validated_update`): an `agent` token cannot perform
  `spec → ready` (approval) or `review → done` (completion);
- identity-linked `cards.assignee_id`, the `GET /cards?assignee=<id>` filter
  and `GET /auth/me` (Batches B/C), plus role-aware Vue and legacy frontend
  behavior (E1–E4);
- structured, bounded `cards.security` audit events
  (`app/security_logging.py`).

What does **not** exist is any Agent Runner, sandbox, worktree lifecycle,
execution approval mechanism, or agent credential provisioning. Real agent
accounts and credentials remain unissued outside isolated tests.

C1a therefore establishes **only** a focused contract, security decisions,
and a minimal disabled-by-default configuration/refusal boundary with tests.
It deliberately implements no execution path.

### C1c-1 requirement reconciliation (documentation only)

C1c-1 reconciles ADR 0002 and ADR 0003 with the instructor's Zero Magic
Internship Plan and teaching materials. The original instructor HTML files are
not present in the tracked repository, so requirements R1–R16 are cited as the
**prompt-provided source summaries** (C1c-1, 2026-12-22) and source
verification is **pending**. The full matrix is in
`docs/adr/0004-agent-runner-requirements-traceability.md`.

Key corrections recorded here (none implemented or enabled):

- **Target workflow is six stages** — Spec → Ready → Building → Checks →
  Validation → Done — while the current repository has five stages
  (`spec → ready → in_progress → review → done`). The mismatch, including the
  "returns work for correction" requirement versus the current no-backward /
  no-rework rule (N-7 decision 3), is documented but **the state machine is not
  modified**.
- **Human spec approval before `Ready` is the established eligibility gate.**
  The previous assumption that every Runner execution requires an additional
  explicit human/admin-only approval is corrected. A separate per-run approval
  is **not mandatory** unless a later documented product decision adopts one;
  the C1b pure approval model is preserved as an available contract, not a
  mandatory production gate.
- **Scoped automated branch creation, commits, pushes, and PR creation are
  eventual Runner requirements**, not prohibited. Autonomous merge remains
  prohibited; CI plus a separate reviewer agent validate against acceptance
  criteria; the coding agent cannot validate its own work; a human reviews the
  diff and authorizes merge or returns the work.
- **Atomic card claiming, idempotency, transactional run records, and safe
  recovery are required Runner design capabilities**, not deferrable details.
- **Gitea versus GitHub:** the instructor materials describe Gitea as the Git
  source of truth while this repository uses GitHub. This is recorded as an
  infrastructure alignment decision, not a completed migration.
- Every run must have its own container, scoped token, turn limit, budget cap,
  isolated worktree, traceable sanitized logs, clear failure handling, and
  bounded resource usage. Numerical values (for example, the illustrative
  "30 maximum turns") are not automatically fixed instructor values.

C1c-1 is documentation-only: `AGENT_RUNNER_ENABLED` stays disabled by default,
`AgentRunner.request_execution` still refuses every call, and no Runner
functionality is implemented or enabled.

## Decision

C1a adds one new module, `app/agent_runner.py`, that contains only:

- `AGENT_RUNNER_ENABLED` configuration parsing, defaulting to **disabled**;
- configuration and refusal error types that fail closed;
- an inert `AgentRunner` boundary whose `request_execution` always refuses in
  C1a (disabled or unavailable) before any side effect;
- one sanitized `agent_runner.execution.denied` audit event on refusal.

No route, worker, background task, shell, subprocess, worktree, Git command,
network client, database write, or credential provisioning is added. Existing
card workflow, authentication, authorization, audit events, API responses,
migrations, and both frontends are unchanged.

### Configuration contract

| Input (`AGENT_RUNNER_ENABLED`) | Result |
|---|---|
| unset or blank/whitespace | disabled (`AgentRunnerConfig(enabled=False)`) |
| `0`, `false`, `no`, `off` (case-insensitive, trimmed) | disabled |
| `1`, `true`, `yes`, `on` (case-insensitive, trimmed) | parsed as opted in, **but still cannot execute in C1a** because no executor exists |
| anything else | raises `AgentRunnerConfigurationError`; fails closed, never enables, and does not echo the raw value |

The configuration is loaded lazily only when the boundary is constructed or
queried; it is not read at API startup and does not spawn, schedule, or
register anything. A truthy flag records only an explicit future opt-in
intent; it is not sufficient to run code in this phase.

## C1b: implemented request lifecycle and approval safety contract

**Status: implemented as pure, side-effect-free objects/functions in
`app/agent_runner.py`; still no execution, storage, endpoint, or worker.**

C1b adds only an immutable in-memory request state model and approval
validation helpers. There is no database table/model, FastAPI route, process,
background task, worktree, Git operation, network call, or credential
provisioning.

**C1c-1 interpretation:** the C1b request/approval model is preserved as a
pure, available contract. Per the instructor requirement summaries, human
approval of a spec before `Ready` is the Runner eligibility gate; a separate
per-run approval record must **not** be made mandatory for every execution
without a documented product decision. If a future product decision adopts an
optional approval gate, the C1b binding, expiry, non-agent, and replay checks
apply and the open P2/P3/P6 decisions in ADR 0003 must be resolved.

### Implemented state model

States are exactly:

`requested`, `awaiting_approval`, `approved`, `rejected`, `cancelled`,
`expired`.

There are deliberately **no** `running`, `succeeded`, or `failed` states in
C1b. Those are future execution-phase concepts only; they must not be added
until a separately approved phase resolves the open decisions below and
implements execution and sandboxing. Future execution states would have to be
entered only from an approved request after an explicit execution boundary,
and this phase does not define or authorize that transition.

Terminal states are `rejected`, `cancelled`, and `expired`. Permitted ordinary
transitions are exactly:

| From | Permitted targets |
|---|---|
| `requested` | `awaiting_approval`, `cancelled`, `expired` |
| `awaiting_approval` | `approved`, `rejected`, `cancelled`, `expired` |
| `approved` | `cancelled`, `expired` |
| `rejected` | none (terminal) |
| `cancelled` | none (terminal) |
| `expired` | none (terminal) |

All other transitions are rejected, including skipping
`requested → approved`, same-state no-ops, reopening terminal requests, and
backward moves. Transition validation also rejects a stale request whose
`expires_at` has been reached by an ordinary transition; recording expiry
requires the explicit expire operation and is only allowed once the request or
attached approval expiry condition is actually met. Timestamps are
deterministic non-negative integer values (for example epoch seconds), so the
model never reads a clock or performs I/O.

Implemented pure API in `app/agent_runner.py`:

- `ApprovalRecord` — explicit decision (`approved` or `rejected`) for one
  `request_id`, with human approver ID/role and required expiry timestamp.
- `ExecutionRequestRecord` — immutable record with positive-integer
  `request_id`, `card_id`, `agent_id`, `requested_by`, a lifecycle state,
  optional request expiry, and optional approval record.
- `create_execution_request(...)` — creates a `requested` record with no
  approval; it cannot be marked approved by a flag.
- `validate_execution_request(request)` — validates shape/invariants and
  returns the record unchanged.
- `transition_execution_request(request, target_state, *, actor_id,
  actor_role, now, approval=None)` — validates actor identity shape, lifecycle
  legality, expiry, and (for decision transitions) the explicit approval.
- `expire_execution_request(request, *, now)` — moves a non-terminal request
  to `expired` only when its expiry condition is met.
- `is_execution_approved(request, *, now)` — fail-closed predicate that is
  `True` only for an `approved` record carrying a valid, matching, unexpired,
  human approval bound to the same request. **This predicate never enables
  execution**; the C1a refusal boundary still refuses every request.

### Implemented approval and validation rules

- **Approval is explicit, not inferred.** Approved/rejected states require an
  `ApprovalRecord`; there is no boolean request flag, and attaching an
  approval to `requested`/`awaiting_approval` is rejected.
- **Request binding and replay protection.** The approval's `request_id` must
  equal the request's `request_id`; an approval for one request cannot approve
  or be attached to another. Replaying an approval against an already
  approved or terminal record is rejected as an invalid transition.
- **Human approver only.** `ApprovalRecord` accepts only human roles `admin`
  or `member`; the `agent` role (and unknown roles) are rejected. The
  transition actor ID/role must match the recorded approver, and an agent
  target identity cannot approve its own request even if a human role string
  is forged. There is no role-granting or admin-elevation operation in the
  model.
- **Missing, invalid, mismatched, rejected, expired, or cancelled approval
  never authorizes.** Missing records, wrong decision, actor/approver
  mismatch, wrong role, expiry at or before `now`, or a terminal/cancelled
  state all fail closed. `is_execution_approved` also returns `False` for
  malformed input instead of guessing.
- **Malformed IDs fail closed.** Request, card, agent, requester, approver,
  and actor IDs must be positive exact integers (`bool` is rejected); known
  actor roles and non-negative integer timestamps are required. Missing or
  malformed values raise `ExecutionRequestValidationError` subclasses (or
  return `False` from the fail-closed predicate).
- **Cancellation and expiry.** Non-terminal requests can transition to
  `cancelled` with a structurally valid actor ID/role; `rejected`/`cancelled`/
  `expired` are terminal and cannot be reopened. Expiry requires a met
  request/approval expiry condition and is rejected on terminal records. The
  model does **not** decide who is authorized to cancel: cancellation
  authority remains an open instructor decision, and this pure transition
  grants no production authorization.
- **Independent human approval remains open.** The model enforces that the
  approver is a human role and is not the target agent, but does not invent a
  rule requiring a different human from the requester/builder. Existing agent
  card-workflow restrictions and production authorization are unchanged.
- **Approval alone does not enable execution.** Even a valid
  `approved`/`is_execution_approved(...) == True` record passed to
  `AgentRunner.request_execution` still raises `AgentRunnerDisabledError` when
  disabled or `AgentRunnerUnavailableError` when `AGENT_RUNNER_ENABLED=true`,
  with the same sanitized `agent_runner.execution.denied` audit event and no
  process, database, credential, Git, or network side effect.

## Runner responsibilities and non-responsibilities

### Responsibilities of a future, separately approved runner

Reconciled in C1c-1 with the instructor requirement summaries (R1–R16):

1. Operate on **eligible Ready cards** whose specifications were written and
   approved by humans (R2–R3), subject to any approved assignment/eligibility
   policy; claim a card **atomically so exactly one claimant wins** (R12) and
   handle retries/duplicate requests/webhooks **idempotently** (R14).
2. Prepare a fresh, isolated per-run **container and Git worktree** on a
   dedicated branch (R4–R6), enforcing the sandbox, resource, filesystem, Git,
   network, and credential restrictions below.
3. Execute headlessly with a per-run **scoped token, turn limit, and budget
   cap** (R5) within bounded resource usage, preserving **transactional
   consistency** for run-related database changes (R13), sanitized traceable
   logs, clear failure handling, and safe recovery (R14–R15).
4. On successful work, produce a **commit, pushed branch, and pull request**
   using scoped automation (R7); require **CI and a separate reviewer agent**
   to check the PR against acceptance criteria (R8); ensure the coding agent
   cannot validate its own work (R9); and require **human review of the diff**
   to authorize merge or return the work for correction (R10).
5. Never merge autonomously (R11); support cancellation and deterministic
   cleanup of any process tree, temporary workspace, worktree, and task-scoped
   credentials.

None of these responsibilities are implemented in C1a, C1b, or C1c-1.
A separate per-run approval gate is **not** listed as mandatory: the C1b
approval model remains an available pure contract unless a documented product
decision adopts it.

### Non-responsibilities

The runner must **not**:

- decide card workflow legality or roles, approve a spec (`spec → ready`),
  complete a card (`review → done`), validate its own work, authorize/perform
  a merge, or bypass `PATCH /cards/{card_id}`;
- act as the source of truth for cards, comments, sessions, quotas, or audit
  policy;
- create user accounts, agent accounts, passwords, sessions, or unexpected
  credentials outside the approved scoped per-run mechanism;
- in C1a/C1b/C1c-1 (and any future phase without approved pickup): poll, run
  background workers, spawn processes, or start on application startup;
  a future approved Runner must pick up only eligible cards through the
  approved atomic claim path, never silently take ineligible/stale cards;
- write `cards.db`, `.env`, production configuration, or secrets;
- merge, force-push, delete branches, write protected branches, deploy, or cut
  over production infrastructure; autonomous merge is **always prohibited**.
  Scoped automated branch creation, commit, push, and PR creation are eventual
  Runner requirements (R7), not current capabilities and not autonomous merge.

## Agent identity and permissions

The existing `agent` role remains the only agent identity foundation:

- Agents authenticate through the same `POST /auth/login` route and opaque
  bearer-token sessions as humans; tokens are still server-side hashed and
  expire after 8 hours.
- Agents have **no admin rights** (`require_admin` rejects them with `403`).
- Agents are denied `spec → ready` and `review → done` with `403`, no write,
  one `authz.denied` event, and no `card.updated` event, including mixed
  `PATCH` payloads and the Board Assistant confirmation path.
- Agents remain allowed to perform `ready → in_progress` and
  `in_progress → review`; other card, comment, assistant, and PRD surfaces
  remain member-level until a later approved policy changes them.
- No new agent accounts or credentials are provisioned by C1a. C1a creates no
  tokens, password hashes, sessions, or `agent` user rows; isolated tests use
  the existing test fixture only.

### Unresolved identity/ownership decision (do not invent)

Whether an agent may act only on cards assigned to that agent
(`cards.assignee_id`), or may act on any card, is an **open instructor
product decision**. C1a does not add ownership, assignment-scoping, or
per-card ACL rules. The shared-board policy (N-7 decisions 1–2) remains
unchanged.

## Human approval boundaries

Current approved baseline:

- Humans (`admin` or `member`) write cards and approve a spec (`spec → ready`)
  and complete a card (`review → done`) through the normal card API.
- An `agent` token cannot perform those two moves.
- The Board Assistant is read-only; proposals require explicit human
  confirmation through normal endpoints (N-7 decision 6).
- The runner must never mutate card state directly; any future card update
  must go through the same authorized card service/API path.

Required for any future execution phase, reconciled in C1c-1 with the
instructor requirement summaries (proposed/not implemented):

- A human-written and human-approved specification makes a card `Ready`; the
  Runner picks up **eligible `Ready` cards** (R2–R3). Pickup mechanism
  (worker poll/queue/explicit dispatch) is an engineering/product decision,
  not a mandate for a separate per-run admin-only approval.
- **No mandatory additional per-run approval:** the C1b request/approval model
  is preserved as an available pure contract. Do not require a separate
  per-run approval record for every execution unless a documented product
  decision says so (correcting the earlier ADR 0002 assumption).
- Every run has its own container, scoped token, turn limit, budget cap, and
  isolated worktree on a dedicated branch (R4–R6).
- Successful work produces a commit, pushed branch, and pull request; CI and
  a separate reviewer agent check it against acceptance criteria (R7–R8).
- The coding agent may not validate its own work; a human reviews the diff and
  authorizes merge or returns the work for correction; **no autonomous merge**
  (R9–R11).
- Run claiming is atomic with exactly one winner; retries/duplicate
  requests/webhooks are idempotent; run-related database changes are
  transactional; recovery is safe (R12–R14).

### Workflow mismatch (documented, not changed)

The target workflow has six stages (Spec → Ready → Building → Checks →
Validation → Done), while the current state machine has five stages (`spec →
ready → in_progress → review → done`) and forbids backward moves/rework.
"Returns the work for correction" (R10) therefore conflicts with N-7 decision
3. C1c-1 documents this mismatch and does **not** modify the state machine;
the six-stage mapping and rework path require an explicit product decision
(see ADR 0004).

### Unresolved approval decision (do not invent)

The project has not approved:

- whether a human other than the card's implementer/requester must perform
  independent spec approval or independent validation for `review → done`
  (no independent-approval rule is added here; Batch D explicitly leaves
  human approval rules unchanged);
- the six-stage mapping, `Checks`/`Validation` semantics, and the
  return-for-correction/rework transition;
- whether an **optional** separate per-execution approval gate is ever adopted
  in addition to human-approved `Ready` eligibility, and if so who may
  approve/revoke it, requester independence, and TTL/revocation (it is **not**
  required by default);
- who may cancel an in-flight execution (requester, card assignee, any
  member, or admin only) and how partial work is handled;
- reviewer-agent identity/permissions and which human role(s) authorize merge.

C1a/C1b/C1c-1 do not choose these policies and contain no endpoint or UI
claiming they exist.

## Future execution lifecycle proposal (not implemented)

**Status: proposal only — C1b implements the pure request/approval/terminal
model above as an available contract, but no execution, preparation, running,
claiming, worker, or cleanup behavior. A separate per-run approval gate is not
mandatory by default (C1c-1 correction); human-approved `Ready` is the
established eligibility point.**
The future execution states (`preparing`, `running`, `succeeded`, `failed`,
`timed_out`, and cleanup) require separate approval before implementation and
must remain unreachable from the C1b refusal boundary.

1. **Optional request/approval model (implemented pure contract)** —
   `requested → awaiting approval → approved/rejected/cancelled/expired` as in
   C1b. Creating or approving a record starts no process. A future Runner is
   not required to place a separate per-run approval gate before claiming an
   eligible `Ready` card; if a documented product decision adopts one, this
   model is available and the open P2/P3/P6 policies must be resolved.
2. **Eligible Ready pickup and atomic claim (future only)** — Runner picks up
   an eligible `Ready` card whose spec a human approved (R2–R3), subject to
   approved assignment/eligibility policy, and claims it through an atomic
   single-winner transaction (R12). Duplicate requests/retries are
   idempotent (R14) and run-related writes are transactional (R13). Failure
   cleans up/fails closed with no partial claim.
3. **Preparing (future only)** — create an isolated per-run container and
   fresh Git worktree/clone on a dedicated branch outside the application
   repository and data files, with task-scoped credentials (R4–R6). Failure
   cleans up and fails closed.
4. **Running (future only)** — execute headlessly only the claimed task under
   the per-run scoped token, turn limit, budget cap, and resource limits
   below (R5, R15). Only one active execution per card (and approved global
   cap); never run duplicate concurrent work for the same card.
5. **Delivery and validation (future only)** — successful work produces a
   commit, pushed branch, and pull request (R7); CI and a separate reviewer
   agent check it against acceptance criteria (R8); the coding agent cannot
   validate its own work (R9). A human reviews the diff and authorizes merge
   or returns the work for correction (R10). Autonomous merge is prohibited
   (R11); the Runner never auto-moves the card to `done`.
6. **Execution terminal (future only)** — `succeeded`, `failed`, `cancelled`,
   `timed_out`, or recovery-required; record a sanitized traceable result and
   audit event, with clear failure handling (R15). Safe recovery from stale
   claims/leases requires an explicit audited transition, never silent
   duplicate execution.
7. **Cleanup (future only)** — stop the process tree, revoke task-scoped
   permissions and per-run credentials, and remove the ephemeral workspace/
   worktree. Cleanup failures fail closed and are audited.

**Cancellation:** C1b implements only the pure `{requested, awaiting_approval,
approved} → cancelled` state transition with structurally validated actor
IDs. A future execution phase would add stopping a running process tree,
preventing further workspace/Git/network actions, and cleanup. Cancellation
authority (requester, card assignee, any member, or admin only) and what
happens to partial work remain open product decisions; C1b invents no
production cancellation policy. C1b has no in-flight execution to cancel.

## Workspace, Git, filesystem, network, and credential restrictions

These are mandatory guardrails for any future runner implementation; **C1a
performs none of these operations**.

### Workspace and filesystem

- Each run gets its own isolated **container** and an ephemeral workspace
  (including a per-run Git worktree/clone) **outside** the application
  repository and outside the database/secret locations (R4–R6).
- Never mount, copy, read, or write `cards.db`, `.env`, `.env.*`, API keys,
  bootstrap credentials, production database URLs, or host credential files.
- Restrict reads/writes to the task workspace (and a read-only checkout where
  later approved); reject path traversal and symlink escapes.
- Enforce bounded disk usage and clean up the container/workspace after
  terminal state.

### Git

- C1a/C1b/C1c-1 perform **no** Git operation: no worktree creation, branch
  creation, checkout, commit, push, pull, merge, rebase, tag, PR creation, or
  remote access.
- **Eventual Runner requirements (R4, R6, R7, R8, R11):** a coding agent works
  headlessly on a **dedicated branch** in an isolated **Git worktree**; on
  successful work the Runner produces a **commit, pushed branch, and pull
  request** using scoped automation. CI and a separate reviewer agent check
  the PR against acceptance criteria; the coding agent cannot validate its
  own work; a human reviews the diff and authorizes merge or returns the work
  for correction.
- **Prohibited:** autonomous merge, force-push, branch deletion, protected
  branch writes, production ref updates, and deploy/cutover remain forbidden.
  Scoped branch creation, commit, push, and PR creation are **not**
  autonomous merge and are required eventual capabilities; exact branch
  naming, protected-branch rules, PR template, and remote policy require an
  approved design.
- **Git source of truth alignment:** the instructor materials describe
  **Gitea** as the Git source of truth while this repository currently uses
  **GitHub**. This is an infrastructure alignment decision to be recorded
  before remote/CI integration; no migration, credential change, or network
  access has been performed (R7–R8; ADR 0004).
- No persistent Git credentials are injected; any future short-lived Git
  authorization must be per-run scoped, minimal, auditable, and approved. The
  current phase performs no Git operation and changes no remote.

### Network

- C1a makes no external or internal network calls.
- A future runner defaults to **deny all network egress**; any required
  dependency/model/package access must use an explicitly reviewed allow-list
  or an offline mirror, with proxy/DNS rules documented. Loopback/metadata
  endpoints and the production database must remain blocked.
- Prompt/board content is untrusted; network access must never be driven
  directly by card text without policy enforcement.

### Credentials and secrets

- C1a/C1b/C1c-1 create **no** agent credentials, API keys, passwords,
  sessions, tokens, or service accounts.
- **Per-run scoped token required (R5):** every future run must have its own
  scoped token (and task-scoped repository/model credentials as needed). The
  exact issuance, storage, TTL, rotation, revocation, and operator
  provisioning workflow is an open design/security decision, not fixed by the
  instructor's illustrative examples.
- No production credentials, personal credentials, or application secrets are
  placed in the runner environment; do not inherit the host environment
  wholesale.
- Any future model/provider or repository credential must be per-run scoped,
  short-lived, least-privilege, server-hashed where stored, revocable,
  redacted from logs/output, and approved before implementation. Production
  credentials are explicitly unresolved and forbidden by default.
- Agent account passwords/tokens remain operator-provisioned only in isolated
  tests until a later review approves real provisioning; no credentials are
  issued by the Runner contract phases.

## Audit and resource-limit requirements

### Audit

All runner refusals and (future) lifecycle transitions must use
`app.security_logging.log_security_event` on the existing `cards.security`
logger, with safe metadata only:

- C1a already emits one `agent_runner.execution.denied` event per refused
  request with fixed `reason` (`runner_disabled` or `runner_unavailable`),
  outcome `failure`, and optional integer `card_id`/`agent_id` only. Card
  content, instructions, paths, prompts, environment values, tokens, and
  secrets never enter the payload.
- A future runner must add sanitized audit events for request denial,
  eligibility/claim start and conflict, idempotent replay, authorization,
  start, cancellation, retry/recovery, completion/failure, timeout, resource
  limit/budget/turn limit enforcement, cleanup failure, and any Git/PR/network
  action; events must never include credentials, command output secrets, card
  content, or raw exception text. Runs need traceability and clear failure
  handling (R14–R15).
- Audit events are currently process-local logs with no shipping/alerting
  (architecture.md §9/§13); a future runner must not assume alerting exists.
  Sanitized logging is required; retention/shipping/alerting values remain
  open policy.

### Resource limits (capabilities required; numeric values are proposals)

Per-run container, scoped token, turn limit, budget cap, bounded resource
usage, and clear failure handling are required capabilities (R5, R15). Exact
numeric values and container/infrastructure settings are engineering/operator
choices unless explicitly approved; examples such as **30 maximum turns** are
illustrative, not automatically mandatory fixed values.

- Per-run **turn limit** and **budget cap** enforced fail-closed; values
  configurable and validated like `AGENT_RUNNER_ENABLED` (proposed, not
  implemented).
- Wall-clock execution timeout with forced termination of the entire process
  tree.
- Global and per-card concurrency cap; proposed initial cap is one at a time,
  pending approval.
- Bounded CPU time, memory, child-process count, open files, workspace disk,
  and captured stdout/stderr size.
- Per-agent and per-user execution quotas/rate limits (proposed, not
  implemented), recorded safely and bounded like existing AI quotas.
- Fail closed on limit enforcement, cancellation, cleanup failure, or
  recovery failure; never continue in an unbounded or partially sandboxed
  state.

## Consequences and safety guarantees of C1a/C1b/C1c-1

- Existing backend, Vue frontend, legacy frontend, API contracts,
  authorization, workflow rules (including the existing five-stage state
  machine), audit events, and schema/migrations are unchanged by C1a/C1b and
  **not modified by C1c-1** (documentation only).
- Runner execution is disabled by default and refused in every C1a/C1b/C1c-1
  state; even a truthy `AGENT_RUNNER_ENABLED` cannot execute because no
  executor is implemented.
- Invalid configuration raises `AgentRunnerConfigurationError` rather than
  enabling or falling back to execution.
- Importing, constructing, or calling the refusal boundary starts no process
  or thread, creates no agent credentials or database rows, performs no Git
  or network operation, and logs one sanitized refusal event.
- Any future phase adding execution, persistence, claiming, or worker
  behavior must first resolve the minimum open decisions in ADR 0003/0004
  and keep the default disabled until a separately approved phase implements
  and enables execution.

## Explicit unresolved product decisions requiring approval

The following decisions are deliberately **not** made in C1a, C1b, or C1c-1.
C1c-1 updates several items to reflect the provided instructor requirement
summaries and clearly labels engineering recommendations as unapproved:

1. **Workflow alignment and rework:** the instructor target has six stages
   (Spec → Ready → Building → Checks → Validation → Done) and a human may
   "return work for correction", whereas the current state machine has five
   stages and forbids backward moves/rework (N-7 decision 3). Mapping, stage
   semantics, API/frontend/schema impact, and the correction path require an
   explicit product decision; the state machine is unchanged now.
2. **Agent ownership/assignment scope:** may an agent read/edit/move only
   cards assigned to its `assignee_id`, or the whole shared board? Also which
   `Ready` cards are eligible for Runner pickup/claim? The existing shared
   board policy stands until decided; assignment-scoping for Runner
   eligibility is a product decision (engineering recommendation in ADR 0004).
3. **Independent human approval:** must a different human approve
   `spec → ready` or validate `review → done`, or may a human
   requester/builder self-approve under existing rules? The instructor
   requirement establishes human-written/human-approved specs before Ready
   and human diff/merge review; it does not by itself add a different-human
   rule to the existing card API.
4. **Separate per-run approval (not mandatory by default):** the instructor
   requirements make human-approved `Ready` the eligibility point and the
   Runner picks up eligible `Ready` cards (R2–R3). A separate per-execution
   approval record is **not** required unless a documented product decision
   adopts one. The C1b pure approval contract remains available; if adopted,
   requester independence, approver roles, TTL/revocation, and persistence
   must be decided. Do not make it a mandatory admin-only gate by assumption.
5. **Cancellation and correction authority:** who may cancel a running task,
   who may return work for correction, which human role(s) authorize merge,
   and what happens to partial work? C1b validates only actor ID/role shape on
   the pure cancellation transition and grants no production authority.
6. **Reviewer agent identity and acceptance criteria:** how a separate
   reviewer agent is identified/authorized separately from the coding agent
   (single `agent` role currently), and how structured acceptance criteria
   are supplied to CI/reviewer (cards currently have no dedicated field).
7. **Git source-of-truth alignment and delivery workflow:** the instructor
   materials describe Gitea while the repository uses GitHub; decide the
   infrastructure alignment (not a completed migration). Scoped branch
   creation, commit, push, and PR creation are eventual required Runner
   capabilities on non-protected branches; exact branch/protected-branch/PR/
   CI rules, credentials, and remote setup need an approved design.
   Autonomous merge, force-push, branch deletion, protected-branch writes,
   and deploy remain prohibited.
8. **Production credentials and infrastructure:** what per-run scoped tokens,
   repository/model credentials, network allow-lists/offline mirrors, and
   deployment permissions are permitted, and who provisions/rotates/revokes
   them? Per-run scoped token capability is required; provisioning details
   remain open.
9. **Execution storage/schema and traceability:** run records, claims,
   idempotency keys, and sanitized audit storage need a reviewed additive
   schema/migration (SQLite/Alembic parity; PostgreSQL offline SQL only if
   approved). Transactional consistency, idempotency, traceability, safe
   recovery, and sanitized logging are required design capabilities;
   table design and retention/shipping/alerting values remain open.
10. **Resource limits:** turn limit, budget cap, timeouts, CPU/memory/disk/
    output caps, concurrency, and quota values. Capabilities are required;
    exact numbers are proposals/configurable policy, and teaching examples
    such as 30 turns are illustrative rather than mandatory fixed values.
11. **Future execution states, claiming, and recovery:** how eligible Ready
    cards are picked up/claimed (mechanism), atomic single-winner claim and
    lease/fencing design, duplicate request/webhook idempotency semantics,
    concurrency caps, safe recovery from stale claims/failures, and container/
    worktree lifecycle. Atomic claiming, idempotency, transactional run
    records, and safe recovery are **required** design capabilities; the
    concrete design is not defined or implemented in C1b/C1c-1.

## Verification and test-first evidence (C1a)

Test file: `tests/test_agent_runner_safety.py` (28 tests), using the
isolated temporary SQLite database from `tests/conftest.py`. No real
`cards.db`, `.env`, PostgreSQL, external network, LLM/PDF/OCR service, Git
operation, or runner process is used.

### Failing before implementation

Command (run against the committed tree before `app/agent_runner.py` existed):

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_agent_runner_safety.py -v
```

Expected and observed failing-before evidence:

```text
collected 28 items
...
28 failed, 1 warning in 6.28s
ModuleNotFoundError: No module named 'app.agent_runner'
```

Every test failed for the missing boundary module, establishing the red
baseline before the minimal implementation was added.

### Passing after implementation

Command:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_agent_runner_safety.py -v
```

Observed result after adding only `app/agent_runner.py`:

```text
28 passed, 1 warning in 6.22s
```

The warning is the pre-existing PyMuPDF `fitz` deprecation notice, unrelated
to C1a. The tests cover: absent/blank/false disabled defaults; invalid values
raising without echoing values; truthy values still unable to execute; no
process/thread start on import, construction, or API startup; no agent
credential or user rows created; disabled/refused requests performing no
subprocess, Git, network, credential, or database operation and emitting one
sanitized `agent_runner.execution.denied` event; and a static import guard
that excludes execution, Git, network, and credential modules.

## Verification and test-first evidence (C1b)

Test file: `tests/test_agent_runner_lifecycle.py` (117 tests including
parametrized cases), using only pure model calls and the isolated temporary
SQLite database from `tests/conftest.py`. No real `cards.db`, `.env`,
PostgreSQL, external network, LLM/PDF/OCR service, Git write, runner process,
or credential is used.

### Failing before implementation

Command (run against the C1a `app/agent_runner.py` before adding the C1b API):

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_agent_runner_lifecycle.py -q
```

Observed failing-before evidence:

```text
116 failed, 1 warning in 19.07s
```

The tests failed because C1b states, `ApprovalRecord`,
`ExecutionRequestRecord`, transition/expiry helpers, and approval predicates
did not exist in the C1a module. After implementation, two test-data
parametrizations were corrected (`expires_at=None` is valid optional request
expiry; `"approved"` is a valid approval decision), then the focused suite
passed:

```text
117 passed, 1 warning in 4.53s
```

Existing C1a safety tests remained green together with C1b:

```text
tests/test_agent_runner_lifecycle.py tests/test_agent_runner_safety.py
145 passed, 1 warning in 5.87s
```

The warning is the pre-existing PyMuPDF `fitz` deprecation notice. The C1b
tests cover: exact non-executable state set and transition map; deterministic
creation with no approval flag; explicit human approval recording; forbidden,
skipped, same-state, stale, and terminal-reopen transitions; missing,
expired, rejected, mismatched, cross-request, and replayed approvals; agent
approver/self-approval and forged-role escalation denial; cancellation and
expiry behavior; malformed IDs, roles, decisions, and timestamps; fail-closed
predicate inputs; and approved requests still refused by the disabled and
enabled-but-unavailable C1a boundary with no process/database/credential side
effect.

## Recommended next small phase (C1c-1 reconciliation → C1d-1 proposal)

**C1c-0 decision review (historical, documentation only, no approvals
granted):** `docs/adr/0003-agent-runner-policy-decision-review.md` recorded the
original unresolved policy questions, evidence, conservative recommended
defaults, hard blockers, and proposed minimal C1c scope. It was a draft for
human/instructor review and did not enable execution.

**C1c-1 requirement alignment (this revision, documentation only):**
`docs/adr/0003-agent-runner-policy-decision-review.md` and
`docs/adr/0004-agent-runner-requirements-traceability.md` reconcile the policy
decisions with the provided instructor requirement summaries (source
verification pending). The C1b approval model stays implemented as an
available pure contract but is **not** a mandatory separate per-run approval
gate; scoped branch/commit/push/PR creation are eventual Runner requirements
while autonomous merge is prohibited; atomic claiming, idempotency,
transactional run records, and safe recovery are required design capabilities.
No policy is marked instructor-approved and no code/execution is added.

**Proposed next small test-first implementation phase — C1d-1 (not approved or
implemented here):** after the minimum decisions in ADR 0003/0004 section 6
are recorded, add failing-first tests and then the smallest additive,
reviewed persistence and atomic single-winner claim contract for eligible
`Ready` cards, with idempotent duplicate handling, transactional rollback,
safe recovery semantics, sanitized audit events, and execution still disabled
and refused by `AgentRunner.request_execution`. Worker/container execution,
worktrees/Git, network, credentials, and the six-stage state-machine change
remain separately approved later phases.
