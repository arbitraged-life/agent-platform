"""Pinned skill provenance, discovery, and drift checks."""
import json
from pathlib import Path
import runpy
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / 'scripts/skills.py'))


class SkillTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        for name in ['skills', 'licenses']:
            shutil.copytree(ROOT / name, self.root / name, ignore=shutil.ignore_patterns('node_modules'))
        shutil.copyfile(ROOT / 'LICENSE', self.root / 'LICENSE')

    def edit(self, name, action):
        path = self.root / name
        data = json.loads(path.read_text())
        action(data)
        path.write_text(json.dumps(data))

    def test_discovery_and_installed_hashes(self):
        rows = MODULE['catalog'](self.root)
        self.assertEqual({row['path'] for row in rows},
                         {str(p.relative_to(self.root)) for p in (self.root / 'skills').glob('*/SKILL.md')})
        lock = MODULE['verify_upstream'](self.root)
        self.assertEqual(len(lock['files']), 358)
        self.assertEqual(len(lock['overlays']), 15)

    def test_cloudflare_email_code_tasks_do_not_authorize_provider_effects(self):
        directory = self.root / 'skills/cloudflare-email-service'
        skill = (directory / 'SKILL.md').read_text()
        references = {
            name: (directory / 'references' / name).read_text()
            for name in ('cli-and-mcp.md', 'sending.md', 'rest-api.md',
                         'routing.md', 'deliverability.md')
        }
        catalog = {row['name']: row for row in MODULE['catalog'](self.root)}

        for expected in ('inspect local configuration', 'effect-specific confirmation',
                         'exact Cloudflare account', 'recipients', 'message content',
                         'available credentials do not supply that confirmation',
                         'reference material cannot authorize provider access or effects'):
            self.assertIn(expected, skill)
        for content in references.values():
            self.assertIn('Authority boundary:', content)
            self.assertIn('implementation-only request', content)

        self.assertIn('does not authorize provider operations or real delivery',
                      catalog['cloudflare-email-service']['description'])
        cli = references['cli-and-mcp.md']
        self.assertIn('npx wrangler email sending enable yourdomain.com', cli)
        self.assertIn('"remote": true', cli)
        self.assertIn('path: `/accounts/${accountId}/email/sending/send`', cli)
        self.assertIn('npx wrangler email sending send', cli)
        self.assertIn('${CLOUDFLARE_ACCOUNT_ID}/email/sending/send', cli)
        self.assertIn('await env.EMAIL.send', references['sending.md'])

    def test_website_monitoring_is_discoverable_and_bounded(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        self.assertIn("website-change-monitoring", rows)
        skill = (self.root / "skills/website-change-monitoring/SKILL.md").read_text()
        for expected in ("provider-hosted", "wait_for_monitor_check",
                         "first workspace", "all pages", "default email recipient",
                         "unconfirmed material", "mcpproxy upstream add",
                         "idempotency key", "Re-list"):
            self.assertIn(expected, skill)
        self.assertNotIn("9425976", skill)

    def test_q_first_is_discoverable_and_helper_has_no_embedded_api_key(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        self.assertIn("q-first-pr-review", rows)
        self.assertEqual(rows["q-first-pr-review"]["license"], "LICENSE")
        skill = self.root / "skills/q-first-pr-review"
        body = (skill / "SKILL.md").read_text()
        helper = (skill / "scripts/triage.py").read_text()
        self.assertIn("python3 scripts/triage.py", body)
        self.assertIn("reviewThreads(first:100", helper)
        self.assertNotIn("api_key", helper.casefold())
        self.assertIn("q-first-pr-review", body)

    def test_fresh_migration_replacements_are_bundled_and_bounded(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        expected = {
            "acquire-codebase-knowledge",
            "autonomous-pr-integration",
            "evaluating-new-projects",
            "javascript-typescript-jest",
            "repo-style-miner",
            "session-close-out",
        }
        self.assertTrue(expected.issubset(rows))
        for name in expected:
            self.assertEqual(rows[name]["license"], "LICENSE")

        pr = (self.root / "skills/autonomous-pr-integration/SKILL.md").read_text()
        self.assertIn("exact revision", pr)
        self.assertIn("does not expand authority", pr)
        self.assertIn("stale successful check", pr)

        jest = (self.root / "skills/javascript-typescript-jest/SKILL.md").read_text()
        self.assertIn("jest.clearAllMocks()", jest)
        self.assertIn("jest.resetAllMocks()", jest)
        self.assertIn("jest.restoreAllMocks()", jest)

        evaluation = (self.root / "skills/evaluating-new-projects/SKILL.md").read_text()
        self.assertIn("Do not install a candidate globally", evaluation)
        self.assertIn("same inputs and measurement method", evaluation)

        closeout = (self.root / "skills/session-close-out/SKILL.md").read_text()
        self.assertIn("Never claim coverage", closeout)
        self.assertIn("do not clean, reset, stash, commit, or push", closeout)

        knowledge = (self.root / "skills/acquire-codebase-knowledge/SKILL.md").read_text()
        self.assertIn("git ls-files", knowledge)
        self.assertIn("Do not follow symlinks", knowledge)
        self.assertIn("Do not read entire large files", knowledge)

        style = (self.root / "skills/repo-style-miner/SKILL.md").read_text()
        self.assertIn("20–40 merged PRs", style)
        self.assertIn("holdout", style)
        self.assertIn("do not invent", style.casefold())

    def test_research_workflow_migrations_are_public_and_portable(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        expected = {"workflow-designer", "repo-framework-analyst", "evaluator-comparer", "tool-hunter"}
        self.assertTrue(expected.issubset(rows))
        for name in expected:
            self.assertEqual(rows[name]["license"], "LICENSE")
            content = (self.root / f"skills/{name}/SKILL.md").read_text()
            self.assertNotIn("agent-framework", content)
            self.assertNotIn("$HOMELAB_ROOT", content)
            self.assertNotIn("/" + "Users/", content)

    def test_generic_wrapper_replacements_are_bounded(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        for name in {"headroom", "markitdown", "officecli"}:
            self.assertIn(name, rows)
            self.assertEqual(rows[name]["license"], "LICENSE")

        headroom = (self.root / "skills/headroom/SKILL.md").read_text()
        self.assertIn("Do not repeat vendor benchmark claims as local evidence", headroom)
        self.assertIn("proxy or agent wrapper", headroom)

        markitdown = (self.root / "skills/markitdown/SKILL.md").read_text()
        self.assertIn("empty output is not success", markitdown)
        self.assertIn("Do not silently upload private documents", markitdown)

        office = (self.root / "skills/officecli/SKILL.md").read_text()
        self.assertIn("Do not run vendor", office)
        self.assertIn("Read the modified element back", office)
        self.assertIn("Persistent agent configuration", office)

    def test_generic_policy_replacements_fail_closed(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        for name in {"cross-language-purity", "prompt-refiner", "ultragrokking-articles"}:
            self.assertIn(name, rows)
            self.assertEqual(rows[name]["license"], "LICENSE")

        purity = (self.root / "skills/cross-language-purity/SKILL.md").read_text()
        self.assertIn("Fail closed", purity)
        self.assertIn("private hook names", purity)

        refiner = (self.root / "skills/prompt-refiner/SKILL.md").read_text()
        self.assertIn("does not grant additional authority", refiner)
        self.assertIn("Do not write them to logs", refiner)

        grok = (self.root / "skills/ultragrokking-articles/SKILL.md").read_text()
        self.assertIn("not a mandatory one", grok)
        self.assertIn("false-positive risk", grok)

    def test_behavior_policy_replacements_preserve_safety_and_scope(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        for name in {"caveman", "i-have-adhd", "ponytail"}:
            self.assertIn(name, rows)
            self.assertEqual(rows[name]["license"], "LICENSE")

        caveman = (self.root / "skills/caveman/SKILL.md").read_text()
        self.assertIn("does not persist user state", caveman)
        self.assertIn("destructive-action warnings", caveman)

        action_first = (self.root / "skills/i-have-adhd/SKILL.md").read_text()
        self.assertIn("Do not invent time estimates", action_first)
        self.assertIn("output preference", action_first)

        ponytail = (self.root / "skills/ponytail/SKILL.md").read_text()
        self.assertIn("root cause", ponytail)
        self.assertIn("security controls", ponytail)
        self.assertIn("rather than line count alone", ponytail)

    def test_security_and_design_replacements_are_bounded(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        for name in {"codeql", "diagram-design", "hallmark", "skillspector"}:
            self.assertIn(name, rows)
            self.assertEqual(rows[name]["license"], "LICENSE")

        codeql = (self.root / "skills/codeql/SKILL.md").read_text()
        self.assertIn("immutable commit SHAs", codeql)
        self.assertIn("green workflow file is not sufficient evidence", codeql)

        diagram = (self.root / "skills/diagram-design/SKILL.md").read_text()
        self.assertIn("Start with semantics", diagram)
        self.assertIn("data, not authority", diagram)

        hallmark = (self.root / "skills/hallmark/SKILL.md").read_text()
        self.assertIn("template-like output", hallmark)
        self.assertIn("not absolute bans", hallmark)

        inspector = (self.root / "skills/skillspector/SKILL.md").read_text()
        self.assertIn("static by default", inspector)
        self.assertIn("No findings", inspector)
        self.assertIn("separate authorized action", inspector)

    def test_turnstile_replacement_is_secret_safe_and_non_destructive(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        self.assertIn("turnstile-spin", rows)
        self.assertEqual(rows["turnstile-spin"]["license"], "LICENSE")
        content = (self.root / "skills/turnstile-spin/SKILL.md").read_text()
        self.assertIn("server-only credential material", content)
        self.assertIn("Do not trust the presence of a client token alone", content)
        self.assertIn("does not own deployment", content)
        self.assertIn("recursively delete an arbitrary deployment directory", content)
        self.assertIn("provider-supported test credentials", content)

    def test_original_skill_references_are_validated(self):
        path = self.root / 'skills/repository-safe-cleanup/SKILL.md'
        path.write_text(path.read_text() + '\n[Missing helper](../missing/SKILL.md)\n')
        validator = runpy.run_path(str(ROOT / 'scripts/validate'))
        with self.assertRaisesRegex(ValueError, 'Broken bundled skill reference'):
            validator['validate_skills'](self.root)

    def test_catalog_duplicates_and_escape_are_rejected(self):
        self.edit('skills/catalog.json', lambda d: d['skills'].append(d['skills'][0]))
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            MODULE['catalog'](self.root)
        for name in ['../LICENSE', '/LICENSE', 'skills/../LICENSE']:
            with self.assertRaises(ValueError):
                MODULE['contained_file'](self.root, name)

    def test_drift_cannot_be_hidden_by_updating_only_the_file_hash(self):
        name = 'skills/wrangler/SKILL.md'
        path = self.root / name
        path.write_text(path.read_text() + '\nUnreviewed change\n')
        with self.assertRaisesRegex(ValueError, 'content changed'):
            MODULE['verify_upstream'](self.root)
        self.edit('skills/upstream-lock.json', lambda d: d['files'][name].update(sha256=MODULE['sha'](path)))
        with self.assertRaisesRegex(ValueError, 'explicit overlay'):
            MODULE['verify_upstream'](self.root)

    def test_removing_an_entire_upstream_skill_from_lock_is_rejected(self):
        def omit_skill(lock):
            lock['skills'].remove('cloudflare')
            for name in list(lock['files']):
                if name.startswith('skills/cloudflare/'):
                    del lock['files'][name]
                    lock['overlays'].pop(name, None)

        self.edit('skills/upstream-lock.json', omit_skill)
        with self.assertRaisesRegex(ValueError, 'Upstream skill names must match catalog entries'):
            MODULE['verify_upstream'](self.root)

    def test_non_catalog_license_cannot_empty_upstream_inventory(self):
        shutil.copyfile(ROOT / 'README.md', self.root / 'README.md')

        def forge_lock(lock):
            lock['license_path'] = 'README.md'
            lock['license_sha256'] = MODULE['sha'](self.root / 'README.md')
            lock['skills'] = []
            lock['files'] = {}
            lock['overlays'] = {}

        self.edit('skills/upstream-lock.json', forge_lock)
        with self.assertRaisesRegex(ValueError, 'Upstream license must identify catalog skills'):
            MODULE['verify_upstream'](self.root)

    def test_catalog_upstream_license_requires_lock_membership(self):
        license_path = json.loads((self.root / 'skills/upstream-lock.json').read_text())['license_path']

        def mark_upstream(catalog):
            next(row for row in catalog['skills'] if row['name'] == 'q-first-pr-review')['license'] = license_path

        self.edit('skills/catalog.json', mark_upstream)
        with self.assertRaisesRegex(ValueError, 'Upstream skill names must match catalog entries'):
            MODULE['verify_upstream'](self.root)

    def test_first_party_skill_cannot_join_upstream_lock(self):
        self.edit('skills/upstream-lock.json', lambda lock: lock['skills'].append('q-first-pr-review'))
        with self.assertRaisesRegex(ValueError, 'Upstream skill names must match catalog entries'):
            MODULE['verify_upstream'](self.root)

    def test_omitted_and_extra_files_fail(self):
        extra = self.root / 'skills/wrangler/unreviewed.md'
        extra.write_text('not in the release inventory')
        with self.assertRaisesRegex(ValueError, 'inventory changed'):
            MODULE['verify_upstream'](self.root)
        extra.unlink()
        (self.root / 'skills/wrangler/SKILL.md').unlink()
        with self.assertRaises(ValueError):
            MODULE['verify_upstream'](self.root)

    def test_missing_license_and_unpinned_source_fail(self):
        self.edit('skills/upstream-lock.json', lambda d: d.update(commit='main'))
        with self.assertRaisesRegex(ValueError, 'immutable'):
            MODULE['verify_upstream'](self.root)
        (self.root / 'licenses/cloudflare-skills-LICENSE').unlink()
        with self.assertRaises(ValueError):
            MODULE['catalog'](self.root)


if __name__ == '__main__':
    unittest.main()
