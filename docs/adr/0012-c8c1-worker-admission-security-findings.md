# ADR 0012-C8c-1/C8c-2: Worker credential admission security findings and remediation

- **Status:** C8c-1 adversarial findings followed by the approved C8c-2
  minimal remediation in `app/agent_runs/worker.py`; all 26 C8c-1 tests and
  additional C8c-2 defensive coverage now pass (see section 8).
- **Date:** 2026-12-31
- **Branch / baseline:** `feature/agent-runner` at `3421ead` (C8b/C8c changes
  remain uncommitted in the working tree).
- **Scope:** Independently test `worker.admit_worker_credential` for security
  bypasses, forged identity, credential replay, authorization confusion,
  injection/fault handling, and audit/error leakage; classify every failure;
  then remediate the four confirmed admission defects without changing trust
  issuance, Worker execution, APIs, persistence, or configuration.
- **Files:**
  - `tests/test_agent_worker_admission_security.py`
  - `docs/adr/0012-c8c1-worker-admission-security-findings.md`
  - C8c-2 remediation modified `app/agent_runs/worker.py` and added defensive
    coverage to `tests/test_agent_worker_admission_security.py`.
- **Unchanged:** No trust-authority behavior (`app/agent_runs/trust.py`), auth,
  API, database, migration, frontend, CI, or configuration change. Existing
  uncommitted C8b files and pre-existing `web/` were preserved; no commit,
  push, pull, merge, branch change, stash change, or deployment was performed.

## 1. Summary

`worker.admit_worker_credential` passed all normal-path and adversarial
credential/authority/scope/time/lifecycle/authorization checks: 18 of 26 new
tests passed. The failing tests identify **confirmed security defects in fault
handling and return-value validation**:

1. Unexpected exceptions from the authority verification path are not caught
   or sanitized by admission; raw exception text (including secret-bearing
   fault-injection text) escapes.
2. Crafted `WorkerCredential` string fields containing lone UTF-16 surrogates
   trigger an unhandled `UnicodeEncodeError` inside
   `WorkerIdentityAuthority.verify_credential` rather than a fixed sanitized
   rejection.
3. A malformed exact-type `trust.WorkerPrincipal` returned by the authority
   missing required attributes raises a raw `AttributeError` instead of a
   sanitized rejection.
4. Admission accepts an exact-type `trust.WorkerPrincipal` return whose fields
   are malformed or inconsistent with the presented credential (non-frozenset
   string scopes, expired timestamps, mismatched credential ID, mismatched
   generation), violating ADR 0012 section 4.3 output invariants.

None of these defects produced an accepted principal from a normal untrusted
credential or caused database writes; defects 3 and 4 require a fault or
tampering of the exact authority's `verify_credential` return, while defect 1
also has a direct fault-injection reproduction and defect 2 is directly
reachable with an exact `WorkerCredential` object containing surrogate
characters. They are nevertheless confirmed defects against the C8b
sanitized-failure and output-validation contract and should be remediated in a
narrow C8c-2 change before relying on this boundary at a future external entry
point.

**C8c-1 baseline new-test result:** 26 collected, **18 passed, 8 failed** (all
8 failures classified as confirmed security defects in section 4). Status
after C8c-2 remediation: all 26 C8c-1 tests pass, plus additional C8c-2
coverage (44 collected, 44 passed); see section 8.

## 2. Test design and isolation

`tests/test_agent_worker_admission_security.py` uses only:

- In-memory synthetic `trust.WorkerIdentityAuthority` instances and synthetic
  `WorkerCredential`/`trust.WorkerPrincipal` objects.
- The autouse isolated temporary SQLite database from `tests/conftest.py`;
  no real `cards.db` is accessed.
- Standard pytest `monkeypatch`/`caplog` fixtures for fault injection and
  audit assertions.
- No network, subprocess, Docker/container, external Git, Worker startup,
  Worker dispatch, or LLM execution.

Tests cover the required C8c-1 cases:

- Missing, malformed, subclassed, and duck-typed authorities; forged,
  subclassed, duck-typed, foreign-authority, altered, revoked, rotated,
  expired, not-yet-valid, and replayed credentials.
- Altered identity/scopes/expiry/generation/secret fields and mutation
  attempts (including direct `object.__setattr__` on frozen dataclasses).
- Exact boundary timestamps (`now == issued_at`, `now == expires_at - 1`,
  `now == expires_at`), zero timestamp, and invalid timestamp types.
- Invalid/unexpected scopes and Worker IDs, empty/whitespace/control/Unicode
  edge cases, and exact Worker-ID case binding.
- Human session bearer tokens, role dictionaries, direct
  `worker.WorkerPrincipal`, forged `trust.WorkerPrincipal`, and forged
  principals passed to selection/claim.
- Cross-card, cross-run, lease, and fencing confusion at existing claim,
  isolation, and lifecycle boundaries.
- Secret/token absence in exception strings/reprs/tracebacks, `repr`/`str` of
  credentials, security audit logs, and `cards.security` events.
- Fault injection: unexpected authority exceptions, malformed verification
  returns (wrong types, missing fields, forged exact-type fields), no
  untrusted principal accepted, and no DB/record side effects after failed
  verification.
- Verification-only behavior: no issuance/revocation/rotation, no DB table
  count changes, no forbidden imports/calls, no Runner activation, and
  fail-closed `resolve_worker_principal` and legacy seam preservation.

## 3. Test results

Command:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_agent_worker_admission_security.py -v
```

Final result: **26 collected, 18 passed, 8 failed** (3.34s).

### 3.1 Passed tests (18)

- `test_missing_malformed_and_duck_typed_authorities_rejected`
- `test_forged_subclassed_and_duck_typed_credentials_rejected`
- `test_foreign_authority_and_cross_authority_replay_rejected`
- `test_altered_credential_fields_do_not_change_authoritative_identity`
- `test_mutation_attempts_do_not_alter_authoritative_verification`
- `test_expiry_and_not_before_boundaries_with_timestamp_types`
- `test_revocation_and_rotation_deny_old_credentials_and_audit_safely`
- `test_valid_credential_reverification_is_permitted_within_lifetime`
- `test_scopes_reject_unexpected_unicode_role_and_empty_values`
- `test_expected_worker_id_validation_and_exact_binding`
- `test_human_session_tokens_roles_and_plain_principals_rejected`
- `test_forged_principals_bypassing_admission_are_rejected_by_selection_and_claim`
- `test_legacy_plain_worker_principal_remains_documented_in_process_seam`
- `test_admission_is_pure_verification_without_issuance_writes_or_execution`
- `test_cross_card_assignment_lease_and_fencing_confusion_rejected`
- `test_cross_run_worker_card_fencing_and_lease_confusion_rejected_in_lifecycle`
- `test_malformed_verification_returns_wrong_types_rejected_sanitized`
- `test_secret_and_token_sanitization_across_errors_reprs_and_audit`

Exact observed properties from these passing tests:

- Missing/malformed/subclass/duck authority rejected with
  `AgentWorkerAuthorizationError(reason="invalid_request")`; untrusted
  `verify_credential` was never called.
- Forged/subclass/duck credential, human tokens, role dicts, plain and forged
  principals rejected with `invalid_credential`; no secret or token appeared
  in error reprs or audit records.
- Foreign-authority and cross-instance same-worker credentials rejected with
  `invalid_credential`; each authority's records stayed unchanged.
- Altered secret/authority/credential ID rejected; altered metadata on the
  presented credential did not override authoritative record identity,
  scopes, expiry, or generation.
- Mutation attempts on frozen credentials failed with `AttributeError` or were
  ignored in favor of authority records; direct `object.__setattr__` changes
  could not expand verification authority.
- Boundary times behaved exactly: valid at `issued_at` and `expires_at - 1`;
  `now == expires_at` rejected as `expired_credential`; `now < issued_at`
  rejected as `invalid_credential`; invalid timestamp types/booleans/subclass
  ints rejected as `invalid_request`.
- Revocation and rotation denied old credentials as `revoked_credential`,
  preserved idempotent revocation, and issued incremented generations without
  secret leakage.
- Repeated verification of the same valid credential within its lifetime was
  permitted and returned equivalent sealed principals. This is **not** a
  defect; it is the documented bearer replay limitation in section 5.
- Invalid/empty/whitespace/control/homoglyph/case/role scopes were rejected as
  `invalid_request`; invalid/empty/control/oversized expected Worker IDs were
  rejected; exact Unicode/case mismatch failed Worker binding.
- Forged principals passed to selection/claim failed with `worker_forbidden`
  before DB access/writes; no `agent_runs`/`agent_run_events` rows were
  created. Legacy `worker.WorkerPrincipal` remained an in-process seam and
  `resolve_worker_principal` remained fail-closed.
- Admission emitted no issued/revoked/rotated events, created no records or
  table-count changes, contained no forbidden execution imports/calls, and
  left `AgentRunner` disabled and refusing `request_execution()`.
- Wrong-type verification returns were rejected as `invalid_credential` with
  no secret in errors/logs.
- Standard auth/error/repr/audit sanitization passed for invalid secret,
  expired, insufficient-scope, wrong-worker, and human-token inputs; fixed
  `cards.security` rejection reasons were present and secrets were absent.

### 3.2 Failed tests (8) and exact outcomes

1. `test_unexpected_authority_exception_is_sanitized_without_secret_leakage`
   - Fault-injected `verify_credential` raised
     `RuntimeError("sensitive authority failure token=" + synthetic_secret)`.
   - Observed: raw `RuntimeError` propagated from
     `worker.py:379`; admission did not raise
     `AgentWorkerAuthorizationError(reason="invalid_credential")`. The synthetic
     secret-bearing exception text escaped. No DB/record change occurred.
   - Classification: **confirmed security defect** (unhandled verification-path
     exception; sanitized error and no-leak contract violated).

2. `test_malformed_surrogate_credential_fields_fail_sanitized[secret]`
   - Exact `WorkerCredential` produced via `dataclasses.replace` with
     `secret = "prefix-" + chr(0xD800)`.
   - Observed: `UnicodeEncodeError: 'utf-8' codec can't encode character
     '\ud800' ... surrogates not allowed` propagated from
     `app/agent_runs/trust.py:116` (`_digest_secret`) via
     `trust.py:416`; no sanitized admission error resulted. No DB/record
     change occurred and no issued credential secret was disclosed.
   - Classification: **confirmed security defect** (malformed input causes raw
     internal exception / denial-of-contract handling failure).

3. `test_malformed_surrogate_credential_fields_fail_sanitized[authority_id]`
   - Exact `WorkerCredential` with `authority_id = "prefix-" + chr(0xD800)`.
   - Observed: `UnicodeEncodeError` propagated from
     `app/agent_runs/trust.py:401` (`credential.authority_id.encode("utf-8")`)
     before the authority-ID comparison could fail closed. No DB/record change.
   - Classification: **confirmed security defect** (same root class as item 2;
     malformed input bypasses fixed sanitized failure handling).

4. `test_malformed_exact_principal_return_missing_fields_fails_sanitized`
   - Fault-injected `verify_credential` returned
     `object.__new__(trust.WorkerPrincipal)` with all fields missing.
   - Observed: `AttributeError: 'WorkerPrincipal' object has no attribute
     'scopes'` propagated at `worker.py:399` instead of a sanitized
     `AgentWorkerAuthorizationError`. No principal was returned or persisted.
   - Classification: **confirmed security defect** (malformed exact-type
     verification return triggers raw exception; fault-handling contract
     violated).

5. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields0]`
   - Fault-injected exact `trust.WorkerPrincipal` with
     `scopes="worker.select"` (string, not frozenset), forged
     `credential_id="forged-credential"`, and generation 1.
   - Observed: admission accepted and returned the forged principal without
     raising. The string `scopes` passes `required_scope in principal.scopes`
     by substring membership.
   - Classification: **confirmed security defect** (forged/malformed principal
     return accepted; type/field validation and credential-binding invariant
     violated).

6. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields1]`
   - Fault-injected exact `trust.WorkerPrincipal` with `issued_at=0`,
     `expires_at=1` (expired at `now=1010`), and forged
     `credential_id="forged-expired-credential"`.
   - Observed: admission accepted and returned the expired forged principal
     without raising.
   - Classification: **confirmed security defect** (expired/mismatched
     principal return accepted; output invariant violated).

7. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields2]`
   - Fault-injected exact `trust.WorkerPrincipal` with
     `credential_id="forged-other-credential"` not matching the presented
     credential.
   - Observed: admission accepted and returned it without raising.
   - Classification: **confirmed security defect** (principal not bound to
     presented credential ID; output invariant violated).

8. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields3]`
   - Fault-injected exact `trust.WorkerPrincipal` with
     `generation=99` not matching the presented credential generation.
   - Observed: admission accepted and returned it without raising.
   - Classification: **confirmed security defect** (principal not bound to
     presented credential generation; output invariant violated).

### 3.3 Test setup/environment defects encountered and resolved

These were failures during test development, not application defects:

- Initial test collection failed with `SyntaxError: arguments cannot follow
  var-keyword argument` from `lambda **_, value=malformed: value` in the new
  test file. Fixed to `lambda _value=malformed, **_: _value`; final collection
  is clean.
- An initial run of
  `test_admission_is_pure_verification_without_issuance_writes_or_execution`
  failed because `caplog` still contained the synthetic credential issuance
  event emitted before admission calls. Fixed by clearing `caplog` after
  synthetic issuance and before admission; the test now passes.
- No fixture, database, environment, or import errors remained in the final
  run. Final failures are only the confirmed defects above.

### 3.4 Missing test coverage / intentional limitations observed

- No additional C8c-1-required case was left uncovered by the new suite.
- Valid repeated verification within TTL is explicitly tested and classified
  as a **documented intentional limitation**, not a defect: the prototype is a
  bearer credential with no nonce/single-use/audience binding store.
- The in-process trusted-authority assumption is documented: malicious code
  already executing in the same Python process can tamper with authority
  methods, which is how defects 1 and 4 are reproduced. Defect 2 is reachable
  through an exact public `WorkerCredential` object with malformed string
  fields, so it is not solely a same-process compromise concern.
- No production issuance, durable revocation, transport security, or external
  Worker route exists, matching ADR 0012's stated prototype limitations.

## 4. Failure classification summary

| Classification | Count | Items |
| --- | --- | --- |
| Confirmed security defect | 8 test failures (4 defect classes) | Unhandled authority exception; surrogate credential fields (2); malformed exact principal missing fields; malformed/forged exact principal accepted (4) |
| Missing test coverage | 0 | C8c-1 required cases implemented |
| Documented intentional limitation | 0 failures | Valid within-TTL re-verification permitted; in-memory bearer/no single-use store; trusted in-process authority; legacy plain principal seam; no production auth/runtime |
| Test setup/environment defect | 0 final failures | Two development-time setup issues fixed before final run |

## 5. Minimal reproductions for confirmed defects

All reproductions use synthetic isolated objects and no real data.

1. **Unhandled authority exception:** create an exact authority and credential,
   replace `authority.verify_credential` with a callable raising `RuntimeError`
   containing sensitive text, then call `worker.admit_worker_credential`.
   Observed raw `RuntimeError` propagation rather than sanitized
   `AgentWorkerAuthorizationError(reason="invalid_credential")`.

2. **Surrogate credential fields:** create an exact authority and credential,
   then pass `dataclasses.replace(credential, secret="prefix-" + chr(0xD800))`
   or `replace(credential, authority_id="prefix-" + chr(0xD800))` to
   `admit_worker_credential`. Observed raw `UnicodeEncodeError` from
   `trust.py:401`/`416` rather than sanitized rejection.

3. **Malformed exact principal return:** replace `verify_credential` to return
   `object.__new__(trust.WorkerPrincipal)`. Observed raw `AttributeError` from
   `worker.py:399`.

4. **Forged exact principal accepted:** replace `verify_credential` to return
   `object.__new__(trust.WorkerPrincipal)` populated with
   `worker_id="worker-local-1"` and:
   - `scopes="worker.select"` plus forged credential ID;
   - expired `issued_at=0`/`expires_at=1` plus forged credential ID;
   - forged credential ID with valid scopes/timestamps; or
   - forged generation `99` with valid scopes/timestamps.
   In each case call admission with `required_scope="worker.select"`,
   `now=1010`, and `expected_worker_id="worker-local-1"`. Observed admission
   returned the forged principal without raising.

## 6. Remaining risks and narrow C8c-2 remediation criteria

### Remaining risks

- Until C8c-2, an unexpected exception in the authority verification path can
  escape admission raw and may expose exception text (potentially including
  caller-supplied secret material) or produce an untyped internal error.
- Until C8c-2, malformed string fields in a presented exact `WorkerCredential`
  can trigger `UnicodeEncodeError` in the prototype authority.
- Until C8c-2, admission's output check trusts exact `WorkerPrincipal` type
  without validating field types, required attributes, credential binding,
  or timestamp validity. A faulty or tampered authority return can therefore
  become a malformed/forged admitted principal.
- Prototype limits remain: in-memory authority/revocation lost on restart, no
  single-use/nonce replay protection, no audience/run/card binding, no
  production trust anchor/transport, and same-process TCB trust.

### Narrow C8c-2 remediation criteria (if approved)

C8c-2 should be limited to closing these confirmed admission/trust fault
handling gaps without adding production auth/runtime:

1. In `worker.admit_worker_credential`, catch unexpected exceptions from the
   exact authority verification call and convert them to the fixed sanitized
   `AgentWorkerAuthorizationError(reason="invalid_credential")` without
   chaining or including raw exception text, secrets, or tokens.
2. Ensure malformed credential string fields (including lone surrogates) fail
   closed as fixed sanitized `invalid_credential` (either by validating
   encodability in `trust.verify_credential`/`WorkerCredential` handling or
   by the admission sanitization above), with no raw codec/internal exception
   leakage and no state change.
3. Validate the exact `trust.WorkerPrincipal` return defensively before
   returning it: required attributes present; `worker_id` and credential
   binding (`credential_id`, `generation`, `issued_at`, `expires_at`) match the
   presented/verified credential; `scopes` is a `frozenset` subset of approved
   scopes; required scope/exact expected Worker ID match; timestamps are valid
   ints with `issued_at <= now < expires_at`. Any malformed/mismatched return
   must fail closed with fixed sanitized `invalid_credential` (or
   `insufficient_scope` only where contractually exact), and missing fields
   must not raise `AttributeError`.
4. Preserve verification-only behavior: no issuance, revocation, rotation,
   DB/table writes, network/subprocess/container/Git, Runner activation, route,
   or production credential creation.
5. Add/retain adversarial tests covering the defect reproductions above plus
   the existing passing coverage; do not weaken fail-closed resolver, legacy
   seam, or audit-sanitization assertions.

## 7. Validation record

- New admission security tests:
  `tests/test_agent_worker_admission_security.py` — **26 collected, 18 passed,
  8 failed (all 8 confirmed defects above)**.
- Existing Worker/authorization/security focused suite:
  `tests/test_agent_worker_trust_boundary.py`,
  `tests/test_agent_worker_contract.py`,
  `tests/test_agent_worker_isolation_contract.py`,
  `tests/test_agent_authorization.py`,
  `tests/test_agent_runner_safety.py`,
  `tests/test_security_audit_log.py`,
  `tests/test_agent_execution_lifecycle_contract.py`,
  `tests/test_agent_operation_intent_contract.py` — **166 passed**
  (29.76s).
- No full Python suite was run; no regression was observed in focused tests.
- `git diff --check` and `git status -sb` were run after final edits; only the
  two new C8c-1 files are added beyond the pre-existing uncommitted C8b files
  and untracked `web/`, with no staged changes, branch change, commit, push,
  merge, stash change, or real application-data modification.

## 8. C8c-2 remediation record

### 8.1 Root cause and status

The four C8c-1 defect classes were remediated in
`app/agent_runs/worker.py` without changing credential issuance,
`trust.py`, selection/claim behavior, routes, persistence, configuration, or
Worker runtime behavior.

1. **Unexpected authority exception leakage** — root cause: admission caught
   only `trust.WorkerTrustError`; any other exception from
   `authority.verify_credential` escaped raw, including secret-bearing
   injected exception text.
   - **Fix:** verification is now isolated so `WorkerTrustError` retains the
     existing fixed reason mapping and any unexpected `Exception` maps to
     `AgentWorkerAuthorizationError(reason="invalid_credential")` with the
     fixed message. The sanitized error is raised after the exception handler
     with `from None`, so no underlying message, `__cause__`, or
     `__context__` escapes.

2. **Malformed exact credential string fields (`UnicodeEncodeError`)** — root
   cause: the prototype authority checks only `isinstance(..., str)` before
   UTF-8 encoding; lone surrogates in `secret`/`authority_id` consequently
   raised codec exceptions.
   - **Fix:** admission now performs targeted defensive validation of an exact
     `trust.WorkerCredential` before calling the authority. String fields must
     be exact `str` and UTF-8 encodable; IDs must satisfy the existing bounded
     printable-ID rule; scopes must be a non-empty exact `frozenset` of known
     `trust.WORKER_SCOPES`; timestamps/generation must have valid integer
     types. Malformed credentials fail with the fixed sanitized
     `invalid_credential` authorization error without echoing raw input or
     logging it.

3. **Malformed exact principal missing attributes (`AttributeError`)** — root
   cause: after the exact-type check, admission dereferenced principal fields
   directly without presence/type validation.
   - **Fix:** principal fields are read with safe defaults and validated
     before use. Missing or malformed attributes fail as sanitized
     `invalid_credential` without `AttributeError` or raw exception leakage.

4. **Forged/malformed exact principal accepted** — root cause: admission
   accepted any exact-type `trust.WorkerPrincipal` and checked only substring
   scope membership and expected Worker ID; it did not validate exact scope
   container/values, Worker ID, timestamp bounds, generation, credential ID,
   or the authoritative credential record.
   - **Fix:** `_is_valid_admitted_principal` now requires:
     - exact `trust.WorkerPrincipal` return and exact
       `trust.WorkerCredential` presentation;
     - safe exact string IDs with valid Worker/credential ID format;
     - exact non-empty `frozenset` containing only approved scope strings;
     - non-negative integer `issued_at`/`expires_at` with
       `issued_at <= now < expires_at`, and positive integer `generation`;
     - principal `credential_id` matching the presented credential and the
       prototype authority's canonical verified record for Worker ID, scopes,
       issued/expires times, and generation;
     - required scope membership (`insufficient_scope` when absent) and exact
       `expected_worker_id` binding (`invalid_credential` when mismatched).
   - Admission still delegates authentication to the existing authority and
     never mints or constructs a `trust.WorkerPrincipal`.

### 8.2 Minimal implementation scope

- `app/agent_runs/worker.py`: added admission-only validation helpers and
  hardened `admit_worker_credential`. No changes to `trust.py`, selection,
  claim, `resolve_worker_principal`, Runner, DB, API, migrations, frontend,
  CI, or configuration.
- `tests/test_agent_worker_admission_security.py`: preserved all 26 C8c-1
  tests unchanged and added 18 meaningful defensive checks covering:
  - forged exact principals with same credential ID but wrong generation,
    Worker ID, scopes, or timestamps;
  - malformed exact principal attribute types and malformed scopes;
  - malformed presented credentials (surrogates in Worker ID/credential ID/
    scope, invalid generation/timestamp) rejected before authority call;
  - absence of exception chaining on unexpected authority failure.
- `docs/adr/0012-c8c1-worker-admission-security-findings.md`: this C8c-2
  remediation record.

### 8.3 Exact verification results

- C8c-1 admission security tests:
  `.\.venv\Scripts\python.exe -m pytest tests\test_agent_worker_admission_security.py -v`
  — **44 passed** (all 26 original C8c-1 tests plus 18 added C8c-2 checks).
- C8b admission contract tests:
  `tests/test_agent_worker_trust_boundary.py` — **11 passed**.
- Focused Worker/authorization/lifecycle/isolation/security regression set:
  `test_agent_worker_admission_security.py`,
  `test_agent_worker_trust_boundary.py`,
  `test_agent_worker_contract.py`,
  `test_agent_worker_isolation_contract.py`,
  `test_agent_authorization.py`,
  `test_agent_runner_safety.py`,
  `test_security_audit_log.py`,
  `test_agent_execution_lifecycle_contract.py`,
  `test_agent_execution_lifecycle_persistence.py`,
  `test_agent_operation_intent_contract.py`,
  `test_agent_operation_intent_recovery_concurrency.py` — **269 passed**
  (36.51s).
- Full Python suite:
  `.\.venv\Scripts\python.exe -m pytest tests -q` — **1452 passed, 24 skipped**
  (166.59s, 1 pre-existing PyMuPDF deprecation warning).

### 8.4 Status of the eight previously failing C8c-1 tests

All eight now pass, with original assertions preserved:

1. `test_unexpected_authority_exception_is_sanitized_without_secret_leakage`
   — **PASS**.
2. `test_malformed_surrogate_credential_fields_fail_sanitized[secret]` —
   **PASS**.
3. `test_malformed_surrogate_credential_fields_fail_sanitized[authority_id]` —
   **PASS**.
4. `test_malformed_exact_principal_return_missing_fields_fails_sanitized` —
   **PASS**.
5. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields0]`
   — **PASS**.
6. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields1]`
   — **PASS**.
7. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields2]`
   — **PASS**.
8. `test_malformed_exact_principal_return_shape_and_binding_not_accepted[fields3]`
   — **PASS**.

### 8.5 Preserved fail-closed and security properties

- `worker.resolve_worker_principal` remains fail-closed
  (`AgentWorkerIdentityUnavailableError`, reason
  `worker_identity_unavailable`).
- Legacy `worker.WorkerPrincipal` selection/claim composition seam remains
  functional and is still rejected by admission.
- Disabled-by-default `AgentRunner` remains disabled and refuses execution.
- Existing audit sanitization, lifecycle, persistence, operation-intent,
  selection/claim, isolation, and authorization tests all pass unchanged.
- No application data, real `cards.db`, `.env`, production credential,
  network, Docker/container, subprocess, external Git, LLM, or real Agent
  execution is used by the new tests or remediation.
- Fixed sanitized error messages/reasons are used; secrets, malformed raw
  input, and underlying exception text/chains are not exposed.

### 8.6 Remaining limitations and production prerequisites

These limitations are unchanged and are not defects introduced by C8c-2:

- The authority is still an in-memory prototype; revocation/rotation state is
  lost on restart, and there is no durable or distributed revocation store.
- A valid bearer credential can be re-verified more than once within its TTL;
  no single-use nonce, audience, transport, or run/card request binding exists.
- Admission cross-checks the prototype authority's canonical in-memory record;
  a production authority replacement will need an explicit equivalent
  verification-result contract/accessor instead of relying on the prototype's
  in-memory records.
- No production trust anchor, issuance/bootstrap provisioning, credential
  storage/schema/migration, transport security, revocation operator/API,
  clock policy, Worker route, dispatcher, executor, container/network sandbox,
  or lifecycle runtime is implemented.
- Same-process malicious code remains in the trusted computing base; C8c-2
  hardens the admission boundary for malformed/faulty authority responses and
  untrusted presented inputs, not for a compromised Python process.
- Production prerequisites remain D13 production trust anchor/issuance/storage
  and transport, D14 credential lifecycle operations/incident revocation, and
  D15-D18 execution isolation, network/secrets, quotas, and runtime lifecycle
  ownership.

### 8.7 Git safety verification

After the final C8c-2 edits:

- Branch/HEAD remain `feature/agent-runner` at `3421ead`.
- `git diff --check` is clean (only the pre-existing LF/CRLF notice for
  `app/agent_runs/worker.py`).
- `git status -sb` shows the pre-existing C8b uncommitted/untracked files,
  modified `app/agent_runs/worker.py`, the two uncommitted C8c-1 new files, and
  pre-existing untracked `web/`; no staged changes, branch change, commit,
  push, merge, stash change, or real application-data modification occurred.
- Existing stash `stash@{0}` is untouched; no real `cards.db` or `.env` was
  accessed.
