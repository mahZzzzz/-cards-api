# ADR 0003: Agent Runner C1c-0 security policy decision review

- **Status:** Draft decision record for human/instructor review — **no policy
  in this document is accepted or implemented; nothing in this document
  enables execution.**
- **Date:** 2026-12-22
- **Branch:** `feature/agent-runner` (expected base `3d2f63e`)
- **Scope:** Documentation only (C1c-0). Records unresolved Agent Runner
  security and product policy decisions, conservative recommended defaults,
  and a minimal future C1c scope. It does not modify C1a/C1b behavior, code,
  schema, endpoints, tests, configuration, or CI.
- **Related:** `docs/adr/0002-agent-runner-contract.md` (C1a/C1b contract),
  `app/agent_runner.py`, `tests/test_agent_runner_safety.py`,
  `tests/test_agent_runner_lifecycle.py`, `app/auth.py`, `app/models.py`,
  `app/cards/service.py`, `app/security_logging.py`, `spec.md`,
  `architecture.md` §9/§18–§21, `tests/test_agent_authorization.py`,
  `tests/test_agent_role.py`.

## 1. Status and reading guide

This record separates three different things:

1. **Accepted/implemented baseline** — behavior already present and covered by
   existing contracts/tests (C1a disabled boundary, C1b pure request/approval
   model, Batch D agent transition gate, N-7 confirmed product decisions,
   sanitized `cards.security` logging conventions, and the guardrails recorded
   in ADR 0002).
2. **Unresolved policy decisions** — product/security choices not approved by
   the instructor or made in code (the items below).
3. **Recommended conservative defaults** — proposals for the instructor to
   accept, reject, or amend. Each requires explicit approval unless marked
   otherwise. A recommendation is not an accepted policy and does not change
   the status of any unresolved decision.

Evidence citations use code symbols/files and ADR sections rather than raw
line numbers where possible. No real `cards.db`, `.env`, PostgreSQL instance,
secret, process, service, migration, or network endpoint was accessed or run
during C1c-0.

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
  test data uses `requested_by=30` and `approver_id=30`, and accepts
  `member` as an approver and as a cancel actor — showing the pure model
  deliberately does not choose production independence, role, or cancellation
  policy.
- `app/models.py:AGENT_FORBIDDEN_TRANSITIONS` and
  `app/cards/service.py:_validated_update` enforce only the two Batch D
  denials (`spec → ready`, `review → done`) for the `agent` role inside the
  card-update transaction. No card ownership, assignee-scope, or per-card ACL
  check exists.
- `app/auth.py` uses opaque bearer tokens with server-side hashed sessions,
  an 8-hour TTL (`TOKEN_TTL_SECONDS`), role-only authorization
  (`get_current_user`, `require_admin`), and no token scopes or card-level
  restrictions.
- `app/security_logging.py:log_security_event` emits bounded JSON on
  `cards.security` (64-character fields, at most 8 metadata fields, control
  characters stripped, actor ID only, no passwords/tokens/card content).
  `architecture.md` §9 records that logs are process-local with no shipping,
  retention policy, alerting, or correlation ID.
- `spec.md` and `architecture.md` §18–§19 state that agent ownership/assignment
  scope, human independent validation, and agent credential provisioning remain
  open instructor decisions; real agent credentials must stay unissued outside
  isolated tests.
- ADR 0002 §"Explicit unresolved product decisions requiring approval" already
  lists nine open items and keeps C1c as the next small phase with no
  execution.

## 2. Unresolved policy decisions and recommended defaults

Each item records the question, viable alternatives, security/implementation
trade-offs, a conservative recommended default, and whether explicit
instructor approval is required. IDs (`P1`–`P13`) are used in the decision
matrix and blocker analysis.

### P1. Agent access scope: assigned cards versus member-level visibility

- **Question:** May an `agent` token read/edit/move only cards assigned to that
  agent (`cards.assignee_id == agent_id`), or does it keep the current
  member-level shared-board surface? For a future execution request, must the
  target card be assigned to the target agent?
- **Evidence:** `spec.md` (Authentication and Roles; Assignment; Current
  Implemented Behavior — Permissions) and `architecture.md` §18–§19 state the
  shared board has no ownership/ACL (N-7 decisions 1–2) while agent
  ownership/assignment scope remains an open instructor decision.
  `app/cards/service.py` (`_validated_update`, `list_cards`, `get_card`) has no
  actor-based ownership check; only `require_admin` and the Batch D transition
  gate restrict agents.
- **Alternatives:** (a) keep member-level shared-board access; (b) restrict
  agent reads and writes to cards whose `assignee_id` equals the agent ID;
  (c) full read visibility but write only on assigned cards; (d) scope only
  Agent Runner execution requests to assigned cards while leaving existing HTTP
  card permissions unchanged until a separate decision.
- **Trade-offs:** Full board access matches N-7 and avoids new ACL/schema work
  but lets an agent edit or move any card and increases prompt/content exposure
  and blast radius. Assignment-only scoping reduces risk but changes existing
  API behavior, requires rejecting unscoped cards on reads/writes, needs
  consistent enforcement in every service/repository path, and complicates
  legacy free-text `assignee` rows and multi-human workflows. Option (d) is a
  narrow runner-specific safety gate that avoids silently changing the board
  API.
- **Recommended default:** For execution requests, require that the target
  card's `assignee_id` equals the target `agent_id` at request creation and
  re-check at any future execution boundary; keep existing card HTTP visibility
  unchanged until the instructor separately approves an ownership/ACL change.
  Fail closed when assignment is absent or changes.
- **Explicit instructor approval needed:** **Yes** (both the runner scoping rule
  and any future change to agent board visibility).

### P2. Requester self-approval of execution requests

- **Question:** May the human who requested execution approve that same
  execution request?
- **Evidence:** ADR 0002 §"Unresolved approval decision" and §"Explicit
  unresolved product decisions" #2 leave this open. `_validate_approval_decision`
  in `app/agent_runner.py` enforces that the approver is not the target agent
  but does not compare `approver_id` with `requested_by`;
  `tests/test_agent_runner_lifecycle.py` default fixture has
  `requested_by=30` and `approver_id=30` and passes.
- **Alternatives:** (a) allow requester self-approval (current pure-model
  behavior); (b) require an independent human (`approver_id != requested_by`);
  (c) allow self-approval only for admins or when no other human exists;
  (d) require two distinct humans.
- **Trade-offs:** Option (a) is simplest but removes the human oversight
  separation the runner is meant to enforce. Option (b) is a clear, testable
  separation of duties; it requires a second human account for every execution
  and may block single-operator demos. Two-person approval adds more safety but
  more workflow/schema complexity. Option (c) reopens a self-approval path and
  is hard to keep fail-closed.
- **Recommended default:** For execution requests, **forbid self-approval**:
  the approver must be a human whose user ID differs from both `requested_by`
  and the target `agent_id`. This is narrower than the current pure C1b model
  and requires a future approved code change; it does not change the existing
  card-workflow rule for humans.
- **Explicit instructor approval needed:** **Yes**.

### P3. Human roles allowed to approve or reject execution requests

- **Question:** May both `admin` and `member` human roles approve/reject an
  execution request, or only `admin`?
- **Evidence:** `app/agent_runner.py:HUMAN_APPROVER_ROLES` currently accepts
  `{"admin", "member"}` and `_validate_approval_decision` rejects `agent` and
  unknown roles; tests confirm both human roles can approve in the pure model.
  `app/auth.py:require_admin` shows the existing admin-only pattern. ADR 0002
  does not choose between human roles for production execution approval.
- **Alternatives:** (a) `admin` and `member` (current pure model); (b) `admin`
  only; (c) card assignee if human plus `admin`; (d) role-specific rule (for
  example, admin approval always, member approval only for cards assigned to
  that member).
- **Trade-offs:** Option (a) matches existing shared-board collaboration and
  needs no new role logic, but any member can authorize agent execution.
  Option (b) is least-privilege and simplest to audit, but centralizes control
  in admins and may block workshops where only one admin exists. Option (c)/(d)
  needs assignment/ownership lookups and well-defined edge cases when cards
  are reassigned or unassigned.
- **Recommended default:** Until the instructor decides otherwise, allow only
  the `admin` role to approve or reject execution requests at the persistence/
  endpoint boundary; deny `member`, `agent`, and unknown roles with `403` and
  one sanitized audit event. Keep the C1b pure model unchanged until a later
  approved code change narrows production authorization.
- **Explicit instructor approval needed:** **Yes**.

### P4. Cancellation authority, allowed states, and partial work

- **Question:** Who may cancel a request (requester, card assignee, any member,
  admin only, or target agent), at which states, and what happens to partial
  work?
- **Evidence:** ADR 0002 §"Unresolved approval decision" and §"Future execution
  lifecycle proposal" leave cancellation authority and partial-work handling
  open. `app/agent_runner.py:ALLOWED_EXECUTION_REQUEST_TRANSITIONS` permits
  `requested|awaiting_approval|approved → cancelled`; the pure transition
  validates actor ID/role shape only and grants no production authority.
  `tests/test_agent_runner_lifecycle.py` exercises cancellation with a
  `member` actor. There is no `running` state in C1b.
- **Alternatives:** (a) any authenticated member may cancel any non-terminal
  request; (b) original human requester or any admin; (c) admin only; (d) also
  allow the card's human assignee or the target agent. For future in-flight
  execution: stop on cancellation and delete workspace, or keep partial work
  for human inspection, or keep a bounded patch artifact.
- **Trade-offs:** Allowing any member is easy but lets unrelated users stop
  work; restricting to requester/admin limits abuse but depends on accurate
  session identity and handling of deleted/changed requesters. Letting the
  target agent self-cancel can undermine human control. Deleting partial work
  minimizes secret/data leakage; retaining artifacts aids debugging/review but
  needs bounded, sanitized, access-controlled storage and cleanup policy.
- **Recommended default:** At C1c states, allow cancellation only by the
  original human requester (`requested_by`) or an `admin`; deny `agent` and
  unrelated members. `approved → cancelled` remains allowed (cancelling before
  any future execution starts). Cancellation is terminal and irreversible; no
  partial work exists in C1c. For a future running state, require
  admin/requester cancellation with process-tree stop and workspace deletion;
  do not auto-commit, auto-push, or retain partial work unless a separate
  bounded-artifact policy is approved.
- **Explicit instructor approval needed:** **Yes**.

### P5. Separate persistence and audit records for approvals

- **Question:** Is card `ready` status or a process log sufficient, or must
  execution requests and approvals have separate persisted records and audit
  events?
- **Evidence:** ADR 0002 §"Unresolved approval decision" and §"Explicit
  unresolved product decisions" #3/#6 leave persistence/schema and the
  relation between card status and execution approval open. C1b's
  `ApprovalRecord`/`ExecutionRequestRecord` are immutable in-memory dataclasses
  only; the module docstring and AST guard exclude database imports. Existing
  `cards.security` events are process-local logs (`architecture.md` §9) with no
  shipping or retention policy.
- **Alternatives:** (a) infer authorization from card `ready` status and rely
  only on logs; (b) dedicated `agent_execution_requests` and append-only
  `agent_execution_approvals` tables; (c) request table with approval columns
  updated in place; (d) external store/queue.
- **Trade-offs:** Option (a) adds no schema but conflates card workflow with
  execution authorization, cannot prove who approved what or prevent replay,
  and is lost if logs are not retained. In-place approval columns (c) require
  careful immutability/replay protection. Separate append-only approval records
  (b) give durable binding to `request_id`, actor identity, decision, expiry,
  and auditability, at the cost of a reviewed migration, transaction/locking,
  and retention work. An external store adds operational/supply-chain surface
  not currently present.
- **Recommended default:** **Yes — require separate persistence and audit
  records.** Persist execution requests and an immutable/append-only approval
  decision record bound to exactly one `request_id`, with the decision written
  once and never overwritten; card `ready` status is never sufficient
  authorization. Emit one sanitized `cards.security` audit event per accepted
  and denied lifecycle transition. Schema/migration design requires separate
  review; C1c-0 adds neither.
- **Explicit instructor approval needed:** **Yes** (including schema/migration
  and database audit retention).

### P6. Approval expiry and revocation

- **Question:** How long is an approval valid, how is it consumed, who may
  revoke it, and what does revocation do?
- **Evidence:** C1b already requires `ApprovalRecord.expires_at` and makes
  `is_execution_approved` fail closed when `now >= approval.expires_at`
  (`tests/test_agent_runner_lifecycle.py` covers expiry at the boundary).
  ADR 0002 §"Unresolved approval decision" and #3 leave revocation and concrete
  lifetime policy open; there is no revocation operation or `revoked` state in
  `app/agent_runner.py`.
- **Alternatives:** (a) long-lived or non-expiring approval; (b) short fixed
  TTL from decision time; (c) single-use approval consumed by the request and
  requiring re-approval for any new attempt; (d) revocation represented as
  cancellation, or as a new `revoked` state.
- **Trade-offs:** Short TTL and single-use limit stale approval replay but
  require humans to re-approve if execution is delayed. A new `revoked` state
  is explicit but expands the accepted C1b state set and requires model/schema
  changes; mapping revocation to `cancelled` reuses the existing terminal
  transition. Storing raw expiry in client input would be unsafe; server clock
  must decide.
- **Recommended default:** Require a server-evaluated, short approval TTL
  (proposed starting value: **15 minutes** from decision, single-use, bound to
  the same request/card/agent); reject expired approvals and any replay.
  Allow an `admin` (and optionally the original approver) to revoke before any
  future execution starts; represent revocation as an audited
  `approved → cancelled` transition with a safe reason code rather than adding
  a new state unless the instructor approves a schema/state change. Revocation
  after future execution starts must stop and clean up per P4. No renewed
  request inherits an old approval.
- **Explicit instructor approval needed:** **Yes** (TTL value, revoker set, and
  cancellation-vs-new-state representation).

### P7. Task claiming, leases, and concurrent execution

- **Question:** How are approved tasks claimed and leased to workers, and what
  concurrency is allowed per card, per agent, and globally?
- **Evidence:** ADR 0002 §"Future execution lifecycle proposal" states only one
  execution per card and a global cap pending approval; C1b has no worker,
  claiming, lease, or `running` state. The pure model forbids all transitions
  into future execution states.
- **Alternatives:** (a) no lease, single sequential worker; (b) database-backed
  lease with owner, acquisition time, expiry/heartbeat, and compare-and-set
  fencing; (c) optimistic version column without lease expiry; (d) agents
  self-claim cards from the board.
- **Trade-offs:** A single worker is simplest and safest but does not scale.
  Leases require reliable clock handling, heartbeat/expiry semantics, stale
  worker fencing, and fail-closed recovery; without fencing two workers can
  act on one request. Agent self-claiming removes human gating and conflicts
  with explicit human-triggered execution. Optimistic version checks prevent
  lost state transitions but do not alone stop duplicate running processes.
- **Recommended default:** Agents never self-claim execution. Require human
  approved requests to be queued; start with a conservative cap of **one
  concurrent execution globally and one active/non-terminal request per card**
  (and per agent). Use a persisted lease with owner, expiry, and
  compare-and-set state transitions in the future execution phase; expired
  leases fail closed and require human re-approval, never silent retry. For
  C1c persistence, at minimum enforce a unique/transactional rule preventing
  multiple simultaneous open execution requests for the same card; full lease
  mechanics can wait for the execution phase.
- **Explicit instructor approval needed:** **Yes** (claiming model, concurrency
  caps, lease/retry semantics, duplicate-request rule).

### P8. Agent credentials and token scope

- **Question:** What credentials may an agent use, how are they provisioned,
  what scope/TTL do they have, and how are they revoked?
- **Evidence:** `app/auth.py` issues 8-hour opaque bearer tokens with server-
  side hashed sessions and role-only authorization; there are no scopes,
  agent-specific tokens, or task-scoped credentials. `spec.md` and
  `architecture.md` §18 require real agent credentials to remain unissued
  outside isolated tests. ADR 0002 §"Credentials and secrets" forbids creating
  credentials in C1a and requires task-scoped, short-lived, least-privilege,
  redacted credentials to be approved before implementation.
- **Alternatives:** (a) reuse normal 8-hour agent login sessions with
  member-level access; (b) task-scoped short-lived bearer/session token limited
  to the approved card/agent; (c) separate service account per agent/workspace;
  (d) no credentials in C1c and no production agent accounts yet.
- **Trade-offs:** Reusing normal sessions is minimal code but gives broad
  member-level access for hours and does not bind credentials to one task.
  Task-scoped tokens reduce blast radius and support revocation but require new
  auth/session schema, issuance, expiry, and audit logic. Long-lived or shared
  service accounts are hard to attribute and rotate. Issuing no real agent
  credentials keeps the C1a/C1b safety gate intact and blocks no C1c metadata
  work if endpoints are human-only.
- **Recommended default:** Keep **no real agent credentials/accounts
  provisioned** in C1c; make C1c request/approval endpoints human-session-only.
  For any future execution phase, use a separately approved, per-task,
  short-lived, least-privilege credential bound to the request/card/agent,
  server-hashed, revocable, never placed in logs/workspace/host environment,
  and never a human admin token. Do not inherit host environment secrets.
- **Explicit instructor approval needed:** **Yes** (credential provisioning,
  token scopes/TTL, storage/rotation, and who may issue/revoke).

### P9. Workspace/Git permissions and PR approval boundaries

- **Question:** What may a runner do with Git, branches, commits, pushes,
  pull requests, and merges, and who may approve/merge those changes?
- **Evidence:** ADR 0002 §"Workspace and filesystem", §"Git", and #8 require an
  ephemeral workspace outside the repo/data/secrets; C1a/C1b perform no Git
  operations and forbid push, merge, PR creation, destructive Git, and
  production ref updates without separate approval. `app/agent_runner.py`
  imports no Git/subprocess/filesystem modules, pinned by
  `test_agent_runner_module_has_no_execution_git_network_or_credential_imports`.
- **Alternatives:** (a) no Git at all, return only a patch artifact; (b)
  isolated task clone/worktree with local branch/commits, no push/PR; (c)
  push only to a task branch in a dedicated fork and open a PR; (d) allow
  merge/deploy (not recommended).
- **Trade-offs:** Local-only work avoids remote credentials and production
  writes but requires a human to extract/apply results. Branch push/PR enables
  review workflows but needs short-lived Git credentials, protected-branch
  enforcement, remote policy, and strict human review. Any push/merge/deploy
  risks leaking secrets or bypassing human validation. Workspace isolation must
  also prevent path traversal/symlink escapes and access to `cards.db`, `.env`,
  and host credentials.
- **Recommended default:** C1c performs no Git/filesystem operations. For a
  future execution phase, restrict to a fresh per-task isolated clone/worktree
  outside the application repository and data/secrets, with no persistent Git
  credentials and no push/merge/PR creation/deploy in the initial phase (local
  branch/commit or bounded patch only). Any later push/PR must target only an
  approved non-protected branch with task-scoped credentials, and merge/review
  approval must be by a human independent of the target agent and requester;
  force-push, branch deletion, protected-branch writes, and self-approval stay
  forbidden.
- **Explicit instructor approval needed:** **Yes** (Git delivery workflow,
  remotes, PR/merge approval boundaries, and protected-branch rules).

### P10. Network access and allowed external services

- **Question:** May the runner access any network, and which external
  services/mirrors/model providers (if any) are allowed?
- **Evidence:** ADR 0002 §"Network" records a default of deny-all egress with
  explicit reviewed allow-list/offline mirror and blocks loopback/metadata/
  production database. C1a/C1b make no network calls; the AST guard excludes
  `httpx`, `requests`, `socket`, `urllib`, and related modules from
  `app/agent_runner.py`.
- **Alternatives:** (a) deny all egress (offline dependencies pre-provisioned);
  (b) allow-list specific package/model endpoints through a controlled proxy;
  (c) unrestricted egress; (d) permit only an offline internal mirror.
- **Trade-offs:** Deny-all minimizes exfiltration and prompt-injection-driven
  network abuse but may prevent dependency installation or model calls.
  Allow-lists require DNS/proxy enforcement, logging, allow-list maintenance,
  and protection against redirects/metadata endpoints. Unrestricted egress is
  unsafe because card/prompt content is untrusted and could drive requests.
- **Recommended default:** Keep **deny all network egress by default**, block
  loopback/link-local/cloud-metadata/internal database endpoints, and require
  instructor approval for each specific external service, domain, protocol,
  and credential. Use an offline dependency cache/mirror if execution needs
  packages. No network access or network imports in C1c.
- **Explicit instructor approval needed:** **Yes** for any allow-list/service
  exception; the deny-all default follows the ADR 0002 guardrail and is not an
  implemented capability.

### P11. Time, memory, disk, output, and API usage limits

- **Question:** What exact wall-clock, CPU, memory, disk, process/file, output,
  concurrency, and per-user/agent/API quota limits apply?
- **Evidence:** ADR 0002 §"Resource limits" requires timeout, process-tree
  kill, concurrency caps, bounded CPU/memory/disk/output, quotas, and fail-
  closed enforcement, but states numeric values require approval. Existing
  AI quotas (`spec.md` Assistant/PRD preview; `architecture.md` §8/§9) show the
  project's bounded-quota pattern, but there is no runner limit implementation
  in `app/agent_runner.py`.
- **Alternatives:** (a) no numeric limits yet (not safe for execution); (b)
  strict conservative fixed limits; (c) configurable environment limits with
  conservative defaults; (d) per-request negotiated limits.
- **Trade-offs:** Conservative fixed caps reduce runaway cost/resource abuse
  but may fail legitimate coding tasks; environment configurability helps
  operators but needs validation/fail-closed parsing (similar to
  `AGENT_RUNNER_ENABLED`) and tests. Output/disk limits protect log and host
  storage; too-small limits lose diagnostics. Quotas should be transactional
  and bounded like existing AI quotas.
- **Recommended default (all numbers are proposals, not accepted values):**
  wall-clock timeout **10 minutes** with whole-process-tree termination; CPU
  time **5 minutes**; memory **1 GiB**; workspace disk **1 GiB**; captured
  stdout/stderr **256 KiB each** (truncate and mark truncation, never log raw
  unbounded output); child processes **32**; open files **256**; concurrency
  **1 global / 1 per card / 1 per agent**; execution quota **10 requests per
  hour and 50 per day per agent/user**; bounded per-execution model/API call
  budget accounted in the existing quota pattern once approved. Fail closed on
  any limit or cleanup failure.
- **Explicit instructor approval needed:** **Yes** for all numeric limits,
  quota values, and configuration/override authority.

### P12. Logging, retention, redaction, and incident response

- **Question:** Which runner events are recorded, where, for how long, with
  what redaction, and what happens on suspected compromise/failure?
- **Evidence:** `app/security_logging.py` already provides bounded sanitized
  JSON events with safe metadata only; ADR 0002 §"Audit" requires sanitized
  events for denial/authorization/start/cancel/completion/failure/timeout/
  limit/cleanup/Git/network actions and forbids credentials, card content, or
  raw exception text. `architecture.md` §9 records no log shipping, retention
  policy, alerting, or correlation ID; ADR 0002 says a future runner must not
  assume alerting exists.
- **Alternatives:** (a) keep process-local `cards.security` logs only; (b)
  persist sanitized lifecycle/approval audit rows alongside request state plus
  structured log events; (c) ship to external SIEM; (d) retain raw command
  output for debugging (not recommended).
- **Trade-offs:** Process-local logs are inexpensive but can be lost on
  restart and lack retention/alerting. Persisted sanitized audit rows improve
  accountability/traceability but add schema/retention work and storage
  concerns. External shipping adds dependencies and secret-exposure/retention
  scrutiny. Raw output or command lines can contain secrets/card content and
  expand log-injection risk. Incident response needs clear ownership because
  no automated alerting exists.
- **Recommended default:** Use an allow-list of safe metadata only: event
  name, outcome, actor ID, request/card/agent IDs, enum states, fixed reason
  codes, timestamps, counts/duration, and truncated status indicators; never
  card text, prompts, instructions, commands, raw paths, environment values,
  tokens, secrets, or raw exception text. Emit one `cards.security` event per
  lifecycle transition/refusal, and if P5 is approved persist immutable
  approval/lifecycle records. Propose retaining terminal runner request/audit
  records for **90 days** with explicit deletion/legal-hold rules, and keep
  secret/redaction tests at every layer. Because shipping/alerting is absent,
  define a manual incident runbook before execution: fail closed, revoke
  task credentials and active leases, cancel the request, isolate/delete the
  workspace, preserve sanitized audit records, rotate exposed secrets, and
  notify an admin; do not claim automated alerting exists.
- **Explicit instructor approval needed:** **Yes** for retention duration,
  audit storage/shipping, and formal incident-response policy; existing
  sanitization conventions remain the accepted project baseline.

### P13. Human independent validation and execution trigger

- **Question:** Does a human other than the implementer/requester need to
  approve card `spec → ready` or validate `review → done`, and what exactly
  triggers a future execution?
- **Evidence:** `spec.md` status transitions and Confirmed Product Decisions
  N-7 §6 record that human roles keep the full workflow with no independent-
  approval rule imposed; `architecture.md` §18 says Batch D imposes no
  independent-approval rule on humans; ADR 0002 §"Unresolved approval decision"
  and #2/#9 leave this open. The runner must be triggered by an explicit
  authorized human action, never by card status, assignment, startup, or
  scheduler (ADR 0002 §"Human approval boundaries").
- **Alternatives:** (a) keep current human workflow unchanged and require a
  separate execution request/approval; (b) require an independent human for
  card workflow approvals too; (c) require a human assignee to confirm
  `in_progress → review`; (d) allow card status alone to trigger execution (not
  recommended).
- **Trade-offs:** Keeping card workflow unchanged avoids breaking N-7 and
  existing tests, but card approval and execution approval remain distinct
  concerns that must not be conflated. Independent card validation improves
  oversight but changes existing human permissions/API behavior and needs
  migration/edge-case rules (self-created cards, admins, single-user setups).
  Card-status-triggered execution automates side effects from a mutable field
  and conflicts with the explicit human-request requirement.
- **Recommended default:** Keep the existing human card workflow unchanged for
  C1c; require execution to be initiated only by an explicit authenticated
  human request and separately approved under P2–P6, never derived from card
  status or assignment. Recommend the instructor decide card-workflow
  independent validation separately; it is not a blocker for C1c metadata
  persistence.
- **Explicit instructor approval needed:** **Yes** for any card-workflow
  change; the explicit human execution trigger is already an ADR 0002
  requirement.

## 3. Decision matrix

| ID | Decision | Recommended conservative default | Explicit approval? | Relevance |
|---|---|---|---|---|
| P1 | Agent card access / scope | Target `card.assignee_id == agent_id` for runner execution; leave existing card HTTP visibility unchanged | Yes | **Hard blocker for C1c eligibility rules**; broad board ACL change can stay deferred |
| P2 | Requester self-approval | Forbid self-approval; approver differs from requester and target agent | Yes | **Hard blocker for C1c approval endpoints** |
| P3 | Human approver roles | `admin` only at production endpoint/persistence layer until decided | Yes | **Hard blocker for C1c approval endpoints** |
| P4 | Cancellation authority/states | Original human requester or `admin`; `requested|awaiting_approval|approved`; terminal; running-phase cleanup later | Yes | **Hard blocker for C1c cancel endpoint** (future running cleanup can defer) |
| P5 | Separate approval persistence/audit | Separate request persistence + immutable approval record + sanitized audit event per transition | Yes | **Hard blocker for C1c persistence** |
| P6 | Approval expiry/revocation | Short server-evaluated TTL (proposed 15 min), single-use, admin/approver revoke before execution; revoke maps to cancelled | Yes | **Hard blocker for C1c expiry/revoke semantics** |
| P7 | Claiming/leases/concurrency | No agent self-claim; 1 active request per card; future lease with fencing/fail-closed; global cap 1 | Yes | **Hard blocker for C1c duplicate-request rule**; leases defer to execution phase |
| P8 | Agent credentials/token scope | No real credentials in C1c; future task-scoped short-lived least-privilege credential | Yes | Deferrable; required before live agent/execution |
| P9 | Workspace/Git/PR boundaries | No Git/workspace in C1c; future isolated workspace, local-only/no push/PR/merge until separately approved, independent human review | Yes | Deferrable; required before execution/delivery |
| P10 | Network/allowed services | Deny all egress by default; explicit allow-list/offline mirror only with approval | Yes (exceptions) | Deferrable; required before execution |
| P11 | Resource/API usage limits | Proposed 10 min / 5 min CPU / 1 GiB RAM / 1 GiB disk / 256 KiB per stream / 32 procs / 256 files / quotas 10/hour, 50/day | Yes | Deferrable; required before execution |
| P12 | Logging/retention/redaction/incident | Safe allow-listed metadata only; proposed 90-day retention; manual fail-closed incident runbook | Yes | **Minimum redaction/audit design is hard blocker for C1c storage**; shipping/runbook can defer |
| P13 | Card human validation / execution trigger | Keep card workflow unchanged; explicit human execution request only | Yes (for workflow change) | Not a C1c metadata blocker; explicit trigger already required by ADR 0002 |

## 4. Hard blockers versus deferrable decisions

### Must be resolved before implementing C1c persistence or endpoints

- **P1** (at least the runner eligibility rule: which card/agent requests are
  allowed, and whether requester must be human/assigned).
- **P2** (independent approver rule).
- **P3** (which human roles may approve/reject).
- **P4** (who may cancel and at which C1b states; terminal semantics).
- **P5** (separate persistence and immutable approval/audit record model,
  including schema/migration review and whether audit rows are persisted).
- **P6** (concrete expiry/TTL and revocation representation).
- **P7 minimum** (duplicate/active-request constraint at request creation;
  full lease/worker mechanics can wait).
- **P12 minimum** (redaction allow-list and audit retention/storage policy for
  stored metadata).
- A reviewed, separate migration/endpoint design approval; C1c-0 does not
  pre-authorize schema changes.

### Can safely remain deferred until a later execution phase

- **P7 full mechanics** (worker claiming, leases, heartbeat/fencing, retry and
  recovery) — as long as C1c has no execution/worker and enforces the approved
  duplicate-request rule.
- **P8** (real agent credential provisioning/token scopes) — C1c keeps
  endpoints human-only and creates no credentials.
- **P9** (workspace/Git/PR/merge workflow) — C1c performs no filesystem or Git
  operations.
- **P10** (network allow-list/services) — C1c performs no network operations;
  deny-all remains the documented default.
- **P11** (numeric resource/API limits and quotas) — no execution exists in
  C1c; resolve before any execution phase.
- **P12 full shipping/alerting/incident runbook** — minimum redaction/audit
  design is needed for C1c, but automated alerting and a full operational
  runbook can follow before execution.
- **P13** (card-workflow independent human validation) — a separate product
  decision; C1c must not silently change human card permissions. Explicit
  human execution triggering remains mandatory.

## 5. Proposed minimal C1c implementation scope (future, not implemented here)

C1c-0 approves **no code**. If the instructor accepts the blockers above, the
smallest safe C1c implementation should be:

1. **Persistence only for the existing C1b non-executable model.**
   Add the smallest reviewed migration and repository/service slice for
   execution requests and immutable approval decisions, storing only the
   existing six states. No `running`, `succeeded`, `failed`, worker, queue
   execution, lease, or cleanup machinery.
2. **Human-only metadata endpoints.** Authenticated endpoints to create,
   submit for approval, approve/reject, cancel, and expire/query requests as
   approved, calling the pure C1b validation plus persistence and using
   server-derived session identity/role/time. No request-body actor/role/ID
   overrides; no card status mutations; no execution trigger endpoint.
3. **Fail-closed policy enforcement at the boundary.** Enforce approved P1–P7
   and P12 rules (scope, independence, approver role, cancellation authority,
   duplicate/active-request constraint, expiry/revocation, redaction), with
   `403`/`409`/`422`/`401` error precedence consistent with existing APIs and
   sanitized audit events on denials and transitions.
4. **Keep execution impossible.** `AGENT_RUNNER_ENABLED` remains
   default-disabled; truthy configuration still cannot execute;
   `AgentRunner.request_execution` still refuses every request unconditionally;
   no executor, subprocess, Git, filesystem workspace, network, credential,
   background task, worker, or startup hook is added. Approval records never
   bypass this boundary.
5. **No operational side effects or UI/credential rollout.** No real agent
   accounts/credentials, no frontend identity/board behavior changes, no
   production database changes, no startup auto-migration, and no deployment.

### Acceptance criteria for future C1c code

- Only the six C1b states persist; attempts to create or transition to
  `running`/`succeeded`/`failed` fail closed. `is_execution_approved` remains
  a pure predicate and never enables execution.
- Every approved policy from P1–P7/P12 is enforced server-side with tests:
  card/agent scope, no self-approval, approver role, cancellation authority,
  one active request per card, explicit bound approval, no approval
  replay/overwrite, server-clock expiry, revocation semantics, and sanitized
  denial audit events.
- Server derives actor ID/role from the authenticated session; agent tokens
  cannot approve/reject or escalate; malformed IDs, roles, timestamps, and
  unknown states fail closed.
- Migration is additive and reviewed, preserves existing data, matches
  SQLite/Alembic bootstrap parity, includes PostgreSQL offline SQL only if
  schema changes are approved, and tests use isolated temporary databases —
  never real `cards.db`, `.env`, or PostgreSQL.
- Static/dynamic guards prove no executor, process/thread start, subprocess,
  Git, filesystem workspace, network, credential provisioning, background
  worker, or automatic card move; existing C1a/C1b and agent authorization
  tests remain green.
- Audit events use only allow-listed safe metadata, never card content,
  prompts, commands, paths, environment values, tokens, secrets, or raw
  exception text; documentation states recommendations remain pending until
  the instructor records explicit acceptance.
- C1c implementation begins only after the instructor's decision on each
  hard blocker is recorded; no unresolved decision is treated as accepted by
  silence or by this draft.

## 6. Approval record template (to be completed by the instructor/human reviewer)

- Reviewer:
- Date:
- Decision for P1–P13 (accept / amend / reject, per item):
- Accepted TTL, roles, retention, limits (where applicable):
- Approved C1c scope and migration review reference:
- Explicit statement of what remains deferred:

**Current approval state: pending — no instructor approval claimed.**
