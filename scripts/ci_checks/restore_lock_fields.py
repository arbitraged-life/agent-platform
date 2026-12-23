"""Transport, tracking-ref and entrypoint constraints for public lock data."""
import re


FIELDS = {'source', 'sourceType', 'ref', 'commit', 'skillPath', 'computedHash'}
PATH_ERROR = 'Unsafe skill entrypoint path'
FIELDS_ERROR = 'Unknown or missing lock entry fields'


def validate_name(name):
    if not isinstance(name, str):
        raise ValueError('Unsafe locked skill name')
    if len(name) > 64 or not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name):
        raise ValueError('Unsafe locked skill name')


def validate_source(source):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}', source):
        raise ValueError('Unsafe GitHub owner/repository')
    if source.endswith(('.git', '.')) or '..' in source:
        raise ValueError('Unsafe GitHub owner/repository')


def validate_ref(ref, commit):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,199}', ref) or '..' in ref:
        raise ValueError('Unsafe Git ref')
    for part in ref.split('/'):
        if not part or part.startswith('.') or part.endswith(('.', '.lock')):
            raise ValueError('Unsafe Git ref')
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Expected an immutable commit consistent with the tracking ref')
    if re.fullmatch(r'[0-9a-fA-F]{40}', ref) and ref.lower() != commit:
        raise ValueError('Expected an immutable commit consistent with the tracking ref')


def validate_path(path):
    if len(path) > 512:
        raise ValueError(PATH_ERROR)
    if path != 'SKILL.md' and not path.endswith('/SKILL.md'):
        raise ValueError(PATH_ERROR)
    for part in path.split('/'):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', part) or '..' in part:
            raise ValueError(PATH_ERROR)


def validate_entry(entry):
    if not isinstance(entry, dict):
        raise ValueError(FIELDS_ERROR)
    if set(entry) not in (FIELDS, FIELDS - {'ref'}):
        raise ValueError(FIELDS_ERROR)
    if not all(isinstance(value, str) for value in entry.values()):
        raise ValueError(FIELDS_ERROR)
    if entry['sourceType'] != 'github':
        raise ValueError('Only public GitHub sources are supported')
    validate_source(entry['source'])
    validate_ref(entry.get('ref', 'HEAD'), entry['commit'])
    validate_path(entry['skillPath'])
    if not re.fullmatch(r'[0-9a-f]{64}', entry['computedHash']):
        raise ValueError('Expected the Vercel 1.9.0 SHA-256 folder hash')
