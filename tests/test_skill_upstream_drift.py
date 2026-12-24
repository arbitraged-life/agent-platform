"""Offline, deterministic git fixtures for the read-only upstream drift check."""
import copy
import hashlib
import html
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
# qlty-ignore(bandit:B404): Resolved Git runs test-owned temporary-repository fixture argv without a shell.
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("skill_upstream_drift", ROOT / "scripts/skill_upstream_drift.py")
drift = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(drift)
REPORT = runpy.run_path(str(ROOT / "scripts/skills/upstream_drift_report.py"))


class GitFixtures(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        executable = shutil.which("git")
        if executable is None:
            self.fail("Git executable is required for upstream drift fixtures")
        self.git_executable = str(Path(executable).resolve())
        self.git("init", "--quiet")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.write("skills/agents-sdk/SKILL.md", "imported\n" * 20)
        self.write("skills/agents-sdk/reference.md", "reference\n")
        self.write("skills/unimported/SKILL.md", "unimported\n")
        self.write("LICENSE", "fixture license\n")
        self.base = self.commit()
        skill_hash = hashlib.sha256(("imported\n" * 20).encode()).hexdigest()
        local_skill_hash = hashlib.sha256(b"reviewed local overlay\n").hexdigest()
        reference_hash = hashlib.sha256(b"reference\n").hexdigest()
        self.lock = {
            "schema_version": 1,
            "repository": drift.UPSTREAM,
            "commit": self.base,
            "skills": ["agents-sdk"],
            "license_path": "licenses/cloudflare-skills-LICENSE",
            "license_sha256": hashlib.sha256(b"fixture license\n").hexdigest(),
            "files": {
                "skills/agents-sdk/SKILL.md": {
                    "upstream_sha256": skill_hash,
                    "sha256": local_skill_hash,
                },
                "skills/agents-sdk/reference.md": {
                    "upstream_sha256": reference_hash,
                    "sha256": reference_hash,
                },
            },
            "overlays": {"skills/agents-sdk/SKILL.md": {
                "reason": "local routing", "sha256": local_skill_hash,
            }},
        }

    def git(self, *args):
        env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-01T00:00:00+00:00",
                   GIT_COMMITTER_DATE="2026-01-01T00:00:00+00:00")
        # qlty-ignore(bandit:B603): Resolved Git with literal commands, test-owned argv and local fixture paths; no shell.
        return subprocess.check_output([self.git_executable, "-C", str(self.root), *args], env=env).decode().strip()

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

    def test_forged_local_and_upstream_hashes_fail(self):
        lock = copy.deepcopy(self.lock)
        forged = hashlib.sha256(b"forged imported instructions\n").hexdigest()
        lock["files"]["skills/agents-sdk/reference.md"].update(
            sha256=forged, upstream_sha256=forged)
        with self.assertRaisesRegex(ValueError, "Pinned upstream content hash does not match lock"):
            drift.inspect(lock, self.root / ".git", self.base)

    def test_forged_retained_license_hash_fails(self):
        lock = copy.deepcopy(self.lock)
        lock["license_sha256"] = hashlib.sha256(b"forged license\n").hexdigest()
        with self.assertRaisesRegex(ValueError, "Pinned upstream license hash does not match lock"):
            drift.inspect(lock, self.root / ".git", self.base)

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

    def test_removed_group_stays_visible_without_guessing_unrelated_replacement(self):
        (self.root / "skills/agents-sdk/SKILL.md").unlink()
        (self.root / "skills/agents-sdk/reference.md").unlink()
        self.write("skills/unrelated-new/SKILL.md", "different skill\n")
        self.write("skills/unrelated-new/guide.md", "different guide\n")
        report = self.report()
        self.assertTrue(report["drift"])
        self.assertEqual(report["count"], 2)
        self.assertIn("D:", report["body"])
        self.assertNotIn("unrelated-new", report["body"])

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
        rendered = REPORT["safe_path"]('"' * 400 + "@someone\n<script>")
        self.assertLessEqual(len(rendered), 253)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("@someone", rendered)
        path = "!" * 400
        rendered = REPORT["safe_path"](path)
        visible = html.unescape(rendered.removeprefix("<code>").removesuffix("</code>"))
        self.assertTrue(visible.endswith("..."))
        self.assertTrue(json.dumps(path).startswith(visible[:-3]))

    def test_path_cannot_inject_markdown_links_or_code(self):
        rendered = REPORT["safe_path"]("[click](https://example.invalid)`**@someone~~hidden~~")
        for syntax in ("[", "]", "(", ")", "`", "*", "@", "~"):
            self.assertNotIn(syntax, rendered)
        self.assertIn("&#91;", rendered)

    def test_apostrophes_survive_report_rendering(self):
        path = "skills/agents-sdk/author's-guide.md"
        self.write(path, "review\n")
        body = self.report()["body"]
        self.assertIn(json.dumps(path), html.unescape(body))

    def test_missing_commit_fails_not_clean(self):
        with self.assertRaises(subprocess.CalledProcessError):
            drift.inspect(self.lock, self.root / ".git", "f" * 40)

    def test_raw_parser_rejects_truncation(self):
        with self.assertRaises(ValueError):
            REPORT["parse_diff"](b":100644 100644 " + b"a" * 40 + b" " + b"b" * 40 + b" R100\0old\0")

    def test_material_fingerprint_uses_sorted_changes(self):
        self.write("skills/agents-sdk/second.md", "second\n")
        self.write("skills/agents-sdk/first.md", "first\n")
        latest = self.commit()
        changes = REPORT["parse_diff"](drift.git(
            self.root / ".git", "diff", "--raw", "-z", "--no-abbrev", self.base, latest))
        first = REPORT["build_report"](self.lock, self.base, latest, changes)
        second = REPORT["build_report"](self.lock, self.base, latest, list(reversed(changes)))
        self.assertEqual(first, second)

    def test_lock_validation_rejects_invalid_source_commit_and_groups(self):
        changes = ({"schema_version": 2}, {"repository": "https://example.invalid/skills"},
                   {"commit": "--help"}, {"skills": []}, {"skills": ["../outside"]})
        for change in changes:
            with self.subTest(change=change):
                with self.assertRaises(ValueError):
                    drift.inspect(dict(self.lock, **change), self.root / ".git", self.base)

    def test_lock_inventory_must_match_pinned_tree(self):
        lock = copy.deepcopy(self.lock)
        lock["files"]["skills/agents-sdk/missing.md"] = {}
        with self.assertRaisesRegex(ValueError, "pinned upstream tree"):
            drift.inspect(lock, self.root / ".git", self.base)

    def test_raw_parser_preserves_header_object_and_path_validation(self):
        header = b":100644 100644 " + b"a" * 40 + b" " + b"b" * 40 + b" M"
        invalid = (header + b"\0path", b"invalid\0path\0",
                   header.replace(b":100644", b":999999") + b"\0path\0",
                   header.replace(b" 100644 ", b" 999999 ") + b"\0path\0",
                   header.replace(b"a" * 40, b"g" * 40) + b"\0path\0",
                   header[:-1] + b"Q\0path\0", header + b"\0", header + b"\0\0")
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    REPORT["parse_diff"](raw)


class FakeAPI:
    def __init__(self, issues=()):
        self.issues = copy.deepcopy(list(issues))
        self.writes = []

    def query_issues(self, path):
        query = parse_qs(urlsplit(path).query)
        page = int(query["page"][0])
        state = query.get("state", ["open"])[0]
        creator = query.get("creator", [None])[0]
        rows = self.issues
        if state != "all":
            rows = [issue for issue in rows if issue["state"] == state]
        if creator is not None:
            rows = [issue for issue in rows if issue["user"]["login"] == creator]
        return rows[(page - 1) * 100:page * 100]

    def request(self, method, path, data=None):
        if method == "GET":
            return self.query_issues(path)
        self.writes.append((method, path, data))
        if method == "POST":
            self.issues.append(dict(data, state="open", number=7,
                                    user={"login": drift.BOT, "type": "Bot"}))
        else:
            number = int(path.rsplit("/", 1)[1])
            if data.get("state") == "open" and "state_reason" in data:
                raise ValueError("Reopening must omit state_reason")
            if "state_reason" in data and data["state_reason"] != "completed":
                raise ValueError("Closing must use completed")
            next(issue for issue in self.issues if issue["number"] == number).update(data)
        return {}


class IssueFixtures(unittest.TestCase):
    def report(self, changed=True, fingerprint="a" * 64):
        return {"drift": changed, "fingerprint": fingerprint,
                "body": drift.MARKER + "\n" + REPORT["fingerprint_marker"](fingerprint) + "\nfixture"}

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
        self.assertEqual(api.writes[-1][2]["state_reason"], "completed")
        drift.sync_issue(api, clean)
        self.assertEqual(len(api.writes), 3)
        drift.sync_issue(api, report)
        self.assertEqual(api.writes[-1][2]["state"], "open")
        self.assertNotIn("state_reason", api.writes[-1][2])
        self.assertEqual(len(api.issues), 1)

    def test_clean_never_creates_issue(self):
        api = FakeAPI()
        drift.sync_issue(api, self.report(False))
        self.assertEqual(api.writes, [])

    def test_human_marker_and_pull_request_are_not_owned(self):
        rows = [dict(number=1, body=self.report()["body"], state="open",
                     user={"login": "human", "type": "User"}),
                dict(number=2, body=self.report()["body"], state="open",
                     user={"login": drift.BOT, "type": "Bot"}, pull_request={}),
                dict(number=3, body=self.report()["body"], state="open",
                     user={"login": drift.BOT, "type": "User"})]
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
                     user={"login": drift.BOT, "type": "Bot"}) for number in range(100)]
        rows.append(dict(number=101, body=self.report()["body"], state="open",
                         user={"login": drift.BOT, "type": "Bot"}))
        api = FakeAPI(rows)
        drift.sync_issue(api, self.report())
        self.assertEqual(api.writes, [])

    def test_issue_lookup_page_limit_refuses_writes(self):
        issue = dict(body="unrelated", state="open",
                     user={"login": drift.BOT, "type": "Bot"})
        api = FakeAPI([dict(issue, number=number) for number in range(2000)])
        with self.assertRaisesRegex(ValueError, "page limit"):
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

    def test_publish_rejects_dry_run_before_constructing_api(self):
        event = {"repository": {"default_branch": "main", "private": False},
                 "inputs": {"dry_run": "true"}}
        with tempfile.TemporaryDirectory() as directory:
            event_path = Path(directory) / "event.json"
            event_path.write_text(json.dumps(event))
            environment = dict(GITHUB_EVENT_PATH=str(event_path), GITHUB_REPOSITORY=drift.TARGET,
                               GITHUB_REF="refs/heads/main", GITHUB_EVENT_NAME="workflow_dispatch")
            with patch.dict(os.environ, environment, clear=True), patch.object(drift, "GitHub") as api:
                with self.assertRaisesRegex(ValueError, "trusted default-branch"):
                    drift.publish()
            api.assert_not_called()


class RequestFixtures(unittest.TestCase):
    def test_http_status_errors_do_not_follow_redirects(self):
        for status in (302, 401, 422, 503):
            with self.subTest(status=status):
                with patch.object(drift.http.client, "HTTPSConnection") as connect:
                    connection = connect.return_value
                    connection.getresponse.return_value = Mock(status=status)
                    with self.assertRaisesRegex(RuntimeError, f"HTTP {status}"):
                        drift.GitHub("fixture-token").request("PATCH", "/issues/7", {"state": "open"})
                self.assertEqual(connection.request.call_count, 1)
                connection.close.assert_called_once()

    def test_json_response_size_is_bounded(self):
        response = Mock(status=200)
        response.read.return_value = b" " * (drift.MAX_RESPONSE_BYTES + 1)
        with patch.object(drift.http.client, "HTTPSConnection") as connect:
            connect.return_value.getresponse.return_value = response
            with self.assertRaisesRegex(ValueError, "size limit"):
                drift.GitHub("fixture-token").request("GET", "/issues")
        response.read.assert_called_once_with(drift.MAX_RESPONSE_BYTES + 1)

    def test_json_request_and_malformed_response(self):
        response = Mock(status=201)
        response.read.return_value = b"not json"
        with patch.object(drift.http.client, "HTTPSConnection") as connect:
            connection = connect.return_value
            connection.getresponse.return_value = response
            with self.assertRaises(json.JSONDecodeError):
                drift.GitHub("fixture-token").request("POST", "/issues", {"title": "fixture"})
        connection.close.assert_called_once()

    def test_git_missing_executable_fails_explicitly(self):
        with patch.object(drift.shutil, "which", return_value=None):
            with self.assertRaisesRegex(FileNotFoundError, "Git executable"):
                drift.git(None, "--version")


if __name__ == "__main__":
    unittest.main()
