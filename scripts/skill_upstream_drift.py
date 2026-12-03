#!/usr/bin/env python3
"""Read-only Cloudflare tree comparison; issue writes require explicit trusted CI mode.

Only Git objects are fetched. Upstream files are never checked out or executed.
"""
import argparse
import hashlib
import html
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import urllib.request

UPSTREAM = "https://github.com/cloudflare/skills"
TARGET = "arbitraged-life/agent-platform"
BOT = "github-actions[bot]"
MARKER = "<!-- agent-platform:cloudflare-skill-drift:v1 -->"
TITLE = "Cloudflare imported skills: upstream drift"
SHA = re.compile(r"[0-9a-f]{40}\Z")
MAX_PATHS = 30


def git(git_dir, *args):
    command = ["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=",
               "-c", "protocol.ext.allow=never", "-c", "protocol.file.allow=never"]
    if git_dir is not None:
        command.append(f"--git-dir={git_dir}")
    return subprocess.check_output(command + list(args), timeout=180,
                                   env=dict(os.environ, GIT_TERMINAL_PROMPT="0"))


def commit(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("Expected an immutable 40-character Git commit")
    return value


def parse_diff(raw):
    """Parse complete NUL-delimited raw Git output, including both rename paths."""
    if not raw:
        return []
    fields = raw.split(b"\0")
    if fields.pop() != b"":
        raise ValueError("Truncated Git diff")
    changes = []
    index = 0
    while index < len(fields):
        header = fields[index].decode("ascii").split()
        index += 1
        if len(header) != 5 or not re.fullmatch(r":[0-7]{6}", header[0]):
            raise ValueError("Malformed Git diff header")
        old_mode, mode, old_blob, blob, status = header
        if not re.fullmatch(r"[0-7]{6}", mode) or not SHA.fullmatch(old_blob) or not SHA.fullmatch(blob):
            raise ValueError("Malformed Git diff objects")
        if not re.fullmatch(r"[AMDT]|[RC][0-9]{1,3}", status):
            raise ValueError("Unsupported Git diff status")
        count = 2 if status[0] in "RC" else 1
        if index + count > len(fields) or any(not field for field in fields[index:index + count]):
            raise ValueError("Truncated Git diff paths")
        paths = [field.decode("utf-8", "surrogateescape") for field in fields[index:index + count]]
        index += count
        changes.append(dict(status=status, old_path=paths[0], path=paths[-1],
                            old_blob=old_blob, blob=blob, old_mode=old_mode[1:], mode=mode))
    return changes


def fingerprint_marker(value):
    return f"<!-- material-sha256:{value} -->"


def safe_path(path):
    # Escape controls/bidi/invalid UTF-8, HTML, mentions and Markdown syntax before
    # bounding the rendered text. Inline HTML alone does not disable Markdown.
    text = json.dumps(path, ensure_ascii=True).replace("@", "\\u0040")
    escaped = html.escape(text).translate(
        {ord(char): f"&#{ord(char)};" for char in "\\`*_[]!|{}():"})
    if len(escaped) > 240:
        escaped = escaped[:237] + "..."
    return "<code>" + escaped + "</code>"


def inspect(lock, git_dir, latest):
    if lock.get("schema_version") != 1 or lock.get("repository") != UPSTREAM:
        raise ValueError("Unsupported upstream lock source/schema")
    base, latest = commit(lock["commit"]), commit(latest)
    groups = lock["skills"]
    if not groups or any(not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", group) for group in groups):
        raise ValueError("Invalid imported skill groups")
    # Cloudflare skills/<name>/... matches the import layout. The retained local
    # licenses/cloudflare-skills-LICENSE maps to the upstream root LICENSE.
    inventory = set(git(git_dir, "ls-tree", "-r", "-z", "--name-only", base).decode(
        "utf-8", "surrogateescape").rstrip("\0").split("\0"))
    expected = set(lock["files"]) | set(lock["overlays"]) | {"LICENSE"}
    expected.update(f"skills/{group}/SKILL.md" for group in groups)
    if not expected.issubset(inventory):
        raise ValueError("Lock paths no longer map to the pinned upstream tree")
    changes = parse_diff(git(git_dir, "diff", "--raw", "-z", "--no-abbrev", "--find-renames=50%",
                             "-l0", "--no-ext-diff", "--no-textconv", base, latest, "--"))
    prefixes = {f"skills/{group}/" for group in groups}
    entrypoints = {prefix + "SKILL.md" for prefix in prefixes}
    # A renamed entrypoint establishes a new group root, so additions alongside
    # the renamed skill are not lost even when outside the old imported prefix.
    for change in changes:
        if (change["status"].startswith("R")
                and change["old_path"] in entrypoints
                and change["path"].endswith("/SKILL.md")):
            prefixes.add(change["path"][:-len("SKILL.md")])
    overlays = set(lock["overlays"])
    roots = tuple(prefixes)
    relevant = []
    for change in changes:
        paths = {change["old_path"], change["path"]}
        if any(path == "LICENSE" or path in overlays or path.startswith(roots) for path in paths):
            change["overlay"] = bool(paths & overlays)
            change["license"] = "LICENSE" in paths
            relevant.append(change)
    # License and overlay changes still need review when the ordinary file list is truncated.
    relevant.sort(key=lambda change: (not change["license"], not change["overlay"],
                                      change["old_path"], change["path"], change["status"]))
    # Deliberately omit latest: unrelated upstream commits must not notify again.
    material = json.dumps(relevant, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    fingerprint = hashlib.sha256(material.encode("ascii")).hexdigest()
    lines = [MARKER, fingerprint_marker(fingerprint), "", "## Cloudflare imported skill drift", "",
             f"Pinned source: [{base[:12]}]({UPSTREAM}/commit/{base})",
             f"Observed upstream HEAD: [{latest[:12]}]({UPSTREAM}/commit/{latest})",
             f"[Exact two-tree comparison]({UPSTREAM}/compare/{base}..{latest})", ""]
    if relevant:
        lines += [f"**{len(relevant)} relevant changed paths** (not all upstream changes).", "",
                  f"Overlays affected: {sum(c['overlay'] for c in relevant)}; "
                  f"upstream license changed: {'yes' if any(c['license'] for c in relevant) else 'no'}.", ""]
        for change in relevant[:MAX_PATHS]:
            label = " (overlay review)" if change["overlay"] else ""
            label += " (license review)" if change["license"] else ""
            path = safe_path(change["old_path"])
            if change["path"] != change["old_path"]:
                path += " → " + safe_path(change["path"])
            lines.append(f"- {change['status']}: {path}{label}")
        if len(relevant) > MAX_PATHS:
            lines.append(f"- {len(relevant) - MAX_PATHS} additional paths omitted from this bounded summary.")
        lines += ["", "Review the full immutable Git diff before explicitly updating the lock, imports,",
                  "retained license and overlays. This check never imports or executes upstream code."]
    else:
        lines.append("No relevant upstream drift remains; this tracking issue is resolved.")
    return dict(drift=bool(relevant), count=len(relevant), base=base, latest=latest,
                fingerprint=fingerprint, body="\n".join(lines) + "\n")


class GitHub:
    def __init__(self, token):
        self.token = token

    def request(self, method, path, data=None):
        request = urllib.request.Request("https://api.github.com" + path, method=method,
                                         data=None if data is None else json.dumps(data).encode(),
                                         headers={"Authorization": f"Bearer {self.token}",
                                                  "Accept": "application/vnd.github+json",
                                                  "X-GitHub-Api-Version": "2022-11-28",
                                                  "Content-Type": "application/json",
                                                  "User-Agent": "agent-platform-skill-drift"})
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.load(response)


def sync_issue(api, report):
    owned = []
    for page in range(1, 21):
        rows = api.request("GET", f"/repos/{TARGET}/issues?state=all&creator=github-actions%5Bbot%5D&per_page=100&page={page}")
        for issue in rows:
            user = issue.get("user", {})
            if ("pull_request" not in issue and user.get("login") == BOT and user.get("type") == "Bot"
                    and MARKER in (issue.get("body") or "")):
                owned.append(issue)
        if len(rows) < 100:
            break
    else:
        raise ValueError("Bot issue lookup exceeded its page limit; refusing an ambiguous write")
    if len(owned) > 1:
        raise ValueError("Multiple bot-owned drift markers; refusing ambiguous issue writes")
    desired = "open" if report["drift"] else "closed"
    if not owned:
        if report["drift"]:
            api.request("POST", f"/repos/{TARGET}/issues", dict(title=TITLE, body=report["body"]))
        return
    issue = owned[0]
    unchanged = fingerprint_marker(report["fingerprint"]) in (issue.get("body") or "")
    if unchanged and issue["state"] == desired:
        return
    data = dict(title=TITLE, body=report["body"], state=desired)
    if issue["state"] != desired:
        data["state_reason"] = "completed" if desired == "closed" else "reopened"
    api.request("PATCH", f"/repos/{TARGET}/issues/{issue['number']}", data)


def trusted_write(environment, event):
    repository = event.get("repository", {})
    if (environment.get("GITHUB_REPOSITORY") != TARGET or repository.get("private") is not False
            or environment.get("GITHUB_REF") != "refs/heads/" + repository.get("default_branch", "")):
        return False
    name = environment.get("GITHUB_EVENT_NAME")
    return name == "schedule" or (name == "workflow_dispatch"
                                   and event.get("inputs", {}).get("dry_run") == "false")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", type=Path, default=Path("skills/upstream-lock.json"))
    parser.add_argument("--git-dir", type=Path, help="Read existing Git objects only; never fetch")
    parser.add_argument("--latest", help="Immutable fixture/offline commit; requires --git-dir")
    parser.add_argument("--github-output", action="store_true", help="Emit bounded report as a job output")
    parser.add_argument("--publish", action="store_true", help="Explicit trusted CI issue reconciliation")
    args = parser.parse_args()
    if args.publish:
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        if not trusted_write(os.environ, event):
            raise ValueError("Issue writes require a trusted default-branch run with dry_run=false")
        report = json.loads(os.environ["DRIFT_REPORT_JSON"])
        if (not isinstance(report["drift"], bool) or not re.fullmatch(r"[0-9a-f]{64}", report["fingerprint"])
                or len(report["body"]) > 20000 or not report["body"].startswith(MARKER + "\n")
                or fingerprint_marker(report["fingerprint"]) not in report["body"]):
            raise ValueError("Malformed trusted drift report")
        sync_issue(GitHub(os.environ["GITHUB_TOKEN"]), report)
        return
    if bool(args.git_dir) != bool(args.latest):
        parser.error("--git-dir and --latest must be supplied together")
    lock = json.loads(args.lock.read_text())
    if args.git_dir:
        report = inspect(lock, args.git_dir.resolve(), args.latest)
    else:
        if lock.get("repository") != UPSTREAM:
            raise ValueError("Unexpected upstream source")
        base = commit(lock["commit"])
        latest = commit(git(None, "ls-remote", UPSTREAM, "HEAD").decode().split()[0])
        with tempfile.TemporaryDirectory(prefix="skill-upstream-drift-") as directory:
            git_dir = Path(directory) / "objects.git"
            git(None, "init", "--bare", "--quiet", str(git_dir))
            git(git_dir, "fetch", "--quiet", "--no-tags", "--depth=1", UPSTREAM, base, latest)
            report = inspect(lock, git_dir, latest)
    print(report["body"], end="")
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as output:
            output.write(report["body"])
    if args.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write("report=" + json.dumps(report, ensure_ascii=True, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
