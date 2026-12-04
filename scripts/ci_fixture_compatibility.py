#!/usr/bin/env python3
"""Compare native routing and benchmark fixture semantics across Node versions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]


def require_hex(value, length):
    if not isinstance(value, str) or not re.fullmatch('[0-9a-f]{' + str(length) + '}', value):
        raise ValueError('Missing or malformed immutable digest')
    return value


def semantic_digest(value):
    encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(encoded).hexdigest()


def normalize(routing_path, benchmark_path, commit):
    require_hex(commit, 40)
    if routing_path.stat().st_size > 1024 * 1024 or benchmark_path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError('Fixture reports exceed size limit')
    routing = json.loads(routing_path.read_text())
    cases = routing.get('results')
    if (not isinstance(cases, list) or not cases or routing.get('total') != len(cases)
            or routing.get('passed') != len(cases) or any(case.get('pass') is not True for case in cases)):
        raise ValueError('Routing fixtures failed or produced incomplete results')
    routes = []
    for case in cases:
        if (not isinstance(case.get('name'), str)
                or not isinstance(case.get('actual', case.get('actual_error')), str)):
            raise ValueError('Routing fixtures omitted semantic results')
        routes.append({'name': case['name'], 'actual': case.get('actual'),
                       'actual_error': case.get('actual_error')})
    xml = ET.parse(benchmark_path).getroot()
    tests = []
    for case in xml.iter('testcase'):
        if (not case.get('name') or any(case.find(status) is not None
                                       for status in ('failure', 'error', 'skipped'))):
            raise ValueError('Benchmark fixtures failed or skipped cases')
        tests.append(case.get('name'))
    if not tests or any(element.tag in {'failure', 'error', 'skipped'} for element in xml.iter()):
        raise ValueError('Benchmark fixtures failed or produced no test cases')
    return {'commit': commit, 'routing_sha256': semantic_digest(routes),
            'benchmark_sha256': semantic_digest(sorted(tests)),
            'routing_cases': len(routes), 'benchmark_cases': len(tests)}


def receipt(raw, commit):
    result = json.loads(raw)
    keys = {'commit', 'routing_sha256', 'benchmark_sha256', 'routing_cases', 'benchmark_cases'}
    if not isinstance(result, dict) or set(result) != keys:
        raise ValueError('Missing or malformed fixture receipt')
    if require_hex(result['commit'], 40) != commit:
        raise ValueError('Fixture engines used different commits')
    for field in ('routing_sha256', 'benchmark_sha256'):
        require_hex(result[field], 64)
    for field in ('routing_cases', 'benchmark_cases'):
        if type(result[field]) is not int or result[field] <= 0:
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
    node = shutil.which('node')
    if node is None:
        raise ValueError('Node executable is required')
    with tempfile.TemporaryDirectory(prefix='node-compatibility-') as tmp:
        directory = Path(tmp)
        routing = directory / 'routing.json'
        benchmark = directory / 'benchmark.xml'
        for arguments, path, timeout in [
            (['evals/routing.mjs'], routing, 15),
            (['--test', '--test-reporter=junit', 'tests/unit/benchmark.test.mjs'], benchmark, 180),
        ]:
            # Never forward arbitrary native output to the Actions command parser.
            # All reports are ephemeral and only semantic digests leave this job.
            with path.open('wb') as output, tempfile.TemporaryFile() as errors:
                completed = subprocess.run([node, *arguments], cwd=ROOT, stdout=output,
                                           stderr=errors, timeout=timeout, check=False)
            if completed.returncode:
                raise ValueError('Native routing or benchmark fixture process failed')
        return normalize(routing, benchmark, commit)


def emit(result, comparison=False):
    serialized = json.dumps(result, sort_keys=True, separators=(',', ':'))
    print(serialized)
    if output := os.environ.get('GITHUB_OUTPUT'):
        with open(output, 'a', encoding='utf-8') as destination:
            destination.write('result=' + serialized + '\n')
    if summary := os.environ.get('GITHUB_STEP_SUMMARY'):
        with open(summary, 'a', encoding='utf-8') as destination:
            destination.write('## Advisory Node fixture ' + ('comparison passed' if comparison else 'receipt') + '\n\n')
            for key, value in sorted(result.items()):
                destination.write(f'- {key}: `{value}`\n')
            destination.write('\nNative deterministic fixtures only; no model calls, dependency install, '
                              'persistent reports, or required PR gate. Timings and engine versions '
                              'are excluded from semantic comparison.\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['run', 'normalize', 'compare'])
    parser.add_argument('--commit', required=True)
    parser.add_argument('--routing', type=Path)
    parser.add_argument('--benchmark', type=Path)
    args = parser.parse_args()
    require_hex(args.commit, 40)
    if args.command == 'compare':
        result = compare(args.commit)
    elif args.command == 'normalize':
        if args.routing is None or args.benchmark is None:
            parser.error('normalize requires --routing and --benchmark')
        result = normalize(args.routing, args.benchmark, args.commit)
    else:
        result = run_fixtures(args.commit)
    emit(result, args.command == 'compare')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError, ET.ParseError, subprocess.TimeoutExpired):
        print('Node compatibility check failed: fixture failure, incomplete receipt, or semantic divergence. '
              'For local diagnostics run node evals/routing.mjs and '
              'node --test tests/unit/benchmark.test.mjs.', file=sys.stderr)
        sys.exit(1)
