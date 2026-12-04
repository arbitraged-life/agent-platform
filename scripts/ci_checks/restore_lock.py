"""Bounded, duplicate-free v2 lock parsing before any tool or network use."""
import json

from .restore_lock_fields import validate_entry, validate_name


MAX_LOCK = 1024 * 1024
LOCK_ERROR = 'Expected a nonempty GitHub v2 lock'


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate JSON field')
        result[key] = value
    return result


def parse_lock(raw):
    if len(raw) > MAX_LOCK:
        raise ValueError('Lock exceeds the bounded public gate size')
    try:
        document = json.loads(raw, object_pairs_hook=unique_object)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as error:
        raise ValueError('Malformed lock JSON') from error
    validate_lock(document)
    return document


def validate_lock(document):
    if not isinstance(document, dict):
        raise ValueError(LOCK_ERROR)
    if set(document) != {'version', 'skills'}:
        raise ValueError(LOCK_ERROR)
    if type(document['version']) is not int or document['version'] != 2:
        raise ValueError(LOCK_ERROR)
    entries = document['skills']
    if not isinstance(entries, dict):
        raise ValueError(LOCK_ERROR)
    if not 1 <= len(entries) <= 256:
        raise ValueError(LOCK_ERROR)
    for name, entry in entries.items():
        validate_name(name)
        validate_entry(entry)
    return entries
