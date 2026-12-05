#!/usr/bin/env python3
"""Fail-closed GitHub PR gates; evidence is controller-attested, not authentication.

No reviews, statuses, branch rules or approvals are synthesized. Callers own
operational policy and independent agent execution. Unsupported branch rules
refuse automation rather than guessing how to satisfy them.
"""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
import re
import selectors
import shutil
import stat
# qlty-ignore(bandit:B404): Fixed GitHub CLI argv with bounded pipes; never executes candidate code or a shell.
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote

MAX_RECEIPT_BYTES = 256 * 1024
MAX_API_BYTES = 4 * 1024 * 1024
MAX_API_CALLS = 250
MAX_PAGES = 20
PAGE_SIZE = 100
STALE_CHECK_SECONDS = 60 * 60
HOLD_LABELS = {"sdlc:hold", "review-remediation:hold", "do-not-merge"}
SHA = re.compile(r"[0-9a-f]{40}")
REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
LOGIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*(?:\[bot\])?")
CI_WORKFLOW = ".github/workflows/ci.yml"
PROTECTED_PATHS = (".mergify.yml", "AGENTS.md", "SECURITY.md",
                   ".github/workflows", ".github/actions", ".github/instructions", "scripts/pr")
PROTECTED_KEYS = tuple(path.casefold() for path in PROTECTED_PATHS)
INSTRUCTION_NAMES = {"agents.md", "agents.override.md", "claude.md", "claude.local.md",
                     "gemini.md", "copilot-instructions.md"}


class Refusal(Exception):
    """A missing proof, unsafe state, or unreadable authoritative source."""


def require(condition, message):
    if not condition:
        raise Refusal(message)


def strict_json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            require(key not in result, "duplicate JSON key")
            result[key] = value
        return result

    try:
        return json.loads(raw, object_pairs_hook=pairs,
                          parse_constant=lambda _: (_ for _ in ()).throw(Refusal("nonfinite JSON value")))
    except (ValueError, RecursionError) as error:
        raise Refusal("invalid JSON") from error


class GhClient:
    """Fixed argv, no shell; finite call/time/response limits, including stderr."""

    def __init__(self):
        self.executable = shutil.which("gh")
        require(self.executable is not None, "gh CLI is unavailable")
        self.calls = 0

    def api(self, path, method="GET", fields=None):
        require(method in {"GET", "POST", "PUT"}, "unsupported API method")
        require(isinstance(path, str) and not path.startswith(("-", "/")), "invalid API path")
        self.calls += 1
        require(self.calls <= MAX_API_CALLS, "API call bound exceeded")
        argv = [self.executable, "api", "--hostname", "github.com", "--method", method,
                "-H", "Accept: application/vnd.github+json",
                "-H", "X-GitHub-Api-Version: 2022-11-28", path]
        payload = None
        if fields is not None:
            payload = json.dumps(fields, allow_nan=False).encode()
            require(len(payload) <= MAX_RECEIPT_BYTES, "API request exceeds bound")
            argv += ["--input", "-"]
        environment = dict(os.environ, GH_PROMPT_DISABLED="1", GIT_TERMINAL_PROMPT="0", GH_HOST="github.com")
        output = bytearray()
        errors = bytearray()
        request = None
        try:
            if payload is not None:
                request = tempfile.TemporaryFile()
                request.write(payload)
                request.seek(0)
            # qlty-ignore(bandit:B603): gh is resolved to an absolute executable; endpoint/JSON argv are validated and no shell is used.
            with subprocess.Popen(argv, stdin=request if request is not None else subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment) as process:
                try:
                    deadline = time.monotonic() + 30
                    with selectors.DefaultSelector() as selector:
                        selector.register(process.stdout, selectors.EVENT_READ, output)
                        selector.register(process.stderr, selectors.EVENT_READ, errors)
                        while selector.get_map():
                            require(time.monotonic() < deadline, "GitHub API timed out")
                            for key, _ in selector.select(timeout=0.1):
                                chunk = os.read(key.fileobj.fileno(), 65536)
                                if not chunk:
                                    selector.unregister(key.fileobj)
                                else:
                                    key.data.extend(chunk)
                                    require(len(output) + len(errors) <= MAX_API_BYTES,
                                            "GitHub API response exceeds bound")
                    code = process.wait(timeout=max(0.01, deadline - time.monotonic()))
                    require(code == 0, "GitHub API request denied or failed: " + path.split("?")[0])
                except BaseException:
                    process.kill()
                    process.wait()
                    raise
        except (OSError, subprocess.SubprocessError) as error:
            raise Refusal("GitHub CLI execution failed") from error
        finally:
            if request is not None:
                request.close()
        return None if not output and method == "POST" else strict_json(output)

    def graphql(self, query, variables):
        result = self.api("graphql", "POST", {"query": query, "variables": variables})
        require(isinstance(result, dict) and not result.get("errors") and isinstance(result.get("data"), dict),
                "GraphQL response missing data or contains errors")
        return result["data"]


SNAPSHOT_QUERY = """
query Lifecycle($owner:String!, $name:String!, $number:Int!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    squashMergeAllowed mergeCommitAllowed
    defaultBranchRef {
      name target { oid }
      branchProtectionRule {
        requiresStatusChecks requiresStrictStatusChecks requiredStatusChecks { context app { databaseId } }
        requiresApprovingReviews requiredApprovingReviewCount requiresCodeOwnerReviews
        dismissesStaleReviews requiresCommitSignatures requiresLinearHistory
      }
    }
    pullRequest(number:$number) {
      id reviewDecision
      reviewThreads(first:100, after:$cursor) {
        nodes { id isResolved isOutdated }
        pageInfo { hasNextPage endCursor }
      }
    }
  }
}
"""
DISCUSSION_QUERY = """
query Discussion($id:ID!) {
  node(id:$id) {
    ... on PullRequestReviewThread {
      id isResolved pullRequest { number repository { nameWithOwner } }
      comments(last:1) { nodes { id } }
    }
  }
}
"""
REPLY_MUTATION = """
mutation Reply($id:ID!, $body:String!) {
  addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id, body:$body}) {
    comment { id }
  }
}
"""
RESOLVE_MUTATION = """
mutation Resolve($id:ID!) {
  resolveReviewThread(input:{threadId:$id}) { thread { id isResolved } }
}
"""


def validate_target(repository, number, author):
    require(isinstance(repository, str) and REPOSITORY.fullmatch(repository) is not None,
            "repository must be OWNER/REPO")
    require(type(number) is int and 0 < number < 2 ** 31, "invalid PR number")
    require(isinstance(author, str) and len(author) <= 100 and LOGIN.fullmatch(author) is not None,
            "invalid trusted author login")


def pages(client, path, key=None, *, page_size=PAGE_SIZE):
    result = []
    for page in range(1, MAX_PAGES + 1):
        separator = "&" if "?" in path else "?"
        data = client.api(f"{path}{separator}per_page={page_size}&page={page}")
        values = data[key] if key else data
        require(isinstance(values, list) and len(values) <= page_size, "invalid API page")
        result.extend(values)
        if len(values) < page_size:
            if key and "total_count" in data:
                require(type(data["total_count"]) is int and data["total_count"] == len(result),
                        "incomplete API pagination")
            return result
    raise Refusal("API pagination bound exceeded")


def snapshot(client, repository, number):
    owner, name = repository.split("/")
    threads = []
    cursor = None
    initial = None
    for _ in range(MAX_PAGES):
        data = client.graphql(SNAPSHOT_QUERY, {"owner": owner, "name": name, "number": number, "cursor": cursor})
        repo = data["repository"]
        current = {"defaultBranchRef": repo["defaultBranchRef"],
                   "allow_squash_merge": repo["squashMergeAllowed"], "allow_merge_commit": repo["mergeCommitAllowed"],
                   "id": repo["pullRequest"]["id"], "reviewDecision": repo["pullRequest"]["reviewDecision"]}
        if initial is None:
            initial = current
        require(initial == current, "branch rules or review decision changed during pagination")
        connection = repo["pullRequest"]["reviewThreads"]
        nodes = connection["nodes"]
        require(isinstance(nodes, list) and len(nodes) <= PAGE_SIZE, "invalid review thread page")
        threads.extend(nodes)
        info = connection["pageInfo"]
        require(type(info["hasNextPage"]) is bool, "missing review thread pagination proof")
        if not info["hasNextPage"]:
            ids = [thread["id"] for thread in threads]
            require(len(ids) == len(set(ids)), "duplicate review thread pagination")
            return initial, threads
        next_cursor = info["endCursor"]
        require(isinstance(next_cursor, str) and next_cursor and next_cursor != cursor,
                "invalid review thread cursor")
        cursor = next_cursor
    raise Refusal("review thread pagination bound exceeded")


def latest_reviews(reviews):
    latest = {}
    seen = set()
    for review in sorted(reviews, key=lambda item: item["id"]):
        require(type(review["id"]) is int and review["id"] not in seen, "invalid review pagination")
        seen.add(review["id"])
        state = review["state"]
        require(state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED", "COMMENTED", "PENDING"},
                "unknown review state")
        login = review["user"]["login"]
        require(isinstance(login, str) and login, "review has no author")
        # A later comment does not dismiss a substantive changes-requested review.
        if state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}:
            latest[login] = review
    return latest


def rule_requirements(rules, classic, blockers, merge_methods):
    require(isinstance(rules, list) and len(rules) <= 100, "invalid effective branch rules")
    require(classic is None or isinstance(classic, dict), "unreadable classic branch rules")
    if not rules and classic is None:
        blockers.append("no authoritative branch rules configured")
    checks = []
    approvals = 0
    stale = False
    review_decision = False
    strict_checks = False
    for rule in rules:
        kind = rule["type"]
        parameters = rule.get("parameters", {})
        require(isinstance(parameters, dict), "invalid rule parameters")
        if kind == "required_status_checks":
            strict_checks = strict_checks or parameters.get("strict_required_status_checks_policy") is True
            for check in parameters["required_status_checks"]:
                checks.append((check["context"], check.get("integration_id")))
        elif kind == "pull_request":
            count = parameters.get("required_approving_review_count", 0)
            require(type(count) is int and 0 <= count <= 100, "invalid approval count")
            approvals = max(approvals, count)
            stale = stale or parameters.get("dismiss_stale_reviews_on_push", False)
            review_decision = review_decision or count > 0 or parameters.get("require_code_owner_review", False) or parameters.get("require_last_push_approval", False)
            methods = parameters.get("allowed_merge_methods")
            if methods is not None:
                require(isinstance(methods, list) and
                        all(method in {"squash", "merge", "rebase"} for method in methods),
                        "invalid allowed merge methods")
                merge_methods.intersection_update(methods)
        elif kind == "required_linear_history":
            merge_methods.discard("merge")
        elif kind in {"deletion", "non_fast_forward"}:
            # Normal merges neither delete nor force-update the base.
            continue
        else:
            blockers.append("unsupported effective branch rule: " + str(kind))
    if classic is not None:
        if classic.get("requiresStatusChecks"):
            strict_checks = strict_checks or classic.get("requiresStrictStatusChecks") is True
            required = classic["requiredStatusChecks"]
            require(isinstance(required, list), "unreadable classic required checks")
            for check in required:
                app = check.get("app")
                checks.append((check["context"], app.get("databaseId") if app else None))
        if classic.get("requiresApprovingReviews"):
            count = classic["requiredApprovingReviewCount"]
            require(type(count) is int and 0 <= count <= 100, "invalid classic approval count")
            approvals = max(approvals, count)
            review_decision = True
        review_decision = review_decision or classic.get("requiresCodeOwnerReviews", False) or classic.get("requiresLastPushApproval", False)
        stale = stale or classic.get("dismissesStaleReviews", False)
        if classic.get("requiresCommitSignatures"):
            blockers.append("unsupported classic required commit signatures")
        if classic.get("requiresLinearHistory"):
            merge_methods.discard("merge")
    if not checks:
        blockers.append("branch rules define no required CI checks")
    if not strict_checks:
        blockers.append("strict up-to-date required checks must guard base races")
    return checks, approvals, stale, review_decision


def check_gates(required, runs, statuses, head, blockers):
    results = []
    require(isinstance(runs, list) and isinstance(statuses, list), "unreadable checks")
    for context, app_id in sorted(set(required), key=lambda value: (str(value[0]), str(value[1]))):
        require(isinstance(context, str) and 0 < len(context) <= 1024, "invalid required check name")
        if context == "Mergify Merge Protections":
            if app_id not in (None, -1, 10562):
                blockers.append("Mergify check configured with wrong app")
            app_id = 10562
        # Unpinned rules explicitly accept any producer. Refuse automation because
        # a user-created legacy status cannot establish trusted app provenance.
        if type(app_id) is not int or app_id <= 0:
            blockers.append("required check has no pinned integration/app: " + context)
            results.append({"context": context, "app_id": app_id, "success": False,
                            "id": None, "status": None, "conclusion": None})
            continue
        matches = [run for run in runs if run["name"] == context and run["app"]["id"] == app_id]
        current = max(matches, key=lambda item: item["id"]) if matches else None
        success = bool(current and current["head_sha"] == head and
                       current["status"] == "completed" and current["conclusion"] == "success")
        results.append({"context": context, "app_id": app_id, "success": success,
                        "id": current["id"] if current else None,
                        "status": current["status"] if current else None,
                        "conclusion": current["conclusion"] if current else None})
        if not success:
            blockers.append("required check missing, pending, failed or wrong app: " + context)
    return results


def pending_checks(runs, statuses, head):
    """Keep current pending gates; age them only to permit bounded diagnosis."""
    latest = {}
    for run in runs:
        require(type(run["id"]) is int and type(run["app"]["id"]) is int and
                run["status"] in {"queued", "in_progress", "completed", "waiting",
                                  "requested", "pending"}, "malformed check run")
        key = (run["name"], run["app"]["id"])
        if run["head_sha"] == head and (key not in latest or run["id"] > latest[key]["id"]):
            latest[key] = run
    pending = [{"context": context, "app_id": app_id, "status": run["status"],
                "since": run.get("started_at")}
               for (context, app_id), run in latest.items() if run["status"] != "completed"]
    legacy = {}
    for status in statuses:
        require(type(status["id"]) is int and status["state"] in {"pending", "success", "failure", "error"},
                "malformed commit status")
        context = status["context"]
        if context not in legacy or status["id"] > legacy[context]["id"]:
            legacy[context] = status
    pending.extend({"context": context, "app_id": None, "status": "pending",
                    "since": status.get("created_at")}
                   for context, status in legacy.items() if status["state"] == "pending")
    now = time.time() if pending else 0
    for item in pending:
        item["stale"] = False
        if not isinstance(item["since"], str):
            item["since"] = None
            continue
        try:
            since = datetime.fromisoformat(item["since"].replace("Z", "+00:00"))
        except ValueError:
            continue
        item["stale"] = since.tzinfo is not None and now - since.timestamp() >= STALE_CHECK_SECONDS
    return sorted(pending, key=lambda item: (item["context"], str(item["app_id"])))


def inspect_pr(client, repository, number, author, *, merge_method=None):
    """Return live gates for any supported method, or the explicitly selected one."""
    validate_target(repository, number, author)
    try:
        require(merge_method is None or merge_method in {"squash", "merge"}, "unsupported merge method")
        return _inspect_pr(client, repository, number, author, merge_method)
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise Refusal("missing or malformed authoritative GitHub data") from error


def _inspect_pr(client, repository, number, author, merge_method, *, pr=None):
    root = "repos/" + repository
    repo = client.api(root)
    if pr is None:
        pr = client.api(f"{root}/pulls/{number}")
    require(repo["full_name"].casefold() == repository.casefold(), "repository identity mismatch")
    require(type(pr["number"]) is int and pr["number"] == number, "PR identity mismatch")
    head, base = pr["head"]["sha"], pr["base"]["sha"]
    require(isinstance(head, str) and SHA.fullmatch(head) and isinstance(base, str) and SHA.fullmatch(base),
            "missing immutable head/base SHA")
    require(type(pr["draft"]) is bool and
            (pr["mergeable"] is None or type(pr["mergeable"]) is bool), "invalid PR state")
    meta, threads = snapshot(client, repository, number)
    default = meta["defaultBranchRef"]
    # REST PR base.sha can lag the branch tip after other PRs merge. Review and
    # compare against the authoritative default-branch ref, not that cached SHA.
    base = default["target"]["oid"]
    require(isinstance(base, str) and SHA.fullmatch(base), "missing current default-branch SHA")
    blockers = []
    dispatch_blockers = []
    if repo["default_branch"] != "main" or default["name"] != "main" or pr["base"]["ref"] != "main":
        blockers.append("base must be repository default branch main")
        dispatch_blockers.append("invalid_base")
    if pr["user"]["login"].casefold() != author.casefold():
        blockers.append("author is not configured trusted author")
        dispatch_blockers.append("untrusted_author")
    head_repo = pr["head"]["repo"]
    if not head_repo or head_repo.get("full_name", "").casefold() != repository.casefold():
        blockers.append("fork head is not trusted")
        dispatch_blockers.append("fork")
    if pr["base"]["repo"]["full_name"].casefold() != repository.casefold():
        blockers.append("base repository mismatch")
        dispatch_blockers.append("invalid_base")
    if pr["state"] != "open":
        blockers.append("PR must be open")
        dispatch_blockers.append("closed")
    if pr["draft"]:
        blockers.append("draft PR cannot merge")
        dispatch_blockers.append("draft")
    if pr["mergeable"] is not True:
        blockers.append("mergeable must be true")
    if any(label["name"].casefold() in HOLD_LABELS for label in pr["labels"]):
        blockers.append("PR has a hold label")
        dispatch_blockers.append("held")
    if pr["user"]["login"].casefold() == "renovate[bot]" and pr["auto_merge"] is None:
        blockers.append("Renovate requires already-enabled native auto_merge")
        dispatch_blockers.append("renovate_native_auto_merge_disabled")
    files_data = pages(client, f"{root}/pulls/{number}/files")
    files = [item["filename"] for item in files_data]
    require(type(pr["changed_files"]) is int and pr["changed_files"] == len(files) and
            0 < len(files) <= MAX_PAGES * PAGE_SIZE and len(set(files)) == len(files) and
            all(isinstance(path, str) and 0 < len(path) <= 4096 for path in files),
            "incomplete or invalid changed-file coverage")
    comparison = client.api(f"{root}/compare/{base}...{head}")
    behind = comparison["behind_by"]
    require(type(behind) is int and behind >= 0, "missing compare proof")
    if behind != 0 or comparison["status"] not in {"ahead", "identical"} or comparison["base_commit"]["sha"] != base:
        blockers.append("head is behind or compare API does not prove current base")
    rules = pages(client, f"{root}/rules/branches/{quote(pr['base']['ref'], safe='')}")
    classic = default["branchProtectionRule"]
    if classic is not None:
        # GraphQL does not expose classic last-push approval; REST supplies it.
        protection = client.api(f"{root}/branches/{quote(default['name'], safe='')}/protection")
        reviews = protection.get("required_pull_request_reviews")
        require(reviews is None or isinstance(reviews, dict), "unreadable classic approval policy")
        last_push = reviews.get("require_last_push_approval", False) if reviews is not None else False
        require(type(last_push) is bool, "invalid classic last-push approval policy")
        classic["requiresLastPushApproval"] = last_push
    methods = set()
    for method, setting in (("squash", "allow_squash_merge"), ("merge", "allow_merge_commit")):
        # Read-only tokens can lack these two REST fields. GraphQL exposes
        # explicit repository policy; never substitute a permissive default.
        allowed = meta[setting]
        require(type(allowed) is bool and (setting not in repo or repo[setting] is allowed),
                "unreadable or inconsistent repository merge methods")
        if allowed and (merge_method is None or merge_method == method):
            methods.add(method)
    required, approvals, stale, decision_required = rule_requirements(
        rules, classic, blockers, methods)
    if not methods:
        blockers.append("no permitted merge method" if merge_method is None else
                        "merge method is forbidden: " + merge_method)
    runs = pages(client, f"{root}/commits/{head}/check-runs?filter=latest", "check_runs")
    statuses = pages(client, f"{root}/commits/{head}/statuses")
    checks = check_gates(required, runs, statuses, head, blockers)
    pending = pending_checks(runs, statuses, head)
    if pending:
        if not all(item["stale"] for item in pending):
            dispatch_blockers.append("pending_checks")
        blockers.append("current-head checks pending")
    reviews = latest_reviews(pages(client, f"{root}/pulls/{number}/reviews"))
    blocking = sorted(login for login, review in reviews.items() if review["state"] == "CHANGES_REQUESTED")
    if blocking:
        blockers.append("blocking changes-requested review")
        dispatch_blockers.append("blocking_review")
    approved = [review for login, review in reviews.items() if review["state"] == "APPROVED" and
                login.casefold() != pr["user"]["login"].casefold() and
                (not stale or review.get("commit_id") == head)]
    if len(approved) < approvals or (decision_required and meta["reviewDecision"] != "APPROVED"):
        blockers.append("required GitHub approval/review decision is not satisfied")
    require(all(type(thread["isResolved"]) is bool for thread in threads), "unreadable review thread resolution")
    unresolved = [thread["id"] for thread in threads if not thread["isResolved"]]
    if unresolved:
        blockers.append("unresolved review threads")
    return {"repository": repository, "number": number, "title": pr["title"], "url": pr["html_url"],
            "head": head, "base": base, "head_ref": pr["head"]["ref"], "base_ref": pr["base"]["ref"],
            "author": pr["user"]["login"], "draft": pr["draft"], "state": pr["state"],
            "mergeable": pr["mergeable"], "behind": behind, "files": files, "checks": checks,
            "unresolved_threads": unresolved, "blocking_reviews": blocking, "auto_merge": pr["auto_merge"],
            "eligible": not blockers, "blockers": blockers, "pending_checks": pending,
            "dispatchable": not dispatch_blockers,
            "dispatch_blockers": sorted(set(dispatch_blockers))}


def scan_prs(client, repository, author, limit=30):
    validate_target(repository, 1, author)
    require(type(limit) is int and 1 <= limit <= 100, "scan limit must be 1..100")
    pulls = pages(client, f"repos/{repository}/pulls?state=open", page_size=limit)
    selected = []
    for pr in pulls:
        require(isinstance(pr, dict) and isinstance(pr.get("user"), dict), "invalid scan result")
        if pr["user"].get("login", "").casefold() == author.casefold():
            selected.append(inspect_pr(client, repository, pr["number"], author))
    return {"repository": repository, "author": author, "pull_requests": selected}


def associated_owner_head(pr, repository, author, head):
    if pr["state"] != "open" or pr["head"]["sha"] != head:
        return False
    source = pr["head"]["repo"]
    if not source or source["full_name"].casefold() != repository.casefold():
        return False
    return pr["user"]["login"].casefold() == author.casefold()


def intake_scope(pr):
    return (pr["head"]["sha"], (pr["head"]["repo"] or {}).get("full_name"), pr["base"]["ref"],
            pr["base"]["repo"]["full_name"], pr["user"]["login"], pr["draft"], pr["state"],
            frozenset(label["name"].casefold() for label in pr["labels"]))


def hosted_intake(client, repository, author, head, number=None):
    """Read-only observations, not permission to spend, publish or merge."""
    validate_target(repository, number if number is not None else 1, author)
    require(isinstance(head, str) and SHA.fullmatch(head), "event head must be a full SHA")
    if number is None:
        # A check's commit association alone does not establish current PR scope.
        associated = pages(client, f"repos/{repository}/commits/{head}/pulls")
        numbers = sorted({pr["number"] for pr in associated
                          if associated_owner_head(pr, repository, author, head)})
    else:
        numbers = [number]

    observations = []
    for pr_number in numbers:
        validate_target(repository, pr_number, author)
        path = f"repos/{repository}/pulls/{pr_number}"
        pr = client.api(path)
        if pr["head"]["sha"] != head:
            observations.append({"number": pr_number, "disposition": "superseded"})
            continue
        state = _inspect_pr(client, repository, pr_number, author, None, pr=pr)
        if (intake_scope(client.api(path)) != intake_scope(pr) or
                client.api(f"repos/{repository}/git/ref/heads/main")["object"]["sha"] != state["base"]):
            observations.append({"number": pr_number, "disposition": "superseded"})
            continue
        if set(state["dispatch_blockers"]) - {"pending_checks"}:
            disposition = "withheld"
        elif "pending_checks" in state["dispatch_blockers"]:
            disposition = "await_checks"
        elif state["unresolved_threads"]:
            disposition = "inspect_discussions"
        elif not state["eligible"]:
            disposition = "inspect_gates"
        else:
            disposition = "await_independent_review"
        # Do not forward PR text, filenames, check names or comments as instructions.
        observations.append({"number": pr_number, "head": head, "base": state["base"],
                             "disposition": disposition, "dispatch_blockers": state["dispatch_blockers"],
                             "unresolved_discussions": len(state["unresolved_threads"])})
    return {"schema_version": 1, "repository": repository, "event_head": head, "observations": observations}


def scoped_revision(client, repository, number, author, head, base):
    require(isinstance(head, str) and SHA.fullmatch(head) and isinstance(base, str) and SHA.fullmatch(base),
            "expected head/base must be full SHAs")
    state = inspect_pr(client, repository, number, author)
    require(state["head"] == head and state["base"] == base, "candidate revision changed")
    require(not (set(state["dispatch_blockers"]) - {"pending_checks"}), "candidate scope is not authorized")
    return state


def verified_ci(client, state):
    """Read hosted verification; never load, import or execute candidate files."""
    root = "repos/" + state["repository"]
    blobs = [client.api(f"{root}/contents/{CI_WORKFLOW}?ref={sha}") for sha in (state["base"], state["head"])]
    require(all(blob.get("type") == "file" and SHA.fullmatch(blob.get("sha", "")) for blob in blobs) and
            blobs[0]["sha"] == blobs[1]["sha"],
            "candidate CI policy differs from accepted main; trusted policy review is required")
    runs = [run for run in pages(client, f"{root}/actions/runs?head_sha={state['head']}", "workflow_runs")
            if run.get("path") == CI_WORKFLOW]
    require(runs and all(type(run.get("id")) is int for run in runs), "hosted CI run is missing")
    run = max(runs, key=lambda item: item["id"])
    require(run["head_sha"] == state["head"] and run["event"] == "pull_request" and
            run["head_repository"]["full_name"].casefold() == state["repository"].casefold(),
            "CI run provenance does not match the candidate")
    require(run["status"] == "completed" and run["conclusion"] == "success",
            "hosted CI is pending or unsuccessful")
    attempt = run["run_attempt"]
    require(type(attempt) is int and attempt > 0, "CI attempt identity is missing")
    jobs = pages(client, f"{root}/actions/runs/{run['id']}/attempts/{attempt}/jobs", "jobs")
    require(jobs and any(job.get("conclusion") == "success" for job in jobs), "CI execution proof is empty")
    for job in jobs:
        require(job["head_sha"] == state["head"] and job["status"] == "completed" and
                job["conclusion"] in {"success", "skipped"}, "CI job did not complete successfully")
        if job["conclusion"] != "skipped":
            require(type(job["runner_group_id"]) is int and job["runner_group_id"] == 0 and
                    job["runner_group_name"] == "GitHub Actions" and "self-hosted" not in job["labels"],
                    "candidate validation must use GitHub-hosted runners")
    current = client.api(f"{root}/actions/runs/{run['id']}")
    require(current["head_sha"] == state["head"] and current["run_attempt"] == attempt and
            current["status"] == "completed" and current["conclusion"] == "success",
            "CI attempt changed during verification")
    return {"run_id": run["id"], "run_attempt": attempt}


def tree_entry(client, root, tree_sha, path, cache):
    """Read one path, sharing bounded tree reads and rejecting case ambiguity."""
    parts = path.casefold().split("/")
    for index, part in enumerate(parts):
        if tree_sha not in cache:
            tree = client.api(f"{root}/git/trees/{tree_sha}")
            require(tree.get("sha") == tree_sha and tree.get("truncated") is False and
                    isinstance(tree.get("tree"), list), "protected tree is not fully proven")
            nodes = {entry["path"].casefold(): entry for entry in tree["tree"]}
            require(len(nodes) == len(tree["tree"]), "ambiguous case-folded tree paths")
            cache[tree_sha] = nodes
        entry = cache[tree_sha].get(part)
        if entry is None or index == len(parts) - 1:
            return entry
        if entry["type"] != "tree":
            return None
        tree_sha = entry["sha"]
    return None


def protected_nodes(client, root, tree_sha, cache):
    """Compare protected entries without enumerating their descendants."""
    result = {}
    for path in PROTECTED_PATHS:
        entry = tree_entry(client, root, tree_sha, path, cache)
        result[path] = None if entry is None else (entry["mode"], entry["type"], entry["sha"])
    return result


def publish_changes(client, repository, number, author, head, base, proposal):
    """Publish text through GitHub Git Data and compare-and-swap, without Git hooks."""
    state = scoped_revision(client, repository, number, author, head, base)
    require(state["head_ref"] != "main", "cannot publish to the protected default branch")
    require(isinstance(proposal, dict) and set(proposal) == {"message", "changes"} and
            nonblank(proposal["message"], 256) and "\n" not in proposal["message"],
            "invalid proposed commit")
    changes = proposal["changes"]
    require(isinstance(changes, list) and 0 < len(changes) <= 100, "invalid proposed file count")
    entries, paths = [], set()
    for change in changes:
        require(isinstance(change, dict) and set(change) == {"path", "content", "mode"}, "invalid proposed file")
        path, content, mode = change["path"], change["content"], change["mode"]
        require(nonblank(path, 4096) and "\\" not in path and not any(ord(c) < 32 for c in path),
                "invalid or duplicate proposed path")
        key = path.casefold()
        require(all(part not in {"", ".", "..", ".git"} for part in key.split("/")) and key not in paths,
                "invalid or duplicate proposed path")
        require(not any(key == protected or key.startswith(protected + "/") or
                        protected.startswith(key + "/") for protected in PROTECTED_KEYS),
                "automated repairs cannot rewrite workflow or lifecycle policy")
        require(not any(part in INSTRUCTION_NAMES for part in key.split("/")),
                "automated repairs cannot rewrite scoped agent instructions")
        require(mode in {"100644", "100755"} and
                (content is None or isinstance(content, str) and "\0" not in content), "unsupported proposed file")
        paths.add(key)
        entry = {"path": path, "mode": mode, "type": "blob"}
        entry.update({"sha": None} if content is None else {"content": content})
        entries.append(entry)
    require(len(json.dumps(proposal, allow_nan=False).encode()) <= MAX_RECEIPT_BYTES, "proposed commit exceeds bound")
    root = "repos/" + repository
    repo = client.api(root)
    parent = client.api(f"{root}/git/commits/{head}")
    require(parent["sha"] == head and SHA.fullmatch(parent["tree"]["sha"]), "parent tree is not proven")
    tree_cache = {}
    protected = protected_nodes(client, root, parent["tree"]["sha"], tree_cache)
    for change in changes:
        existing = tree_entry(client, root, parent["tree"]["sha"], change["path"], tree_cache)
        require(existing is None or existing["type"] != "tree",
                "automated repairs cannot replace or delete directories; propose individual files")
    tree = client.api(f"{root}/git/trees", "POST", {"base_tree": parent["tree"]["sha"], "tree": entries})
    require(SHA.fullmatch(tree["sha"]) and tree["sha"] != parent["tree"]["sha"], "proposed tree is unchanged or invalid")
    require(protected_nodes(client, root, tree["sha"], tree_cache) == protected,
            "proposed tree changes protected workflow or lifecycle policy")
    commit = client.api(f"{root}/git/commits", "POST",
                        {"message": proposal["message"], "tree": tree["sha"], "parents": [head]})
    require(SHA.fullmatch(commit["sha"]), "server did not create a commit")
    fresh = scoped_revision(client, repository, number, author, head, base)
    require(fresh["head_ref"] == state["head_ref"], "source branch changed before publication")
    client.graphql("""
mutation Publish($input:UpdateRefsInput!) { updateRefs(input:$input) { clientMutationId } }
""", {"input": {"repositoryId": repo["node_id"], "refUpdates": [{
        "name": "refs/heads/" + fresh["head_ref"], "beforeOid": head,
        "afterOid": commit["sha"], "force": False}]}})
    after = client.api(f"{root}/pulls/{number}")
    published = client.api(f"{root}/git/ref/heads/{quote(fresh['head_ref'], safe='')}")
    require(published["object"]["sha"] == commit["sha"] and after["head"]["ref"] == fresh["head_ref"],
            "published source ref is not confirmed")
    return {"repository": repository, "number": number, "head": commit["sha"], "published": True}


def read_evidence(path):
    require(hasattr(os, "O_NOFOLLOW") and hasattr(os, "O_NONBLOCK"), "safe receipt input is unsupported")
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(path, flags), "rb") as stream:
            require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "evidence receipt must be a regular file")
            raw = stream.read(MAX_RECEIPT_BYTES + 1)
        require(len(raw) <= MAX_RECEIPT_BYTES, "evidence receipt exceeds size bound")
        return strict_json(raw)
    except OSError as error:
        raise Refusal("cannot read evidence receipt") from error


def nonblank(value, limit=8192):
    return isinstance(value, str) and 0 < len(value) <= limit and bool(value.strip())


def validate_evidence(evidence, state, head, base):
    require(isinstance(evidence, dict), "evidence must be an object")
    try:
        raw = json.dumps(evidence, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise Refusal("invalid evidence JSON") from error
    require(len(raw.encode()) <= MAX_RECEIPT_BYTES, "evidence receipt exceeds size bound")
    require(set(evidence) == {"schema_version", "repository", "number", "head", "base", "repair_thread_id", "reviews", "verification"},
            "unexpected or missing evidence fields")
    require(type(evidence["schema_version"]) is int and evidence["schema_version"] == 3, "unsupported evidence schema")
    require(type(evidence["number"]) is int and evidence["number"] == state["number"] and
            evidence["repository"] == state["repository"], "evidence target mismatch")
    require(evidence["head"] == head == state["head"] and evidence["base"] == base == state["base"],
            "stale evidence head/base")
    repair = evidence["repair_thread_id"]
    require(nonblank(repair, 256), "missing repair thread identity")
    reviews = evidence["reviews"]
    require(isinstance(reviews, list) and len(reviews) == 2, "exactly two independent reviews required")
    kinds = set()
    identities = {repair.strip()}
    for review in reviews:
        require(isinstance(review, dict) and set(review) == {"kind", "reviewer_thread_id", "head", "base", "complete", "reviewed_files", "findings", "summary"},
                "unexpected or missing review fields")
        kind = review["kind"]
        require(isinstance(kind, str) and kind in {"correctness", "security"} and kind not in kinds,
                "one correctness and one security review required")
        kinds.add(kind)
        identity = review["reviewer_thread_id"]
        require(nonblank(identity, 256) and identity.strip() not in identities,
                "reviewer identities must differ from repair and each other")
        identities.add(identity.strip())
        require(review["complete"] is True, "incomplete independent review")
        require(review["head"] == head and review["base"] == base, "stale independent review head/base")
        coverage = review["reviewed_files"]
        require(isinstance(coverage, list) and len(coverage) == len(state["files"]) and
                all(isinstance(path, str) for path in coverage) and set(coverage) == set(state["files"]),
                "review coverage must match every actual changed file exactly")
        require(isinstance(review["findings"], list) and not review["findings"], "remaining review findings")
        require(nonblank(review["summary"]), "review summary is empty")
    verification = evidence["verification"]
    require(isinstance(verification, dict) and set(verification) == {"run_id", "run_attempt"} and
            all(type(value) is int and value > 0 for value in verification.values()),
            "verification must identify a real hosted CI run and attempt")


def numeric_id(value):
    require(isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,39}", value),
            "provider IDs must be lossless positive decimal strings")
    return value


def retry_request(client, state, request):
    root = "repos/" + state["repository"]
    target = numeric_id(request["target_id"])
    operation = request["operation"]
    if operation == "webhook_redelivery":
        hook = numeric_id(request["hook_id"])
        path = f"{root}/hooks/{hook}/deliveries/{target}"
        delivery = client.api(path)
        payload = delivery["request"]["payload"]
        pull = payload["pull_request"]
        require(delivery["id"] == int(target) and delivery["event"] == "pull_request" and
                payload["repository"]["full_name"].casefold() == state["repository"].casefold() and
                payload["number"] == state["number"] and pull["head"]["sha"] == state["head"] and
                pull["head"]["ref"] == state["head_ref"] and pull["base"]["ref"] == "main",
                "webhook delivery does not belong to the current PR revision")
        return path + "/attempts"
    run_id = target
    if operation == "job_rerun":
        job = client.api(f"{root}/actions/jobs/{target}")
        require(job["head_sha"] == state["head"] and job["status"] == "completed" and
                job["conclusion"] in {"failure", "timed_out"}, "job is not a failed current-head job")
        require(type(job["run_id"]) is int and job["run_id"] > 0, "job run identity is missing")
        run_id = str(job["run_id"])
    run = client.api(f"{root}/actions/runs/{run_id}")
    require(run["head_sha"] == state["head"] and run["head_branch"] == state["head_ref"] and
            run["event"] == "pull_request" and
            run["head_repository"]["full_name"].casefold() == state["repository"].casefold() and
            any(pull["number"] == state["number"] for pull in run["pull_requests"]),
            "retry run does not belong to the current PR revision")
    require(run["status"] == "completed" and run["conclusion"] in {"failure", "timed_out"},
            "retry run is not failed; do not restart active, successful or cancelled work")
    workflow = run["path"]
    require(isinstance(workflow, str) and re.fullmatch(r"\.github/workflows/[^/\x00]+\.ya?ml", workflow),
            "retry workflow path is unsupported")
    blobs = [client.api(f"{root}/contents/{quote(workflow, safe='/')}?ref={sha}")
             for sha in (state["base"], state["head"])]
    require(all(blob.get("type") == "file" and SHA.fullmatch(blob.get("sha", "")) for blob in blobs) and
            blobs[0]["sha"] == blobs[1]["sha"], "retry workflow differs from accepted main")
    kind = "jobs" if operation == "job_rerun" else "runs"
    return f"{root}/actions/{kind}/{target}/rerun"


def discussion_request(client, state, request):
    require(nonblank(request["thread_id"], 256) and nonblank(request["comment_id"], 256),
            "discussion and last-comment identities are required")
    thread = client.graphql(DISCUSSION_QUERY, {"id": request["thread_id"]})["node"]
    require(thread["id"] == request["thread_id"] and thread["isResolved"] is False and
            thread["pullRequest"]["number"] == state["number"] and
            thread["pullRequest"]["repository"]["nameWithOwner"].casefold() == state["repository"].casefold(),
            "discussion does not belong to this unresolved PR conversation")
    require(thread["comments"]["nodes"] == [{"id": request["comment_id"]}],
            "discussion changed after the publisher inspected it")
    if request["operation"] == "reply":
        require(nonblank(request["body"], 16000), "discussion reply is empty or exceeds its bound")
        return REPLY_MUTATION, {"id": thread["id"], "body": request["body"]}
    return RESOLVE_MUTATION, {"id": thread["id"]}


def mutate(client, repository, number, author, head, base, request, evidence=None):
    """Fixed mutation capabilities with fresh scope checks, not arbitrary API execution."""
    fields = {
        "update_branch": {"operation"},
        "workflow_rerun": {"operation", "target_id"},
        "job_rerun": {"operation", "target_id"},
        "webhook_redelivery": {"operation", "target_id", "hook_id"},
        "reply": {"operation", "thread_id", "comment_id", "body"},
        "resolve": {"operation", "thread_id", "comment_id"},
    }
    require(isinstance(request, dict) and isinstance(request.get("operation"), str) and
            request["operation"] in fields and set(request) == fields[request["operation"]],
            "unsupported mutation or unexpected request fields")
    operation = request["operation"]
    state = scoped_revision(client, repository, number, author, head, base)
    if operation in {"reply", "resolve"}:
        validate_evidence(evidence, state, head, base)
        require(verified_ci(client, state) == evidence["verification"], "hosted CI evidence is stale")
    elif operation == "update_branch":
        require(state["behind"] > 0, "branch is not behind the accepted base")
        endpoint = f"repos/{repository}/pulls/{number}/update-branch"
    else:
        endpoint = retry_request(client, state, request)
    fresh = scoped_revision(client, repository, number, author, head, base)
    require(fresh["head_ref"] == state["head_ref"], "source branch changed before mutation")
    if operation in {"reply", "resolve"}:
        query, variables = discussion_request(client, fresh, request)
        response = client.graphql(query, variables)
        if operation == "reply":
            require(nonblank(response["addPullRequestReviewThreadReply"]["comment"]["id"], 256),
                    "discussion reply is not confirmed")
        else:
            resolved = response["resolveReviewThread"]["thread"]
            require(resolved["id"] == request["thread_id"] and resolved["isResolved"] is True,
                    "discussion resolution is not confirmed")
    elif operation == "update_branch":
        client.api(endpoint, "PUT", {"expected_head_sha": head})
    else:
        client.api(endpoint, "POST")
    return {"repository": repository, "number": number, "expected_head": head,
            "base": base, "operation": operation, "accepted": True}


def transition(client, repository, number, author, head, base, evidence, *, merge_method="squash"):
    require(merge_method in {"squash", "merge"}, "unsupported merge method")
    require(isinstance(head, str) and SHA.fullmatch(head) and isinstance(base, str) and SHA.fullmatch(base),
            "expected head/base must be full SHAs")
    state = inspect_pr(client, repository, number, author, merge_method=merge_method)
    validate_evidence(evidence, state, head, base)
    require(state["eligible"], "; ".join(state["blockers"]))
    require(verified_ci(client, state) == evidence["verification"], "hosted CI evidence is stale")
    reread = client.api(f"repos/{repository}/pulls/{number}")
    require(reread["head"]["sha"] == head and
            client.api(f"repos/{repository}/git/ref/heads/main")["object"]["sha"] == base,
            "head/base raced while validating evidence")
    # Repeat every gate, not only the two SHAs: reviews, discussions, holds,
    # protections and checks can change while controller evidence is processed.
    fresh = inspect_pr(client, repository, number, author, merge_method=merge_method)
    validate_evidence(evidence, fresh, head, base)
    require(fresh["eligible"], "; ".join(fresh["blockers"]))
    require(verified_ci(client, fresh) == evidence["verification"], "hosted CI evidence changed")
    root = f"repos/{repository}/pulls/{number}"
    # Final authoritative read immediately before mutation. The merge endpoint
    # atomically rejects head races; GitHub remains the enforcer of branch rules.
    before = client.api(root)
    require(before["head"]["sha"] == head and before["state"] == "open" and
            client.api(f"repos/{repository}/git/ref/heads/main")["object"]["sha"] == base,
            "head/base/state raced before mutation")
    require(before["base"]["ref"] == "main" and
            before["base"]["repo"]["full_name"].casefold() == repository.casefold() and
            before["head"]["repo"] and before["head"]["repo"]["full_name"].casefold() == repository.casefold() and
            before["user"]["login"].casefold() == author.casefold(),
            "PR target or ownership changed before mutation")
    require(not any(label["name"].casefold() in HOLD_LABELS for label in before["labels"]),
            "PR hold added before mutation")
    require(before["draft"] is False, "draft state raced before merge")
    response = client.api(root + "/merge", "PUT", {"sha": head, "merge_method": merge_method})
    require(response.get("merged") is True, "GitHub refused merge")
    after = client.api(root)
    require(after["head"]["sha"] == head and after["base"]["ref"] == "main" and
            after["base"]["repo"]["full_name"].casefold() == repository.casefold(),
            "post-mutation expected-head/target proof failed")
    require(after["merged"] is True and after["state"] == "closed", "server did not prove expected-head merge")
    return {"repository": repository, "number": number, "head": head, "base": base,
            "merged": True, "merge_commit": response.get("sha")}


class JsonParser(argparse.ArgumentParser):
    def error(self, message):
        raise Refusal(message)


def main(argv=None):
    try:
        parser = JsonParser(description=__doc__)
        commands = parser.add_subparsers(dest="action", required=True, parser_class=JsonParser)
        for action in ("scan", "intake", "inspect", "verify", "publish", "mutate", "merge"):
            command = commands.add_parser(action)
            command.add_argument("--repo", required=True)
            command.add_argument("--author", required=True)
            if action == "scan":
                command.add_argument("--limit", type=int, default=30,
                                     help="Open-PR page size (1..100); scan all pages within the API bound")
            else:
                command.add_argument("--number", type=int, required=action != "intake")
            if action in {"intake", "verify", "publish", "mutate", "merge"}:
                command.add_argument("--head", required=True)
            if action in {"verify", "publish", "mutate", "merge"}:
                command.add_argument("--base", required=True)
            if action in {"mutate", "merge"}:
                command.add_argument("--evidence", required=action == "merge")
            if action == "mutate":
                command.add_argument("--request", required=True)
            if action == "inspect":
                command.add_argument("--report-only", action="store_true",
                                     help="Return a valid snapshot even when its gates deny work; API errors still fail")
            if action == "publish":
                command.add_argument("--changes", required=True)
            if action == "merge":
                command.add_argument("--merge-method", choices=["squash", "merge"], default="squash")
        args = parser.parse_args(argv)
        client = GhClient()
        if args.action == "scan":
            result = scan_prs(client, args.repo, args.author, args.limit)
        elif args.action == "intake":
            result = hosted_intake(client, args.repo, args.author, args.head, args.number)
        elif args.action == "inspect":
            result = inspect_pr(client, args.repo, args.number, args.author)
        elif args.action == "verify":
            state = scoped_revision(client, args.repo, args.number, args.author, args.head, args.base)
            result = {"repository": args.repo, "number": args.number, "head": args.head, "base": args.base,
                      "verification": verified_ci(client, state)}
        elif args.action == "publish":
            result = publish_changes(client, args.repo, args.number, args.author, args.head, args.base,
                                     read_evidence(args.changes))
        elif args.action == "mutate":
            result = mutate(client, args.repo, args.number, args.author, args.head, args.base,
                            read_evidence(args.request), read_evidence(args.evidence) if args.evidence else None)
        else:
            result = transition(client, args.repo, args.number, args.author,
                                args.head, args.base, read_evidence(args.evidence),
                                merge_method=getattr(args, "merge_method", "squash"))
        print(json.dumps(result, sort_keys=True, allow_nan=False))
        if args.action == "inspect" and args.report_only:
            return 0
        return 1 if result.get("eligible") is False else 0
    except (Refusal, KeyError, TypeError, ValueError, AttributeError) as error:
        print(json.dumps({"eligible": False, "error": str(error)[:2000]}, sort_keys=True))
        return 1


if __name__ == "__main__":
    sys.exit(main())
