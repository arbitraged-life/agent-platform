# Execution Router v1.2.0

A shared decision skill and dependency-free local handoff supervisor. Connected
tools, CLI coding agents, and remote services are peer execution surfaces over
the same authoritative repositories and systems. The router does not replace
host routing, a coding harness, or an OS sandbox. Concrete host procedures live
in linked adapters; private transport and provider choices remain consumer-owned.

## Execution model

The system that owns the state remains authoritative regardless of which executor
performed the work. Select by capability, locality, lifecycle, material cost and
user preference within the current authorization and host boundary. An owning
connector can complete app-owned actions; a coding agent can provide repository
harnesses, local test loops, or resumable execution. Handoff is a routing choice,
not an escalation hierarchy or a grant of authority.

### Direct-local transport selection

Transport preference is consumer-owned deployment policy. The reusable
`routeTask` decision stops at `direct-local` with routing contract v2, or
`chatgpt-local` with the default legacy v1 contract. Transport sub-selection
within that route is performed by the consuming controller using its trusted
configuration rather than a universal private/direct or hosted preference.

Treat the selected transport and target device as part of the execution context:
different devices may intentionally expose different filesystems, permissions,
or sandboxes. A fallback used for replay must resolve to the same target device.
Changing target devices is a new explicitly authorized operation, not a retry.
Before same-device replay, establish that the original invocation has terminated,
or use an idempotency/operation-status mechanism that makes replay safe; then
inspect authoritative target state. Transport selection does not change
ownership, authorization, or approval boundaries.

### Routing contract compatibility

`route --facts FILE` and `routeTask(facts)` select routing contract v2 only
when `facts.contract_version` is the JSON number `2`. An omitted version or
the number `1` uses the existing v1 behavior and labels. Other versions,
including strings and null, fail closed. Route labels map as follows:

| Meaning | v1 (default) | v2 |
| --- | --- | --- |
| Owning tool | `chatgpt-native` | `owner-tool` |
| Direct local tool | `chatgpt-local` | `direct-local` |
| Separate executor | `local-agent` | `delegated-agent` |
| No authorized path | `needs-user` | `needs-user` |

Both contracts accept optional `native_available` and `local_available`
capabilities and `authority_blocked`. When supplied, these must be JSON
booleans; authorization denial always returns `needs-user`, regardless of
available tools. Optional delegation additionally requires a recognized
`delegate_reason` (`missing-capability`, `execution-lifecycle`,
`local-harness`, or `explicit-user-choice`) and nonblank `delegate_detail`.
Neither complexity alone nor an unrecognized reason authorizes a handoff.

V2 adds independent `delegate_available` and `host_delegation_required`
booleans. The first describes an actual available separate executor, which
can be remote even when `local_available` is false; local tool availability
does not imply delegated executor availability. A host-required task boundary
is itself a concrete reason to delegate when that executor is available.
Otherwise the router returns `needs-user`, never an owning tool or direct call.
This implementation refuses both v2-only fields under contract v1, even when
false. Older installed implementations can ignore unknown fields, so callers
must verify the exact installed executable before using v2. A non-executing
route probe with `contract_version:2`, `host_delegation_required:true`,
`delegate_available:true`, `native_available:true` and `local_available:true`
must return `delegated-agent`. Reject errors, legacy labels and other outcomes;
never dispatch host-bound work from an unverified result. Source publication
does not establish this installed capability. The routing contract does not
itself authorize a launch or bypass task, policy, or approval checks.

V2 availability describes eligibility for the exact operation. A trusted host
adapter applies the consumer's locality preference before calling `routeTask`.
For example, a cloud-first adapter passes `local_available: false` for
portable work even with a reachable local shell. An authorized managed task
with an independent edit/test loop supplies `delegate_available: true` and a
concrete delegation reason. Reserve `host_delegation_required` for a boundary
the host actually enforces. Provider and environment selection stay with the
adapter. See the [host procedure](../skills/execution-router/references/chatgpt-host.md#selecting-an-engineering-environment).

## Ownership

- `skills/execution-router/`: portable workflow and contract.
- `runtime/execution-router/`: policy validation, bounded launch, status, verification.
- `scripts/execution/router.mjs`: command-line entry point.
- Private operational repository: machine profiles, deployment, observability IDs.
- Runtime state: private ignored local directory; never a public source directory.

## Use

Run `node scripts/execution/router.mjs --help`. Supply a private `--policy` JSON
file for doctor/prepare/run/status/cancel/verify. The template is maintained by
your operational repository; the reusable framework contains no personal paths,
account identifiers, credentials, or blanket launch approvals.
For `route --facts FILE`, supply facts as JSON. Typed capabilities and
versioning are described above; strings such as `"false"` are rejected
instead of being interpreted as available capabilities.
Writable profiles require the private policy to list the repository's protected
branch names under `protected_branches` (for example,
`["main","master","trunk","develop","release"]`); the launcher also always
protects `main` and `master`. Keep that list aligned with actual branch rules:
only linked non-protected worktrees may be writable. Read-only packets cannot
select a workspace-write profile, even when that profile also permits `read`.
Codex profiles must specify a nonempty executable path; manual handoff-only
profiles need not. The policy approval digest covers the resolved executable,
workspace roots, state directory and, on Linux, the fixed namespace launcher,
Node runtime and trusted PID 1 helper, not just literal policy JSON. Moving
a relative policy path to a different executable invalidates prior approval.
Executable files and every canonical ancestor must be owned by root or the
controller user and must not be group/world writable. A root-owned sticky
temporary directory is allowed because other users cannot replace its
controller-owned child entry. Platforms without POSIX ownership identity cannot
approve executable profiles.
An optional per-profile `max_output_bytes` can lower the default 10 MiB output
ceiling; unsupported/unknown policy settings fail closed.
PR review tasks also require `review_tools` with absolute executable paths for
`python` and `gh`. Both binaries are resolved, hashed in the policy approval,
checked against the same ownership and mode rules, and rechecked before every Q
snapshot. The launcher invokes the bundled helper
through pinned Python with an isolated import path and constructs a child-only
`PATH` starting at the pinned GitHub CLI directory; the helper runs only the
fixed `gh` command, not a CLI-supplied executable. It does not trust the ambient
`PATH` for either tool and bounds the total pagination read to 55 seconds.

Profile names are own JSON keys, including `__proto__`; inherited names are
not profiles. The canonical policy digest covers every configured profile.
The router's internal `router_version` is distinct from the operator-managed
`policy_version`. Prepared approval digests bind the internal router version;
approvals prepared by an older router must be prepared and approved again
before launch. Authenticated `returned` runs with an unchanged historical v1
packet digest may still receive controller verification using the same profile,
workspace, policy, artifact and acceptance checks. Their persisted packet is
not rewritten. New v1 preparation, any v1 launch, and unfinished/uncertain
v1 results remain denied; this historical read path grants no dispatch access.

Task packets require `schema_version:2` and every task declares
`review_context`: `{"schema_version":1,"kind":"general"}`
for non-PR work, or `kind:"pr-review"` with `repository` (`owner/name`),
positive integer `pr`, exact 40-hex `head_sha`, and an `acceptance` record.
That record has a nonempty independent controller `verifier` and `summary`,
plus `findings` entries (`thread_id`, `disposition` of `fixed`,
`not-actionable` or `escalate`, and concrete `evidence`) for every active Q
thread. Each nonempty top-level Q review body requires an indexed
`review_bodies` evidence entry. A PR review/remediation dispatch with unknown,
truncated, unreviewed, stale or changed Q evidence is denied before executor
launch, rather than routed to another provider. The canonical bundled
`q-first-pr-review` helper performs only read-only GitHub GraphQL calls; it
does not invoke inference, request a review or post comments. Its snapshot
digest (including complete Q review body/thread hashes and the bundled helper
bytes) joins the prepared approval and is rechecked before launch. A failed
prelaunch read does not consume approval or launch the executor. The task
kind is an explicit typed operator assertion, not an inference from prose:
misclassifying PR work as `general`, direct use of other executors and
controller identity authentication remain outside this cooperative boundary.
The recorded verifier is an attestation, not cryptographic evidence of
independent human review. This source version does not activate consumers.

`prepare` never calls a model. `run` requires an approval reference and exact
prepared digest. Codex-specific executable identity, subscription login
checks, fixed argv (including sandbox, no user configuration, no network
access in workspace-write mode, and no approval prompts) live in the concrete
Codex adapter. Manual profiles remain handoff-only and cannot launch.
An opt-in `claude` profile requires `sandbox: "read-only"`, `actions: ["read"]`,
an executable and an absolute `quota_file` outside the reviewed repository.
The trusted consumer supplies JSON with `provider: "claude"`, ISO `observed_at`
with an explicit timezone and numeric `used_percent` (highest applicable window).
Quota paths are canonicalized before checking containment and opening the file;
symlinked paths into the reviewed repository are refused. Launch requires a
snapshot less than five minutes old and usage below 95%. Restricted Claude Code
uses first-party Pro login, Sonnet and Read/Glob/Grep only. Managed policy still
applies; this is not OS isolation or a provider-side spending cap. Disable paid
extra usage on the account. No automatic retry or provider switch.
`doctor` checks CLI flags and subscription authentication but does not
make a model request. The Claude readiness check conservatively requires exact
option names in `--help`; the upstream CLI can hide supported flags, so some
otherwise compatible versions are refused. This is a readiness limitation, not
proof that an omitted flag is unsupported. `run` is supervised while the launcher process is
alive; it is not a new daemon or scheduler. Cancellation is a request to that
supervisor, not a facility to kill an arbitrary PID.

A caught preparation write failure atomically moves the failed run directory
into a private, owner-only rollback container on the same filesystem. Cleanup
compares its device/inode with the ownership snapshot taken after creation,
then recursively removes only the claimed directory, never the public task-ID
path. After successful cleanup, the same task ID can be prepared again.
Existing task IDs are still refused without modifying their state.

A replacement detected before the claim is left in place; a replacement captured
by the claim is retained in the rollback container, not deleted or restored over
the public path. A replacement created at the public path after the claim is
untouched. Cleanup failure preserves both errors and exposes `cleanup_path` in
the exception and its CLI-visible message for manual inspection; it does not
return an approval digest. An unsuccessful claim removes only its empty
rollback container.

Private state must remain trusted during initial directory creation/ownership
capture and within the private rollback container. These checks do not sandbox
arbitrary same-UID filesystem mutation. Rollback does not promise recovery from
an abruptly killed process or a power failure, and does not permit replay of an
already launched task.

## Security and reliability boundaries

The launcher rejects scope expansion, unrecognized task fields, path traversal,
realpath escapes (including tracked and ignored symlinks), hard-linked regular
files (which could alias files outside the workspace), stale or modified
packets/policies/workspaces/executables, concurrent runs, API-key-authenticated Codex,
dangerous sandbox modes, and reuse of launched tasks. The executable's resolved
path and content digest are part of the approval. Doctor remeasures that approved
identity before its checks, and launch rechecks it immediately before spawning;
the trusted ownership and mode rules prevent a lower-trust account from replacing
the canonical path during intervening state writes. The workspace approval
fingerprint includes Git HEAD, the raw bytes of the current branch/ref and
worktree Git directory in its digest, index entries, raw bytes and executable bits of tracked files,
plus untracked and ignored file bytes, executable bits, and empty-directory
paths. Git paths that are not valid UTF-8 are rejected rather than ambiguously
decoded; a leading U+FEFF remains part of the filename, not a removable text BOM.
It never runs repository Git hooks, clean filters, or external diff drivers.
Tracked, untracked, and ignored symlinks must resolve inside the workspace.
File aliases must point to regular files with independently fingerprinted bytes.
Directory aliases are allowed only when their resolved directory was traversed
independently, every descendant is a regular, fingerprinted file or a traversed
subdirectory, and none of the tree includes nested symlinks, special files,
private router state, or Git metadata. The directory path, linked path, and
contents are bound through the existing workspace fingerprint; a new or modified
descendant invalidates launch approval. Link text and resolved target identity
of untracked/ignored symlinks are fingerprinted as before. Unverified targets,
including paths through excluded alias directories, remain rejected.
Submodule worktrees are unsupported: preparation refuses them until their
nested inputs can be accounted for. Private router state is excluded from the
fingerprint only when it is ignored by Git and inside the workspace; unignored
state is fingerprinted and its own run records invalidate launch. Writable
profiles require state outside their writable worktree.
For nested in-workspace state, preparation creates its parent directories
before fingerprinting so the first launch does not invalidate its own approval.
Git metadata transport, directory traversal, alias validation, and streamed
file hashing share one 30-second fingerprint deadline; Git metadata processes
still running at the deadline are killed with `SIGKILL`. Fingerprinting rejects
more than 32 MiB of Git metadata, 1 GiB of aggregate file contents, or 300,000
aggregate work entries; the existing 100,000-entry physical directory-scan
limit also remains. Each successfully validated canonical directory target is
reused for later aliases instead of being traversed again. Repositories with
more than 512 untracked/ignored files or empty directories,
tracked/untracked/ignored inputs over 10 MiB, or unreadable/dangling symlinks
cannot be prepared: use a smaller worktree instead of silently accepting an
incomplete fingerprint. Preparation and launch recheck the fingerprint;
launch repeats the worktree and protected-branch checks under the workspace
lock after doctor and immediately before spawning. Concurrent filesystem
changes after the final check require operational inspection; this is not a
filesystem freeze. Runtime is at most 30 minutes.
Combined stdout, stderr, and final-message output has a 10 MiB ceiling unless
the private profile lowers it. Stdout/stderr trigger termination at the limit;
the final-message file is checked every 100 ms and again after exit, so it can
transiently exceed the ceiling between polls, but an over-limit run is never
returned as successful. No shell interpolation is used for task content.
An unreadable final-message file fails the run; its original read error is retained
even if cancelling the child also reports a signalling error.

Launch sends the already-verified handoff snapshot to the child, even if the
on-disk handoff is modified while executable doctor checks run. Acceptance
holds a per-run exclusive lock through validation and the status transition;
another verifier or stale lock fails closed rather than replacing the first
accepted evidence. A validation error releases its owned lock.

The same operating-system user can edit files and forge approval/evidence records.
This is a guardrail and audit mechanism, not an authentication service. Native
sandboxing is required but does not make the wrapper a complete security boundary:
read access, project configuration, hooks, MCP permissions, and model-provider
traffic are separate concerns. Agent-level instructions forbid commit/push/deploy
and scope expansion; do not describe those prose restrictions as universal OS
access controls. Review a workspace's configuration before authorizing its run.

Verification evidence accepts only verifier, summary, criteria and artifact paths.
The serialized payload is limited to 64 KiB; verifier names to 256 characters,
summaries and criterion diagnostics to 8,192 characters, and paths/criterion
labels to 4,096 characters. Unknown fields and oversized evidence are rejected
without changing the returned status.

Acceptance revalidates the packet digest against the approved packet before
checking criteria, and compares the live workspace fingerprint with the one
recorded when the child returned before recording `verified-complete`. Drift
leaves the run `returned` for inspection; the acceptance lock is released.
If a returned run cannot obtain its final workspace fingerprint, or leaves
descendant processes in its owned Unix process group, it remains `needs-review`,
not `verified-complete`. The supervisor terminates that process group before
releasing the workspace lock; if it cannot confirm termination the lock remains
for manual inspection.

On Linux, every automatic launch also uses fixed `/usr/bin/unshare` flags to
create a fresh unprivileged user and PID namespace. A trusted helper, verified
by content hash like the executable, must start as PID 1 and remains alive while
it runs the approved executable. When that executable returns, or
timeout/cancellation terminates PID 1, Linux terminates every process in the
namespace, including descendants that called `setsid`, changed process group,
or created nested PID namespaces. If the executable dies from a signal, the
helper reports that signal on a private status descriptor so the run records
it rather than a synthesized exit code. The `doctor` command probes the complete
namespace/helper path; on a Linux host without unprivileged user namespaces,
automatic launch is blocked in favor of a manual handoff. Node cannot wait for
processes it did not spawn, so orphans adopted by the PID 1 helper stay zombies
until the namespace ends; `max_seconds` bounds that period. The launcher,
runtime and helper are re-hashed under the workspace lock immediately before
launch; a process running as the router's own user that replaces one of them in
the remaining window is outside this boundary, as it could equally replace the
approved Codex executable or the router itself.

On macOS, automatic launch keeps the process-group supervisor. A denied
signal-zero probe falls back to a bounded `/bin/ps` inspection with explicit
Unix 2003 process-group selection, independent of inherited legacy command mode.
The inspection includes detached members without a controlling terminal and
checks every reported process-group ID. A nonempty result for the owned group
consisting entirely of zombies, with no diagnostic from `ps`, proves that no
member can continue work.
If the listing has no matches and no diagnostic, the supervisor probes the group
once more. Only `ESRCH` on that probe confirms the group disappeared during
inspection. Live members, mismatched groups, any diagnostic and other inconclusive results
retain the lock.
A denied termination signal is rechecked against the same evidence rather than
ignored; unresolved permission failures still retain the lock. A descendant
that calls `setsid` (or otherwise leaves the owned process group) escapes this
supervision on macOS and can outlive the run and the workspace lock; this is
the accepted residual risk on macOS. Windows descendants are not confined.
A pending cancellation poll
cannot schedule another signal after the child closes or the run is released.
A successful child is `returned`; controller inspection with
artifact hashes and per-criterion evidence is required for
`verified-complete`. A stale heartbeat becomes `unknown`; do not automatically
restart or clear its workspace lock.
Local logs may contain sensitive task data despite credential-pattern screening.
Do not export them without review. Usage numbers unavailable to the launcher are
null, not zero. External telemetry is owned by existing configured integrations.

## Validation

`node --test tests/unit/execution-router.test.mjs` exercises real temporary Git
repositories and a fixture executable with Codex's interface. No provider is
called. This validates mechanical behavior, not end-to-end model quality or
whether ChatGPT will invoke the skill in every new conversation. Run fresh-chat
routing scenarios separately after installing the plugin/project overlay.
The deterministic `node evals/routing.mjs` cases exercise both contract
versions, denied and host-required boundaries, remote executor availability,
and invalid versions/typed flags. These are source-level routing checks, not
evidence of an installed overlay or live deployment. Updating reusable
source alone does not change a private policy, installed plugin, active
runtime, or provider configuration.

The connected coding-agent procedure reconciles the already-published proposal
in [PR #95](https://github.com/arbitraged-life/agent-platform/pull/95), source
`4b6457c73b51dd598a3a5a8caf6e7f10dcdabd39`. The BB adapter retains that proposal's
reference and its official-source baseline; the generic procedure is factored
into this neutral core. This reconciliation does not merge or close that PR,
attest current BB service health, or update any installed launcher.

## Maintenance

Version the skill, private policy, runtime deployment, and installed plugin.
Compare source digests before redeployment. Preserve current worktrees and
unrelated uncommitted changes. Do not silently grant additional permissions,
upgrade running agents, create duplicate queues, or attach every transcript to
memory. Existing maintenance workflows should report drift and unresolved runs.

Automatic process execution uses Linux unprivileged user/PID namespaces with the fixed `/usr/bin/unshare` launcher on Linux, and POSIX process groups on macOS. Windows uses manual handoffs until process-tree supervision is available. Exceptional exits retain the workspace lock and report `cleanup-uncertain` if supervisor termination cannot be confirmed.

A test-only task can use a writable sandbox because tests execute repository code, but any resulting workspace change requires review unless the task also authorizes `edit`. This includes generated test artifacts; acceptance does not silently widen task actions.
