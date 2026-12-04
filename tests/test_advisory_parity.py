"""Focused, offline checks for the release and Node advisory workflows."""
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
from email.message import Message


ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / 'scripts/ci_release_parity.py'
FIXTURES = ROOT / 'scripts/ci_fixture_compatibility.py'
COMMIT = 'a' * 40


def run_cli(script, *args, **values):
    environment = {key: value for key, value in os.environ.items()
                   if key not in {'GITHUB_OUTPUT', 'GITHUB_STEP_SUMMARY'}}
    environment.update(values)
    return subprocess.run([sys.executable, '-I', str(script), *map(str, args)],
                          env=environment, capture_output=True, text=True, timeout=15)


def release_module():
    spec = importlib.util.spec_from_file_location('ci_release_parity', RELEASE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReleaseParityTests(unittest.TestCase):
    def archive_result(self, directory, payload=b'release bytes'):
        bundle = directory / 'agent-platform.tar'
        with tarfile.open(bundle, 'w') as archive:
            member = tarfile.TarInfo('safe.txt')
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
        lock = directory / 'agent-platform.lock.json'
        lock.write_text(json.dumps({'schema_version': 1, 'commit': COMMIT,
                                    'sha256': hashlib.sha256(bundle.read_bytes()).hexdigest(),
                                    'artifact': bundle.name}, indent=2) + '\n')
        result = run_cli(RELEASE, 'inspect', '--directory', directory, '--commit', COMMIT)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_identical_archives_and_locks_compare_and_reviewed_lock_is_honored(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            result = self.archive_result(directory)
            response = run_cli(RELEASE, 'compare', '--commit', COMMIT,
                               LEFT_RESULT=json.dumps(result), RIGHT_RESULT=json.dumps(result),
                               REVIEWED_LOCK_SHA256=result['source_lock_sha256'])
            self.assertEqual(response.returncode, 0, response.stderr)

    def test_official_archive_basename_preserves_independently_pinned_lock_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.archive_result(directory)
            official = 'agent-platform-v0.4.0.tar'
            (directory / 'agent-platform.tar').rename(directory / official)
            lock_path = directory / 'agent-platform.lock.json'
            lock = json.loads(lock_path.read_text())
            lock['artifact'] = official
            lock_path.write_text(json.dumps(lock, indent=2) + '\n')
            response = run_cli(RELEASE, 'inspect', '--directory', directory,
                               '--commit', COMMIT, '--tag', 'v0.4.0')
            self.assertEqual(response.returncode, 0, response.stderr)
            result = json.loads(response.stdout)
            self.assertEqual(result['source_lock_sha256'], hashlib.sha256(lock_path.read_bytes()).hexdigest())

    def test_candidate_script_is_never_executed_by_trusted_builder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            candidate = root / 'scripts/platform-release.py'
            candidate.parent.mkdir()
            marker = root / 'untrusted-script-executed'
            candidate.write_text(f'from pathlib import Path\nPath({str(marker)!r}).write_text(\"executed\")\n')
            response = run_cli(RELEASE, 'build', '--root', root, '--commit', COMMIT)
            self.assertNotEqual(response.returncode, 0)
            self.assertFalse(marker.exists(), 'The source candidate must be treated as data, not executable tooling')

    def test_source_resolution_requires_full_commit_and_safe_official_tag(self):
        good = run_cli(RELEASE, 'resolve', '--commit', COMMIT, '--tag', 'v0.4.0')
        self.assertEqual(good.returncode, 0, good.stderr)
        for commit, tag in [('main', 'v0.4.0'), (COMMIT, '../unsafe'), (COMMIT, '::error::')]:
            bad = run_cli(RELEASE, 'resolve', '--commit', commit, '--tag', tag)
            self.assertNotEqual(bad.returncode, 0)
            self.assertNotIn('::error::', bad.stdout + bad.stderr)

    def test_requested_public_asset_requires_reviewed_pin_and_numeric_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.archive_result(Path(tmp))
            for asset, pin in [('123', ''), ('../unsafe', result['source_lock_sha256'])]:
                response = run_cli(RELEASE, 'compare', '--commit', COMMIT,
                                   LEFT_RESULT=json.dumps(result), RIGHT_RESULT=json.dumps(result),
                                   PUBLISHED_ASSET_ID=asset, REVIEWED_LOCK_SHA256=pin,
                                   GITHUB_REPOSITORY='example/public-repo')
                self.assertNotEqual(response.returncode, 0)

    def test_downloaded_public_asset_digest_must_match_reviewed_rebuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.archive_result(Path(tmp))
            module = release_module()
            environment = {'LEFT_RESULT': json.dumps(result), 'RIGHT_RESULT': json.dumps(result),
                           'PUBLISHED_ASSET_ID': '123', 'GITHUB_REPOSITORY': 'example/public-repo',
                           'REVIEWED_LOCK_SHA256': result['source_lock_sha256']}
            with patch.dict(os.environ, environment, clear=True):
                with patch.object(module, 'download_public_asset', return_value=result['archive_sha256']) as download:
                    self.assertEqual(module.compare(COMMIT), result)
                    download.assert_called_once_with('example/public-repo', '123')
                with patch.object(module, 'download_public_asset', return_value='c' * 64):
                    with self.assertRaisesRegex(ValueError, 'published asset'):
                        module.compare(COMMIT)
                with patch.object(module, 'download_public_asset', side_effect=OSError('missing asset')):
                    with self.assertRaises(OSError):
                        module.compare(COMMIT)

    def test_public_asset_download_hashes_bytes_without_credentials_and_bounds_input(self):
        module = release_module()
        for content_type, limit, accepted in [('application/octet-stream', 1024, True),
                                               ('application/json', 1024, False),
                                               ('application/octet-stream', 1, False)]:
            source = io.BytesIO(b'public archive bytes')
            source.headers = Message()
            source.headers['Content-Type'] = content_type
            with patch.object(module, 'build_opener') as factory, patch.object(module, 'MAX_BYTES', limit):
                factory.return_value.open.return_value = source
                if accepted:
                    actual = module.download_public_asset('example/public-repo', '123')
                    self.assertEqual(actual, hashlib.sha256(b'public archive bytes').hexdigest())
                    request = factory.return_value.open.call_args.args[0]
                    self.assertEqual(request.full_url, 'https://api.github.com/repos/example/public-repo/releases/assets/123')
                    self.assertIsNone(request.get_header('Authorization'))
                else:
                    with self.assertRaises(ValueError):
                        module.download_public_asset('example/public-repo', '123')
        with self.assertRaises(ValueError):
            module.PublicAssetRedirects().redirect_request(None, None, 302, '', {}, 'https://example.invalid/asset')

    def test_tar_lock_commit_and_reviewed_reference_mismatches_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = self.archive_result(Path(tmp))
            for field, wrong in [('archive_sha256', 'b' * 64),
                                 ('source_lock_sha256', 'b' * 64), ('commit', 'b' * 40)]:
                with self.subTest(field=field):
                    changed = {**result, field: wrong}
                    response = run_cli(RELEASE, 'compare', '--commit', COMMIT,
                                       LEFT_RESULT=json.dumps(result), RIGHT_RESULT=json.dumps(changed))
                    self.assertNotEqual(response.returncode, 0)
            for pin in ['b' * 64, '::error::untrusted\ntext']:
                response = run_cli(RELEASE, 'compare', '--commit', COMMIT,
                                   LEFT_RESULT=json.dumps(result), RIGHT_RESULT=json.dumps(result),
                                   REVIEWED_LOCK_SHA256=pin)
                self.assertNotEqual(response.returncode, 0)
                self.assertNotIn('::error::', response.stdout + response.stderr)

    def test_modified_archive_is_not_accepted_as_a_valid_build_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            self.archive_result(directory)
            with (directory / 'agent-platform.tar').open('ab') as output:
                output.write(b'changed')
            result = run_cli(RELEASE, 'inspect', '--directory', directory, '--commit', COMMIT)
            self.assertNotEqual(result.returncode, 0)


class FixtureParityTests(unittest.TestCase):
    def test_reports_compare_semantics_but_reject_failed_or_skipped_tests(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            routing = directory / 'routing.json'
            benchmark = directory / 'benchmark.xml'
            routing.write_text(json.dumps({'passed': 1, 'total': 1, 'results': [
                {'name': 'safe route', 'actual': 'local', 'pass': True}]}))
            def normalize(xml):
                benchmark.write_text(xml)
                return run_cli(FIXTURES, 'normalize', '--commit', COMMIT,
                               '--routing', routing, '--benchmark', benchmark)
            first = normalize('<testsuites><testsuite><testcase name="safe case" time="0.1"/></testsuite></testsuites>')
            second = normalize('<testsuites><testsuite><testcase name="safe case" time="99.2"/></testsuite></testsuites>')
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(first.stdout, second.stdout)
            for status in ['failure', 'error', 'skipped']:
                failed = normalize(f'<testsuites><testsuite><testcase name="safe case"><{status}/></testcase></testsuite></testsuites>')
                self.assertNotEqual(failed.returncode, 0)
            routing.write_text(json.dumps({'passed': 0, 'total': 1, 'results': [
                {'name': '::error::unsafe text', 'actual': 'wrong', 'pass': False}]}))
            failed = normalize('<testsuites><testcase name="safe case"/></testsuites>')
            self.assertNotEqual(failed.returncode, 0)
            self.assertNotIn('::error::', failed.stdout + failed.stderr)

    def semantic_result(self):
        return {'commit': COMMIT, 'routing_sha256': 'a' * 64,
                'benchmark_sha256': 'b' * 64, 'routing_cases': 2, 'benchmark_cases': 2}

    def test_identical_semantics_compare_without_node_version_or_timing(self):
        result = self.semantic_result()
        response = run_cli(FIXTURES, 'compare', '--commit', COMMIT,
                           LEFT_RESULT=json.dumps(result), RIGHT_RESULT=json.dumps(result))
        self.assertEqual(response.returncode, 0, response.stderr)

    def test_semantic_divergence_or_missing_results_fail(self):
        result = self.semantic_result()
        for changed in [{**result, 'routing_sha256': 'c' * 64},
                        {**result, 'benchmark_sha256': 'c' * 64}, {},
                        {**result, 'benchmark_cases': 0}]:
            response = run_cli(FIXTURES, 'compare', '--commit', COMMIT,
                               LEFT_RESULT=json.dumps(result), RIGHT_RESULT=json.dumps(changed))
            self.assertNotEqual(response.returncode, 0)


if __name__ == '__main__':
    unittest.main()
