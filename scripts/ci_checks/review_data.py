"""Bounded lock-file data and validated immutable repository coordinates."""
import json
from pathlib import PurePosixPath
import re

SHA = re.compile(r'[0-9a-f]{40}')
REPO = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}')
LIMIT = 20 * 1024 * 1024
FILE_LIMIT = 1024 * 1024
SKILL_FILE = 'SKILL.md'
SKILL_SUFFIX = '/' + SKILL_FILE
SKILL_ROOTS = ('skills/', '.agents/skills/')
PATH_ERROR = 'Unsafe repository path'


def safe_path(value):
    if not isinstance(value, str):
        raise ValueError(PATH_ERROR)
    if not value or len(value) > 1024:
        raise ValueError(PATH_ERROR)
    if '\\' in value or value.startswith('/'):
        raise ValueError(PATH_ERROR)
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(PATH_ERROR)
    if any(p in ('', '.', '..') for p in value.split('/')):
        raise ValueError(PATH_ERROR)
    return value


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def decode(data):
    if len(data) > LIMIT:
        raise ValueError('JSON evidence exceeds bound')
    try:
        return json.loads(data, object_pairs_hook=pairs)
    except RecursionError as error:
        raise ValueError('JSON evidence exceeds nesting bound') from error


def validate_entry(name, row):
    if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name):
        raise ValueError('Unsafe skill name')
    if not isinstance(row, dict) or row.get('sourceType') != 'github':
        raise ValueError('Skill requires public GitHub coordinates and a full commit')
    if not REPO.fullmatch(row.get('source', '')) or not SHA.fullmatch(row.get('commit', '')):
        raise ValueError('Skill requires public GitHub coordinates and a full commit')
    if PurePosixPath(safe_path(row.get('skillPath'))).name != SKILL_FILE:
        raise ValueError('Skill entrypoint must be SKILL.md')


def load_lock(data):
    if data is None:
        return {}
    document = decode(data)
    if not isinstance(document, dict):
        raise ValueError('Unsupported project skill lock')
    if document.get('version') != 2 or not isinstance(document.get('skills'), dict):
        raise ValueError('Unsupported project skill lock')
    entries = document['skills']
    if len(entries) > 200:
        raise ValueError('Too many locked skills')
    for name, row in entries.items():
        validate_entry(name, row)
    return entries
