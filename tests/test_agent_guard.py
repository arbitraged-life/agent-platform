"""Offline tests for scripts/agent_guard.py with synthetic commands."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import pathlib
import subprocess  # nosec B404 - runs the guard script with fixed argv
import sys
import tempfile
import unittest
from unittest import mock

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "agent_guard.py"
SPEC = importlib.util.spec_from_file_location("agent_guard", SCRIPT)
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)


class CheckCommandTest(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(guard, "current_branch", return_value="feature/x")
        self.addCleanup(patcher.stop)
        self.branch = patcher.start()
        configured = mock.patch.object(
            guard, "configured_push_refspecs", return_value=[]
        )
        self.addCleanup(configured.stop)
        self.configured = configured.start()
        config = mock.patch.object(guard, "git_config_get", return_value=None)
        self.addCleanup(config.stop)
        self.config = config.start()
        toplevel = mock.patch.object(
            guard, "git_toplevel", side_effect=lambda location, cwd: cwd
        )
        self.addCleanup(toplevel.stop)
        self.toplevel = toplevel.start()

    def blocked(self, command):
        return guard.check_command(command) is not None

    def test_allows_ordinary_work(self):
        for command in (
            "git push --atomic origin feature/x",
            "bash -c 'git status'",
            "git status --short",
            "git commit -m 'fix: no verify mentioned -n in message'",
            "git commit -am 'msg'",
            "git commit -m '- new guard tests'",
            'git commit -m "x && git push origin main"',
            "git commit --message='a; b'",
            "git commit -m '--no-verify is blocked now'",
            "git commit --message=-n",
            "git merge -m '--no-verify' feature/x",
            "git push -o ci.skip origin feature/x",
            "git push -u origin feature/x",
            "git push --force-with-lease origin feature/x",
            "npm test --prefix config && git diff",
            "echo git push origin main",
            "",
        ):
            with self.subTest(command=command):
                self.assertFalse(self.blocked(command))

    def test_blocks_hook_bypass(self):
        for command in (
            "git commit --no-verify -m x",
            "git commit -nm x",
            "git push --no-verify origin feature/x",
            "git -c core.hooksPath=/dev/null commit -m x",
            "cd sub && git -C . -c core.hookspath= commit -m x",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.blocked(command))

    def test_blocks_protected_push(self):
        for command in (
            "git push origin main",
            "git push origin HEAD:main",
            "git push origin +feature/x:refs/heads/master",
            "git push --all origin",
            "git push --mirror origin",
            "git push origin main 2>&1",
            "git push origin main >/tmp/out 2>&1 | tail -3",
            "git branch -M main && git push origin HEAD",
            "git commit --allow-empty -m ';' --no-verify",
            "git rebase -m --no-verify main",
            "git push --mir origin",
            "git push --al origin",
            "bash -c 'git push origin main'",
            'sh -c "cd x && git commit --no-verify -m y"',
            "FOO=1 git push origin main",
            "git fetch && git push origin main",
            "sudo -u root git push origin main",
            "sudo -n -- git push origin main",
            "env -u HOME FOO=1 git push origin main",
            "nice -n 5 git push origin main",
            "git push origin 'refs/heads/*:refs/heads/*'",
            "git push origin :",
            "git push --repo origin main",
            "git push --repo=origin main",
            "git switch main && git push origin HEAD",
            "git checkout main; git push",
            "git config core.hooksPath /dev/null",
            "git config --unset core.hooksPath",
            "git config --unset core.hooksPath .githooks",
            "git config --replace-all core.hooksPath /dev/null .githooks",
            "git config --global core.hooksPath .githooks",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.blocked(command))

    def test_blocks_indirect_and_disguised_bypasses(self):
        for command in (
            "git push \\\n  origin main",
            "if true; then git push origin main; fi",
            "git push origin ma'in'",
            'echo "$(git push origin main)"',
            'echo "$( (git push origin main) )"',
            'git switch main && echo "$(git push origin HEAD)"',
            "echo `git push origin main`",
            "git rebase --exe='git push origin main' feature/x",
            "git rebase -ix 'git push origin main' feature/x",
            "git branch --mov main && git push origin HEAD",
            "bash -lc 'git push origin main'",
            "git rebase --exec='git push origin main' feature/x",
            "git rebase -x 'git push origin main' feature/x",
            "git commit --no-ver -m x",
            "git push --rep=origin main",
            "git push origin main:",
            'git push origin "$TARGET"',
            (
                "GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.hooksPath "
                "GIT_CONFIG_VALUE_0=/dev/null git commit -m x"
            ),
            "export GIT_CONFIG_KEY_0=core.hooksPath",
            "git config --remove-section core",
            "git config core.hooksPath get",
            "git symbolic-ref HEAD refs/heads/main && git push origin HEAD",
            "bash -c 'git switch main' && git push",
        ):
            with self.subTest(command=command):
                self.assertTrue(self.blocked(command))

    def test_git_alias_is_checked_as_its_expansion(self):
        aliases = {"alias.p": "push origin main", "alias.sh": "!git push origin main"}
        self.config.side_effect = lambda location, cwd, key: aliases.get(key)
        self.assertTrue(self.blocked("git p"))
        self.assertTrue(self.blocked("git sh"))
        aliases["alias.p"] = "push origin feature/x"
        self.assertFalse(self.blocked("git p"))
        aliases["alias.c"] = "!git commit -m x"
        self.assertTrue(self.blocked("git c --no-verify"))
        aliases["alias.loop"] = "loop"
        self.assertTrue(self.blocked("git loop"))

    def test_tag_only_push_ignores_push_default(self):
        self.config.side_effect = lambda location, cwd, key: (
            "matching" if key == "push.default" else None
        )
        self.assertFalse(self.blocked("git push --tags origin"))
        self.assertTrue(self.blocked("git push origin"))
        self.assertTrue(self.blocked("git push --tags origin main"))
        self.assertTrue(self.blocked("git push --tags --no-tags origin"))
        self.assertTrue(self.blocked("git push --tags --no-tag origin"))
        self.assertTrue(self.blocked("git push --tags --no-ta origin"))
        self.assertFalse(self.blocked("git push --ta origin"))

        def push_default(location, cwd, key):
            if key != "push.default":
                return None
            return "current" if "-c" in location else "matching"

        self.config.side_effect = push_default
        self.assertFalse(self.blocked("git -c push.default=current push origin"))

    def test_alias_payload_runs_in_the_tracked_directory(self):
        def in_sub(cwd):
            return bool(cwd) and cwd.endswith("/sub")

        self.config.side_effect = lambda location, cwd, key: (
            "!git push origin HEAD" if key == "alias.ship" and in_sub(cwd) else None
        )
        self.branch.side_effect = lambda location, cwd: (
            "main" if in_sub(cwd) else "feature/x"
        )
        self.assertFalse(self.blocked("git ship"))
        self.assertTrue(self.blocked("cd /repo/sub && git ship"))

    def test_alias_and_rebase_exec_keep_branch_state(self):
        self.config.side_effect = lambda location, cwd, key: {
            "alias.ship": "!git push origin HEAD",
            "alias.p": "switch main",
        }.get(key)
        self.assertTrue(self.blocked("git p && git push origin HEAD"))
        for command in (
            "git for-each-repo --config=x switch main && git push origin HEAD",
            "git for-each-repo --config x push origin HEAD",
            "git for-each-repo --config=x -- push origin main",
        ):
            self.assertTrue(self.blocked(command))
        self.assertFalse(self.blocked("git for-each-repo --config=x fetch"))
        self.assertTrue(self.blocked("git for-each-repo --config=x ship"))
        self.assertTrue(self.blocked("bash -ec -c 'git push origin main'"))
        self.assertTrue(self.blocked("bash -o pipefail -c 'git push origin main'"))
        self.assertTrue(self.blocked("bash -eo pipefail -c 'git push origin main'"))
        self.assertTrue(self.blocked("bash -oe pipefail -c 'git push origin main'"))
        self.assertTrue(
            self.blocked("bash -oO pipefail extglob -c 'git push origin main'")
        )
        for read in ("for-each-ref", "rev-list HEAD", "ls-tree HEAD"):
            self.assertFalse(self.blocked(f"git {read} && git push origin HEAD"))
        self.assertTrue(
            self.blocked("git rebase -x 'git switch main' -x 'git push origin HEAD' x")
        )
        self.assertTrue(self.blocked("git --git-dir=/other/.git ship"))
        self.toplevel.side_effect = lambda location, cwd: "/other"
        self.assertFalse(self.blocked("git -C /other ship"))
        self.assertEqual(self.branch.call_args.args[1], "/other")
        self.assertTrue(self.blocked("git switch main && git ship"))
        self.assertTrue(
            self.blocked('echo "$(git switch main)" && git push origin HEAD')
        )
        self.assertTrue(
            self.blocked("git switch main && git rebase -x 'git push origin HEAD' x")
        )

    def test_shell_alias_loop_blocks_instead_of_crashing(self):
        self.config.side_effect = lambda location, cwd, key: (
            "!git loop" if key == "alias.loop" else None
        )
        with mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(guard.main(["agent_guard.py", "check", "git", "loop"]), 2)

    def test_reading_symbolic_ref_keeps_branch_known(self):
        self.assertFalse(
            self.blocked("git symbolic-ref --short HEAD && git push origin HEAD")
        )

    def test_push_default_modes(self):
        values = {"push.default": "matching"}
        self.config.side_effect = lambda location, cwd, key: values.get(key)
        self.assertTrue(self.blocked("git push"))
        values.update(
            {"push.default": "upstream", "branch.feature/x.merge": "refs/heads/main"}
        )
        self.assertTrue(self.blocked("git push"))
        values["branch.feature/x.merge"] = "refs/heads/feature/x"
        self.assertFalse(self.blocked("git push"))

    def test_unknown_branch_or_uncertain_cd_fails_closed(self):
        self.branch.return_value = None
        self.assertTrue(self.blocked("git push origin HEAD"))
        self.branch.side_effect = lambda location, cwd: (
            "main" if cwd is None else "feature/x"
        )
        self.assertTrue(self.blocked("true || cd sub; git push origin HEAD"))
        self.assertTrue(self.blocked("(cd sub; true); git push"))

    def test_bare_push_uses_configured_push_refspec(self):
        self.configured.return_value = ["HEAD:refs/heads/main"]
        self.assertTrue(self.blocked("git push origin"))
        self.configured.return_value = ["refs/heads/feature/x"]
        self.assertFalse(self.blocked("git push origin"))

    def test_push_remote_selection_reaches_configured_refspecs(self):
        self.configured.return_value = ["HEAD:refs/heads/main"]
        for command, remote in (
            ("git push", None),
            ("git push --repo=upstream", "upstream"),
            ("git push --repo upstream", "upstream"),
            ("git push fork", "fork"),
        ):
            with self.subTest(command=command):
                self.assertTrue(self.blocked(command))
                self.assertEqual(self.configured.call_args.args[2], remote)

    def test_reading_hooks_path_is_allowed(self):
        self.assertFalse(self.blocked("git config --get core.hooksPath"))
        for path in guard.REPO_HOOKS_PATHS:
            self.assertFalse(self.blocked(f"git config core.hooksPath {path}"))
            self.assertFalse(self.blocked(f"git config --local core.hooksPath {path}"))

    def test_branch_lookup_follows_location_options_and_cd(self):
        guard.check_command("cd sub && git -Cnested --git-dir=g push")
        location, cwd = self.branch.call_args.args
        self.assertEqual(location, ["-Cnested", "--git-dir=g"])
        self.assertTrue(cwd.endswith("sub"))

    def test_bare_push_uses_current_branch(self):
        self.branch.return_value = "main"
        self.assertTrue(self.blocked("git push"))
        self.assertTrue(self.blocked("git push origin 2>&1"))
        self.assertTrue(self.blocked("git push origin @"))
        self.branch.return_value = "feature/x"
        self.assertFalse(self.blocked("git push"))

    def test_stage_all_follows_repository_policy(self):
        for command in (
            "git add -A",
            "git add --all",
            "git add .",
            "git add -vA",
            "git add -- .",
        ):
            with self.subTest(command=command):
                self.assertEqual(self.blocked(command), guard.FORBID_STAGE_ALL)
        self.assertFalse(self.blocked("git add scripts/agent_guard.py"))

    def test_unparseable_command_is_left_to_normal_flow(self):
        self.assertIsNone(guard.check_command("git push origin 'main"))


class HookModeTest(unittest.TestCase):
    def run_script(self, *args, stdin="", env=None):
        return subprocess.run(  # nosec B603 - fixed argv, no shell
            [sys.executable, "-I", str(SCRIPT), *args],
            input=stdin,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
            env=env,
            cwd=tempfile.gettempdir(),
        )

    def test_hook_blocks_with_exit_two(self):
        payload = json.dumps(
            {"tool_name": "Bash", "tool_input": {"command": "git push origin main"}}
        )
        result = self.run_script("hook", stdin=payload)
        self.assertEqual(result.returncode, 2)
        self.assertIn("Blocked by agent_guard", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_hook_ignores_malformed_and_oversized_input(self):
        self.assertEqual(self.run_script("hook", stdin="not json").returncode, 0)
        big = json.dumps(
            {"tool_input": {"command": "git push origin main" + " " * 70000}}
        )
        self.assertEqual(self.run_script("hook", stdin=big).returncode, 0)

    def test_hook_ignores_undecodable_input(self):
        result = subprocess.run(  # nosec B603 - fixed argv, no shell
            [sys.executable, "-I", str(SCRIPT), "hook"],
            input=b"\xff\xfe\x00 not utf-8",
            capture_output=True,
            timeout=10,
            check=False,
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )
        self.assertEqual((result.returncode, result.stderr), (0, b""))

    def test_check_mode(self):
        self.assertEqual(
            self.run_script("check", "git", "commit", "--no-verify").returncode, 2
        )
        self.assertEqual(self.run_script("check", "git", "status").returncode, 0)

    def test_session_start_is_silent_locally(self):
        env = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_REMOTE"}
        result = self.run_script("session-start", env=env)
        self.assertEqual((result.returncode, result.stdout), (0, ""))

    def test_session_start_reports_in_cloud(self):
        env = dict(os.environ, CLAUDE_CODE_REMOTE="true")
        result = self.run_script("session-start", env=env)
        self.assertEqual(result.returncode, 0)
        self.assertIn("Cloud session", result.stdout)

    def test_unknown_mode_is_usage_error(self):
        self.assertEqual(self.run_script().returncode, 64)


class StdinBoundTest(unittest.TestCase):
    def test_deeply_nested_json_is_left_to_normal_flow(self):
        self.assertIsNone(guard.hook_command(io.StringIO("[" * 60000)))

    def test_bound_counts_bytes(self):
        payload = json.dumps(
            {"tool_input": {"command": "é" * 40000}}, ensure_ascii=False
        )
        stream = io.TextIOWrapper(io.BytesIO(payload.encode()), encoding="utf-8")
        self.assertIsNone(guard.hook_command(stream))

    def test_reads_at_most_limit_plus_one(self):
        stream = io.BytesIO(b"x" * (guard.MAX_STDIN + 10))
        with mock.patch.object(stream, "read", wraps=stream.read) as read:
            self.assertIsNone(guard.hook_command(stream))
        read.assert_called_once_with(guard.MAX_STDIN + 1)


class GitConfigReadTest(unittest.TestCase):
    """Reads real git config, without the mocks above."""

    def test_configured_push_refspecs_reads_git_config(self):
        isolated = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        with (
            tempfile.TemporaryDirectory() as root,
            mock.patch.dict(os.environ, isolated),
        ):
            subprocess.run(["git", "init", "-q", root], check=True)  # nosec B603 B607
            subprocess.run(  # nosec B603 B607
                ["git", "-C", root, "config", "remote.up.push", "HEAD:refs/heads/main"],
                check=True,
            )
            self.assertEqual(
                guard.configured_push_refspecs([], root, "up"), ["HEAD:refs/heads/main"]
            )
            self.assertEqual(
                guard.configured_push_refspecs([], root, None), ["HEAD:refs/heads/main"]
            )
            self.assertEqual(guard.configured_push_refspecs([], root, "origin"), [])


if __name__ == "__main__":
    unittest.main()
