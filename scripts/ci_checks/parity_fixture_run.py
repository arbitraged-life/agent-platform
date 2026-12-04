"""Bounded fixture execution and cross-engine receipt comparison."""
import json
import os
from pathlib import Path
import tempfile
from .parity_common import require_hex, require_object
from .parity_fixtures import normalize
from .process import RunOptions, run, tool


ROOT = Path(__file__).resolve().parents[2]


def receipt(raw, commit):
    result = require_object(json.loads(raw), 'Missing or malformed fixture receipt')
    keys = {'commit', 'routing_sha256', 'benchmark_sha256', 'routing_cases', 'benchmark_cases'}
    if set(result) != keys:
        raise ValueError('Missing or malformed fixture receipt')
    if require_hex(result['commit'], 40) != commit:
        raise ValueError('Fixture engines used different commits')
    for field in ('routing_sha256', 'benchmark_sha256'):
        require_hex(result[field], 64)
    for field in ('routing_cases', 'benchmark_cases'):
        if type(result[field]) is not int:
            raise ValueError('Fixture receipt has no cases')
        if result[field] <= 0:
            raise ValueError('Fixture receipt has no cases')
    return result


def compare(commit):
    require_hex(commit, 40)
    left = receipt(os.environ.get('LEFT_RESULT', ''), commit)
    right = receipt(os.environ.get('RIGHT_RESULT', ''), commit)
    if left != right:
        raise ValueError('Node routing or benchmark fixture semantics diverged')
    return left


def run_fixtures(commit):
    require_hex(commit, 40)
    node = tool('node')
    reporter = Path(__file__).with_name('parity_reporter.mjs')
    with tempfile.TemporaryDirectory(prefix='node-compatibility-') as tmp:
        directory = Path(tmp)
        routing = directory / 'routing.json'
        benchmark = directory / 'benchmark.json'
        for arguments, path, timeout, limit in [
            (['evals/routing.mjs'], routing, 15, 1024 * 1024),
            (['--test', '--test-reporter=' + str(reporter), 'tests/unit/benchmark.test.mjs'],
             benchmark, 180, 4 * 1024 * 1024),
        ]:
            # Native output is bounded and never forwarded to the Actions parser.
            completed = run([node, *arguments], RunOptions(cwd=ROOT, timeout=timeout, limit=limit))
            if completed.returncode:
                raise ValueError('Native routing or benchmark fixture process failed')
            path.write_bytes(completed.stdout)
        return normalize(routing, benchmark, commit)
