"""Offline, deterministic git fixtures for the read-only upstream drift check."""
import copy
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("skill_upstream_drift", ROOT / "scripts/skill_upstream_drift.py")
drift = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(drift)


class GitFixtures(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.git("init", "--quiet")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.write("skills/agents-sdk/SKILL.md", "imported\n" * 20)
        self.write("skills/agents-sdk/reference.md", "reference\n")
        self.write("skills/unimported/SKILL.md", "unimported\n")
        self.write("LICENSE", "fixture license\n")
        self.base = self.commit()
        self.lock = {
            "schema_version": 1,
            "repository": drift.UPSTREAM,
            "commit": self.base,
            "skills": ["agents-sdk"],
            "license_path": "licenses/cloudflare-skills-LICENSE",
            "files": {"skills/agents-sdk/SKILL.md": {}, "skills/agents-sdk/reference.md": {}},
            "overlays": {"skills/agents-sdk/SKILL.md": {"reason": "local routing"}},
        }

    def git(self, *args):
        env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-01T00:00:00+00:00",
                   GIT_COMMITTER_DATE="2026-01-01T00:00:00+00:00")
        return subprocess.check_output(["git", "-C", str(self.root), *args], env=env).decode().strip()

    def write(self, path, text):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)

    def commit(self):
        self.git("add", "--all")
        self.git("commit", "--quiet", "-m", "fixture")
        return self.git("rev-parse", "HEAD")

    def report(self):
        return drift.inspect(self.lock, self.root / ".git", self.commit())

    def test_unrelated_changes_are_clean(self):
        self.write("README.md", "unrelated\n")
        self.write("skills/unimported/new.md", "not imported\n")
        report = self.report()
        self.assertFalse(report["drift"])
        self.assertEqual(report["count"], 0)

    def test_imported_edit_add_delete_overlay_and_license(self):
        self.write("skills/agents-sdk/SKILL.md", "changed overlay upstream\n")
        self.write("skills/agents-sdk/new.md", "new reference\n")
        (self.root / "skills/agents-sdk/reference.md").unlink()
        self.write("LICENSE", "changed license\n")
        report = self.report()
        self.assertTrue(report["drift"])
        self.assertEqual(report["count"], 4)
        summary = report["body"]
        for text in ("overlay", "license", "new.md", "reference.md"):
            self.assertIn(text, summary)
        self.assertNotIn("licenses/cloudflare-skills-LICENSE", summary)

    def test_renamed_group_includes_new_files(self):
        (self.root / "skills/agents-sdk").rename(self.root / "skills/agents-next")
        self.write("skills/agents-next/new.md", "new after rename\n")
        report = self.report()
        self.assertIn("agents-next/new.md", report["body"])
        self.assertIn("R100", report["body"])
        self.assertIn("overlay", report["body"])

    def test_unrelated_head_advance_does_not_change_material_fingerprint(self):
        self.write("skills/agents-sdk/reference.md", "changed\n")
        first = self.report()
        self.write("README.md", "unrelated later commit\n")
        second = self.report()
        self.assertNotEqual(first["latest"], second["latest"])
        self.assertEqual(first["fingerprint"], second["fingerprint"])

    def test_same_path_different_content_is_material(self):
        self.write("skills/agents-sdk/reference.md", "first change\n")
        first = self.report()
        self.write("skills/agents-sdk/reference.md", "second change\n")
        self.assertNotEqual(first["fingerprint"], self.report()["fingerprint"])

    def test_complete_diff_but_bounded_safe_summary(self):
        for number in range(350):
            self.write(f"skills/agents-sdk/new-{number}.md", "new\n")
        self.write("skills/agents-sdk/<script>@someone`\n.md", "unsafe name\n")
        # This overlay sorts after every new file, but must be visible even in a bounded report.
        self.lock["overlays"]["skills/agents-sdk/reference.md"] = {"reason": "reviewed overlay"}
        self.write("skills/agents-sdk/reference.md", "upstream change\n")
        report = self.report()
        self.assertEqual(report["count"], 352)
        self.assertIn("skills/agents-sdk/reference.md", report["body"])
        self.assertLess(len(report["body"]), 20000)
        self.assertIn("additional paths omitted", report["body"])
        self.assertNotIn("<script>", report["body"])
        self.assertNotIn("@someone", report["body"])
        self.assertIn("&lt;script&gt;", report["body"])

    def test_path_limit_applies_after_html_expansion(self):
        rendered = drift.safe_path('"' * 400 + "@someone\n<script>")
        self.assertLessEqual(len(rendered), 253)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("@someone", rendered)

    def test_path_cannot_inject_markdown_links_or_code(self):
        rendered = drift.safe_path("[click](https://example.invalid)`**@someone")
        for syntax in ("[", "]", "(", ")", "`", "*", "@"):
            self.assertNotIn(syntax, rendered)
        self.assertIn("&#91;", rendered)

    def test_missing_commit_fails_not_clean(self):
        with self.assertRaises(subprocess.CalledProcessError):
            drift.inspect(self.lock, self.root / ".git", "f" * 40)

    def test_raw_parser_rejects_truncation(self):
        with self.assertRaises(ValueError):
            drift.parse_diff(b":100644 100644 " + b"a" * 40 + b" " + b"b" * 40 + b" R100\0old\0")


class FakeAPI:
    def __init__(self, issues=()):
        self.issues = copy.deepcopy(list(issues))
        self.writes = []

    def request(self, method, path, data=None):
        if method == "GET":
            page = int(parse_qs(urlsplit(path).query)["page"][0])
            return self.issues[(page - 1) * 100:page * 100]
        self.writes.append((method, path, data))
        if method == "POST":
            self.issues.append(dict(data, state="open", number=7,
                                    user={"login": drift.BOT, "type": "Bot"}))
        else:
            number = int(path.rsplit("/", 1)[1])
            next(issue for issue in self.issues if issue["number"] == number).update(data)
        return {}


class IssueFixtures(unittest.TestCase):
    def report(self, changed=True, fingerprint="a" * 64):
        return {"drift": changed, "fingerprint": fingerprint,
                "body": drift.MARKER + "\n" + drift.fingerprint_marker(fingerprint) + "\nfixture"}

    def test_create_noop_material_update_resolve_and_reoccur(self):
        api = FakeAPI()
        report = self.report()
        drift.sync_issue(api, report)
        self.assertEqual(api.writes[-1][0], "POST")
        drift.sync_issue(api, report)
        self.assertEqual(len(api.writes), 1)
        changed = self.report(fingerprint="b" * 64)
        drift.sync_issue(api, changed)
        self.assertEqual(api.writes[-1][2]["state"], "open")
        clean = self.report(False, "c" * 64)
        drift.sync_issue(api, clean)
        self.assertEqual(api.writes[-1][2]["state"], "closed")
        drift.sync_issue(api, clean)
        self.assertEqual(len(api.writes), 3)
        drift.sync_issue(api, report)
        self.assertEqual(api.writes[-1][2]["state"], "open")
        self.assertEqual(len(api.issues), 1)

    def test_clean_never_creates_issue(self):
        api = FakeAPI()
        drift.sync_issue(api, self.report(False))
        self.assertEqual(api.writes, [])

    def test_human_marker_and_pull_request_are_not_owned(self):
        rows = [dict(number=1, body=self.report()["body"], state="open",
                     user={"login": "human", "type": "User"}),
                dict(number=2, body=self.report()["body"], state="open",
                     user={"login": drift.BOT, "type": "Bot"}, pull_request={})]
        api = FakeAPI(rows)
        drift.sync_issue(api, self.report())
        self.assertEqual(api.writes[0][0], "POST")

    def test_duplicate_bot_markers_fail_closed(self):
        issue = dict(number=1, body=self.report()["body"], state="open",
                     user={"login": drift.BOT, "type": "Bot"})
        api = FakeAPI([issue, dict(issue, number=2)])
        with self.assertRaises(ValueError):
            drift.sync_issue(api, self.report())
        self.assertEqual(api.writes, [])

    def test_marker_discovery_paginates_closed_and_open_issues(self):
        rows = [dict(number=number, body="unrelated", state="closed",
                     user={"login": "human", "type": "User"}) for number in range(100)]
        rows.append(dict(number=101, body=self.report()["body"], state="open",
                         user={"login": drift.BOT, "type": "Bot"}))
        api = FakeAPI(rows)
        drift.sync_issue(api, self.report())
        self.assertEqual(api.writes, [])

    def test_publish_guard_rejects_dry_run_nondefault_and_other_repo(self):
        trusted = dict(GITHUB_REPOSITORY=drift.TARGET, GITHUB_REF="refs/heads/main",
                       GITHUB_EVENT_NAME="schedule")
        self.assertTrue(drift.trusted_write(trusted, {"repository": {"default_branch": "main", "private": False}}))
        for key, value in (("GITHUB_REF", "refs/heads/topic"),
                           ("GITHUB_REPOSITORY", "other/agent-platform"),
                           ("GITHUB_EVENT_NAME", "pull_request")):
            self.assertFalse(drift.trusted_write(dict(trusted, **{key: value}),
                                                {"repository": {"default_branch": "main", "private": False}}))
        manual = dict(trusted, GITHUB_EVENT_NAME="workflow_dispatch")
        event = {"repository": {"default_branch": "main", "private": False}, "inputs": {"dry_run": "true"}}
        self.assertFalse(drift.trusted_write(manual, event))
        event["inputs"]["dry_run"] = "false"
        self.assertTrue(drift.trusted_write(manual, event))


if __name__ == "__main__":
    unittest.main()
