"""Collect complete locked-skill changes and deduplicate upstream policy context."""
from functools import partial

from .review_matching import lock_pairs
from .review_github import GitHub
from .review_local import materialize
from .review_diff import file_changes
from .review_policy import scope, sensitive, skill_prefix
from .review_summary import compare_url


def change_kinds(old_name, new_name, before, after):
    if before is None:
        return ['added']
    if after is None:
        return ['deleted']
    return [kind for kind, changed in (
        ('renamed', old_name != new_name),
        ('repository_moved', before['source'] != after['source']),
        ('directory_moved', before['skillPath'] != after['skillPath']),
        ('changed', before != after)) if changed]


def directory_rows(tree, entry, relative=False):
    prefix = skill_prefix(entry)
    rows = {p: r for p, r in tree.items() if p.startswith(prefix)}
    if relative:
        return {p[len(prefix):]: r for p, r in rows.items()}
    return rows


class LockedSkills:
    def __init__(self, report, scratch):
        self.report = report
        self.scratch = scratch
        self.client = GitHub()
        self.contexts = {}

    def context(self, before, after, left, right):
        key = tuple((row['source'], row['commit']) if row else None for row in (before, after))
        if key not in self.contexts:
            context_id = str(len(self.contexts))
            self.contexts[key] = context_id
            self.report['upstream_context'][context_id] = file_changes(
                {p: r for p, r in left.items() if sensitive(p)},
                {p: r for p, r in right.items() if sensitive(p)}, before, after)
        return self.contexts[key]

    def collect(self, names, before, after):
        old_name, new_name = names
        name = new_name or old_name
        left = scope(self.client.tree(before), before) if before else {}
        right = scope(self.client.tree(after), after) if after else {}
        change = {'name': name, 'old_name': old_name,
                  'changes': change_kinds(old_name, new_name, before, after),
                  'old_lock': before, 'new_lock': after,
                  'scoped_file_counts': {'old': len(left), 'new': len(right)},
                  'shared_context': self.context(before, after, left, right),
                  'files': file_changes(directory_rows(left, before), directory_rows(right, after), before, after)}
        url = compare_url(before, after)
        if url:
            change['upstream_compare'] = url
        self.report['lock_changes'].append(change)
        if after is None:
            return None
        # Harness checks infer compatibility from the canonical Vercel project path.
        target = self.scratch / 'project' / '.agents' / 'skills' / name
        materialize(target, directory_rows(right, after, relative=True), partial(self.client.blob, after['source']))
        return 'project/' + name, target

    def targets(self, old, new, all_skills):
        targets = []
        for old_name, new_name in lock_pairs(old, new, all_skills):
            target = self.collect((old_name, new_name), old.get(old_name), new.get(new_name))
            if target:
                targets.append(target)
        return targets
