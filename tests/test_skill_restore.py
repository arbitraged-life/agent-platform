"""Offline failure cases for the frozen/native gate; no CLI or provider is launched."""
import copy
import hashlib
import io
import json
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest


restore = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'scripts/skill_restore.py'))


def lock():
    return {'version': 2, 'skills': {'research': {
        'source': 'example/skills', 'sourceType': 'github', 'ref': 'main',
        'commit': 'a' * 40, 'skillPath': 'skills/research/SKILL.md', 'computedHash': 'b' * 64}}}


def native_list(project, names=('research',)):
    return {'data': [{'cwd': str(project), 'errors': [], 'skills': [
        {'name': name, 'path': str(project / '.agents/skills' / name / 'SKILL.md'),
         'enabled': True, 'scope': 'repo', 'pluginId': None} for name in names]}]}


class LockSafetyTests(unittest.TestCase):
    def test_entire_safe_v2_lock_is_preserved(self):
        original = lock()
        original['skills']['other'] = {**original['skills']['research'],
                                        'ref': 'v1.2.3', 'skillPath': 'skills/other/SKILL.md'}
        self.assertEqual(restore['validate_lock'](original), original['skills'])
        del original['skills']['other']['ref']  # Native default-branch tracking.
        self.assertEqual(restore['validate_lock'](original), original['skills'])

    def test_rejects_sources_that_could_select_a_different_transport_or_host(self):
        for source in ('https://example.org/repo', 'git@github.com:a/b', '../repo',
                       'owner/repo/extra', 'owner/repo.git', 'owner/repo%2fother', '-flag/repo'):
            with self.subTest(source=source):
                document = lock()
                document['skills']['research']['source'] = source
                with self.assertRaises(ValueError):
                    restore['validate_lock'](document)

    def test_rejects_unsafe_fields_before_any_install(self):
        for field, value in (
            ('sourceType', 'git'), ('ref', '--upload-pack=evil'), ('ref', 'x..y'),
            ('ref', 'main\nother'), ('ref', 'x/.hidden'), ('ref', 'x.lock'),
            ('ref', 'c' * 40),
            ('commit', 'main'), ('commit', 'A' * 40), ('computedHash', 'b' * 40),
            ('skillPath', '../SKILL.md'), ('skillPath', '/tmp/SKILL.md'),
            ('skillPath', 'a\\SKILL.md'), ('skillPath', 'a//SKILL.md'),
            ('skillPath', 'a/.codex/SKILL.md'), ('skillPath', 'a/README.md'),
            ('sourceUrl', 'https://example.org/'), ('pluginName', 'untrusted'),
        ):
            with self.subTest(field=field, value=value):
                document = lock()
                document['skills']['research'][field] = value
                with self.assertRaises(ValueError):
                    restore['validate_lock'](document)
        for name in ('../research', 'Research', 'x\n::error::oops', '__proto__'):
            with self.subTest(name=name):
                document = lock()
                document['skills'][name] = document['skills'].pop('research')
                with self.assertRaises(ValueError):
                    restore['validate_lock'](document)

    def test_missing_unknown_and_empty_lock_data_fail_closed(self):
        for document in (None, [], {}, {'version': True, 'skills': {}},
                         {'version': 2, 'skills': {}}, {**lock(), 'config': {}},
                         {'version': 1, 'skills': lock()['skills']}):
            with self.subTest(document=document), self.assertRaises(ValueError):
                restore['validate_lock'](document)
        for field in lock()['skills']['research'].keys() - {'ref'}:
            document = lock()
            del document['skills']['research'][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                restore['validate_lock'](document)

    def test_duplicate_json_keys_cannot_hide_lock_values(self):
        with self.assertRaises(ValueError):
            restore['parse_lock'](b'{"version":2,"version":2,"skills":{}}')


class InstalledEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.skill = self.project / '.agents/skills/research'
        self.skill.mkdir(parents=True)
        (self.skill / 'SKILL.md').write_text('---\nname: research\ndescription: Safe example\n---\nRead only.\n')
        self.document = lock()
        self.document['skills']['research']['computedHash'] = restore['folder_hash'](self.skill)

    def test_real_installed_folder_matches_and_all_entries_are_required(self):
        found = restore['installed_skills'](self.project, self.document['skills'])
        self.assertEqual(found, {'research': self.skill / 'SKILL.md'})
        entries = {**self.document['skills'], 'missing': self.document['skills']['research']}
        with self.assertRaises(ValueError):
            restore['installed_skills'](self.project, entries)

    def test_modified_support_file_or_missing_entrypoint_fails(self):
        (self.skill / 'support.txt').write_text('changed')
        with self.assertRaises(ValueError):
            restore['installed_skills'](self.project, self.document['skills'])
        (self.skill / 'SKILL.md').unlink()
        with self.assertRaises(ValueError):
            restore['installed_skills'](self.project, self.document['skills'])

    def test_project_symlink_cannot_be_used_as_installed_evidence(self):
        (self.skill / 'SKILL.md').rename(self.project / 'outside.md')
        (self.skill / 'SKILL.md').symlink_to(self.project / 'outside.md')
        with self.assertRaises(ValueError):
            restore['installed_skills'](self.project, self.document['skills'])

    def test_hash_matches_vercel_190_path_length_and_line_ending_encoding(self):
        # Vercel hashes sorted UTF-8 paths, NUL, decimal byte count, NUL, content.
        content = (self.skill / 'SKILL.md').read_bytes()
        expected = hashlib.sha256(b'SKILL.md\0' + str(len(content)).encode() + b'\0' + content).hexdigest()
        self.assertEqual(restore['folder_hash'](self.skill), expected)
        (self.skill / 'SKILL.md').write_bytes(content.replace(b'\n', b'\r\n'))
        self.assertEqual(restore['folder_hash'](self.skill), expected)

    def test_discovery_requires_enabled_exact_project_entrypoint_for_every_lock(self):
        found = restore['installed_skills'](self.project, self.document['skills'])
        response = native_list(self.project)
        self.assertEqual(restore['validate_discovery'](response, self.project, found), 1)
        for field, value in (('enabled', False), ('enabled', None), ('scope', 'user'),
                             ('path', str(self.project / 'other/SKILL.md')), ('pluginId', 'plugin')):
            malformed = copy.deepcopy(response)
            malformed['data'][0]['skills'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                restore['validate_discovery'](malformed, self.project, found)
        for field in ('name', 'path', 'enabled', 'scope', 'pluginId'):
            malformed = copy.deepcopy(response)
            del malformed['data'][0]['skills'][0][field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                restore['validate_discovery'](malformed, self.project, found)
        for malformed in ({}, {'data': []}, {'data': [{}]}, native_list(self.project, ())):
            with self.subTest(response=malformed), self.assertRaises(ValueError):
                restore['validate_discovery'](malformed, self.project, found)
        response['data'][0]['errors'] = [{'message': 'invalid frontmatter'}]
        with self.assertRaises(ValueError):
            restore['validate_discovery'](response, self.project, found)

    def test_duplicate_or_wrong_cwd_native_discovery_cannot_count_as_complete(self):
        found = {'research': self.skill / 'SKILL.md'}
        response = native_list(self.project)
        response['data'][0]['skills'] *= 2
        with self.assertRaises(ValueError):
            restore['validate_discovery'](response, self.project, found)
        response = native_list(self.project)
        response['data'][0]['cwd'] = str(self.project / 'other')
        with self.assertRaises(ValueError):
            restore['validate_discovery'](response, self.project, found)

    def test_only_full_markdown_in_native_user_response_item_is_load_evidence(self):
        wanted = (self.skill / 'SKILL.md').read_text()
        record = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                  'content': [{'type': 'input_text', 'text': '<skill>\n' + wanted + '\n</skill>'}]}}
        self.assertTrue(restore['loaded_record'](record, wanted))
        for malformed in ({}, None, {'type': 'response_item', 'payload': None},
                          {'type': 'response_item', 'payload': {'content': 'not a list'}}):
            self.assertFalse(restore['loaded_record'](malformed, wanted))
        for field, value in (('role', 'assistant'), ('type', 'tool_call'),
                             ('content', [{'type': 'input_text', 'text': 'Read only.'}]),
                             ('content', [{'type': 'text', 'text': wanted}])):
            malformed = copy.deepcopy(record)
            malformed['payload'][field] = value
            with self.subTest(field=field):
                self.assertFalse(restore['loaded_record'](malformed, wanted))
        record['type'] = 'event_msg'
        self.assertFalse(restore['loaded_record'](record, wanted))

    def test_missing_or_malformed_native_session_is_not_success(self):
        sessions = self.project / 'sessions'
        sessions.mkdir()
        wanted = (self.skill / 'SKILL.md').read_text()
        self.assertFalse(restore['session_loaded'](sessions, 'thread-123', wanted))
        receipt = sessions / 'rollout-thread-123.jsonl'
        receipt.write_text('not json\n' + json.dumps({'type': 'event_msg', 'payload': {'text': wanted}}))
        self.assertFalse(restore['session_loaded'](sessions, 'thread-123', wanted))
        receipt.write_text(json.dumps({'type': 'response_item', 'payload': {
            'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': wanted}]}}) + '\n')
        self.assertTrue(restore['session_loaded'](sessions, 'thread-123', wanted))
        self.assertFalse(restore['session_loaded'](sessions, 'different-thread', wanted))


class NativePackageTests(unittest.TestCase):
    def test_wrong_integrity_or_wrong_binary_member_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'native.tgz'
            with tarfile.open(archive, 'w:gz') as bundle:
                member = tarfile.TarInfo('package/../../codex')
                member.size = 3
                bundle.addfile(member, io.BytesIO(b'bad'))
            with self.assertRaises(ValueError):
                restore['extract_native'](archive, 'bad-integrity', 'package/vendor/x/bin/codex', Path(directory) / 'codex')
            import base64
            integrity = base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
            with self.assertRaises(ValueError):
                restore['extract_native'](archive, integrity, 'package/vendor/x/bin/codex', Path(directory) / 'codex')

    def test_verified_exact_regular_binary_member_is_extracted(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'native.tgz'
            member_name = 'package/vendor/x/bin/codex'
            with tarfile.open(archive, 'w:gz') as bundle:
                member = tarfile.TarInfo(member_name)
                member.size = 6
                bundle.addfile(member, io.BytesIO(b'native'))
            import base64
            integrity = base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
            target = Path(directory) / 'codex'
            restore['extract_native'](archive, integrity, member_name, target)
            self.assertEqual(target.read_bytes(), b'native')
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)


if __name__ == '__main__':
    unittest.main()
