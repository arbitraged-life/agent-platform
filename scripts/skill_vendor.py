#!/usr/bin/env python3
"""Vendor upstream skill folders at a pinned commit and record them in skills/vendor-lock.json.

Only Git objects are fetched into a temporary bare repository. Upstream files are
written as data under skills/<name>/ and are never checked out or executed.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
# qlty-ignore(bandit:B404): Resolved Git runs fixed fetch/tree-read argv without a shell; upstream content is never executed.
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LOCK = Path('skills/vendor-lock.json')
SHA = re.compile(r'[0-9a-f]{40}\Z')
NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*\Z')
REPOSITORY = re.compile(r'https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z')
UPSTREAM_PATH = re.compile(r'[A-Za-z0-9_.][A-Za-z0-9_.-]*(?:/[A-Za-z0-9_.][A-Za-z0-9_.-]*)*\Z')
# The only options git() passes; any other argument starting with '-' is refused.
GIT_FLAGS = frozenset({'-r', '-z', '--', '--full-tree', '--bare', '--quiet', '--no-tags', '--depth=1', '--end-of-options'})
REGULAR_MODES = {'100644', '100755'}


def git(git_dir, *args):
    executable = shutil.which('git')
    if executable is None:
        raise FileNotFoundError('Git executable not found on PATH')
    for arg in args:
        if not isinstance(arg, str) or (arg.startswith('-') and arg not in GIT_FLAGS):
            raise ValueError('Refusing unexpected Git argument: ' + repr(arg))
    command = [str(Path(executable).resolve()), '-c', 'core.hooksPath=/dev/null', '-c', 'credential.helper=',
               '-c', 'protocol.ext.allow=never', '-c', 'protocol.file.allow=never']
    env = {key: value for key, value in os.environ.items() if not key.startswith('GIT_')}
    env['GIT_TERMINAL_PROMPT'] = '0'
    if git_dir is not None:
        # Through the environment, so no caller-supplied path is ever a Git argument.
        env['GIT_DIR'] = str(Path(git_dir).resolve())
    # qlty-ignore(bandit:B603): Resolved Git, fixed subcommands, validated commits/paths and a validated GitHub URL; argv only.
    return subprocess.check_output(command + list(args), timeout=300, env=env)


def upstream_path(value):
    if not isinstance(value, str) or not UPSTREAM_PATH.fullmatch(value) or any(
            part in {'.', '..'} for part in value.split('/')):
        raise ValueError('Invalid upstream path: ' + repr(value))
    return value


def validate_source(source_id, source):
    if not NAME.fullmatch(source_id):
        raise ValueError('Invalid vendor source id')
    if set(source) != {'repository', 'commit', 'license', 'license_files', 'skills'}:
        raise ValueError('Unknown or missing vendor source field: ' + source_id)
    if not REPOSITORY.fullmatch(source['repository']) or not SHA.fullmatch(source['commit']):
        raise ValueError('Vendor source needs a GitHub URL and an immutable commit: ' + source_id)
    if not isinstance(source['license'], str) or not source['license']:
        raise ValueError('Vendor source license required: ' + source_id)
    if not isinstance(source['skills'], dict) or not source['skills']:
        raise ValueError('Vendor source must name skills: ' + source_id)
    for name, folder in source['skills'].items():
        if not NAME.fullmatch(name):
            raise ValueError('Invalid vendored skill name: ' + name)
        upstream_path(folder)
    if not isinstance(source['license_files'], dict):
        raise ValueError('Vendor source license files must be a mapping: ' + source_id)
    for local, row in source['license_files'].items():
        if not local.startswith('licenses/') or set(row) != {'upstream_path', 'sha256'}:
            raise ValueError('License files must live under licenses/: ' + local)
        upstream_path(row['upstream_path'])


def tree(git_dir, commit, folder):
    raw = git(git_dir, 'ls-tree', '-r', '-z', '--full-tree', '--end-of-options', commit, '--', folder + '/')
    rows = []
    for entry in raw.split(b'\0'):
        if not entry:
            continue
        meta, path = entry.split(b'\t', 1)
        mode, kind, blob = meta.decode('ascii').split()
        path = path.decode('utf-8')
        if kind != 'blob' or mode not in REGULAR_MODES:
            raise ValueError(f'Refusing non-regular upstream entry {path} ({mode} {kind})')
        upstream_path(path)
        rows.append((path, blob, mode))
    if not any(path == folder + '/SKILL.md' for path, _, _ in rows):
        raise ValueError('Upstream folder has no SKILL.md: ' + folder)
    return rows


def blob(git_dir, object_id):
    if not SHA.fullmatch(object_id):
        raise ValueError('Malformed blob id')
    return git(git_dir, 'cat-file', 'blob', '--end-of-options', object_id)


def fetch(repository, commit, directory):
    git_dir = Path(directory) / 'objects.git'
    git(None, 'init', '--bare', '--quiet', '--end-of-options', str(git_dir))
    git(git_dir, 'fetch', '--quiet', '--no-tags', '--depth=1', '--end-of-options', repository, commit)
    return git_dir


def latest_commit(repository):
    head = git(None, 'ls-remote', '--end-of-options', repository, 'HEAD').decode().split()[0]
    if not SHA.fullmatch(head):
        raise ValueError('Upstream HEAD is not a full commit id')
    return head


def write_source(root, lock, source_id, git_dir):
    source = lock['sources'][source_id]
    commit = source['commit']
    lock['files'] = {path: row for path, row in lock['files'].items() if row['source'] != source_id}
    for name, folder in sorted(source['skills'].items()):
        target = root / 'skills' / name
        if target.is_symlink():
            raise ValueError('Refusing a symlinked skill directory: ' + name)
        if target.exists():
            shutil.rmtree(target)
        for path, object_id, mode in tree(git_dir, commit, folder):
            data = blob(git_dir, object_id)
            local = f'skills/{name}/' + path[len(folder) + 1:]
            destination = root / local
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)
            destination.chmod(0o755 if mode == '100755' else 0o644)
            lock['files'][local] = dict(source=source_id, upstream_path=path,
                                        sha256=hashlib.sha256(data).hexdigest())
    for local, row in source['license_files'].items():
        data = git(git_dir, 'show', '--end-of-options', f"{commit}:{upstream_path(row['upstream_path'])}")
        (root / local).write_bytes(data)
        row['sha256'] = hashlib.sha256(data).hexdigest()
    lock['files'] = dict(sorted(lock['files'].items()))


FRONTMATTER = re.compile(r'---[ \t]*\r?\n(.*?)^---[ \t]*\r?$', re.S | re.M)


def frontmatter(text, name):
    import yaml  # Validation dependency (scripts/requirements-validation.txt); data only, safe_load.
    match = FRONTMATTER.match(text.lstrip('\ufeff \t\r\n'))
    metadata = yaml.safe_load(match.group(1)) if match else None
    if not isinstance(metadata, dict) or metadata.get('name') != name:
        raise ValueError('Upstream SKILL.md name does not match its vendored folder: ' + name)
    description = metadata.get('description')
    if not isinstance(description, str) or not description.strip():
        raise ValueError('Upstream SKILL.md has no description: ' + name)
    return metadata


def refresh_catalog(root, names):
    """Keep catalog descriptions equal to the vendored SKILL.md frontmatter."""
    path = root / 'skills/catalog.json'
    catalog = json.loads(path.read_text())
    rows = {row['name']: row for row in catalog['skills']}
    for name in names:
        if name not in rows:
            raise ValueError('Vendored skill missing from catalog: ' + name)
        rows[name]['description'] = frontmatter((root / 'skills' / name / 'SKILL.md').read_text(), name)['description']
    path.write_text(json.dumps(catalog, indent=2, ensure_ascii=False) + '\n')


def sync(root, source_ids, latest, git_dir=None, catalog=False):
    path = root / LOCK
    lock = json.loads(path.read_text())
    if lock.get('schema_version') != 1:
        raise ValueError('Unsupported vendor lock')
    changed = []
    for source_id in source_ids:
        source = lock['sources'][source_id]
        validate_source(source_id, source)
        if latest:
            head = latest_commit(source['repository'])
            if head == source['commit']:
                continue
            source['commit'] = head
        if git_dir is not None:
            write_source(root, lock, source_id, git_dir)
        else:
            with tempfile.TemporaryDirectory(prefix='skill-vendor-') as directory:
                write_source(root, lock, source_id, fetch(source['repository'], source['commit'], directory))
        changed.append(source_id)
    if catalog:
        # Before the lock moves, so a failed refresh leaves the source stale and a rerun retries it.
        refresh_catalog(root, [name for source_id in source_ids for name in lock['sources'][source_id]['skills']])
    path.write_text(json.dumps(lock, indent=2, ensure_ascii=False) + '\n')
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('sources', nargs='*', help='Source ids to sync (default: all)')
    parser.add_argument('--latest', action='store_true', help='Move each source to its upstream HEAD first')
    parser.add_argument('--git-dir', type=Path, help='Existing Git objects for a single source; never fetch')
    parser.add_argument('--catalog', action='store_true', help='Refresh catalog descriptions from SKILL.md frontmatter')
    args = parser.parse_args()
    lock = json.loads((ROOT / LOCK).read_text())
    source_ids = args.sources or sorted(lock['sources'])
    if args.git_dir and (len(source_ids) != 1 or args.latest):
        parser.error('--git-dir needs exactly one source and no --latest')
    changed = sync(ROOT, source_ids, args.latest, args.git_dir, args.catalog)
    print(json.dumps({'changed': changed}))


if __name__ == '__main__':
    main()
