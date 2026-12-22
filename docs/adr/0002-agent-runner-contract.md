# ADR 0002: Agent Runner contract and disabled-by-default safety boundary

- **Status:** Contract accepted for C1a; execution **not implemented and disabled**
- **Date:** 2026-12-22
- **Branch:** `feature/vue3-typescript-frontend`
- **Scope:** Cards API (`cards-api`) — Agent Runner C1a only
- **Related:** `docs/adr/0001-router-service-repository.md`, `spec.md`,
  `architecture.md` §18–§21, `tests/test_agent_runner_safety.py`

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

## Runner responsibilities and non-responsibilities

### Responsibilities of a future, separately approved runner

1. Accept only an explicit, authenticated human execution request for a
   specified card and agent identity, after the required approval gate.
2. Prepare a fresh, isolated, per-task workspace and enforce the sandbox,
   resource, filesystem, Git, network, and credential restrictions below.
3. Execute the approved task within fixed resource limits and report a
   sanitized terminal result and audit trail back through the API.
4. Support cancellation and deterministic cleanup of any process tree,
   temporary workspace, and task-scoped credentials.

None of these responsibilities are implemented in C1a.

### Non-responsibilities

The runner must **not**:

- decide card workflow legality or roles, approve a spec (`spec → ready`),
  complete a card (`review → done`), or bypass `PATCH /cards/{card_id}`;
- act as the source of truth for cards, comments, sessions, quotas, or audit
  policy;
- create user accounts, agent accounts, passwords, sessions, or tokens;
- silently pick up cards, poll, run background workers, or start on
  application startup;
- write `cards.db`, `.env`, production configuration, or secrets;
- push, merge, force-push, delete branches, create PRs, deploy, or cut over
  production infrastructure without a separate approved design.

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

- Humans (`admin` or `member`) approve a spec (`spec → ready`) and complete a
  card (`review → done`) through the normal card API.
- An `agent` token cannot perform those two moves.
- The Board Assistant is read-only; proposals require explicit human
  confirmation through normal endpoints (N-7 decision 6).
- The runner must never mutate card state directly; any future card update
  must go through the same authorized card service/API path.

Required for any future execution phase (proposed, not implemented):

- Execution must be triggered by an explicit authorized human action, never
  automatically by card status, assignment, startup, or a scheduler.
- The request must identify the card, the agent identity, and the human actor
  in an auditable record.
- The runner may not self-approve a spec or self-validate its own work.

### Unresolved approval decision (do not invent)

The project has not approved:

- whether a human other than the card's implementer/requester must perform
  independent validation for `review → done` (no independent-approval rule is
  added here; Batch D explicitly leaves human approval rules unchanged);
- whether a separate per-execution approval record is required in addition to
  a card's `ready` status, and who may grant/revoke it;
- whether a human assignee or an admin must confirm any execution or status
  move beyond the existing Batch D gate;
- who may cancel an in-flight execution (requester, card assignee, any
  member, or admin only).

C1a does not choose these policies and contains no endpoint or UI claiming
they exist.

## Proposed task lifecycle and cancellation

**Status: proposal only — not implemented in C1a.** Exact states, transitions,
actors, and persistence schema require approval before C1b/C1c.

1. **Requested** — an authenticated human submits an explicit execution
   request for a card and an existing `agent` identity. No process starts.
2. **Authorized** — a future approval gate checks human authority, card
   workflow state, agent permissions, and unresolved policy decisions. Denied
   requests emit an audit event and stop.
3. **Preparing** — after explicit authorization, create an isolated workspace
   and task-scoped environment outside the application repository and data
   files. Failure cleans up and fails closed.
4. **Running** — execute only the approved task under the resource limits and
   sandbox rules below. Only one execution per card (and a global cap) unless
   a later decision approves otherwise.
5. **Terminal** — `succeeded`, `failed`, `cancelled`, or `timed_out`; record a
   sanitized result and audit event. The runner never auto-moves the card.
6. **Cleanup** — stop the process tree, revoke task-scoped permissions, and
   remove the ephemeral workspace. Cleanup failures fail closed and are
   audited.

**Cancellation (proposed):** a cancellation request stops the running process
tree, prevents further workspace/Git/network actions, records a terminal
`cancelled` state, and cleans up. Cancellation authority is one of the
unresolved approval decisions above and is not implemented in C1a. C1a has no
in-flight execution to cancel.

## Workspace, Git, filesystem, network, and credential restrictions

These are mandatory guardrails for any future runner implementation; **C1a
performs none of these operations**.

### Workspace and filesystem

- Per-task workspace in an ephemeral, isolated directory **outside** the
  application repository and outside the database/secret locations.
- Never mount, copy, read, or write `cards.db`, `.env`, `.env.*`, API keys,
  bootstrap credentials, production database URLs, or host credential files.
- Restrict reads/writes to the task workspace (and a read-only checkout where
  later approved); reject path traversal and symlink escapes.
- Enforce bounded disk usage and clean up the workspace after terminal state.

### Git

- C1a performs **no** Git operation: no worktree creation, branch creation,
  checkout, commit, push, pull, merge, rebase, tag, PR creation, or remote
  access.
- A future approved runner may operate only in an isolated clone/worktree
  created for the task, never in the shared working tree or on protected
  branches. Pushing, merging, PR creation, destructive Git operations, and
  production ref updates require a separate explicit approval decision.
- No persistent Git credentials are injected; any future short-lived Git
  authorization must be task-scoped, minimal, auditable, and approved.

### Network

- C1a makes no external or internal network calls.
- A future runner defaults to **deny all network egress**; any required
  dependency/model/package access must use an explicitly reviewed allow-list
  or an offline mirror, with proxy/DNS rules documented. Loopback/metadata
  endpoints and the production database must remain blocked.
- Prompt/board content is untrusted; network access must never be driven
  directly by card text without policy enforcement.

### Credentials and secrets

- C1a creates **no** agent credentials, API keys, passwords, sessions, tokens,
  or service accounts.
- No production credentials, personal credentials, or application secrets are
  placed in the runner environment; do not inherit the host environment
  wholesale.
- Any future model/provider or repository credential must be task-scoped,
  short-lived, least-privilege, redacted from logs/output, and approved before
  implementation. Production credentials are explicitly unresolved and
  forbidden by default.
- Agent account passwords/tokens remain operator-provisioned only in isolated
  tests until a later review approves real provisioning.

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
  authorization, start, cancellation, completion/failure, timeout, resource
  limit enforcement, cleanup failure, and any Git/network action; events must
  never include credentials, command output secrets, card content, or raw
  exception text.
- Audit events are currently process-local logs with no shipping/alerting
  (architecture.md §9/§13); a future runner must not assume alerting exists.

### Resource limits (requirements; numeric values require approval)

- Wall-clock execution timeout with forced termination of the entire process
  tree.
- Global and per-card concurrency cap; proposed initial cap is one at a time,
  pending approval.
- Bounded CPU time, memory, child-process count, open files, workspace disk,
  and captured stdout/stderr size.
- Per-agent and per-user execution quotas/rate limits (proposed, not
  implemented), recorded safely and bounded like existing AI quotas.
- Fail closed on limit enforcement, cancellation, or cleanup failure; never
  continue in an unbounded or partially sandboxed state.

## Consequences and safety guarantees of C1a

- Existing backend, Vue frontend, legacy frontend, API contracts,
  authorization, workflow rules, audit events, and schema/migrations are
  unchanged.
- Runner execution is disabled by default and refused in every C1a state;
  even a truthy `AGENT_RUNNER_ENABLED` cannot execute because no executor is
  implemented.
- Invalid configuration raises `AgentRunnerConfigurationError` rather than
  enabling or falling back to execution.
- Importing, constructing, or calling the refusal boundary starts no process
  or thread, creates no agent credentials or database rows, performs no Git
  or network operation, and logs one sanitized refusal event.
- Any future phase adding real execution must first resolve the open product
  decisions below, add explicit approval boundaries, and keep the default
  disabled.

## Explicit unresolved product decisions requiring approval

The following decisions are deliberately **not** made in C1a:

1. **Agent ownership/assignment scope:** may an agent read/edit/move only
   cards assigned to its `assignee_id`, or the whole shared board?
2. **Independent validation/approval:** must a different human approve
   `spec → ready` or validate `review → done`, or may the requester/builder
   self-approve under the existing human rules?
3. **Per-execution approval record:** is card `ready` status sufficient to
   authorize execution, or is a separate explicit human approval (and
   revocation path) required?
4. **Cancellation authority:** who may cancel a running task and what happens
   to partial work?
5. **Production credentials and infrastructure:** what (if any) task-scoped
   credentials, repository remotes, model provider access, network
   allow-lists, or deployment permissions are permitted, and who provisions
   and rotates them?
6. **Execution storage/schema:** where task lifecycle state and audit events
   live (new table/migration vs. external store) and retention/alerting.
7. **Resource limits:** exact timeout, CPU/memory/disk/output caps,
   concurrency, and quota values.
8. **Git delivery policy:** whether the runner may create branches/commits,
   push branches, or open PRs, and which protected branches/targets are
   allowed.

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

## Recommended next small phase (C1b)

**C1b — approval/request contract only (still no execution):** resolve or
explicitly record the instructor's decisions on agent ownership and
independent approval; then design and test a read-only execution-request
record/state machine and authorization boundary (who may request/cancel,
audit events, fail-closed on missing approval) without adding shell,
worktree, Git, network, credential provisioning, or background workers.
Actual execution/sandbox implementation should remain a later separately
approved phase.
