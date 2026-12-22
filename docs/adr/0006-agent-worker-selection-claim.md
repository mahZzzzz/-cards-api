# ADR 0006: Agent Worker selection and claiming contract (C2a)

- **Status:** Specification and failing-first test contract only. **No worker,
  selection query, identity resolver, endpoint, schema/migration, execution,
  scheduler, or background loop is implemented by C2a.**
- **Date:** 2026-12-23
- **Branch:** `feature/agent-runner` (HEAD `3eba7ea`)
- **Scope:** Define the non-executable Agent Worker boundary above the existing
  C1d persistence/claim slice: worker identity, eligibility, deterministic
  candidate selection, atomic claiming, failure/race behavior, C1d gap analysis,
  and C2b implementation scope.
- **Related:** `docs/adr/0002-agent-runner-contract.md`,
  `docs/adr/0003-agent-runner-policy-decision-review.md`,
  `docs/adr/0004-agent-runner-requirements-traceability.md`,
  `docs/adr/0005-agent-run-persistence-claim.md`, `app/agent_runs/service.py`,
  `app/agent_runs/repository.py`, `app/agent_runner.py`, `app/auth.py`,
  `app/models.py`, `app/cards/repository.py`, `app/cards/service.py`,
  `tests/test_agent_worker_contract.py` (new).

## 1. Context and non-goals

C1d implemented the minimal non-executable run/claim persistence slice:
`claim_agent_run()` atomically inserts one `agent_runs` row with a fencing
token, lease, idempotency key, and sanitized `agent_run_events` row, while
leaving the card and the five-stage workflow unchanged. It is a persistence
primitive, not a worker contract.

C2a records the boundary a future Worker must cross before it may call that
primitive:

1. **Candidate selection** — read-only, deterministic, bounded discovery of
   eligible `Ready` cards.
2. **Eligibility validation** — assignment-scoped checks revalidated atomically
   at claim time.
3. **Atomic claiming** — one winner per card, using the C1d transaction and
   unique-constraint backstops.
4. **Worker identity/authorization** — a service/worker principal distinct from
   the card's agent, failing closed until real worker authentication exists.
5. **Future dispatch/execution** — explicitly out of scope; `AgentRunner`
   continues to refuse execution unconditionally.

C2a adds no application code, schema, migration, endpoint, frontend change,
configuration, worker process, queue, scheduler, polling loop, subprocess,
container, Git operation, network/LLM call, or credential/account. The card
workflow and API authorization are untouched. Only this ADR and
`tests/test_agent_worker_contract.py` are added.

## 2. Worker contract surface (proposed module `app.agent_runs.worker`)

The contract lives outside the existing C1d service so its stricter eligibility
and identity rules do not silently change documented C1d behavior. No module is
created in C2a; the focused tests fail explicitly because
`app.agent_runs.worker` is absent.

### 2.1 Records, constants, and errors

- `WorkerPrincipal` — frozen record with `worker_id` (non-empty bounded string).
  It represents an authenticated **worker/service** identity, never a card
  agent and never a `users` row.
- `ReadyCandidate` — frozen record with `card_id` and `agent_id` (the card's
  identity-linked assignee).
- Claim results reuse the C1d `AgentRunClaim` (`run: AgentRunRecord`,
  `created: bool`) contract or expose the same two attributes.
- `DEFAULT_CANDIDATE_LIMIT = 20` and `MAX_CANDIDATE_LIMIT = 100` are the
  proposed bounded selection values; they are constants of the non-executable
  contract, not runtime configuration added by C2a.
- Errors (all sanitized; never raw SQL/driver text or credential values):
  - `AgentWorkerError` — base.
  - `AgentWorkerValidationError` — malformed limit/IDs/key/timestamps/inputs;
    reason `invalid_request`.
  - `AgentWorkerIdentityUnavailableError` — worker principal cannot currently
    be established; reason `worker_identity_unavailable`.
  - `AgentWorkerAuthorizationError` — caller is not an authenticated worker
    principal; reason `worker_forbidden`.
  - `AgentWorkerCardEligibilityError` — fixed reasons:
    `card_not_found`, `card_not_ready`, `card_assignment_missing`,
    `card_assignment_mismatch`, `agent_identity_invalid`.
  - `AgentWorkerClaimConflictError` — an active claim already exists; reason
    `active_run_exists`, carries `active_run_id` and `card_id`.
  - `AgentWorkerRecoveryRequiredError(AgentWorkerClaimConflictError)` — active
    claim lease is expired; reason `stale_claim_recovery_required`, carries
    `active_run_id`; never auto-takes over.
  - `AgentWorkerIdempotencyConflictError` — key bound to a different
    `(card_id, agent_id, requested_by)` fingerprint; reason
    `idempotency_key_conflict`.

### 2.2 Functions

```python
resolve_worker_principal(*, credential) -> WorkerPrincipal

select_ready_candidates(
    *,
    worker: WorkerPrincipal,
    limit: int = DEFAULT_CANDIDATE_LIMIT,
) -> list[ReadyCandidate]

claim_worker_card(
    *,
    worker: WorkerPrincipal,
    card_id: int,
    agent_id: int,
    requested_by: int,
    idempotency_key: str,
    now: int,
    lease_expires_at: int,
) -> AgentRunClaim
```

## 3. Worker identity and authorization assumptions

Two identities are distinct and must not be conflated:

- **WorkerPrincipal** is the authenticated Worker service/process identity.
- **`agent_id`** is the card's assigned agent: an existing `users` row whose
  role is `agent` and whose ID equals `cards.assignee_id`.

The Worker must never treat a caller-supplied role, user ID, raw bearer token,
session token, or plain mapping as proof of either identity. In particular:

- `claim_worker_card` requires both an authenticated `WorkerPrincipal` and the
  card's assigned `agent_id`; supplying one does not imply the other.
- An ordinary human (`admin`/`member`) or an `agent` account cannot call worker
  selection/claiming. `select_ready_candidates` and `claim_worker_card` reject
  any non-`WorkerPrincipal` worker argument with
  `AgentWorkerAuthorizationError(worker_forbidden)` before reading or writing
  run data.
- `resolve_worker_principal` **fails closed in C2a**: no approved service
  authentication mechanism (signed service token, mTLS, loopback socket
  credential, etc.), storage, rotation, or revocation exists yet. Every
  supplied credential — absent, raw string tokens, forged dicts with
  `role: agent/member/admin/worker`, or user IDs — raises
  `AgentWorkerIdentityUnavailableError(worker_identity_unavailable)` without
  creating users, sessions, or credentials.
- Direct construction of `WorkerPrincipal` is an in-process composition/test
  seam only. It must never be populated from request JSON, headers, query
  parameters, or an API route, and no HTTP surface for worker selection or
  claiming is added.
- No default privileged credentials, shared admin/agent tokens, fabricated
  worker accounts, or automatic agent provisioning are introduced. Real
  worker authentication/authorization is an explicit prerequisite before a
  production worker may use this contract.
- Claiming is a reservation only and grants no execution permission.
  `AgentRunner.request_execution` remains disabled and refuses every call.

Requester assumptions: `requested_by` is the authenticated actor ID carried
into the run/audit record (FK-backed to `users` by C1d). In a future API/service
boundary it must come from the authenticated context, never from an
unauthenticated caller claim. No implicit per-run admin approval is required or
invented: human approval of `spec -> ready` (which agents are denied) is the
documented eligibility gate.

## 4. Eligibility and candidate-selection contract

### 4.1 Eligibility predicate

A card is worker-eligible only when all of the following hold:

1. The card exists.
2. `cards.status == "ready"` (human-approved Ready; the existing five-stage
   workflow is unchanged).
3. `cards.assignee_id` is non-null and equals the target `agent_id`.
4. `assignee_id` references an existing `users` row with role `agent`.
5. There is no active `agent_runs` row (`claim_state == 'claimed'`) for the
   card — including a lease-expired claim, which remains an active blocker
   until explicit audited recovery.

The legacy free-text `assignee` label is never used for worker eligibility or
authorization. An unassigned card, a card assigned to a human, or an agent-role
user whose role was changed is ineligible. No worker or agent identity is
created implicitly.

### 4.2 Deterministic, bounded selection

`select_ready_candidates(worker, limit=...)`:

- Validates the worker principal first; unauthorized callers get
  `AgentWorkerAuthorizationError(worker_forbidden)`.
- Accepts `limit` only as a real integer (`bool` rejected) with
  `1 <= limit <= MAX_CANDIDATE_LIMIT`; invalid values raise
  `AgentWorkerValidationError`. Absent `limit` uses `DEFAULT_CANDIDATE_LIMIT`.
- Applies the eligibility predicate and returns at most `limit` candidates
  ordered by `card_id` ascending (stable tie-breaker).
- Is strictly **read-only**: no run/event/counter/session/user writes and no
  card-status mutation. Concurrent selectors see deterministic, independent
  results for an unchanged database.
- Returns an empty list for an empty eligible queue, with no writes.
- Does not scan unboundedly, page in a loop, or busy-poll. The SQL/query layer
  must apply the eligibility filter and `LIMIT` bound. No selection loop,
  timer, background task, or polling cadence is part of this contract.
- Selection is a non-transactional advisory snapshot. A selected card can be
  reassigned, moved out of Ready, or claimed before the worker attempts the
  claim; the claim path revalidates everything atomically.

## 5. Atomic worker claiming contract

`claim_worker_card` performs, in order:

1. Worker authorization — reject non-`WorkerPrincipal` before any DB access
   (`AgentWorkerAuthorizationError(worker_forbidden)`).
2. Input validation — positive integer IDs, valid idempotency key, non-negative
   `now`, and `lease_expires_at > now` (same bounds as C1d; invalid inputs
   produce no writes).
3. One write transaction that shares the C1d persistence/constraint design
   (`BEGIN IMMEDIATE` on SQLite; card-row locking/conditional atomic statement
   on PostgreSQL):
   - Confirm card existence.
   - Check existing run by globally unique `idempotency_key`:
     - exact `(card_id, agent_id, requested_by)` fingerprint: return the same
       run (`created=False`) without changing lease, fencing token, heartbeat,
       timestamps, or card state, appending only the sanitized replay audit
       record; this is safe even when the card has since left `Ready` or been
       reassigned (lost-response retry);
     - different fingerprint: raise idempotency conflict, rollback, no writes.
   - For a new run, revalidate the full eligibility predicate **inside the same
     transaction**: card `status == 'ready'`, `assignee_id` present and equal
     to `agent_id`, agent user exists with role `agent`, and no active claimed
     run. Failures map to `AgentWorkerCardEligibilityError` with fixed reasons
     (missing assignment: `card_assignment_missing`; reassigned/mismatch:
     `card_assignment_mismatch`; non-agent/missing agent identity:
     `agent_identity_invalid`; stale status: `card_not_ready`) and roll back.
   - Check active claim for the card:
     - active with `now < lease_expires_at` ->
       `AgentWorkerClaimConflictError(active_run_exists, active_run_id=...)`;
     - active with `now >= lease_expires_at` ->
       `AgentWorkerRecoveryRequiredError(stale_claim_recovery_required,
       active_run_id=...)`; never auto-release, auto-expire, or take over.
   - Allocate run ID, monotonic fencing token, and event ID; insert one
     `agent_runs` row (`claim_state='claimed'`, `heartbeat_at=now`,
     `lease_expires_at`) and one sanitized accepted audit event in that same
     transaction; commit and return `created=True`.
4. Any failure rolls back all run/event/counter/fencing writes. Database-level
   unique constraints (unique idempotency key; partial unique active claim per
   card) remain the final backstop; unique races are translated to deterministic
   conflicts/replays, never raw driver errors.

Claiming never mutates card status, never writes `in_progress`, never starts a
process, and never authorizes execution. C1d's `fencing_token` remains the
ownership fence; no heartbeat-renewal or takeover worker is implemented.

## 6. Failure, race, and lifecycle rules

| Scenario | Required Worker behavior |
|---|---|
| Duplicate attempt, same idempotency key and fingerprint | Return existing run with `created=False`; no new run, lease, fencing token, or card change. |
| Duplicate key, different card/agent/requester | `AgentWorkerIdempotencyConflictError`; no mutation. |
| Lost response after commit | Caller retries with same key; exact replay returns the committed run without duplicate execution potential. |
| Competing workers, different keys | Exactly one winner; every loser gets `AgentWorkerClaimConflictError` naming the winner's `active_run_id`; only one active row exists. |
| Competing active claim, unexpired lease | Deterministic conflict identifying the active run; card remains Ready and untouched. |
| Expired/stale claim | Selection excludes the card; new claim returns `AgentWorkerRecoveryRequiredError`; never auto-taken over. Only explicit audited `recover_stale_claim` with matching fencing token can expire it. |
| Missing assignment / legacy free-text only | Ineligible: omitted from selection; claim rejected (`card_assignment_missing`), no rows. |
| Reassigned after selection | Claim revalidates atomically and rejects (`card_assignment_mismatch`) with no rows or card change; later claim by the new assigned agent succeeds. |
| Missing or non-agent assignee/claimant | Omitted from selection; claim rejected (`agent_identity_invalid`); no implicit user/credential creation. |
| Mid-transaction database failure | Full rollback of run, event, ID, and fencing allocation; a later retry may create a fresh run if nothing was committed. |
| Worker shutdown before execution | Worker must stop selecting/claiming immediately. An existing unexecuted claim is not executed, released, deleted, or marked complete by shutdown; it remains `claimed` until lease expiry and explicit audited recovery. No duplicate or auto-takeover occurs. |
| Future dispatch/execution | Out of scope. No dispatch occurs; claims are inert records and `AgentRunner` continues to refuse execution. |

## 7. Separation of concerns

- **Selection:** `select_ready_candidates` — read-only filtered, ordered,
  bounded list of `(card_id, agent_id)` candidates.
- **Eligibility validation:** pure/shared predicate applied by selection and
  atomically re-applied by claiming; enforces Ready + assignment + agent role +
  no active claim.
- **Atomic claiming:** `claim_worker_card` — worker authorization, transaction,
  idempotency, conflict/recovery semantics, persistence through the C1d
  schema/repository primitives.
- **Future dispatch/execution:** a separate, later, explicitly approved phase.
  It would consume a claimed run using the fencing token and must not be mixed
  into selection/claim code.

The proposed Worker module must remain non-executable: tests parse its source
and reject imports of process/thread/network/Git/async/time primitives
(`subprocess`, `multiprocessing`, `threading`, `concurrent`, `asyncio`,
`signal`, `socket`, `http`, `urllib`, `requests`, `httpx`, `git`, `time`).

## 8. C1d gap analysis (no C1d behavior changed by C2a)

Reviewing `app/agent_runs/service.py` against this contract found these gaps
that a Worker must close or wrap, without silently changing C1d's existing
contract/tests:

1. **No assignment scoping in C1d.** `claim_agent_run` validates Ready status
   and that `agent_id` is an existing `agent` role, but never checks
   `cards.assignee_id == agent_id`; unassigned Ready cards currently claim
   successfully and existing tests rely on that. This is the documented open
   D3/P1 decision from ADR 0005. C2a resolves it only in the proposed Worker
   path; `claim_agent_run` must keep its current behavior for existing callers
   unless a separate approved change updates it.
2. **Caller-supplied IDs are trusted.** C1d accepts any caller-provided
   `agent_id`/`requested_by` satisfying types/FKs; it has no authenticated
   worker/service identity and no distinction between worker principal and
   card agent.
3. **No candidate selection API.** No read-only bounded query or ordering
   contract exists; C1d only reads one run by idempotency key or lists runs.
4. **Atomicity seam for assignment.** Checking assignment in a Worker wrapper
   outside `claim_agent_run`'s transaction would be a TOCTOU race with
   reassignment. C2b must place the assignment/role/ready revalidation inside
   the same transaction (e.g., an approved optional predicate/seam added to the
   C1d claim path or a worker claim transaction that reuses
   `app.agent_runs.repository` primitives) without weakening the C1d contract.
5. **Unique-race conflict may lack the winner ID.** C1d's second-attempt unique
   race fallback raises conflict with `active_run_id=None`. The Worker contract
   requires every active conflict to identify the winner; C2b must resolve the
   active run after rollback (or harden the conflict path under approval).
6. **Expired-claim recovery authority is shape-only.** `recover_stale_claim`
   validates actor shape and fencing token, not authorization; it does not
   establish an operational recovery authority. Worker shutdown cannot use it
   to release an unexecuted claim without expiry/fence validation.
7. **Worker authentication is absent.** `resolve_worker_principal` fails closed
   until an approved service identity mechanism exists; C2b must not invent
   credentials or accounts to make it pass.

These gaps do not break existing C1a/C1b/C1d behavior; they define what C2b
must address before any production Worker use.

## 9. Failing-first test evidence

New file `tests/test_agent_worker_contract.py` uses only the autouse isolated
temporary SQLite fixture from `tests/conftest.py`; it never touches real
`cards.db`, `.env`, PostgreSQL, network, Git, credentials, or the `web/` tree.
It loads `app.agent_runs.worker` lazily and converts its absence into an
explicit missing-contract `AssertionError` inside test bodies (not collection,
import, or fixture errors).

Coverage: positive filtering/ordering and active-claim exclusion; bounded
default/limits and invalid limit rejection; empty queue read-only behavior;
concurrent read-only deterministic selection; fail-closed worker identity and
impersonation rejection without user/session/run writes; claim persistence and
lost-response replay; competing claim identifying active run; assignment
revalidation after selection; missing/non-agent assignment rejection; six-way
concurrent claim producing exactly one winner; expired-lease no-auto-takeover;
forced trigger failure rolling back all writes and IDs; and AST import
guardrails.

Command:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_agent_worker_contract.py -v --tb=short
```

Observed C2a failing-before result against HEAD `3eba7ea`:

```text
collected 14 items
...
======================== 14 failed, 1 warning in 5.40s ========================
```

All 14 failures are the explicit assertion:

```text
AssertionError: C2a Agent Worker selection/claiming contract is not implemented: missing module app.agent_runs.worker
```

raised from `_MissingWorkerContract.__getattr__` inside each test (including
both parametrized eligibility cases). No failure is a collection/import error,
broken fixture, invalid SQL, or data-setup mistake. The single warning is the
pre-existing PyMuPDF `fitz` deprecation warning.

## 10. Proposed C2b implementation scope and acceptance criteria

**Implementation scope (after approval):**

1. Add non-executable `app/agent_runs/worker.py` implementing the contract
   above: `WorkerPrincipal`, `ReadyCandidate`, constants, errors, fail-closed
   `resolve_worker_principal`, read-only bounded `select_ready_candidates`, and
   transactional `claim_worker_card` with atomic eligibility revalidation.
2. Make the minimal approved atomicity seam needed in the C1d claim path or
   worker-local transaction using `app/agent_runs/repository.py`; preserve
   existing `claim_agent_run` behavior and tests, and surface the winning
   `active_run_id` deterministically on conflicts. No schema or migration
   change is expected; if one is needed, stop for review.
3. Keep `resolve_worker_principal` fail-closed unless/until a real worker
   service authentication/authorization design is separately approved and
   implemented; no default credentials, tokens, or accounts. Worker operations
   are not exposed through any HTTP route/frontend.
4. Keep `AgentRunner.request_execution` disabled/refusing; add no worker
   process, loop, scheduler, queue, busy polling, dispatch, execution,
   subprocess, container, Git, network/LLM call, or card/workflow change.
   Emit only sanitized fixed-reason audit metadata for Worker denials if
   logging is added; never log credentials, card content, or keys.
5. Make `tests/test_agent_worker_contract.py` pass and keep all existing C1a,
   C1b, C1d, concurrency, auth/role, schema/migration, and offline PostgreSQL
   tests green.

**Acceptance criteria:** all focused tests pass; assignment/role/Ready/no-active
checks are revalidated inside the claim transaction; concurrent claims yield
exactly one winner and deterministic conflicts with the active run ID;
idempotent replay/lost-response, stale no-takeover, missing/reassigned agent,
and forced-failure rollback behaviors match the table above; identity fails
closed with no impersonation or account creation; the Worker module contains no
execution/polling imports or side effects; and no existing API, workflow,
security header, audit event, schema, or disabled execution boundary regresses.

**Production readiness gate:** this contract is not a production worker.
Real worker authentication/authorization (D10/worker service identity),
explicit dispatch/execution design, and human approval of D3 assignment policy
remain prerequisites before any production Worker may consume cards.
