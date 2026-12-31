# Merge automation

## Ownership

Renovate owns dependency discovery, eligibility, PR updates, and housekeeping.
It requests GitHub-native squash auto-merge under `renovate.json`; its restricted
dependency classes and age gates are unchanged.

Mergify squash-merges owner-authored, same-repository PRs labelled `merge-ready`
(see [labelled auto-merge](#labelled-auto-merge)), and supplies required Merge
Protections and housekeeping. The bounded PR lifecycle remains available for
owner PRs that are not handed to that queue. A title containing `security` is
neither approval nor an indefinite queue exclusion: actual security review decides.

The repository-local `renovate.json` extends official Renovate presets directly.
The reusable `default.json` remains unchanged, so consuming repositories do not
inherit this repository's merge-executor change.

## Eligibility

| Update | Decision |
| --- | --- |
| Low-risk stable minor/patch, pins/digests, lock maintenance | Automatic after required checks; npm updates also need mature release timestamps where supported. |
| Major application/service updates | Review migration impact, test it, then select that PR. |
| Pre-1.0 versions | Review-only; an exception needs package-specific build/smoke evidence. |
| Security updates | Review-only. Renovate opens the PR at once and skips the release-age hold, so the owner merges it. |

Development dependencies follow the same update-type rules: stable minor/patch
updates are eligible, but being a development dependency never exempts a major
or pre-1.0 version upgrade from review. Pins/digests and lock maintenance retain
their separately approved policy; they are not blanket version-upgrade approval. An
approved exceptional update may be completed automatically after its own gates;
this does not approve every future version. Existing release-age safeguards,
schedules, limits, action/digest pinning, and infrastructure grouping remain.

## Dependency supply-chain rules

Low-risk dependency updates keep GitHub-native automerge once the enforced
GitHub/CI protections are met. An additional **14-day minimum release age**
applies to the npm datasource, with a required registry timestamp and strict
internal check filtering. This intentionally delays newly published npm
versions and prevents an unverified timestamp from being treated as mature.
The existing three-day PyPI release-age preset remains in effect.

Even a patch, pin, or digest update is **review-only** when its dependency is
part of GitHub Actions, CircleCI, Terraform, Docker/Compose, Helm, Kubernetes,
devcontainers, custom regex-managed CLI pins, or the infrastructure/CI
file paths listed in `renovate.json`. Node and Python runtime versions are
review-only. Authentication, cryptography, cloud-control, and MCP SDK/package
updates likewise require manual review.


The unsuffixed `wrangler`, `miniflare`, and `workerd` npm packages are also cloud-control dependencies, even though they are not in the `@cloudflare/*` namespace; they are explicitly review-only.

The restricted package rules follow the generic minor/patch automerge rules,
so they override the generic `automerge: true`. The restricted rules require
Dependency Dashboard approval before ordinary PR creation; vulnerability
alerts retain their existing immediate-PR exception, which also skips the
release-age hold. `vulnerabilityAlerts` therefore sets `automerge: false`: no
security PR merges itself, and an alert or the `security` label is never approval.
Apply verified risk-based approval to those PRs explicitly.

The merge-policy tests assert each required review rule's complete matcher set,
including the major-update approval rule, and reject exclusion keys and negated
patterns. Mutation regressions reject added branch restrictions, patch-only
update scopes, and exclusions so updates cannot silently escape review or
inherit an earlier generic automerge rule.
Rules that clear `minimumReleaseAge` must also follow the npm cooldown so the
later rule merge preserves the explicit null age. Reordering regressions cover
the npm pin/digest, global lock-file maintenance, and other unaged-update rules.

A minimum age is not a malware guarantee: `pin`, lockfile maintenance, and
some digest updates do not carry enforceable publication timestamps. These
**npm-sourced pin and digest updates are now review-only, and all lockfile maintenance in every ecosystem is review-only**,
rather than falsely claimed to satisfy the 14-day gate. Renovate uses npm's
age-aware resolution when supported, but an existing lockfile may require a
fallback; release-age gates do not replace diff review, immutable
action pinning, Qlty/security checks, or required CI. Do not change the
`platformAutomerge: true` executor for this public repository.

## Enforcement

`platformAutomerge: true` requires repository auto-merge enabled and real GitHub
required checks. The existing default-branch ruleset requires Mergify Merge
Protections from app 10562, requires up-to-date branches, prohibits force pushes,
and has no bypass actors. These settings are not relaxed.

The live default branch has no pull-request approval rule or classic branch
protection, so it requires zero formal GitHub approvals. Two independent native
review receipts replace the former Mergify owner-queue approval condition; they
are not GitHub `APPROVED` reviews. Any subsequently configured human, code-owner,
or last-push approval requirement remains an additional mandatory gate.

The generic protection requires Linux and macOS validation, the GitHub secrets
job, Qlty, GitGuardian, Socket, no changes-requested reviews, and a Conventional
Commit title. If a required check is absent, pending, failed, or produced by
the wrong integration, the lifecycle refuses to merge. Mergify's required
**Merge Protections** check evaluates every PR, including Renovate.
Conflict and stale-PR housekeeping continue to exclude Renovate.

### Labelled auto-merge

Adding `merge-ready` to an owner-authored, same-repository PR lets Mergify queue and squash-merge
it, updating a stale branch first. The queue never takes Renovate, other bot or fork PRs.
On top of the generic protection, a labelled PR needs:

- a successful `cubic · AI code reviewer` check on the current head. cubic reports
  `neutral`, which does not count, when it did not review (quota reached,
  rewritten history, ignore rule); comment `@cubic-dev-ai review` to retry;
- no unresolved review threads, no hold label, and no draft state.

A PR that edits workflows, actions, root `AGENTS.md`, `SECURITY.md`, `package.json` or `package-lock.json`, `.mergify.yml`, a cubic config, Qlty,
actionlint or pre-commit settings, `scripts/setup`, `scripts/validate`, the
validation helper scripts, or `scripts/pr/` also needs `ci-change-approved`,
because a PR is checked by its own copy of CI. Renovate is exempt.

`ci-change-approved` stays on after later pushes; remove it to require another
look. cubic reports `success` on any merge commit without reviewing it. A clean
update adds only reviewed code from `main`, but a merge commit that resolves
conflicts can carry new code that nothing reviewed. Take `merge-ready` off before
resolving conflicts, and get that commit reviewed before putting it back.

The labels record intent and are not an access control: anyone or any app with
write access can add them, resolve threads, or merge directly. This path does not
require the lifecycle's two independent review receipts. Run either the label or
an enabled lifecycle automation as merge owner for a given PR, not both.

The temporary `.github/actionlint.yaml` suppresses only the stale diagnostic
`label "ubuntu-26.04" is unknown.` for workflow files. This hosted image is
supported by GitHub; it does **not** suppress other actionlint checks. Remove
the compatibility expression after actionlint's bundled label set is updated.

## Autonomous owner-PR lifecycle

`scripts/pr/lifecycle.py` provides bounded `scan`/`inspect`, hosted-CI `verify`,
API-only branch `publish`, scoped `mutate`, and guarded `merge` commands. It fetches
the actual default-branch ref (REST PR `base.sha` can be stale), effective branch
rules, trusted check producers, changed files, latest substantive reviews, and
every unresolved review thread, including outdated threads. Unknown rules,
incomplete pages, unavailable APIs, forks, hold labels, or stale evidence fail closed.
Drafts are author work in progress: they are excluded from unattended dispatch,
repair publication, branch updates, provider retries and discussion mutations.
Dispatch refreshes eligibility before reserving an attempt. Every mutation
rechecks live scope immediately before its request. Authors or coding agents mark
completed work ready in GitHub; this controller cannot promote a draft.
GitHub atomically binds ref updates to the expected head, not draft metadata.
A draft conversion can still race an already-issued request; these checks do not
claim a cross-API transaction or separate host credentials for different roles.
Provider retries support failed current-PR GitHub Actions runs/jobs using unchanged
accepted workflows, and exact current-head PR webhook deliveries. Other provider
mutation APIs remain blocked rather than bypassing the controller.

### Hosted intake

`Owner PR intake` observes open/reopen, head updates, edits, ready/draft,
label changes, closure, and submitted/dismissed reviews for owner PRs against
`main`. It also observes completed checks from the pinned Mergify merge
protection App when GitHub delivers a `check_run` event. This is not a feed
of every CI job or discussion edit: GitHub can suppress recursive check
events. The original `CI` run remains the source for build results. A manual
observation on `main` accepts a PR number and expected head.

The job checks out only the repository's `main`. When its workflow is new
or differs from the version on `main`, it tests read-only rules access but
withholds the artifact. Normal `owner-pr-intake-*` artifacts include the event
head and an observation for each matched PR. A current observation includes
its PR, head, and base. A superseded one contains only the PR number and
`superseded`; the consumer must fetch current state. No matching open owner PR
for a check means an empty list. Unavailable APIs or rules fail the run.

`withheld` and `await_checks` are not repair work. `inspect_discussions` and
`inspect_gates` point to live evidence to examine, not an instruction to invoke
a model. `await_independent_review` is **not** approval to merge. This job does
not dispatch a worker, consume an attempt, change a branch or replace the
merge owner. A consumer must independently verify workflow provenance, recheck
live scope, deduplicate against the existing attempt history, and prove review
and merge on the exact revision before the local writer can be retired.

### Repair and integration

`scripts/pr/lifecycle.workflow` runs native BB workers: static repair plus hosted
CI verification, independent correctness and security reviewers, then an
integration publisher. Each review must cover the entire exact-head diff and
every unresolved discussion; reviewers must differ from the repair worker and
each other. Both must independently accept every proposed resolution before
publication. Automated metric/style advisories need an explicit adjudication:
an accepted tradeoff is not a claimed fix or permission to suppress a rule.
Required quality policy, real defects and human approval requests remain blocking.
No-findings reviews cannot silently omit advisory discussions. Remaining findings
return to repair, with at most two rounds. The publisher cannot substitute a
direct/admin merge for a rejected controller transition.

Candidate source is data on the native host: workers do not check it out, import
it, run setup/tests, or invoke its Git hooks. They read exact-SHA files through
GitHub APIs and submit bounded text proposals to the trusted `publish` command.
GitHub Git Data preserves executable modes; `updateRefs.beforeOid` provides
atomic compare-and-swap without a force push or local Git execution.
Automated repairs cannot rewrite workflow/lifecycle policy, root `SECURITY.md`,
or scoped agent instructions: `AGENTS.md`, `AGENTS.override.md`, `CLAUDE.md`,
`CLAUDE.local.md`, `GEMINI.md`, and `copilot-instructions.md` at any depth, plus
`.github/instructions`. Names are checked case-insensitively. Directory replacement
or deletion is refused; repairs propose individual files so ancestor changes
cannot erase nested instructions. Ordinary documentation remains repairable data,
never authority to change the worker's permissions or instructions.

Candidate setup and tests run only in the existing GitHub-hosted CI, separate
from native host credentials, controller files and dispatch state. The accepted
CI workflow uses read-only repository permissions, does not persist checkout
credentials, and supplies no publisher credentials to validation. The gate
requires its blob to match accepted main, checks the actual hosted runner group,
and binds success to the exact head, run ID and current attempt. A changed CI
policy needs separate trusted review; there is no local-execution fallback.
This deployment accepts the observed standard hosted pool: runner group ID `0`
and group name `GitHub Actions`. Other group identities fail closed pending a
separately reviewed provenance policy. Labels alone are insufficient: self-hosted
runners can omit their default labels.

Receipt schema 3 binds repository, PR, head, current base, reviewers, full file
coverage, zero findings, and that hosted CI run/attempt. Each reviewer separately
records the exact head and base inspected; both must match the receipt envelope.
Self-reported local command success and schema-1/2 receipts are rejected. This is controller-attested
evidence, **not cryptographic authentication of an agent or proof that a model's
judgment is correct**. Native agents remain trusted control-plane actors, not a
security sandbox. They cannot treat candidate instructions as authorization.
The workflow manufactures neither APPROVED reviews nor check statuses; configured
human/code-owner requirements remain enforced. Earlier failures stay in the
worker summary. Receipt and proposal inputs must be regular files, with no final
symlink, under a 256 KiB bound; responsive storage remains a caller responsibility.

The receipt requirement governs this automation; it is not a separately required
GitHub attestation check. Authorized collaborators can still merge directly when
GitHub's configured rules pass. This existing manual-merge authority is unchanged.

Before mutation the gate rechecks hosted CI, all evidence and live state, then
uses GitHub's expected-head merge endpoint without bypass privileges. Squash is
the default; an explicitly selected merge commit preserves integration-stack
ancestry. Strict up-to-date protection remains mandatory for the final base race:
the merge API has no expected-base parameter. A server read proves the resulting
merge on the reviewed head.
Neither GitHub API atomically freezes PR retargeting, hold labels, or discussions.
The gate repeats these observations and verifies the final target, but this
is not a transaction across concurrent actors or strong worker isolation.

`scripts/pr/lifecycle_trigger.py` supplies the inexpensive scheduled scan.
The open-PR listing is paginated before author filtering, within the controller's
finite page and API-call bounds; `scan --limit` controls page size, not total PR count.
Fresh or undated pending checks suppress model dispatch. Once every remaining
pending check is at least one hour old, one diagnostic run may inspect the
provider and request at most one evidence-backed native retry or event redelivery.
The provider, target, revision and outcome are recorded, and any retry attempt ends
that workflow, even if it finishes immediately. A later repair round cannot repeat
it; subsequent work needs a fresh observation and remaining PR budget.
Time never turns a pending check into success: merge remains blocked, including
after read-only reviews of a CI-verified revision. No scanner rules or statuses
are weakened. Unchanged observations do not start another run; actual new check
attempts share the same cumulative PR budget.
SQLite reservations survive process restarts; idle origin threads do not
release running durable workflows. Attempt budgets persist across branch
pushes and base updates. An uncertain spawn is quarantined rather than retried
into a possibly duplicated writer. `sdlc:hold`, `review-remediation:hold`, and
`do-not-merge` stop lifecycle execution. An active changes-requested review also
stops dispatch and repair publication until the review is cleared; it is not
permission to dismiss the reviewer or push over an explicit stop.
Exhausted budgets, credentials, irreducible failures, and genuine human approval
requirements are exceptions, not permission to weaken safeguards.

A late successful spawn result can attach its original native identity to a
quarantined, still-unowned reservation. Conflicting ownership fails closed
instead of reporting a successful dispatch.

The observation includes the pinned deployment commit and controller/workflow
digests. Deploying newly reviewed code can use a remaining attempt for an
unchanged PR, but never replenishes its cumulative budget.

Native error recovery checks origin-scoped durable workflows, the core queued
work, and the retry decision for the latest requested turn. A historical retry
decline or an empty, truncated project-wide workflow listing is not clearance.
Uncertain workers continue consuming capacity and are reported as exceptions.
An exhausted attempt budget for a still-open PR is also reported with its last
native origin, including when the final attempt was waiting for checks. It is
not a silent idle tick and does not reset the budget. Active attempts remain
capacity-owning; merged or closed PRs no longer produce budget exceptions.

## Deployment boundary

The consuming native BB project owns the schedule, authenticated provider/model
selection, private state directory, and deployment configuration. None belong
in this public repository. Use native `auto` permission review, not `full`;
discover and validate the actual provider/model/reasoning tuple before launch.
No alternate API-key provider or billing fallback is selected by these scripts.

GitHub operations use the execution host's preconfigured `gh` authentication for
`github.com`, including branch updates, discussion publication, and the trusted
merge gate. Verify that authority can write the selected repository and its
workflow files before enabling unattended operation. Connected-app GitHub tools
may use a different installation identity; they are not this workflow's executor.
Workers neither switch identities nor read/copy tokens after an authorization
failure. Fix the consuming host's authorized configuration rather than weakening
repository protections or silently selecting another credential.

Copy the committed controller, trigger, and workflow into a private deployment
directory. The JSON configuration requires `repository`, `author`, `project`,
`provider`, `model`, `reasoning`, `permission_mode` (`auto`), `state_dir`,
`source_sha` (full committed source SHA), `controller`, `controller_sha256`,
`workflow`, `workflow_sha256`, `max_attempts` (1–4), and `max_active` (1–2).
The trigger must remain beside the controller for completion recording.
Keep configuration/components non-group/other-writable and state mode 0700.
Start conservatively with one active PR and three attempts.

Register a project-owned BB **script** automation using the trigger, a five-minute
timeout, and `SDLC_CONFIG` pointing to that private JSON. The complete GitHub scan
has a three-minute limit, leaving time for bounded native dispatch. Create it disabled;
exercise `tick --dry-run`, a real native workflow and protected merge, inspect
durable `status`, then enable the schedule. Updating public source does not
silently update the deployed copy: explicitly review, recopy, and re-pin its
commit/digests and the automation's stored script. Pausing the BB automation
stops new dispatches; it does not cancel already-running workers.
Completion recording refuses to release dispatch capacity while the origin owns
an active/queued durable workflow or queued native work. Unreadable work state
also retains the lease; an origin's claimed outcome alone cannot release it.

Do not revive retired host PR pollers or deploy duplicate merge executors.
This native project automation does not modify unrelated host schedules.

## Verification

Run the native repository validation and `test_pr_lifecycle*.py` /
`test_merge_policy.py` regressions, then validate the BB workflow and Mergify
configuration. Exercise the real CLI against GitHub: unit fixtures alone do
not validate GraphQL schemas or stale PR metadata. Verify deployed commit and
digests, schedule state, native child completion, independent review evidence,
and an actual merged PR separately. A dry-run or green configuration check
does not establish autonomous integration.

References: [GitHub auto-merge](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/automatically-merging-a-pull-request),
[Renovate platform automerge](https://docs.renovatebot.com/configuration-options/#platformautomerge).
