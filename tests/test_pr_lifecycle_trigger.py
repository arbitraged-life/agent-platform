"""Durable dispatch invariants: no duplicate workers, stale leases or unlimited retries."""
import copy
from contextlib import redirect_stdout
import importlib.util
import io
from itertools import product
import json
from pathlib import Path
# qlty-ignore(bandit:B404): Fixed local Python subprocess fixtures; no shell or untrusted code.
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pr_lifecycle_trigger", ROOT / "scripts/pr/lifecycle_trigger.py")
TRIGGER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TRIGGER)


class CommandJsonTests(unittest.TestCase):
    def test_success_preserves_json_and_concurrently_supplied_stdin(self):
        prompt = "héllo" * 20_000
        result = TRIGGER.command_json(
            [sys.executable, "-c",
             "import json, os, sys; os.write(1, b' ' * 65536); "
             "json.dump({'input': sys.stdin.read()}, sys.stdout)"],
            stdin=prompt, timeout=3)
        self.assertEqual(result, {"input": prompt})

    def test_stdout_overflow_is_rejected_before_the_child_exits(self):
        with self.assertRaisesRegex(ValueError, "output limit"):
            TRIGGER.command_json(
                [sys.executable, "-c",
                 "import sys, time; sys.stdout.buffer.write(b'x' * 8388609); "
                 "sys.stdout.flush(); time.sleep(30)"],
                timeout=3)

    def test_unused_stderr_flood_does_not_block_or_consume_stdout_budget(self):
        result = TRIGGER.command_json(
            [sys.executable, "-c",
             "import sys; sys.stderr.buffer.write(b'x' * 9437184); "
             "sys.stderr.flush(); print('{\"ok\": true}')"],
            timeout=3)
        self.assertEqual(result, {"ok": True})

    def test_timeout_bounds_a_child_that_does_not_read_stdin(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            TRIGGER.command_json(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                stdin="x" * 262144, timeout=0.2)

    def test_timeout_still_applies_after_stdout_closes(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            TRIGGER.command_json(
                [sys.executable, "-c", "import os, time; os.close(1); time.sleep(30)"],
                timeout=0.2)

    def test_nonzero_exit_does_not_return_valid_json(self):
        with self.assertRaisesRegex(ValueError, "command failed"):
            TRIGGER.command_json(
                [sys.executable, "-c", "import sys; print('{}'); sys.exit(1)"],
                timeout=3)


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.db = TRIGGER.database(self.temporary.name)
        self.addCleanup(self.db.close)
        self.config = {"repository": "owner/repo", "author": "owner", "max_attempts": 3,
                       "max_active": 1, "state_dir": self.temporary.name,
                       "source_sha": "1" * 40, "controller_sha256": "2" * 64,
                       "workflow_sha256": "3" * 64, "project": "project",
                       "provider": "configured", "model": "selected", "reasoning": "medium",
                       "controller": "/trusted/lifecycle.py", "workflow": "/trusted/lifecycle.workflow",
                       "config_path": "/trusted/config.json"}
        self.pr = {"repository": "owner/repo", "number": 7, "head": "a" * 40, "base": "b" * 40,
                   "author": "owner", "state": "open", "draft": False, "dispatchable": True, "checks": []}

    def start(self):
        ticket = TRIGGER.reserve(self.db, self.config, self.pr)
        self.db.execute("UPDATE attempts SET status='running',thread_id='thr_owner' WHERE ticket=?", (ticket,))
        return ticket

    def native(self, *, runs=None, queue=None, diagnostic_request="request-current"):
        def runner(arguments, **_):
            if arguments[1:3] == ["thread", "show"]:
                return {"thread": {"id": "thr_owner", "status": "error"}}
            if arguments[1:5] == ["plugin", "rpc", "call", "workflows"]:
                return {"runs": [] if runs is None else runs}
            if arguments[1:4] == ["thread", "queue", "list"]:
                return [] if queue is None else queue
            if arguments[1:3] == ["thread", "log"]:
                return [{"seq": 1, "threadId": "thr_owner", "type": "client/turn/requested",
                         "data": {"requestId": "request-current"}}]
            if arguments[1:3] == ["provider-retry", "explain"]:
                return {"threadId": "thr_owner", "diagnostic": {
                    "requestId": diagnostic_request, "decision": {"kind": "decline"}}}
            self.fail("Unexpected native reconciliation operation")
        return runner

    def test_native_error_releases_only_after_current_retry_decline(self):
        self.start()
        TRIGGER.reconcile(self.db, self.native())
        self.assertIsNotNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def test_native_error_retains_durable_workflow_and_queued_retry_capacity(self):
        for runner in (self.native(runs=[{"status": "running"}]),
                       self.native(queue=[{"state": "failed_retrying"}])):
            with self.subTest(runner=runner):
                self.db.execute("DELETE FROM attempts")
                self.start()
                TRIGGER.reconcile(self.db, runner)
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def test_historical_decline_does_not_release_current_failed_request(self):
        ticket = self.start()
        runner = self.native(diagnostic_request="request-previous")
        TRIGGER.reconcile(self.db, runner)
        self.db.execute("UPDATE attempts SET error_since=0 WHERE ticket=?", (ticket,))
        TRIGGER.reconcile(self.db, runner)
        self.assertEqual(self.db.execute("SELECT status FROM attempts").fetchone()[0], "uncertain")
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))
        TRIGGER.reconcile(self.db, self.native())
        self.assertIsNotNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def test_reconciliation_cannot_overwrite_concurrent_completion(self):
        other = TRIGGER.database(self.temporary.name)
        self.addCleanup(other.close)
        for branch, outcome in product(("record", "quarantine", "release"),
                                       ("completed", "waiting", "blocked")):
            with self.subTest(branch=branch, outcome=outcome):
                self.pr["number"] += 1
                ticket = self.start()
                if branch == "quarantine":
                    self.db.execute("UPDATE attempts SET error_request='request-current',error_since=0 WHERE ticket=?",
                                    (ticket,))
                request = "request-current" if branch == "release" else "request-previous"
                normal = self.native(diagnostic_request=request)
                saved = []
                def runner(arguments, normal=normal, ticket=ticket, outcome=outcome, saved=saved):
                    if arguments[1:3] == ["provider-retry", "explain"]:
                        TRIGGER.finish(other, ticket, "thr_owner", outcome, self.native())
                        saved.append(tuple(other.execute("SELECT * FROM attempts WHERE ticket=?", (ticket,)).fetchone()))
                    return normal(arguments)
                TRIGGER.reconcile(self.db, runner)
                self.assertEqual(tuple(self.db.execute("SELECT * FROM attempts WHERE ticket=?", (ticket,)).fetchone()),
                                 saved[0])

    def test_unpublished_reservation_reconciliation_preserves_late_completion(self):
        ticket = TRIGGER.reserve(self.db, self.config, self.pr)
        self.db.execute("UPDATE attempts SET created=0 WHERE ticket=?", (ticket,))
        other = TRIGGER.database(self.temporary.name)
        self.addCleanup(other.close)
        def publish_and_finish():
            other.execute("UPDATE attempts SET status='running',thread_id='thr_owner' WHERE ticket=?", (ticket,))
            TRIGGER.finish(other, ticket, "thr_owner", "completed", self.native())
            return 1000
        with patch.object(TRIGGER.time, "time", side_effect=publish_and_finish):
            TRIGGER.reconcile(self.db, lambda _: self.fail("Unpublished origin has no queryable identity"))
        row = self.db.execute("SELECT status,thread_id FROM attempts WHERE ticket=?", (ticket,)).fetchone()
        self.assertEqual(tuple(row), ("completed", "thr_owner"))

    def test_new_queued_work_wins_over_terminal_error_observation(self):
        self.start()
        queue = []
        normal = self.native(queue=queue)
        shows = 0
        def runner(arguments):
            nonlocal shows
            if arguments[1:3] == ["thread", "show"]:
                shows += 1
                if shows == 2:
                    queue.append({"state": "queued"})
            return normal(arguments)
        TRIGGER.reconcile(self.db, runner)
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def test_admitted_author_case_does_not_silently_drop_work(self):
        self.config["author"] = "Owner"
        TRIGGER.dispatch(self.db, self.config, [self.pr],
                         lambda argv, **_: self.pr if argv[0] == sys.executable else {"id": "thr_created"})
        row = self.db.execute("SELECT status,thread_id FROM attempts").fetchone()
        self.assertEqual(tuple(row), ("running", "thr_created"))

    def test_late_native_publication_restores_quarantined_reservation_ownership(self):
        def delayed_create(argv, **__):
            if argv[0] == sys.executable:
                return self.pr
            self.db.execute("UPDATE attempts SET created=0 WHERE status='reserved'")
            TRIGGER.reconcile(self.db, lambda _: self.fail("Unpublished origin has no queryable identity"))
            return {"id": "thr_created"}
        TRIGGER.dispatch(self.db, self.config, [self.pr], delayed_create)
        ticket = self.db.execute("SELECT ticket FROM attempts").fetchone()[0]
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))
        TRIGGER.finish(self.db, ticket, "thr_created", "waiting", self.native())
        self.assertIsNotNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def tick(self, prs):
        self.config["controller"] = "/trusted/lifecycle.py"
        output = io.StringIO()
        with patch.object(TRIGGER, "load_config", return_value=self.config), \
                patch.object(TRIGGER, "reconcile"), \
                patch.object(TRIGGER, "command_json", return_value={"pull_requests": prs}), \
                patch("sys.argv", ["lifecycle_trigger.py", "--config", "unused"]), \
                redirect_stdout(output):
            self.assertEqual(TRIGGER.main(), 0)
        return json.loads(output.getvalue())

    def test_exception_tick_remains_visible_to_native_scheduler(self):
        self.assertEqual(self.tick([]), {"wakeAgent": False})
        ticket = self.start()
        self.db.execute("UPDATE attempts SET status='uncertain',detail='Unknown native spawn' WHERE ticket=?", (ticket,))
        report = self.tick([])
        self.assertNotEqual(report.get("wakeAgent"), False)
        self.assertEqual(report["exceptions"], [
            {"number": 7, "thread_id": "thr_owner", "detail": "Unknown native spawn"}])

    def test_exhausted_budget_is_visible_until_pr_closes_but_not_while_active(self):
        for index in range(3):
            self.pr["head"] = str(index) * 40
            ticket = self.start()
            if index < 2:
                TRIGGER.finish(self.db, ticket, "thr_owner", "waiting", self.native())
        self.assertEqual(self.tick([self.pr]), {"wakeAgent": False})
        TRIGGER.finish(self.db, ticket, "thr_owner", "waiting", self.native())
        report = self.tick([self.pr])
        self.assertNotEqual(report.get("wakeAgent"), False)
        exception = report["exceptions"][0]
        self.assertEqual(exception["code"], "attempt_budget_exhausted")
        self.assertEqual(exception["number"], 7)
        self.assertEqual(exception["thread_id"], "thr_owner")
        self.assertEqual(exception["attempts"], 3)
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="f" * 40)))
        self.assertEqual(self.tick([]), {"wakeAgent": False})

    def test_active_lease_survives_restart_and_changed_candidate(self):
        self.start()
        another = TRIGGER.database(self.temporary.name)
        self.addCleanup(another.close)
        changed = dict(self.pr, head="c" * 40)
        self.assertIsNone(TRIGGER.reserve(another, self.config, changed))
        self.assertIsNone(TRIGGER.reserve(another, self.config, dict(changed, number=8)))

    def test_only_origin_can_finish_and_replayed_receipt_is_rejected(self):
        ticket = self.start()
        with self.assertRaises(ValueError):
            TRIGGER.finish(self.db, ticket, "thr_other", "completed")
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="c" * 40)))
        TRIGGER.finish(self.db, ticket, "thr_owner", "completed", self.native())
        with self.assertRaises(ValueError):
            TRIGGER.finish(self.db, ticket, "thr_owner", "completed")

    def test_finish_cannot_release_durable_or_queued_work(self):
        cases = (self.native(runs=[{"status": "running"}]),
                 self.native(runs=[{"status": "queued"}]),
                 self.native(queue=[{"state": "queued"}]),
                 self.native(queue=[{"state": "failed_retrying"}]))
        for outcome, runner in product(("completed", "waiting", "blocked"), cases):
            with self.subTest(outcome=outcome, runner=runner):
                self.db.execute("DELETE FROM attempts")
                ticket = self.start()
                with self.assertRaisesRegex(ValueError, "native work remains"):
                    TRIGGER.finish(self.db, ticket, "thr_owner", outcome, runner)
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="c" * 40)))
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))
                TRIGGER.finish(self.db, ticket, "thr_owner", outcome, self.native())
                self.assertIsNotNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="c" * 40)))

    def test_unreadable_completion_work_state_preserves_capacity(self):
        cases = (
            ("missing workflow list", lambda _: {"runs": None}, "origin-scoped durable workflows"),
            ("unknown workflow state", self.native(runs=[{"status": "unknown"}]), "origin-scoped durable workflows"),
            ("invalid queue", self.native(queue={}), "native queued work"),
        )
        for name, runner, message in cases:
            with self.subTest(case=name):
                self.db.execute("DELETE FROM attempts")
                ticket = self.start()
                with self.assertRaisesRegex(ValueError, message):
                    TRIGGER.finish(self.db, ticket, "thr_owner", "completed", runner)
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="c" * 40)))

    def test_same_observation_does_not_wake_another_model(self):
        ticket = self.start()
        TRIGGER.finish(self.db, ticket, "thr_owner", "waiting", self.native())
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, copy.deepcopy(self.pr)))
        changed = dict(self.pr, checks=[{"context": "validate", "status": "completed", "conclusion": "success"}])
        self.assertIsNotNone(TRIGGER.reserve(self.db, self.config, changed))

    def test_deployment_changes_preserve_exhausted_attempt_budget(self):
        identities = (("source_sha", "f" * 40),
                      ("controller_sha256", "f" * 64),
                      ("workflow_sha256", "f" * 64))
        for index, (key, value) in enumerate(identities):
            with self.subTest(key=key):
                pr = dict(self.pr, number=self.pr["number"] + index)
                ticket = TRIGGER.reserve(self.db, self.config, pr)
                self.db.execute("UPDATE attempts SET status='running',thread_id='thr_owner' WHERE ticket=?", (ticket,))
                TRIGGER.finish(self.db, ticket, "thr_owner", "blocked", self.native())
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, pr))
                changed = dict(self.config, **{key: value})
                ticket = TRIGGER.reserve(self.db, changed, pr)
                self.assertIsNotNone(ticket)
                self.db.execute("UPDATE attempts SET status='running',thread_id='thr_new' WHERE ticket=?", (ticket,))
                TRIGGER.finish(self.db, ticket, "thr_new", "waiting", self.native())
                self.assertIsNone(TRIGGER.reserve(self.db, changed, pr))
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, pr))
                observed = dict(pr, checks=[{"context": "validate", "conclusion": "failure"}])
                ticket = TRIGGER.reserve(self.db, changed, observed)
                self.assertIsNotNone(ticket)
                self.db.execute("UPDATE attempts SET status='running',thread_id='thr_last' WHERE ticket=?", (ticket,))
                TRIGGER.finish(self.db, ticket, "thr_last", "blocked", self.native())
                before = [tuple(row) for row in self.db.execute(
                    "SELECT * FROM attempts WHERE number=? ORDER BY ticket", (pr["number"],))]
                self.assertEqual(len(before), self.config["max_attempts"])
                for identity, replacement in identities:
                    exhausted = dict(changed, **{identity: "e" * len(replacement)})
                    self.assertNotEqual(TRIGGER.fingerprint(exhausted, observed),
                                        TRIGGER.fingerprint(changed, observed))
                    self.assertIsNone(TRIGGER.reserve(self.db, exhausted, observed))
                self.assertEqual(before, [tuple(row) for row in self.db.execute(
                    "SELECT * FROM attempts WHERE number=? ORDER BY ticket", (pr["number"],))])

    def test_budget_does_not_reset_on_repair_push_or_base_update(self):
        for index in range(3):
            self.pr["head"] = str(index) * 40
            self.pr["base"] = str(index + 3) * 40
            TRIGGER.finish(self.db, self.start(), "thr_owner", "blocked", self.native())
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="f" * 40)))
        self.assertIsNone(TRIGGER.reserve(self.db, dict(self.config, source_sha="f" * 40), self.pr))
        self.assertIsNotNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def test_idle_origin_does_not_release_running_durable_workflow(self):
        self.start()
        TRIGGER.reconcile(self.db, lambda _: {"thread": {"id": "thr_owner", "status": "idle"}})
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="c" * 40)))

    def test_missing_thread_identity_does_not_release_lease(self):
        self.start()
        with self.assertRaises(ValueError):
            TRIGGER.reconcile(self.db, lambda _: {"thread": {"id": "thr_other", "status": "failed"}})
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="c" * 40)))

    def test_uncertain_spawn_cannot_retry_when_unknown_worker_pushes(self):
        ticket = TRIGGER.reserve(self.db, self.config, self.pr)
        self.db.execute("UPDATE attempts SET created=0 WHERE ticket=?", (ticket,))
        TRIGGER.reconcile(self.db, lambda _: self.fail("Unrecorded dispatch has no queryable identity"))
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, head="c" * 40)))
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def test_command_timeout_retains_uncertain_dispatch_capacity(self):
        def runner(argv, **__):
            if argv[0] == sys.executable:
                return self.pr
            return TRIGGER.command_json(
                [sys.executable, "-c", "import time; time.sleep(30)"], timeout=0.2)
        with self.assertRaises(subprocess.TimeoutExpired):
            TRIGGER.dispatch(self.db, self.config, [self.pr], runner)
        row = self.db.execute("SELECT status,thread_id FROM attempts").fetchone()
        self.assertEqual(tuple(row), ("uncertain", None))
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))

    def test_pending_or_untrusted_pr_does_not_consume_budget(self):
        for candidate in [dict(self.pr, dispatchable=False), dict(self.pr, author="stranger"),
                          {key: value for key, value in self.pr.items() if key != "dispatchable"}]:
            self.assertEqual(TRIGGER.dispatch(self.db, self.config, [candidate], lambda *_: self.fail("Unsafe dispatch")), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_fresh_draft_hold_or_owner_change_consumes_no_attempt_and_can_later_dispatch(self):
        fresh = self.pr
        def runner(argv, **_):
            if argv[0] == sys.executable:
                return fresh
            return {"id": "thr_fresh"}
        for mutation in ({"draft": True, "dispatchable": False},
                         {"dispatchable": False}, {"author": "stranger"}):
            with self.subTest(mutation=mutation):
                fresh = dict(self.pr, **mutation)
                self.assertEqual(TRIGGER.dispatch(self.db, self.config, [self.pr], runner), [])
                self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        fresh = dict(self.pr, head="c" * 40)
        self.assertEqual(TRIGGER.dispatch(self.db, self.config, [self.pr], runner),
                         [{"number": 7, "thread_id": "thr_fresh"}])
        row = self.db.execute("SELECT head,fingerprint,status FROM attempts").fetchone()
        self.assertEqual(tuple(row), (fresh["head"], TRIGGER.fingerprint(self.config, fresh), "running"))

    def test_failed_refresh_does_not_reserve_or_spawn(self):
        def runner(*_, **__):
            raise ValueError("Authoritative inspection unavailable")
        with self.assertRaisesRegex(ValueError, "inspection unavailable"):
            TRIGGER.dispatch(self.db, self.config, [self.pr], runner)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_foreign_refresh_identity_does_not_reserve_or_spawn(self):
        for mutation in ({"number": 8}, {"repository": "other/repo"}):
            with self.subTest(mutation=mutation), self.assertRaisesRegex(ValueError, "identity"):
                TRIGGER.dispatch(self.db, self.config, [self.pr],
                                 lambda *_, change=mutation, **__: dict(self.pr, **change))
            self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_candidate_fingerprint_tracks_review_and_revision_changes(self):
        original = TRIGGER.fingerprint(self.config, self.pr)
        for key, value in [("head", "c" * 40), ("base", "d" * 40),
                           ("unresolved_threads", ["thread-new"]), ("blocking_reviews", ["reviewer"])]:
            self.assertNotEqual(original, TRIGGER.fingerprint(self.config, dict(self.pr, **{key: value})))

    def test_stale_check_retries_are_deduplicated_and_keep_the_pr_budget(self):
        for hour in range(3):
            self.pr["pending_checks"] = [{"context": "external", "app_id": None, "status": "pending",
                                         "since": f"2026-01-01T0{hour}:00:00Z", "stale": True}]
            ticket = self.start()
            self.assertIsNotNone(ticket)
            TRIGGER.finish(self.db, ticket, "thr_owner", "waiting", self.native())
            self.assertIsNone(TRIGGER.reserve(self.db, self.config, self.pr))
        self.pr["pending_checks"][0]["since"] = "2026-01-01T04:00:00Z"
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, self.pr))
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 3)


if __name__ == "__main__":
    unittest.main()
