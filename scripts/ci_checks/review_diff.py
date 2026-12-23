"""Bounded complete file changes with immutable old/new GitHub object links."""
from urllib.parse import quote


def side(row, entry, path):
    if row is None:
        return None
    return {**row, 'url': f'https://github.com/{entry["source"]}/blob/{entry["commit"]}/{quote(path, safe="/")}'}


def file_changes(old, new, old_entry, new_entry):
    rows = []
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before == after:
            continue
        status = 'changed'
        if before is None:
            status = 'added'
        elif after is None:
            status = 'deleted'
        rows.append({'path': path, 'status': status,
                     'old': side(before, old_entry, path), 'new': side(after, new_entry, path)})
    if len(rows) > 1500:
        raise ValueError('Changed file evidence exceeds bound; review cannot be marked complete')
    return rows
