import importlib.util
from pathlib import Path
import unittest


SPEC = importlib.util.spec_from_file_location('skill_smoke', Path(__file__).resolve().parents[1] / 'scripts/skill_smoke.py')
smoke = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(smoke)


class SkillSmokeTests(unittest.TestCase):
    def test_only_the_reviewed_project_source_and_first_positive_case_can_run(self):
        sha = 'a' * 40
        entry = {'source': 'NVIDIA/SkillEvaluator', 'sourceType': 'github', 'skillPath': 'skills/skillevaluator/SKILL.md',
                 'ref': sha, 'commit': sha, 'computedHash': 'b' * 64}
        case = {'id': 'skillevaluator-001-explicit-keyless', 'expected_skill': 'skillevaluator'}
        def check(row, cases, revision=sha):
            smoke.check_case({'version': 2, 'skills': {'skillevaluator': row}}, revision,
                             {'skill_name': 'skillevaluator', 'evals': cases})
        check(entry, [case])
        for row, cases, revision in (({**entry, 'source': 'another/SkillEvaluator'}, [case], sha),
                                     (entry, [case], 'c' * 40), (entry, [{**case, 'expected_skill': None}], sha),
                                     (entry, [{'id': 'another-case'}, case], sha)):
            with self.subTest(row=row, cases=cases), self.assertRaises(ValueError):
                check(row, cases, revision)

    def test_paired_score_needs_two_scored_attempts_and_observed_activation(self):
        run = {'verdict': 'pass', 'execution_status': 'succeeded', 'skill_name': 'skillevaluator',
               'mode': 'both', 'agents_run': ['codex'], 'expected_attempts': 2, 'scored_attempts': 2,
               'skill_activation': {'status': 'activated'}, 'overall_lift': 0.0}
        self.assertEqual(smoke.receipt(run), ('PASS; paired lift +0.0000', True))
        self.assertEqual(smoke.receipt({**run, 'verdict': 'fail', 'overall_lift': -0.25}), ('FAIL; paired lift -0.2500', False))
        for override in ({'overall_lift': None}, {'overall_lift': float('nan')}, {'scored_attempts': 1},
                         {'overall_lift': 10**1000}, {'overall_lift': True}, {'skill_activation': 'unverified'},
                         {'skill_activation': {'status': 'never_activated'}}, {'mode': 'with_skill_only'},
                         {'execution_status': 'failed'}, {'agents_run': ['different-agent']},
                         {'verdict': 'private result text'}):
            with self.subTest(override=override):
                text, usable = smoke.receipt({**run, **override})
                self.assertFalse(usable)
                self.assertIn('NO SCORE', text)
                self.assertNotIn('private result text', text)

    def test_dispatcher_cannot_approve_own_model_trial(self):
        rule = {'type': 'required_reviewers', 'prevent_self_review': True, 'reviewers': [{'type': 'Team'}]}
        self.assertTrue(smoke.approval_protected({'protection_rules': [rule]}))
        for rules in ([], [{**rule, 'prevent_self_review': False}], [{**rule, 'reviewers': []}], [{'type': 'wait_timer'}]):
            with self.subTest(rules=rules):
                self.assertFalse(smoke.approval_protected({'protection_rules': rules}))
        review = {'state': 'approved', 'user': {'login': 'reviewer'}, 'environments': [{'name': 'skill-eval-smoke'}]}
        self.assertTrue(smoke.independently_approved([review], 'dispatcher'))
        for row in ({**review, 'user': {'login': 'DISPATCHER'}}, {**review, 'state': 'rejected'},
                    {**review, 'environments': [{'name': 'other'}]}):
            self.assertFalse(smoke.independently_approved([row], 'dispatcher'))
