"""Offline failure cases for the frozen/native gate; no CLI or provider is launched."""
import asyncio
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from ci_checks import restore_discovery as discovery
from ci_checks import restore_hash as hashes
from ci_checks import restore_lock as locks
from ci_checks import restore_environment as environment
from ci_checks import restore_native as native
from ci_checks import restore_sandbox as sandbox
from ci_checks import restore_package as packages
from ci_checks import restore_session as session_evidence
from ci_checks.restore_rpc import NativeRPC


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
        before = copy.deepcopy(original)
        self.assertEqual(locks.validate_lock(original), before['skills'])
        self.assertEqual(original, before)
        del original['skills']['other']['ref']  # Native default-branch tracking.
        before = copy.deepcopy(original)
        self.assertEqual(locks.validate_lock(original), before['skills'])
        self.assertEqual(original, before)
        original['skills']['research']['ref'] = 'A' * 40
        self.assertEqual(locks.validate_lock(original)['research']['commit'], 'a' * 40)

    def test_rejects_sources_that_could_select_a_different_transport_or_host(self):
        for source in ('https://example.org/repo', 'git@github.com:a/b', '../repo',
                       'owner/repo/extra', 'owner/repo.git', 'owner/repo%2fother', '-flag/repo'):
            with self.subTest(source=source):
                document = lock()
                document['skills']['research']['source'] = source
                with self.assertRaises(ValueError):
                    locks.validate_lock(document)

    def test_rejects_unsafe_fields_before_any_install(self):
        for field, value in (
            ('sourceType', 'git'), ('ref', '--upload-pack=evil'), ('ref', 'x..y'),
            ('ref', 'main\nother'), ('ref', 'x/.hidden'), ('ref', 'x.lock'),
            ('ref', 'c' * 40), ('ref', 'C' * 40),
            ('commit', 'main'), ('commit', 'A' * 40), ('computedHash', 'b' * 40),
            ('skillPath', '../SKILL.md'),
            ('skillPath', str(Path(Path.cwd().anchor) / 'unsafe' / 'SKILL.md')),
            ('skillPath', 'a\\SKILL.md'), ('skillPath', 'a//SKILL.md'),
            ('skillPath', 'a/.codex/SKILL.md'), ('skillPath', 'a/README.md'),
            ('sourceUrl', 'https://example.org/'), ('pluginName', 'untrusted'),
        ):
            with self.subTest(field=field, value=value):
                document = lock()
                document['skills']['research'][field] = value
                with self.assertRaises(ValueError):
                    locks.validate_lock(document)
        for name in ('../research', 'Research', 'x\n::error::oops', '__proto__'):
            with self.subTest(name=name):
                document = lock()
                document['skills'][name] = document['skills'].pop('research')
                with self.assertRaises(ValueError):
                    locks.validate_lock(document)

    def test_missing_unknown_and_empty_lock_data_fail_closed(self):
        for document in (None, [], {}, {'version': True, 'skills': {}},
                         {'version': 2, 'skills': {}}, {**lock(), 'config': {}},
                         {'version': 1, 'skills': lock()['skills']}):
            with self.subTest(document=document), self.assertRaises(ValueError):
                locks.validate_lock(document)
        for field in lock()['skills']['research'].keys() - {'ref'}:
            document = lock()
            del document['skills']['research'][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                locks.validate_lock(document)

    def test_duplicate_json_keys_cannot_hide_lock_values(self):
        with self.assertRaises(ValueError):
            locks.parse_lock(b'{"version":2,"version":2,"skills":{}}')

    def test_decoder_recursion_failure_has_a_controlled_lock_diagnostic(self):
        with patch.object(locks.json, 'loads', side_effect=RecursionError):
            with self.assertRaisesRegex(ValueError, 'Malformed lock JSON'):
                locks.parse_lock(b'{}')


class InstalledEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name)
        self.skill = self.project / '.agents/skills/research'
        self.skill.mkdir(parents=True)
        (self.skill / 'SKILL.md').write_text('---\nname: research\ndescription: Safe example\n---\nRead only.\n')
        self.document = lock()
        self.document['skills']['research']['computedHash'] = hashes.folder_hash(self.skill)

    def test_real_installed_folder_matches_and_all_entries_are_required(self):
        found = hashes.installed_skills(self.project, self.document['skills'])
        self.assertEqual(found, {'research': self.skill / 'SKILL.md'})
        entries = {**self.document['skills'], 'missing': self.document['skills']['research']}
        with self.assertRaises(ValueError):
            hashes.installed_skills(self.project, entries)

    def test_modified_support_file_or_missing_entrypoint_fails(self):
        (self.skill / 'support.txt').write_text('changed')
        with self.assertRaises(ValueError):
            hashes.installed_skills(self.project, self.document['skills'])
        (self.skill / 'SKILL.md').unlink()
        with self.assertRaises(ValueError):
            hashes.installed_skills(self.project, self.document['skills'])

    def test_project_symlink_cannot_be_used_as_installed_evidence(self):
        (self.skill / 'SKILL.md').rename(self.project / 'outside.md')
        (self.skill / 'SKILL.md').symlink_to(self.project / 'outside.md')
        with self.assertRaises(ValueError):
            hashes.installed_skills(self.project, self.document['skills'])

    def test_hash_matches_vercel_190_path_length_and_line_ending_encoding(self):
        # Vercel hashes sorted UTF-8 paths, NUL, decimal byte count, NUL, content.
        content = (self.skill / 'SKILL.md').read_bytes()
        expected = hashlib.sha256(b'SKILL.md\0' + str(len(content)).encode() + b'\0' + content).hexdigest()
        self.assertEqual(hashes.folder_hash(self.skill), expected)
        (self.skill / 'SKILL.md').write_bytes(content.replace(b'\n', b'\r\n'))
        self.assertEqual(hashes.folder_hash(self.skill), expected)

    def test_hash_sorts_all_utf8_paths_before_encoding_and_preserves_binary_crlf(self):
        (self.skill / 'SKILL.md').unlink()
        (self.skill / 'a').mkdir()
        (self.skill / 'a' / 'a').write_bytes(b'last\r\n')
        (self.skill / 'z').write_bytes(b'\0binary\r\n')
        (self.skill / '雪').write_bytes(b'utf8')
        (self.skill / 'metadata.json').write_text('excluded')
        (self.skill / '__pycache__').mkdir()
        (self.skill / '__pycache__' / 'ignored').write_text('excluded')
        expected = hashlib.sha256(b'a/a\0' + b'5\0last\n' + b'z\0' + b'9\0\0binary\r\n'
                                  + '雪'.encode() + b'\0' + b'4\0utf8').hexdigest()
        self.assertEqual(hashes.folder_hash(self.skill), expected)

    def test_hash_rejects_support_file_and_directory_symlinks(self):
        outside = self.project / 'outside'
        outside.mkdir()
        for name, target in (('support', outside), ('support.txt', self.skill / 'SKILL.md'),
                             *((name, outside) for name in hashes.IGNORED_DIRECTORIES)):
            link = self.skill / name
            link.symlink_to(target)
            with self.subTest(name=name), self.assertRaises(ValueError):
                hashes.folder_hash(self.skill)
            link.unlink()

    def test_hash_rejects_an_unreadable_nested_directory_instead_of_omitting_it(self):
        nested = self.skill / 'references'
        nested.mkdir()
        (nested / 'guide.md').write_text('must be included')
        scandir = os.scandir

        def read_directory(path):
            if Path(path) == nested:
                raise PermissionError('denied')
            return scandir(path)

        with patch.object(os, 'scandir', side_effect=read_directory):
            with self.assertRaisesRegex(ValueError, 'evidence directory is unreadable'):
                hashes.folder_hash(self.skill)

    def test_discovery_requires_enabled_exact_project_entrypoint_for_every_lock(self):
        found = hashes.installed_skills(self.project, self.document['skills'])
        response = native_list(self.project)
        self.assertEqual(discovery.validate_discovery(response, self.project, found), 1)
        for field, value in (('enabled', False), ('enabled', None), ('scope', 'user'),
                             ('path', str(self.project / 'other/SKILL.md')), ('pluginId', 'plugin')):
            malformed = copy.deepcopy(response)
            malformed['data'][0]['skills'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                discovery.validate_discovery(malformed, self.project, found)
        for field in ('name', 'path', 'enabled', 'scope', 'pluginId'):
            malformed = copy.deepcopy(response)
            del malformed['data'][0]['skills'][0][field]
            with self.subTest(missing=field), self.assertRaises(ValueError):
                discovery.validate_discovery(malformed, self.project, found)
        for malformed in ({}, {'data': []}, {'data': [{}]}, native_list(self.project, ())):
            with self.subTest(response=malformed), self.assertRaises(ValueError):
                discovery.validate_discovery(malformed, self.project, found)
        response['data'][0]['errors'] = [{'message': 'invalid frontmatter'}]
        with self.assertRaises(ValueError):
            discovery.validate_discovery(response, self.project, found)

    def test_explicit_load_keeps_evaluator_and_an_independent_source(self):
        nvidia = {'source': 'NVIDIA/SkillEvaluator'}
        entries = {'alpha': nvidia, 'beta': {'source': 'example/other'},
                   'research': {'source': 'example/research'}, 'skillevaluator': nvidia}
        self.assertEqual(native.representative_skills(entries, entries), ['skillevaluator', 'beta'])
        same_source = {'alpha': nvidia, 'skillevaluator': nvidia}
        self.assertEqual(native.representative_skills(same_source, same_source), ['skillevaluator'])
        self.assertEqual(native.representative_skills({'alpha': nvidia}, entries), ['alpha'])

    def test_duplicate_or_wrong_cwd_native_discovery_cannot_count_as_complete(self):
        found = {'research': self.skill / 'SKILL.md'}
        response = native_list(self.project)
        response['data'][0]['skills'] *= 2
        with self.assertRaises(ValueError):
            discovery.validate_discovery(response, self.project, found)
        response = native_list(self.project)
        response['data'][0]['cwd'] = str(self.project / 'other')
        with self.assertRaises(ValueError):
            discovery.validate_discovery(response, self.project, found)

    def test_only_full_markdown_in_native_user_response_item_is_load_evidence(self):
        wanted = (self.skill / 'SKILL.md').read_text()
        record = {'type': 'response_item', 'payload': {'type': 'message', 'role': 'user',
                  'content': [{'type': 'input_text', 'text': '<skill>\n' + wanted + '\n</skill>'}]}}
        self.assertTrue(session_evidence.loaded_record(record, wanted))
        for malformed in ({}, None, {'type': 'response_item', 'payload': None},
                          {'type': 'response_item', 'payload': {'content': 'not a list'}}):
            self.assertFalse(session_evidence.loaded_record(malformed, wanted))
        for field, value in (('role', 'assistant'), ('type', 'tool_call'),
                             ('content', [{'type': 'input_text', 'text': 'Read only.'}]),
                             ('content', [{'type': 'text', 'text': wanted}])):
            malformed = copy.deepcopy(record)
            malformed['payload'][field] = value
            with self.subTest(field=field):
                self.assertFalse(session_evidence.loaded_record(malformed, wanted))
        record['type'] = 'event_msg'
        self.assertFalse(session_evidence.loaded_record(record, wanted))

    def test_missing_or_malformed_native_session_is_not_success(self):
        sessions = self.project / 'sessions'
        sessions.mkdir()
        wanted = (self.skill / 'SKILL.md').read_text()
        self.assertFalse(session_evidence.session_loaded(sessions, 'thread-123', wanted))
        receipt = sessions / 'rollout-thread-123.jsonl'
        receipt.write_text('not json\n' + json.dumps({'type': 'event_msg', 'payload': {'text': wanted}}))
        self.assertFalse(session_evidence.session_loaded(sessions, 'thread-123', wanted))
        receipt.write_text(json.dumps({'type': 'response_item', 'payload': {
            'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': wanted}]}}) + '\n')
        self.assertTrue(session_evidence.session_loaded(sessions, 'thread-123', wanted))
        self.assertFalse(session_evidence.session_loaded(sessions, 'different-thread', wanted))


class NativePackageTests(unittest.TestCase):
    def test_wrong_integrity_or_wrong_binary_member_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'native.tgz'
            with tarfile.open(archive, 'w:gz') as bundle:
                member = tarfile.TarInfo('package/../../codex')
                member.size = 3
                bundle.addfile(member, io.BytesIO(b'bad'))
            with self.assertRaises(ValueError):
                packages.extract_native(archive, 'bad-integrity', 'package/vendor/x/bin/codex', Path(directory) / 'codex')
            import base64
            integrity = base64.b64encode(hashlib.sha512(archive.read_bytes()).digest()).decode()
            with self.assertRaises(ValueError):
                packages.extract_native(archive, integrity, 'package/vendor/x/bin/codex', Path(directory) / 'codex')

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
            packages.extract_native(archive, integrity, member_name, target)
            self.assertEqual(target.read_bytes(), b'native')
            self.assertEqual(target.stat().st_mode & 0o777, 0o700)


class IsolationSafetyTests(unittest.TestCase):
    def test_environment_excludes_host_credentials_and_denies_remote_rewrites(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {'OPENAI_API_KEY': 'host-secret', 'NODE_OPTIONS': '--import=host'}):
                env = environment.isolated_env(Path(directory))
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('NODE_OPTIONS', env)
        self.assertEqual(env['GIT_CONFIG_NOSYSTEM'], '1')
        config = {env[f'GIT_CONFIG_KEY_{index}']: env[f'GIT_CONFIG_VALUE_{index}']
                  for index in range(int(env['GIT_CONFIG_COUNT']))}
        self.assertEqual(config['core.hooksPath'], os.devnull)
        self.assertEqual(config['submodule.active'], ':(exclude)**')
        self.assertEqual(config['protocol.allow'], 'never')
        self.assertEqual(config['http.followRedirects'], 'false')
        self.assertEqual(config['url.https://github.com/.insteadOf'], 'https://github.com/')

    def test_native_server_effective_settings_are_offline_even_with_a_quoted_project_path(self):
        import tomllib
        project = Path.cwd() / 'project "with spaces"'
        argv = sandbox.app_server_arguments(['sandbox', 'native'], project)
        self.assertEqual(argv[:3], ['sandbox', 'native', 'app-server'])
        options = argv[3:]
        self.assertEqual(options[::2], ['-c'] * len(options[1::2]))
        settings = tomllib.loads('\n'.join(options[1::2]))
        self.assertEqual(settings['projects'][str(project)]['trust_level'], 'trusted')
        self.assertFalse(settings['analytics']['enabled'])
        self.assertFalse(settings['feedback']['enabled'])
        provider = settings['model_providers'][settings['model_provider']]
        self.assertEqual(provider['base_url'], 'http://127.0.0.1:9/v1')
        self.assertFalse(provider['requires_openai_auth'])
        self.assertEqual((provider['request_max_retries'], provider['stream_max_retries']), (0, 0))

    def test_linux_network_boundary_uses_absolute_tools_and_drops_root_before_native(self):
        binary = Path(Path.cwd().anchor) / 'trusted' / 'native'
        env = {'PATH': '/trusted/bin', 'HOME': '/isolated/home'}
        with patch.object(sandbox.platform, 'system', return_value='Linux'):
            with patch.object(sandbox, 'tool', side_effect=lambda name, path: '/trusted/bin/' + name):
                argv = sandbox.network_denied_command(binary, env)
        self.assertEqual(argv[:4], ['/trusted/bin/sudo', '-n', '/trusted/bin/unshare', '--net'])
        self.assertEqual(argv[4:8], ['--setgid', str(os.getgid()), '--setuid', str(os.getuid())])
        self.assertEqual(argv[8:], ['--', '/usr/bin/env', '-i',
                                    'PATH=/trusted/bin', 'HOME=/isolated/home', str(binary)])

    def test_darwin_network_boundary_is_mandatory_and_other_platforms_fail_closed(self):
        binary = Path(Path.cwd().anchor) / 'trusted' / 'native'
        with patch.object(sandbox.platform, 'system', return_value='Darwin'):
            self.assertEqual(sandbox.network_denied_command(binary, {}),
                             ['/usr/bin/sandbox-exec', '-p',
                              '(version 1) (allow default) (deny network*)', str(binary)])
        with patch.object(sandbox.platform, 'system', return_value='Unsupported'):
            with self.assertRaises(ValueError):
                sandbox.network_denied_command(binary, {})


class ProtocolSafetyTests(unittest.IsolatedAsyncioTestCase):
    def client(self, messages):
        reader = asyncio.StreamReader()
        for message in messages:
            reader.feed_data(message)
        reader.feed_eof()
        writer = SimpleNamespace(write=lambda data: None, drain=self.drained)
        return NativeRPC(SimpleNamespace(stdin=writer, stdout=reader))

    async def drained(self):
        return None

    async def test_notifications_can_precede_exact_rpc_result(self):
        client = self.client([b'{"method":"notice"}\n', b'{"id":1,"result":{"ok":true}}\n'])
        self.assertEqual(await client.rpc('initialize', {}), {'ok': True})

    async def test_callbacks_errors_malformed_and_missing_responses_fail_closed(self):
        for line in (b'{"id":9,"method":"tool"}\n', b'{"id":1,"error":{}}\n',
                     b'{"id":1}\n', b'{"id":true,"result":{}}\n', b'[]\n', b'not json\n', b''):
            with self.subTest(line=line), self.assertRaises(ValueError):
                await self.client([line]).rpc('initialize', {})

    async def test_notification_output_is_bounded_across_messages(self):
        client = self.client([b'{"method":"notice"}\n'] * 3 + [b'{"id":1,"result":{}}\n'])
        with patch('ci_checks.restore_rpc.MAX_PROTOCOL', 40):
            with self.assertRaises(ValueError):
                await client.rpc('initialize', {})

    async def test_missing_rpc_response_times_out(self):
        reader = asyncio.StreamReader()
        writer = SimpleNamespace(write=lambda data: None, drain=self.drained)
        client = NativeRPC(SimpleNamespace(stdin=writer, stdout=reader))
        with patch('ci_checks.restore_rpc.RPC_TIMEOUT', 0.01):
            with self.assertRaises(TimeoutError):
                await client.rpc('initialize', {})

    async def test_offline_loading_rejects_callbacks_and_missing_full_body(self):
        with self.assertRaises(ValueError):
            await self.client([b'{"id":9,"method":"tool"}\n']).notification()
        with tempfile.TemporaryDirectory() as directory:
            client = SimpleNamespace(notification=self.drained)
            with patch.object(native.time, 'monotonic', side_effect=[10, 26]):
                with self.assertRaises(ValueError):
                    await native.await_loaded(client, Path(directory), 'thread-123', 'full body')

    async def test_thread_paths_cannot_escape_native_session_evidence(self):
        for result in ({'thread': None}, {'thread': {'id': '../outside'}},
                       {'thread': {'id': ''}}, [], {'thread': {'id': 1}}):
            client = SimpleNamespace(rpc=AsyncMock(return_value=result))
            with self.subTest(result=result), self.assertRaises(ValueError):
                await native.start_thread(client, Path.cwd())


if __name__ == '__main__':
    unittest.main()
