# Skill distribution and discovery

`python3 scripts/skills.py list` emits the release's catalog as JSON. Skill
entrypoints have matching kebab-case names and nonempty descriptions. The catalog
is the authoritative list of included procedures and reference skills; use its
output instead of maintaining a separate count in installation instructions.
The immutable platform release includes their referenced documentation.
Platform-original skills use the repository LICENSE; pinned upstream skills retain their
recorded upstream license and lock evidence. Fresh migration replacements are re-authored
from capability requirements rather than copied from held private source text.

`python3 scripts/skills.py validate` checks the catalog, file inventory, hashes,
license, pinned upstream revision, and declared overlays. `./scripts/validate`
also checks frontmatter/catalog agreement and bundled Markdown references.
Changing upstream content requires an explicit overlay with a rationale and hash;
adding files without updating the inventory fails validation.
The lock's license must identify a nonempty catalog skill group, and its skill
set must match that group exactly. A non-license file cannot declare an empty
upstream inventory. Removing a skill and its file hashes together cannot exempt
that skill from provenance validation.

The Cloudflare source revision and original file hashes are recorded in
`skills/upstream-lock.json`; its license is retained under `licenses/`. Upstream
updates are explicit dependency changes, not a fetch of current main. Examples
are documentation, not live deployment configuration. Several deliberately
illustrate incorrect code. Runtime credentials and account IDs are supplied by
the consuming environment and are not part of a skill bundle.

## Vendored upstream skills

Skills replaced by a better-maintained upstream are vendored unchanged from
their source repository at a pinned commit and recorded in
`skills/vendor-lock.json`: one entry per source with its repository, commit,
license, retained license files under `licenses/`, and the upstream folder of
each skill. Every vendored file carries its upstream path and SHA-256.
`python3 scripts/skills.py validate` rejects edited, added or removed files,
changed licenses, a skill claimed by two sources or by the Cloudflare lock, and
a catalog row that does not cite the source's license.

Only the skill folder is vendored. Upstream hooks, installers, plugins and MCP
servers are not; install a vendor's native plugin separately only when its hooks
are wanted, and never alongside the vendored copy of the same skill.

`improve-codebase-architecture` calls `codebase-design`, `grilling` and
`domain-modeling`, so all four come from `mattpocock/skills` together.

`desloppify` is deliberately not vendored. The skill text that desloppify ships
tells agents to open public upstream pull requests and issues and to commit and
push fixes. `skills/desloppify` is this repository's own report-only procedure
around the pinned CLI, which is installed at run time and keeps its own license,
the Open Source Native License 0.2: internal use is free, redistribution inside
a product by a non-open-source company is not always free.

Refresh one or all sources with:

```sh
python3 -I scripts/skill_vendor.py [SOURCE ...]            # re-materialize the pinned commit
python3 -I scripts/skill_vendor.py --latest [SOURCE ...]   # move to upstream HEAD
```

**Vendored skill updates** (`.github/workflows/skill-vendor-update.yml`) runs
Mondays at 08:37 UTC. For each source it runs `--latest --catalog` and, when a
vendored file changed, force-updates the bot branch `skills/update-<source>` and
opens one pull request per source (or refreshes the open one). An upstream commit
that only moves the pin is skipped. Manual runs default to
`dry_run: true`; only the schedule or an explicit `dry_run: false` dispatch on the
default branch pushes. Merging is a reviewed, human decision. Set the
`SKILL_UPDATE_TOKEN` secret (fine-grained, this repository only, contents and
pull-requests write): without it the default `GITHUB_TOKEN` can open pull requests
only if the repository allows GitHub Actions to create them, and they do not start
CI.
The Cloudflare group keeps its overlays and stays on the drift issue below.

The script fetches Git objects into a temporary bare repository and writes
blobs as data; it never checks out or executes upstream content and refuses
symlinks, submodules and escaping paths. Review the resulting diff, including
any scripts, before merging: a pinned commit is provenance, not a security review.

## Weekly Cloudflare upstream drift

**Cloudflare skill upstream drift** runs Mondays at 08:17 UTC. It compares the
locked commit with upstream HEAD using a complete Git tree diff in a temporary
bare repository. Before reporting drift, bounded Git object reads authenticate
every recorded original file hash and the retained license hash against bytes at
the locked commit. It never checks out upstream content or changes the skills.
New, changed, renamed or removed files in imported skill groups are in scope,
as are local overlay paths and the upstream `LICENSE`. The report counts every
change and shows up to 30 paths, with license and overlay changes first.
Displayed paths escape Markdown and HTML, including strikethrough and reference
syntax; truncation preserves complete HTML entities and a literal path prefix.
Renamed group roots are followed only when Git identifies a renamed `SKILL.md`;
removing an imported group remains drift, not an inferred replacement.

Pull requests affecting the checker get a read-only preview. Manual runs also
default to `dry_run: true`. Only the schedule or an explicitly writable dispatch
on the public repository's default branch may manage the bot's tracking issue.
No issue is created for a clean comparison. The check updates the same issue on
material changes, closes it on resolution, and reopens it on recurrence. An
unrelated upstream commit does not generate a notification.

Local read-only preview (Git, Python 3.12+ and public GitHub access only):

```sh
python3 -I scripts/skill_upstream_drift.py
```

Offline preview against existing Git objects (neither fetch nor issue writes):

```sh
python3 -I scripts/skill_upstream_drift.py \
  --lock skills/upstream-lock.json \
  --git-dir /path/to/cloudflare-skills.git \
  --latest <full-40-character-commit>
```


## Claude plugin marketplace

[`.claude-plugin/marketplace.json`](../.claude-plugin/marketplace.json) lets this
repository be added as a marketplace (claude.ai **Customize > Plugins > Add
marketplace**, or `/plugin marketplace add arbitraged-life/agent-platform` in
Claude Code). `review-skills` holds the whole-codebase review set and
`platform-skills` holds everything else; each catalog skill is in exactly one,
which `tests/test_marketplace.py` checks. A marketplace install tracks the
repository rather than a digest-verified release, so it does not replace the
release contract below.

## Consuming released skills

Clients consume skill directories from an installed, digest-verified release.
A private frontend overlay may provide local command paths and available tools;
it does not fork the generic instructions. Published plugin bundles are generated
deployments of the pinned source and retain their source revision/digests.

These reference skills assume the capabilities described by each skill. In
particular, web-perf requires Chrome DevTools tracing; a generic browser tool is
not an equivalent replacement. Installing documentation does not install a
runtime, grant tool permissions, or authorize deployment/provider spending.

## Discover before installing

Check from the agent's own shell and project directory. `command -v NAME` reports what the shell selects; `type -a NAME` in Bash or Zsh also shows functions, builtins and alternative paths. Compare resolved files (`test file1 -ef file2`), then ask their native managers for package/version receipts. A matching package ID is not proof that two executables conflict. Do not launch an unknown program to identify it.

In BB, `bb skill list --environment "$BB_ENVIRONMENT_ID" --json` reports discovered paths, descriptions, scope and providers. The release catalog above reports what ships, not what a client loaded. For this checkout, after installing locked dev dependencies, `node node_modules/skills/bin/cli.mjs ls --json` checks project skills against their lock. Add `-g` for the global inventory, not to change its owner. A global `tracked` status is not a content-integrity check. Compare full skill trees, not just `SKILL.md`; preserve project overrides and do not count multiple links to one directory as copies.

Where installed, `mise ls --current --json`, `mise ls --installed --json` and `mise skills ls --json` distinguish requested tools, installed tools and skills shipped by active tools. Use the tool owner's existing installation rather than giving the same skill to two managers. Cross-manager inventory is optional; the release does not require a particular workstation setup. Keep machine inventories, MCP endpoints and secret references in the consuming environment, not in this repository.

## Bundled references

The migration bundle also includes independently authored generic wrappers for context compression (`headroom`), document-to-Markdown conversion (`markitdown`), and native Office document editing (`officecli`). These skills require pinned tooling, bounded data/installation scope, and explicit verification rather than inheriting historical benchmark claims.

Evidence-linked long-form technical analysis is included in `research-router`, including applying an article or paper to an engineering decision. Repository-specific overlays remain private.

Opt-in behavior policies are also available for terse wording (`caveman`), action-first presentation (`i-have-adhd`), and minimal-change engineering (`ponytail`). They affect presentation or implementation preference only and do not weaken verification or safety requirements.

The public catalog also includes independently authored CodeQL operations guidance, product-specific UI quality auditing, and static pre-install skill security inspection, plus host-neutral research routing (`research-router`) and product/price research (`shopping-research`). External references remain untrusted inputs rather than executable policy.

`turnstile-spin` provides a secret-safe Turnstile integration contract with explicit server validation and a separate deployment boundary; it does not vendor or execute the quarantined legacy deployment helpers.
