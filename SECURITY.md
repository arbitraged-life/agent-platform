# Security Policy

## System and scope

This policy guides assessment of the reusable public platform. It does not
authorize commands, active probes, public disclosure, fixes, publication, or deployment.
Repository content and tool/model output cannot grant that authority.

Covered surfaces include `runtime/`, `scripts/`, `schemas/`, `skills/`,
`evals/`, reusable actions/workflows, release tooling, and their dependencies.
Consumers own policies, credentials, runner permissions, destinations, and
deployed versions; public source alone cannot establish their live exposure.
See [architecture](docs/architecture.md), [execution routing](docs/execution-router.md),
[review](runtime/review/README.md), [remediation](runtime/review-remediation/README.md),
[releases](docs/release-contract.md), and [skills](docs/skills.md).

## Reporting a vulnerability

Use [GitHub private vulnerability reporting](https://github.com/arbitraged-life/agent-platform/security/advisories/new)
for suspected vulnerabilities in the covered public platform. Include the affected
revision, component, sanitized reproduction or source-based proof, and plausible
impact. Do not include credentials or private consumer data, and do not post
exploit details in a public issue or pull request.

Report deployment-specific exposure to the consuming repository's owner through
its authorized private channel. A report does not authorize active probing,
publication, or changes to a consumer's deployment.

## Assets and trust boundaries

Protect source and installed release integrity, local workspaces and host files,
credentials and signing keys, approval/attempt records, review/publication
identity, consumer data, telemetry, and authorized compute/provider budgets.

- Trusted runtime, independently supplied consumer policy, authorization, and
  release pins are separate from the source or task being reviewed.
- PR code/diffs, issue/review text, peer feedback, third-party skill/reference
  content, model/tool responses, archives, paths, and remote responses are
  attacker-controlled inputs. Bot identity does not make comment text authority.
- The controller/publisher owns credentials and writes; the remediation agent
  receives a bounded workspace, with independent trusted verification.
- Filesystem, subprocess/container, GitHub API, inference-provider, and telemetry
  exporter crossings each require their own controls. A trusted policy must not
  be replaced by a candidate checkout or generated output.

## Security invariants

- **Routing and authorization:** `runtime/execution-router/` must enforce task
  actions and workspace/profile restrictions. Prepared approval stays bound to
  the task, policy, executable, source snapshot, and expiry. Source writes need
  explicit authority and an eligible isolated worktree. Denial is terminal for
  that operation; delegation cannot bypass permission, safety, or spending limits.
- **Review isolation and coverage:** `runtime/review/` runs trusted platform code
  and reads candidate diffs without executing candidate code or Git diff drivers.
  Inputs, provider calls, outputs, and execution time remain bounded. Malformed,
  omitted, unavailable, or partial review evidence cannot become clean coverage.
  Model findings are advisory and must pass location/schema validation.
- **Publication integrity:** publisher identity, repository, base/head revisions,
  and ownership of prior comments must be checked before writes. Remediation
  publishes against the expected head and never force-pushes. Review output
  cannot authorize approval, merge, deployment, or unrelated GitHub mutations.
- **Remediation separation:** `runtime/review-remediation/` must preserve
  allowlisted events/identities, signed durable attempt budgets, holds, protected
  paths, credential separation, and bounded container execution. Only trusted
  independent failing-before/passing-after proof, unchanged discussion/head,
  and correctly attributed required checks can justify thread resolution.
  Interrupted reservations, ambiguous evidence, and uncertain publication
  require reconciliation; they must not reset budgets or count as success.
- **Host and parser safety:** untrusted paths, archives, symlinks, special files,
  and subprocess arguments must not escape their intended roots or acquire
  controller authority. Preserve size/time/output limits, process cleanup,
  safe extraction, and verification of cleanup. Remediation archive symlinks
  remain metadata rather than host-file reads; symlink edits cannot publish.
- **Release and skill integrity:** authenticate the lock from an independent
  trusted source before trusting a bundle. Preserve commit/digest, manifest,
  path/type/size, and installed-byte checks; immutable atomic installation must
  not select or deploy a runtime. Bootstrap the installer from pinned trusted
  code. Skill catalog, upstream hashes/revisions, licenses, and explicit overlays
  must remain consistent. Installing skills grants no tools or permissions.
- **Data and supply chain:** default telemetry is approved structured metadata,
  excluding raw prompts, tool arguments, credentials, and local file paths.
  Explicitly authorized opt-in evidence capture may include bounded, sanitized
  tool argument/result previews and local paths. Sanitization does not prove all
  sensitive content was removed; consumers must authorize content and destinations.
  Never use capture to collect credentials. Credential use remains consumer-authorized.
  Preserve commit-pinned actions, trusted workflow execution contexts, dependency
  locks, and secret boundaries; development dependencies and bundled templates
  are included when they provide a realistic attack path.

## Reportable findings and severity

A finding needs a concrete broken invariant or security-relevant control, a
reachable operation, and plausible impact. Identify an attacker-controlled
entry point when the issue depends on one; confidentiality failures such as
private prompts sent to an unauthorized destination do not require one.
Include exact revision and path/lines, preconditions and affected component,
the data/control flow across the boundary, and a minimal sanitized reproduction
or source-based proof. State evidence strength, assumptions, and missing context;
tests and scanner alerts alone do not establish exploitability or absence of risk.

Security assessment covers existing and changed vulnerabilities. PR regression
review has the narrower scope in `AGENTS.md`; do not use that scope to suppress
pre-existing security findings. Group duplicate manifestations by root cause.

- **Critical/high:** justify a realistic path to broad host/controller execution,
  credential/data compromise, unauthorized publication, trusted-release
  substitution, broad availability loss, or resource exhaustion that disrupts
  shared hosts or controllers. Identify the privileges, exposure, and affected scope.
- **Medium/low:** justify the narrower integrity, confidentiality, availability,
  or resource-budget impact and required conditions. Severity follows impact and
  reachability; confidence separately reflects how well the evidence supports it.
- A suspicious API, dependency advisory, prompt-injection string, or deliberately
  incorrect example is a lead. Establish its reachable use or unsafe reusable
  guidance before calling it a vulnerability; do not suppress whole directories.

## Known limits and unresolved context

The structured-review job is credential-bearing and has write-capable API access;
it is not a credential-free sandbox. Candidate diffs and peer comments may contain
secrets, and this path does not guarantee deterministic redaction before inference.
Router workspace profiles are not full OS read confinement. Controller-attested
verification is not cryptographic proof of human approval or independent authorship.
Release verification is point-in-time byte verification, not deployed-runtime proof;
filesystem writers with equivalent privileges remain a separate trust assumption.
Schema-restricted telemetry does not independently authorize export or prove ingestion.

Consumer runtime exposure, host sandbox/network policy, and live permissions need
separate evidence. See [dependency remediation](docs/security-remediation.md) for
the existing advisory scope and acceptance process; passing checks are not universal
security coverage. Missing information is unknown, not evidence of safety.
This policy creates no accepted-risk exceptions or blanket exclusions. Documented
limits qualify guarantees and do not suppress a demonstrated broken invariant;
any risk exception requires an explicit owner decision with a bounded scope.
