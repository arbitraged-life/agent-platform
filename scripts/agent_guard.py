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
# Values an agent may set core.hooksPath to: this repository's own hooks.
REPO_HOOKS_PATHS = frozenset({".githooks"})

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
# Per subcommand: (short options taking the next token, short options taking
# an attached value, long options taking a value), so values are not flags.
OPTION_SPECS = {
    "commit": (
        "mFCct",
        "Su",
        frozenset(
            {
                "--message",
                "--file",
                "--reuse-message",
                "--reedit-message",
                "--template",
                "--author",
                "--date",
                "--fixup",
                "--squash",
                "--cleanup",
                "--trailer",
                "--pathspec-from-file",
            }
        ),
    ),
    "push": (
        "o",
        "",
        frozenset({"--repo", "--push-option", "--receive-pack", "--exec"}),
    ),
    "rebase": (
        "sxX",
        "",
        frozenset({"--strategy", "--strategy-option", "--exec", "--onto"}),
    ),
    "default": ("mFsX", "S", frozenset({"--message", "--file", "--strategy"})),
}
SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
EVERY_REF_REASON = (
    "Pushing every branch can update a protected branch; push one feature branch."
)
BRANCH_CHANGING_COMMANDS = frozenset({"checkout", "switch", "rebase", "bisect"})


def segments(command: str) -> list[list[str]]:
    """Split a shell command into simple commands on control operators."""
    # posix=False keeps quotes, so a quoted ";" stays an argument, not a separator.
    lexer = shlex.shlex(
        command.replace("\n", " ; "), posix=False, punctuation_chars=True
    )
    lexer.whitespace_split = True
    parts: list[list[str]] = [[]]
    drop_next = False
    for token in lexer:
        if drop_next:  # the file or descriptor a redirection points at
            drop_next = False
        elif set(token) <= set("<>&|") and set(token) & set("<>"):
            if parts[-1] and parts[-1][-1].isdigit():
                parts[-1].pop()  # descriptor number, as in 2>&1
            drop_next = True
        elif token in SEPARATORS or set(token) <= set(";&|()"):
            parts.append([])
        else:
            parts[-1].append((shlex.split(token) or [""])[0])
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


def split_options(
    args: list[str], spec: tuple[str, str, frozenset[str]]
) -> tuple[list[str], list[str], dict[str, str]]:
    """Split subcommand args into flags, positionals and long-option values.

    ``spec`` is (short options taking the next token, short options taking an
    attached value, long options taking a value), so option values such as a
    commit message are never read as flags.
    """
    next_shorts, attached_shorts, value_longs = spec
    flags: list[str] = []
    positional: list[str] = []
    values: dict[str, str] = {}
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            positional += args[index:]
            break
        if arg.startswith("--"):
            name, equals, value = arg.partition("=")
            flags.append(name)
            if name in value_longs and not equals and index < len(args):
                value = args[index]
                index += 1
            values[name] = value
        elif arg.startswith("-") and len(arg) > 1:
            for position, flag in enumerate(arg[1:], start=2):
                flags.append("-" + flag)
                if flag in next_shorts:
                    index += position == len(arg)  # value is the next token
                    break
                if flag in attached_shorts:
                    break
        else:
            positional.append(arg)
    return flags, positional, values


def configured_push_refspecs(
    location: list[str], cwd: str | None, remote: str | None
) -> list[str]:
    """Refspecs that remote.<name>.push supplies when a push names none.

    With no remote named, git picks one from pushRemote, pushDefault or the
    branch's upstream, so every remote's push refspecs are checked.
    """
    if remote is None:
        query = ["--get-regexp", r"^remote\..*\.push$"]
    else:
        query = ["--get-all", f"remote.{remote}.push"]
    try:
        result = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
            ["git", *location, "config", *query],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    lines = result.stdout.splitlines()
    if remote is None:
        lines = [line.partition(" ")[2] for line in lines]
    return [line.strip() for line in lines if line.strip()]


def pushes_every_ref(flag: str) -> bool:
    """True for --all, --mirror, --branches and git's unique abbreviations."""
    if not flag.startswith("--") or len(flag) < 4:
        return False
    return any(name.startswith(flag) for name in ("--all", "--mirror", "--branches"))


def push_targets(
    args: list[str], location: list[str], cwd: str | None, branch_known: bool
) -> tuple[list[str], str | None]:
    """Destination branches of a push, or a reason to block it outright."""
    flags, positional, values = split_options(args, OPTION_SPECS["push"])
    if any(pushes_every_ref(flag) for flag in flags):
        return [], EVERY_REF_REASON
    refspecs = positional if "--repo" in flags else positional[1:]
    if not refspecs:
        if "--repo" in flags:
            remote = values.get("--repo") or None
        else:
            remote = positional[0] if positional else None
        refspecs = configured_push_refspecs(location, cwd, remote) or ["HEAD"]
    targets = []
    for refspec in refspecs:
        destination = refspec.lstrip("+").rsplit(":", 1)[-1]
        if refspec in {":", "+:"} or "*" in destination:
            return [], EVERY_REF_REASON  # matching or wildcard refspecs reach main
        if destination == "@":
            destination = "HEAD"  # git's shorthand for HEAD
        if destination == "HEAD":
            if not branch_known:
                return [], (
                    "An earlier command here can change the current branch; "
                    "run the push as its own command."
                )
            destination = current_branch(location, cwd) or destination
        targets.append(destination.removeprefix("refs/heads/"))
    return targets, None


def check_git(
    options: list[str],
    subcommand: str | None,
    args: list[str],
    cwd: str | None = None,
    branch_known: bool = True,
) -> str | None:
    lowered = [option.lower() for option in options]
    for option in lowered:
        if any(key in option for key in HOOK_BYPASS_KEYS):
            return "Overriding core.hooksPath skips the repository's git hooks."
    if subcommand is None:
        return None
    if subcommand == "config" and changes_hooks_path(args):
        return "Changing core.hooksPath turns off the repository's git hooks."
    spec = OPTION_SPECS.get(subcommand, OPTION_SPECS["default"])
    flags, positional, _ = split_options(args, spec)
    if subcommand in NO_VERIFY_COMMANDS and "--no-verify" in flags:
        return "--no-verify skips the repository's git hooks; fix what the hook reports instead."
    if subcommand == "commit" and "-n" in flags:
        return "git commit -n skips the repository's git hooks; fix what the hook reports instead."
    if subcommand == "push":
        location = location_options(options)
        targets, reason = push_targets(args, location, cwd, branch_known)
        if reason:
            return reason
        protected = sorted(set(targets) & PROTECTED_BRANCHES)
        if protected:
            return f"Pushing to {', '.join(protected)} is blocked; push a branch and open a PR."
    stages_all = {"-A", "--all"} & set(flags) or {".", ":/", "*"} & set(positional)
    if subcommand == "add" and FORBID_STAGE_ALL and stages_all:
        return "Stage intended paths by name; the tree is usually dirty, so never stage everything."
    return None


def changes_hooks_path(args: list[str]) -> bool:
    """True unless a config call only reads core.hooksPath or sets it to the
    repository's own hooks directory with a plain assignment."""
    lowered = [arg.lower() for arg in args]
    if not any(any(key in arg for key in HOOK_BYPASS_KEYS) for arg in lowered):
        return False
    if any(arg in CONFIG_READ_FLAGS for arg in lowered):
        return False
    rest = [arg for arg in args if arg not in {"--local", "set"}]
    return not (
        len(rest) == 2
        and rest[0].lower() in HOOK_BYPASS_KEYS
        and rest[1] in REPO_HOOKS_PATHS
    )


def check_command(command: str) -> str | None:
    """Return the reason to block ``command``, or None to allow it."""
    try:
        parsed = segments(command)
    except ValueError:
        return None
    cwd: str | None = None
    branch_known = True
    for tokens in parsed:
        if tokens[0] == "cd" and len(tokens) > 1:
            cwd = os.path.join(cwd or os.getcwd(), os.path.expanduser(tokens[1]))
            continue
        start = command_start(tokens)
        shell = os.path.basename(tokens[start]) if start < len(tokens) else ""
        if shell in SHELLS and "-c" in tokens[start:-1]:
            reason = check_command(tokens[tokens.index("-c", start) + 1])
            if reason:
                return reason
            continue
        call = git_call(tokens)
        if call is None:
            continue
        reason = check_git(*call, cwd=cwd, branch_known=branch_known)
        if reason:
            return reason
        renames = call[1] == "branch" and {"-m", "-M", "--move"} & set(call[2])
        if call[1] in BRANCH_CHANGING_COMMANDS or renames:
            branch_known = False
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
