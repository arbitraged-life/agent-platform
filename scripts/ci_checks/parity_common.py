"""Immutable identities and bounded JSON shared by advisory parity checks."""
import hashlib
import json
import re


MAX_BYTES = 64 * 1024 * 1024


def require_hex(value, length):
    if not isinstance(value, str):
        raise ValueError('Missing or malformed immutable digest')
    if not re.fullmatch('[0-9a-f]{' + str(length) + '}', value):
        raise ValueError('Missing or malformed immutable digest')
    return value


def semantic_digest(value):
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def read_json(path, limit):
    with path.open('rb') as source:
        contents = source.read(limit + 1)
    if len(contents) > limit:
        raise ValueError('Fixture reports exceed size limit')
    return json.loads(contents)


def require_object(value, message):
    if not isinstance(value, dict):
        raise ValueError(message)
    return value


def require_cases(value, message):
    if not isinstance(value, list):
        raise ValueError(message)
    if not value:
        raise ValueError(message)
    return value
