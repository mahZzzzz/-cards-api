# ADR 0012: Worker trust and runtime isolation readiness review (C8a)

- **Status:** C8a readiness review and failing-first contract, followed by the
  approved C8b implementation of the pure Worker credential admission boundary
  in `app/agent_runs/worker.py` (see section 7). **No production credential
  issuance/provisioning, trust anchor, Worker runtime, executor, dispatcher,
  container, network policy enforcement, Git operation, schema/migration, API,
  frontend, or configuration is implemented or active.**
  `AGENT_RUNNER_ENABLED` remains default-disabled and
  `worker.resolve_worker_principal` remains fail-closed.
- **Date:** 2026-12-30
- **Branch:** `feature/agent-runner` (review baseline HEAD `3421ead`)
- **Scope:** Map the implemented and missing Worker trust/runtime boundaries,
  review the threat model across identity through execution, select the one
  smallest next Worker-identity security boundary (C8b), and add focused,
  deterministic, non-executable failing-first tests for that boundary.
- **Allowed changes:** This document and
  `tests/test_agent_worker_trust_boundary.py` only.
- **Related:** `AGENTS.md`, `architecture.md`,
  `docs/adr/0006-agent-worker-selection-claim.md`,
  `docs/adr/0007-agent-worker-trust-isolation.md`,
  `docs/adr/0008-agent-execution-lifecycle-contract.md`,
  `docs/adr/0009-agent-execution-lifecycle-persistence.md`,
  `docs/adr/0010-agent-operation-intent-reconciliation.md`,
  `docs/adr/0011-agent-operation-intent-schema-hardening.md`,
  `app/agent_runs/{trust,worker,isolation,lifecycle,lifecycle_persistence,operation_intent}.py`,
  `app/agent_runner.py`, `app/auth.py`, `app/security_logging.py`,
  `tests/test_agent_worker_contract.py`,
  `tests/test_agent_worker_isolation_contract.py`,
  `tests/test_agent_authorization.py`, `tests/test_agent_runner_safety.py`.

## 1. Executive summary

The repository has a substantial **contract and validation layer** for Worker
trust and isolation, but no production Worker runtime or production trust
anchor. The main implemented protections are:

- Human authentication/authorization and role-aware card-transition rules.
- Identity-linked card assignment and transactional Worker claim/lease
  coordination against isolated SQLite/PostgreSQL-compatible persistence.
- A prototype in-process `WorkerIdentityAuthority` that issues, verifies,
  expires, revokes, and rotates short-lived scoped credentials and mints a
  sealed `trust.WorkerPrincipal`.
- Independent credential verification at the lifecycle, lifecycle-persistence,
  and operation-intent boundaries, plus fencing/card/agent/worker binding
  checks.
- Pure isolation policy validation and a disabled-by-default Agent Runner that
  refuses every execution request.
- Sanitized `cards.security` audit events and secret-redacting error/repr
  contracts.

The most important next gap is **not** another policy constant or an executor.
It is that Worker selection/claim still accepts a directly constructible
in-process `worker.WorkerPrincipal`, while the sealed `trust.WorkerPrincipal`
produced by credential verification is not exposed through a single Worker
admission boundary. Selection/claim have no public route today, so the direct
principal is an in-process composition/test seam rather than an external auth
path. Before any future external selection, claim, or execution capability is
introduced, there must be one fail-closed admission function that turns a
presented credential into a verified Worker principal using an explicitly
supplied authority.

**Selected C8b boundary:** `app.agent_runs.worker.admit_worker_credential`, a
pure verification/admission boundary that accepts only an explicit
`trust.WorkerIdentityAuthority` and a presented credential, requires an exact
known Worker scope, optionally binds the verified Worker identity to an
expected worker ID, and returns only a sealed `trust.WorkerPrincipal` or raises
a sanitized failure. It performs no issuance, provisioning, execution,
database write, network call, or route handling.

This ADR is a review and contract, not an implementation or a production
security guarantee. No real Worker account, credential, trust anchor, or
production secret is created by C8a.

## 2. Trust-boundary map

### 2.1 Implemented or enforced behavior

| Boundary | Current behavior | Evidence and limits |
| --- | --- | --- |
| Human authentication and authorization | Opaque hashed bearer sessions, scrypt password hashing, admin/member/agent roles; agent denied `spec -> ready` and `review -> done` with `403` and no write; no `/users` route and no username picker. | `app/auth.py`, `app/main.py`, `app/models.py`, `tests/test_agent_authorization.py`, `tests/test_agent_role.py`. Agents remain members for other surfaces; agent ownership/assignment scoping is an open instructor decision. No real agent accounts are provisioned outside isolated tests. |
| Agent identity and card assignment | Cards have identity-linked `assignee_id` alongside legacy free-text `assignee`; claim requires Ready status, matching identity-linked assignee, and an existing `agent`-role user. | `app/agent_runs/worker.py`, `app/agent_runs/repository.py`, `database.py`, `tests/test_agent_worker_contract.py`. Legacy text is not used for Worker eligibility. |
| Worker selection and claim | Deterministic bounded Ready-card selection; atomic claim inserts run plus audit event; revalidates card/assignment/agent/active claim inside the write transaction; idempotency key/fingerprint replay; expired lease requires explicit recovery. | `app/agent_runs/worker.py`, `app/agent_runs/service.py`, `app/agent_runs/repository.py`. Selection/claim accept a plain `worker.WorkerPrincipal` test/composition seam; no HTTP route exists. |
| Worker principal authorization | `worker.py` requires exact `worker.WorkerPrincipal` type for selection and claim and rejects non-principals before database access on claim. `trust.py` forbids direct construction of sealed `trust.WorkerPrincipal` and gives it no role/user/admin fields. | Split model: plain in-process `worker.WorkerPrincipal` vs sealed `trust.WorkerPrincipal`. Lifecycle/isolation/persistence/intent use the sealed type; selection/claim still use the plain seam. |
| Prototype Worker credential verification | `WorkerIdentityAuthority` explicitly configured with `max_ttl_seconds`; issues opaque short-lived credentials with credential ID, authority ID, worker ID, scopes, generation, timestamps; stores only SHA-256 secret digests in memory; verifies exact type, authority ID, secret digest, revocation, expiry, not-before, and required scope; rotation revokes old and increments generation. | `app/agent_runs/trust.py`, `tests/test_agent_worker_isolation_contract.py`. In-memory prototype only; no persistence, production issuance, bootstrap/attestation, HTTP endpoint, default account/secret, or environment credential. |
| Credential checks at execution-lifecycle boundaries | Lifecycle, lifecycle persistence, and operation intent independently require exact `WorkerIdentityAuthority`, known scope, `verify_credential`, exact sealed principal type, scope membership, and stored Worker-ID match. | `app/agent_runs/lifecycle.py`, `lifecycle_persistence.py`, `operation_intent.py`; covered by lifecycle/operation-intent tests. No executor or dispatcher exists. |
| Run fencing, lease and card boundary | Fencing requires active `claimed` state, matching positive fencing token, and unexpired lease; lifecycle checks record/run/card/agent identity. Lifecycle persistence uses CAS/version/sequence and append-only transition events. | `app/agent_runs/isolation.py:check_run_fencing`, `lifecycle.py`, `lifecycle_persistence.py`, `tests/test_agent_worker_contract.py`, `tests/test_agent_execution_lifecycle_persistence.py`. No heartbeat/renewal runtime or live process takeover exists. |
| Lifecycle, persistence, intent reconciliation | Deterministic lifecycle transitions; SQLite/PostgreSQL-compatible persistence with idempotency and optimistic concurrency; operation intents with fingerprinted requests, sealed reconciliation evidence, ambiguity blocking, and no auto-replay of an ambiguous external effect. | `app/agent_runs/lifecycle.py`, `lifecycle_persistence.py`, `operation_intent.py`, `tests/test_agent_execution_lifecycle_contract.py`, `tests/test_agent_operation_intent_*.py`. No real external observer/evidence producer, dispatcher, or executor is implemented. |
| Runner safety | Runner is disabled unless explicitly configured truthy; every `request_execution` refuses before side effects with sanitized denial audit; no execution adapter is available. | `app/agent_runner.py`, `tests/test_agent_runner_safety.py`, `tests/test_agent_runner_lifecycle.py`. A truthy flag still refuses because no executor exists. |
| Audit and sanitization | `cards.security` emits structured payloads with bounded/control-character-cleaned fields; trust credentials redact secrets in repr and errors; output/audit policy redacts/limits untrusted content. | `app/security_logging.py`, `app/agent_runs/trust.py`, `app/agent_runs/isolation.py`. Audit retention/shipping/tamper resistance/alerting are not implemented. |

### 2.2 Pure policy and validation contracts (not runtime enforcement)

- `app/agent_runs/trust.py`: credential issue/verify/revoke/rotate logic and
  sealed principal minting, implemented in memory. It is a prototype trust
  policy boundary, not a production authentication service.
- `app/agent_runs/isolation.py`: workspace root/path/traversal/symlink policy,
  mandatory guardrails, container hardening and host-mount checks, resource
  limit shape validation, branch/operation/branch-name rules, network
  deny-all and allow-list/sensitive-target checks, credential binding
  placement/scope checks, output/audit sanitization, fencing check, cleanup
  plan validation. These functions validate policy objects only; they do not
  create a container, mount files, modify a filesystem, apply seccomp/AppArmor,
  configure a firewall, or run Git.
- `app/agent_runs/lifecycle.py`: pure transition and authorization rules,
  preparation-plan validation, cancellation/recovery/delivery/cleanup planning.
  It does not execute any step.
- `app/agent_runs/operation_intent.py`: pure validation, canonical
  fingerprints, sealed reconciliation evidence verification, and SQLite/
  PostgreSQL persistence for intents/outcomes. It does not perform the
  external operation it records.
- `app/agent_runner.py`: configuration parsing and refusal boundary only.

### 2.3 Test doubles, simulations and composition seams

- `WorkerIdentityAuthority` and `WorkerCredential` are an in-process
  simulation of a future service credential authority. Rotation/revocation
  state is in memory and disappears on restart; it does not span processes or
  Workers.
- `worker.WorkerPrincipal` is a plain frozen dataclass accepted by selection/
  claim as an in-process composition and test seam. It is not an external
  authentication result and carries no credential validity evidence.
- `lifecycle.HumanPrincipal` / `ReviewerPrincipal` and operation-intent
  reconciliation authorities are contract inputs. Persistence/intent code
  validates human role where a database is available and uses sealed evidence
  for reconciliation; they are not production SSO/attestation.
- `AgentRunner` denial tests and the unavailable execution adapter are
  simulations of a safe refusal boundary, not a sandbox.
- Legacy `worker.WorkerPrincipal` direct construction is intentionally pinned
  by existing C2 tests. It must never be exposed by a route or accepted from
  request data.

### 2.4 Missing runtime mechanisms and prerequisites

- Production Worker authentication/trust anchor (D13): issuance authority
  location/ownership, bootstrap attestation or operator provisioning,
  credential storage/schema/migration, transport security, and an explicit
  decision to replace the in-memory prototype.
- Production credential lifecycle operations (D14): final scope names, TTL/
  rotation intervals, revocation operator/API, incident bulk-revocation and
  propagation, clock source/tolerance, audit retention/shipping/alerting.
- Worker admission integration: no shared admission function currently links
  credential verification to Worker selection/claim/execution entry points.
- Real execution isolation (D15): container runtime, image provenance/digest
  pinning, Linux namespaces/cgroups/seccomp/AppArmor/rootless or non-root
  execution, standalone worktree/clone management, safe symlink/host-mount
  enforcement, deterministic cleanup and partial-failure recovery.
- Network enforcement and per-run credentials (D16): actual deny-all network
  namespace/firewall/proxy/DNS enforcement, approved exact destinations, secret
  manager/injection path, and protection from host metadata/loopback/LAN
  access.
- Numeric resource/quota enforcement (D17): CPU/memory/disk/PID/open-file/
  output/wall-clock/concurrency limits and per-agent/user quotas.
- Runtime lifecycle/product ownership (D18): heartbeat/renewal, live process
  termination, human cancellation execution, crash recovery operator,
  independent reviewer identity, delivery/merge authority, and incident
  ownership.

## 3. Threat model summary

| Threat | Current mitigations | Residual risk / missing mechanism |
| --- | --- | --- |
| Spoofed Worker identity from request/card/header/query data or role strings | No Worker HTTP route exists; trust verifies only exact `WorkerCredential`; direct construction of sealed `trust.WorkerPrincipal` fails; `worker.resolve_worker_principal` rejects all supplied shapes; selection/claim reject non-principal callers. | Plain `worker.WorkerPrincipal` is directly constructible in-process and selection/claim do not verify a credential. External admission must be mandatory before any route/runtime is added. Same-process malicious code remains in the TCB. |
| User bearer token or agent-role account reused as Worker credential | Worker trust accepts only `WorkerCredential` objects from its own authority; human sessions are separate opaque tokens in `sessions`; lifecycle/worker tests reject raw tokens/dicts/role shapes. | Future HTTP admission must not confuse `Authorization` session tokens with Worker credentials; transport/audience binding is unimplemented. |
| Replay, replay after expiry/rotation, revoked credential, tampered or foreign-authority credential | Constant-time authority-ID and digest checks; unknown/tampered/foreign credentials rejected; `now >= expires_at` and `now < issued_at`; explicit revocation; rotation revokes old and increments generation; audit reasons fixed. | In-memory only, lost on restart; no distributed revocation store; a valid bearer credential can be replayed within its TTL because there is no nonce/single-use/audience/request binding; no production revocation propagation. |
| Cross-run or cross-card authorization confusion | Claim revalidates card/assignment/agent and idempotency fingerprint; lifecycle verifies stored Worker ID and run/card/agent identity; operation intent binds run/lifecycle/card; fencing checks lease/token. | No route/session context ties a credential to a specific run/card/audience before execution. Worker admission should bind expected Worker ID; run/card binding must be enforced at the future external boundary and is tested in existing claim/lifecycle contracts. |
| Workspace escape, path traversal, symlink escape, host mounts | Pure isolation policy requires workspace root outside protected/app paths, validates relative paths and resolved symlink containment, forbids host secret mounts/socket and unsafe mounts. | No real filesystem materialization or mount namespace; TOCTOU/symlink races, host mount enforcement, worktree cleanup, and container runtime enforcement are missing. |
| Unauthorized network egress | Isolation policy defaults deny-all, allows only explicit exact non-sensitive destinations, blocks loopback/private/link-local/metadata/host names and IP ranges. | No network namespace/firewall/DNS/proxy enforcement; no per-run credential binding implementation; egress still possible if a future runtime ignores policy. |
| Privileged container or unsafe runtime defaults | Policy rejects root/privileged containers, mutable/`:latest` images, Docker socket, host namespaces/secret mounts, and requires no-new-privileges/dropped capabilities. | Validation is not a runtime guarantee; no container engine, image verification, Linux hardening profile, or deployment default exists yet. |
| Resource exhaustion (CPU/memory/disk/PID/output/turns/budget/concurrency) | Limit shapes and bounds are validated; output size is bounded; cleanup plan has ordered steps. | Numeric defaults/maxima and actual cgroup/process/filesystem/quota enforcement are not implemented; no worker loop or concurrency controller exists. |
| Secret leakage into logs, errors, env, artifacts, or credentials | Secret redacted in `WorkerCredential` repr; authority stores only digests; security logging whitelists/bounds/cleans fields; trust/worker/lifecycle assertions check secrets are absent from messages; output redaction policy exists. | No secret manager or environment sanitization for a Worker process; no artifact scanning/encryption; log shipping/retention controls pending; request bodies/raw exceptions must remain excluded by future routes. |
| Stale leases, fencing bypass, duplicate execution | Claim allocates fencing token and lease; active duplicate claim rejected; expired lease requires explicit recovery; fencing check rejects stale token/expired lease/non-claimed state; lifecycle persistence uses CAS/idempotency; operation intent fingerprints and blocks ambiguous effects. | No heartbeat/renewer or runtime fencing hook before each side effect; no dispatcher enforcing a single execution winner; stale Worker process cannot yet be killed; external effect idempotency/reconciliation is not connected to a real executor. |
| Process termination, partial side effects, ambiguous outcomes | Lifecycle/intent contracts classify ambiguity, require reconciliation with sealed evidence, prohibit automatic replay of started external effects, and require human review for destructive cleanup in policy. | No actual process supervisor/signals, workspace state detection, external outcome observer, or crash-recovery worker; ambiguity handling is only enforced when callers use the persistence API. |
| Unauthorized Git writes or delivery | Isolation policy forbids protected branches/destructive Git and enforces exact run/card branch shape; lifecycle delivery plan requires scoped credential and classifies ambiguous delivery; no Git adapter exists. | No Git runtime, credential scoping/injection, protected-branch enforcement at remote, or delivery authorization service; no autonomous merge is implemented or allowed. |

## 4. Selected C8b boundary: Worker credential admission before selection/claim/execution

### 4.1 Selection and rationale

C8b should add **one pure Worker credential admission function** to
`app/agent_runs/worker.py`:

```python
def admit_worker_credential(
    *,
    authority,
    credential,
    required_scope: str,
    now: int,
    expected_worker_id: str | None = None,
) -> trust.WorkerPrincipal:
    ...
```

This is the smallest next implementable security boundary because:

- It closes the identity gap without inventing credential issuance,
  provisioning, persistence, PKI, routes, or execution.
- It reuses the already-implemented `WorkerIdentityAuthority.verify_credential`
  and sealed `trust.WorkerPrincipal` rather than creating a second credential
  format.
- It gives future selection/claim/execution entry points one mandatory,
  testable gate that rejects missing/malformed/expired/revoked/wrong-scope/
  wrong-worker/human-token inputs before any capability is granted.
- It is verification-only and deterministic, so it can be implemented and
  tested with isolated in-process synthetic credentials without starting a
  Worker or touching a database.
- It preserves `worker.resolve_worker_principal` fail-closed until D13
  production authentication is approved; C8b does not claim to be production
  issuance or transport.

It is required **before** any execution capability because scope, lease,
fencing, card assignment, and reconciliation all assume an authentic Worker
identity. Executing or granting capabilities first would let a forged or
replayed identity reach those checks. Verification before side effects is the
smallest boundary that adds real security value now.

### 4.2 Trust assumptions

- A trusted composition root explicitly creates and injects a concrete
  `trust.WorkerIdentityAuthority`; there is no default authority/singleton,
  environment secret, default account, or fallback credential.
- The authority object and process are trusted. This prototype cannot defend
  against malicious code already executing in the same Python process.
- `now` is supplied by a trusted caller/monotonic source; clock skew and
  production time source are open decisions.
- A credential is an opaque bearer-style capability; transport confidentiality,
  audience binding, single-use replay protection, and production issuance are
  not provided by this boundary.
- The boundary returns identity evidence only. It does not prove the Worker
  process/container is uncompromised or attest workload identity.

### 4.3 Inputs, outputs, invariants, and failure behavior

| Aspect | Contract |
| --- | --- |
| `authority` | Must be exactly `trust.WorkerIdentityAuthority`; any other object/duck type/subclass/`None` fails closed with `AgentWorkerAuthorizationError` reason `invalid_request`. |
| `credential` | Must be accepted by that authority's `verify_credential`; missing, raw bearer/session strings, dicts, role/user claims, arbitrary objects, plain `worker.WorkerPrincipal`, tampered, unknown, foreign-authority, expired, not-yet-valid, revoked, or rotated credentials fail closed. |
| `required_scope` | Must be exactly one of `trust.WORKER_SCOPES`; unknown/human/role scopes fail with `AgentWorkerValidationError` reason `invalid_request`. The credential must grant the exact scope or verification fails with `AgentWorkerAuthorizationError` reason `insufficient_scope`. |
| `now` | Must be a non-negative integer timestamp; invalid input fails with validation error `invalid_request`. |
| `expected_worker_id` | Optional; when supplied must be a valid worker ID (same bounded printable rules), and the verified Worker ID must match or fail with `AgentWorkerAuthorizationError` reason `invalid_credential`. This binds admission to a known Worker/run/card context where applicable. |
| Output | On success returns the sealed `trust.WorkerPrincipal` minted by the authority; it must have exact type, matching Worker ID/scopes/credential ID/generation, and no `role`, `user_id`, or admin fields. |
| Failure behavior | Fail closed before any DB write, route response, selection, claim, dispatch, or side effect. Fixed sanitized reasons only: `invalid_request`, `invalid_credential`, `expired_credential`, `revoked_credential`, `insufficient_scope`. Never include credential secret, raw bearer token, password, or raw exception text in errors/repr/audit. |
| Audit | Reuse `cards.security` trust events (`agent_worker.credential.*`) with sanitized reason/worker_id/credential_id; if admission adds an event, it must contain no secrets and stay bounded. |
| Preservation | `worker.resolve_worker_principal` must remain fail-closed (`AgentWorkerIdentityUnavailableError`, reason `worker_identity_unavailable`) for every supplied credential until a separately approved production authentication phase. `AgentRunner` stays disabled/refusing. |
| Non-execution | No DB/schema/migration, network, Docker, Git, process, thread, subprocess, HTTP route, Worker loop, executor, or configuration changes. Existing plain `worker.WorkerPrincipal` selection/claim tests remain the in-process seam and are not an external auth path. |

### 4.4 Credential lifecycle and missing prerequisites

Current prototype lifecycle (implemented in `trust.py`):

1. **Issuance:** Only an explicitly constructed authority issues a credential
   with explicit `worker_id`, non-empty approved `scopes`, explicit `now`,
   bounded `ttl_seconds <= max_ttl_seconds`, and `generation=1`.
2. **Verification:** Admission delegates to the exact authority; only the
   matching secret digest/authority ID, active record, unexpired TTL,
   valid not-before time, and required scope yield a sealed principal.
3. **Revocation:** Immediate, idempotent by credential ID; subsequent
   verification fails with `revoked_credential`.
4. **Rotation:** Requires a currently valid credential, revokes the old one,
   issues a new credential ID/secret with `generation + 1`; old credentials
   fail as revoked.
5. **Audit:** Issued/verified/rejected/revoked/rotated events are emitted
   without secret material.

Not implemented and required before production use:

- Production trust anchor/authority ownership and attestation or operator
  bootstrap (D13); no default account/secret/environment provisioning.
- Durable credential storage/schema/migration or external secret service;
  no plaintext secrets in DB logs/artifacts.
- Transport security, audience/run/card binding, and request replay/single-use
  strategy (or an explicit accepted short-TTL bearer risk decision).
- Production revocation operator/API, incident bulk revocation, propagation
  across processes/instances, and alerting/retention.
- Clock source/tolerance and key rotation/backup procedures.
- Integration of admission into a future route/dispatcher/execution boundary;
  C8b adds only the verification function, not a runtime.

### 4.5 Out of scope for C8b

Production credential issuance/provisioning or new credential formats;
persistent credential tables/migrations; HTTP routes or Worker API endpoints;
human session login/logout changes; changing `AGENT_RUNNER_ENABLED`, enabling
an executor, or adding a Worker process/loop/scheduler/dispatcher; rewriting
selection/claim; container/network/filesystem/Git enforcement; secret manager
or environment injection; real agent/Worker accounts; real `cards.db`, `.env`,
PostgreSQL, `web/`, or stash changes; frontend changes; branch/commit/push/
merge/deploy operations.

## 5. C8b acceptance criteria and failing-first test contract

C8b is acceptable only when all of the following hold:

1. `app.agent_runs.worker.admit_worker_credential` exists with the signature
   and fail-closed behavior above and uses `trust.WorkerIdentityAuthority`
   rather than duplicating credential formats.
2. `tests/test_agent_worker_trust_boundary.py` passes without weakening any
   existing assertion; all attempted attacks produce fixed sanitized reasons
   and no state/secret leakage.
3. Invalid/missing authority, scope, timestamp, and optional expected Worker ID
   are rejected with the specified validation/authorization errors.
4. Valid scoped credentials yield only the sealed `trust.WorkerPrincipal`;
   human bearer/session tokens, role dicts, malformed/unknown/tampered/foreign
   credentials, plain `worker.WorkerPrincipal`, expired/not-yet-valid,
   revoked/rotated credentials, wrong expected Worker ID, and insufficient
   scopes fail closed.
5. No credential secret appears in `str`/`repr` of credentials/errors or in
   `cards.security` log messages; audit reasons are fixed.
6. `worker.resolve_worker_principal` remains fail-closed and `AgentRunner`
   remains disabled/refusing; no execution-capable import or side effect is
   introduced in the boundary.
7. Only the approved C8b files change; no schema/migration/API/frontend/CI
   change, real data access, external service, Worker startup, or secret is
   introduced.

Failing-first tests are designed to be classified as:

- **Expected missing implementation:** tests calling
  `admit_worker_credential` fail with an explicit missing-contract assertion
  until C8b is implemented.
- **Existing protection already passing:** tests pinning fail-closed
  `resolve_worker_principal`, disabled `AgentRunner`, existing claim
  assignment/idempotency/lease safeguards, and lifecycle Worker-ID mismatch.
- **Test setup/environment defect:** none expected; all tests use isolated
  temporary SQLite via `tests/conftest.py`, in-process synthetic credentials,
  and `caplog`.
- **Existing security regression:** any already-passing protection that fails
  during validation must be reported as a regression, not reclassified.

## 6. Validation record and consequences of C8a

Validation is limited to the new focused test file, necessary existing Worker/
authorization/security tests, `git diff --check`, and `git status -sb`. The
full Python suite is not run for C8a unless a specific regression needs
investigation.

### 6.1 Focused failing-first results

`...\.venv\Scripts\python.exe -m pytest tests\test_agent_worker_trust_boundary.py -v`

- **10 collected:** 7 failed, 3 passed.
- **Expected missing implementation (7 failures):** all seven admission tests
  fail at the explicit assertion
  `C8b Worker admission verification boundary is not implemented: missing
  app.agent_runs.worker.admit_worker_credential`. No import, fixture, or
  environment error occurs.
  - `test_admission_requires_explicit_authority_and_verifies_valid_scoped_credential`
  - `test_admission_rejects_missing_malformed_unknown_tampered_and_foreign_credentials`
  - `test_admission_rejects_expired_not_yet_valid_and_replayed_rotated_credentials`
  - `test_admission_rejects_revoked_credentials_and_wrong_worker_binding`
  - `test_admission_rejects_human_sessions_and_role_identity_confusion`
  - `test_admission_requires_exact_worker_scope_and_rejects_role_scopes`
  - `test_admission_missing_context_fails_closed_without_secret_leakage`
- **Existing protection already passing (3 passes):**
  - `test_existing_fail_closed_resolver_and_disabled_runner_are_preserved`
  - `test_existing_claim_rejects_impersonation_cross_card_replay_and_stale_lease`
  - `test_existing_lifecycle_rejects_forged_and_wrong_worker_credentials`
- **Test setup/environment defects:** none.
- **Existing security regressions:** none observed.

### 6.2 Necessary existing Worker/authorization/security results

`...\.venv\Scripts\python.exe -m pytest tests\test_agent_worker_contract.py tests\test_agent_worker_isolation_contract.py tests\test_agent_authorization.py tests\test_agent_runner_safety.py tests\test_security_audit_log.py -v`

- **110 passed** (14.53s), no failures and no weakened expectations.
- Coverage includes existing C2 Worker selection/claim contract, C3 trust/
  isolation contract and fail-closed resolver guard, human/agent
  authorization and audit sanitization, Runner disabled/refusal safety, and
  security audit logging.

### 6.3 Repository safety

- **C8a file scope:** only `docs/adr/0012-worker-trust-runtime-readiness.md`
  (new) and `tests/test_agent_worker_trust_boundary.py` (new).
- `git diff --check` and `git status -sb` are run after the final edit; only
  the two allowed new files plus the pre-existing untracked `web/` directory
  should appear, with no staged changes, branch change, commit, stash, or real
  application-data change.
- The failing-first tests intentionally remain red in C8a until the separately
  approved C8b implementation.

## 7. C8b implementation record

The approved C8b implementation adds the pure
`worker.admit_worker_credential` gate in `app/agent_runs/worker.py` with the
contract in section 4:

- Exact `trust.WorkerIdentityAuthority` type check; any other object/duck type
  or subclass is rejected as `invalid_request`.
- Delegates all credential checks to `authority.verify_credential`; no
  duplicate cryptographic validation is added to `worker.py`.
- Requires an exact known Worker scope, non-negative integer `now`, optional
  valid `expected_worker_id`, and a sealed `trust.WorkerPrincipal` with the
  required scope and matching Worker ID.
- Uses fixed sanitized failure reasons (`invalid_request`, `invalid_credential`,
  `expired_credential`, `revoked_credential`, `insufficient_scope`) and never
  includes credential secrets or raw presented tokens in errors. Existing
  `AgentWorkerAuthorizationError` callers retain the default `worker_forbidden`
  reason.
- `worker.resolve_worker_principal`, selection/claim behavior, existing
  `worker.WorkerPrincipal` composition seam, and disabled `AgentRunner` are
  unchanged. No issuance, provisioning, persistence, route, runtime, network,
  container, Git, or execution capability was added.

C8b validation:

- `tests/test_agent_worker_trust_boundary.py`: **11 passed** (the original
  seven failing-first admission tests now pass, the three existing-protection
  guards pass, and one narrow exact-type/principal-construction regression test
  was added).
- Existing Worker/authorization/security focused suite
  (`test_agent_worker_contract.py`, `test_agent_worker_isolation_contract.py`,
  `test_agent_authorization.py`, `test_agent_runner_safety.py`,
  `test_security_audit_log.py`): **110 passed**.
- Full Python suite (`python -m pytest tests -q`): **1408 passed, 24 skipped**.
- Remaining production prerequisites are unchanged: D13 production trust
  anchor/issuance/bootstrap/storage/transport, D14 credential operations and
  incident revocation, and D15-D18 runtime isolation, network/secrets,
  resource quotas, and lifecycle/incident ownership.

C8a adds only this ADR and
`tests/test_agent_worker_trust_boundary.py`. It starts no Worker, container,
network, Git, subprocess, thread, or external service; does not touch the real
`cards.db`, `.env`, `web/`, or existing stash; and does not commit, push,
merge, switch branches, or deploy.
