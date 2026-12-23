# ChatGPT host adapter

Apply [the shared router](../SKILL.md) first. This reference maps its decisions
to ChatGPT host surfaces; it is not a second routing policy, a connector grant,
or a record that any particular app is installed. Chat/Work selection is
platform-managed: do not ask the user to switch modes or invent a switching
tool. ChatGPT and CLI/coding agents are peer surfaces, not authority owners.

## Selecting an engineering environment

When the consuming deployment selects cloud-first routing, prepare v2 facts
for the exact operation. On denial, unresolved spending or an ambiguous prior
mutation, set `authority_blocked` and report the specific gap. Reconcile the
original invocation and authoritative state before another writer can act.

Resolve the work owner from the target repository's current instructions.
For deployments using GitHub Issues and Projects, read the exact issue or
PR in its repository and check dependencies, reservations, holds and required
approvals. Keep the GitHub identity with the execution task ID on handoff.
An unavailable optional local aid such as Beads leaves an otherwise eligible
cloud route open. When continuing known in-flight work, retain its original
ID and dependencies and reconcile any existing claim or unfinished effect
before another writer starts. Set `authority_blocked` for the affected
operation if its required owner or tracker cannot be checked, a competing
claim is unresolved, or a required approval is missing.

- **Bounded app operation or existing workflow.** Set `native_available` when
  the authorized owner can finish the operation. Omit a delegation reason.
  Read existing CI, dependency-update and review results through their owner.
- **Device-bound or explicitly selected local work.** Verify the target device,
  permission and required state, such as uncommitted files or a local service.
  Inspect repository attributes and security rules before writing encrypted
  paths and require a verified filter-aware checkout. Set `local_available`
  for host-permitted direct access, such as an authorized local-execution
  connector operation. For a separately authorized local agent, set
  `delegate_available`, give the applicable `delegate_reason` (for example
  `local-harness` or `explicit-user-choice`) and supply its `delegate_detail`.
- **Sustained portable engineering.** Prefer the selected managed cloud task
  for code, documentation, tests, review or CI repair. Verify the exact
  repository, required tools, isolation, data scope, lifecycle and authorized
  cost before setting `delegate_available`. Give the concrete edit/test or
  review loop in `delegate_detail` with `delegate_reason: execution-lifecycle`.
  Keep `local_available` false even with an online device. A connector that
  can only read the repository cannot complete the edit/test loop, so its
  `native_available` is false too. If the cloud task is unavailable, these
  facts yield `needs-user`. Apply the same checks to any future cloud provider.

Use the native hosted-task workflow and record its actual task and environment
identifiers. If the user has already started the selected task, continue there.
Before creating a task, hold the work item's exclusive reservation and give the
task a stable correlation ID, such as the GitHub `owner/repository#number`.
If only a product UI can start it, return the bounded handoff for that UI and
record the ID after creation. If creation times out or its result is ambiguous,
keep the reservation and find the task by its correlation ID through
authoritative readback before any retry; an absent listing does not prove that
no task was created. Verify the running task against the selected environment
and checkout. Leave local CLI launcher profiles to local tasks.

## Host-required delegation

A dot coordinating in the cloud must use a host-supported delegated task for
work on the user's computer, registered remote, or saved coding environment
when the host requires that boundary. Do not operate those environments
through a direct connector in that case. Inspect the available environment
catalog and selected route's connection and authorization requirements. Honor
the user's selected environment; a blocked or offline executor is not license
to substitute a different environment or direct tool. Keep the dot's own cloud
computer distinct from the selected user/saved executor. Use the host's actual
task schema and approval flow, retain the resulting task ID, and verify the
result in the owning system. This host task is **not** a local-launcher packet.
See the public [dot computer-access guide](https://help.openai.com/en/articles/20001530-getting-started-with-your-dot)
for the separate-task model. A connected coding-agent service such as BB is
another `delegated-agent` path only when independently permitted by the host
and authorized for the originating task.

## Local-execution connector transport

Read the consuming installation's trusted transport policy if more than one
authorized local-execution connection reaches the device. Follow its
configured preferred/fallback order **after** choosing `direct-local`; the
router does not encode a vendor- or machine-specific transport order. Confirm
the target device independently for the selected connection. Different devices
can expose different filesystems, sandboxes and permissions; fallback to a
second device is a new operation requiring explicit authorization, never a
retry. For an ambiguous mutation, establish that the original invocation has
terminated or obtain idempotency/status evidence proving safe replay, then
read authoritative state on the **same device** before retrying. Never use
transport fallback to bypass denied commands, filesystem boundaries, or
approval requirements.

## Host-specific observability

The originating ChatGPT run may be a parent identifier **only when** the
consuming installation has configured that trace destination. Link local task
metadata without claiming access to hidden agent internals. Existing
application analytics or spreadsheets retain their own configured ownership;
no ChatGPT conversation or connected-tool call is automatically a production
trace. Never upload raw prompts, logs, credentials or unrelated personal data
by default. Keep source publication, plugin installation and native ChatGPT
Project instructions as separate rollout states.

## Repository work in a ChatGPT session

For repository work, identify the owning repository and current revision and
read its root and narrower instructions before planning or writing. Load the
smallest installed, source-pinned set of skills whose descriptions match the
task; a plugin snapshot does not replace the owning repository's current
source, and a published skill is not proof that it is deployed. Discover the
apps and tools actually available in the session rather than assuming them.

Prompt text does not reproduce pre-tool interception, filesystem sandboxing,
worktree locks, lifecycle hooks, custom compaction, or tool-output reducers.
When safe or deterministic enforcement needs a runtime hook, use the owning
runtime and do not claim written guidance supplies that guarantee. Other
agents do not inherit ChatGPT's connectors or private context. Do not imply
that a finished conversation will supervise a background task, and do not
create memory, tasks, telemetry, or background work unless the request or
owning policy authorizes it.
