"""The public release check must not accept integrity evidence from the download itself."""
import hashlib
import json
import os
from pathlib import Path
import shutil
# qlty-ignore(bandit:B404): Resolved Bash executes the repository checker with test-owned download and Git fixtures, without a shell.
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PublishedReleaseTest(unittest.TestCase):
    def test_unapproved_tag_and_substituted_lock_cannot_reach_trusted_consumers(self):
        bash = shutil.which('bash')
        if bash is None:
            self.fail('Bash is required for the published release checker')
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            checkout = directory / 'checkout'
            (checkout / '.github').mkdir(parents=True)
            approved = {
                'schema_version': 1,
                'commit': '913bc4b542fda0cbac9a1b5004816716db225d56',
                'sha256': '35213b5f76563b133208373465984044d205a549e4a8d7049df069f3e20a0d72',
                'artifact': 'agent-platform-v0.4.0.tar',
            }
            approved_bytes = (json.dumps(approved) + '\n').encode()
            pins = {'v0.4.0': hashlib.sha256(approved_bytes).hexdigest()}
            (checkout / '.github/published-release-pins.json').write_text(json.dumps(pins))
            lock = directory / 'download.lock.json'
            calls = directory / 'requests'
            git_calls = directory / 'git-requests'
            installer_calls = directory / 'installer-requests'
            curl = directory / 'curl'
            curl.write_text(f'#!{sys.executable}\n' + """
import os
from pathlib import Path
import sys
with open(os.environ['REQUESTS'], 'a') as output:
    output.write(sys.argv[-1] + '\\n')
if sys.argv[-1].endswith('.lock.json'):
    sys.stdout.buffer.write(Path(os.environ['FIXTURE_LOCK']).read_bytes())
else:
    sys.stdout.buffer.write(b'fixture bundle')
""")
            curl.chmod(0o755)
            git = directory / 'git'
            git.write_text(f'#!{sys.executable}\n' + """
import json
import os
from pathlib import Path
import sys
args = sys.argv[1:]
with open(os.environ['GIT_REQUESTS'], 'a') as output:
    output.write(json.dumps(args) + '\\n')
if args[:1] != ['-C']:
    raise SystemExit('Unexpected Git fixture invocation')
command = args[2:]
if command == ['rev-parse', '--show-toplevel']:
    print(os.environ['FIXTURE_ROOT'])
elif command == ['rev-parse', '--verify', 'refs/tags/v0.4.0^{commit}']:
    print(os.environ['FIXTURE_COMMIT'])
elif command == ['show', '5acce3fc9b75a1ce579b38cae862e5a615bfdf2c:scripts/platform-release.py']:
    print(Path(os.environ['FIXTURE_VERIFIER']).read_text())
else:
    raise SystemExit('Unexpected Git fixture command')
""")
            git.chmod(0o755)
            verifier = directory / 'verifier.py'
            verifier.write_text("""
import json
import os
import sys
with open(os.environ['INSTALLER_REQUESTS'], 'a') as output:
    output.write(sys.argv[1] + '\\n')
print(json.dumps({'status': 'installed-bytes-verified', 'source_commit': os.environ['FIXTURE_COMMIT'],
                  'release_sha256': 'fixture', 'verified_files': 1}))
""")
            env = {
                **os.environ, 'PATH': tmp + os.pathsep + os.environ['PATH'],
                'REQUESTS': str(calls), 'GIT_REQUESTS': str(git_calls),
                'INSTALLER_REQUESTS': str(installer_calls), 'FIXTURE_ROOT': str(checkout),
                'FIXTURE_LOCK': str(lock), 'FIXTURE_COMMIT': approved['commit'],
                'FIXTURE_VERIFIER': str(verifier),
            }
            env.pop('GITHUB_STEP_SUMMARY', None)
            script = ROOT / 'scripts/verify-published-release.sh'
            substituted = dict(approved, sha256='0' * 64)
            cases = (
                ('approved', 'v0.4.0', approved_bytes),
                ('unapproved-tag', 'v0.0.0-no-reviewed-pin', approved_bytes),
                ('substituted-lock', 'v0.4.0', (json.dumps(substituted) + '\n').encode()),
            )
            for case, tag, payload in cases:
                with self.subTest(case=case):
                    for trace in (calls, git_calls, installer_calls):
                        trace.unlink(missing_ok=True)
                    lock.write_bytes(payload)
                    # qlty-ignore(bandit:B603): Resolved Bash runs the fixed repository script and literal tags with test-owned argv fixtures; no shell.
                    result = subprocess.run([str(Path(bash).resolve()), str(script), tag],
                                            env=env, capture_output=True, text=True, check=False)
                    requests = calls.read_text().splitlines() if calls.exists() else []
                    git_commands = [json.loads(line)[2:] for line in git_calls.read_text().splitlines()]
                    if case == 'approved':
                        # This control proves all post-digest dependencies work even in a tagless checkout.
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual([url.rsplit('/', 1)[1] for url in requests],
                                         ['agent-platform-v0.4.0.lock.json', 'agent-platform-v0.4.0.tar'])
                        self.assertEqual(git_commands, [
                            ['rev-parse', '--show-toplevel'],
                            ['rev-parse', '--verify', 'refs/tags/v0.4.0^{commit}'],
                            ['show', '5acce3fc9b75a1ce579b38cae862e5a615bfdf2c:scripts/platform-release.py'],
                        ])
                        self.assertEqual(installer_calls.read_text().splitlines(), ['install', 'verify'])
                        self.assertEqual(json.loads(result.stdout)['status'], 'installed-bytes-verified')
                    else:
                        self.assertNotEqual(result.returncode, 0)
                        self.assertEqual(git_commands, [['rev-parse', '--show-toplevel']])
                        self.assertFalse(installer_calls.exists())
                        expected = ([f'https://github.com/arbitraged-life/agent-platform/releases/download/'
                                     f'{tag}/agent-platform-{tag}.lock.json']
                                    if case == 'substituted-lock' else [])
                        self.assertEqual(requests, expected)
