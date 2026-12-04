"""Public immutable GitHub evidence, verified with the trusted Git executable."""
import base64
from functools import cache
import os
from pathlib import Path
from urllib.request import Request, build_opener, HTTPRedirectHandler

from .process import RunOptions, run, tool
from .review_data import FILE_LIMIT, LIMIT, SHA, decode, safe_path

GIT = tool('git', path=os.defpath)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('GitHub API redirect refused; use canonical public coordinates')


@cache
def github(endpoint):
    # Callers construct endpoints exclusively from validated coordinates and IDs.
    headers = {'Accept': 'application/vnd.github+json', 'User-Agent': 'agent-platform-skill-review'}
    token = os.environ.get('GH_TOKEN')
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = Request('https://api.github.com/' + endpoint, headers=headers)
    with build_opener(NoRedirect).open(request, timeout=30) as response:
        data = response.read(LIMIT + 1)
    return decode(data)


def parse_tree(document):
    if document.get('truncated') is not False or not isinstance(document.get('tree'), list):
        raise ValueError('Missing or truncated upstream tree evidence')
    rows = {}
    if len(document['tree']) > 20000:
        raise ValueError('Tree evidence exceeds bound')
    for row in document['tree']:
        path = safe_path(row['path'])
        if path in rows or not SHA.fullmatch(row.get('sha', '')):
            raise ValueError('Invalid or duplicate tree object')
        if (row.get('mode'), row.get('type')) not in {
                ('040000', 'tree'), ('100644', 'blob'), ('100755', 'blob'),
                ('120000', 'blob'), ('160000', 'commit')}:
            raise ValueError('Unknown Git file kind')
        rows[path] = {k: row[k] for k in ('sha', 'mode', 'type')}
    return rows


def verified_blob(payload, oid):
    if payload.get('encoding') != 'base64' or payload.get('size', FILE_LIMIT + 1) > FILE_LIMIT:
        raise ValueError('Missing, oversized or unsupported upstream blob')
    content = base64.b64decode(''.join(payload['content'].split()), validate=True)
    if len(content) != payload['size']:
        raise ValueError('Upstream blob size mismatch')
    # Git computes its own object identity, without filters or object writes.
    result = run([GIT, 'hash-object', '--no-filters', '--stdin'],
                 RunOptions(cwd=Path(__file__).resolve().parent, timeout=10, limit=1024), input_data=content)
    if result.returncode or result.stdout.strip() != oid.encode('ascii'):
        raise ValueError('Upstream blob identity mismatch')
    return content


class GitHub:
    def __init__(self, get=github):
        self.get = get
        self.trees = {}
        self.public = set()
        self.blobs = {}
        self.total = 0

    def tree(self, entry):
        repo, commit = entry['source'], entry['commit']
        if repo not in self.public:
            metadata = self.get('repos/' + repo)
            if metadata.get('private') is not False or metadata.get('visibility') != 'public':
                raise ValueError('Upstream repository is not public')
            self.public.add(repo)
        key = repo, commit
        if key not in self.trees:
            if len(self.trees) >= 100:
                raise ValueError('Too many upstream snapshots')
            self.trees[key] = parse_tree(self.get(f'repos/{repo}/git/trees/{commit}?recursive=1'))
        return self.trees[key]

    def blob(self, repo, row):
        key = repo, row['sha']
        if key not in self.blobs:
            content = verified_blob(self.get(f'repos/{repo}/git/blobs/{row["sha"]}'), row['sha'])
            self.total += len(content)
            if self.total > LIMIT:
                raise ValueError('Installed skill data exceeds bound')
            self.blobs[key] = content
        return self.blobs[key]
