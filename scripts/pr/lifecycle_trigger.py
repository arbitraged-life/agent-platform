#!/usr/bin/env python3
"""Dispatch bounded PR lifecycle work through a configured native BB integration."""
import argparse
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import shutil
import sqlite3
# qlty-ignore(bandit:B404): Fixed executable/argv calls; no shell or candidate code.
import subprocess
import sys
import tempfile
import time
import uuid

ACTIVE = ("reserved", "running")
MAX_COMMAND_OUTPUT = 8_388_608


def _write_command_input(process, selector, payload):
    try:
        written = os.write(process.stdin.fileno(), payload[:65536])
        payload = payload[written:]
    except BrokenPipeError:
        payload = payload[:0]
    if not payload:
        selector.unregister(process.stdin)
        process.stdin.close()
    return payload


def _read_command_output(process, selector, output):
    chunk = os.read(process.stdout.fileno(), min(65536, MAX_COMMAND_OUTPUT - len(output) + 1))
    if not chunk:
        selector.unregister(process.stdout)
        return
    output.extend(chunk)
    if len(output) > MAX_COMMAND_OUTPUT:
        raise ValueError("Native integration command failed or exceeded output limit")


def _command_output(process, payload, deadline, timeout):
    output = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if payload:
            os.set_blocking(process.stdin.fileno(), False)
            selector.register(process.stdin, selectors.EVENT_WRITE)
        elif payload is not None:
            process.stdin.close()
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(process.args, timeout)
            for key, _ in selector.select(remaining):
                if key.fileobj is process.stdin:
                    payload = _write_command_input(process, selector, payload)
                else:
                    _read_command_output(process, selector, output)
    return output


def command_json(arguments, *, stdin=None, timeout=90):
    executable = shutil.which(arguments[0])
    if not executable:
        raise ValueError("Required executable is unavailable")
    argv = [executable, *arguments[1:]]
    payload = memoryview(stdin.encode()) if stdin is not None else None
    # qlty-ignore(bandit:B603): Executable resolved above; argument arrays, no shell.
    with subprocess.Popen(argv, stdin=subprocess.PIPE if payload is not None else None,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0) as process:
        deadline = time.monotonic() + timeout
        try:
            output = _command_output(process, payload, deadline, timeout)
            code = process.wait(timeout=max(0, deadline - time.monotonic()))
            if code:
                raise ValueError("Native integration command failed or exceeded output limit")
        finally:
            # Only the invoked CLI belongs to us; never signal native daemon groups.
            if process.poll() is None:
                process.kill()
            process.wait()
    return json.loads(output.decode())


def load_config(path):
    path = path.resolve(strict=True)
    if path.stat().st_mode & 0o022:
        raise ValueError("Deployment configuration must not be group/other writable")
    if path.stat().st_size > 65_536:
        raise ValueError("Deployment configuration exceeds size limit")
    config = json.loads(path.read_text())
    fields = {"repository", "author", "project", "provider", "model", "reasoning",
              "permission_mode", "state_dir", "source_sha", "controller", "controller_sha256",
              "workflow", "workflow_sha256", "max_attempts", "max_active"}
    if not isinstance(config, dict) or set(config) != fields:
        raise ValueError("Invalid deployment configuration fields")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", config["repository"]):
        raise ValueError("Invalid repository")
    if not re.fullmatch(r"[A-Za-z0-9_-]+", config["author"]):
        raise ValueError("Invalid author")
    for name in ("project", "provider", "model", "reasoning"):
        if not isinstance(config[name], str) or not 1 <= len(config[name]) <= 200:
            raise ValueError("Missing native execution selection")
    if config["permission_mode"] != "auto":
        raise ValueError("Autonomous work requires native auto permission review, not full access")
    if not re.fullmatch(r"[a-f0-9]{40}", config["source_sha"]):
        raise ValueError("Deployment source must be an immutable Git commit")
    for name, ceiling in (("max_attempts", 4), ("max_active", 2)):
        if type(config[name]) is not int or not 1 <= config[name] <= ceiling:
            raise ValueError("Invalid dispatch limit")
    for name in ("controller", "workflow"):
        candidate = Path(config[name]).expanduser().resolve(strict=True)
        if not candidate.is_file() or candidate.stat().st_size > 524_288:
            raise ValueError("Invalid deployed component")
        if candidate.stat().st_mode & 0o022:
            raise ValueError("Deployed components must not be group/other writable")
        if hashlib.sha256(candidate.read_bytes()).hexdigest() != config[name + "_sha256"]:
            raise ValueError("Deployed component digest mismatch")
        config[name] = str(candidate)
    state = Path(config["state_dir"]).expanduser()
    if not state.is_absolute():
        raise ValueError("Runtime state requires an absolute private path")
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if state.is_symlink() or state.stat().st_mode & 0o077:
        raise ValueError("Runtime state must be private and not a symlink")
    config["state_dir"] = str(state.resolve(strict=True))
    config["config_path"] = str(path)
    return config


def database(state_dir):
    filename = Path(state_dir) / "dispatch.sqlite3"
    if filename.is_symlink():
        raise ValueError("Dispatch database cannot be a symlink")
    connection = sqlite3.connect(filename, timeout=10, isolation_level=None)
    os.chmod(filename, 0o600)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("""CREATE TABLE IF NOT EXISTS attempts (
        ticket TEXT PRIMARY KEY, repository TEXT NOT NULL, number INTEGER NOT NULL,
        fingerprint TEXT NOT NULL, head TEXT NOT NULL, status TEXT NOT NULL,
        thread_id TEXT, created INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '',
        error_request TEXT, error_since INTEGER)""")
    connection.execute("""CREATE UNIQUE INDEX IF NOT EXISTS active_pr
        ON attempts(repository, number) WHERE status IN ('reserved', 'running')""")
    return connection


def fingerprint(config, pr):
    relevant = {key: pr.get(key) for key in
                ("number", "head", "base", "draft", "state", "mergeable", "behind",
                 "checks", "pending_checks", "unresolved_threads", "blocking_reviews", "blockers")}
    relevant["deployment"] = {key: config[key] for key in
                              ("source_sha", "controller_sha256", "workflow_sha256")}
    return hashlib.sha256(json.dumps(relevant, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def reservation_history(connection, config, number):
    active = connection.execute("SELECT COUNT(*) FROM attempts WHERE status IN ('reserved','running','uncertain')").fetchone()[0]
    if active >= config["max_active"]:
        return None
    prior = connection.execute("SELECT fingerprint, status FROM attempts WHERE repository=? AND number=?",
                               (config["repository"], number)).fetchall()
    if len(prior) >= config["max_attempts"] or any(row["status"] in (*ACTIVE, "uncertain") for row in prior):
        return None
    return prior


def reserve(connection, config, pr):
    connection.execute("BEGIN IMMEDIATE")
    try:
        prior = reservation_history(connection, config, pr["number"])
        if prior is None:
            connection.execute("ROLLBACK")
            return None
        signature = fingerprint(config, pr)
        if any(row["fingerprint"] == signature for row in prior):
            connection.execute("ROLLBACK")
            return None
        ticket = uuid.uuid4().hex
        connection.execute("INSERT INTO attempts(ticket,repository,number,fingerprint,head,status,created) VALUES(?,?,?,?,?,'reserved',?)",
                           (ticket, config["repository"], pr["number"], signature, pr["head"], int(time.time())))
        connection.execute("COMMIT")
        return ticket
    except BaseException:
        if connection.in_transaction:
            connection.execute("ROLLBACK")
        raise


def finish(connection, ticket, thread_id, outcome, runner=command_json):
    if outcome not in {"completed", "waiting", "blocked"}:
        raise ValueError("Invalid completion outcome")
    if not thread_id:
        raise ValueError("Completion requires the native origin thread identity")
    owned = connection.execute(
        "SELECT 1 FROM attempts WHERE ticket=? AND thread_id=? AND status IN ('running','uncertain')",
        (ticket, thread_id)).fetchone()
    if not owned:
        raise ValueError("Completion does not own an active dispatch")
    if active_workflows(thread_id, runner) or native_queue(thread_id, runner):
        raise ValueError("Cannot complete dispatch while native work remains")
    changed = connection.execute("UPDATE attempts SET status=? WHERE ticket=? AND thread_id=? AND status IN ('running','uncertain')",
                                 (outcome, ticket, thread_id)).rowcount
    if changed != 1:
        raise ValueError("Completion does not own an active dispatch")


def active_workflows(thread_id, runner):
    # Native project-wide CLI listings are truncated; this RPC is origin-scoped.
    with tempfile.TemporaryDirectory(prefix="pr-lifecycle-rpc-") as temporary:
        request = Path(temporary) / "origin.json"
        request.write_text(json.dumps({"threadId": thread_id}))
        response = runner(["bb", "plugin", "rpc", "call", "workflows", "workflowActiveRuns",
                           "--input-file", str(request), "--json"])
    runs = response.get("runs")
    if not isinstance(runs, list) or any(run.get("status") not in {"queued", "running"} for run in runs):
        raise ValueError("Unreadable origin-scoped durable workflows")
    return runs


def latest_turn_request(thread_id, runner):
    after = 0
    latest = None
    for _ in range(20):
        events = runner(["bb", "thread", "log", thread_id, "--json", "--limit", "100",
                         "--after-seq", str(after)])
        if not isinstance(events, list) or len(events) > 100:
            raise ValueError("Unreadable native turn history")
        for event in events:
            if type(event.get("seq")) is not int or event["seq"] <= after or event.get("threadId") != thread_id:
                raise ValueError("Incomplete native turn history")
            after = event["seq"]
            if event.get("type") == "client/turn/requested":
                latest = event.get("data", {}).get("requestId")
                if not isinstance(latest, str) or not latest:
                    raise ValueError("Native turn request has no identity")
        if len(events) < 100:
            return latest
    raise ValueError("Native turn history bound exceeded; cannot reconcile")


def native_queue(thread_id, runner):
    queue = runner(["bb", "thread", "queue", "list", thread_id, "--json"])
    if not isinstance(queue, list):
        raise ValueError("Unreadable native queued work")
    return queue


def reconcile(connection, runner=command_json):
    rows = connection.execute("SELECT * FROM attempts WHERE status IN ('reserved','running','uncertain')").fetchall()
    for row in rows:
        thread_id = row["thread_id"]
        if not thread_id:
            # An unknown successful spawn remains capacity-consuming until reconciled.
            if int(time.time()) - row["created"] > 900:
                connection.execute(
                    "UPDATE attempts SET status='uncertain',detail='Uncertain dispatch; inspect native thread history' "
                    "WHERE ticket=? AND thread_id IS NULL AND status IN ('reserved','uncertain')",
                    (row["ticket"],))
            continue
        thread = runner(["bb", "thread", "show", thread_id, "--json"]).get("thread", {})
        if thread.get("id") != thread_id:
            raise ValueError("Native thread identity changed")
        stopped = bool(thread.get("archivedAt") or thread.get("deletedAt"))
        if thread.get("status") != "error" and not stopped:
            # Idle origins can own durable workflows; only explicit finish releases them.
            continue
        if active_workflows(thread_id, runner) or native_queue(thread_id, runner):
            continue
        request_id = latest_turn_request(thread_id, runner)
        decision = runner(["bb", "provider-retry", "explain", thread_id, "--json"])
        if decision.get("threadId") != thread_id:
            raise ValueError("Retry decision belongs to another origin")
        diagnostic = decision.get("diagnostic") or {}
        declined = (request_id and diagnostic.get("requestId") == request_id and
                    diagnostic.get("decision", {}).get("kind") == "decline")
        if not declined and not stopped:
            if row["error_request"] != request_id or row["error_since"] is None:
                connection.execute(
                    "UPDATE attempts SET error_request=?,error_since=? "
                    "WHERE ticket=? AND thread_id=? AND status IN ('running','uncertain')",
                    (request_id, int(time.time()), row["ticket"], thread_id))
            elif int(time.time()) - row["error_since"] >= 60:
                connection.execute(
                    "UPDATE attempts SET status='uncertain',detail='Native error has no matching retry decision; inspect origin' "
                    "WHERE ticket=? AND thread_id=? AND status IN ('running','uncertain')",
                    (row["ticket"], thread_id))
            continue
        # Recheck after the retry handoff: a queued retry or new requested turn owns it.
        fresh = runner(["bb", "thread", "show", thread_id, "--json"]).get("thread", {})
        if (fresh.get("id") != thread_id or
                (fresh.get("status") != "error" and not (fresh.get("archivedAt") or fresh.get("deletedAt"))) or
                active_workflows(thread_id, runner) or native_queue(thread_id, runner) or
                latest_turn_request(thread_id, runner) != request_id):
            continue
        connection.execute(
            "UPDATE attempts SET status='blocked',detail='Native origin stopped with no durable work or current retry' "
            "WHERE ticket=? AND thread_id=? AND status IN ('running','uncertain')",
            (row["ticket"], thread_id))


def origin_prompt(config, pr, ticket):
    args = {"repository": config["repository"], "author": config["author"],
            "number": pr["number"], "controller": config["controller"],
            "deployment_config": config["config_path"], "ticket": ticket}
    return ("Execute the owner's authorized autonomous PR lifecycle for this one PR. "
            "This is standing authorization to diagnose, fix, verify, independently review and merge eligible "
            "same-repository owner PRs; it is not authority to weaken checks, change policy, force push, "
            "publish false approvals, or use unrelated repositories. Preserve the native auto permission mode.\n"
            "Read the trusted deployed workflow and verify its SHA-256. Validate using "
            "bb workflows validate --script with the actual source, then run bb_workflow_run "
            "with script containing those same bytes. Do not pass a thread-storage path to a workspace-confined file selector. "
            "Do not implement or merge in this origin thread; workers and the deterministic gate own those actions. "
            "After launch, yield the turn while the durable workflow runs: its completion notification resumes this origin. "
            "Do not sleep, poll statuses, or repeatedly read worker logs. Do not report completion while workers run.\n"
            f"Trusted workflow: {config['workflow']}\n"
            f"Expected workflow SHA-256: {config['workflow_sha256']}\n"
            f"Workflow args: {json.dumps(args, sort_keys=True)}\n"
            f"On workflow completion, run python3 {str(Path(config['controller']).with_name('lifecycle_trigger.py'))} "
            f"finish --config {config['config_path']} --ticket {ticket} --outcome OUTCOME "
            "using BB_THREAD_ID as origin identity. "
            "Use outcome completed only after a verified merge, waiting for pending CI, otherwise blocked. "
            "Never reset attempts, self-reschedule, or create another automation. Report actual evidence and exceptions only.")


def dispatch(connection, config, prs, runner=command_json):
    started = []
    for pr in sorted(prs, key=lambda row: row["number"]):
        if pr.get("dispatchable") is not True or pr.get("author", "").casefold() != config["author"].casefold():
            continue
        if reservation_history(connection, config, pr["number"]) is None:
            continue
        fresh = runner([sys.executable, "-I", config["controller"], "inspect", "--repo", config["repository"],
                        "--number", str(pr["number"]), "--author", config["author"], "--report-only"], timeout=180)
        if fresh.get("number") != pr["number"] or fresh.get("repository") != config["repository"]:
            raise ValueError("Fresh candidate identity does not match the scan")
        if fresh.get("dispatchable") is not True or fresh.get("author", "").casefold() != config["author"].casefold():
            continue
        pr = fresh
        ticket = reserve(connection, config, pr)
        if ticket is None:
            continue
        thread_id = None
        try:
            response = runner(["bb", "thread", "create", "--project", config["project"],
                               "--new-environment", "worktree", "--base-branch", config["source_sha"],
                               "--provider", config["provider"], "--model", config["model"],
                               "--reasoning-level", config["reasoning"], "--permission-mode", "auto",
                               "--title", f"Autonomous PR #{pr['number']}", "--prompt-file", "-", "--json"],
                              stdin=origin_prompt(config, pr, ticket))
            native_id = response.get("id")
            if not isinstance(native_id, str) or not native_id.startswith("thr_"):
                raise ValueError("Native dispatcher did not return a thread ID")
            thread_id = native_id
            updated = connection.execute(
                "UPDATE attempts SET status='running',thread_id=? WHERE ticket=? "
                "AND status IN ('reserved','uncertain') AND thread_id IS NULL",
                (thread_id, ticket))
            if updated.rowcount != 1:
                raise ValueError(f"Native origin {thread_id} exists but dispatch ownership changed")
            started.append({"number": pr["number"], "thread_id": thread_id})
        except Exception:
            connection.execute(
                "UPDATE attempts SET status='uncertain',thread_id=COALESCE(thread_id,?),"
                "detail='Dispatch failed or publication uncertain' WHERE ticket=?",
                (thread_id, ticket))
            raise
    return started


def dispatch_exceptions(connection, config, prs):
    exceptions = [dict(row) for row in connection.execute(
        "SELECT number,thread_id,detail FROM attempts WHERE status='uncertain'")]
    for pr in prs:
        if pr.get("state") != "open" or pr.get("author", "").casefold() != config["author"].casefold():
            continue
        attempts = connection.execute(
            "SELECT status,thread_id FROM attempts WHERE repository=? AND number=? ORDER BY rowid DESC",
            (config["repository"], pr["number"])).fetchall()
        if len(attempts) >= config["max_attempts"] and not any(
                row["status"] in (*ACTIVE, "uncertain") for row in attempts):
            exceptions.append({
                "number": pr["number"], "thread_id": attempts[0]["thread_id"],
                "code": "attempt_budget_exhausted", "attempts": len(attempts),
                "limit": config["max_attempts"],
                "detail": "Attempt budget exhausted; inspect the last native origin",
            })
    return exceptions



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("tick", "status", "finish"), nargs="?", default="tick")
    parser.add_argument("--config", default=os.environ.get("SDLC_CONFIG"), required=not os.environ.get("SDLC_CONFIG"))
    parser.add_argument("--ticket")
    parser.add_argument("--outcome", choices=("completed", "waiting", "blocked"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    config = load_config(Path(args.config))
    with closing(database(config["state_dir"])) as connection:
        if args.mode == "finish":
            finish(connection, args.ticket, os.environ.get("BB_THREAD_ID"), args.outcome)
            print(json.dumps({"status": "recorded", "outcome": args.outcome}))
            return 0
        if args.mode == "status":
            print(json.dumps([dict(row) for row in connection.execute("SELECT * FROM attempts ORDER BY created")]))
            return 0
        if not args.dry_run:
            reconcile(connection)
        report = command_json([sys.executable, config["controller"], "scan", "--repo", config["repository"], "--author", config["author"]], timeout=180)
        prs = report["pull_requests"]
        if args.dry_run:
            print(json.dumps({"mode": "dry-run", "open_prs": len(prs),
                              "candidates": [p["number"] for p in prs if p.get("dispatchable") is True]}))
            return 0
        started = dispatch(connection, config, prs)
        report = {"started": started} if started else {}
        exceptions = dispatch_exceptions(connection, config, prs)
        if exceptions:
            report["exceptions"] = exceptions
        if not report:
            report["wakeAgent"] = False
        print(json.dumps(report))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(f"Autonomous dispatch failed closed: {str(error)[:500]}", file=sys.stderr)
        raise SystemExit(1) from None
