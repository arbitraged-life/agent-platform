"""Read tracked Git data and stage nonexecutable, contained evaluator input."""
from pathlib import Path

from .process import RunOptions, run
from .review_data import FILE_LIMIT, LIMIT, SHA, load_lock, safe_path
from .review_github import GIT, parse_tree


class Local:
    def __init__(self, root, revision):
        self.root = Path(root).resolve()
        if not SHA.fullmatch(revision):
            raise ValueError('Local revision must be a full commit')
        self.revision = revision
        result = run(self.argv('ls-tree', '-rz', '--full-tree', revision))
        if result.returncode:
            raise ValueError('Cannot read tracked candidate tree')
        rows = []
        for item in result.stdout.split(b'\0'):
            if item:
                metadata, path = item.decode('utf-8').split('\t', 1)
                mode, kind, oid = metadata.split()
                rows.append(dict(path=path, mode=mode, type=kind, sha=oid))
        self.tree = parse_tree({'truncated': False, 'tree': rows})

    def argv(self, *args):
        return [GIT, '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                '-c', 'core.pager=cat', '-C', str(self.root), *args]

    def blob(self, row):
        result = run(self.argv('cat-file', 'blob', row['sha']), RunOptions(limit=FILE_LIMIT))
        if result.returncode:
            raise ValueError('Missing tracked blob')
        return result.stdout

    def lock(self):
        row = self.tree.get('skills-lock.json')
        if row and row['mode'] not in {'100644', '100755'}:
            raise ValueError('Lock must be a regular tracked file')
        return load_lock(self.blob(row) if row else None)


def materialize(destination, rows, read_blob):
    if destination.is_symlink() or destination.exists():
        raise ValueError('Skill destination must be fresh and contained')
    destination.mkdir(parents=True)
    total = 0
    for name, row in sorted(rows.items()):
        safe_path(name)
        if row['mode'] not in {'100644', '100755'} or row['type'] != 'blob':
            raise ValueError('Linked files and submodules are not safe static-eval inputs')
        content = read_blob(row)
        total += len(content)
        if len(content) > FILE_LIMIT or total > LIMIT:
            raise ValueError('Skill file data exceeds bound')
        path = destination / name
        if not path.resolve().is_relative_to(destination.resolve()):
            raise ValueError('Skill file escaped staging directory')
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as output:
            output.write(content)
        path.chmod(0o644)  # Scripts remain data, including originally executable files.
