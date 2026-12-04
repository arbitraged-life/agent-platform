"""Bounded lock-file data and validated immutable repository coordinates."""
import json
import re

from .restore_lock import parse_lock, unique_object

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


def decode(data):
    if len(data) > LIMIT:
        raise ValueError('JSON evidence exceeds bound')
    try:
        return json.loads(data, object_pairs_hook=unique_object)
    except RecursionError as error:
        raise ValueError('JSON evidence exceeds nesting bound') from error


def load_lock(data):
    if data is None:
        return {}
    entries = parse_lock(data)['skills']
    # Reviewing each upstream tree has a separate, tighter resource budget.
    if len(entries) > 200:
        raise ValueError('Too many locked skills')
    return entries
