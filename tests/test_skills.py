"""Pinned skill provenance, discovery, and drift checks."""
import json
from pathlib import Path
import re
import runpy
import shutil
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
MODULE = runpy.run_path(str(ROOT / 'scripts/skills.py'))


def lock_overlays(root):
    return json.loads((root / 'skills/upstream-lock.json').read_text())['overlays']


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
        self.assertEqual(len(lock['files']), 174)
        self.assertEqual(len(lock['overlays']), 17)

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
        for name, content in references.items():
            boundary = next((line for line in content.splitlines()
                             if line.startswith('**Authority boundary:**')), None)
            self.assertIsNotNone(boundary, name)
            self.assertRegex(
                boundary,
                r'implementation-only request (does not authorize|authorizes [^.]*, not )',
                name)
            self.assertRegex(boundary, r'Before [^.]*obtain explicit effect-specific confirmation',
                             name)
            self.assertNotRegex(boundary, r'(?i)without (explicit )?confirmation', name)
        self.assertIn('real delivery', references['deliverability.md'])
        self.assertIn('delivery must also name the sender, recipients, message content or '
                      'approved template, and attachments', references['deliverability.md'])
        self.assertIn('rejecting live inbound email', references['routing.md'])
        self.assertIn('routing address or rule, destination, and intended routing action',
                      references['routing.md'])
        self.assertIn('before rejecting live inbound email with `setReject()`, obtain explicit '
                      'effect-specific confirmation of the exact account, domain, environment, '
                      'affected routing address, and intended rejection behavior',
                      references['routing.md'])

        self.assertIn('does not authorize provider operations or real delivery',
                      catalog['cloudflare-email-service']['description'])
        cli = references['cli-and-mcp.md']
        self.assertIn('npx wrangler email sending enable yourdomain.com', cli)
        self.assertIn('"remote": true', cli)
        self.assertIn('path: `/accounts/${accountId}/email/sending/send`', cli)
        self.assertIn('npx wrangler email sending send', cli)
        self.assertIn('${CLOUDFLARE_ACCOUNT_ID}/email/sending/send', cli)
        self.assertIn('email-service/api/send-emails/workers-api/', references['sending.md'])

    def test_cloudflare_executable_guidance_requires_immutable_inputs(self):
        entrypoints = {
            name: (self.root / f'skills/{name}/SKILL.md').read_text()
            for name in ('agents-sdk', 'sandbox-stable', 'web-perf', 'wrangler')
        }
        combined = '\n'.join(entrypoints.values())
        # Any npx invocation, npm install/add form (any flag order), or
        # auto-confirming npm exec would resolve packages outside the lock.
        for unsafe in (r'@latest', r'\bnpx\s+\S', r'"npx"',
                       r'\bnpm\s+(?:install|i|add)\b',
                       r'\bnpm\s+exec\b[^\n`]*\s(?:--yes|-y)\b'):
            self.assertNotRegex(combined, unsafe)
        for unsafe_example in ('npx -y chrome-devtools-mcp', 'npx --yes wrangler',
                               'npm install -D wrangler', 'npm i --save-dev wrangler',
                               'npm exec --yes -- wrangler', '"npx", "-y"'):
            self.assertTrue(any(re.search(pattern, unsafe_example) for pattern in (
                r'\bnpx\s+\S', r'"npx"', r'\bnpm\s+(?:install|i|add)\b',
                r'\bnpm\s+exec\b[^\n`]*\s(?:--yes|-y)\b')), unsafe_example)
        for content in entrypoints.values():
            self.assertIn('available skills', content)
            self.assertIn('exact', content)
            self.assertIn('integrity', content)
        self.assertIn('wrangler --version', entrypoints['wrangler'])
        self.assertIn('npm ls agents --depth=0', entrypoints['agents-sdk'])
        self.assertIn('docker info', entrypoints['sandbox-stable'])
        self.assertIn('node_modules/.bin/chrome-devtools-mcp', entrypoints['web-perf'])

        tunnel = '\n'.join(
            path.read_text()
            for path in sorted((self.root / 'skills/cloudflare/references/tunnel').glob('*.md')))
        self.assertNotIn('cloudflare/cloudflared:', tunnel)
        self.assertEqual(
            re.findall(r'cloudflare/cloudflared\b(?!/)[^`\s]*', tunnel),
            ['cloudflare/cloudflared@sha256:<REVIEWED_64_HEX_MANIFEST_DIGEST>'])
        self.assertIn('never a mutable tag', tunnel)

        fallback = (self.root / 'skills/cloudflare/SKILL.md').read_text()
        for expected in ('does not authorize adopting it', 'exact version and expected integrity',
                         'Never use a global install, a floating tag, or an auto-download',
                         "user's explicit confirmation of the account, environment and effect"):
            self.assertIn(expected, fallback)
        for name in ('README.md', 'api.md'):
            self.assertIn('image-digest rule in [patterns.md](./patterns.md)',
                          (self.root / 'skills/cloudflare/references/tunnel' / name).read_text())
        self.assertIn('by its reviewed manifest digest, not by a tag', entrypoints['sandbox-stable'])
        self.assertIn('never use a global install, a floating tag or an auto-download',
                      entrypoints['sandbox-stable'])
        for name in lock_overlays(self.root):
            self.assertIn('Modified by Agent Platform', (self.root / name).read_text(), name)
        for name in ('cloudflare', 'durable-objects', 'workers-best-practices', 'wrangler'):
            content = (self.root / f'skills/{name}/SKILL.md').read_text()
            self.assertIn('explicit confirmation of the account, environment and effect', content, name)
            self.assertRegex(content, r'(?i)never use a global install|do not use [^.]*a global install', name)
        for name in ('agents-sdk', 'sandbox-stable'):
            self.assertIn('explicit confirmation of the account, environment and effect',
                          entrypoints[name], name)
        email = (self.root / 'skills/cloudflare-email-service/SKILL.md').read_text()
        self.assertIn("Run Wrangler only as the project's reviewed local binary", email)
        self.assertIn('exact version with expected integrity in a reviewed project lock', email)
        for name in ('agents-sdk', 'cloudflare', 'durable-objects', 'sandbox-stable',
                     'workers-best-practices', 'wrangler'):
            self.assertIn('they never approve an install, a sign-in, an account change or a deployment',
                          (self.root / f'skills/{name}/SKILL.md').read_text(), name)
        self.assertIn("The recommendation to move to `cf` is upstream advice", entrypoints['wrangler'])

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

    def test_upstream_replacements_are_vendored_with_licenses(self):
        rows = {row["name"]: row for row in MODULE["catalog"](self.root)}
        lock = MODULE["verify_vendor"](self.root)
        expected = {
            "acquire-codebase-knowledge", "caveman", "codeql", "docx", "frontend-design",
            "headroom", "i-have-adhd", "markitdown", "penetration-testing-with-strix",
            "ponytail", "pptx", "skill-inspector", "turnstile-spin", "xlsx",
            "codebase-design", "domain-modeling", "grilling",
            "improve-codebase-architecture",
        }
        vendored = {name for source in lock["sources"].values() for name in source["skills"]}
        self.assertEqual(vendored, expected)
        for name in {"hallmark", "officecli", "skillspector"}:
            self.assertNotIn(name, rows)
        for source in lock["sources"].values():
            self.assertRegex(source["commit"], r"^[0-9a-f]{40}$")
            self.assertTrue(source["repository"].startswith("https://github.com/"))

    def test_scanners_exclude_the_vendored_skills(self):
        lock = json.loads((ROOT / "skills/vendor-lock.json").read_text())
        vendored = {name for source in lock["sources"].values() for name in source["skills"]}
        lines = (ROOT / ".sonarcloud.properties").read_text().splitlines()
        value = next(line.split("=", 1)[1] for line in lines if line.startswith("sonar.exclusions="))
        self.assertEqual(set(value.split(",")), {f"skills/{name}/**" for name in vendored})
        qlty = (ROOT / ".qlty/qlty.toml").read_text()
        for name in vendored:
            self.assertIn(f'"skills/{name}/**",', qlty)

    def test_vendored_content_drift_is_rejected(self):
        path = self.root / "skills/caveman/SKILL.md"
        path.write_text(path.read_text() + "\nlocal edit\n")
        with self.assertRaisesRegex(ValueError, "Vendored skill content changed"):
            MODULE["verify_vendor"](self.root)

    def test_vendored_inventory_and_license_drift_is_rejected(self):
        (self.root / "skills/ponytail/extra.md").write_text("extra")
        with self.assertRaisesRegex(ValueError, "inventory"):
            MODULE["verify_vendor"](self.root)
        (self.root / "skills/ponytail/extra.md").unlink()
        (self.root / "licenses/ponytail-LICENSE").write_text("changed")
        with self.assertRaisesRegex(ValueError, "license changed"):
            MODULE["verify_vendor"](self.root)

    def test_vendored_skill_cannot_be_claimed_by_two_sources(self):
        self.edit("skills/vendor-lock.json",
                  lambda d: d["sources"]["ponytail"]["skills"].update({"caveman": "skills/caveman"}))
        with self.assertRaisesRegex(ValueError, "more than one source"):
            MODULE["verify_vendor"](self.root)

    def test_original_skill_references_are_validated(self):
        path = self.root / 'skills/repository-migration/SKILL.md'
        path.write_text(path.read_text() + '\n[Missing helper](../missing/SKILL.md)\n')
        validator = runpy.run_path(str(ROOT / 'scripts/validate'))
        with self.assertRaisesRegex(ValueError, 'Broken bundled skill reference'):
            validator['validate_skills'](self.root)

    def test_links_inside_fenced_examples_are_not_bundle_references(self):
        (self.root / 'README.md').write_text('')  # caveman's vendored README links to it
        path = self.root / 'skills/repository-migration/SKILL.md'
        path.write_text(path.read_text() + '\n```md\n[Sample](./src/sample/GLOSSARY.md)\n```\n')
        runpy.run_path(str(ROOT / 'scripts/validate'))['validate_skills'](self.root)

    def test_longer_closing_fence_does_not_hide_a_broken_link(self):
        (self.root / 'README.md').write_text('')
        path = self.root / 'skills/repository-migration/SKILL.md'
        path.write_text(path.read_text()
                        + '\n```md\nsample\n````\n[Missing](../missing/SKILL.md)\n```\ncode\n```\n')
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
