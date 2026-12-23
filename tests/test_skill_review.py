import base64
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from ci_checks import review_data as data
from ci_checks import review_diff as diff
from ci_checks import review_tracked as tracked
from ci_checks import review_matching as matching
from ci_checks import review_github as github
from ci_checks import review_local as local
from ci_checks import review_log as evidence
from ci_checks import review_evaluator as evaluator
from ci_checks.process import Result
from ci_checks import review_metrics as metrics
from ci_checks import review_policy as policy
from ci_checks import review_summary as presentation

A, B = 'a' * 40, 'b' * 40


def entry(repo='owner/repo', commit=A, path='skills/demo/SKILL.md'):
    return dict(source=repo, sourceType='github', commit=commit, skillPath=path, ref='main', computedHash='c' * 64)


def blob(sha=A, mode='100644'):
    return dict(sha=sha, mode=mode, type='blob', size=3)


class LockTests(unittest.TestCase):
    def test_missing_base_and_empty_filtered_change_are_distinct(self):
        self.assertEqual(data.load_lock(None), {})
        self.assertEqual(matching.lock_changes({}, {'demo': entry()}), ['demo'])
        self.assertEqual(matching.lock_changes({'demo': entry()}, {'demo': entry()}), [])

    def test_changed_deleted_renamed_and_moved_repositories(self):
        old = {'old-name': entry(), 'deleted': entry(), 'moved': entry()}
        new = {'new-name': entry(), 'moved': entry(repo='other/repo', commit=B)}
        self.assertEqual(matching.lock_changes(old, new), ['deleted', 'moved', 'new-name', 'old-name'])
        self.assertEqual(matching.lock_changes({'demo': entry()}, {'demo': entry(commit=B)}), ['demo'])

    def test_unambiguous_name_rename_pairs_real_old_and_new(self):
        old = {'old': entry()}
        new = {'new': entry(commit=B)}
        self.assertEqual(matching.lock_pairs(old, new), [('old', 'new')])
        self.assertEqual(matching.lock_pairs(old, {'one': entry(), 'two': entry()}),
                         [('old', None), (None, 'one'), (None, 'two')])
        self.assertEqual(matching.lock_pairs({'alpha': entry(), 'beta': entry()},
                                            {'alpha': entry(), 'gamma': entry()}),
                         [('beta', None), (None, 'gamma')])

    def test_reject_untrusted_repository_revision_paths_and_duplicate_keys(self):
        for fields in ({'source': 'https://evil.test/repo'}, {'source': '-x/repo'},
                       {'commit': 'main'}, {'skillPath': '../SKILL.md'},
                       {'skillPath': str(Path.cwd().anchor) + 'synthetic/SKILL.md'}, {'skillPath': 'skills//SKILL.md'},
                       {'sourceType': 'local'}, {'source': None}, {'commit': 42},
                       {'source': 'owner/repo.git'}, {'skillPath': 'a b/SKILL.md'}, {'unknown': 'ignored'}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                data.load_lock(json.dumps({'version': 2, 'skills': {'demo': entry() | fields}}).encode())
        with self.assertRaises(ValueError):
            data.load_lock(b'{"version":2,"skills":{},"skills":{}}')
        for raw in (b'null', b'[]', b'{"version":2,"skills":{}}',
                    json.dumps({'version': 2, 'skills': {'a' * 65: entry()}}).encode()):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                data.load_lock(raw)


class EvidenceTests(unittest.TestCase):
    def test_whole_directory_and_external_sensitive_files_and_mode_changes(self):
        tree = {'skills/demo/SKILL.md': blob(), 'skills/demo/scripts/new.sh': blob(mode='100755'),
                'LICENSE': blob(), 'AGENTS.md': blob(), '.claude/hooks/config.json': blob(),
                'tools/build.py': blob(), 'other/skills/other/SKILL.md': blob(),
                'other/skills/other/scripts/run.sh': blob(mode='100755'), 'unrelated.txt': blob()}
        selected = policy.scope(tree, entry())
        self.assertEqual(set(selected), {'skills/demo/SKILL.md', 'skills/demo/scripts/new.sh',
                                         'LICENSE', 'AGENTS.md', '.claude/hooks/config.json'})
        old = {p: r for p, r in selected.items() if p != 'skills/demo/scripts/new.sh'}
        old['skills/demo/scripts/removed.sh'] = blob()
        new = selected | {'skills/demo/SKILL.md': blob(mode='100755')}
        rows = diff.file_changes(old, new, entry(), entry(commit=B))
        modes = next(row for row in rows if row['path'] == 'skills/demo/SKILL.md')
        self.assertEqual(modes['old']['mode'], '100644')
        self.assertEqual(modes['new']['mode'], '100755')
        self.assertIn('/blob/' + B + '/', modes['new']['url'])
        self.assertTrue(any(row['status'] == 'deleted' for row in rows))
        self.assertTrue(any(row['status'] == 'added' and row['new']['mode'] == '100755' for row in rows))

    def test_large_monorepo_scope_excludes_unrelated_scripts_but_keeps_root_policy(self):
        tree = {f'packages/package-{i}/scripts/tool.py': blob(mode='100755') for i in range(8290)}
        tree.update({'skills/demo/SKILL.md': blob(), 'skills/demo/hooks/check.sh': blob(mode='100755'),
                     'LICENSE': blob(), 'licenses/third-party.txt': blob(), '.github/hooks/check.py': blob(),
                     '.github/instructions/review.instructions.md': blob(), '.claude/settings.json': blob()})
        selected = policy.scope(tree, entry())
        self.assertEqual(len(selected), 7)
        rows = diff.file_changes({}, selected, None, entry())
        self.assertTrue(any(row['path'] == 'LICENSE' for row in rows))
        self.assertTrue(any(row['new']['mode'] == '100755' for row in rows))
        for name in ('.CLAUDE/settings.local.json', '.CODEX/Config.toml', 'COPYING.txt',
                     'instructions.md', 'licences/notice', 'hooks/check', '.githooks/check'):
            with self.subTest(name=name):
                self.assertTrue(policy.sensitive(name))

    def test_missing_skill_and_truncated_tree_fail(self):
        with self.assertRaises(ValueError):
            policy.scope({'LICENSE': blob()}, entry())
        with self.assertRaises(ValueError):
            github.parse_tree({'truncated': True, 'tree': []})
        with self.assertRaises(ValueError):
            github.parse_tree({'tree': [{'path': '../escape', **blob()}]})

    def test_snapshot_cache_is_per_repo_commit_not_per_skill(self):
        calls = []
        def get(endpoint):
            calls.append(endpoint)
            if '/git/trees/' in endpoint:
                return {'truncated': False, 'tree': [{'path': 'SKILL.md', **blob()}]}
            return {'private': False, 'visibility': 'public'}
        client = github.GitHub(get)
        client.tree(entry())
        client.tree(entry(path='skills/other/SKILL.md'))
        self.assertEqual(len(calls), 2)

    def test_blob_download_requires_exact_identity_and_no_truncation(self):
        content = b'plain skill data'
        oid = '13dad79b0ff2409703349c4b33676e78dc574653'
        payload = {'encoding': 'base64', 'size': len(content),
                   'content': base64.b64encode(content).decode()}
        client = github.GitHub(lambda _: payload)
        self.assertEqual(client.blob('owner/repo', blob(oid)), content)
        with self.assertRaises(ValueError):
            client.blob('owner/repo', blob(B))
        payload['size'] += 1
        with self.assertRaises(ValueError):
            github.GitHub(lambda _: payload).blob('owner/repo', blob(oid))
        payload.update(size=len(content), content=base64.b64encode(b'x' * len(content)).decode())
        with self.assertRaisesRegex(ValueError, 'identity mismatch'):
            github.GitHub(lambda _: payload).blob('owner/repo', blob(oid))

    def test_private_repository_is_not_fetched(self):
        client = github.GitHub(lambda _: {'private': True, 'visibility': 'private'})
        with self.assertRaises(ValueError):
            client.tree(entry())

    def test_materialize_never_follows_links_or_restores_executable_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            local.materialize(root / 'demo', {'SKILL.md': blob(mode='100755')}, lambda _: b'abc')
            self.assertEqual((root / 'demo/SKILL.md').stat().st_mode & 0o111, 0)
            with self.assertRaises(ValueError):
                local.materialize(root / 'bad', {'SKILL.md': blob(mode='120000')}, lambda _: b'abc')
            (root / 'linked').symlink_to(root / 'demo', target_is_directory=True)
            with self.assertRaises(ValueError):
                local.materialize(root / 'linked', {'SKILL.md': blob()}, lambda _: b'abc')

    def test_local_change_detection_includes_bundled_and_empty_case(self):
        old = {'skills/demo/SKILL.md': blob(), 'skills/demo/scripts/run.sh': blob()}
        new = old | {'skills/demo/scripts/run.sh': blob(B)}
        self.assertEqual(tracked.local_changes(old, new, False), ['skills/demo'])
        self.assertEqual(tracked.local_changes(old, old, False), [])
        self.assertEqual(tracked.local_changes(old, old, True), ['skills/demo'])


class ToolReportTests(unittest.TestCase):
    def test_quality_findings_are_advisory_but_missing_incomplete_and_crashes_fail(self):
        good = {'overall_status': 'failed', 'overall_passed': False,
                'results': [{'validator': 'QUALITY', 'passed': False,
                             'status': 'failed', 'quality': {'overall_score': 45}}]}
        self.assertEqual(metrics.validate_report('quality', 1, good), 'advisory')
        for code, report in ((1, {}), (2, good), (1, good | {'overall_status': 'incomplete'}),
                             (1, good | {'overall_status': 'passed'}), (1, []),
                             (1, good | {'results': []}), (1, good | {'results': [None]}),
                             (1, good | {'results': [good['results'][0] | {'passed': True}]}),
                             (1, good | {'results': [good['results'][0] | {'quality': None}]})):
            with self.subTest(code=code, report=report), self.assertRaises(ValueError):
                metrics.validate_report('quality', code, report)

    def test_quality_rejects_out_of_range_numbers_without_converting_large_integers(self):
        for score in (10**400, -1, float('inf'), float('-inf'), float('nan')):
            with self.subTest(score=score), self.assertRaises(ValueError):
                metrics.quality_score({'quality': {'overall_score': score}})

    def test_harness_findings_are_advisory_not_missing_report(self):
        report = {'harness_compatibility': {'demo': [{'harness': 'codex', 'status': 'not_loaded'}]}}
        self.assertEqual(metrics.validate_report('harness', 0, report), 'advisory')
        for value in ([], {}, {'harness_compatibility': {}}, {'harness_compatibility': {'demo': [None]}},
                      {'harness_compatibility': {'demo': [{'harness': 'codex', 'status': 'pending'}]}}):
            with self.assertRaises(ValueError):
                metrics.validate_report('harness', 0, value)

    def test_evaluator_requires_bounded_reports_and_a_consistent_exit_in_isolation(self):
        valid = json.dumps({'overall_status': 'passed', 'overall_passed': True, 'results': [
            {'validator': 'QUALITY', 'passed': True, 'status': 'passed', 'quality': {'overall_score': 98}}]}).encode()
        for content, code in ((None, 0), (b'x' * 1025, 0), (valid, 2)):
            with self.subTest(size=len(content or b''), code=code):
                self.assert_evaluator_failure(content, code)

    def assert_evaluator_failure(self, content, code):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            python = work / 'venv/bin/python'

            def invoke(argv, options):
                self.assertEqual(argv[:3], [str(python), '-I', '-c'])
                self.assertEqual(options.cwd, work)
                self.assertEqual(options.env['HOME'], str(work / 'home'))
                self.assertNotIn('GH_TOKEN', options.env)
                self.assertNotIn('PYTHONPATH', options.env)
                if content is not None:
                    (work / 'reports/skillevaluator-quality.json').write_bytes(content)
                return Result(code, b'', b'')

            with patch.object(evaluator, 'run', side_effect=invoke), patch.object(evaluator, 'REPORT_LIMIT', 1024):
                with self.assertRaises(ValueError):
                    evaluator.evaluate(python, work / 'skill', work)

    def test_tracked_source_links_only_point_to_an_existing_entrypoint(self):
        report = {'repository': 'owner/repo', 'head_repository': 'fork/repo', 'base': A, 'head': B}
        path = 'skills/demo/SKILL.md'
        for status, old, new in [('added', False, True), ('deleted', True, False), ('changed', True, True)]:
            with self.subTest(status=status):
                row = presentation.tracked_row({'path': 'skills/demo', 'files': [{'path': path, 'status': status}]}, report)
                self.assertEqual(f'owner/repo/blob/{A}/{path}' in row, old)
                self.assertEqual(f'fork/repo/blob/{B}/{path}' in row, new)

    def test_summary_escapes_labels_and_rejects_arbitrary_link_targets(self):
        value = {'tracked_skills': [{'path': '<script>x</script>\n::error::bad', 'files': []}]}
        summary = presentation.summary(value)
        self.assertNotIn('<script>', summary)
        self.assertIn('&lt;script&gt;', summary)
        self.assertNotIn('\n::error::', summary)
        with self.assertRaises(ValueError):
            presentation.source_link(entry(repo='https://evil.test/attack'), 'source')

    def test_large_realistic_collection_has_small_summary_and_complete_bounded_logs(self):
        findings = [{'message': '<candidate instruction>\\n::error::data ' * 8, 'severity': 'medium',
                     'file_path': 'SKILL.md', 'check_name': f'check-{i}'} for i in range(80)]
        quality = {'overall_status': 'passed', 'quality_summary': [{'overall_score': 98.8}],
                   'results': [{'quality': {'overall_score': 98.8}, 'findings': findings}]}
        harness = {'harness_compatibility': {'demo': [
            {'harness': f'harness-{i}', 'status': 'degraded', 'findings': findings[:5]} for i in range(12)]}}
        report = {'lock_changes': [{'name': f'skill-{i}', 'old_lock': entry(),
                                    'new_lock': entry(commit=B), 'files': [], 'changes': ['changed']}
                                   for i in range(80)],
                  'evaluations': [{'skill': f'project/skill-{i}', 'quality': {'report': quality},
                                   'harness': {'report': harness}} for i in range(80)]}
        self.assertGreater(len(json.dumps(report)), 2 * 1024 * 1024)
        rendered = presentation.summary(report)
        self.assertLess(len(rendered.encode()), 100 * 1024)
        self.assertNotIn('candidate instruction', rendered)
        self.assertIn('98.8', rendered)
        self.assertIn(f'https://github.com/owner/repo/compare/{A}...{B}', rendered)
        output = io.StringIO()
        evidence.emit_evidence(report, output)
        records = [json.loads(line.removeprefix('skill-review-evidence ')) for line in output.getvalue().splitlines()]
        quality_findings = [r for r in records if len(r['path']) >= 2 and r['path'][-2] == 'findings'
                            and 'value' in r and r['value'].get('check_name') == 'check-79']
        self.assertEqual(len(quality_findings), 80)
        self.assertTrue(all(len(line.encode()) <= evidence.LOG_LINE_LIMIT for line in output.getvalue().splitlines()))
        self.assertNotIn('\n::error::', output.getvalue())

    def test_runner_markers_in_keys_and_values_round_trip_as_data(self):
        key = 'upstream ##[label]'
        value = 'note ##[label] data\n' + r'literal \u0023'
        output = io.StringIO()
        evidence.emit_evidence({key: value}, output)
        lines = output.getvalue().splitlines()
        self.assertNotIn('##[', output.getvalue())
        records = [json.loads(line.removeprefix('skill-review-evidence ')) for line in lines]
        self.assertIn({'path': [key], 'value': value}, records)

    def test_oversized_finding_text_is_losslessly_split_not_truncated(self):
        text = '😀<untrusted>\\n::error::data' * 2000
        output = io.StringIO()
        evidence.emit_evidence({'findings': [{'message': text}]}, output)
        records = [json.loads(line.removeprefix('skill-review-evidence ')) for line in output.getvalue().splitlines()]
        pieces = [r for r in records if r.get('string_offset') is not None]
        self.assertEqual(''.join(r['value'] for r in pieces), text)
        self.assertTrue(all(len(line.encode()) <= evidence.LOG_LINE_LIMIT for line in output.getvalue().splitlines()))

    def test_full_log_budget_failure_is_not_partial_clean_evidence(self):
        from unittest.mock import patch
        output = io.StringIO()
        with patch.object(evidence, 'LOG_LIMIT', 100), self.assertRaises(ValueError):
            evidence.emit_evidence({'findings': [{'message': 'complete data' * 200}]}, output)
        self.assertEqual(output.getvalue(), '')


if __name__ == '__main__':
    unittest.main()
