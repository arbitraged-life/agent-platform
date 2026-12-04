# Agent Platform

Reusable, independently testable agent engineering components. Node.js 24 or
newer, CPython 3.12–3.14, and Git are required for validation on macOS or Linux
x86_64/arm64. No private checkout,
account, service, or credentials are needed for local validation.

```sh
./scripts/setup
./scripts/validate
```

Setup creates an isolated validation environment with a hash-pinned YAML parser.
The installed version is compared to the lock using pip's bundled PEP 440 parser,
so equivalent release spellings do not make a successful setup fail validation.
Runtime components use standard-library dependencies only. The validation lock is
generated from the PyPI release metadata for the exact version in
[`scripts/requirements-validation.txt`](scripts/requirements-validation.txt).
Read `https://pypi.org/pypi/PyYAML/<version>/json`, select
`urls` entries with `packagetype == "bdist_wheel"`, collect their
`digests.sha256` values, deduplicate, sort, and write one `--hash=sha256:` per
line under the exact version pin. Compare that set with the metadata when
updating the lock; installation verifies the selected artifact with `--require-hashes`.

CI keeps the required `validate (ubuntu-24.04)` and `validate (macos-15)` checks:
both run the primary Python 3.14 validation, and the same required Linux job
also runs `./scripts/setup` and `./scripts/validate` with Python 3.12 and 3.13.
Each compatibility run moves the previous `.venv` to the runner's temporary
directory before setup, uses its own pip cache, and checks both the selected
interpreter and the new environment's minor version. A compatibility failure
therefore fails the existing required Linux check; macOS is not multiplied.
Linux has a 30-minute job limit for these three executions; macOS retains 15.
The lower minor lines select their latest available patches, while a narrowly
scoped Renovate rule prevents those two CI inputs from being upgraded to another
minor. Renovate still owns dependency/toolchain updates, and Mergify's required
checks and merge rules are unchanged.

The platform contains the execution router, bounded review and remediation,
portable skills, deterministic evaluations, and reusable validation, review and
stale-item workflows. Commodity dependency updates and merge coordination are
delegated to Renovate and Mergify rather than maintained as platform runtime code.
Mend Bolt's configuration is committed in [`.whitesource`](.whitesource), but
hosted activation remains pending until a genuine scan check is observed.
The configuration keeps vulnerability checks failing and includes low-severity
reports. Renovate still owns dependency-update proposals; existing review and
merge gates are unchanged. Bolt is limited to five scans per repository per day.

- [Generated runtime map](docs/generated/runtime-map.md): tracked runtime modules and import edges.
- [Architecture and ownership](docs/architecture.md): public components,
  validation, release artifact, and consumer configuration boundary.
- [Execution router](docs/execution-router.md): explicit policy, bounded process
  execution, immutable approval records, and independently verified completion.
- [Review remediation](runtime/review-remediation/README.md): trusted policies,
  bounded attempts, isolated execution, and exact-revision publication checks.
- [PR quality controls](docs/pr-quality.md): concise CI failure notifications,
  CODEOWNERS readiness, deterministic PR structure, measurable code-generation
  budgets, and evidence-based repository style mining.
- [Release contract](docs/release-contract.md): immutable, digest-checked installs.
- [Security remediation lifecycle](docs/security-remediation.md): advisory checks, Renovate security PRs and gated consumer acceptance.
- [Skills](docs/skills.md): catalog, provenance, licensing and consumer overlays.
- [Migration provenance](docs/MIGRATION_PROVENANCE.md): source revisions and transformations.

## Before adding a skill

Check `python3 scripts/skills.py list`, the target agent’s discovery output, and
the owning repository’s instructions. If a tool, runbook, or the agent itself
already does the job, use it. Otherwise search the official maintainer and
[Vercel Skills](https://skills.sh/) using public capability terms, not private
instructions. Discovery is not approval to install.

Prefer a maintained upstream skill over a fork. Keep any required local policy
in a separate, narrowly scoped extension. Create a first-party skill only for
a demonstrated gap; name its canonical source, lifecycle owner, and target
agents. Use Vercel Skills for compatible third-party installs or the provider
for bundled skills. Before replacing an incumbent, review the exact revision,
license, dependencies and data flows, then verify discovery, explicit invocation
and one representative result in the target agent. Preserve offline consumers
and intentional overrides until the owning repository accepts the change.

## Validation and security

`./scripts/validate lint`, `test`, `eval`, and `security` select individual local
gates. CI additionally runs an independent secret scanner. Paid model runs and
live GitHub mutations require explicit deployment configuration and credentials;
the test suite uses isolated fixtures and fake clients.

Semgrep Managed Scans own automatic full-repository and pull-request diff scans.
`.github/workflows/semgrep.yml` is a manual-only fallback (`workflow_dispatch`)
that runs `semgrep ci --no-suppress-errors` using the repository's `SEMGREP_APP_TOKEN`
secret, so authentication and scanner errors fail the fallback instead of looking
like a clean scan.
Run it on demand with `gh workflow run semgrep.yml --ref <branch>`.
It is not an automatic PR check or a required merge gate.

Original code is licensed under Apache-2.0. See LICENSE and NOTICE.
