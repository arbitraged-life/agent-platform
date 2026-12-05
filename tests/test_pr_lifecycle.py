"""Behavioral tests for the fail-closed PR lifecycle, without credentials/network."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
# qlty-ignore(bandit:B404): Only the trusted lifecycle transport is exercised with isolated process fixtures.
import subprocess
import sys
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "pr_lifecycle", Path(__file__).resolve().parents[1] / "scripts/pr/lifecycle.py")
lifecycle = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(lifecycle)
REPO = "example/project"
HEAD = "a" * 40
BASE = "b" * 40


class GitHub:
    """Stateful API fixture: reads observe mutations and races, not canned gate answers."""

    def __init__(self):
        self.repository = {"full_name": REPO, "default_branch": "main", "node_id": "REPO_node",
                           "allow_squash_merge": True, "allow_merge_commit": True}
        self.classic_reviews = None
        self.base_sha = BASE
        self.pr = {"number": 7, "node_id": "PR_node", "title": "fix: safe lifecycle",
                   "html_url": "https://github.com/example/project/pull/7",
                   "head": {"sha": HEAD, "ref": "repair", "repo": {"full_name": REPO}},
                   "base": {"sha": BASE, "ref": "main", "repo": {"full_name": REPO}},
                   "user": {"login": "trusted"}, "draft": False, "state": "open",
                   "mergeable": True, "labels": [], "auto_merge": None,
                   "changed_files": 2, "merged": False}
        self.open_prs = None
        self.rules = [{"type": "required_status_checks", "parameters": {
            "strict_required_status_checks_policy": True,
            "required_status_checks": [{"context": "validate", "integration_id": 15368},
                                       {"context": "Mergify Merge Protections", "integration_id": 10562}]}}]
        self.runs = [{"id": 1, "name": "validate", "head_sha": HEAD,
                      "app": {"id": 15368}, "status": "completed", "conclusion": "success"},
                     {"id": 2, "name": "Mergify Merge Protections", "head_sha": HEAD,
                      "app": {"id": 10562}, "status": "completed", "conclusion": "success"}]
        self.statuses = []
        self.files = [{"filename": "src/a.py"}, {"filename": "tests/test_a.py"}]
        self.reviews = []
        self.threads = []
        self.classic = None
        self.review_decision = None
        self.compare = {"status": "ahead", "behind_by": 0, "base_commit": {"sha": BASE}}
        self.calls = []
        self.reads = 0
        self.race = None
        self.deny = None
        self.merge_expected = None
        self.proof_bad = False
        self.on_read = None
        self.merge_race = False
        self.workflow_blobs = {BASE: "c" * 40, HEAD: "c" * 40}
        self.ci = {"id": 42, "run_attempt": 1, "head_sha": HEAD, "event": "pull_request",
                   "head_repository": {"full_name": REPO}, "path": lifecycle.CI_WORKFLOW,
                   "status": "completed", "conclusion": "success"}
        self.ci_runs = [self.ci]
        self.ci_jobs = [{"name": "validate", "head_sha": HEAD, "status": "completed",
                         "conclusion": "success", "runner_group_id": 0,
                         "runner_group_name": "GitHub Actions", "labels": ["ubuntu-24.04"]}]
        self.ci_race = False
        self.ref_race = False
        self.published_entries = None
        self.published_head = None
        self.stale_published_pr = False
        self.mutations = []
        self.retry_run = dict(self.ci, id=88, head_branch="repair", pull_requests=[{"number": 7}],
                              conclusion="failure")
        self.retry_job = {"run_id": 88, "head_sha": HEAD, "status": "completed", "conclusion": "failure"}
        self.delivery = {"id": 9007199254740993, "event": "pull_request", "request": {"payload": {
            "repository": {"full_name": REPO}, "number": 7, "pull_request": copy.deepcopy(self.pr)}}}
        self.discussion = {"id": "THREAD_node", "isResolved": False, "isOutdated": False,
                           "pullRequest": {"number": 7, "repository": {"nameWithOwner": REPO}},
                           "comments": {"nodes": [{"id": "COMMENT_node"}]}}
        roots = [
            {"path": ".github", "mode": "040000", "type": "tree", "sha": "1" * 40},
            {"path": "scripts", "mode": "040000", "type": "tree", "sha": "2" * 40},
            {"path": ".mergify.yml", "mode": "100644", "type": "blob", "sha": "3" * 40},
            {"path": "AGENTS.md", "mode": "100644", "type": "blob", "sha": "4" * 40},
            {"path": "SECURITY.md", "mode": "100644", "type": "blob", "sha": "5" * 40},
        ]
        self.trees = {}
        for sha, nodes in (
            ("d" * 40, roots), ("e" * 40, roots),
            ("1" * 40, [
                {"path": "workflows", "mode": "040000", "type": "tree", "sha": "6" * 40},
                {"path": "actions", "mode": "040000", "type": "tree", "sha": "7" * 40},
            ]),
            ("2" * 40, [{"path": "pr", "mode": "040000", "type": "tree", "sha": "8" * 40}]),
        ):
            self.trees[sha] = {"sha": sha, "tree": copy.deepcopy(nodes), "truncated": False}

    def api(self, path, method="GET", fields=None):
        self.calls.append((method, path, fields))
        if self.deny and self.deny in path:
            raise lifecycle.Refusal("GitHub API denied")
        root = f"repos/{REPO}"
        if path == root + "/pulls/7/update-branch" and method == "PUT":
            if fields["expected_head_sha"] != self.pr["head"]["sha"]:
                raise lifecycle.Refusal("GitHub expected head mismatch")
            self.pr["head"]["sha"] = "c" * 40
            self.mutations.append(("update_branch", HEAD))
            return {"message": "Updating pull request branch."}
        if path == root + "/actions/runs/88":
            return copy.deepcopy(self.retry_run)
        if path == root + "/actions/jobs/89":
            return copy.deepcopy(self.retry_job)
        if path == root + "/hooks/9/deliveries/9007199254740993":
            return copy.deepcopy(self.delivery)
        retries = {root + "/actions/runs/88/rerun": "workflow_rerun",
                   root + "/actions/jobs/89/rerun": "job_rerun",
                   root + "/hooks/9/deliveries/9007199254740993/attempts": "webhook_redelivery"}
        if method == "POST" and path in retries:
            self.mutations.append((retries[path], HEAD))
            return None
        if path == root:
            return copy.deepcopy(self.repository)
        if path == root + "/pulls/7":
            self.reads += 1
            if self.race and self.reads >= 2:
                self.pr[self.race]["sha"] = "c" * 40
                if self.race == "base":
                    self.base_sha = "c" * 40
            if self.on_read:
                self.on_read(self)
            return copy.deepcopy(self.pr)
        if path == root + "/git/ref/heads/main":
            return {"object": {"sha": self.base_sha}}
        if path == root + "/branches/main/protection":
            return {"required_pull_request_reviews": copy.deepcopy(self.classic_reviews)}
        if path.startswith(root + "/pulls?state=open"):
            pulls = [self.pr] if self.open_prs is None else self.open_prs
            size = int(path.split("per_page=")[1].split("&")[0])
            page = int(path.rsplit("&page=", 1)[1])
            return copy.deepcopy(pulls[(page - 1) * size:page * size])
        if path.startswith(root + "/commits/" + HEAD + "/pulls?"):
            return copy.deepcopy(getattr(self, "associated_pulls", [self.pr]))
        if path.startswith(root + "/rules/branches/"):
            size = int(path.split("per_page=")[1].split("&")[0]) if "per_page=" in path else 30
            page = int(path.rsplit("&page=", 1)[1]) if "&page=" in path else 1
            return copy.deepcopy(self.rules[(page - 1) * size:page * size])
        if path.startswith(root + "/pulls/7/files?"):
            return copy.deepcopy(self.files)
        if path.startswith(root + "/pulls/7/reviews?"):
            return copy.deepcopy(self.reviews)
        if path.startswith(root + "/commits/" + HEAD + "/check-runs?"):
            return {"total_count": len(self.runs), "check_runs": copy.deepcopy(self.runs)}
        if path.startswith(root + "/commits/" + HEAD + "/statuses?"):
            return copy.deepcopy(self.statuses)
        if path.startswith(root + "/compare/"):
            return copy.deepcopy(self.compare)
        if path == root + "/git/ref/heads/repair":
            return {"object": {"sha": self.published_head or self.pr["head"]["sha"]}}
        if path.startswith(root + "/contents/" + lifecycle.CI_WORKFLOW + "?ref="):
            return {"type": "file", "sha": self.workflow_blobs[path.rsplit("=", 1)[1]]}
        if path.startswith(root + "/actions/runs?"):
            return {"workflow_runs": copy.deepcopy(self.ci_runs)}
        if path.startswith(root + "/actions/runs/42/attempts/"):
            return {"jobs": copy.deepcopy(self.ci_jobs)}
        if path == root + "/actions/runs/42":
            if self.ci_race:
                self.ci["run_attempt"] += 1
            return copy.deepcopy(self.ci)
        if path == root + "/git/commits/" + HEAD:
            return {"sha": HEAD, "tree": {"sha": "d" * 40}}
        if path.startswith(root + "/git/trees/") and method == "GET":
            return copy.deepcopy(self.trees[path.rsplit("/", 1)[1]])
        if path == root + "/git/trees" and method == "POST":
            self.published_entries = copy.deepcopy(fields["tree"])
            return {"sha": "e" * 40}
        if path == root + "/git/commits" and method == "POST":
            self.asserted_parent = fields["parents"]
            return {"sha": "f" * 40}
        if path == root + "/pulls/7/merge" and method == "PUT":
            if self.merge_race:
                self.pr["head"]["sha"] = "f" * 40
            if fields["sha"] != self.pr["head"]["sha"]:
                raise lifecycle.Refusal("GitHub SHA mismatch")
            self.merge_expected = fields
            self.pr.update(merged=True, state="closed")
            if self.proof_bad:
                self.pr["head"]["sha"] = "d" * 40
            return {"merged": True, "sha": "e" * 40}
        raise AssertionError(f"Unexpected API request {method} {path}")

    def graphql(self, query, variables):
        self.calls.append(("GRAPHQL", query, variables))
        if "query Discussion" in query:
            thread = copy.deepcopy(self.discussion)
            thread["comments"]["nodes"] = [{"id": thread["comments"]["nodes"][-1]["id"]}]
            return {"node": thread}
        if "mutation Reply" in query:
            comment = {"id": "COMMENT_reply", "body": variables["body"]}
            self.discussion["comments"]["nodes"].append(comment)
            self.mutations.append(("reply", variables["body"]))
            return {"addPullRequestReviewThreadReply": {"comment": {"id": comment["id"]}}}
        if "mutation Resolve" in query:
            self.discussion["isResolved"] = True
            self.mutations.append(("resolve", self.discussion["id"]))
            return {"resolveReviewThread": {"thread": {
                "id": self.discussion["id"], "isResolved": self.discussion["isResolved"]}}}
        if "updateRefs" in query:
            update = variables["input"]["refUpdates"][0]
            if self.ref_race:
                self.pr["head"]["sha"] = "0" * 40
            if update["beforeOid"] != self.pr["head"]["sha"] or update["force"] is not False:
                raise lifecycle.Refusal("GitHub beforeOid mismatch")
            self.published_head = update["afterOid"]
            if not self.stale_published_pr:
                self.pr["head"]["sha"] = update["afterOid"]
            return {"updateRefs": {"clientMutationId": None}}
        return {"repository": {
            "squashMergeAllowed": self.repository.get("allow_squash_merge", True),
            "mergeCommitAllowed": self.repository.get("allow_merge_commit", True),
            "defaultBranchRef": {
                "name": "main", "target": {"oid": self.base_sha},
                "branchProtectionRule": copy.deepcopy(self.classic)},
            "pullRequest": {"id": "PR_node", "reviewDecision": self.review_decision,
                            "reviewThreads": {"nodes": copy.deepcopy(self.threads),
                                              "pageInfo": {"hasNextPage": False, "endCursor": None}}}}}


def receipt():
    return {"schema_version": 3, "repository": REPO, "number": 7, "head": HEAD,
            "base": BASE, "repair_thread_id": "repair",
            "reviews": [{"kind": kind, "reviewer_thread_id": kind, "complete": True,
                         "head": HEAD, "base": BASE,
                         "reviewed_files": ["src/a.py", "tests/test_a.py"], "findings": [],
                         "summary": "Reviewed the entire diff and invariants."}
                        for kind in ("correctness", "security")],
            "verification": {"run_id": 42, "run_attempt": 1}}


class LifecycleTests(unittest.TestCase):
    def inspect(self, github):
        return lifecycle.inspect_pr(github, REPO, 7, "trusted")

    def transition(self, github, evidence=None):
        return lifecycle.transition(github, REPO, 7, "trusted", HEAD, BASE,
                                    receipt() if evidence is None else evidence)

    def assert_blocked(self, github, text):
        result = self.inspect(github)
        self.assertFalse(result["eligible"])
        self.assertIn(text, " ".join(result["blockers"]))

    def test_inspect_and_exact_head_merge(self):
        github = GitHub()
        snapshot = self.inspect(github)
        self.assertTrue(snapshot["eligible"])
        self.assertEqual(snapshot["files"], ["src/a.py", "tests/test_a.py"])
        result = self.transition(github)
        self.assertTrue(result["merged"])
        self.assertEqual(github.merge_expected, {"sha": HEAD, "merge_method": "squash"})
        self.assertGreaterEqual(github.reads, 4)

    def test_cached_pr_base_does_not_replace_current_branch_tip(self):
        github = GitHub()
        github.pr["base"]["sha"] = "0" * 40
        self.assertEqual(self.inspect(github)["base"], BASE)
        self.assertTrue(self.transition(github)["merged"])

    def test_hosted_intake_correlates_external_checks_without_trusting_event_pr_numbers(self):
        github = GitHub()
        others = [copy.deepcopy(github.pr) for _ in range(4)]
        for number, pr in enumerate(others, 8):
            pr["number"] = number
        others[0]["head"]["sha"] = "d" * 40
        others[1]["user"]["login"] = "other"
        others[2]["head"]["repo"] = None
        others[3]["state"] = "closed"
        github.associated_pulls = [*others, github.pr]
        result = lifecycle.hosted_intake(github, REPO, "trusted", HEAD)
        self.assertEqual(result["observations"], [{
            "number": 7, "head": HEAD, "base": BASE, "disposition": "await_independent_review",
            "dispatch_blockers": [], "unresolved_discussions": 0,
        }])
        github.associated_pulls = others
        self.assertEqual(lifecycle.hosted_intake(github, REPO, "trusted", HEAD)["observations"], [])
        self.assertEqual(github.mutations, [])

    def test_hosted_intake_never_turns_holds_or_missing_checks_into_repair_requests(self):
        for change, disposition in (
            (lambda g: g.pr.update(draft=True), "withheld"),
            (lambda g: g.pr.update(labels=[{"name": "sdlc:hold"}]), "withheld"),
            (lambda g: g.runs[0].update(status="in_progress", conclusion=None), "await_checks"),
            (lambda g: g.runs.pop(), "inspect_gates"),
            (lambda g: g.threads.append({"id": "discussion", "isResolved": False}), "inspect_discussions"),
        ):
            with self.subTest(disposition=disposition):
                github = GitHub()
                change(github)
                observed = lifecycle.hosted_intake(github, REPO, "trusted", HEAD, 7)["observations"][0]
                self.assertEqual(observed["disposition"], disposition)
                self.assertEqual(github.mutations, [])

    def test_read_only_merge_settings_are_explicit_and_must_agree_across_apis(self):
        github = GitHub()
        del github.repository["allow_squash_merge"], github.repository["allow_merge_commit"]
        self.assertEqual(lifecycle.hosted_intake(github, REPO, "trusted", HEAD, 7)["observations"][0]
                         ["disposition"], "await_independent_review")
        graph = github.graphql
        def no_merge(query, variables):
            result = graph(query, variables)
            result["repository"].update(squashMergeAllowed=False, mergeCommitAllowed=False)
            return result
        github.graphql = no_merge
        self.assertEqual(lifecycle.hosted_intake(github, REPO, "trusted", HEAD, 7)["observations"][0]
                         ["disposition"], "inspect_gates")
        github.repository["allow_merge_commit"] = True
        with self.assertRaisesRegex(lifecycle.Refusal, "inconsistent"):
            self.transition(github)
        self.assertEqual(github.mutations, [])

    def test_hosted_intake_discards_delayed_events_and_refuses_unreadable_policy(self):
        github = GitHub()
        observed = lifecycle.hosted_intake(github, REPO, "trusted", "d" * 40, 7)["observations"]
        self.assertEqual(observed, [{"number": 7, "disposition": "superseded"}])
        for revision in ("head", "base"):
            moving = GitHub()
            moving.race = revision
            with self.subTest(revision=revision):
                self.assertEqual(lifecycle.hosted_intake(moving, REPO, "trusted", HEAD, 7)["observations"],
                                 [{"number": 7, "disposition": "superseded"}])
                self.assertEqual(moving.mutations, [])
        github.deny = "/rules/branches/"
        with self.assertRaises(lifecycle.Refusal):
            lifecycle.hosted_intake(github, REPO, "trusted", HEAD, 7)
        with self.assertRaises(lifecycle.Refusal):
            lifecycle.hosted_intake(github, REPO, "trusted", "main", 7)

    def test_hosted_intake_discards_same_head_scope_changes(self):
        for change in (
            lambda pr: pr.update(draft=True),
            lambda pr: pr.update(labels=[{"name": "sdlc:hold"}]),
            lambda pr: pr.update(state="closed"),
            lambda pr: pr["base"].update(ref="release"),
            lambda pr: pr["base"]["repo"].update(full_name="example/elsewhere"),
            lambda pr: pr["user"].update(login="other"),
            lambda pr: pr["head"].update(repo=None),
        ):
            github = GitHub()
            github.on_read = lambda g, change=change: change(g.pr) if g.reads == 2 else None
            self.assertEqual(lifecycle.hosted_intake(github, REPO, "trusted", HEAD, 7)["observations"],
                             [{"number": 7, "disposition": "superseded"}])
            self.assertEqual(github.mutations, [])

    def test_identity_fork_hold_and_base(self):
        for mutation, expected in (
            (lambda g: g.pr["user"].update(login="stranger"), "author"),
            (lambda g: g.pr["head"]["repo"].update(full_name="fork/project"), "fork"),
            (lambda g: g.pr.update(labels=[{"name": "sdlc:hold"}]), "hold"),
            (lambda g: g.pr.update(labels=[{"name": "review-remediation:hold"}]), "hold"),
            (lambda g: g.pr.update(labels=[{"name": "do-not-merge"}]), "hold"),
            (lambda g: g.pr["base"].update(ref="release"), "base"),
            (lambda g: g.repository.update(default_branch="release"), "main"),
            (lambda g: g.pr.update(state="closed"), "open"),
            (lambda g: g.pr.update(mergeable=None), "mergeable"),
            (lambda g: g.compare.update(behind_by=1), "behind"),
        ):
            with self.subTest(expected=expected):
                github = GitHub()
                mutation(github)
                self.assert_blocked(github, expected)

    def test_required_check_states_and_app_provenance(self):
        for mutation in (
            lambda g: g.runs.pop(),
            lambda g: g.runs[1].update(status="in_progress", conclusion=None),
            lambda g: g.runs[1]["app"].update(id=999),
            lambda g: g.runs[1].update(conclusion="neutral"),
            lambda g: g.runs[1].update(head_sha="f" * 40),
            lambda g: g.runs.append(dict(g.runs[1], id=3, conclusion="failure")),
        ):
            github = GitHub()
            mutation(github)
            self.assert_blocked(github, "check")

    def test_missing_strict_protection_cannot_accept_a_base_race(self):
        github = GitHub()
        github.rules[0]["parameters"]["strict_required_status_checks_policy"] = False
        with self.assertRaises(lifecycle.Refusal):
            self.transition(github)
        self.assertFalse(github.pr["merged"])

    def test_later_status_does_not_impersonate_required_app(self):
        github = GitHub()
        github.runs.pop()
        github.statuses = [{"id": 99, "context": "Mergify Merge Protections", "state": "success"}]
        self.assert_blocked(github, "check")

    def test_classic_rules_are_combined_and_unknown_rules_refuse(self):
        github = GitHub()
        github.classic = {"requiresStatusChecks": True,
                          "requiredStatusChecks": [{"context": "classic", "app": {"databaseId": 42}}],
                          "requiresApprovingReviews": False, "requiresCommitSignatures": False}
        self.assert_blocked(github, "classic")
        github = GitHub()
        github.rules.append({"type": "required_deployments", "parameters": {"required_deployment_environments": ["production"]}})
        self.assert_blocked(github, "unsupported")
        github = GitHub()
        github.rules = []
        self.assert_blocked(github, "rules")

    def test_changed_reviews_and_outdated_unresolved_threads(self):
        github = GitHub()
        github.reviews = [{"id": 1, "user": {"login": "reviewer"}, "state": "APPROVED"},
                          {"id": 2, "user": {"login": "reviewer"}, "state": "CHANGES_REQUESTED"},
                          {"id": 3, "user": {"login": "reviewer"}, "state": "COMMENTED"}]
        self.assert_blocked(github, "review")
        self.assertFalse(self.inspect(github)["dispatchable"])
        proposal = {"message": "fix: candidate", "changes": [
            {"path": "src/a.py", "content": "updated = True\n", "mode": "100644"}]}
        with self.assertRaisesRegex(lifecycle.Refusal, "scope is not authorized"):
            lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
        self.assertIsNone(github.published_entries)
        github.reviews.append({"id": 4, "user": {"login": "reviewer"}, "state": "APPROVED"})
        self.assertTrue(self.inspect(github)["eligible"])
        self.assertTrue(self.inspect(github)["dispatchable"])
        github.threads = [{"id": "thread", "isResolved": False, "isOutdated": True}]
        self.assert_blocked(github, "unresolved")
        github.threads[0]["isResolved"] = True
        self.assertTrue(self.inspect(github)["eligible"])

    def test_rule_required_approvals_are_not_replaced_by_receipts(self):
        github = GitHub()
        github.rules.append({"type": "pull_request", "parameters": {
            "required_approving_review_count": 1, "require_code_owner_review": True}})
        self.assert_blocked(github, "approval")
        github.reviews = [{"id": 1, "user": {"login": "reviewer"}, "state": "APPROVED", "commit_id": HEAD}]
        github.review_decision = "APPROVED"
        self.assertTrue(self.inspect(github)["eligible"])

    def test_classic_last_push_approval_is_read_from_rest(self):
        github = GitHub()
        github.classic = {"requiresApprovingReviews": False}
        github.classic_reviews = {"require_last_push_approval": True}
        with self.assertRaises(lifecycle.Refusal):
            self.transition(github)
        self.assertIsNone(github.merge_expected)
        github.review_decision = "APPROVED"
        self.assertTrue(self.transition(github)["merged"])

    def test_unreadable_classic_approval_policy_refuses_merge(self):
        for policy in ([], False, {"require_last_push_approval": "true"}):
            with self.subTest(policy=policy):
                github = GitHub()
                github.classic = {}
                github.classic_reviews = policy
                with self.assertRaises(lifecycle.Refusal):
                    self.transition(github)
                self.assertIsNone(github.merge_expected)
        github = GitHub()
        github.classic = {}
        github.deny = "/branches/main/protection"
        with self.assertRaises(lifecycle.Refusal):
            self.transition(github)
        self.assertIsNone(github.merge_expected)

    def test_nondefault_pr_does_not_abort_scan_when_main_has_classic_protection(self):
        github = GitHub()
        github.classic = {"requiresApprovingReviews": False}
        github.pr["base"]["ref"] = "release"
        result = lifecycle.scan_prs(github, REPO, "trusted")
        state = result["pull_requests"][0]
        self.assertIn("invalid_base", state["dispatch_blockers"])
        self.assertFalse(state["dispatchable"])

    def test_drafts_cannot_dispatch_merge_or_be_promoted_by_the_controller(self):
        github = GitHub()
        github.pr["draft"] = True
        state = self.inspect(github)
        self.assertFalse(state["eligible"])
        self.assertFalse(state["dispatchable"])
        self.assertIn("draft", state["dispatch_blockers"])
        with self.assertRaises(lifecycle.Refusal):
            self.transition(github)
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(lifecycle, "GhClient", return_value=github):
            self.assertEqual(lifecycle.main(["ready", "--repo", REPO, "--number", "7",
                                             "--author", "trusted"]), 1)
        self.assertFalse(json.loads(output.getvalue())["eligible"])
        self.assertTrue(github.pr["draft"])
        self.assertIsNone(github.merge_expected)

    def test_draft_intent_blocks_initial_and_racing_repair_publication(self):
        proposal = {"message": "fix: candidate", "changes": [
            {"path": "src/a.py", "content": "updated = True\n", "mode": "100644"}]}
        for draft_on_read in (1, 2):
            github = GitHub()
            github.on_read = lambda g, at=draft_on_read: g.pr.update(draft=True) if g.reads == at else None
            with self.subTest(draft_on_read=draft_on_read), self.assertRaisesRegex(
                    lifecycle.Refusal, "scope is not authorized"):
                lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
            self.assertTrue(github.pr["draft"])
            self.assertEqual(github.pr["head"]["sha"], HEAD)
            self.assertFalse(any(method == "GRAPHQL" and "updateRefs" in path
                                 for method, path, _ in github.calls))

    def mutation_case(self, operation):
        github = GitHub()
        requests = {
            "update_branch": {"operation": operation},
            "workflow_rerun": {"operation": operation, "target_id": "88"},
            "job_rerun": {"operation": operation, "target_id": "89"},
            "webhook_redelivery": {"operation": operation, "hook_id": "9", "target_id": "9007199254740993"},
            "reply": {"operation": operation, "thread_id": "THREAD_node", "comment_id": "COMMENT_node",
                      "body": "Both independent reviews accepted this exact-head disposition."},
            "resolve": {"operation": operation, "thread_id": "THREAD_node", "comment_id": "COMMENT_node"},
        }
        if operation == "update_branch":
            github.compare.update(status="behind", behind_by=1)
        if operation in {"reply", "resolve"}:
            github.threads = [github.discussion]
        return github, requests[operation]

    def test_guarded_mutations_act_only_on_the_authorized_revision_and_conversation(self):
        for operation in ("update_branch", "workflow_rerun", "job_rerun", "webhook_redelivery", "reply", "resolve"):
            github, request = self.mutation_case(operation)
            with self.subTest(operation=operation):
                result = lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request, receipt())
                self.assertTrue(result["accepted"])
                if operation == "reply":
                    self.assertEqual(github.discussion["comments"]["nodes"][-1]["body"], request["body"])
                    self.assertEqual(github.mutations, [("reply", request["body"])])
                elif operation == "resolve":
                    self.assertTrue(github.discussion["isResolved"])
                    self.assertEqual(github.mutations, [("resolve", "THREAD_node")])
                else:
                    self.assertEqual(github.mutations, [(operation, HEAD)])
                    if operation == "update_branch":
                        self.assertEqual(github.pr["head"]["sha"], "c" * 40)

    def test_initial_and_late_drafts_prevent_every_guarded_mutation(self):
        for operation in ("update_branch", "workflow_rerun", "job_rerun", "webhook_redelivery", "reply", "resolve"):
            for draft_on_read in (1, 2):
                github, request = self.mutation_case(operation)
                github.on_read = lambda g, at=draft_on_read: g.pr.update(draft=True) if g.reads == at else None
                with self.subTest(operation=operation, at=draft_on_read), self.assertRaisesRegex(
                        lifecycle.Refusal, "scope is not authorized"):
                    lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request, receipt())
                self.assertEqual(github.mutations, [])
                self.assertEqual(github.pr["head"]["sha"], HEAD)
                self.assertFalse(github.discussion["isResolved"])

    def test_late_holds_and_human_objections_prevent_guarded_mutations(self):
        for change in (lambda g: g.pr.update(labels=[{"name": "sdlc:hold"}]),
                       lambda g: g.reviews.append({"id": 1, "user": {"login": "human"},
                                                  "state": "CHANGES_REQUESTED"})):
            github, request = self.mutation_case("update_branch")
            github.on_read = lambda g, change=change: change(g) if g.reads == 2 else None
            with self.subTest(change=change), self.assertRaises(lifecycle.Refusal):
                lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request)
            self.assertEqual(github.mutations, [])

    def test_retry_refuses_foreign_revisions_and_unaccepted_workflow_policy(self):
        for operation in ("workflow_rerun", "job_rerun", "webhook_redelivery"):
            github, request = self.mutation_case(operation)
            if operation == "webhook_redelivery":
                github.delivery["request"]["payload"]["pull_request"]["head"]["sha"] = "d" * 40
            else:
                github.retry_run["head_sha"] = "d" * 40
            with self.subTest(operation=operation), self.assertRaises(lifecycle.Refusal):
                lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request)
            self.assertEqual(github.mutations, [])
        for operation in ("workflow_rerun", "job_rerun"):
            github, request = self.mutation_case(operation)
            github.workflow_blobs[HEAD] = "d" * 40
            with self.subTest(policy=operation), self.assertRaisesRegex(lifecycle.Refusal, "accepted main"):
                lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request)
            self.assertEqual(github.mutations, [])

    def test_retry_refuses_active_successful_and_cancelled_runs(self):
        for status, conclusion in (("queued", None), ("in_progress", None),
                                   ("completed", "success"), ("completed", "cancelled")):
            github, request = self.mutation_case("workflow_rerun")
            github.retry_run.update(status=status, conclusion=conclusion)
            with self.subTest(status=status, conclusion=conclusion), self.assertRaises(lifecycle.Refusal):
                lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request)
            self.assertEqual(github.mutations, [])

    def test_discussion_mutations_refuse_missing_reviews_foreign_threads_and_new_comments(self):
        for operation in ("reply", "resolve"):
            for change in (lambda g: g.discussion["pullRequest"].update(number=8),
                           lambda g: g.discussion["pullRequest"]["repository"].update(nameWithOwner="other/repo"),
                           lambda g: g.discussion["comments"]["nodes"].append({"id": "NEW_OBJECTION"})):
                github, request = self.mutation_case(operation)
                change(github)
                with self.subTest(operation=operation, change=change), self.assertRaises(lifecycle.Refusal):
                    lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request, receipt())
                self.assertEqual(github.mutations, [])
            github, request = self.mutation_case(operation)
            with self.assertRaisesRegex(lifecycle.Refusal, "evidence"):
                lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request)
            self.assertEqual(github.mutations, [])

    def test_new_objection_during_scope_refresh_prevents_reply_and_resolution(self):
        for operation in ("reply", "resolve"):
            github, request = self.mutation_case(operation)
            def new_objection(g):
                if g.reads == 2:
                    g.discussion["comments"]["nodes"].append({"id": "NEW_OBJECTION"})
            github.on_read = new_objection
            with self.subTest(operation=operation), self.assertRaisesRegex(lifecycle.Refusal, "discussion changed"):
                lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request, receipt())
            self.assertEqual(github.mutations, [])
            self.assertFalse(github.discussion["isResolved"])
            self.assertEqual(github.discussion["comments"]["nodes"][-1]["id"], "NEW_OBJECTION")

    def test_arbitrary_api_requests_and_lossy_or_unsafe_retry_ids_are_rejected(self):
        requests = [{"operation": "ready"}, {"operation": "graphql", "query": "arbitrary"},
                    {"operation": "update_branch", "force": True}]
        requests += [{"operation": "workflow_rerun", "target_id": value}
                     for value in (9007199254740993, 1.5, "../other", "01", "1\u0662", "", True)]
        for request in requests:
            github = GitHub()
            with self.subTest(request=request), self.assertRaises(lifecycle.Refusal):
                lifecycle.mutate(github, REPO, 7, "trusted", HEAD, BASE, request)
            self.assertEqual(github.mutations, [])

    def test_mutation_cli_updates_only_the_expected_branch(self):
        github, request = self.mutation_case("update_branch")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "request.json"
            path.write_text(json.dumps(request))
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.object(lifecycle, "GhClient", return_value=github):
                code = lifecycle.main(["mutate", "--repo", REPO, "--number", "7", "--author", "trusted",
                                       "--head", HEAD, "--base", BASE, "--request", str(path)])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(output.getvalue())["accepted"])
        self.assertEqual(github.pr["head"]["sha"], "c" * 40)

    def test_report_only_preserves_denial_and_does_not_hide_api_failure(self):
        github = GitHub()
        github.pr["draft"] = True
        for report_only, denied, expected in ((False, False, 1), (True, False, 0), (True, True, 1)):
            github.deny = REPO if denied else None
            arguments = ["inspect", "--repo", REPO, "--number", "7", "--author", "trusted"]
            if report_only:
                arguments.append("--report-only")
            output = io.StringIO()
            with contextlib.redirect_stdout(output), patch.object(lifecycle, "GhClient", return_value=github):
                self.assertEqual(lifecycle.main(arguments), expected)
            self.assertFalse(json.loads(output.getvalue())["eligible"])
            self.assertTrue(github.pr["draft"])

    def test_stale_evidence_and_duplicate_or_incomplete_reviews(self):
        mutations = [
            lambda e: e.update(head="c" * 40),
            lambda e: e.update(base="c" * 40),
            lambda e: e.update(number=True),
            lambda e: e.update(schema_version=True),
            lambda e: e.update(schema_version=2),
            lambda e: e["reviews"][0].update(head="c" * 40),
            lambda e: e["reviews"][0].update(base="c" * 40),
            lambda e: e["reviews"][0].pop("head"),
            lambda e: e["reviews"][0].pop("base"),
            lambda e: e["reviews"][0].update(complete=False),
            lambda e: e["reviews"][0].update(complete=1),
            lambda e: e["reviews"][0].update(reviewed_files=[]),
            lambda e: e["reviews"][0].update(reviewed_files=["src/a.py"]),
            lambda e: e["reviews"][0].update(reviewed_files=["src/a.py", "tests/test_a.py", "fake"]),
            lambda e: e["reviews"][0].update(findings=[{"remaining": "unsafe"}]),
            lambda e: e["reviews"][0].update(reviewer_thread_id="repair"),
            lambda e: e["reviews"][0].update(reviewer_thread_id="security"),
            lambda e: e["reviews"][0].update(kind="security"),
            lambda e: e["reviews"][0].update(summary=" "),
            lambda e: e.update(verification=[]),
            lambda e: e["verification"].update(run_id=True),
            lambda e: e["verification"].update(run_attempt=0),
            lambda e: e["verification"].update(run_id=43),
            lambda e: e.update(schema_version=1, verification=[
                {"command": "candidate/setup", "exit_code": 0, "summary": "self-reported host pass"}]),
        ]
        for mutation in mutations:
            github = GitHub()
            evidence = receipt()
            mutation(evidence)
            with self.subTest(evidence=evidence):
                with self.assertRaises(lifecycle.Refusal):
                    self.transition(github, evidence)
                self.assertIsNone(github.merge_expected)

    def test_premerge_head_and_base_races_refuse_before_mutation(self):
        for side in ("head", "base"):
            github = GitHub()
            github.race = side
            with self.subTest(side=side), self.assertRaises(lifecycle.Refusal):
                self.transition(github)
            self.assertIsNone(github.merge_expected)

    def test_final_snapshot_retarget_hold_or_draft_cannot_mutate(self):
        for change in (
            lambda g: g.pr["base"].update(ref="unreviewed"),
            lambda g: g.pr.update(labels=[{"name": "sdlc:hold"}]),
            lambda g: g.pr["head"]["repo"].update(full_name="fork/project"),
            lambda g: g.pr.update(draft=True),
        ):
            github = GitHub()
            github.on_read = lambda g, change=change: change(g) if g.reads == 4 else None
            with self.subTest(change=change), self.assertRaises(lifecycle.Refusal):
                self.transition(github)
            self.assertFalse(github.pr["merged"])

    def test_rule_beyond_default_page_still_blocks(self):
        github = GitHub()
        github.rules.extend({"type": "deletion"} for _ in range(29))
        github.rules.append({"type": "required_status_checks", "parameters": {
            "required_status_checks": [{"context": "late-required", "integration_id": 42}]}})
        self.assertFalse(self.inspect(github)["eligible"])

    def test_server_merge_response_is_not_sufficient_proof(self):
        github = GitHub()
        github.proof_bad = True
        with self.assertRaises(lifecycle.Refusal):
            self.transition(github)

    def test_renovate_requires_native_auto_merge(self):
        github = GitHub()
        github.pr["user"]["login"] = "renovate[bot]"
        result = lifecycle.inspect_pr(github, REPO, 7, "renovate[bot]")
        self.assertFalse(result["eligible"])
        github.pr["auto_merge"] = {"merge_method": "squash"}
        self.assertTrue(lifecycle.inspect_pr(github, REPO, 7, "renovate[bot]")["eligible"])

    def test_denied_api_and_partial_file_lists_fail_closed(self):
        github = GitHub()
        github.deny = "/rules/"
        with self.assertRaises(lifecycle.Refusal):
            self.inspect(github)
        github = GitHub()
        github.files.pop()
        with self.assertRaises(lifecycle.Refusal):
            self.inspect(github)

    def test_gates_are_repeated_after_evidence_validation(self):
        for gate in ("review", "discussion", "hold", "ci"):
            github = GitHub()

            def change(g, gate=gate):
                if g.reads != 2:
                    return
                if gate == "review":
                    g.reviews = [{"id": 1, "user": {"login": "independent"},
                                  "state": "CHANGES_REQUESTED"}]
                elif gate == "discussion":
                    g.threads = [{"id": "new", "isResolved": False, "isOutdated": False}]
                elif gate == "hold":
                    g.pr["labels"] = [{"name": "sdlc:hold"}]
                else:
                    g.runs[0]["conclusion"] = "failure"

            github.on_read = change
            with self.subTest(gate=gate), self.assertRaises(lifecycle.Refusal):
                self.transition(github)
            self.assertIsNone(github.merge_expected)

    def test_atomic_expected_head_endpoint_rejects_last_instant_race(self):
        github = GitHub()
        github.merge_race = True
        with self.assertRaisesRegex(lifecycle.Refusal, "SHA mismatch"):
            self.transition(github)
        self.assertIsNone(github.merge_expected)

    def test_merge_api_denial_is_not_reported_as_success(self):
        github = GitHub()
        github.deny = "/merge"
        with self.assertRaises(lifecycle.Refusal):
            self.transition(github)
        self.assertFalse(github.pr["merged"])

    def test_hosted_ci_provenance_and_policy_are_required_even_with_green_checks(self):
        mutations = [
            lambda g: g.ci_runs.clear(),
            lambda g: g.ci.update(path=".github/workflows/untrusted.yml"),
            lambda g: g.ci.update(event="workflow_dispatch"),
            lambda g: g.ci.update(head_sha="0" * 40),
            lambda g: g.ci["head_repository"].update(full_name="fork/project"),
            lambda g: g.ci.update(status="in_progress", conclusion=None),
            lambda g: g.ci.update(conclusion="failure"),
            lambda g: g.ci.update(run_attempt=2),
            lambda g: g.workflow_blobs.update({HEAD: "d" * 40}),
            lambda g: g.ci_jobs.clear(),
            lambda g: g.ci_jobs[0].update(conclusion="skipped"),
            lambda g: g.ci_jobs[0].update(conclusion="failure"),
            lambda g: g.ci_jobs[0].update(runner_group_id=1),
            lambda g: g.ci_jobs[0].update(labels=["self-hosted"]),
            lambda g: setattr(g, "ci_race", True),
        ]
        for mutation in mutations:
            github = GitHub()
            mutation(github)
            with self.subTest(mutation=mutation), self.assertRaises(lifecycle.Refusal):
                self.transition(github)
            self.assertIsNone(github.merge_expected)

    def test_newer_failed_ci_run_cannot_reuse_an_older_success(self):
        github = GitHub()
        github.ci_runs.append(dict(github.ci, id=43, conclusion="failure"))
        with self.assertRaises(lifecycle.Refusal):
            self.transition(github)
        self.assertIsNone(github.merge_expected)

    def test_merge_commit_preserves_a_reviewed_integration_stack(self):
        github = GitHub()
        result = lifecycle.transition(github, REPO, 7, "trusted", HEAD, BASE,
                                      receipt(), merge_method="merge")
        self.assertTrue(result["merged"])
        self.assertEqual(github.merge_expected, {"sha": HEAD, "merge_method": "merge"})

    def test_only_the_permitted_selected_method_can_merge(self):
        for source in ("repository", "ruleset"):
            for allowed in ("merge", "squash"):
                for selected in ("merge", "squash"):
                    github = GitHub()
                    if source == "repository":
                        github.repository.update(allow_squash_merge=allowed == "squash",
                                                 allow_merge_commit=allowed == "merge")
                    else:
                        github.rules.append({"type": "pull_request", "parameters": {
                            "allowed_merge_methods": [allowed]}})
                    with self.subTest(source=source, allowed=allowed, selected=selected):
                        self.assertTrue(self.inspect(github)["eligible"])
                        if selected == allowed:
                            result = lifecycle.transition(github, REPO, 7, "trusted", HEAD, BASE,
                                                          receipt(), merge_method=selected)
                            self.assertTrue(result["merged"])
                            self.assertEqual(github.merge_expected["merge_method"], allowed)
                        else:
                            with self.assertRaisesRegex(lifecycle.Refusal, "merge method"):
                                lifecycle.transition(github, REPO, 7, "trusted", HEAD, BASE,
                                                     receipt(), merge_method=selected)
                            self.assertFalse(github.pr["merged"])
                            self.assertIsNone(github.merge_expected)

    def test_merge_constraints_intersect_and_linear_history_excludes_merge_commits(self):
        for constraints in ([["merge"], ["squash"]], [["rebase"]]):
            github = GitHub()
            github.rules.extend({"type": "pull_request", "parameters": {
                "allowed_merge_methods": methods}} for methods in constraints)
            with self.subTest(constraints=constraints):
                self.assert_blocked(github, "merge method")
        for source in ("ruleset", "classic"):
            for selected in ("merge", "squash"):
                github = GitHub()
                if source == "classic":
                    github.classic = {"requiresLinearHistory": True}
                else:
                    github.rules.append({"type": "required_linear_history"})
                with self.subTest(source=source, selected=selected):
                    self.assertTrue(self.inspect(github)["eligible"])
                    if selected == "merge":
                        with self.assertRaisesRegex(lifecycle.Refusal, "merge method"):
                            lifecycle.transition(github, REPO, 7, "trusted", HEAD, BASE,
                                                 receipt(), merge_method=selected)
                        self.assertIsNone(github.merge_expected)
                    else:
                        self.assertTrue(self.transition(github)["merged"])
        github = GitHub()
        github.repository["allow_squash_merge"] = False
        github.rules.append({"type": "required_linear_history"})
        self.assert_blocked(github, "merge method")

    def test_selected_merge_policy_is_rechecked_before_mutation(self):
        for source in ("repository", "ruleset"):
            for selected, alternative in (("merge", "squash"), ("squash", "merge")):
                github = GitHub()
                github.rules.append({"type": "pull_request", "parameters": {
                    "allowed_merge_methods": [selected]}})
                def change_policy(g, source=source, selected=selected, alternative=alternative):
                    if g.reads == 2:
                        if source == "repository":
                            setting = "allow_merge_commit" if selected == "merge" else "allow_squash_merge"
                            g.repository[setting] = False
                        else:
                            g.rules[-1]["parameters"]["allowed_merge_methods"] = [alternative]
                github.on_read = change_policy
                with self.subTest(source=source, selected=selected), self.assertRaisesRegex(
                        lifecycle.Refusal, "merge method"):
                    lifecycle.transition(github, REPO, 7, "trusted", HEAD, BASE,
                                         receipt(), merge_method=selected)
                self.assertFalse(github.pr["merged"])
                self.assertIsNone(github.merge_expected)

    def test_unknown_merge_method_metadata_is_not_treated_as_permission(self):
        for value in (None, "true", 1):
            github = GitHub()
            github.repository["allow_squash_merge"] = value
            with self.subTest(repository=value), self.assertRaises(lifecycle.Refusal):
                self.inspect(github)
        for value in ("merge", ["unknown"], [True]):
            github = GitHub()
            github.rules.append({"type": "pull_request", "parameters": {"allowed_merge_methods": value}})
            with self.subTest(ruleset=value), self.assertRaises(lifecycle.Refusal):
                self.inspect(github)

    def test_api_publication_treats_candidate_code_as_data_and_preserves_mode(self):
        github = GitHub()
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "must-not-exist"
            source = f"from pathlib import Path\nPath({str(marker)!r}).write_text('executed')\n"
            proposal = {"message": "fix: candidate", "changes": [
                {"path": "scripts/candidate.py", "content": source, "mode": "100755"}]}
            result = lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
            self.assertEqual(result["head"], "f" * 40)
            self.assertFalse(marker.exists())
            self.assertEqual(github.published_entries, [
                {"path": "scripts/candidate.py", "content": source, "mode": "100755", "type": "blob"}])
            self.assertEqual(github.asserted_parent, [HEAD])

    def test_publication_uses_authoritative_ref_when_pr_head_cache_lags(self):
        github = GitHub()
        github.stale_published_pr = True
        proposal = {"message": "fix: candidate", "changes": [
            {"path": "src/a.py", "content": "updated = True\n", "mode": "100644"}]}
        result = lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
        self.assertEqual(result["head"], github.published_head)
        self.assertEqual(github.pr["head"]["sha"], HEAD)

    def test_publication_refuses_changed_heads_paths_and_governance(self):
        for path in ("../escape", "/absolute", ".git/config", ".github/workflows/ci.yml",
                     "scripts/pr/lifecycle.py", ".mergify.yml", ".github", ".github/workflows",
                     ".github/actions", "scripts", "scripts/pr", "AGENTS.md/child",
                     ".GITHUB", ".github/WORKFLOWS", "SCRIPTS/pr", "security.MD"):
            github = GitHub()
            proposal = {"message": "fix: candidate", "changes": [
                {"path": path, "content": "data", "mode": "100644"}]}
            with self.subTest(path=path), self.assertRaises(lifecycle.Refusal):
                lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
            self.assertIsNone(github.published_entries)
        github = GitHub()
        github.ref_race = True
        proposal["changes"][0]["path"] = "src/safe.py"
        with self.assertRaisesRegex(lifecycle.Refusal, "beforeOid"):
            lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
        self.assertEqual(github.pr["head"]["sha"], "0" * 40)

    def test_publication_refuses_scoped_instruction_changes(self):
        paths = ("docs/AGENTS.md", "skills/tool/AGENTS.override.md", "src/CLAUDE.md",
                 "src/CLAUDE.local.md", "docs/GEMINI.md", "docs/copilot-instructions.md",
                 "docs/aGeNtS.mD", "docs/AGENTS.md/child", ".github/instructions/python.instructions.md")
        for path in paths:
            for content in ("changed instructions", None):
                github = GitHub()
                proposal = {"message": "fix: candidate", "changes": [
                    {"path": path, "content": content, "mode": "100644"}]}
                with self.subTest(path=path, deleted=content is None), self.assertRaises(lifecycle.Refusal):
                    lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
                self.assertIsNone(github.published_entries)
                self.assertIsNone(github.published_head)

    def test_scoped_instructions_survive_neighbor_edits_and_ancestor_changes(self):
        for path, content in (("docs", None), ("docs", "replacement"), ("DOCS", "replacement"),
                              ("docs/guide.md", "updated guide")):
            github = GitHub()
            for sha in ("d" * 40, "e" * 40):
                github.trees[sha]["tree"].append(
                    {"path": "docs", "mode": "040000", "type": "tree", "sha": "9" * 40})
            github.trees["9" * 40] = {"sha": "9" * 40, "truncated": False, "tree": [
                {"path": "AGENTS.md", "mode": "100644", "type": "blob", "sha": "0" * 40},
                {"path": "guide.md", "mode": "100644", "type": "blob", "sha": "a" * 40}]}
            proposal = {"message": "fix: candidate", "changes": [
                {"path": path, "content": content, "mode": "100644"}]}
            with self.subTest(path=path, deleted=content is None):
                if path == "docs/guide.md":
                    result = lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
                    self.assertTrue(result["published"])
                    self.assertNotEqual(github.published_head, HEAD)
                else:
                    with self.assertRaisesRegex(lifecycle.Refusal, "directories"):
                        lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
                    self.assertIsNone(github.published_entries)
                    self.assertIsNone(github.published_head)

    def test_publication_refuses_case_ambiguous_tree_paths(self):
        github = GitHub()
        github.trees["d" * 40]["tree"].append(
            {"path": "agents.MD", "mode": "100644", "type": "blob", "sha": "9" * 40})
        proposal = {"message": "fix: candidate", "changes": [
            {"path": "src/safe.py", "content": "# data\n", "mode": "100644"}]}
        with self.assertRaisesRegex(lifecycle.Refusal, "ambiguous"):
            lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
        self.assertIsNone(github.published_entries)
        self.assertIsNone(github.published_head)

    def test_publication_preserves_policy_for_allowed_sibling_paths(self):
        for path in (".github/labels.txt", "scripts/pr_notes.py"):
            github = GitHub()
            proposal = {"message": "fix: candidate", "changes": [
                {"path": path, "content": "# data\n", "mode": "100644"}]}
            with self.subTest(path=path):
                result = lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
                self.assertTrue(result["published"])
                self.assertNotEqual(github.pr["head"]["sha"], HEAD)

    def test_publication_refuses_resulting_tree_policy_changes(self):
        cases = (
            (".mergify.yml", "changed"), ("AGENTS.md", "changed"), ("SECURITY.md", "changed"),
            (".github/workflows", "changed"), (".github/actions", "changed"), ("scripts/pr", "changed"),
            (".github", "blob"), ("scripts", "blob"), (".github/actions", "removed"), ("AGENTS.md", "mode"),
        )
        for path, mutation in cases:
            github = GitHub()
            nodes = github.trees["e" * 40]["tree"]
            parts = path.split("/")
            if len(parts) == 2:
                parent = next(node for node in nodes if node["path"] == parts[0])
                subtree = copy.deepcopy(github.trees[parent["sha"]])
                parent["sha"] = subtree["sha"] = "9" * 40
                github.trees["9" * 40] = subtree
                nodes = subtree["tree"]
            target = next(node for node in nodes if node["path"] == parts[-1])
            if mutation == "removed":
                nodes.remove(target)
            elif mutation == "mode":
                target["mode"] = "100755"
            else:
                target["sha"] = "0" * 40
                if mutation == "blob":
                    target.update(type="blob", mode="100644")
            proposal = {"message": "fix: candidate", "changes": [
                {"path": "src/safe.py", "content": "# data\n", "mode": "100644"}]}
            with self.subTest(path=path, mutation=mutation), self.assertRaisesRegex(
                    lifecycle.Refusal, "changes protected"):
                lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
            self.assertEqual(github.pr["head"]["sha"], HEAD)
            self.assertIsNone(github.published_head)

    def test_publication_refuses_incomplete_tree_proofs(self):
        for sha in ("d" * 40, "e" * 40):
            github = GitHub()
            github.trees[sha]["truncated"] = True
            proposal = {"message": "fix: candidate", "changes": [
                {"path": "src/safe.py", "content": "# data\n", "mode": "100644"}]}
            with self.subTest(sha=sha), self.assertRaisesRegex(lifecycle.Refusal, "not fully proven"):
                lifecycle.publish_changes(github, REPO, 7, "trusted", HEAD, BASE, proposal)
            self.assertEqual(github.pr["head"]["sha"], HEAD)
            self.assertIsNone(github.published_head)

    def test_pagination_exhaustion_and_unpinned_checks_refuse(self):
        github = GitHub()
        github.files = [{"filename": f"src/{number}.py"} for number in range(100)]
        github.pr["changed_files"] = 100
        with self.assertRaisesRegex(lifecycle.Refusal, "pagination"):
            self.inspect(github)
        github = GitHub()
        github.rules[0]["parameters"]["required_status_checks"][0]["integration_id"] = None
        self.assert_blocked(github, "pinned")

    def test_stale_approval_and_review_decision_are_enforced(self):
        github = GitHub()
        github.rules.append({"type": "pull_request", "parameters": {
            "required_approving_review_count": 1, "dismiss_stale_reviews_on_push": True}})
        github.review_decision = "APPROVED"
        github.reviews = [{"id": 1, "state": "APPROVED", "user": {"login": "reviewer"},
                           "commit_id": "0" * 40}]
        self.assert_blocked(github, "approval")
        github.reviews[0]["commit_id"] = HEAD
        github.review_decision = "REVIEW_REQUIRED"
        self.assert_blocked(github, "approval")
        github.review_decision = "APPROVED"
        self.assertTrue(self.inspect(github)["eligible"])

    def test_dispatchability_is_structured_and_distinct_from_merge_eligibility(self):
        github = GitHub()
        github.runs[0]["conclusion"] = "failure"
        github.pr["mergeable"] = False
        github.threads = [{"id": "unresolved", "isResolved": False, "isOutdated": True}]
        state = self.inspect(github)
        self.assertFalse(state["eligible"])
        self.assertTrue(state["dispatchable"])
        self.assertEqual(state["dispatch_blockers"], [])
        github.runs[0].update(status="in_progress", conclusion=None)
        state = self.inspect(github)
        self.assertFalse(state["dispatchable"])
        self.assertEqual(state["dispatch_blockers"], ["pending_checks"])
        self.assertEqual(state["pending_checks"], [
            {"context": "validate", "app_id": 15368, "status": "in_progress",
             "since": None, "stale": False}])
        github.runs[0].update(status="completed", conclusion="failure")
        github.pr["labels"] = [{"name": "do-not-merge"}]
        self.assertEqual(self.inspect(github)["dispatch_blockers"], ["held"])
        github.pr["labels"] = []
        github.pr["head"]["repo"]["full_name"] = "fork/project"
        self.assertEqual(self.inspect(github)["dispatch_blockers"], ["fork"])

    def test_pending_optional_and_latest_legacy_statuses_block_dispatch(self):
        github = GitHub()
        github.runs.append({"id": 4, "name": "optional", "head_sha": HEAD,
                            "app": {"id": 999}, "status": "queued", "conclusion": None})
        self.assertFalse(self.inspect(github)["dispatchable"])
        github.runs.pop()
        github.statuses = [{"id": 1, "context": "legacy", "state": "pending"},
                           {"id": 2, "context": "legacy", "state": "success"}]
        self.assertTrue(self.inspect(github)["dispatchable"])
        github.statuses.append({"id": 3, "context": "legacy", "state": "pending"})
        self.assertFalse(self.inspect(github)["dispatchable"])

    def test_stale_pending_checks_allow_diagnosis_but_never_merge(self):
        for kind in ("check", "legacy"):
            github = GitHub()
            if kind == "check":
                github.runs.append({"id": 4, "name": "optional", "head_sha": HEAD,
                                    "app": {"id": 999}, "status": "in_progress", "conclusion": None,
                                    "started_at": "1970-01-01T00:00:00Z"})
            else:
                github.statuses = [{"id": 1, "context": "legacy", "state": "pending",
                                    "created_at": "1970-01-01T00:00:00Z"}]
            with self.subTest(kind=kind):
                with patch.object(lifecycle.time, "time", return_value=3599):
                    self.assertFalse(self.inspect(github)["dispatchable"])
                with patch.object(lifecycle.time, "time", return_value=3600):
                    observed = self.inspect(github)
                    self.assertTrue(observed["dispatchable"])
                    self.assertFalse(observed["eligible"])
                    self.assertTrue(observed["pending_checks"][0]["stale"])
                    with self.assertRaisesRegex(lifecycle.Refusal, "checks pending"):
                        self.transition(github)
                    self.assertFalse(github.pr["merged"])
                    github.pr["labels"] = [{"name": "sdlc:hold"}]
                    self.assertFalse(self.inspect(github)["dispatchable"])
                    github.pr["labels"] = []
                    github.reviews = [{"id": 1, "user": {"login": "reviewer"},
                                       "state": "CHANGES_REQUESTED"}]
                    self.assertFalse(self.inspect(github)["dispatchable"])
                    github.reviews = []
                with patch.object(lifecycle.time, "time", return_value=7200):
                    self.assertEqual(self.inspect(github)["pending_checks"], observed["pending_checks"])

    def test_fresh_or_undated_pending_checks_prevent_stale_dispatch(self):
        for timestamp in (None, 42, "not-a-date", "1970-01-01T00:00:00",
                          "1970-01-01T01:59:59Z", "1970-01-01T02:00:01Z"):
            github = GitHub()
            github.runs.append({"id": 4, "name": "optional", "head_sha": HEAD,
                                "app": {"id": 999}, "status": "queued", "conclusion": None,
                                "started_at": "1970-01-01T00:00:00Z"})
            github.statuses = [{"id": 1, "context": "legacy", "state": "pending",
                                "created_at": timestamp}]
            with self.subTest(timestamp=timestamp), patch.object(lifecycle.time, "time", return_value=7200):
                self.assertFalse(self.inspect(github)["dispatchable"])
        github.statuses = []
        github.runs.append(dict(github.runs[-1], id=5, started_at="1970-01-01T02:00:00Z"))
        with patch.object(lifecycle.time, "time", return_value=7200):
            self.assertFalse(self.inspect(github)["dispatchable"])

    def test_scan_is_bounded_and_author_filtered(self):
        github = GitHub()
        result = lifecycle.scan_prs(github, REPO, "trusted", 10)
        self.assertEqual([p["number"] for p in result["pull_requests"]], [7])
        self.assertEqual(lifecycle.scan_prs(github, REPO, "other", 10)["pull_requests"], [])
        with self.assertRaises(lifecycle.Refusal):
            lifecycle.scan_prs(github, REPO, "trusted", 101)
        self.assertEqual([p["number"] for p in lifecycle.scan_prs(github, REPO, "trusted", 1)["pull_requests"]], [7])

    def test_scan_finds_owner_prs_across_full_pages(self):
        for other_count in (29, 30, 60):
            github = GitHub()
            github.open_prs = [{"number": index + 100, "user": {"login": "someone-else"}}
                               for index in range(other_count)] + [github.pr]
            with self.subTest(other_count=other_count):
                result = lifecycle.scan_prs(github, REPO, "trusted")
                self.assertEqual([pr["number"] for pr in result["pull_requests"]], [7])

    def test_scan_refuses_incomplete_results_at_the_page_bound(self):
        github = GitHub()
        github.open_prs = [{"number": index + 100, "user": {"login": "someone-else"}}
                           for index in range(lifecycle.MAX_PAGES * 2)]
        with self.assertRaisesRegex(lifecycle.Refusal, "pagination bound"):
            lifecycle.scan_prs(github, REPO, "trusted", 2)

    def test_oversize_receipt_and_duplicate_json_keys_refuse(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            path.write_text(json.dumps({"message": "x" * lifecycle.MAX_RECEIPT_BYTES}))
            with self.assertRaises(lifecycle.Refusal):
                lifecycle.read_evidence(path)
            path.write_text('{"schema_version":1,"schema_version":1}')
            with self.assertRaises(lifecycle.Refusal):
                lifecycle.read_evidence(path)

    def test_receipt_accepts_regular_file_but_rejects_final_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            path.write_text(json.dumps(receipt()))
            self.assertEqual(lifecycle.read_evidence(path), receipt())
            alias = Path(directory) / "alias.json"
            alias.symlink_to(path)
            with self.assertRaises(lifecycle.Refusal):
                lifecycle.read_evidence(alias)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX FIFO required")
    def test_receipt_fifo_refuses_without_waiting_for_writer(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receipt.json"
            os.mkfifo(path)
            probe = (
                "import runpy,sys\n"
                "gate=runpy.run_path(sys.argv[1])\n"
                "try: gate['read_evidence'](sys.argv[2])\n"
                "except gate['Refusal']: sys.exit(0)\n"
                "sys.exit(1)\n")
            # qlty-ignore(bandit:B603): Trusted module and test-owned FIFO; no shell or network.
            result = subprocess.run([sys.executable, "-c", probe, SPEC.origin, str(path)],
                                    capture_output=True, timeout=5, check=True)
            self.assertEqual(result.returncode, 0)

    def test_cli_json_refusal(self):
        output = io.StringIO()
        with contextlib.redirect_stdout(output), patch.object(lifecycle, "GhClient", return_value=GitHub()):
            code = lifecycle.main(["inspect", "--repo", REPO, "--number", "7", "--author", "other"])
        self.assertNotEqual(code, 0)
        self.assertFalse(json.loads(output.getvalue())["eligible"])

    def test_transport_bounds_real_process_output_and_rejects_failed_requests(self):
        actual_popen = subprocess.Popen
        with patch.object(lifecycle.shutil, "which", return_value="/synthetic/gh"):
            client = lifecycle.GhClient()

        def oversized(argv, **kwargs):
            return actual_popen([sys.executable, "-c", "import json; print(json.dumps({'data': 'x' * 2000}))"], **kwargs)

        with patch.object(lifecycle, "MAX_API_BYTES", 1000), \
                patch.object(lifecycle.subprocess, "Popen", side_effect=oversized):
            with self.assertRaises(lifecycle.Refusal):
                client.api("repos/example/project")

        def denied(argv, **kwargs):
            return actual_popen([sys.executable, "-c", "import sys; print('{}'); sys.exit(1)"], **kwargs)

        with patch.object(lifecycle.subprocess, "Popen", side_effect=denied):
            with self.assertRaises(lifecycle.Refusal):
                client.api("repos/example/project")

        def empty_success(argv, **kwargs):
            return actual_popen([sys.executable, "-c", "pass"], **kwargs)

        with patch.object(lifecycle.subprocess, "Popen", side_effect=empty_success):
            self.assertIsNone(client.api("repos/example/project/actions/runs/42/rerun", "POST"))
            with self.assertRaises(lifecycle.Refusal):
                client.api("repos/example/project")

        client.calls = lifecycle.MAX_API_CALLS
        with self.assertRaises(lifecycle.Refusal):
            client.api("repos/example/project")


if __name__ == "__main__":
    unittest.main()
