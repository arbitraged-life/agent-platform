"""Lossless, ASCII-only evidence records preflighted before any log emission."""
import json
import sys
import tempfile

LOG_LINE_LIMIT = 12 * 1024
LOG_LIMIT = 32 * 1024 * 1024
GROUPS = {'files', 'findings', 'finding_groups', 'external_files'}


def record(data):
    encoded = json.dumps(data, ensure_ascii=True, separators=(',', ':'), allow_nan=False)
    # The Actions runner also recognizes its legacy command marker mid-line.
    return 'skill-review-evidence ' + encoded.replace('##[', r'\u0023\u0023[') + '\n'


def bounded_record(data):
    line = record(data)
    if len(line) > LOG_LINE_LIMIT:
        raise ValueError('Log evidence path exceeds line bound')
    return line


def grouped(path):
    if len(path) >= 2 and path[-2] in GROUPS:
        return True
    return len(path) == 3 and path[0] == 'upstream_context'


def string_records(value, path):
    if not value:
        yield bounded_record({'path': path, 'value': value})
        return
    for offset in range(0, len(value), 512):
        yield bounded_record({'path': path, 'string_offset': offset, 'string_length': len(value),
                              'value': value[offset:offset + 512]})


def container_records(value, path):
    if isinstance(value, dict):
        kind, items = 'object', sorted(value.items())
    elif isinstance(value, list):
        kind, items = 'array', enumerate(value)
    else:
        raise ValueError('Unrepresentable bounded log evidence')
    yield bounded_record({'path': path, 'container': kind, 'length': len(value)})
    for key, item in items:
        yield from log_records(item, (*path, key))


def log_records(value, path=()):
    """Group individual files/findings when they fit, otherwise descend losslessly."""
    if len(path) > 100:
        raise ValueError('Report nesting exceeds log evidence bound')
    if grouped(path) or not isinstance(value, (dict, list)):
        line = record({'path': path, 'value': value})
        if len(line) <= LOG_LINE_LIMIT:
            yield line
            return
        if isinstance(value, str):
            yield from string_records(value, path)
            return
    yield from container_records(value, path)


def emit_evidence(report, output=None):
    # No complete-review claim may precede a later budget failure.
    with tempfile.TemporaryFile(mode='w+', encoding='ascii') as spool:
        total = 0
        for line in log_records(report):
            total += len(line)
            if total > LOG_LIMIT:
                raise ValueError('Full evidence exceeds run log bound; review is incomplete')
            spool.write(line)
        spool.seek(0)
        destination = output if output is not None else sys.stdout
        for line in spool:
            destination.write(line)
