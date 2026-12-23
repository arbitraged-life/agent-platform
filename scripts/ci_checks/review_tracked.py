"""Review tracked skill snapshots without executing candidate repository content."""
from .review_data import SKILL_ROOTS, SKILL_SUFFIX
from .review_local import materialize
from .review_diff import file_changes
from .review_policy import external_policy


def local_coordinates(args):
    return (dict(source=args.repository, commit=args.base),
            dict(source=args.head_repository or args.repository, commit=args.head))


def collect_external(base, head, args):
    old, new = local_coordinates(args)
    return file_changes(external_policy(base.tree), external_policy(head.tree), old, new)


def collect_tracked(base, head, args, report, scratch):
    old, new = local_coordinates(args)
    targets = []
    for root in local_changes(base.tree, head.tree, args.all):
        prefix = root + '/'
        left = {p: r for p, r in base.tree.items() if p.startswith(prefix)}
        right = {p: r for p, r in head.tree.items() if p.startswith(prefix)}
        report['tracked_skills'].append({'path': root, 'files': file_changes(left, right, old, new)})
        if root + SKILL_SUFFIX in head.tree:
            target = scratch / 'tracked' / root
            materialize(target, {p[len(prefix):]: r for p, r in right.items()}, head.blob)
            targets.append((root, target))
        elif right:
            raise ValueError('Changed skill directory lost its SKILL.md but still contains files')
    return targets


def local_changes(old, new, all_skills):
    roots = {p.rpartition('/')[0] for p in old.keys() | new.keys()
             if p.startswith(SKILL_ROOTS) and p.endswith(SKILL_SUFFIX)}
    changed = {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}
    return sorted(root for root in roots if all_skills or any(p.startswith(root + '/') for p in changed))
