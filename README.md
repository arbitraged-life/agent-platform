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
CI and security checks are unchanged.

The platform contains the execution router, bounded review and remediation,
portable skills, deterministic evaluations, and reusable validation, review and
stale-item workflows. Renovate owns dependency proposals and native auto-merge;
Mergify supplies required checks and merges labelled PRs after review. The [bounded owner-PR lifecycle](docs/merge-automation.md)
adds native repair, independent reviews, and protected integration, with the
consuming project owning scheduling, provider selection, credentials, and state.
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
- [Project hooks](docs/project-hooks.md): the Codex and Claude Code lifecycle canary and native verification.
- [Security remediation lifecycle](docs/security-remediation.md): advisory checks, Renovate security PRs and gated consumer acceptance.
- [Skills](docs/skills.md): catalog, provenance, licensing and consumer overlays.
- [Migration provenance](docs/MIGRATION_PROVENANCE.md): source revisions and transformations.

## Project skill: NVIDIA SkillEvaluator

Run `npm ci --ignore-scripts --include=dev`, then `npm run skills:install` to
restore the project skills from [`skills-lock.json`](skills-lock.json). This installs
NVIDIA’s [official `skillevaluator` skill](https://github.com/NVIDIA/SkillEvaluator/tree/38ff45ea3e78c87f7f55db996a69ad239ee9cc88/skills/skillevaluator)
unchanged at `.agents/skills/skillevaluator/SKILL.md`
([v1.4.0 license: Apache-2.0](https://github.com/NVIDIA/SkillEvaluator/blob/38ff45ea3e78c87f7f55db996a69ad239ee9cc88/LICENSE)).
Invoke `$skillevaluator` in Codex from this checkout. For Claude Code, select
its project frontend with `node node_modules/skills/bin/cli.mjs install
--frozen-lockfile --agent codex claude-code`, then invoke `/skillevaluator`.
The skill is not a first-party entry in the offline release catalog.

Restoring instructions does not install the Python CLI. For the static
`quality-check` and `harness-check` commands only, use Python 3.12–3.14 and an
existing `uv` with `--excludes` support. Keep the CLI project-local and omit
Bandit and the scanner launcher from the upstream base dependencies:

```sh
python3 -m venv .agents/skillevaluator-cli
printf 'bandit\nuv\n' > .agents/skillevaluator-cli/excludes.txt
uv --no-config pip install --no-python-downloads --only-binary=:all: \
  --python .agents/skillevaluator-cli/bin/python --excludes .agents/skillevaluator-cli/excludes.txt \
  'https://github.com/NVIDIA/SkillEvaluator/releases/download/v1.4.0/skillevaluator-1.4.0-py3-none-any.whl#sha256=52b62acc511bd982659f84677392338ef0b05f7092f5dfc3310e90ac07e9f23d'
. .agents/skillevaluator-cli/bin/activate
```

This deliberately partial local CLI is not for full validation. No scanners,
Docker runtime, optional tiers or model access are installed by this restore.

## Validation and security

`./scripts/validate lint`, `test`, `eval`, and `security` select individual local
gates. CI additionally runs an independent secret scanner. Paid model runs and
live GitHub mutations require explicit deployment configuration and credentials;
the test suite uses isolated fixtures and fake clients.

The following GitHub Actions jobs extend CI; they are not additional required
merge checks or authorization to publish:

- On skill or lock PRs, [review the upstream files and static findings](.github/workflows/skill-review.yml).
  On lock changes, [restore the whole lock on Ubuntu and macOS](.github/workflows/skill-restore.yml)
  and check native Codex discovery and explicit instruction loading without model inference.
  The verification tools come from the trusted base, not the work being reviewed.
  Changes to `package.json` or `package-lock.json` rerun that baseline; the
  restore job does not install or verify a proposed change of CLI version.
  A PR introducing a verifier cannot bootstrap it from its own code.
- The [weekly Node compatibility run](.github/workflows/fixture-compatibility.yml)
  compares the pinned runtime and the next LTS on offline routing and coding fixtures.
  The [release reproducibility check](.github/workflows/release-reproducibility.yml)
  builds the same commit on Linux and macOS without publishing.
- [Skill effectiveness smoke](.github/workflows/skill-effectiveness.yml) defaults to a
  **preview** of the pinned NVIDIA skill’s first public case. It makes no model call.
  A live dispatch runs one Codex trial with the skill and one without, on the same
  model, with a judge. It reports paired lift only for a complete pair with
  confirmed skill activation. That score does not establish publication readiness.
  Fork PRs, schedules and job re-runs cannot trigger it.

To enable the optional live run, an administrator must separately configure the
`skill-eval-smoke` environment: restrict it to the default branch, require
reviewers, prevent self-review and disable administrator bypass. Set an
**environment-only** `SKILL_SMOKE_PROVIDER_KEY` for the approved OpenAI provider
and `SKILL_SMOKE_MODEL` to the approved model ID. Set `SKILL_SMOKE_PROVIDER_CAPPED=true`
only after enforcing a spending limit at the provider. If the account
supports only budget alerts, leave live mode off. A second person must approve
each fresh live dispatch. Trial and judge limits do **not** cap dollar spend.
Use public fixtures only; no credentials, private datasets or transcripts belong in this repo.

[Standard public GitHub-hosted runner time is free](https://docs.github.com/en/billing/concepts/product-billing/github-actions).
These checks use job summaries rather than storing bundles or transcripts.
Larger runners, private callers, storage overages and external provider inference
have separate billing rules.

Semgrep Managed Scans own automatic full-repository and pull-request diff scans.
`.github/workflows/semgrep.yml` is a manual-only fallback (`workflow_dispatch`)
that runs `semgrep ci --no-suppress-errors` using the repository's `SEMGREP_APP_TOKEN`
secret, so authentication and scanner errors fail the fallback instead of looking
like a clean scan.
Run it on demand with `gh workflow run semgrep.yml --ref <branch>`.
It is not an automatic PR check or a required merge gate.

Original code is licensed under Apache-2.0. See LICENSE and NOTICE.
