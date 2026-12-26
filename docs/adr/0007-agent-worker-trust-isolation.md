# ADR 0007: Agent Runner trusted Worker identity and isolated execution design (C3a)

- **Status:** Design proposal and failing-first test contract only. **No
  Worker authentication, credential issuance, container lifecycle, Git
  worktree/branch operation, network policy enforcement, sandbox, scheduler,
  worker process, or execution capability is implemented by C3a and no
  deployed security guarantee is claimed.** `AGENT_RUNNER_ENABLED` remains
  default-disabled and `AgentRunner.request_execution` continues to refuse
  every call.
- **Date:** 2026-12-23
- **Branch:** `feature/agent-runner` (expected HEAD `aa2f78c`)
- **Scope:** C3a documentation plus focused failing-first tests for the trusted
  Worker identity boundary and the future isolated execution policy boundary.
  C3a adds no application code, schema, migration, endpoint, frontend, or
  configuration change.
- **Related:** `docs/adr/0002-agent-runner-contract.md`,
  `docs/adr/0003-agent-runner-policy-decision-review.md`,
  `docs/adr/0004-agent-runner-requirements-traceability.md`,
  `docs/adr/0005-agent-run-persistence-claim.md`,
  `docs/adr/0006-agent-worker-selection-claim.md`,
  `app/agent_runner.py`, `app/agent_runs/worker.py`,
  `app/agent_runs/service.py`, `app/agent_runs/repository.py`,
  `app/auth.py`, `app/security_logging.py`, `database.py`, `spec.md`,
  `architecture.md` §3/§9/§18–§21, `AGENTS.md`,
  `tests/test_agent_worker_isolation_contract.py` (new).

## 1. Context and non-goals

C1a established the disabled-by-default `AgentRunner` refusal boundary and
sanitized denial audit event. C1b added a pure request/approval lifecycle.
C1c-1 aligned policy with the provided instructor requirement summaries and
made atomic claiming (R12), idempotency (R14), transactional run records (R13),
sanitized traceability, safe recovery, and bounded resource usage (R15)
required design capabilities. C1d added persisted runs, leases, fencing
tokens, idempotency keys, and explicit stale recovery. C2b added the
non-executable Worker selection/claim contract with assignment-scoped
re-checking inside the claim transaction and a deliberately fail-closed
`resolve_worker_principal`. GitHub Actions run #82 passed on that baseline.

What C2b deliberately leaves open is what C3a designs:

1. **Trusted Worker identity** — how a future internal Worker service obtains
   an authenticated, non-user `WorkerPrincipal` distinct from human and agent
   user accounts, and why neither request data nor direct construction may
   become an authorization bypass.
2. **Isolated execution boundary** — how a claimed run would later receive a
   per-run container, dedicated worktree/branch, strict filesystem,
   credential-injection, network, resource, lease/fencing, and cleanup
   controls, without executing any of it now.

The repository has no container, Kubernetes, systemd, or deployment
configuration: `architecture.md` documents local `uvicorn` and SQLite-backed
runtime context; `.github/workflows/tests.yml` runs tests on Linux; ordinary
development here occurs on Windows. There is no PKI, workload identity,
orchestrator, or secret manager to integrate with today. Any C3a proposal
must therefore be locally testable, fail closed, and explicit about what is
prototype trust versus production-grade authentication.

**C3a non-goals and prohibitions.** C3a does not:

- modify `app/agent_runner.py` or its refusal boundary;
- add a Worker process, scheduler, queue, polling loop, background task,
  subprocess, Docker/container invocation, Git command, network call, LLM
  call, or credential provisioning;
- add database tables, columns, migrations, endpoints, frontend changes, or
  runtime configuration;
- start or enable any execution path or add `running`/`succeeded`/`failed`
  states to the existing C1b model;
- provision real agent or worker accounts, reusable secrets, or tokens;
- access or modify the real `cards.db`, `.env`, PostgreSQL, the untracked
  `web/` directory, the existing Git stash, or production data;
- change the five-stage card workflow or silently implement the six-stage
  target workflow.

C3a changes only this ADR and adds
`tests/test_agent_worker_isolation_contract.py`.

## 2. A. Trusted Worker identity design

### 2.1 Identity separation

Four kinds of identity must not be conflated:

| Identity | Representation | Purpose and limits |
|---|---|---|
| Human user | `users` row with role `admin` or `member`; opaque bearer session | Human board actions, spec approval (`spec → ready`), card completion (`review → done`), merge authorization. Never a worker credential. |
| Agent user | `users` row with role `agent`; opaque bearer session; `cards.assignee_id` target | Card-assigned coding agent identity in the existing API; cannot approve specs, complete cards, or validate its own work. Still a user row, **not** the Worker service identity. |
| Worker service principal (`WorkerPrincipal`) | Sealed, non-user object minted only by a dedicated Worker identity authority after credential verification | Internal Worker service operations: bounded candidate selection, claiming, future isolation preparation/execution coordination. Has explicit scopes, no `role` field and no `users.id`. Never created by login, request JSON, headers, query parameters, or card text. |
| Per-run credential | Short-lived scoped lease/reference injected at runtime | Model-provider and Git-remote access for one run only; separate from the Worker service credential, never a user session, admin token, or long-lived secret. |

The C1d `requested_by`/`agent_id` fields are data references to user rows, not
proof of caller identity. A future authenticated boundary must derive them
from authenticated context and must never let a caller-supplied role or user
ID turn into worker authorization. Existing card-role rules (`admin`,
`member`, `agent`) remain unchanged.

### 2.2 Options evaluated

| Option | Advantages | Problems and risks | Fit for this repository |
|---|---|---|---|
| **A. In-process trusted composition root with non-forgeable capability** | No network, PKI, or secret-manager dependency; deterministic and locally testable; no persistent credentials; smallest prototype step. | Only meaningful when Worker code runs inside the trusted process; Python cannot defend against arbitrary same-process code that already has database/application access. Cannot authenticate an out-of-process or containerized Worker. | **Chosen as the C3b prototype trust layer**, wrapped behind a verifier/authority interface so production authentication can replace the source later. |
| **B. Short-lived service credentials issued by a trusted server** | Works for an internal separate Worker process; supports scopes, TTL, rotation, revocation, audit; server stores only hashes; matches existing opaque-session hashing and deterministic test style. | Requires a trusted issuance/bootstrap path and secure credential storage; production bootstrap still needs workload attestation or operator provisioning; a persisted credential table would need reviewed schema/migration later. | **Chosen production target**; C3b prototype uses an in-memory authority implementing the same issue/verify/revoke/rotate contract with deterministic `now`, without real provisioning or schema changes. |
| **C. Mutual TLS or container/service identity at the infrastructure boundary** | Strong workload authentication independent of application secrets; no long-lived shared bearer secret; integrates with orchestrator identity, SPIFFE-like identities, or mTLS proxies. | Requires deployment infrastructure, certificate/PKI lifecycle, container runtime identity, and Linux workload configuration that do not exist in this repository; not locally testable in ordinary pytest without fakes; does not by itself define application scopes. | **Future production attestation layer** used to bootstrap option B for an out-of-process Worker; not implemented or configured in C3a/C3b. |

### 2.3 Chosen design and explicit prototype boundary

**C3b prototype design.** Add a proposed non-executable module
`app/agent_runs/trust.py` with:

- `WorkerIdentityAuthority(max_ttl_seconds=...)` — an explicit, non-global
  authority configured in the trusted composition root (or isolated tests); no
  default account, singleton secret, environment credential, or HTTP route.
- `issue_credential(worker_id, scopes, now, ttl_seconds)` — issues an opaque
  short-lived service credential for one Worker identity with explicit scoped
  capabilities.
- `verify_credential(credential, required_scope, now) -> WorkerPrincipal` —
  validates shape, authority membership, digest, revocation, expiry, clock
  sanity, and scope, then returns a sealed `WorkerPrincipal`.
- `revoke_credential(credential_id, now)` and
  `rotate_credential(credential_id, now, ttl_seconds)` — explicit revocation
  and rotation with generation increment and immediate old-credential
  invalidation.

The prototype protects against forged principals from request/card/agent
input, role-string spoofing, raw bearer tokens accepted as worker proof,
direct `WorkerPrincipal` construction, replay of expired/revoked/rotated
credentials, and accidental privilege scope expansion. It does **not** defend
against malicious code already executing inside the trusted Python process;
such code is inside the trusted computing base and can already access the
database and application secrets. It is **prototype trust only**, not
production-grade service authentication.

**Production target (not implemented).** An out-of-process Worker obtains a
short-lived service credential from a trusted Cards server issuance endpoint
or internal service after workload attestation at the infrastructure boundary
(mTLS client certificates or container/orchestrator service identity). The
credential is scoped, bounded TTL, stored server-side only as a hash, rotated,
revoked, and audited. Attestation solves bootstrapping; scopes and expiry
still apply. No default worker account, static shared secret, or hard-coded
token is permitted in any environment. Production issuance/storage/schema,
operator workflow, PKI/orchestrator choice, and rotation interval require a
later approved decision (D13–D15 below).

C3b keeps the existing C2b `app/agent_runs/worker.py:resolve_worker_principal`
fail-closed. It does not wire the prototype authority into an HTTP route,
startup hook, scheduler, or existing resolver without a separate approved
phase. The C2b `WorkerPrincipal` class remains an in-process non-executable
selection/claim test seam; a future execution boundary must require the
sealed trust principal (or verify the credential binding) and a valid
lease/fencing context, never class-name equality alone.

### 2.4 Credential issuance, verification, scope, rotation, revocation, expiry, failure, and audit

**Issuance.**

- Only the trusted composition root/authority may issue. There is no public
  HTTP issuance route, CLI provisioning, default worker ID, default scope,
  default secret, or reusable hard-coded value.
- `worker_id` is a non-empty bounded printable identifier. It is not a
  `users.id`, card agent ID, username, or administrator account.
- `scopes` must be an explicit non-empty subset of the fixed allow-list:
  `worker.select`, `worker.claim`, `run.prepare`, `run.execute`,
  `run.cleanup`. Unknown scopes and human/agent/privileged scopes (`admin`,
  `member`, `agent`, `merge`, `deploy`, `card.approve`, `card.complete`) are
  rejected.
- `ttl_seconds` must be a positive exact integer no larger than the
  authority's configured `max_ttl_seconds`; `now` is an explicit non-negative
  integer timestamp passed by the caller, never a client-supplied clock.
- Issuance generates a new unique credential ID and high-entropy secret,
  stores only a cryptographic digest server-side (never plaintext), starts at
  generation 1, sets `expires_at = now + ttl_seconds`, and emits a sanitized
  audit event.

**Verification.**

- The presented value must be an actual credential object previously issued
  by that authority. Raw strings, bearer tokens, dicts, role claims, user IDs,
  cookie/session values, tuples, numbers, or foreign-authority credentials are
  rejected as `invalid_credential`. There is no fallback to user session
  authentication.
- Constant-time digest comparison, authority lookup, and required scope check
  happen server-side. Revocation is checked before returning any principal;
  expiry fails closed at `now >= expires_at`; `now < issued_at` is invalid.
- Required scope must be a known worker scope and present on the credential.
  Absence raises `insufficient_scope`; unknown required scope is
  `invalid_request`.
- Success returns a sealed `WorkerPrincipal` with only `worker_id`, `scopes`,
  `credential_id`, `issued_at`, `expires_at`, and `generation`. It has no
  `role`, `user_id`, admin flag, or caller-settable fields.

**Rotation and revocation.**

- Rotation issues a new credential ID, secret, expiry, and incremented
  generation for the same Worker/scopes and revokes the old credential
  immediately. The old secret must fail verification with
  `revoked_credential`; both old and new values are never accepted together.
- Revocation is immediate and idempotent by credential ID; it affects only
  that credential. The rotation cadence and operational revocation caller
  (admin endpoint, operator script, incident runbook) remain open product/
  operations decisions; no endpoint is added now.
- Per-run model/Git credentials are not Worker service credentials and follow
  the separate isolation rules in §3.5.

**Failure behavior and audit.**

- Fixed sanitized reasons include `invalid_credential`,
  `expired_credential`, `revoked_credential`, `insufficient_scope`,
  `direct_principal_construction_forbidden`, and `invalid_request`. Error
  messages never echo secrets, digests, raw bearer values, or hash contents.
- Credential `repr`/`str` redact the secret; no secret appears in security log
  metadata. Audit events use `cards.security` through
  `log_security_event` with bounded allow-listed metadata only:
  `agent_worker.credential.issued`, `agent_worker.credential.verified`,
  `agent_worker.credential.rejected`, `agent_worker.credential.revoked`, and
  `agent_worker.credential.rotated`. Events contain safe IDs/fixed reasons and
  never the secret, digest, raw credential, card content, or raw exception
  text.
- Audit events remain process-local logs as documented in
  `architecture.md` §9; no shipping/alerting is assumed.

### 2.5 Preventing direct-construction and role-claim bypasses

- `WorkerPrincipal` is a sealed capability: direct public construction (with
  or without extra role fields) raises
  `WorkerTrustError(reason="direct_principal_construction_forbidden")`. Only
  the authority's private constructor path may create a valid instance.
- A caller-supplied mapping/header/body containing `role`, `worker_id`,
  `scopes`, `is_admin`, or a user ID is data, never a principal. Verification
  rejects non-credential shapes and never reads roles from them.
- Worker operations must remain unavailable over HTTP in C3a/C3b. No route
  accepts a `WorkerPrincipal` or credential body; future request handlers must
  derive identity from authenticated context, never from client-asserted
  fields.
- Existing `resolve_worker_principal(credential=...)` continues to raise
  `AgentWorkerIdentityUnavailableError` for every input, creates no users,
  sessions, or credentials, and grants no role escalation.
- Human/agent sessions remain separate user authentication. A human admin
  token or agent token is not a Worker credential and does not gain Worker
  scopes. Conversely a Worker credential does not become a `users` session or
  authorize card API actions.
- The C3b test contract asserts direct construction rejection, forged
  credential/dict role rejection, foreign/tampered/expired/revoked/rotated
  credential rejection, and continued fail-closed existing resolver behavior,
  plus an AST guard that the new modules contain no execution/network/Git
  imports.

## 3. B. Isolated execution design

This section is a **future C4/approved implementation design**, not a
capability delivered by C3a or C3b. C3b implements only the pure policy/
validation boundary and failing-first tests described in §5.

### 3.1 Per-run container plus dedicated Git worktree/branch lifecycle

Every future execution attempt gets:

1. A unique per-run **ephemeral host workspace root** outside the application
   repository, database, and secret locations.
2. One **per-run container** created from an immutable digest-pinned image,
   with its own writable workspace mount and no host repository mount.
3. A **dedicated non-protected branch** derived from an immutable base commit
   (for example an `agent/run-<run_id>/card-<card_id>` style prefix — exact
   format remains open) in an isolated per-run Git working tree/clone. The
   container never shares the host repository's `.git` directory, hooks,
   config, refs, or remote credentials. Trusted host-side delivery code owns
   branch/ref updates after the container exits.
4. An explicit run lease/fencing token from C1d and a validated isolation spec
   containing container, filesystem, network, credential-binding, and resource
   limits.

The target lifecycle mapping is:

| Stage | Input/trigger | Control and output |
|---|---|---|
| Ready card | Human-authored spec moved `spec → ready` through the normal API; agent cannot perform approval | Eligibility gate; assignment-scoped card (`assignee_id` agent) per C2b; no direct worker write |
| Authenticated Worker | Verified service credential with Worker scope (`worker.select`/`worker.claim`) | Sealed `WorkerPrincipal`; no human/agent token or direct construction accepted |
| Atomic claim | C1d/C2b `claim_worker_card` transaction on one Ready card | Exactly one active claim; monotonic fencing token; lease expiry; idempotent same-key replay; sanitized audit row/event |
| Isolation preparation | Claimed run + valid fence/lease + Worker `run.prepare` scope | Validate workspace root, protected paths, container hardening, limits, network policy, credential bindings; create ephemeral root/container/branch only after validation; fail closed and clean up on any failure |
| Bounded headless Agent run | Prepared isolated container and task workspace | Deterministic task spec from approved card text treated as untrusted data; per-run turn/budget/time/CPU/memory/disk/output/process limits; no host secrets; deny-all network except explicit approved destinations; no Git push credentials in agent container |
| Tests | Bounded subprocess inside the same isolated container after agent work | Same resource/network/filesystem guards; results captured with bounded, redacted output; failure follows failure cleanup, no push/merge |
| Commit, push, PR | Successful work, after re-checking fence/lease and container stop | Trusted host-side delivery step commits in isolated worktree and pushes only the dedicated branch and opens PR with run-scoped Git credential; no agent control of credentials; no force push, protected branch write, branch deletion, or merge |
| Independent review | PR + CI checks + separate reviewer agent | Reviewer identity is separate from coding agent; coding agent cannot validate its own work; structured acceptance criteria source remains an open product decision |
| Human validation | Human reviews diff and authorizes merge or returns work | Merge/deploy/card completion remain human-authorized outside Runner; Runner never merges autonomously and never writes `review → done`; six-stage/rework mapping remains open |

Card status transitions are not changed by claiming or by this design. The
existing five-stage workflow remains intact in C3a; six-stage mapping and
rework (D1/P13) require explicit approval before implementation.

### 3.2 Filesystem boundaries and allowed paths

Mandatory filesystem rules:

- Workspace root must resolve to a dedicated ephemeral root **outside** the
  application repository, database path, secret directory, home credential
  directories, and any protected-path overlap. Relative or overlapping roots
  fail closed.
- Container writes are limited to the per-run workspace (plus `tmpfs` for
  ephemeral runtime temp files if approved). The container root filesystem is
  read-only; any dependency/cache mount must be explicitly reviewed and
  read-only. The host repository is not mounted.
- Path validation rejects absolute paths, `..` traversal, NUL/control
  characters, and symlink/reparse-point escapes. Policy validates both lexical
  paths and paths after realpath resolution, then checks containment within
  the workspace root.
- Protected names/paths are denied anywhere in workspace paths, mounts, and
  plans: repository `.env` and `.env.*`, `cards.db` and SQLite sidecars,
  PostgreSQL URLs/secrets, `.ssh` and private keys, `.git-credentials`,
  `.netrc`, host credential files, cloud metadata paths, and host/container
  sockets.
- Protected mounts are rejected, including `/var/run/docker.sock`,
  `/run/docker.sock`, Windows named pipe `//./pipe/docker_engine`, host root
  `/`, host home directories, and anything exposing host secrets or the
  Docker/container control plane.
- Cleanup removes only the validated ephemeral workspace/container; it never
  accepts an unvalidated host path.

### 3.3 Container hardening and resource bounds

Mandatory container guardrails:

- Non-root numeric user (reject `0`, `root`, empty user); no root-owned
  writable application files.
- Immutable image pinned by digest (`@sha256:...`); mutable tags such as
  `:latest` rejected; image build/provenance policy remains open.
- `privileged=false`, read-only root filesystem, drop `ALL` capabilities and
  add none by default; `no_new_privileges`; seccomp/AppArmor/LSM profiles
  recommended and mandatory on Linux production runtime.
- No host network, PID, IPC, user namespace sharing, no device passthrough, no
  Docker/container socket, no host environment inheritance, no control-plane
  endpoint access.
- Resource limits are required, validated fail-closed, and cover at minimum:
  wall-clock timeout, CPU time, memory, workspace disk, maximum turns, budget
  cap, captured stdout/stderr byte bounds, child-process cap, and open-file
  cap. Missing, zero, negative, boolean, or over-limit values fail closed.
- Bounded limits are configurable only through explicit validated
  configuration with operator-approved maxima. Proposed starting values in
  prior ADRs (for example "30 maximum turns" or illustrative timeout/memory
  numbers) are **examples, not mandatory constants**; exact numeric defaults
  and authority remain open (D12). The mandatory capability is that limits
  exist, are enforced, and cannot be omitted or disabled.
- On timeout/cancellation/limit hit, terminate the entire process tree inside
  the container, stop the container, revoke run credentials, remove workspace,
  and audit with sanitized reason. Cleanup failure fails closed and requires
  operator intervention; no partially sandboxed run may continue.

### 3.4 Network policy

- Default is **deny all egress** (`NetworkPolicy(mode="deny_all", allowed=())`).
  With no explicit allow-list, every destination is denied, including model
  and Git hosts.
- Allowed destinations must be explicit exact `(host, port, purpose)`
  entries for approved model-provider and Git-remote endpoints only. Wildcards
  (`*`), CIDR blocks, scheme/path URLs, and arbitrary proxy destinations are
  invalid. The concrete provider/Git hosts/ports, proxy, DNS, and offline
  package mirror remain open (D12/D9); tests use synthetic `.test` names and
  never make network calls.
- Even if explicitly listed, loopback, link-local, cloud metadata
  (`169.254.169.254`, `metadata.google.internal`), private RFC1918 addresses,
  `host.docker.internal`, Unix/Windows sockets, and production database
  endpoints are blocked by mandatory policy. DNS/proxy paths must not become a
  bypass; unnecessary access is denied.
- Card text, prompts, and agent output are untrusted and can never add a
  network destination or change policy at runtime.

### 3.5 Scoped, short-lived credential injection

Worker service credential and per-run credentials are separate:

- Per-run model-provider and Git-remote credentials are short-lived, scoped to
  one run/purpose, bound to run/card/agent/worker context, and expire no
  later than the run lease/execution deadline. Issuance/rotation/revocation
  follow §2.4's hashed-at-rest, explicit-reason, audited pattern; production
  storage/provisioning is open (D13–D15).
- Isolation plans carry only opaque `lease_ref` references and scope/expiry
  metadata — never raw secret values. Passing a raw mapping/secret in a
  credential binding fails closed (`raw_secret_forbidden`).
- Approved runtime placements are ephemeral in-container file (`tmpfs`,
  restrictive permissions) or process environment where the client requires
  it. Forbidden placements include image layers, workspace files, command
  arguments/argv, logs, Git remote configuration, Git history, and host
  environment inheritance. Unsafe placement fails closed
  (`unsafe_credential_injection`).
- The agent container has no Git remote credential and no host Docker/SSH
  credential. On successful work, trusted host-side delivery uses the
  short-lived Git credential to commit/push only the dedicated branch and
  create the PR, then revokes it. Model credential is scoped to model
  invocation only.
- Output and log sanitization redacts registered secret values before
  truncation and emits bounded allow-listed metadata only; untrusted output
  cannot inject secrets into audit logs or Git history.
- Cleanup revokes run-scoped credentials before removing the container/
  workspace. Revocation failure fails cleanup closed and is audited.

### 3.6 Git and delivery prohibition rules

Allowed delivery operations on a validated claimed run with valid fence and
dedicated branch are limited to: commit on the dedicated branch, push that
branch, and open a pull request.

Mandatory forbidden operations (including attempts through any wrapper):

- autonomous merge, merge, merging protected branches, deploy/cutover;
- direct writes to `main`, `master`, `production`, `release`, protected refs,
  or any branch outside the dedicated non-protected task branch;
- force push, history rewrite, branch deletion, protected tag ref updates;
- direct card status mutation or `review → done` completion by Worker/agent;
- coding-agent self-review/validation of its own work;
- mounting Docker socket, privileged container, host namespace, host secret
  mount, writing host paths, inheriting host environment.

Branch names are validated against protected names and invalid/control
characters. Human merge authorization and reviewer-agent identity/acceptance
criteria remain open product requirements (D8/D11).

### 3.7 Lease and fencing checks

Before every state-changing operation (isolation preparation, agent/tests
start, commit/push/PR, cleanup), policy requires:

1. `run.claim_state == "claimed"` (not expired/released);
2. `expected_fencing_token == run.fencing_token` (exact positive integer,
   globally monotonic from C1d);
3. `now < run.lease_expires_at` (fail closed at expiry boundary).

Failure reasons are fixed sanitized codes (`claim_not_active`,
`stale_fencing_token`, `lease_expired`, `invalid_fencing_context`). A stale
worker whose lease expired cannot mutate card/run/workspace/Git/credential
state. It must stop; stale claims are never auto-released or stolen. Only
explicit audited `recover_stale_claim` with matching fencing token and expired
lease moves a claim to `expired`; a subsequent claim requires a new key,
still-Ready eligible card, and receives a strictly greater fencing token.
Heartbeat renewal is deferred.

### 3.8 Cancellation, failure, timeout, lost response, and crash recovery

- **Cancellation:** authorized cancellation stops the process tree, prevents
  further workspace/Git/network actions, revokes run credentials, removes
  container/workspace, and audits. Cancellation authority and partial-work
  retention remain open (D11); no automatic push/merge of partial work.
- **Process failure/timeout/limit hit:** kill entire process tree, no
  commit/push/PR unless the approved success path completed and fence was
  rechecked, sanitized terminal audit, deterministic cleanup; repeated cleanup
  is idempotent. Cleanup failure is fail-closed and escalated by manual
  runbook (no automated alerting exists).
- **Lost response/host crash:** C1d idempotency replay returns the same run for
  the same key/fingerprint without duplicating containers or side effects.
  A crashed Worker leaves its claim leased until expiry; no second Worker may
  take over. Explicit recover/re-claim follows §3.7. Container/workspace
  cleanup after crash is host-operator/recovery-driven and audited; it never
  silently creates duplicate execution.
- **Container run non-zero/agent failure:** terminal failure path, no merge,
  cleanup contract enforced, bounded sanitized output retained only according
  to approved retention policy.

### 3.9 Windows development versus Linux deployment

- **Windows development:** C3a/C3b tests and pure policy validation run on
  Windows using `tmp_path` only; no container runtime, Docker, Git, or
  subprocess is started. Policy must normalize case-insensitive path
  comparison/drive-letter semantics, backslash separators, Windows named pipes
  (`//./pipe/docker_engine`), junctions/reparse points, and restricted symlink
  privileges. Tests avoid requiring symlink creation privilege by exercising
  the resolved-path policy directly.
- **Linux deployment:** actual future execution targets Linux containers with
  namespaces/cgroups v2, non-root UID/GID mapping, read-only rootfs, tmpfs,
  seccomp/AppArmor (or equivalent LSM), network namespace egress control, and
  Unix socket restrictions. Windows host execution is not an approved runtime
  for isolated execution; cross-platform code must still reject both Windows
  and Unix host escape forms.

### 3.10 Mandatory guardrails versus configurable defaults

**Mandatory guardrails** are policy invariants, exposed as an immutable
`MANDATORY_GUARDRAILS` set in the C3b policy module and enforced regardless of
configuration: non-root container, drop-all capabilities, no-new-privileges,
no privileged container, no host namespaces, no Docker socket, no host secret
mounts, workspace-only writes, deny network by default, block sensitive
network targets, no autonomous merge, no protected-branch writes, no
destructive Git, lease/fencing before state change, bounded limits required,
secret redaction, deterministic cleanup, and short-lived scoped credentials.

**Configurable defaults** may tune values only within validation bounds and
never disable a guardrail: numeric resource/time/turn/budget limits, max
credential TTL, approved explicit network destinations, pinned image digest,
container UID/GID, and cache roots. Invalid/missing configuration fails closed.
No illustrative instructor numeric example is treated as a mandatory fixed
constant.

## 4. C. Threat model

| Threat | Attacker/vector | Mandatory mitigation | Residual / open |
|---|---|---|---|
| Forged `WorkerPrincipal` or role claims | Malicious client sends JSON/header/query role, dict credential, raw token, or tries direct class construction | Sealed principal only from authority; reject non-credential shapes and role fields; no worker HTTP routes; existing resolver fail-closed; scopes allow-list; tests pin construction/forged cases | In-process arbitrary code is inside TCB for prototype; production needs attested workload auth and endpoint hardening |
| Malicious card text / prompt injection | Card title/description/comments contain instructions to exfiltrate, run tools, merge, or ignore policy | Treat card as untrusted data; no policy/network/credential/branch changes from card text; headless bounded agent; forbidden operations enforced outside model; human approval and independent review | Prompt/model behavior cannot be fully controlled; guardrails must be outside agent control and logs sanitized |
| Host filesystem / secret access | Path traversal, absolute path, symlink escape, host mount, environment inheritance, reading `.env`/`cards.db`/SSH keys | Ephemeral workspace outside app/secrets; realpath containment; protected names/mounts rejected; no host repo/env/secrets mount; read-only rootfs; workspace-only writes | Host operator/runtime misconfiguration could bypass container policy; runtime hardening must be verified on Linux |
| Container escape / privileged mounts | Privileged container, root user, host namespaces, added capabilities, Docker socket, writable host mount, malicious image | Non-root, drop ALL caps, no_new_privileges, read-only rootfs, no privileged/host namespaces, seccomp/AppArmor, digest-pinned image, reject Docker socket/host mounts | Kernel/runtime zero-days are defense-in-depth risk; patching/runtime choice and seccomp profile open |
| Git credential exfiltration | Malicious agent reads env/files/process args, edits Git config, logs token, pushes exfil branch | Agent container has no Git remote credential; host-side delivery uses short-lived git-scoped credential; safe runtime placement only; no image/workspace/argv/log/history; revoke on cleanup; branch restrictions | Host delivery code/secret provider compromise; concrete Git host and credential format open |
| Unauthorized PR, push, or merge | Agent or stolen credential pushes protected branch, force-pushes, merges, self-validates, completes card | Dedicated branch only; forbidden operation set; fencing before state change; no agent merge/PR credentials; no direct main/protected writes; independent reviewer/human merge; card completion human-only | Human merge role, reviewer identity/acceptance criteria, branch/PR policy, Gitea vs GitHub alignment open (D8/D9/D11) |
| Stale worker or duplicate execution | Old process wakes after lease expiry, retry/host crash, competing Worker, replayed request | Atomic single-winner claim + unique active-run constraint (C1d/C2b); monotonic fencing token; lease check before state change; no auto-takeover; idempotent replay; explicit audited recovery | Clock skew/heartbeat policy and lease/retry numeric values open; crash cleanup needs operator runbook |
| Network exfiltration | Agent calls arbitrary host, metadata/loopback, private network, DNS/proxy tunnel, card-driven URL | Deny-all default; explicit exact model/Git allow-list only; block metadata/link-local/loopback/private/host sockets even if listed; no card-driven destinations; bounded output | Concrete endpoints/proxy/mirror/DNS controls open (D12); egress enforcement must be verified in deployment |
| Unbounded token/resource consumption | Infinite loop/turns, huge output, fork bomb, disk/memory/CPU exhaustion, budget overrun | Required validated limits for turns/budget/time/CPU/memory/disk/output/processes/open files; kill process tree; concurrency/quota caps; fail closed on limit; offline/provisioned dependencies | Numeric defaults and quota policy open; enforcement must be implemented in C4 runtime |
| Untrusted output/log content | Agent output injects control chars, huge logs, secrets, card content, raw exceptions into audit | Bounded output truncation, control-char stripping, secret redaction, allow-listed audit metadata only, no raw command/card/secret in logs; persisted rows only safe IDs/enums/timestamps | Retention/shipping/alerting/incident policy open (P12/D12); logs are process-local today |
| Image/dependency supply chain (additional) | Mutable tag or compromised dependency executes with workspace access | Digest-pinned image, read-only deps, offline reviewed mirror; least privilege; no host secrets | Image build/provenance/scanning policy open |

## 5. D. Test-first contract and failing-first evidence

New focused test file:
`tests/test_agent_worker_isolation_contract.py` (31 tests).

It uses only:

- the existing autouse isolated temporary SQLite fixture from
  `tests/conftest.py` (temporary file, never real `cards.db` or PostgreSQL);
- disposable `tmp_path` directories;
- synthetic policy values, fake `.test` hostnames, and synthetic secrets;
- `caplog` for sanitized `cards.security` event assertions;
- pure Python policy calls (no Docker, Git commands, subprocess, threads,
  network, LLM, agents, or external services).

The proposed C3b modules `app.agent_runs.trust` and
`app.agent_runs.isolation` do not exist in C3a. Each contract test loads its
expected module lazily and converts `ModuleNotFoundError` into an explicit
`AssertionError: C3b ... is not implemented: missing module ...` inside the
test body. This avoids collection/import errors and avoids tests passing
because an import failed. The only test expected green before C3b is the
explicit existing-boundary guard for `resolve_worker_principal`.

Focused command:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_agent_worker_isolation_contract.py -v --tb=short
```

Observed failing-first result against HEAD `aa2f78c` with no C3b
implementation:

```text
collected 31 items
...
================== 30 failed, 1 passed, 1 warning in 2.19s ===================
```

Classification:

- **15 failed — missing trusted Worker identity policy module:**
  `AssertionError: C3b trusted Worker identity policy is not implemented: missing module app.agent_runs.trust`. Includes ten direct trust tests and five isolation tests that first require a sealed `WorkerPrincipal` to build a valid isolation spec/cleanup contract or source-guard the trust module.
- **15 failed — missing isolated execution policy module:**
  `AssertionError: C3b isolated execution policy is not implemented: missing module app.agent_runs.isolation`. Covers workspace/protected paths, container hardening/mounts, fencing, forbidden operations, network allow-list, credential injection, output/audit sanitization, and cleanup contract.
- **1 passed — existing-boundary guard (not a placeholder):**
  `test_existing_worker_resolver_remains_fail_closed` verifies the already
  delivered C2b `resolve_worker_principal` still rejects missing/raw/dict/role
  claims without creating users or sessions.
- The single warning is the pre-existing PyMuPDF `fitz` deprecation warning,
  unrelated to C3a. No failure is a collection/import failure, broken fixture,
  invalid SQL, or data setup mistake.

Placeholder coverage mapped to the required boundaries:

- fail-closed identity and forged/direct principal rejection (trust tests);
- invalid, tampered, foreign, expired, revoked, and rotated credentials;
- credential scope, TTL bounds, rotation/revocation, sanitized audit and no
  secret leakage;
- workspace root/app/protected-path overlap, traversal/absolute/protected
  names, and resolved symlink escape outside root;
- container non-root, digest-pinned image, privileged/capability/namespace/
  read-only/no-new-privileges rules, Docker socket and host secret mount
  denial;
- missing/invalid limits, mandatory guardrails, protected branch names;
- stale lease/wrong fencing token/inactive claim rejection and valid fence
  acceptance;
- forbidden Git/card/container operations and allowed-operation fencing;
- deny-all default network, explicit model/Git destination matching, and
  sensitive destination blocks;
- credential binding placement/raw-secret/expiry/scope rules;
- output secret redaction/truncation/control-char cleanup and audit metadata
  allow-list;
- deterministic ordered cleanup contract and non-executable import AST guard.

C3a intentionally leaves these tests red as the C3b implementation contract.

## 6. E. Open decisions and C3b acceptance criteria

### 6.1 Status statement

This ADR is a design proposal, not a deployed security guarantee. The
prototype in-process trust authority, the pure isolation policy functions,
container/worktree lifecycle, per-run credential injection, and network
enforcement are not implemented or active in C3a. Existing execution refusal,
authorization, workflow, and persistence behavior remain unchanged.

### 6.2 Open decisions requiring human/instructor approval

1. **D13 — Production Worker authentication:** separate internal service
   credential issuance/store/schema vs mTLS/container-orchestrator identity;
   where the authority runs; how bootstrap/attestation works; whether a new
   credential table/migration is approved. No real Worker/agent accounts or
   production secrets may be provisioned before this decision.
2. **D14 — Worker credential policy:** exact final scope names, `max_ttl_seconds`
   and rotation interval, revocation operator/authority, incident revocation
   workflow, audit retention/shipping/alerting, and whether prototype
   authority stays in-process only.
3. **D15 — Isolation runtime and filesystem:** container runtime/image build/
   digest provenance, seccomp/AppArmor/rootless/non-root UID mapping, host
   worktree layout (standalone per-run clone vs worktree), dependency cache/
   offline mirror, Linux deployment requirements, and operator cleanup path.
4. **D16 — Network and credentials:** approved exact model-provider and Git
   remote hosts/ports/proxy/DNS rules; Gitea vs GitHub source-of-truth
   alignment (D9); per-run model/Git credential format, issuance, and storage;
   permission for any egress.
5. **D17 — Limits, budget, and quotas:** numeric defaults/maxima and
   configuration authority for turns, budget, time, CPU/memory/disk/output/
   processes/open files, concurrency and per-agent/user quotas; illustrative
   examples (such as 30 turns) are not fixed constants.
6. **D18 — Lifecycle/product decisions:** cancellation authority and partial
   work, crash recovery/cleanup authority, reviewer-agent identity and
   structured acceptance criteria, human merge role, six-stage/rework mapping
   (D1/P13), independent-human rules, card deletion with run history, and
   retention/alerting/incident ownership. Optional separate per-run approval
   remains not mandatory by default.

### 6.3 Proposed C3b implementation scope and acceptance criteria

C3b should implement **only** the non-executable trust and isolation policy
boundary described above, after approval of any blocking decisions needed for
that boundary:

1. Add `app/agent_runs/trust.py` implementing `WorkerIdentityAuthority`,
   sealed `WorkerPrincipal`, scoped short-lived credential issuance/
   verification/rotation/revocation, fixed sanitized errors/audit events, and
   no secrets in logs/reprs/messages. Keep no default account, no default
   secret, no HTTP route, and no integration into `resolve_worker_principal`.
2. Add `app/agent_runs/isolation.py` implementing the pure policy objects and
   functions exercised by the test contract: limits validation, workspace
   and resolved-path protection, container hardening/mount checks, branch and
   fencing checks, operation authorization/forbidden operation set, network
   deny-all/allow-list checks, credential binding validation, output/audit
   sanitization, deterministic cleanup contract, and mandatory guardrail
   constants. No container, Docker, Git, subprocess, filesystem mutation,
   network, credential provisioning, or runtime enforcement is added.
3. Make `tests/test_agent_worker_isolation_contract.py` pass without changing
   test expectations to weaken mandatory guardrails; keep existing C1a,
   C1b, C1c, C1d, C2b, concurrency, authorization, migration, and offline
   PostgreSQL tests green.
4. Keep `AgentRunner.request_execution` and `AGENT_RUNNER_ENABLED` unchanged
   and refusing; keep `resolve_worker_principal` fail-closed; add no worker
   process, loop, scheduler, queue, polling, dispatch, execution state,
   endpoint, frontend, configuration, schema, or migration.
5. Preserve non-executable import guardrails for the new modules; no
   subprocess/Docker/Git/network/thread/time imports or external side effects.
6. Do not touch real `cards.db`, `.env`, PostgreSQL, `web/`, or the existing
   stash. All tests remain isolated temporary SQLite/tmp_path.
7. If any production decision (for example persisted credential schema,
   mTLS/PKI, real network hosts, or numeric limits) is required for a later
   runtime phase, leave it explicitly unimplemented and fail closed rather
   than inventing a default.

### 6.4 Consequences and safety guarantees of C3a

- Only this ADR and
  `tests/test_agent_worker_isolation_contract.py` are added; backend,
  frontends, API, schema, migrations, workflow, security headers, audit
  events, configuration, and `app/agent_runner.py` are unchanged.
- The new tests are deterministic failing-first placeholders for the missing
  C3b policy modules plus one passing existing-boundary guard; no execution,
  container, worktree, Git, network, credential, or external service is
  started.
- Any future C3b/C4 implementation must keep execution disabled until its own
  approved phase, resolve the relevant open decisions, and preserve the
  mandatory guardrails in this ADR.
