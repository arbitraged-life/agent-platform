"""Release archive identities and execution of the trusted builder only."""
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
from .parity_common import MAX_BYTES, require_hex, require_object
from .process import RunOptions, run


ROOT = Path(__file__).resolve().parents[2]


def digest_file(path, limit):
    digest = hashlib.sha256()
    size = 0
    with path.open('rb') as source:
        while block := source.read(1024 * 1024):
            size += len(block)
            if size > limit:
                raise ValueError('Release output exceeds size limit')
            digest.update(block)
    return digest.hexdigest()


def artifact_name(tag):
    if not tag:
        return 'agent-platform.tar'
    if len(tag) > 64:
        raise ValueError('Release tag must be a safe version tag')
    if not re.fullmatch(r'v\d+\.\d+\.\d+(?:-[A-Za-z0-9][A-Za-z0-9.-]*)?', tag, flags=re.ASCII):
        raise ValueError('Release tag must be a safe version tag')
    return f'agent-platform-{tag}.tar'


def inspect(directory, commit, tag=''):
    require_hex(commit, 40)
    bundle = directory / artifact_name(tag)
    with (directory / 'agent-platform.lock.json').open('rb') as source:
        lock_bytes = source.read(4097)
    if len(lock_bytes) > 4096:
        raise ValueError('Release lock exceeds size limit')
    lock = require_object(json.loads(lock_bytes), 'Release source lock must be an object')
    archive_digest = digest_file(bundle, MAX_BYTES)
    expected = {'schema_version': 1, 'commit': commit,
                'artifact': bundle.name, 'sha256': archive_digest}
    for key, value in expected.items():
        if lock.get(key) != value:
            raise ValueError('Release archive or source lock identity mismatch')
    return {'commit': commit, 'archive_sha256': archive_digest,
            'source_lock_sha256': hashlib.sha256(lock_bytes).hexdigest()}


def receipt(raw, commit):
    result = require_object(json.loads(raw), 'Missing or malformed release build receipt')
    if set(result) != {'commit', 'archive_sha256', 'source_lock_sha256'}:
        raise ValueError('Missing or malformed release build receipt')
    if require_hex(result['commit'], 40) != commit:
        raise ValueError('Release builds used different commits')
    require_hex(result['archive_sha256'], 64)
    require_hex(result['source_lock_sha256'], 64)
    return result


def build(commit, tag):
    require_hex(commit, 40)
    archive_name = artifact_name(tag)
    # Fix the candidate data root before launching the trusted, isolated builder.
    # Nothing from the candidate scripts directory is imported or executed.
    source_root = Path.cwd().resolve()
    with tempfile.TemporaryDirectory(prefix='release-dry-build-') as tmp:
        directory = Path(tmp)
        completed = run(
            [sys.executable, '-I', str(ROOT / 'scripts/platform-release.py'),
             'build', '--root', '.', '--output', str(directory / archive_name)],
            RunOptions(cwd=source_root, timeout=90, limit=4096))
        if completed.returncode:
            raise ValueError('Existing release dry-build failed; run platform-release.py build locally for diagnostics')
        (directory / 'agent-platform.lock.json').write_bytes(completed.stdout)
        return inspect(directory, commit, tag)
