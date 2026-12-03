"""The public release check must not accept integrity evidence from the download itself."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PublishedReleaseTest(unittest.TestCase):
    def test_unapproved_tag_and_substituted_lock_fail_before_bundle_download(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            calls = directory / 'requests'
            # Substitute the bytes at the correct lock URL. No bundle request should follow.
            curl = directory / 'curl'
            curl.write_text("""#!/bin/sh
printf '%s\\n' "$*" >> "$REQUESTS"
printf '%s\\n' '{"schema_version":1,"commit":"913bc4b542fda0cbac9a1b5004816716db225d56","sha256":"35213b5f76563b133208373465984044d205a549e4a8d7049df069f3e20a0d72","artifact":"agent-platform-v0.4.0.tar"}'
""")
            curl.chmod(0o755)
            env = {**os.environ, 'PATH': tmp + os.pathsep + os.environ['PATH'], 'REQUESTS': str(calls)}
            script = ROOT / 'scripts/verify-published-release.sh'
            for tag in ('v0.0.0-no-reviewed-pin', 'v0.4.0'):
                with self.subTest(tag=tag):
                    result = subprocess.run([shutil.which('bash'), str(script), tag], env=env, capture_output=True, text=True, check=False)
                    self.assertNotEqual(result.returncode, 0)
                    if tag == 'v0.4.0':
                        self.assertEqual(len(calls.read_text().splitlines()), 1)
                        self.assertIn('agent-platform-v0.4.0.lock.json', calls.read_text())
                    else:
                        self.assertFalse(calls.exists())
