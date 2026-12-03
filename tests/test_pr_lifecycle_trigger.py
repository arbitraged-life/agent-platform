"""Durable dispatch invariants: no duplicate workers, stale leases or unlimited retries."""
import copy
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pr_lifecycle_trigger", ROOT / "scripts/pr/lifecycle_trigger.py")
TRIGGER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(TRIGGER)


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
        self.pr = {"number": 7, "head": "a" * 40, "base": "b" * 40,
                   "author": "owner", "state": "open", "dispatchable": True, "checks": []}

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
        TRIGGER.dispatch(self.db, self.config, [self.pr], lambda *_, **__: {"id": "thr_created"})
        row = self.db.execute("SELECT status,thread_id FROM attempts").fetchone()
        self.assertEqual(tuple(row), ("running", "thr_created"))

    def test_late_native_publication_restores_quarantined_reservation_ownership(self):
        def delayed_create(*_, **__):
            self.db.execute("UPDATE attempts SET created=0 WHERE status='reserved'")
            TRIGGER.reconcile(self.db, lambda _: self.fail("Unpublished origin has no queryable identity"))
            return {"id": "thr_created"}
        TRIGGER.dispatch(self.db, self.config, [self.pr], delayed_create)
        ticket = self.db.execute("SELECT ticket FROM attempts").fetchone()[0]
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, dict(self.pr, number=8)))
        TRIGGER.finish(self.db, ticket, "thr_created", "waiting")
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
                TRIGGER.finish(self.db, ticket, "thr_owner", "waiting")
        self.assertEqual(self.tick([self.pr]), {"wakeAgent": False})
        TRIGGER.finish(self.db, ticket, "thr_owner", "waiting")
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
        TRIGGER.finish(self.db, ticket, "thr_owner", "completed")
        with self.assertRaises(ValueError):
            TRIGGER.finish(self.db, ticket, "thr_owner", "completed")

    def test_same_observation_does_not_wake_another_model(self):
        ticket = self.start()
        TRIGGER.finish(self.db, ticket, "thr_owner", "waiting")
        self.assertIsNone(TRIGGER.reserve(self.db, self.config, copy.deepcopy(self.pr)))
        changed = dict(self.pr, checks=[{"context": "validate", "status": "completed", "conclusion": "success"}])
        self.assertIsNotNone(TRIGGER.reserve(self.db, self.config, changed))

    def test_new_deployment_can_retry_once_without_resetting_prior_attempts(self):
        for key, value in (("source_sha", "f" * 40),
                           ("controller_sha256", "f" * 64),
                           ("workflow_sha256", "f" * 64)):
            with self.subTest(key=key):
                self.db.execute("DELETE FROM attempts")
                TRIGGER.finish(self.db, self.start(), "thr_owner", "blocked")
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, self.pr))
                changed = dict(self.config, **{key: value})
                ticket = TRIGGER.reserve(self.db, changed, self.pr)
                self.assertIsNotNone(ticket)
                self.db.execute("UPDATE attempts SET status='running',thread_id='thr_new' WHERE ticket=?", (ticket,))
                TRIGGER.finish(self.db, ticket, "thr_new", "waiting")
                self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 2)
                self.assertIsNone(TRIGGER.reserve(self.db, changed, self.pr))
                self.assertIsNone(TRIGGER.reserve(self.db, self.config, self.pr))

    def test_budget_does_not_reset_on_repair_push_or_base_update(self):
        for index in range(3):
            self.pr["head"] = str(index) * 40
            self.pr["base"] = str(index + 3) * 40
            TRIGGER.finish(self.db, self.start(), "thr_owner", "blocked")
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

    def test_pending_or_untrusted_pr_does_not_consume_budget(self):
        for candidate in [dict(self.pr, dispatchable=False), dict(self.pr, author="stranger"),
                          {key: value for key, value in self.pr.items() if key != "dispatchable"}]:
            self.assertEqual(TRIGGER.dispatch(self.db, self.config, [candidate], lambda *_: self.fail("Unsafe dispatch")), [])
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)

    def test_candidate_fingerprint_tracks_review_and_revision_changes(self):
        original = TRIGGER.fingerprint(self.config, self.pr)
        for key, value in [("head", "c" * 40), ("base", "d" * 40),
                           ("unresolved_threads", ["thread-new"]), ("blocking_reviews", ["reviewer"])]:
            self.assertNotEqual(original, TRIGGER.fingerprint(self.config, dict(self.pr, **{key: value})))


if __name__ == "__main__":
    unittest.main()
