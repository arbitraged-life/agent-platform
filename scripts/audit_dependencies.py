#!/usr/bin/env python3
"""Fail-closed, read-only advisory audit of every owned npm lockfile.

Dependency changes come from Renovate/approved PRs. This checker does not
install, regenerate lockfiles, or mutate provider/account settings.
"""
import json
import os
from pathlib import Path
import shutil
# qlty-ignore(bandit:B404): Read-only Git inventory and npm audit, no shell or package install.
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
LOCKFILES = (
    "package-lock.json",
    "skills/turnstile-spin/templates/worker/package-lock.json",
    "runtime/bb-plugin-dagu/package-lock.json",
)
SEVERITIES = ("info", "low", "moderate", "high", "critical")


def check_source_inventory(root):
    # Exported snapshots have no index. Never discover a parent checkout's index.
    if not os.path.lexists(root / ".git"):
        return
    git = shutil.which("git")
    if not git:
        raise RuntimeError("Git is required to verify the npm lockfile inventory")
    # Git's directory flag does not override an inherited alternate index,
    # common directory, pathspec mode, or injected Git configuration.
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    try:
        # qlty-ignore(bandit:B603): PATH-resolved Git, literal read-only argv, no shell.
        # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
        entries = subprocess.check_output(
            [git, "--git-dir=.git", "ls-files", "--stage", "--no-recurse-submodules", "-z", "--",
             ":(glob)**/package-lock.json", ":(glob)**/npm-shrinkwrap.json"],
            cwd=root, env=environment, stderr=subprocess.PIPE, timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Cannot verify npm lockfile inventory from the Git index") from exc
    entries = tuple(entry for entry in entries.split(b"\0")
                    if entry and not entry.startswith(b"160000 "))
    tracked = {os.fsdecode(entry.split(b"\t", 1)[1]) for entry in entries}
    declared = set(LOCKFILES)
    differences = [f"unlisted: {name!r}" for name in sorted(tracked - declared)]
    differences.extend(f"not tracked: {name!r}" for name in sorted(declared - tracked))
    if differences:
        raise RuntimeError("Review LOCKFILES in scripts/audit_dependencies.py: " + ", ".join(differences))
    # npm reads working files, not index blobs. Require the same bytes at both
    # observations, without filters or stat-cache shortcuts hiding divergence.
    for entry in entries:
        metadata, name = entry.split(b"\t", 1)
        mode, object_id, stage = metadata.split()
        relative = os.fsdecode(name)
        if (mode not in {b"100644", b"100755"} or stage != b"0"
                or (root / relative).is_symlink()):
            raise RuntimeError(f"Audited npm lockfile differs from the Git index: {relative}")
        try:
            # qlty-ignore(bandit:B603): PATH-resolved Git, read-only blob hash, no shell or filters.
            # nosemgrep: python.lang.security.audit.dangerous-subprocess-use-audit
            working_id = subprocess.check_output(
                [git, "--git-dir=.git", "hash-object", "--no-filters", "--", relative],
                cwd=root, env=environment, stderr=subprocess.PIPE, timeout=30,
            ).strip()
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"Cannot verify npm lockfile contents against the Git index: {relative}") from exc
        if working_id != object_id:
            raise RuntimeError(f"Audited npm lockfile differs from the Git index: {relative}")
    return entries


def audit_dependencies(root=ROOT, *, runner=subprocess.run):
    inventory = check_source_inventory(root)
    for relative in LOCKFILES:
        lock = root / relative
        manifest = lock.parent / "package.json"
        if not lock.is_file() or not manifest.is_file():
            raise RuntimeError(f"Missing audited package manifest/lock: {relative}")
        # npm always prefers shrinkwrap over package-lock in the same directory,
        # including an untracked sibling that the Git inventory cannot discover.
        if (os.path.lexists(lock.parent / "package-lock.json")
                and os.path.lexists(lock.parent / "npm-shrinkwrap.json")):
            raise RuntimeError(f"Coexisting npm lockfiles in {lock.parent.relative_to(root)}")
    reports = []
    for relative in LOCKFILES:
        lock = root / relative
        # npm audit uses the registry to check advisories. Lockfile-only ensures
        # no install or lockfile rewrite; include devDependencies (e.g. Vite).
        command = ["npm", "audit", "--package-lock-only", "--audit-level=high",
                   "--include=dev", "--json", "--ignore-scripts", "--no-fund", "--no-update-notifier"]
        try:
            result = runner(command, cwd=lock.parent, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"Dependency advisory lookup unavailable: {relative}") from exc
        # Fail closed on unexpected diagnostic output even if npm exits 0.
        # A transport error may leave plausible but incomplete JSON on stdout.
        if result.stderr and result.stderr.strip():
            raise RuntimeError(f"Dependency advisory stderr unavailable: {relative}")
        try:
            report = json.loads(result.stdout)
            counts = report["metadata"]["vulnerabilities"]
            if not isinstance(counts, dict):
                raise ValueError("invalid advisory counts")
            if any(type(counts.get(level)) is not int or counts[level] < 0 for level in SEVERITIES):
                raise ValueError("invalid advisory counts")
            issues = report["vulnerabilities"]
            if not isinstance(issues, dict) or any(
                    not isinstance(detail, dict) or detail.get("severity") not in SEVERITIES
                    for detail in issues.values()):
                raise ValueError("invalid vulnerability map")
            if bool(issues) != any(counts[level] for level in SEVERITIES):
                raise ValueError("inconsistent advisory summary and vulnerability map")
        except (ValueError, KeyError, TypeError) as exc:
            raise RuntimeError(f"Dependency advisory response unavailable: {relative}") from exc
        exposed = sorted(name for name, detail in issues.items()
                         if detail["severity"] in {"high", "critical"})
        reports.append({"lockfile": relative, "counts": {k: counts[k] for k in SEVERITIES},
                        "vulnerable_high_packages": exposed})
        if result.returncode != 0 or exposed or counts["high"] or counts["critical"]:
            names = ", ".join(exposed[:20]) or "unclassified audit failure"
            raise RuntimeError(f"Unresolved high/critical dependency advisories in {relative}: {names}")
    # Detect changes still present at this observation, not an atomic snapshot.
    if check_source_inventory(root) != inventory:
        raise RuntimeError("npm lockfile inventory changed during the dependency audit")
    return reports


def main():
    try:
        reports = audit_dependencies()
    except RuntimeError as error:
        print(f"Dependency advisory check failed closed: {error}", file=sys.stderr)
        return 1
    for report in reports:
        counts = report["counts"]
        print(f"{report['lockfile']}: high={counts['high']}, critical={counts['critical']}; "
              f"lower-severity advisories={counts['low']+counts['moderate']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
