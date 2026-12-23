"""Select the reviewed Tier 3 smoke and publish only its canonical, numeric outcome."""
import argparse
import json
import os
from pathlib import Path
import re
import sys


ROOT = Path(__file__).resolve().parents[1]
UPSTREAM_SKILL = ROOT / 'upstream/skills/skillevaluator'
SKILL = 'skillevaluator'
CASE = 'skillevaluator-001-explicit-keyless'


def check_case(lock, revision, dataset):
    entry = lock['skills'][SKILL]
    if (lock['version'] != 2 or not re.fullmatch(r'[a-f0-9]{40}', revision) or
            (entry['sourceType'], entry['source'], entry['skillPath'], entry['ref'], entry['commit']) !=
            ('github', 'NVIDIA/SkillEvaluator', 'skills/skillevaluator/SKILL.md', revision, revision)):
        raise ValueError('The project lock and reviewed NVIDIA evaluation revision must agree')
    cases = dataset['evals']
    if not (dataset['skill_name'] == SKILL and cases and cases[0].get('id') == CASE and cases[0].get('expected_skill') == SKILL):
        raise ValueError('The first upstream case is not the reviewed positive smoke; do not dispatch')


def approval_protected(environment):
    return any(r.get('type') == 'required_reviewers' and r.get('prevent_self_review') is True and r.get('reviewers')
               for r in environment.get('protection_rules', []))


def independently_approved(history, actor):
    return any(r.get('state') == 'approved' and (login := r.get('user', {}).get('login')) and
               login.casefold() != actor.casefold() and any(e.get('name') == 'skill-eval-smoke' for e in r.get('environments', []))
               for r in history)


def completed_pair(summary):
    required = {'execution_status': 'succeeded', 'skill_name': SKILL, 'agents_run': ['codex'],
                'mode': 'both', 'expected_attempts': 2, 'scored_attempts': 2}
    activation = summary.get('skill_activation')
    return (isinstance(activation, dict) and activation.get('status') == 'activated'
            and all(summary.get(key) == value for key, value in required.items()))


def receipt(summary):
    verdict = summary.get('verdict')
    known = verdict in ('pass', 'fail', 'neutral', 'inconclusive', 'incomplete')
    status = verdict.upper() if known else 'INCOMPLETE'
    lift = summary.get('overall_lift')
    measured = type(lift) in (int, float) and -1 <= lift <= 1
    if verdict not in ('pass', 'neutral', 'fail') or not completed_pair(summary) or not measured:
        return f'{status if status != "PASS" else "INCOMPLETE"}; NO SCORE (requires a complete, activated pair)', False
    return f'{status}; paired lift {lift:+.4f}', verdict == 'pass'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    plan = commands.add_parser('plan')
    plan.add_argument('revision')
    commands.add_parser('reviewers')
    commands.add_parser('approved').add_argument('actor')
    commands.add_parser('report')
    args = parser.parse_args()
    if args.command == 'plan':
        check_case(json.loads((ROOT / 'skills-lock.json').read_bytes()), args.revision,
                   json.loads((UPSTREAM_SKILL / 'evals/evals.json').read_bytes()))
        print(f'Reviewed smoke: `{CASE}` at `{args.revision}`. One case, one agent, one attempt with and without the skill (two trials), plus judging. Not publication evidence.')
        return 0
    if args.command == 'reviewers':
        if not approval_protected(json.load(sys.stdin)):
            raise SystemExit('The skill-eval-smoke environment needs required reviewers and Prevent self-review')
        return 0
    if args.command == 'approved':
        if not independently_approved(json.load(sys.stdin), args.actor):
            raise SystemExit('No independent approval on this run for skill-eval-smoke; refusing provider access')
        return 0
    # Never glob into trial directories or the upstream latest-run alias.
    results = Path(os.environ['RUNNER_TEMP']) / 'paired-results'
    runs = [p.parent for p in results.glob('*/result.json') if p.is_file() and not p.parent.is_symlink()]
    if len(runs) != 1:
        raise SystemExit('NO SCORE: expected one native run receipt')
    from skillevaluator.evaluation.tier3_report import agent_eval_result_from_directory
    result = agent_eval_result_from_directory(UPSTREAM_SKILL, runs[0], env_mode='docker', use_llm_judge=False)
    text, passed = receipt(result.metadata['agent_eval']['summary'] if result else {})
    print(f'SkillEvaluator smoke: {text}. One case, not publication evidence.')
    return 0 if passed else 1


if __name__ == '__main__':
    raise SystemExit(main())
