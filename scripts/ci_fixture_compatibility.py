#!/usr/bin/env python3
"""Compare native routing and benchmark fixture semantics across Node versions."""
import argparse
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_checks.parity_common import require_hex
from ci_checks.parity_fixture_run import compare, run_fixtures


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
    parser.add_argument('command', choices=['run', 'compare'])
    parser.add_argument('--commit', required=True)
    args = parser.parse_args()
    require_hex(args.commit, 40)
    if args.command == 'compare':
        result = compare(args.commit)
    else:
        result = run_fixtures(args.commit)
    emit(result, args.command == 'compare')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError):
        print('Node compatibility check failed: fixture failure, incomplete receipt, or semantic divergence. '
              'For local diagnostics run node evals/routing.mjs and '
              'node --test tests/unit/benchmark.test.mjs.', file=sys.stderr)
        sys.exit(1)
