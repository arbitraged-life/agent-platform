#!/usr/bin/env python3
"""Trusted-base, data-only lock review and reduced keyless static evaluation."""
import argparse
import base64
from functools import cache
import html
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import sys
from urllib.parse import quote
from urllib.request import Request, build_opener, HTTPRedirectHandler

SHA = re.compile(r'[0-9a-f]{40}')
REPO = re.compile(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}')
LIMIT = 20 * 1024 * 1024
FILE_LIMIT = 1024 * 1024
REPORT_LIMIT = 900 * 1024
LOG_LINE_LIMIT = 12 * 1024
LOG_LIMIT = 32 * 1024 * 1024
SUMMARY_LIMIT = 128 * 1024


def safe_path(value):
    if (not isinstance(value, str) or not value or len(value) > 1024 or '\\' in value
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or value.startswith('/') or any(p in ('', '.', '..') for p in value.split('/'))):
        raise ValueError('Unsafe repository path')
    return value


def pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError('Duplicate JSON key')
        result[key] = value
    return result


def decode(data):
    if len(data) > LIMIT:
        raise ValueError('JSON evidence exceeds bound')
    return json.loads(data, object_pairs_hook=pairs)


def load_lock(data):
    if data is None:
        return {}
    document = decode(data)
    if document.get('version') != 2 or not isinstance(document.get('skills'), dict):
        raise ValueError('Unsupported project skill lock')
    entries = document['skills']
    if len(entries) > 200:
        raise ValueError('Too many locked skills')
    for name, row in entries.items():
        if not re.fullmatch(r'[a-z0-9]+(?:-[a-z0-9]+)*', name):
            raise ValueError('Unsafe skill name')
        if (not isinstance(row, dict) or row.get('sourceType') != 'github'
                or not REPO.fullmatch(row.get('source', ''))
                or not SHA.fullmatch(row.get('commit', ''))):
            raise ValueError('Skill requires public GitHub coordinates and a full commit')
        if PurePosixPath(safe_path(row.get('skillPath'))).name != 'SKILL.md':
            raise ValueError('Skill entrypoint must be SKILL.md')
    return entries


def lock_changes(old, new):
    return [name for name in sorted(old.keys() | new.keys()) if old.get(name) != new.get(name)]


def lock_pairs(old, new, all_skills=False):
    """Pair unambiguous name-only renames; ambiguous moves stay explicit adds/deletes."""
    names = sorted(old.keys() | new.keys()) if all_skills else lock_changes(old, new)
    removed, added = old.keys() - new.keys(), new.keys() - old.keys()
    matches = {}
    for name in sorted(removed):
        identity = old[name]['source'], old[name]['skillPath']
        candidates = [n for n in added if (new[n]['source'], new[n]['skillPath']) == identity]
        owners = [n for n in removed if (old[n]['source'], old[n]['skillPath']) == identity]
        if len(candidates) == len(owners) == 1:
            matches[name] = candidates[0]
    return [(name if name in old else None, matches.get(name, name if name in new else None))
            for name in names if name not in matches.values()]


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError('GitHub API redirect refused; use canonical public coordinates')


@cache
def github(endpoint):
    # All endpoints are built below from validated coordinates and object IDs.
    request = Request('https://api.github.com/' + endpoint,
                      headers={'Accept': 'application/vnd.github+json', 'User-Agent': 'agent-platform-skill-review',
                               **({'Authorization': 'Bearer ' + os.environ['GH_TOKEN']} if os.environ.get('GH_TOKEN') else {})})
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
            payload = self.get(f'repos/{repo}/git/blobs/{row["sha"]}')
            if payload.get('encoding') != 'base64' or payload.get('size', FILE_LIMIT + 1) > FILE_LIMIT:
                raise ValueError('Missing, oversized or unsupported upstream blob')
            content = base64.b64decode(''.join(payload['content'].split()), validate=True)
            if len(content) != payload['size']:
                raise ValueError('Upstream blob size mismatch')
            # Compare the Git object ID with Git itself, without filters or object writes.
            oid = subprocess.check_output(['git', 'hash-object', '--no-filters', '--stdin'],
                                          input=content, stderr=subprocess.PIPE, timeout=10)
            if oid.strip() != row['sha'].encode('ascii'):
                raise ValueError('Upstream blob identity mismatch')
            self.total += len(content)
            if self.total > LIMIT:
                raise ValueError('Installed skill data exceeds bound')
            self.blobs[key] = content
        return self.blobs[key]


def sensitive(path, row):
    p = PurePosixPath(path)
    name = p.name.casefold()
    root = p.parts[0].casefold()
    governance = {'.claude', '.codex', '.cursor', '.github', '.opencode'}
    return ((len(p.parts) == 1 and (
                name in {'agents.md', 'claude.md', 'gemini.md', 'instructions.md', 'hooks.json', 'hooks.yaml', 'hooks.yml'}
                or name.startswith(('license', 'licence', 'copying', 'notice'))))
            or root in {'licenses', 'licences', 'hooks', '.githooks', 'instructions'}
            or (root in governance and (
                any(part.casefold() in {'hooks', 'instructions'} for part in p.parts[1:-1])
                or name in {'agents.md', 'claude.md', 'gemini.md', 'copilot-instructions.md', 'hooks.json', 'hooks.yaml', 'hooks.yml'}
                or name.endswith('.instructions.md')))
            or path in {'.claude/settings.json', '.claude/settings.local.json', '.codex/config.toml'})


def scope(tree, entry):
    path = entry['skillPath']
    if path not in tree or tree[path]['mode'] not in {'100644', '100755'}:
        raise ValueError('Missing upstream skill entrypoint evidence')
    directory = str(PurePosixPath(path).parent)
    prefix = '' if directory == '.' else directory + '/'
    return {p: row for p, row in tree.items() if row['type'] != 'tree'
            and (p.startswith(prefix) or sensitive(p, row))}


def side(row, entry, path):
    if row is None:
        return None
    return {**row, 'url': f'https://github.com/{entry["source"]}/blob/{entry["commit"]}/{quote(path, safe="/")}'}


def file_changes(old, new, old_entry, new_entry):
    rows = []
    for path in sorted(old.keys() | new.keys()):
        before, after = old.get(path), new.get(path)
        if before != after:
            rows.append({'path': path, 'status': 'added' if before is None else 'deleted' if after is None else 'changed',
                         'old': side(before, old_entry, path), 'new': side(after, new_entry, path)})
    if len(rows) > 1500:
        raise ValueError('Changed file evidence exceeds bound; review cannot be marked complete')
    return rows


def command(argv, cwd=None, env=None, bound=LIMIT):
    # Never stream candidate-derived output as Actions commands or terminal controls.
    with tempfile.TemporaryFile() as output:
        result = subprocess.run(argv, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
                                timeout=90, check=False)
        if output.tell() > bound:
            raise ValueError('Tool output exceeded bound (not a clean result)')
        output.seek(0)
        data = output.read()
    return result.returncode, data


class Local:
    def __init__(self, root, revision):
        self.root = Path(root).resolve()
        if not SHA.fullmatch(revision):
            raise ValueError('Local revision must be a full commit')
        self.revision = revision
        code, data = command(self.argv('ls-tree', '-rz', '--full-tree', revision))
        if code:
            raise ValueError('Cannot read tracked candidate tree')
        rows = []
        for item in data.split(b'\0'):
            if item:
                metadata, path = item.decode('utf-8').split('\t', 1)
                mode, kind, oid = metadata.split()
                rows.append(dict(path=path, mode=mode, type=kind, sha=oid))
        self.tree = parse_tree({'truncated': False, 'tree': rows})

    def argv(self, *args):
        return ['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
                '-c', 'core.pager=cat', '-C', str(self.root), *args]

    def blob(self, row):
        code, data = command(self.argv('cat-file', 'blob', row['sha']), bound=FILE_LIMIT)
        if code:
            raise ValueError('Missing tracked blob')
        return data

    def lock(self):
        row = self.tree.get('skills-lock.json')
        if row and row['mode'] not in {'100644', '100755'}:
            raise ValueError('Lock must be a regular tracked file')
        return load_lock(self.blob(row) if row else None)


def local_changes(old, new, all_skills):
    roots = {p.rpartition('/')[0] for p in old.keys() | new.keys()
             if p.startswith(('skills/', '.agents/skills/')) and p.endswith('/SKILL.md')}
    changed = {p for p in old.keys() | new.keys() if old.get(p) != new.get(p)}
    return sorted(root for root in roots if all_skills or any(p.startswith(root + '/') for p in changed))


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
        path.chmod(0o644)  # scripts are data, including originally executable files


def validate_report(kind, code, report):
    if kind == 'quality':
        results = report.get('results')
        if (code not in {0, 1} or report.get('overall_status') not in {'passed', 'failed'}
                or report.get('incomplete_scans') or not isinstance(results, list) or len(results) != 1):
            raise ValueError('Quality tool failed or report evidence is incomplete')
        result = results[0]
        score = result.get('quality', {}).get('overall_score')
        if (result.get('validator') != 'QUALITY'
                or result.get('status') not in {'passed', 'failed'} or result.get('skipped')
                or result.get('incomplete_scans') or type(score) not in (float, int)
                or not math.isfinite(score) or not 0 <= score <= 100
                or (code == 0) != (report.get('overall_passed') is True)
                or (result.get('status') == 'passed') != (report.get('overall_passed') is True)):
            raise ValueError('Quality score missing or tool status disagrees with report')
    else:
        block = report.get('harness_compatibility')
        if (code != 0 or not isinstance(block, dict) or not block
                or any(not rows or not isinstance(rows, list) or any(
                    row.get('status') not in {'loads', 'degraded', 'not_loaded'} or not row.get('harness')
                    for row in rows) for rows in block.values())):
            raise ValueError('Harness tool failed or report evidence is incomplete')
    return 'advisory'


def evaluate(python, target, work):
    reports = work / 'reports'
    reports.mkdir()
    home = work / 'home'
    home.mkdir()
    environment = {'PATH': str(python.parent) + ':/usr/bin:/bin', 'HOME': str(home),
                   'TMPDIR': str(work), 'NO_COLOR': '1', 'TERM': 'dumb',
                   'DO_NOT_TRACK': '1', 'DISABLE_TELEMETRY': '1'}
    results = {}
    for kind, args, filename in (
            ('quality', ['quality-check', str(target), '-r', 'json', '-o', str(reports)], 'skillevaluator-quality.json'),
            ('harness', ['harness-check', str(target), '--json', str(reports / 'harness.json')], 'harness.json')):
        code, log = command([str(python), '-I', '-c', 'from skillevaluator.cli import cli; cli()', *args],
                            cwd=work, env=environment, bound=REPORT_LIMIT)
        path = reports / filename
        if not path.is_file() or path.stat().st_size > REPORT_LIMIT:
            raise ValueError(f'{kind} tool did not produce a complete bounded report: ' + log.decode('utf-8', errors='replace'))
        report = decode(path.read_bytes())
        validate_report(kind, code, report)
        results[kind] = {'exit_code': code, 'classification': 'advisory', 'report': report}
    return results


def log_records(value, path=()):
    """Lossless JSON records, grouping individual files/findings when they fit."""
    def record(data):
        return 'skill-review-evidence ' + json.dumps(data, ensure_ascii=True, separators=(',', ':'), allow_nan=False) + '\n'

    if len(path) > 100:
        raise ValueError('Report nesting exceeds log evidence bound')
    unit = ((len(path) >= 2 and path[-2] in {'files', 'findings', 'finding_groups', 'external_files'})
            or (len(path) == 3 and path[0] == 'upstream_context'))
    if unit or not isinstance(value, (dict, list)):
        line = record({'path': path, 'value': value})
        if len(line.encode()) <= LOG_LINE_LIMIT:
            yield line
            return
        if isinstance(value, str):
            for offset in range(0, len(value), 512):
                line = record({'path': path, 'string_offset': offset, 'string_length': len(value),
                               'value': value[offset:offset + 512]})
                if len(line.encode()) > LOG_LINE_LIMIT:
                    raise ValueError('Log evidence path exceeds line bound')
                yield line
            return
    if not isinstance(value, (dict, list)):
        raise ValueError('Unrepresentable bounded log evidence')
    line = record({'path': path, 'container': 'object' if isinstance(value, dict) else 'array', 'length': len(value)})
    if len(line.encode()) > LOG_LINE_LIMIT:
        raise ValueError('Log evidence path exceeds line bound')
    yield line
    items = sorted(value.items()) if isinstance(value, dict) else enumerate(value)
    for key, item in items:
        yield from log_records(item, (*path, key))


def emit_evidence(report, output=None):
    # Preflight the entire bounded log before emitting any complete-review claim.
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


def display(value):
    return html.escape(str(value)).replace('\n', '&#10;').replace('\r', '&#13;')


def source_link(entry, label):
    if (not REPO.fullmatch(entry.get('source', '')) or not SHA.fullmatch(entry.get('commit', ''))):
        raise ValueError('Unsafe immutable source link')
    path = quote(safe_path(entry['skillPath']), safe='/')
    url = f'https://github.com/{entry["source"]}/blob/{entry["commit"]}/{path}'
    return f'<a href="{html.escape(url, quote=True)}">{display(label)}</a>'


def summary(report):
    changes, tracked, evaluations = (report.get(key, []) for key in ('lock_changes', 'tracked_skills', 'evaluations'))
    contexts = report.get('upstream_context', {})
    files = sum(len(row.get('files', [])) for row in [*changes, *tracked])
    files += len(report.get('external_files', [])) + sum(len(rows) for rows in contexts.values())
    rows = ['<h2>Skill review: static findings are advisory</h2>',
            f'<p>{len(changes)} lock entries; {len(tracked)} tracked skill directories; '
            f'{len(evaluations)} evaluated skills; {files} file evidence records.</p>',
            '<p>Full old/new file metadata, modes, and every evaluator finding are in the '
            'step log records prefixed <code>skill-review-evidence</code>. JSON strings are data, not instructions. '
            'This reduced run does not certify security or publication readiness.</p>']
    if report.get('base_lock_missing'):
        rows.append('<p>No base lock existed: proposed lock entries are additions.</p>')
    rows.append('<table><tr><th>Changed skill</th><th>Change</th><th>Immutable evidence</th></tr>')
    for change in changes:
        before, after = change.get('old_lock'), change.get('new_lock')
        links = [source_link(entry, label) for entry, label in ((before, 'old source'), (after, 'new source')) if entry]
        if before and after and before['source'] == after['source']:
            url = f'https://github.com/{after["source"]}/compare/{before["commit"]}...{after["commit"]}'
            links.append(f'<a href="{html.escape(url, quote=True)}">upstream diff</a>')
        rows.append(f'<tr><td>{display(change["name"])}</td><td>{display(", ".join(change.get("changes", [])))}</td>'
                    f'<td>{" · ".join(links)}</td></tr>')
    for change in tracked:
        links = []
        for repo, commit, label in ((report.get('repository'), report.get('base'), 'old source'),
                                    (report.get('head_repository'), report.get('head'), 'new source')):
            if repo and commit:
                links.append(source_link({'source': repo, 'commit': commit,
                                          'skillPath': change['path'] + '/SKILL.md'}, label))
        rows.append(f'<tr><td>{display(change["path"])}</td><td>tracked files</td><td>{" · ".join(links)}</td></tr>')
    rows.append('</table><table><tr><th>Evaluated skill</th><th>Quality (advisory)</th>'
                '<th>Harnesses: loads / degraded / not loaded (advisory)</th></tr>')
    for evaluation in evaluations:
        quality = evaluation['quality']['report']['results'][0]['quality']['overall_score']
        block = evaluation['harness']['report']['harness_compatibility']
        statuses = [row['status'] for entries in block.values() for row in entries]
        counts = ' / '.join(str(statuses.count(status)) for status in ('loads', 'degraded', 'not_loaded'))
        rows.append(f'<tr><td>{display(evaluation["skill"])}</td><td>{display(quality)}</td><td>{counts}</td></tr>')
    rows.append('</table>')
    rendered = '\n'.join(rows) + '\n'
    if len(rendered.encode()) > SUMMARY_LIMIT:
        raise ValueError('Human summary exceeds bound; review is incomplete')
    return rendered


def review(args):
    trusted = Path(__file__).resolve().parents[1]
    base, head = Local(trusted, args.base), Local(trusted.parent / 'candidate', args.head)
    old, new = base.lock(), head.lock()
    names = sorted(old.keys() | new.keys()) if args.all else lock_changes(old, new)
    client = GitHub()
    report = {'base': args.base, 'head': args.head, 'base_lock_missing': 'skills-lock.json' not in base.tree,
              'repository': args.repository, 'head_repository': args.head_repository or args.repository,
              'lock_changes': [], 'tracked_skills': [], 'evaluations': [],
              'limits': 'Reduced quality/harness only; no security certification, scanners, models or runtime execution.'}
    local_old = dict(source=args.repository, commit=args.base)
    local_new = dict(source=args.head_repository or args.repository, commit=args.head)
    external_old = {p: r for p, r in base.tree.items()
                    if not p.startswith(('skills/', '.agents/skills/')) and sensitive(p, r)}
    external_new = {p: r for p, r in head.tree.items()
                    if not p.startswith(('skills/', '.agents/skills/')) and sensitive(p, r)}
    report['external_files'] = file_changes(external_old, external_new, local_old, local_new)
    contexts = {}
    report['upstream_context'] = {}
    targets = []
    with tempfile.TemporaryDirectory(prefix='skill-review-') as tmp:
        scratch = Path(tmp)
        for old_name, new_name in lock_pairs(old, new, args.all):
            name = new_name or old_name
            before, after = old.get(old_name), new.get(new_name)
            left = scope(client.tree(before), before) if before else {}
            right = scope(client.tree(after), after) if after else {}
            changes = (['added'] if before is None else ['deleted'] if after is None else
                       [kind for kind, changed in (
                           ('renamed', old_name != new_name),
                           ('repository_moved', before['source'] != after['source']),
                           ('directory_moved', before['skillPath'] != after['skillPath']),
                           ('changed', before != after)) if changed])
            left_prefix = before['skillPath'].rpartition('/')[0] + '/' if before and '/' in before['skillPath'] else ''
            right_prefix = after['skillPath'].rpartition('/')[0] + '/' if after and '/' in after['skillPath'] else ''
            context_key = tuple((row['source'], row['commit']) if row else None for row in (before, after))
            if context_key not in contexts:
                context_id = str(len(contexts))
                contexts[context_key] = context_id
                report['upstream_context'][context_id] = file_changes(
                    {p: r for p, r in left.items() if sensitive(p, r)},
                    {p: r for p, r in right.items() if sensitive(p, r)}, before, after)
            change = {'name': name, 'old_name': old_name, 'changes': changes,
                      'old_lock': before, 'new_lock': after,
                      'scoped_file_counts': {'old': len(left), 'new': len(right)},
                      'shared_context': contexts[context_key],
                      'files': file_changes({p: r for p, r in left.items() if p.startswith(left_prefix)},
                                            {p: r for p, r in right.items() if p.startswith(right_prefix)}, before, after)}
            if before and after and before['source'] == after['source']:
                change['upstream_compare'] = f'https://github.com/{after["source"]}/compare/{before["commit"]}...{after["commit"]}'
            report['lock_changes'].append(change)
            if after:
                directory = str(PurePosixPath(after['skillPath']).parent)
                prefix = '' if directory == '.' else directory + '/'
                rows = {p[len(prefix):]: r for p, r in right.items() if p.startswith(prefix)}
                # Harness checks infer compatibility from the canonical Vercel project path.
                target = scratch / 'project' / '.agents' / 'skills' / name
                materialize(target, rows, lambda row: client.blob(after['source'], row))
                targets.append(('project/' + name, target))
        for root in local_changes(base.tree, head.tree, args.all):
            left = {p: r for p, r in base.tree.items() if p.startswith(root + '/')}
            right = {p: r for p, r in head.tree.items() if p.startswith(root + '/')}
            # Local evidence uses the same safe immutable old/new GitHub links.
            report['tracked_skills'].append({'path': root, 'files': file_changes(left, right, local_old, local_new)})
            if root + '/SKILL.md' in head.tree:
                target = scratch / 'tracked' / root
                materialize(target, {p[len(root) + 1:]: r for p, r in right.items()}, head.blob)
                targets.append((root, target))
            elif right:
                raise ValueError('Changed skill directory lost its SKILL.md but still contains files')
        for index, (name, target) in enumerate(targets):
            work = scratch / 'runs' / str(index)
            work.mkdir(parents=True)
            report['evaluations'].append({'skill': name, **evaluate(Path(sys.executable), target, work)})
    report['status'] = 'complete' if targets or names or report['tracked_skills'] or report['external_files'] else 'no changed skills'
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', required=True)
    parser.add_argument('--head', required=True)
    parser.add_argument('--repository', required=True)
    parser.add_argument('--head-repository', help='Public fork coordinates for candidate source links')
    parser.add_argument('--all', action='store_true')
    args = parser.parse_args()
    try:
        if (not REPO.fullmatch(args.repository)
                or (args.head_repository and not REPO.fullmatch(args.head_repository))):
            raise ValueError('Invalid local GitHub repository coordinates')
        report = review(args)
        rendered = summary(report)
        emit_evidence(report)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
                output.write(rendered)
        return 0
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        emit_evidence({'status': 'failed', 'error': str(exc)})
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
