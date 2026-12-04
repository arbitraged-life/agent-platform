"""Bounded escaped human summary with immutable source links."""
import html
from urllib.parse import quote

from .review_data import REPO, SHA, SKILL_SUFFIX, safe_path
from .review_metrics import STATUSES

SUMMARY_LIMIT = 128 * 1024


def display(value):
    return html.escape(str(value)).replace('\n', '&#10;').replace('\r', '&#13;')


def source_link(entry, label):
    if not REPO.fullmatch(entry.get('source', '')) or not SHA.fullmatch(entry.get('commit', '')):
        raise ValueError('Unsafe immutable source link')
    path = quote(safe_path(entry['skillPath']), safe='/')
    url = f'https://github.com/{entry["source"]}/blob/{entry["commit"]}/{path}'
    return f'<a href="{html.escape(url, quote=True)}">{display(label)}</a>'


def compare_url(before, after):
    if not before or not after:
        return None
    if before['source'] != after['source']:
        return None
    return f'https://github.com/{after["source"]}/compare/{before["commit"]}...{after["commit"]}'


def lock_row(change):
    before, after = change.get('old_lock'), change.get('new_lock')
    links = [source_link(entry, label) for entry, label in ((before, 'old source'), (after, 'new source')) if entry]
    url = compare_url(before, after)
    if url:
        links.append(f'<a href="{html.escape(url, quote=True)}">upstream diff</a>')
    return (f'<tr><td>{display(change["name"])}</td><td>{display(", ".join(change.get("changes", [])))}</td>'
            f'<td>{" · ".join(links)}</td></tr>')


def tracked_row(change, report):
    links = []
    entrypath = change['path'] + SKILL_SUFFIX
    status = next((f['status'] for f in change['files'] if f['path'] == entrypath), None)
    for repo, commit, label, absent in ((report.get('repository'), report.get('base'), 'old source', 'added'),
                                        (report.get('head_repository'), report.get('head'), 'new source', 'deleted')):
        if status == absent:
            continue
        if repo and commit:
            links.append(source_link({'source': repo, 'commit': commit,
                                      'skillPath': entrypath}, label))
    return f'<tr><td>{display(change["path"])}</td><td>tracked files</td><td>{" · ".join(links)}</td></tr>'


def evaluation_row(evaluation):
    quality = evaluation['quality']['report']['results'][0]['quality']['overall_score']
    block = evaluation['harness']['report']['harness_compatibility']
    statuses = [row['status'] for entries in block.values() for row in entries]
    counts = ' / '.join(str(statuses.count(status)) for status in STATUSES)
    return f'<tr><td>{display(evaluation["skill"])}</td><td>{display(quality)}</td><td>{counts}</td></tr>'


def summary(report):
    changes, tracked, evaluations = (report.get(key, []) for key in ('lock_changes', 'tracked_skills', 'evaluations'))
    contexts = report.get('upstream_context', {})
    files = sum(len(row.get('files', [])) for row in (*changes, *tracked))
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
    rows.extend(lock_row(change) for change in changes)
    rows.extend(tracked_row(change, report) for change in tracked)
    rows.append('</table><table><tr><th>Evaluated skill</th><th>Quality (advisory)</th>'
                '<th>Harnesses: loads / degraded / not loaded (advisory)</th></tr>')
    rows.extend(evaluation_row(evaluation) for evaluation in evaluations)
    rows.append('</table>')
    rendered = '\n'.join(rows) + '\n'
    if len(rendered.encode()) > SUMMARY_LIMIT:
        raise ValueError('Human summary exceeds bound; review is incomplete')
    return rendered
