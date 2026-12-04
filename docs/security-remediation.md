# Dependency vulnerability remediation

`agent-platform` owns reusable code and three audited npm lockfiles: the root
`package-lock.json`, `skills/turnstile-spin/templates/worker/package-lock.json`,
and `runtime/bb-plugin-dagu/package-lock.json`. The private consumer owns
deployment, credentials, approvals and merging policy.

## Existing-source automation

1. GitHub/Socket/GitGuardian/Sonar surface findings within their own scopes.
   Renovate's `vulnerabilityAlerts` opens **security-labelled PRs** immediately,
   independently of the ordinary Monday update schedule. Renovate's GitHub
   Actions manager already tracks `setup-node` and `setup-python` version
   inputs. Interpreter patch updates bypass the ordinary Monday scheduling
   window but **still require Dependency Dashboard approval before PR creation**
   and never auto-merge; the exception is prompt consideration, not bypassed
   review. No duplicate updater or custom parser is needed.
2. `scripts/audit_dependencies.py` requests registry advisories for **all three**
   npm lockfiles, including development packages, without installing software.
   In a source checkout the helper compares its declared paths with tracked
   `package-lock.json` and `npm-shrinkwrap.json` files before and after the npm
   lookups, using the checkout's index without inherited `GIT_*` overrides.
   Each audited lockfile must byte-match its indexed blob before and after those
   lookups. Matching staged content is allowed; a pre-existing or sustained
   index/working-file mismatch fails closed. Changed tracked paths or index
   revisions also fail closed. Review new paths before adding them to `LOCKFILES`.
   Exports without a checkout marker use the declared paths. A package directory
   containing both lockfile types is rejected, even if the sibling is untracked:
   npm prefers shrinkwrap and would otherwise silently ignore the package lock.
   These observations do not form an atomic Git or working-tree snapshot; keep
   the checkout unchanged during the audit. Changes reverted before the final
   observation, or made after it, are not detected.
   High/critical advisories, missing lockfiles, malformed responses, and
   unavailable registry evidence fail closed. `scripts/validate ci` and
   `scripts/validate security` invoke this check. The existing weekday Test
   Insights scheduled run invokes the same helper, even if Mergify's optional
   JUnit-upload credential is missing.
   Test Insights runs checked-out code in a secret-free job. A separate
   credential-bearing job receives only same-run JUnit artifacts through pinned
   actions; it does not checkout candidate code or execute reports. Scheduled
   advisory checks still run if optional report transfer fails, and test failures
   remain failures even when publication succeeds.
3. Existing CI, unit tests, release-boundary checks, external security scanners,
   and merge protections verify proposed updates. A version bump alone is
   not proof of remediation.
4. Dependabot security updates and Renovate overlap. Retain Renovate as the
   single version-update owner here; inspect account settings before enabling
   a second mutating dependency-update service.
5. Renovate owns GitHub **native auto-merge** only for updates that remain
   eligible under every matching package rule (for example safe stable
   minor/patch updates after enforced checks). npm pin/digest/lockfile
   updates, infrastructure, and sensitive packages have later review-only
   overrides.
   Mergify excludes `renovate[bot]` from its own queue to prevent competing
   merge writers; this is **not** a ban on GitHub-native auto-merge. Major,
   pre-1.0, and interpreter security-toolchain patch PRs remain review-only.
   The additive `renovate-automerge` label does not override an explicit
   `automerge: false` or dependency-dashboard approval requirement. A security
   label alone never approves an otherwise ineligible change.

## Nested Worker advisory exception (October 2026)

`skills/turnstile-spin/templates/worker` pins an `undici` override to
`7.30.1` because the transitive Miniflare release required vulnerable
`7.29.1`. This blocks CVE-2026-109869 / GHSA-xjj6-f33q-929c; the nested
lockfile was re-resolved, `npm audit` found zero advisories, Worker unit tests
passed, and its TypeScript typecheck passed. Review and remove the temporary
override when Miniflare's normal dependency graph uses a patched version.
The audit explicitly includes devDependencies under `NODE_ENV=production`;
malformed registry responses and absent evidence fail closed.

## Worker WebSocket advisory override (December 2026)

The pinned Wrangler/Miniflare dependency chain requires vulnerable `ws@8.21.0`.
The Worker template overrides it with `ws@8.23.0`, the patched 8.x release for
[CVE-2026-140009 / GHSA-37g9-w4hg-h9qr](https://github.com/advisories/GHSA-37g9-w4hg-h9qr)
(unbounded automatic pong responses can exhaust memory). Only the `ws` package
entry changes in the regenerated lockfile; Wrangler and Miniflare stay pinned.
All owned lockfiles pass the existing advisory gate. Local Wrangler verification
also exercises HTTP health/error responses and a real inspector WebSocket exchange.
Remove this override only after Miniflare's normal dependency graph resolves a
patched version and the advisory, Worker, and local runtime checks pass.
No deployed Worker or consumer installation is changed by this source fix.

## Independent security review boundary

Security titles or labels neither authorize a merge nor exclude an owner PR from
the native lifecycle. Actual security findings must be fixed or independently
disproved before integration. Exact-head correctness and security receipts replace
the former Mergify owner-queue approval condition, not GitHub review approvals.
Configured human, code-owner and last-push approval requirements remain additional
mandatory gates. Draft transitions or green checks alone never authorize a merge.
Automated repair cannot rewrite protected workflow/lifecycle policy, root `SECURITY.md`,
or the scoped instruction files and directories listed in
`docs/merge-automation.md`; those changes need a separately trusted operator.
Other documentation is repairable content, not an authorization source.

## Limits and escalation

The npm helper audits only the three declared npm lockfiles. It is **not** an
image, installed Node/Python interpreter, Python-package, GitHub Actions, IaC,
cloud-provider or unpublished CVE scanner. These surfaces require their own
provider inventories and vulnerability feeds. The runtime selected by each
consumer must be read back independently.

For source-code findings, prefer vendor-provided deterministic autofixes or
CodeQL/Copilot Autofix suggestions where available. Do not treat the existence
of an advisory, fix suggestion, or bot label as verified installation or safe
publication. A coding agent may be used for a *bounded* unresolved fix through
the native lifecycle: exact trusted finding, restricted paths, limited attempts,
GitHub-hosted candidate verification, independent exact-revision reviews, and the
guarded integration publisher. This is not authorization to deploy or change
consumer infrastructure. Do not add a second queue or scheduler.

Permissions, sandbox configuration, credentials, CI protections, major-version
changes, provider accounts and runtime deployments remain human-reviewed.
Denials are terminal for the attempted operation. The consuming project's
existing maintenance owner handles residual drift; no new agent is scheduled.

## Acceptance and readback

Run the read-only advisory check:

```sh
python3 scripts/audit_dependencies.py
```

Run all existing checks and the explicit local advisory/security gate:

```sh
./scripts/validate
./scripts/validate security
```

A security PR should identify affected CVEs/advisories, exact dependency and
interpreter versions, test results, remaining deployment exposure, and blocked
consumer operations. Merged source is not an installed update. Consumers must
independently verify the pinned release and selected running version. Rollback
uses existing reviewed Git and immutable-release procedures.
