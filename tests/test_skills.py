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
        self.assertEqual(len(lock['overlays']), 10)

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
        self.assertEqual(rows["acquire-codebase-knowledge"]["license"], "LICENSE")
        knowledge = (self.root / "skills/acquire-codebase-knowledge/SKILL.md").read_text()
        self.assertIn("git ls-files", knowledge)
        self.assertIn("Do not follow symlinks", knowledge)
        self.assertIn("Do not read entire large files", knowledge)

    def test_retired_skills_are_absent_and_folded(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        retired = {
            "aggressive-repository-cleanup", "autonomous-pr-integration",
            "chatgpt-harness", "cleanup-verification-qa", "cross-language-purity",
            "diagram-design", "evaluating-new-projects", "javascript-typescript-jest",
            "prompt-refiner", "repo-style-miner", "repository-safe-cleanup",
            "repository-systematic-audit", "session-close-out",
            "ultragrokking-articles", "website-change-monitoring", "workflow-designer",
        }
        for name in retired:
            self.assertNotIn(name, rows)
            self.assertFalse((self.root / "skills" / name).exists())

        migration = (self.root / "skills/repository-migration/SKILL.md").read_text()
        for phase in ("## 1. Audit", "## 2. Migrate", "## 3. Verify", "## 4. Remove"):
            self.assertIn(phase, migration)

        status = (self.root / "skills/status-report/SKILL.md").read_text()
        self.assertIn("## Safe-to-close check", status)
        self.assertIn("## Merge gate", status)

        research = (self.root / "skills/research-router/SKILL.md").read_text()
        self.assertIn("Applying an article or paper to a decision", research)
        self.assertIn("test it in isolation", research)

        host = self.root / "skills/execution-router/references"
        self.assertIn("prompt text does not reproduce", (host / "chatgpt-host.md").read_text().casefold())
        self.assertTrue((host / "claude-host.md").is_file())
        self.assertIn("references/claude-host.md",
                      (self.root / "skills/execution-router/SKILL.md").read_text())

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
        for name in {"codeql", "hallmark", "skillspector"}:
            self.assertIn(name, rows)
            self.assertEqual(rows[name]["license"], "LICENSE")

        codeql = (self.root / "skills/codeql/SKILL.md").read_text()
        self.assertIn("immutable commit SHAs", codeql)
        self.assertIn("green workflow file is not sufficient evidence", codeql)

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
        path = self.root / 'skills/repository-migration/SKILL.md'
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
