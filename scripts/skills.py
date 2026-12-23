#!/usr/bin/env python3
"""Discover the release's skills and verify its pinned upstream content."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import runpy

ROOT = Path(__file__).resolve().parents[1]


def contained_file(root, name):
    if not isinstance(name, str) or not name or '\\' in name:
        raise ValueError('Invalid skill path')
    relative = Path(name)
    if relative.is_absolute() or any(part in {'.', '..'} for part in name.split('/')):
        raise ValueError('Skill path escapes its bundle')
    path = root / relative
    if path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError('Skill path must be a bundled regular file')
    return path


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def catalog(root=ROOT):
    document = json.loads((root / 'skills/catalog.json').read_text())
    if type(document.get('schema_version')) is not int or document['schema_version'] != 1:
        raise ValueError('Unsupported skill catalog')
    rows = document.get('skills')
    if not isinstance(rows, list) or not rows:
        raise ValueError('Skill catalog must contain entries')
    names = set()
    for row in rows:
        if set(row) != {'name', 'description', 'path', 'license'}:
            raise ValueError('Unknown or missing skill catalog field')
        name = row['name']
        if not isinstance(name, str) or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name) or name in names:
            raise ValueError('Invalid or duplicate skill name')
        names.add(name)
        if not isinstance(row['description'], str) or not row['description'].strip():
            raise ValueError('Skill description required')
        if row['path'] != 'skills/' + name + '/SKILL.md':
            raise ValueError('Skill entrypoint does not match its name')
        contained_file(root, row['path'])
        contained_file(root, row['license'])
    return rows


def verify_upstream(root=ROOT):
    lock = json.loads((root / 'skills/upstream-lock.json').read_text())
    if type(lock.get('schema_version')) is not int or lock['schema_version'] != 1:
        raise ValueError('Unsupported upstream skill lock')
    if not re.fullmatch(r'[0-9a-f]{40}', lock['commit']):
        raise ValueError('Upstream commit must be immutable')
    if sha(contained_file(root, lock['license_path'])) != lock['license_sha256']:
        raise ValueError('Upstream license changed')
    rows = catalog(root)
    expected = {row['name'] for row in rows if row['license'] == lock['license_path']}
    if not expected:
        raise ValueError('Upstream license must identify catalog skills')
    if (not isinstance(lock['skills'], list) or len(set(lock['skills'])) != len(lock['skills'])
            or set(lock['skills']) != expected):
        raise ValueError('Upstream skill names must match catalog entries')
    actual = {str(p.relative_to(root)) for name in lock['skills']
              for p in (root / 'skills' / name).rglob('*') if p.is_file()}
    if actual != set(lock['files']):
        raise ValueError('Upstream file inventory changed')
    for name, hashes in lock['files'].items():
        if sha(contained_file(root, name)) != hashes['sha256']:
            raise ValueError('Upstream skill content changed: ' + name)
        if not re.fullmatch(r'[0-9a-f]{64}', hashes['upstream_sha256']):
            raise ValueError('Invalid upstream file hash')
        if hashes['sha256'] != hashes['upstream_sha256']:
            overlay = lock['overlays'].get(name, {})
            if overlay.get('sha256') != hashes['sha256'] or not overlay.get('reason'):
                raise ValueError('Changed upstream content requires an explicit overlay')
    if not set(lock['overlays']).issubset(lock['files']):
        raise ValueError('Overlay is absent from the upstream inventory')
    return lock


def verify_vendor(root=ROOT, upstream=None):
    """Check skills/vendor-lock.json: one pinned commit per source, exact file inventory and hashes."""
    path = root / 'skills/vendor-lock.json'
    if not path.exists():
        return {'sources': {}, 'files': {}}
    lock = json.loads(path.read_text())
    if type(lock.get('schema_version')) is not int or lock['schema_version'] != 1 or set(lock) != {
            'schema_version', 'sources', 'files'}:
        raise ValueError('Unsupported vendor skill lock')
    validate_source = runpy.run_path(str(ROOT / 'scripts/skill_vendor.py'))['validate_source']
    rows = {row['name']: row for row in catalog(root)}
    upstream_skills = set((upstream or verify_upstream(root))['skills'])
    owner = {}
    for source_id, source in lock['sources'].items():
        validate_source(source_id, source)
        for local, row in source['license_files'].items():
            if sha(contained_file(root, local)) != row['sha256']:
                raise ValueError('Vendored license changed: ' + local)
        for name in source['skills']:
            if name in owner or name in upstream_skills:
                raise ValueError('Skill vendored from more than one source: ' + name)
            owner[name] = source_id
    for name, hashes in lock['files'].items():
        if set(hashes) != {'source', 'upstream_path', 'sha256'}:
            raise ValueError('Unknown or missing vendor file field: ' + name)
        parts = name.split('/')
        source_id = hashes['source']
        if len(parts) < 3 or parts[0] != 'skills' or owner.get(parts[1]) != source_id:
            raise ValueError('Vendored file outside its source skills: ' + name)
        folder = lock['sources'][source_id]['skills'][parts[1]]
        if hashes['upstream_path'] != folder + '/' + '/'.join(parts[2:]):
            raise ValueError('Vendored file does not map to its upstream path: ' + name)
        if sha(contained_file(root, name)) != hashes['sha256']:
            raise ValueError('Vendored skill content changed without a lock update: ' + name)
    actual = {str(p.relative_to(root)) for name in owner
              for p in (root / 'skills' / name).rglob('*') if p.is_file() or p.is_symlink()}
    if actual != set(lock['files']):
        raise ValueError('Vendored skill file inventory changed')
    for name, source_id in owner.items():
        row = rows.get(name)
        if row is None:
            raise ValueError('Vendored skill missing from catalog: ' + name)
        source = lock['sources'][source_id]
        licensed = set(source['license_files']) | {
            f for f, h in lock['files'].items() if f.startswith(f'skills/{name}/') and
            f.rsplit('/', 1)[-1].upper().startswith('LICENSE')}
        if row['license'] not in licensed:
            raise ValueError('Vendored skill must cite its upstream license: ' + name)
    for row in rows.values():
        if row['name'] not in owner and row['license'] in {
                f for src in lock['sources'].values() for f in src['license_files']}:
            raise ValueError('Catalog cites a vendored license for an unvendored skill: ' + row['name'])
    return lock


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['list', 'validate'], nargs='?', default='list')
    args = parser.parse_args()
    rows = catalog()
    if args.command == 'validate':
        verify_vendor(ROOT, verify_upstream())
        print('Skill catalog, upstream and vendored file hashes, overlays, and licensing passed.')
    else:
        print(json.dumps(rows, indent=2))


if __name__ == '__main__':
    main()
