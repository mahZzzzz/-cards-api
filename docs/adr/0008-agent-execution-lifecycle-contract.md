# ADR 0008: Isolated Agent execution lifecycle contract (C4a)

- **Status:** Design and failing-first contract tests only. **No lifecycle
  implementation, execution adapter, worker loop, container, worktree, Git
  operation, credential provisioning, schema/migration, endpoint, or
  configuration is added by C4a.** `AGENT_RUNNER_ENABLED` remains
  default-disabled and `AgentRunner.request_execution` still refuses every
  call.
- **Date:** 2026-12-27
- **Branch:** `feature/agent-runner` (expected HEAD `2ab59b7`)
- **Scope:** Connect the existing C1d claim/lease/fencing persistence, C2b
  assignment-scoped claiming, and C3b trust/isolation policy modules to a
  future execution runtime through a deterministic, non-executable lifecycle
  orchestration contract plus focused failing-first tests for C4b.
- **Related:** `docs/adr/0002-agent-runner-contract.md`,
  `docs/adr/0004-agent-runner-requirements-traceability.md`,
  `docs/adr/0005-agent-run-persistence-claim.md`,
  `docs/adr/0006-agent-worker-selection-claim.md`,
  `docs/adr/0007-agent-worker-trust-isolation.md`,
  `app/agent_runner.py`, `app/agent_runs/service.py`,
  `app/agent_runs/repository.py`, `app/agent_runs/worker.py`,
  `app/agent_runs/trust.py`, `app/agent_runs/isolation.py`, `database.py`,
  `migrations/versions/0004_agent_runs.py`,
  `tests/test_agent_execution_lifecycle_contract.py` (new).

## 1. Context, boundaries, and non-goals

C1d persists one `agent_runs` claim row with a monotonic fencing token,
explicit lease, idempotency key, and sanitized audit row. C2b selects and
claims Ready cards only for the identity-linked assigned agent, with a
fail-closed public `resolve_worker_principal`. C3b adds the prototype sealed
`WorkerPrincipal` authority (`trust.py`) and pure isolation validators
(`isolation.py`). What is still missing is a deterministic contract for
orchestrating a claimed run from preparation to Git delivery and cleanup.

This ADR adds **no application code**. Its proposed C4b module is
`app/agent_runs/lifecycle.py` (absent in C4a), plus
`tests/test_agent_execution_lifecycle_contract.py` whose tests fail with an
explicit missing-lifecycle assertion inside each test body.

Explicit non-goals and prohibitions:

- No modification of `app/agent_runner.py`, card statuses/transitions, API,
  schema/migrations, frontend, configuration, `database.py`, trust/isolation
  implementations, or existing tests.
- No worker loop, scheduler, queue, polling, subprocess, shell, Docker,
  container, worktree, Git command, network/LLM call, credential issuance, or
  real agent/worker accounts.
- No access to or modification of real `cards.db`, `.env`, PostgreSQL,
  production data, `web/`, or the existing stash.
- The proposed execution states below are **not** new card statuses and are
  **not** persisted schema states. They must not be confused with the
  instructor's separate six-stage card workflow requirement
  (`Spec → Ready → Building → Checks → Validation → Done`), which remains
  undocumented-as-implemented and unapproved for change. The current
  five-stage card workflow (`spec → ready → in_progress → review → done`) is
  preserved unchanged.
- No per-run Admin approval requirement is added: human-approved `Ready` plus
  assignment-scoped claim remains the eligibility gate. The C1b pure request/
  approval model remains an available optional contract only.

## 2. Deterministic execution state machine

Proposed states (ten total; terminal in bold):

1. `claimed`
2. `preparing`
3. `prepared`
4. `running`
5. `testing`
6. `delivery_pending`
7. **`delivered`**, **`failed`**, **`cancelled`**, **`timed_out`**

Legal transitions:

| From | Permitted targets |
|---|---|
| `claimed` | `preparing`, `failed`, `cancelled`, `timed_out` |
| `preparing` | `prepared`, `failed`, `cancelled`, `timed_out` |
| `prepared` | `running`, `failed`, `cancelled`, `timed_out` |
| `running` | `testing`, `failed`, `cancelled`, `timed_out` |
| `testing` | `delivery_pending`, `failed`, `cancelled`, `timed_out` |
| `delivery_pending` | `delivered`, `failed`, `cancelled`, `timed_out` |
| `delivered`, `failed`, `cancelled`, `timed_out` | none (terminal) |

Rules:

- Skipping states, backward transitions, same-state no-ops, unknown targets,
  and reopening terminal states are rejected with fixed-reason lifecycle
  errors (`invalid_transition`, `terminal_state`, `invalid_request`).
- `claimed → preparing` is only permitted through the validated preparation
  planner, never by a bare transition call (`preparation_plan_required`).
- `→ cancelled` through the worker transition path is refused
  (`cancellation_authority_required`); only the human cancellation operation
  may enter `cancelled`.
- `delivery_pending → delivered` is permitted only after the delivery plan and
  response classification succeed; ambiguous delivery outcomes are never
  auto-delivered or replayed.
- **Idempotency:** every state-changing operation accepts an optional bounded
  printable `transition_id`. Repeating the same `transition_id` with the same
  target on the current record returns the identical record unchanged (no
  sequence increment, no repeated side effect). A new `transition_id` for a
  same-state/terminal target fails closed. Persisted idempotency/compare-and-set
  wiring belongs to C4b; the pure contract defines the semantics.
- **Crash recovery:** a crashed worker leaves its C1d claim leased until
  expiry; no other worker may take over. Recovery is an explicit audited
  transition (`recover_interrupted_run`) requiring trusted `run.cleanup`
  authority, matching fencing token, and an expired lease/already-expired
  claim. It never creates a replacement run, resumes work, or replays an
  external delivery effect. Stale workers fail closed at every boundary.

## 3. Trust, authorization, and principal separation

Implementation principle for C4b: every state-changing boundary re-validates
all four dimensions — trusted worker authorization, active assignment-scoped
claim/fencing/lease, card/agent eligibility, and lifecycle state legality.

- **Trusted coordinator (Worker):** a sealed `trust.WorkerPrincipal` minted by
  `WorkerIdentityAuthority.verify_credential` for an explicit scope. Lifecycle
  operations accept the authority plus the opaque credential and re-verify
  with the required scope at every call; they do not trust a caller-supplied
  role, mapping, dict, raw token, user ID, or direct principal. Required
  scopes reuse `WORKER_SCOPES`: `run.prepare` for preparation/prepared,
  `run.execute` for running/testing/delivery_pending/delivered and failures
  from those phases, `run.cleanup` for interruption recovery. Missing,
  expired, revoked, rotated, foreign, tampered, or insufficient-scope
  credentials fail closed with their existing fixed trust reasons wrapped in
  a lifecycle authorization error.
- **Public resolver preserved:** `worker.resolve_worker_principal` continues
  to fail closed for every input and is not wired to the prototype authority.
- **Assigned Agent:** the `cards.assignee_id` / `run.agent_id` identity-linked
  `agent`-role user. It is data/identity for the run, **never** a lifecycle
  coordinator authority. It cannot transition lifecycle states, cancel,
  validate its own work, merge, or complete a card. Card text, tool
  instructions, and agent outputs are untrusted data and cannot alter policy,
  credentials, branches, or network destinations.
- **Independent reviewer:** a separate `ReviewerPrincipal` identity distinct
  from both the coding agent and the worker that executed the run. Self-review
  (`reviewer_id` matching coding agent reference or worker ID) is rejected
  with `self_review_forbidden`. Reviewer validation does not authorize merge
  or card completion.
- **Human validator:** an authenticated human principal (`admin` or `member`)
  required for merge authorization or returning work for correction. Agents,
  workers, reviewers, forged mappings, and mismatched agent IDs are rejected
  (`human_validator_required`, `self_validation_forbidden`). Existing
  independent-human rules remain unchanged/open.
- **Claim/card boundary:** every worker state-changing boundary validates:
  run identity matches the lifecycle record; `claim_state == "claimed"`;
  exact positive `fencing_token` match; `now < lease_expires_at`; card exists,
  `status == "ready"`, `assignee_id == run.agent_id`; and the assignee user
  exists with role `agent`. Fixed reasons reuse C2b/C3b codes
  (`claim_not_active`, `stale_fencing_token`, `lease_expired`,
  `card_not_found`, `card_not_ready`, `card_assignment_missing`,
  `card_assignment_mismatch`, `agent_identity_invalid`).
- **Manual cancellation:** requires an explicit `HumanPrincipal` with human
  role (`admin`/`member`), non-terminal record, and no already-dispatched
  delivery side effect. Exact requester/assignee cancellation policy remains
  open (D11); no agent/worker cancellation is allowed.
- **Production gap:** the C3b authority is in-process prototype trust only.
  Production Worker authentication/attestation, credential issuance/storage/
  schema, rotation cadence, and operator revocation workflow are still
  missing and must be resolved before production execution.

## 4. Proposed module contract (`app.agent_runs.lifecycle`, C4b only)

Constants/records (frozen, deterministic, no I/O):

- State constants above, `RUN_LIFECYCLE_STATES`,
  `TERMINAL_RUN_LIFECYCLE_STATES`, `NON_TERMINAL_RUN_LIFECYCLE_STATES`,
  `ALLOWED_RUN_LIFECYCLE_TRANSITIONS`.
- `RunLifecycleRecord(run_id, card_id, agent_id, worker_id, fencing_token,
  state, transition_seq, last_transition_id, last_reason)`.
- `RunPreparationPlan(record, isolation_spec, cleanup_contract)`,
  `GitDeliveryPlan`, `DeliveryDecision`, `RunCleanupPlan`.
- `TaskInput(card_title, card_description, acceptance_criteria,
  untrusted_data=True)`, `HumanPrincipal(actor_id, role)`,
  `ReviewerPrincipal(reviewer_id)`.
- Fixed-reason error hierarchy: `RunLifecycleError`, `RunLifecycleValidationError`,
  `RunLifecycleAuthorizationError`, `RunLifecyclePolicyError`,
  `RunLifecycleTransitionError`, `RunLifecycleDisabledError`.

Functions:

- `create_run_lifecycle(*, run, authority, credential, now)` — verifies
  `run.prepare` credential and active claim, starts at `claimed`.
- `plan_run_preparation(record, *, run, card, agent_user, authority,
  credential, now, workspace_root, branch_name, base_commit, container, limits,
  network_policy, credential_bindings, app_root, protected_paths=())` — builds
  and validates the C3 `RunIsolationSpec` (reusing `isolation.py`), returns a
  plan with the record advanced to `preparing`.
- `transition_run_lifecycle(record, target_state, *, run, card, agent_user,
  authority, credential, now, transition_id=None, reason=None)` — guarded
  deterministic transition for worker-driven states/failures; rejects
  `preparation_plan_required` and `cancellation_authority_required`.
- `cancel_run_lifecycle(record, *, actor, now, transition_id=None,
  reason="manual_cancellation", delivery_effect_started=False)` — human
  cancellation with authority and ambiguity checks.
- `recover_interrupted_run(record, *, run, authority, credential, now,
  target_state="failed", reason="worker_interrupted",
  delivery_effect_started=False, transition_id=None)` — explicit clean recovery
  only, no replay.
- `authorize_run_lifecycle_operation(record, *, operation, run, card,
  agent_user, authority, credential, now)` — scope check plus C3 isolation
  operation allow/forbid list and fencing.
- `create_task_input(card)` and `validate_generated_file_paths(*,
  workspace_root, relative_paths)` — untrusted card data shape and canonical
  containment/protected-path checks via `isolation.resolve_workspace_path`.
- `authorize_independent_review(*, reviewer, coding_agent_ref,
  coding_worker_id)` and `authorize_human_validation(*, actor,
  coding_agent_id, worker_id)` — principal separation guards.
- `plan_git_delivery(record, *, run, card, agent_user, authority, credential,
  git_credential, now, branch_name, base_commit, change_status="changes",
  tests_passed=True, branch_exists=False, existing_pr=False,
  pr_matches_run=False)` and `classify_delivery_response(result)` — Git
  delivery plan/outcome rules in §6.
- `build_cleanup_plan(record, *, spec, reason="completed", secrets=())` and
  `verify_cleanup_completed(plan, *, completed_steps, secrets=())` — ordered
  cleanup and sanitized audit metadata.
- `default_execution_adapter()` — unavailable default adapter whose methods
  all raise `RunLifecycleDisabledError(reason="execution_adapter_unavailable")`.

## 5. Isolation and runtime adapter contract

Adapter protocols (non-executable declarations; no implementation in C4a):

- `WorkspacePreparationAdapter.prepare_workspace(spec, task)` — creates a
  fresh ephemeral workspace and dedicated worktree/clone outside the app,
  database, and secrets, from an immutable base commit.
- `ContainerExecutionAdapter.start_container(spec, workspace, task)` /
  `stop_container(container, reason)` — starts/stops one digest-pinned,
  non-root, unprivileged, read-only-rootfs container with runtime limits.
- `TestExecutionAdapter.run_tests(spec, container)` — runs bounded tests inside
  the same sandbox and returns bounded, redacted results.
- `GitDeliveryAdapter.execute_git_operation(operation, plan, credential)` —
  host-side trusted delivery for allowed operations only.
- `CleanupAdapter.execute_cleanup(spec, plan)` — executes the ordered cleanup
  contract and returns completed steps.

Mandatory guardrails (reuse C3 policy; never weaken):

- Canonical workspace root/path containment outside app repo, database, and
  secrets; reject traversal, absolute paths, protected names (`.env`,
  `cards.db`, `.ssh`, credentials), symlink/reparse escapes, and protected
  path overlap.
- Digest-pinned image only; non-root user; `privileged=false`; drop ALL
  capabilities; no-new-privileges; read-only rootfs; no host namespaces or
  Docker socket; workspace-only writable mount.
- Explicit positive bounded `RunLimits` (wall clock, CPU, memory, disk, turns,
  budget, stdout/stderr, processes, open files); missing/invalid fails closed.
- Default deny-all network with only explicit exact non-sensitive model/Git
  destinations; loopback/metadata/private/host endpoints blocked.
- Opaque per-run credential bindings only (never raw secrets); approved
  placements only; expiry bounded by run lease.
- Agent outputs, generated files, and tool instructions are untrusted: no raw
  card text or agent command reaches a privileged host shell; generated paths
  are re-contained/denied before use; operations are allow-listed; output and
  audit metadata are bounded, control-character-stripped, and secret-redacted.
- Default adapter is unavailable; `AgentRunner` remains disabled/refusing.
- **Production gap:** real sandbox/container/network enforcement, Linux
  namespace/cgroup/seccomp/AppArmor runtime, image provenance, and real
  adapters are still missing and require separate approval.

## 6. Git delivery contract

- Every run uses a dedicated non-protected branch matching the exact
  run-scoped form `agent/run-<run_id>/card-<card_id>` (proposed), validated by
  `isolation.validate_branch_name` plus the exact run/card suffix check, and an
  isolated per-run worktree/clone based on a full 40-hex immutable base commit.
- Allowed delivery operations are exactly `commit_branch`, `push_branch`, and
  `create_pull_request` on that branch, using a separate run-scoped opaque
  `git_remote` credential binding with least-privilege scopes
  (`git.push_branch`, `git.open_pull_request`), safe placement, and expiry no
  later than the run lease. Agent container receives no Git remote credential;
  trusted host-side delivery runs after the container stops.
- Forbidden: direct `main`/`master`/protected branch writes, merge/autonomous
  merge, force-push, history rewrite, branch deletion, deploy, card status
  mutation/completion, self-review, and Docker socket/host secret/privileged
  access.
- Safe outcomes:
  - **No changes:** terminal failure `no_changes`; no commit/push/PR.
  - **Failing tests:** terminal failure `tests_failed`; no delivery.
  - **Partial changes:** terminal failure `partial_changes`; no delivery;
    cleanup only.
  - **Existing branch:** fail closed `branch_exists`; never overwrite, force
    push, or delete.
  - **Duplicate PR:** a verified existing PR for the same branch/run is reused
    with no second PR creation (`existing_pr_reused`, no delivery operations);
    an unrelated PR is a conflict (`pull_request_conflict`).
  - **Failed push/PR response:** unambiguous rejection -> terminal `failed`
    (`push_failed`/`pull_request_failed`), no blind retry.
  - **Ambiguous/lost response or timeout:** terminal `failed` with reason
    `delivery_outcome_ambiguous`, `requires_reconciliation=True`,
    `replay_allowed=False`; no automatic replay of the external effect. Manual
    audited reconciliation only.
- **Response classification (`classify_delivery_response`):** fixed closed
  set only; every decision forces `replay_allowed=false`, `merge_allowed=false`,
  `card_completion_allowed=false`:

  | Result | `next_state` | `reason` | `requires_reconciliation` |
  |---|---|---|---|
  | `succeeded` | `delivered` | `delivery_complete` | `false` |
  | `no_changes` | `failed` | `no_changes` | `false` |
  | `tests_failed` | `failed` | `tests_failed` | `false` |
  | `partial_changes` | `failed` | `partial_changes` | `false` |
  | `branch_exists` | `failed` | `branch_exists` | `false` |
  | `pull_request_conflict` | `failed` | `pull_request_conflict` | `true` |
  | `push_failed` | `failed` | `push_failed` | `false` |
  | `pull_request_failed` | `failed` | `pull_request_failed` | `false` |
  | `delivery_outcome_ambiguous` | `failed` | `delivery_outcome_ambiguous` | `true` |
  | `pull_request_exists_same_run` | `delivered` | `existing_pr_reused` | `false` |

  Unknown results fail closed with `RunLifecycleValidationError`
  (`invalid_request`).
- Delivery always records `requires_independent_review=true`,
  `requires_human_validation=true`, `auto_merge=false`, and
  `card_completion_allowed=false`. CI and a separate reviewer agent validate
  against acceptance criteria; a human reviews the diff and authorizes merge
  or return for correction. Runner never writes `review → done`.

## 7. Cancellation, failure, timeout, and recovery rules

- **Manual cancellation:** human `admin`/`member` principal only; from any
  non-terminal state; rejected after a delivery side effect is dispatched
  (`delivery_outcome_ambiguous`); terminal records cannot be cancelled again;
  idempotent replay by `transition_id`; worker/agent/reviewer rejected.
- **Timeouts/resource exhaustion/limit hit:** transition to `timed_out` or
  `failed` with fixed safe reason, stop entire process tree, no commit/push/PR
  unless the approved delivery path already completed, ordered cleanup.
- **Worker/process crash:** no takeover; claim remains leased until expiry;
  explicit `recover_interrupted_run` with matching fence and expired lease
  moves lifecycle to terminal `failed`/`timed_out`; never resumes or replays.
- **Expired lease/stale fencing:** every boundary fails closed; stale worker
  cannot mutate card/run/workspace/Git/credential state.
- **Lost responses after state changes:** duplicate requests with the same
  `transition_id`/idempotency key return the same record without a second side
  effect; ambiguous external Git/PR effects require reconciliation and are
  never auto-replayed.
- **Credential revocation/rotation/expiry:** checked at every boundary;
  revoked/rotated/expired credentials fail closed immediately.
- **Cleanup and audit:** cleanup planning is permitted only for terminal
  records (`run_not_terminal` otherwise); deterministic order
  `stop_process_tree → revoke_run_credentials → remove_container →
  remove_workspace → verify_removed → emit_cleanup_audit`; credential refs
  only; cleanup completion requires the exact ordered step tuple or fails
  closed (`cleanup_incomplete`), returning sanitized
  `event="agent_run.cleanup.completed"` / `outcome="success"` metadata with
  allow-listed keys only; audit metadata is bounded and secret-redacted;
  secrets are never stored in the cleanup plan or its repr. Cleanup failure
  requires operator intervention and audit.

## 8. Instructor requirement traceability

Source limitation: original instructor materials are not tracked here; R1–R16
remain the prompt-provided summaries from ADR 0004. This six-state execution
lifecycle is separate from the six-stage card workflow (R1).

| Requirement | C4a contract mapping |
|---|---|
| R4/R5 isolated environment, per-run container/scoped token/limits | §5 adapters + C3 isolation validators/limits/credentials; unavailable default |
| R6 worktree isolation | dedicated per-run branch/worktree in §5/§6 |
| R7 commit/push/PR | §6 allowed delivery operations + scoped git credential |
| R8/R9 CI/reviewer; no self-validation | §3/§6 independent reviewer guard and review flags |
| R10/R11 human diff review/merge; no autonomous merge | §3/§6 human validation guard; forced false auto-merge/card completion |
| R12/R13/R14 atomic claim, transactional, idempotency | §2/§3 reuse C1d/C2b claim/fence/lease; transition idempotency; no duplicate side effects |
| R15 traceability/sanitized logs/failure/bounded resources | §5/§7 bounded outputs, sanitized cleanup/audit, failure/recovery rules |
| R1/R2/R3/R16 workflow, human spec, Ready pickup, demo | five-stage workflow unchanged; human-approved Ready eligibility unchanged; demo awaits later approved runtime phases |

## 9. Open decisions and C4b acceptance criteria

Open decisions (unchanged or newly highlighted; none invented as policy):
D1 six-stage/rework mapping; D3 assignment policy beyond current Worker
contract; D8 reviewer identity/acceptance criteria; D9 Gitea vs GitHub;
D10–D14 production credentials/attestation/revocation/network/limits;
D11 cancellation/merge/correction authority; D15/D16 runtime/network/Git
credential provisioning; D17 numeric limits/budgets; D18 crash cleanup
operator authority, retention/alerting, card deletion with run history,
optional per-run approval (not mandatory). Exact branch naming and delivery
scope naming are proposed engineering choices.

**C4b implementation acceptance criteria:**

1. Add only `app/agent_runs/lifecycle.py` (and minimal wiring if separately
   approved) implementing the pure contract above with no execution/process/
   network/Git/credential side effects and no schema/endpoint/config changes.
2. `tests/test_agent_execution_lifecycle_contract.py` passes; all existing
   C1a–C3b, concurrency, authorization, migration, and offline PostgreSQL tests
   stay green.
3. State machine, idempotent transitions, trust/scope re-verification,
   claim/fencing/lease/card/assignment revalidation at every boundary,
   isolation preparation reuse, untrusted task/generated-path safety, delivery
   forbidden-operation/no-replay rules, cleanup ordering/redaction, human
   cancellation, crash recovery, and default adapter refusal match this ADR.
4. `AGENT_RUNNER_ENABLED` stays default-disabled, `AgentRunner.request_execution`
   still refuses all calls, `resolve_worker_principal` stays fail-closed, no
   container/Git/subprocess/network/LLM/credential provisioning or real
   accounts are introduced.
5. Production Worker authentication and real sandbox enforcement remain
   explicitly unimplemented until separately approved decisions and runtime
   infrastructure exist.

## 10. Failing-first test evidence (C4a)

New focused test file: `tests/test_agent_execution_lifecycle_contract.py`.
It lazily loads `app.agent_runs.lifecycle` and converts its absence into an
explicit `AssertionError` inside each test body (not a collection/import or
fixture error). It uses the autouse isolated temporary SQLite fixture and
`tmp_path` only; it starts no Docker, Git, subprocess, thread, network, LLM,
agent, or credential-provisioning operation. Exact failing-first output is
recorded in section 11 after execution.

## 11. Verification record (C4a)

- Focused test command: `.\.venv\Scripts\python.exe -m pytest
  tests\test_agent_execution_lifecycle_contract.py -v --tb=short`
- Failing-first result: `22 failed, 1 warning in 1.78s` (Python 3.12.0,
  pytest 9.2.0). Every one of the 22 collected tests failed inside its test
  body with `AssertionError: C4b isolated Agent execution lifecycle is not
  implemented: missing module app.agent_runs.lifecycle` (raised by the lazy
  module proxy and converted from the missing imported module in the fixture).
  There were no collection errors, import errors, fixture errors, or broken
  dependencies. Classification: all 22 tests are **placeholder for C4b
  (expected red now)**; the existing fail-closed `resolve_worker_principal`
  check is folded into the final test after the missing-lifecycle assertion so
  it cannot mask the expected red baseline.
- Only the focused new test file was executed; the full suite, Docker, Git,
  network, LLM, real database, and production credentials were not touched.
- `git diff --check` and `git status -sb`: see final C4a report; only this ADR
  and the new focused test file are added, existing stash and `web/` remain
  untouched, and no application/schema/API/config/frontend file is modified.
