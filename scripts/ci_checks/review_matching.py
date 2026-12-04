"""Match lock additions/deletions only when a source-path rename is unambiguous."""


def lock_changes(old, new):
    return [name for name in sorted(old.keys() | new.keys()) if old.get(name) != new.get(name)]


def unique_changes(entries, opposite):
    owners = {}
    for name, row in entries.items():
        identity = row['source'], row['skillPath']
        owners[identity] = None if identity in owners else name
    return {key: name for key, name in owners.items() if name is not None and name not in opposite}


def lock_pairs(old, new, all_skills=False):
    names = sorted(old.keys() | new.keys()) if all_skills else lock_changes(old, new)
    removed, added = unique_changes(old, new), unique_changes(new, old)
    matches = {name: added[key] for key, name in removed.items() if key in added}
    renamed = set(matches.values())
    return [(name if name in old else None, matches.get(name, name if name in new else None))
            for name in names if name not in renamed]
