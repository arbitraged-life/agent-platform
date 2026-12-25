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
BRANCH_CHANGING_COMMANDS = frozenset(
    {"checkout", "switch", "rebase", "bisect", "symbolic-ref"}
)
# Shell words that can precede a command, as in "if ...; then git push".
SHELL_KEYWORDS = frozenset(
    {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}"}
)
# git's own commands (`git --list-cmds=main`, git 2.43); git never lets an alias
# replace one, so these need no lookup and don't hide a branch change.
GIT_BUILTINS = frozenset(
    {
        "add",
        "am",
        "annotate",
        "apply",
        "archive",
        "bisect",
        "blame",
        "branch",
        "bugreport",
        "bundle",
        "cat-file",
        "check-attr",
        "check-ignore",
        "check-mailmap",
        "check-ref-format",
        "checkout",
        "checkout--worker",
        "checkout-index",
        "cherry",
        "cherry-pick",
        "clean",
        "clone",
        "column",
        "commit",
        "commit-graph",
        "commit-tree",
        "config",
        "count-objects",
        "credential",
        "credential-cache",
        "credential-cache--daemon",
        "credential-store",
        "daemon",
        "describe",
        "diagnose",
        "diff",
        "diff-files",
        "diff-index",
        "diff-tree",
        "difftool",
        "difftool--helper",
        "fast-export",
        "fast-import",
        "fetch",
        "fetch-pack",
        "filter-branch",
        "fmt-merge-msg",
        "for-each-ref",
        "for-each-repo",
        "format-patch",
        "fsck",
        "fsck-objects",
        "fsmonitor--daemon",
        "gc",
        "get-tar-commit-id",
        "grep",
        "hash-object",
        "help",
        "hook",
        "http-backend",
        "http-fetch",
        "http-push",
        "imap-send",
        "index-pack",
        "init",
        "init-db",
        "instaweb",
        "interpret-trailers",
        "log",
        "ls-files",
        "ls-remote",
        "ls-tree",
        "mailinfo",
        "mailsplit",
        "maintenance",
        "merge",
        "merge-base",
        "merge-file",
        "merge-index",
        "merge-octopus",
        "merge-one-file",
        "merge-ours",
        "merge-recursive",
        "merge-recursive-ours",
        "merge-recursive-theirs",
        "merge-resolve",
        "merge-subtree",
        "merge-tree",
        "mergetool",
        "mktag",
        "mktree",
        "multi-pack-index",
        "mv",
        "name-rev",
        "notes",
        "pack-objects",
        "pack-redundant",
        "pack-refs",
        "patch-id",
        "pickaxe",
        "prune",
        "prune-packed",
        "pull",
        "push",
        "quiltimport",
        "range-diff",
        "read-tree",
        "rebase",
        "receive-pack",
        "reflog",
        "remote",
        "remote-ext",
        "remote-fd",
        "remote-ftp",
        "remote-ftps",
        "remote-http",
        "remote-https",
        "repack",
        "replace",
        "request-pull",
        "rerere",
        "reset",
        "restore",
        "rev-list",
        "rev-parse",
        "revert",
        "rm",
        "send-pack",
        "sh-i18n--envsubst",
        "shell",
        "shortlog",
        "show",
        "show-branch",
        "show-index",
        "show-ref",
        "sparse-checkout",
        "stage",
        "stash",
        "status",
        "stripspace",
        "submodule",
        "submodule--helper",
        "subtree",
        "switch",
        "symbolic-ref",
        "tag",
        "unpack-file",
        "unpack-objects",
        "update-index",
        "update-ref",
        "update-server-info",
        "upload-archive",
        "upload-archive--writer",
        "upload-pack",
        "var",
        "verify-commit",
        "verify-pack",
        "verify-tag",
        "version",
        "web--browse",
        "whatchanged",
        "worktree",
        "write-tree",
    }
)
UNKNOWN_TARGET_REASON = (
    "Can't tell which branch this push updates; push an explicit feature branch."
)


SHELL_PUNCTUATION = ";&|()<>"
# Private-use characters stand in for punctuation inside quotes while lexing.
QUOTED = {char: chr(0xE000 + index) for index, char in enumerate(SHELL_PUNCTUATION)}
UNQUOTED = {value: key for key, value in QUOTED.items()}


def backticks_to_dollar(command: str) -> str:
    """Rewrite `cmd` as $(cmd) outside single quotes, so one rule covers both."""
    out, quote, opened, escaped = [], "", False, False
    for char in command:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif char == "'" and quote in {"", "'"}:
            quote = "" if quote else "'"
        elif char == '"' and quote in {"", '"'}:
            quote = "" if quote else '"'
        elif char == "`" and quote != "'":
            out.append(")" if opened else "$(")
            opened = not opened
            continue
        out.append(char)
    return "".join(out)


def mask_quoted(command: str) -> str:
    """Hide shell punctuation inside quotes so the lexer can't split on it."""
    masked, quote, escaped = [], "", False
    for char in command:
        if escaped:
            escaped = False
        elif char == "\\" and quote != "'":
            escaped = True
        elif quote and char == quote:
            quote = ""
        elif not quote and char in "'\"":
            quote = char
        elif quote and char in QUOTED:
            char = QUOTED[char]
        masked.append(char)
    return "".join(masked)


def segments(command: str) -> list[list[str]]:
    """Split a shell command into simple commands on control operators."""
    # posix mode unquotes words, mid-word quotes too; punctuation inside quotes
    # is masked first, so a quoted ";" stays part of its argument.
    text = backticks_to_dollar(command.replace("\\\n", " "))
    text = mask_quoted(text).replace("\n", " ; ")
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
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
        elif token in SEPARATORS or (token and set(token) <= set(";&|()")):
            parts.append([])
        else:
            parts[-1].append("".join(UNQUOTED.get(char, char) for char in token))
    return [part for part in parts if part]


def command_start(tokens: list[str]) -> int:
    """Index of the program after VAR=value assignments and wrappers like sudo."""
    index = 0
    while index < len(tokens):
        token = tokens[index]
        name, equals, _ = token.partition("=")
        if token in SHELL_KEYWORDS or (equals and name.isidentifier()):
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
    """The git global options that choose the repository and config a call sees."""
    kept: list[str] = []
    for position, option in enumerate(options):
        separate = option in {"-C", "-c", "--git-dir", "--work-tree"}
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


def git_toplevel(location: list[str], cwd: str | None) -> str | None:
    """The worktree top that git runs shell aliases and rebase --exec from."""
    try:
        result = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
            ["git", *location, "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() or None


def payload_state(
    location: list[str], cwds: list[str | None], branch_known: bool
) -> dict:
    """Starting state for a command git runs for us: a shell alias or rebase --exec.

    git runs it from the selected worktree's top, and with --git-dir or
    --work-tree it exports that repository, so HEAD there is treated as unknown.
    """
    tops = [git_toplevel(location, cwd) or cwd for cwd in cwds]
    exported = any(o.startswith(("--git-dir", "--work-tree")) for o in location)
    return {"cwds": tops, "branch_known": branch_known and not exported}


def git_config_get(location: list[str], cwd: str | None, key: str) -> str | None:
    """One git config value, or None when unset or unreadable."""
    try:
        result = subprocess.run(  # nosec B603 B607 - fixed git argv, no shell
            ["git", *location, "config", "--get", key],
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
            matches = [long for long in value_longs if long.startswith(name)]
            if name not in value_longs and len(name) >= 5 and len(matches) == 1:
                name = matches[0]  # git accepts unique abbreviations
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
    args: list[str],
    location: list[str],
    cwds: list[str | None],
    branch_known: bool,
) -> tuple[list[str], str | None]:
    """Destination branches of a push, or a reason to block it outright.

    ``cwds`` lists every directory the push may run in (a ``cd`` earlier in
    the command can fail or be skipped); the last one is the likeliest.
    """
    cwd = cwds[-1]
    flags, positional, values = split_options(args, OPTION_SPECS["push"])
    if any(pushes_every_ref(flag) for flag in flags):
        return [], EVERY_REF_REASON
    refspecs = positional if "--repo" in flags else positional[1:]
    # git accepts unique prefixes such as --ta and --no-ta
    tag_flags = [
        flag
        for flag in flags
        if (len(flag) > 3 and "--tags".startswith(flag))
        or (len(flag) > 6 and "--no-tags".startswith(flag))
    ]
    if not refspecs and tag_flags and not tag_flags[-1].startswith("--no-"):
        return [], None  # git pushes refs/tags/* only, not configured branches
    if not refspecs:
        if "--repo" in flags:
            remote = values.get("--repo") or None
        else:
            remote = positional[0] if positional else None
        refspecs = configured_push_refspecs(location, cwd, remote)
    if not refspecs:
        mode = git_config_get(location, cwd, "push.default") or "simple"
        if mode == "matching":
            return [], EVERY_REF_REASON
        refspecs = ["HEAD"]
        if mode in {"upstream", "tracking"}:
            refspecs = ["UPSTREAM"]
    targets = []
    for refspec in refspecs:
        source, colon, destination = refspec.lstrip("+").rpartition(":")
        if not colon:
            source = destination
        if refspec in {":", "+:"} or "*" in destination:
            return [], EVERY_REF_REASON  # matching or wildcard refspecs reach main
        destination = destination or source  # "main:" pushes main to main
        if any(mark in destination for mark in "$`"):
            return [], UNKNOWN_TARGET_REASON  # shell expansion hides the target
        if destination == "@":
            destination = "HEAD"  # git's shorthand for HEAD
        if destination in {"HEAD", "UPSTREAM"}:
            if not branch_known:
                return [], (
                    "An earlier command here can change the current branch; "
                    "run the push as its own command."
                )
            for candidate in cwds:
                branch = current_branch(location, candidate)
                if branch is None:
                    return [], UNKNOWN_TARGET_REASON
                if destination == "UPSTREAM":
                    merge = git_config_get(
                        location, candidate, f"branch.{branch}.merge"
                    )
                    branch = merge or branch
                targets.append(branch.removeprefix("refs/heads/"))
            continue
        targets.append(destination.removeprefix("refs/heads/"))
    return targets, None


def skips_hooks(flag: str) -> bool:
    """True for --no-verify and the abbreviations git accepts for it."""
    return len(flag) >= 6 and "--no-verify".startswith(flag)


def exec_payloads(args: list[str]) -> list[str]:
    """Shell commands that ``git rebase --exec``/``-x`` will run."""
    payloads = []
    for index, arg in enumerate(args):
        following = args[index + 1] if index + 1 < len(args) else ""
        name, equals, value = arg.partition("=")
        if arg.startswith("--") and len(name) >= 4 and "--exec".startswith(name):
            payloads.append(value if equals else following)
        elif arg.startswith("-") and not arg.startswith("--") and "x" in arg:
            rest = arg[arg.index("x") + 1 :]  # -x, -ix, -xCMD
            payloads.append(rest or following)
    return payloads


def check_git(
    options: list[str],
    subcommand: str | None,
    args: list[str],
    cwds: list[str | None] | None = None,
    branch_known: bool = True,
    depth: int = 0,
) -> str | None:
    cwds = cwds or [None]
    if depth > 8:
        return "This git alias expands into itself; run the git command directly."
    lowered = [option.lower() for option in options]
    for option in lowered:
        if any(key in option for key in HOOK_BYPASS_KEYS):
            return "Overriding core.hooksPath skips the repository's git hooks."
    if subcommand is None:
        return None
    location = location_options(options)
    if subcommand not in GIT_BUILTINS:
        alias = git_config_get(location, cwds[-1], f"alias.{subcommand}")
        if alias and alias.startswith("!"):  # git appends the call's arguments
            return check_command(
                " ".join([alias[1:], *map(shlex.quote, args)]),
                payload_state(location, cwds, branch_known),
            )
        if alias:
            try:
                expanded = shlex.split(alias)
            except ValueError:
                return UNKNOWN_TARGET_REASON
            if expanded:
                return check_git(
                    options,
                    expanded[0],
                    expanded[1:] + args,
                    cwds,
                    branch_known,
                    depth + 1,
                )
    if subcommand == "for-each-repo":  # runs a git command in each listed repo
        rest = list(args)
        while rest and rest[0].startswith("-"):
            option = rest.pop(0)
            if option == "--":
                break
            if option == "--config" and rest:
                rest.pop(0)  # its value
        if not rest:
            return None
        if rest[0] not in GIT_BUILTINS:  # an alias there can't be read from here
            return "git for-each-repo runs an alias in other repositories; run it directly."
        # HEAD in those repositories is unknown here, so a HEAD push blocks.
        return check_git(options, rest[0], rest[1:], cwds, False, depth + 1)
    if subcommand == "rebase":
        nested = payload_state(location, cwds, branch_known)
        for payload in exec_payloads(args):  # one shared state, run in order
            reason = check_command(payload, nested)
            if reason:
                return reason
    if subcommand == "config" and changes_hooks_path(args):
        return "Changing core.hooksPath turns off the repository's git hooks."
    spec = OPTION_SPECS.get(subcommand, OPTION_SPECS["default"])
    flags, positional, _ = split_options(args, spec)
    if subcommand in NO_VERIFY_COMMANDS and any(map(skips_hooks, flags)):
        return "--no-verify skips the repository's git hooks; fix what the hook reports instead."
    if subcommand == "commit" and "-n" in flags:
        return "git commit -n skips the repository's git hooks; fix what the hook reports instead."
    if subcommand == "push":
        targets, reason = push_targets(args, location, cwds, branch_known)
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
    sections = {
        "--remove-section",
        "--rename-section",
        "remove-section",
        "rename-section",
    }
    if sections & set(lowered) and "core" in lowered:
        return True  # removing or renaming [core] drops core.hooksPath
    if not any(any(key in arg for key in HOOK_BYPASS_KEYS) for arg in lowered):
        return False
    positional = [arg for arg in lowered if not arg.startswith("-")]
    if CONFIG_READ_FLAGS & {arg for arg in lowered if arg.startswith("-")} or (
        positional[:1] in (["get"], ["list"])
    ):
        return False
    rest = [arg for arg in args if arg not in {"--local", "set"}]
    return not (
        len(rest) == 2
        and rest[0].lower() in HOOK_BYPASS_KEYS
        and rest[1] in REPO_HOOKS_PATHS
    )


def shell_payload(tokens: list[str], start: int) -> str | None:
    """The command a shell runs with -c (also -lc or -e -c): the first word after its options."""
    has_c, index = False, start + 1
    while index < len(tokens):
        word = tokens[index]
        if word == "--":
            index += 1
            break
        if word in {"-o", "+o", "-O", "+O", "--rcfile", "--init-file"}:
            index += 2  # these take a value
            continue
        if word.startswith(("-", "+")) and len(word) > 1:
            short = not word.startswith("--")
            has_c = has_c or (short and "c" in word[1:])
            # each o or O in a short cluster (-eo, -oe) takes the next word
            index += 1 + (sum(char in "oO" for char in word[1:]) if short else 0)
            continue
        break
    return tokens[index] if has_c and index < len(tokens) else None


def substitutions(text: str) -> list[str]:
    """Bodies of $(...) and `...` command substitutions in one word.

    Words reach here unquoted, so a substitution that was inside quotes is
    checked too (single-quoted ones err toward blocking).
    """
    bodies, index = [], 0
    while index < len(text):
        if text.startswith("$(", index):
            depth, end = 1, index + 2
            while end < len(text) and depth:
                depth += {"(": 1, ")": -1}.get(text[end], 0)
                end += 1
            bodies.append(text[index + 2 : end - 1] if not depth else text[index + 2 :])
            index = end
        elif text[index] == "`":
            end = text.find("`", index + 1)
            end = len(text) if end < 0 else end
            bodies.append(text[index + 1 : end])
            index = end + 1
        else:
            index += 1
    return bodies


def check_command(command: str, state: dict | None = None) -> str | None:
    """Return the reason to block ``command``, or None to allow it.

    ``state`` carries what earlier commands did (directories entered, and
    whether the branch may have changed) into nested shells and back.
    """
    try:
        parsed = segments(command)
    except ValueError:
        return None
    state = state if state is not None else {"cwds": [None], "branch_known": True}
    for tokens in parsed:
        if any("GIT_CONFIG" in t.upper() and "hookspath" in t.lower() for t in tokens):
            return "Setting core.hooksPath through GIT_CONFIG_* skips the git hooks."
        for body in (body for token in tokens for body in substitutions(token)):
            nested = {
                "cwds": list(state["cwds"]),
                "branch_known": state["branch_known"],
            }
            reason = check_command(body, nested)
            if reason:
                return reason
            state["branch_known"] = nested["branch_known"]
        start = command_start(tokens)
        if start >= len(tokens):
            continue
        if tokens[start] == "cd" and start + 1 < len(tokens):
            base = state["cwds"][-1] or os.getcwd()
            target = os.path.join(base, os.path.expanduser(tokens[start + 1]))
            state["cwds"] = [*state["cwds"], target]  # the cd may fail or be skipped
            continue
        if os.path.basename(tokens[start]) in SHELLS:
            payload = shell_payload(tokens, start)
            if payload is not None:
                nested = {
                    "cwds": list(state["cwds"]),
                    "branch_known": state["branch_known"],
                }
                reason = check_command(payload, nested)
                if reason:
                    return reason
                state["branch_known"] = nested["branch_known"]
                continue
        call = git_call(tokens)
        if call is None:
            continue
        reason = check_git(
            *call, cwds=state["cwds"], branch_known=state["branch_known"]
        )
        if reason:
            return reason
        renames = call[1] == "branch" and any(
            arg in {"-m", "-M"} or (len(arg) >= 4 and "--move".startswith(arg))
            for arg in call[2]
        )
        reads_ref = (
            call[1] == "symbolic-ref"
            and len([arg for arg in call[2] if not arg.startswith("-")]) < 2
        )
        # An alias or external git-* command may change branch without saying so.
        unknown = call[1] is not None and (
            call[1] not in GIT_BUILTINS or call[1] == "for-each-repo"
        )
        if (
            (call[1] in BRANCH_CHANGING_COMMANDS and not reads_ref)
            or renames
            or unknown
        ):
            state["branch_known"] = False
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
    if not hooks_path:
        state = "not active in this session"
    elif os.path.isdir(hooks_path):
        state = f"active ({hooks_path})"
    else:
        state = f"set to {hooks_path}, which is not a folder here, so they won't run"
    return (
        f"Cloud session. Repository git hooks: {state}. "
        f"Before committing, run {VALIDATE_HINT}. "
        "Never bypass hooks with --no-verify."
    )


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else ""
    if mode == "session-start":
        notes = session_notes()
        if notes:
            print(notes)
        return 0
    if mode not in {"hook", "check"}:
        print(__doc__.strip(), file=sys.stderr)
        return 64
    try:
        if mode == "hook":
            command = hook_command(sys.stdin)
            reason = check_command(command) if command else None
        else:
            reason = check_command(" ".join(argv[2:]))
    except RecursionError:  # e.g. an alias that runs itself through a shell
        reason = "This command nests too deeply to check; run its parts directly."
    if reason:
        print(f"Blocked by agent_guard: {reason}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
