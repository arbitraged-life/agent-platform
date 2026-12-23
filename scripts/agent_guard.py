#!/usr/bin/env python3
"""Agent-neutral shell guard for coding agents working in this repository.

Git hooks stop risky commits and pushes on a configured checkout, but a fresh
cloud session often runs without ``core.hooksPath`` set. This guard covers the
same few rules before the command runs, so any agent can call it:

    agent_guard.py hook            # PreToolUse JSON on stdin (Claude Code, Codex)
    agent_guard.py check CMD ...   # check one shell command string
    agent_guard.py session-start   # cloud-session notes for the agent's context

Exit 2 blocks the command and prints the reason on stderr; exit 0 lets the
agent's normal permission flow decide. Unparseable input is not blocked here:
git hooks and CI remain the enforcing gates. Standard library only.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess  # nosec B404 - fixed git argv lists only, never a shell
import sys

# Repository policy. Keep in step with AGENTS.md and the git hooks.
PROTECTED_BRANCHES = frozenset({"main", "master"})
FORBID_STAGE_ALL = False
VALIDATE_HINT = "./scripts/validate (run ./scripts/setup first in a fresh checkout)"

MAX_STDIN = 65536
SEPARATORS = frozenset({";", "&&", "||", "|", "&", "\n", "(", ")"})
HOOK_BYPASS_KEYS = ("core.hookspath",)
NO_VERIFY_COMMANDS = frozenset(
    {"commit", "push", "merge", "rebase", "cherry-pick", "am", "revert"}
)
# git options that take a separate value before the subcommand.
GIT_VALUE_OPTIONS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env"}
)
CONFIG_READ_FLAGS = frozenset(
    {"get", "--get", "--get-all", "--get-regexp", "-l", "--list", "list"}
)
# Command wrappers that may precede git, with their options that take a value.
WRAPPER_VALUE_OPTIONS = {
    "sudo": frozenset(
        {
            "-u",
            "-g",
            "-U",
            "-C",
            "-D",
            "-h",
            "-p",
            "-r",
            "-t",
            "--user",
            "--group",
            "--chdir",
        }
    ),
    "env": frozenset({"-u", "-C", "--unset", "--chdir"}),
    "nice": frozenset({"-n", "--adjustment"}),
    "time": frozenset({"-o", "-f", "--output", "--format"}),
    "exec": frozenset({"-a"}),
    "command": frozenset(),
    "nohup": frozenset(),
}
# git commit short options whose value follows in the same cluster or next token.
COMMIT_VALUE_SHORTS = frozenset("mFCcSut")


def segments(command: str) -> list[list[str]]:
    """Split a shell command into simple commands on control operators."""
    lexer = shlex.shlex(
        command.replace("\n", " ; "), posix=True, punctuation_chars=True
    )
    lexer.whitespace_split = True
    parts: list[list[str]] = [[]]
    for token in lexer:
        if token in SEPARATORS or set(token) <= set(";&|()"):
            parts.append([])
        else:
            parts[-1].append(token)
    return [part for part in parts if part]


def command_start(tokens: list[str]) -> int:
    """Index of the program after VAR=value assignments and wrappers like sudo."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        name, equals, _ = token.partition("=")
        if equals and name.isidentifier():
            index += 1
            continue
        value_options = WRAPPER_VALUE_OPTIONS.get(os.path.basename(token))
        if value_options is None:
            return index
        index += 1
        while index < len(tokens) and tokens[index].startswith("-"):
            option = tokens[index]
            index += 1
            if option == "--":
                break
            if option in value_options:
                index += 1
    return index


def git_call(tokens: list[str]) -> tuple[list[str], str | None, list[str]] | None:
    """Return (global options, subcommand, subcommand args) for a git call."""
    index = command_start(tokens)
    if index >= len(tokens) or os.path.basename(tokens[index]) != "git":
        return None
    index += 1
    options: list[str] = []
    while index < len(tokens) and tokens[index].startswith("-"):
        option = tokens[index]
        options.append(option)
        index += 1
        if option in GIT_VALUE_OPTIONS and index < len(tokens):
            options.append(tokens[index])
            index += 1
    if index >= len(tokens):
        return options, None, []
    return options, tokens[index], tokens[index + 1 :]


def location_options(options: list[str]) -> list[str]:
    """The git global options that choose which repository a call acts on."""
    kept: list[str] = []
    for position, option in enumerate(options):
        separate = option in {"-C", "--git-dir", "--work-tree"}
        if separate and position + 1 < len(options):
            kept += [option, options[position + 1]]
        elif option.startswith(("-C", "--git-dir=", "--work-tree=")) and not separate:
            kept.append(option)
    return kept


def current_branch(location: list[str], cwd: str | None) -> str | None:
    try:
        result = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
            ["git", *location, "symbolic-ref", "--quiet", "--short", "HEAD"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def commit_skips_hooks(args: list[str]) -> bool:
    for arg in args:
        if arg == "--":
            break
        if arg.startswith("-") and not arg.startswith("--"):
            for flag in arg[1:]:
                if flag == "n":
                    return True
                if flag in COMMIT_VALUE_SHORTS:
                    break
    return False


def push_targets(
    args: list[str], location: list[str], cwd: str | None
) -> tuple[list[str], bool]:
    """Destination branches of a push, and whether it pushes every ref."""
    positional: list[str] = []
    every_ref = False
    skip_next = False
    for arg in args:
        if skip_next:
            skip_next = False
            continue
        if arg in {"--all", "--mirror", "--branches"}:
            every_ref = True
        elif arg in {"-o", "--push-option", "--repo", "--receive-pack", "--exec"}:
            skip_next = True
        elif not arg.startswith("-"):
            positional.append(arg)
    refspecs = positional[1:]
    if not refspecs:
        branch = current_branch(location, cwd)
        return ([branch] if branch else []), every_ref
    targets = []
    for refspec in refspecs:
        destination = refspec.lstrip("+").rsplit(":", 1)[-1]
        if refspec in {":", "+:"} or "*" in destination:
            every_ref = True  # matching or wildcard refspecs can reach main
        if destination == "HEAD":
            destination = current_branch(location, cwd) or destination
        targets.append(destination.removeprefix("refs/heads/"))
    return targets, every_ref


def check_git(
    options: list[str], subcommand: str | None, args: list[str], cwd: str | None = None
) -> str | None:
    lowered = [option.lower() for option in options]
    for option in lowered:
        if any(key in option for key in HOOK_BYPASS_KEYS):
            return "Overriding core.hooksPath skips the repository's git hooks."
    if subcommand is None:
        return None
    if subcommand == "config" and changes_hooks_path(args):
        return "Changing core.hooksPath turns off the repository's git hooks."
    if subcommand in NO_VERIFY_COMMANDS and "--no-verify" in args:
        return "--no-verify skips the repository's git hooks; fix what the hook reports instead."
    if subcommand == "commit" and commit_skips_hooks(args):
        return "git commit -n skips the repository's git hooks; fix what the hook reports instead."
    if subcommand == "push":
        targets, every_ref = push_targets(args, location_options(options), cwd)
        if every_ref:
            return "Pushing every branch can update a protected branch; push one feature branch."
        protected = sorted(set(targets) & PROTECTED_BRANCHES)
        if protected:
            return f"Pushing to {', '.join(protected)} is blocked; push a branch and open a PR."
    stages_all = any(arg in {"-A", "--all", ".", ":/", "*"} for arg in args)
    if subcommand == "add" and FORBID_STAGE_ALL and stages_all:
        return "Stage intended paths by name; the tree is usually dirty, so never stage everything."
    return None


def changes_hooks_path(args: list[str]) -> bool:
    lowered = [arg.lower() for arg in args]
    if not any(any(key in arg for key in HOOK_BYPASS_KEYS) for arg in lowered):
        return False
    return not any(arg in CONFIG_READ_FLAGS for arg in lowered)


def check_command(command: str) -> str | None:
    """Return the reason to block ``command``, or None to allow it."""
    try:
        parsed = segments(command)
    except ValueError:
        return None
    cwd: str | None = None
    for tokens in parsed:
        if tokens[0] == "cd" and len(tokens) > 1:
            cwd = os.path.join(cwd or os.getcwd(), os.path.expanduser(tokens[1]))
            continue
        call = git_call(tokens)
        if call is None:
            continue
        reason = check_git(*call, cwd=cwd)
        if reason:
            return reason
    return None


def hook_command(stream) -> str | None:
    source = getattr(stream, "buffer", stream)  # bound bytes, not characters
    try:
        raw = source.read(MAX_STDIN + 1)
        if len(raw) > MAX_STDIN:
            return None
        payload = json.loads(raw)
    except (OSError, ValueError, RecursionError):  # bad encoding, JSON or nesting
        return None
    tool_input = payload.get("tool_input") if isinstance(payload, dict) else None
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    return command if isinstance(command, str) else None


def session_notes() -> str:
    if os.environ.get("CLAUDE_CODE_REMOTE") != "true":
        return ""
    try:
        hooks_path = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
            ["git", "config", "--get", "core.hooksPath"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        hooks_path = ""
    state = f"active ({hooks_path})" if hooks_path else "not active in this session"
    return (
        f"Cloud session. Repository git hooks: {state}. "
        f"Before committing, run {VALIDATE_HINT}. "
        "Never bypass hooks with --no-verify."
    )


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else ""
    if mode == "hook":
        command = hook_command(sys.stdin)
        reason = check_command(command) if command else None
    elif mode == "check":
        reason = check_command(" ".join(argv[2:]))
    elif mode == "session-start":
        notes = session_notes()
        if notes:
            print(notes)
        return 0
    else:
        print(__doc__.strip(), file=sys.stderr)
        return 64
    if reason:
        print(f"Blocked by agent_guard: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
