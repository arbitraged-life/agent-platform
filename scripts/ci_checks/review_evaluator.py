"""Run the trusted installed evaluator in an isolated, bounded workspace."""
from .process import RunOptions, run
from .review_data import decode
from .review_metrics import validate_report

REPORT_LIMIT = 900 * 1024


def evaluate(python, target, work):
    reports = work / 'reports'
    reports.mkdir()
    home = work / 'home'
    home.mkdir()
    # Do not resolve the interpreter symlink: its venv supplies the trusted evaluator.
    environment = {'PATH': str(python.parent) + ':/usr/bin:/bin', 'HOME': str(home),
                   'TMPDIR': str(work), 'NO_COLOR': '1', 'TERM': 'dumb',
                   'DO_NOT_TRACK': '1', 'DISABLE_TELEMETRY': '1'}
    results = {}
    for kind, args, filename in (
            ('quality', ['quality-check', str(target), '-r', 'json', '-o', str(reports)], 'skillevaluator-quality.json'),
            ('harness', ['harness-check', str(target), '--json', str(reports / 'harness.json')], 'harness.json')):
        result = run([str(python), '-I', '-c', 'from skillevaluator.cli import cli; cli()', *args],
                     RunOptions(cwd=work, env=environment, limit=REPORT_LIMIT, merge_stderr=True))
        path = reports / filename
        if not path.is_file() or path.stat().st_size > REPORT_LIMIT:
            raise ValueError(f'{kind} tool did not produce a complete bounded report: '
                             + result.stdout.decode('utf-8', errors='replace'))
        report = decode(path.read_bytes())
        validate_report(kind, result.returncode, report)
        results[kind] = {'exit_code': result.returncode, 'classification': 'advisory', 'report': report}
    return results
