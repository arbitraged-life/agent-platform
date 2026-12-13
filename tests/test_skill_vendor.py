"""Vendoring writes pinned upstream blobs as data and records exact hashes; no network."""
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
# qlty-ignore(bandit:B404): Local Git fixtures with fixed arguments, no shell.
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
VENDOR = runpy.run_path(str(ROOT / 'scripts/skill_vendor.py'))


def git(cwd, *args):
    environment = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    environment.update(GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid',
                       GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1')
    # qlty-ignore(bandit:B603): Local fixture Git with fixed arguments, no shell.
    return subprocess.run([shutil.which('git'), *args], cwd=cwd, env=environment, check=True,
                          capture_output=True, text=True).stdout.strip()


class VendorTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name)
        self.upstream = base / 'upstream'
        (self.upstream / 'skills/demo/scripts').mkdir(parents=True)
        (self.upstream / 'skills/demo/SKILL.md').write_text('---\nname: demo\ndescription: d\n---\n')
        script = self.upstream / 'skills/demo/scripts/run.sh'
        script.write_text('#!/bin/sh\necho hi\n')
        script.chmod(0o755)
        (self.upstream / 'LICENSE').write_text('MIT fixture\n')
        git(self.upstream, 'init', '--quiet')
        git(self.upstream, 'add', '.')
        git(self.upstream, 'commit', '--quiet', '-m', 'init')
        self.commit = git(self.upstream, 'rev-parse', 'HEAD')
        self.root = base / 'repo'
        (self.root / 'skills').mkdir(parents=True)
        (self.root / 'licenses').mkdir()
        self.write_lock()

    def write_lock(self, folder='skills/demo'):
        lock = {'schema_version': 1, 'files': {}, 'sources': {'fixture': {
            'repository': 'https://github.com/example/fixture', 'commit': self.commit, 'license': 'MIT',
            'license_files': {'licenses/fixture-LICENSE': {'upstream_path': 'LICENSE', 'sha256': ''}},
            'skills': {'demo': folder}}}}
        (self.root / 'skills/vendor-lock.json').write_text(json.dumps(lock))

    def test_sync_writes_blobs_modes_and_hashes(self):
        stale = self.root / 'skills/demo/stale.md'
        stale.parent.mkdir(parents=True)
        stale.write_text('old')
        VENDOR['sync'](self.root, ['fixture'], False, self.upstream / '.git')
        lock = json.loads((self.root / 'skills/vendor-lock.json').read_text())
        self.assertEqual(set(lock['files']), {'skills/demo/SKILL.md', 'skills/demo/scripts/run.sh'})
        self.assertFalse(stale.exists())
        script = self.root / 'skills/demo/scripts/run.sh'
        self.assertTrue(os.access(script, os.X_OK))
        self.assertEqual(lock['files']['skills/demo/scripts/run.sh']['sha256'],
                         hashlib.sha256(script.read_bytes()).hexdigest())
        self.assertEqual(lock['files']['skills/demo/scripts/run.sh']['upstream_path'], 'skills/demo/scripts/run.sh')
        self.assertEqual((self.root / 'licenses/fixture-LICENSE').read_text(), 'MIT fixture\n')

    def test_symlinks_and_escaping_paths_are_refused(self):
        os.symlink('SKILL.md', self.upstream / 'skills/demo/link.md')
        git(self.upstream, 'add', '.')
        git(self.upstream, 'commit', '--quiet', '-m', 'link')
        self.commit = git(self.upstream, 'rev-parse', 'HEAD')
        self.write_lock()
        with self.assertRaisesRegex(ValueError, 'non-regular'):
            VENDOR['sync'](self.root, ['fixture'], False, self.upstream / '.git')
        self.write_lock('skills/../LICENSE')
        with self.assertRaisesRegex(ValueError, 'Invalid upstream path'):
            VENDOR['sync'](self.root, ['fixture'], False, self.upstream / '.git')

    def test_catalog_descriptions_follow_upstream_frontmatter(self):
        (self.root / 'skills/catalog.json').write_text(json.dumps({'schema_version': 1, 'skills': [
            {'name': 'demo', 'description': 'stale', 'path': 'skills/demo/SKILL.md',
             'license': 'licenses/fixture-LICENSE'}]}))
        VENDOR['sync'](self.root, ['fixture'], False, self.upstream / '.git', catalog=True)
        rows = json.loads((self.root / 'skills/catalog.json').read_text())['skills']
        self.assertEqual(rows[0]['description'], 'd')

    def test_frontmatter_needs_fences_name_and_description(self):
        parse = VENDOR['frontmatter']
        self.assertEqual(parse('---\nname: demo\ndescription: run --- then deploy\n---\nbody\n', 'demo')['description'],
                         'run --- then deploy')
        self.assertEqual(parse('\ufeff\n---\nname: demo\ndescription: d\n---\n', 'demo')['description'], 'd')
        for text in ['---\nname: demo\n---\n', '---\nname: other\ndescription: d\n---\n', 'no frontmatter']:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse(text, 'demo')

    def test_unpinned_or_non_github_source_is_refused(self):
        lock = json.loads((self.root / 'skills/vendor-lock.json').read_text())
        for field, value in [('commit', 'main'), ('repository', 'file:///tmp/x')]:
            source = dict(lock['sources']['fixture'], **{field: value})
            with self.subTest(field=field), self.assertRaises(ValueError):
                VENDOR['validate_source']('fixture', source)

    def test_option_like_git_arguments_and_paths_are_refused(self):
        for value in ['--upload-pack=touch /tmp/x', '-c']:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'unexpected Git argument'):
                VENDOR['git'](None, 'ls-remote', value, 'HEAD')
        for value in ['-rf', 'skills/-x/SKILL.md']:
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, 'Invalid upstream path'):
                VENDOR['upstream_path'](value)
        lock = json.loads((self.root / 'skills/vendor-lock.json').read_text())
        source = dict(lock['sources']['fixture'], license_files=None)
        with self.assertRaisesRegex(ValueError, 'license files must be a mapping'):
            VENDOR['validate_source']('fixture', source)

if __name__ == '__main__':
    unittest.main()
