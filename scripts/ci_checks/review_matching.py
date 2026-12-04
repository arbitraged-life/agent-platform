"""Match lock additions/deletions only when a source-path rename is unambiguous."""


def lock_changes(old, new):
    return [name for name in sorted(old.keys() | new.keys()) if old.get(name) != new.get(name)]


def identities(entries, names):
    groups = {}
    for name in names:
        row = entries[name]
        groups.setdefault((row['source'], row['skillPath']), []).append(name)
    return groups


def lock_pairs(old, new, all_skills=False):
    names = sorted(old.keys() | new.keys()) if all_skills else lock_changes(old, new)
    removed = identities(old, old.keys() - new.keys())
    added = identities(new, new.keys() - old.keys())
    matches = {}
    for identity, owners in removed.items():
        candidates = added.get(identity, [])
        if len(candidates) == len(owners) == 1:
            matches[owners[0]] = candidates[0]
    renamed = set(matches.values())
    return [(name if name in old else None, matches.get(name, name if name in new else None))
            for name in names if name not in renamed]
