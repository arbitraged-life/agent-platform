#!/usr/bin/env python3
"""Read-only Cloudflare tree comparison; issue writes require explicit trusted CI mode.

Only Git objects are fetched. Upstream files are never checked out or executed.
"""
import argparse
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import shutil
# qlty-ignore(bandit:B404): Resolved Git executes fixed tree-inspection/fetch argv without a shell; upstream content is never executed.
import subprocess
import tempfile

REPORT = runpy.run_path(str(Path(__file__).resolve().parent / "skills/upstream_drift_report.py"))
UPSTREAM = REPORT["UPSTREAM"]
MARKER = REPORT["MARKER"]
TARGET = "arbitraged-life/agent-platform"
BOT = "github-actions[bot]"
TITLE = "Cloudflare imported skills: upstream drift"
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_PINNED_FILES = 1000
MAX_PINNED_FILE_BYTES = 2 * 1024 * 1024
MAX_PINNED_TOTAL_BYTES = 32 * 1024 * 1024
SHA256 = re.compile(r"[0-9a-f]{64}\Z")


def git(git_dir, *args, input_bytes=None):
    executable = shutil.which("git")
    if executable is None:
        raise FileNotFoundError("Git executable not found on PATH")
    command = [str(Path(executable).resolve()), "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
               "-c", "protocol.ext.allow=never", "-c", "protocol.file.allow=never"]
    if git_dir is not None:
        command.append(f"--git-dir={git_dir}")
    # qlty-ignore(bandit:B603): Resolved Git, fixed subcommands, validated commit IDs and a constant upstream URL; argv only, no shell.
    return subprocess.check_output(command + list(args), input=input_bytes, timeout=180,
                                   env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))


def tree_entries(raw):
    """Parse the complete recursive ls-tree output without interpreting paths."""
    if not raw:
        return {}
    fields = raw.split(b"\0")
    if fields.pop() != b"":
        raise ValueError("Truncated pinned upstream tree")
    entries = {}
    for field in fields:
        try:
            metadata, path_bytes = field.split(b"\t", 1)
        except ValueError:
            raise ValueError("Malformed pinned upstream tree entry") from None
        parts = metadata.split()
        if (len(parts) != 4 or not re.fullmatch(rb"[0-7]{6}", parts[0])
                or parts[1] not in {b"blob", b"commit"}
                or not re.fullmatch(rb"[0-9a-f]{40}", parts[2])
                or (parts[1] == b"blob" and not parts[3].isdigit())
                or (parts[1] == b"commit" and parts[3] != b"-")):
            raise ValueError("Malformed pinned upstream tree entry")
        path = path_bytes.decode("utf-8", "surrogateescape")
        if not path or path in entries:
            raise ValueError("Malformed pinned upstream tree paths")
        entries[path] = (parts[0].decode(), parts[1].decode(), parts[2].decode(),
                         None if parts[3] == b"-" else int(parts[3]))
    return entries


def authenticate_pinned_content(lock, git_dir, entries):
    """Bind contributor-editable lock hashes to bytes in the pinned Git tree."""
    files = lock.get("files")
    if not isinstance(files, dict) or not files or len(files) > MAX_PINNED_FILES:
        raise ValueError("Invalid pinned upstream file inventory")
    targets = [("LICENSE", lock.get("license_sha256"), "license")]
    for path, hashes in sorted(files.items()):
        if not isinstance(path, str) or not isinstance(hashes, dict):
            raise ValueError("Invalid pinned upstream file hash")
        targets.append((path, hashes.get("upstream_sha256"), "content"))

    blobs = []
    total = 0
    for path, expected, label in targets:
        if not isinstance(expected, str) or not SHA256.fullmatch(expected):
            raise ValueError(f"Invalid pinned upstream {label} hash")
        entry = entries.get(path)
        if entry is None:
            raise ValueError("Lock paths no longer map to the pinned upstream tree")
        mode, kind, object_id, size = entry
        if mode not in {"100644", "100755"} or kind != "blob" or size is None:
            raise ValueError("Pinned upstream path is not a regular file: " + path)
        if size > MAX_PINNED_FILE_BYTES:
            raise ValueError("Pinned upstream file exceeds its size limit: " + path)
        total += size
        if total > MAX_PINNED_TOTAL_BYTES:
            raise ValueError("Pinned upstream content exceeds its total size limit")
        blobs.append((path, expected, label, object_id, size))

    request = b"".join((blob[3] + "\n").encode("ascii") for blob in blobs)
    response = git(git_dir, "cat-file", "--batch", input_bytes=request)
    offset = 0
    for path, expected, label, object_id, size in blobs:
        header_end = response.find(b"\n", offset)
        header = f"{object_id} blob {size}".encode("ascii")
        if header_end < 0 or response[offset:header_end] != header:
            raise ValueError("Malformed pinned upstream blob response")
        start = header_end + 1
        end = start + size
        if end >= len(response) or response[end:end + 1] != b"\n":
            raise ValueError("Truncated pinned upstream blob response")
        if hashlib.sha256(response[start:end]).hexdigest() != expected:
            raise ValueError(f"Pinned upstream {label} hash does not match lock: {path}")
        offset = end + 1
    if offset != len(response):
        raise ValueError("Unexpected pinned upstream blob response")


def inspect(lock, git_dir, latest):
    base = REPORT["validate_lock"](lock)
    latest = REPORT["commit"](latest)
    entries = tree_entries(git(git_dir, "ls-tree", "-r", "-z", "--long", base))
    REPORT["validate_inventory"](lock, set(entries))
    authenticate_pinned_content(lock, git_dir, entries)
    changes = REPORT["parse_diff"](git(
        git_dir, "diff", "--raw", "-z", "--no-abbrev", "--find-renames=50%",
        "-l0", "--no-ext-diff", "--no-textconv", base, latest, "--"))
    return REPORT["build_report"](lock, base, latest, changes)


class GitHub:
    def __init__(self, token):
        self.token = token

    def request(self, method, path, data=None):
        connection = http.client.HTTPSConnection("api.github.com", timeout=60)
        try:
            connection.request(method, path,
                               body=None if data is None else json.dumps(data).encode(),
                               headers={"Authorization": f"Bearer {self.token}",
                                        "Accept": "application/vnd.github+json",
                                        "X-GitHub-Api-Version": "2022-11-28",
                                        "Content-Type": "application/json",
                                        "User-Agent": "agent-platform-skill-drift"})
            response = connection.getresponse()
            if not 200 <= response.status < 300:
                raise RuntimeError(f"GitHub API {method} {path} failed with HTTP {response.status}")
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValueError("GitHub API JSON response exceeded its size limit")
            return json.loads(payload)
        finally:
            connection.close()


def is_owned_issue(issue):
    user = issue.get("user", {})
    return ("pull_request" not in issue and user.get("login") == BOT and user.get("type") == "Bot"
            and MARKER in (issue.get("body") or ""))


def owned_issue(api):
    owned = []
    for page in range(1, 21):
        rows = api.request("GET", f"/repos/{TARGET}/issues?state=all&creator=github-actions%5Bbot%5D&per_page=100&page={page}")
        owned.extend(issue for issue in rows if is_owned_issue(issue))
        if len(rows) < 100:
            break
    else:
        raise ValueError("Bot issue lookup exceeded its page limit; refusing an ambiguous write")
    if len(owned) > 1:
        raise ValueError("Multiple bot-owned drift markers; refusing ambiguous issue writes")
    return owned[0] if owned else None


def sync_issue(api, report):
    issue = owned_issue(api)
    desired = "open" if report["drift"] else "closed"
    if issue is None:
        if report["drift"]:
            api.request("POST", f"/repos/{TARGET}/issues", dict(title=TITLE, body=report["body"]))
        return
    unchanged = REPORT["fingerprint_marker"](report["fingerprint"]) in (issue.get("body") or "")
    if unchanged and issue["state"] == desired:
        return
    data = dict(title=TITLE, body=report["body"], state=desired)
    if issue["state"] != desired and desired == "closed":
        data["state_reason"] = "completed"
    api.request("PATCH", f"/repos/{TARGET}/issues/{issue['number']}", data)


def trusted_write(environment, event):
    repository = event.get("repository", {})
    if (environment.get("GITHUB_REPOSITORY") != TARGET or repository.get("private") is not False
            or environment.get("GITHUB_REF") != "refs/heads/" + repository.get("default_branch", "")):
        return False
    name = environment.get("GITHUB_EVENT_NAME")
    return name == "schedule" or (name == "workflow_dispatch"
                                   and event.get("inputs", {}).get("dry_run") == "false")


def publish():
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    if not trusted_write(os.environ, event):
        raise ValueError("Issue writes require a trusted default-branch run with dry_run=false")
    report = json.loads(os.environ["DRIFT_REPORT_JSON"])
    if (not isinstance(report["drift"], bool) or not re.fullmatch(r"[0-9a-f]{64}", report["fingerprint"])
            or len(report["body"]) > 20000 or not report["body"].startswith(MARKER + "\n")
            or REPORT["fingerprint_marker"](report["fingerprint"]) not in report["body"]):
        raise ValueError("Malformed trusted drift report")
    sync_issue(GitHub(os.environ["GITHUB_TOKEN"]), report)


def read_report(lock, git_dir, latest):
    if git_dir:
        return inspect(lock, git_dir.resolve(), latest)
    if lock.get("repository") != UPSTREAM:
        raise ValueError("Unexpected upstream source")
    base = REPORT["commit"](lock["commit"])
    latest = REPORT["commit"](git(None, "ls-remote", UPSTREAM, "HEAD").decode().split()[0])
    with tempfile.TemporaryDirectory(prefix="skill-upstream-drift-") as directory:
        git_dir = Path(directory) / "objects.git"
        git(None, "init", "--bare", "--quiet", str(git_dir))
        git(git_dir, "fetch", "--quiet", "--no-tags", "--depth=1", UPSTREAM, base, latest)
        return inspect(lock, git_dir, latest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=Path("skills/upstream-lock.json"))
    parser.add_argument("--git-dir", type=Path, help="Read existing Git objects only; never fetch")
    parser.add_argument("--latest", help="Immutable fixture/offline commit; requires --git-dir")
    parser.add_argument("--github-output", action="store_true", help="Emit bounded report as a job output")
    parser.add_argument("--publish", action="store_true", help="Explicit trusted CI issue reconciliation")
    args = parser.parse_args()
    if args.publish:
        publish()
        return
    if bool(args.git_dir) != bool(args.latest):
        parser.error("--git-dir and --latest must be supplied together")
    lock = json.loads(args.lock.read_text())
    report = read_report(lock, args.git_dir, args.latest)
    print(report["body"], end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
            output.write(report["body"])
    if args.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write("report=" + json.dumps(report, ensure_ascii=True, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
