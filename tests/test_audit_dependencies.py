"""Advisory coverage and fail-closed behavior use mocked npm, never the network."""
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import json
import os
from pathlib import Path
import shutil
# qlty-ignore(bandit:B404): Local Git fixtures and mocked npm results only.
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/audit_dependencies.py'
SPEC = spec_from_loader('audit_dependencies', SourceFileLoader('audit_dependencies', str(SCRIPT)))
module = module_from_spec(SPEC)
SPEC.loader.exec_module(module)


class AdvisoryTests(unittest.TestCase):
    @staticmethod
    def git(root, *args):
        environment = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
        # qlty-ignore(bandit:B603): Local Git index fixture with fixed arguments, no shell.
        subprocess.run([shutil.which('git'), *args], cwd=root, env=environment,
                       check=True, capture_output=True)

    def fixture(self, root):
        for name in module.LOCKFILES:
            lock = root / name
            lock.parent.mkdir(parents=True, exist_ok=True)
            lock.write_text('{"lockfileVersion":3}')
            (lock.parent / 'package.json').write_text('{"name":"fixture"}')

    @staticmethod
    def report(*, high=0, critical=0, moderate=0, package='vite'):
        return json.dumps({
            "metadata": {"vulnerabilities": {"info": 0, "low": 0, "moderate": moderate,
                                            "high": high, "critical": critical}},
            "vulnerabilities": ({package: {"severity": "critical"}} if critical else
                                {package: {"severity": "high"}} if high else
                                {package: {"severity": "moderate"}} if moderate else {}),
        })

    def test_both_root_and_nested_dev_lockfiles_are_audited_without_install(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(module, 'LOCKFILES', ('package-lock.json', 'fixtures/nested/package-lock.json')):
            root = Path(tmp)
            self.fixture(root)
            calls = []
            def runner(command, **kwargs):
                calls.append((command, kwargs))
                return subprocess.CompletedProcess(command, 0, self.report(moderate=1))
            reports = module.audit_dependencies(root, runner=runner)
            self.assertEqual(len(reports), 2)
            self.assertEqual([str(x[1]['cwd'].relative_to(root)) for x in calls],
                             ['.', 'fixtures/nested'])
            for command, arguments in calls:
                self.assertEqual(command[:2], ['npm', 'audit'])
                self.assertIn('--package-lock-only', command)
                self.assertIn('--ignore-scripts', command)
                self.assertIn('--no-update-notifier', command)
                # Explicit CLI include defeats NODE_ENV=production/npm omit=dev defaults.
                self.assertIn('--include=dev', command)
                self.assertNotIn('--omit=dev', command)
                self.assertEqual(arguments['timeout'], 120)

    def test_git_inventory_rejects_new_or_untracked_declared_locks_before_npm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'source'
            root.mkdir()
            self.git(root, 'init', '--quiet', '--separate-git-dir', str(root.parent / 'metadata'))
            self.fixture(root)
            self.git(root, 'add', '.')
            runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
            package = root / 'new package'
            package.mkdir()
            (package / 'package.json').write_text('{}')
            for name in ('package-lock.json', 'npm-shrinkwrap.json'):
                with self.subTest(name=name):
                    lock = package / name
                    lock.write_text('{}')
                    self.git(root, 'add', 'new package')
                    with self.assertRaisesRegex(RuntimeError, f'new package/{name}'):
                        module.audit_dependencies(root, runner=runner)
                    runner.assert_not_called()
                    self.git(root, 'rm', '--cached', '--', f'new package/{name}')
                    lock.unlink()
            # An untracked lock and a submodule named like a lock are outside this inventory.
            (package / 'package-lock.json').write_text('{}')
            self.git(root, 'update-index', '--add', '--cacheinfo',
                     '160000,' + '1' * 40 + ',vendor/package-lock.json')
            self.assertEqual(len(module.audit_dependencies(root, runner=runner)), len(module.LOCKFILES))
            runner.reset_mock()
            self.git(root, 'rm', '--cached', '--', 'package-lock.json')
            with self.assertRaisesRegex(RuntimeError, 'package-lock.json'):
                module.audit_dependencies(root, runner=runner)
            runner.assert_not_called()

    def test_inherited_alternate_index_cannot_hide_tracked_lockfiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '--quiet')
            self.fixture(root)
            self.git(root, 'add', '.')
            alternate = root / 'alternate-index'
            shutil.copyfile(root / '.git' / 'index', alternate)
            package = root / 'new package'
            package.mkdir()
            (package / 'package.json').write_text('{}')
            (package / 'package-lock.json').write_text('{}')
            self.git(root, 'add', 'new package')
            runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
            with patch.dict(os.environ, {'GIT_INDEX_FILE': str(alternate)}):
                with self.assertRaisesRegex(RuntimeError, 'unlisted: .*new package/package-lock.json'):
                    module.audit_dependencies(root, runner=runner)
            runner.assert_not_called()

    def test_inherited_git_context_does_not_replace_checkout_inventory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '--quiet')
            self.fixture(root)
            self.git(root, 'add', '.')
            runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
            environments = (
                {'GIT_DIR': str(root / 'missing'), 'GIT_WORK_TREE': str(root / 'elsewhere')},
                {'GIT_COMMON_DIR': str(root / 'missing')},
                {'GIT_LITERAL_PATHSPECS': '1'},
                {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'core.repositoryformatversion',
                 'GIT_CONFIG_VALUE_0': '999'},
            )
            for environment in environments:
                with self.subTest(environment=environment), patch.dict(os.environ, environment):
                    reports = module.audit_dependencies(root, runner=runner)
                    self.assertEqual([r['lockfile'] for r in reports], list(module.LOCKFILES))

    def test_coexisting_declared_lockfiles_fail_before_npm_in_checkouts_and_exports(self):
        for relative in module.LOCKFILES:
            for checkout in (False, True):
                with self.subTest(relative=relative, checkout=checkout), tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    shrinkwrap = str(Path(relative).with_name('npm-shrinkwrap.json'))
                    with patch.object(module, 'LOCKFILES', (*module.LOCKFILES, shrinkwrap)):
                        self.fixture(root)
                        if checkout:
                            self.git(root, 'init', '--quiet')
                            self.git(root, 'add', '.')
                        runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
                        with self.assertRaisesRegex(RuntimeError, 'Coexisting npm lockfiles'):
                            module.audit_dependencies(root, runner=runner)
                        runner.assert_not_called()

    def test_untracked_shrinkwrap_cannot_shadow_a_declared_package_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '--quiet')
            self.fixture(root)
            self.git(root, 'add', '.')
            (root / 'npm-shrinkwrap.json').write_text('{}')
            runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
            with self.assertRaisesRegex(RuntimeError, 'Coexisting npm lockfiles'):
                module.audit_dependencies(root, runner=runner)
            runner.assert_not_called()

    def test_shrinkwrap_alone_remains_auditable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(module, 'LOCKFILES', ('npm-shrinkwrap.json', *module.LOCKFILES[1:])):
                self.fixture(root)
                self.git(root, 'init', '--quiet')
                self.git(root, 'add', '.')
                runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
                reports = module.audit_dependencies(root, runner=runner)
                self.assertEqual([r['lockfile'] for r in reports], list(module.LOCKFILES))

    def test_prestaged_lockfile_divergence_fails_without_mutating_source_or_index(self):
        for relative in module.LOCKFILES:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.git(root, 'init', '--quiet')
                self.fixture(root)
                self.git(root, 'add', '.')
                lock = root / relative
                original = lock.read_bytes()
                lock.write_text('{"lockfileVersion":3,"packages":{}}')
                self.git(root, 'add', relative)
                lock.write_bytes(original)
                index = root / '.git' / 'index'
                staged = index.read_bytes()
                runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
                with self.assertRaisesRegex(RuntimeError, 'lockfile differs from the Git index'):
                    module.audit_dependencies(root, runner=runner)
                runner.assert_not_called()
                self.assertEqual(lock.read_bytes(), original)
                self.assertEqual(index.read_bytes(), staged)

    def test_matching_staged_lockfile_contents_are_audited_without_mutation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '--quiet')
            self.fixture(root)
            self.git(root, 'add', '.')
            contents = b'{"lockfileVersion":3,"packages":{}}'
            for relative in module.LOCKFILES:
                (root / relative).write_bytes(contents)
                self.git(root, 'add', relative)
            index = root / '.git' / 'index'
            staged = index.read_bytes()
            runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
            reports = module.audit_dependencies(root, runner=runner)
            self.assertEqual([r['lockfile'] for r in reports], list(module.LOCKFILES))
            self.assertEqual(runner.call_count, len(module.LOCKFILES))
            self.assertEqual(index.read_bytes(), staged)
            for relative in module.LOCKFILES:
                self.assertEqual((root / relative).read_bytes(), contents)

    def test_symlinked_lockfile_cannot_stand_in_for_index_contents(self):
        for staged_link in (False, True):
            with self.subTest(staged_link=staged_link), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.git(root, 'init', '--quiet')
                self.fixture(root)
                self.git(root, 'add', '.')
                lock = root / module.LOCKFILES[0]
                target = root / 'lock-target.json'
                target.write_bytes(lock.read_bytes())
                lock.unlink()
                lock.symlink_to(target.name)
                if staged_link:
                    self.git(root, 'add', module.LOCKFILES[0])
                runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
                with self.assertRaisesRegex(RuntimeError, 'lockfile differs from the Git index'):
                    module.audit_dependencies(root, runner=runner)
                runner.assert_not_called()

    def test_unstaged_lockfile_drift_during_the_last_lookup_fails_closed(self):
        for relative in module.LOCKFILES:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.git(root, 'init', '--quiet')
                self.fixture(root)
                self.git(root, 'add', '.')
                index = root / '.git' / 'index'
                staged = index.read_bytes()
                calls = []
                def runner(command, root=root, relative=relative, **kwargs):
                    calls.append(kwargs['cwd'])
                    if len(calls) == len(module.LOCKFILES):
                        (root / relative).write_text('{"lockfileVersion":3,"packages":{}}')
                    return subprocess.CompletedProcess(command, 0, self.report())
                with self.assertRaisesRegex(RuntimeError, 'lockfile differs from the Git index'):
                    module.audit_dependencies(root, runner=runner)
                self.assertEqual(len(calls), len(module.LOCKFILES))
                self.assertEqual(index.read_bytes(), staged)

    def test_lockfiles_staged_during_the_last_advisory_lookup_fail_closed(self):
        for name in ('package-lock.json', 'npm-shrinkwrap.json'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                self.git(root, 'init', '--quiet')
                self.fixture(root)
                self.git(root, 'add', '.')
                calls = []
                def runner(command, **kwargs):
                    calls.append(kwargs['cwd'])
                    if len(calls) == len(module.LOCKFILES):
                        package = root / 'new package'
                        package.mkdir()
                        (package / 'package.json').write_text('{}')
                        (package / name).write_text('{}')
                        self.git(root, 'add', 'new package')
                    return subprocess.CompletedProcess(command, 0, self.report())
                with self.assertRaisesRegex(RuntimeError, f'new package/{name}'):
                    module.audit_dependencies(root, runner=runner)
                self.assertEqual(len(calls), len(module.LOCKFILES))

    def test_declared_lock_removed_from_index_during_audit_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '--quiet')
            self.fixture(root)
            self.git(root, 'add', '.')
            calls = []
            def runner(command, **kwargs):
                calls.append(kwargs['cwd'])
                if len(calls) == len(module.LOCKFILES):
                    self.git(root, 'rm', '--cached', '--', module.LOCKFILES[0])
                return subprocess.CompletedProcess(command, 0, self.report())
            with self.assertRaisesRegex(RuntimeError, 'not tracked: .*package-lock.json'):
                module.audit_dependencies(root, runner=runner)

    def test_declared_lock_restaged_during_audit_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.git(root, 'init', '--quiet')
            self.fixture(root)
            self.git(root, 'add', '.')
            calls = []
            def runner(command, **kwargs):
                calls.append(kwargs['cwd'])
                if len(calls) == len(module.LOCKFILES):
                    (root / module.LOCKFILES[0]).write_text('{"lockfileVersion":3,"packages":{}}')
                    self.git(root, 'add', module.LOCKFILES[0])
                return subprocess.CompletedProcess(command, 0, self.report())
            with self.assertRaisesRegex(RuntimeError, 'inventory changed'):
                module.audit_dependencies(root, runner=runner)

    def test_snapshot_in_another_repository_does_not_inherit_its_index(self):
        with tempfile.TemporaryDirectory() as tmp:
            outer = Path(tmp)
            self.git(outer, 'init', '--quiet')
            (outer / 'npm-shrinkwrap.json').write_text('{}')
            self.git(outer, 'add', 'npm-shrinkwrap.json')
            root = outer / 'export'
            self.fixture(root)
            runner = Mock(return_value=subprocess.CompletedProcess([], 0, self.report()))
            reports = module.audit_dependencies(root, runner=runner)
            self.assertEqual([r['lockfile'] for r in reports], list(module.LOCKFILES))

    def test_unreadable_checkout_marker_fails_before_npm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fixture(root)
            (root / '.git').write_text('gitdir: missing-metadata\n')
            runner = Mock()
            with self.assertRaisesRegex(RuntimeError, 'Git index'):
                module.audit_dependencies(root, runner=runner)
            runner.assert_not_called()

    def test_high_advisory_is_a_failure_not_a_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fixture(root)
            with self.assertRaisesRegex(RuntimeError, "high/critical"):
                module.audit_dependencies(root, runner=lambda cmd, **kwargs:
                    subprocess.CompletedProcess(cmd, 1, self.report(high=1)))

    def test_critical_only_and_non_advisory_npm_failures_are_fatal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fixture(root)
            for code, payload in [(1, self.report(critical=1)),
                                  (0, self.report(critical=1)),
                                  (1, self.report())]:
                with self.subTest(code=code, payload=payload):
                    with self.assertRaisesRegex(RuntimeError, 'high/critical'):
                        module.audit_dependencies(root, runner=lambda cmd, **kwargs:
                                                  subprocess.CompletedProcess(cmd, code, payload))

    def test_transport_and_nonjson_errors_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fixture(root)
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                module.audit_dependencies(root, runner=lambda cmd, **kwargs:
                    subprocess.CompletedProcess(cmd, 1, "registry timeout"))
            def timed_out(command, **kwargs):
                raise subprocess.TimeoutExpired(command, 120)
            with self.assertRaisesRegex(RuntimeError, "unavailable"):
                module.audit_dependencies(root, runner=timed_out)

    def test_unexpected_stderr_fails_closed_even_with_valid_json_and_zero_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fixture(root)
            def runner(command, **kwargs):
                return subprocess.CompletedProcess(command, 0, self.report(), "registry degraded")
            with self.assertRaisesRegex(RuntimeError, "stderr unavailable"):
                module.audit_dependencies(root, runner=runner)

    def test_missing_and_malformed_vulnerability_map_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.fixture(root)
            report = json.loads(self.report())
            variants = [
                {key: value for key, value in report.items() if key != 'vulnerabilities'},
                *({**report, 'metadata': {'vulnerabilities': bad_counts}}
                  for bad_counts in (None, [], 'zero', 0, True)),
                {**report, 'vulnerabilities': {'undici': None}},
                {**report, 'vulnerabilities': {'undici': {}}},
                {**report, 'vulnerabilities': {'undici': {'severity': 'mystery'}}},
                {**report, 'metadata': {'vulnerabilities': {**report['metadata']['vulnerabilities'],
                                                           'moderate': 1}}},
            ]
            for payload in variants:
                with self.subTest(payload=payload), self.assertRaisesRegex(RuntimeError, 'unavailable'):
                    module.audit_dependencies(root, runner=lambda command, **kwargs:
                                              subprocess.CompletedProcess(command, 0, json.dumps(payload)))

    def test_missing_nested_lockfile_is_not_silently_skipped(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(module, 'LOCKFILES', ('package-lock.json', 'fixtures/nested/package-lock.json')):
            root = Path(tmp)
            self.fixture(root)
            (root / module.LOCKFILES[1]).unlink()
            with self.assertRaisesRegex(RuntimeError, "Missing audited"):
                module.audit_dependencies(root, runner=lambda cmd, **kwargs:
                    subprocess.CompletedProcess(cmd, 0, self.report()))


if __name__ == '__main__':
    unittest.main()
