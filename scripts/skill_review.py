#!/usr/bin/env python3
"""Trusted-base, data-only lock review and reduced keyless static evaluation."""
import argparse
import os
from pathlib import Path
import sys
import tempfile

# -I deliberately excludes the checkout from sys.path; only trusted siblings belong here.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from ci_checks.review_data import REPO
from ci_checks.review_evaluator import evaluate
from ci_checks.review_local import Local
from ci_checks.review_locked import LockedSkills
from ci_checks.review_log import emit_evidence
from ci_checks.review_summary import summary
from ci_checks.review_tracked import collect_external, collect_tracked


def review(args):
    trusted = Path(__file__).resolve().parents[1]
    base, head = Local(trusted, args.base), Local(trusted.parent / 'candidate', args.head)
    old, new = base.lock(), head.lock()
    report = {'base': args.base, 'head': args.head, 'base_lock_missing': 'skills-lock.json' not in base.tree,
              'repository': args.repository, 'head_repository': args.head_repository or args.repository,
              'lock_changes': [], 'tracked_skills': [], 'evaluations': [], 'upstream_context': {},
              'limits': 'Reduced quality/harness only; no security certification, scanners, models or runtime execution.'}
    report['external_files'] = collect_external(base, head, args)
    with tempfile.TemporaryDirectory(prefix='skill-review-') as tmp:
        scratch = Path(tmp)
        targets = LockedSkills(report, scratch).targets(old, new, args.all)
        targets.extend(collect_tracked(base, head, args, report, scratch))
        for index, (name, target) in enumerate(targets):
            work = scratch / 'runs' / str(index)
            work.mkdir(parents=True)
            report['evaluations'].append({'skill': name, **evaluate(Path(sys.executable), target, work)})
    changed = any(report[key] for key in ('lock_changes', 'tracked_skills', 'external_files'))
    report['status'] = 'complete' if changed else 'no changed skills'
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
        if not REPO.fullmatch(args.repository):
            raise ValueError('Invalid local GitHub repository coordinates')
        if args.head_repository and not REPO.fullmatch(args.head_repository):
            raise ValueError('Invalid local GitHub repository coordinates')
        report = review(args)
        rendered = summary(report)
        emit_evidence(report)
        if os.environ.get('GITHUB_STEP_SUMMARY'):
            with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as output:
                output.write(rendered)
        return 0
    except (ValueError, KeyError, TypeError, OSError) as exc:
        emit_evidence({'status': 'failed', 'error': str(exc)})
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
