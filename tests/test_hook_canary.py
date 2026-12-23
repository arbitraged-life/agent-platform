"""Exercise the checked-in command declarations with synthetic provider input."""
import io
import json
import os
import runpy
import shutil
import tempfile
import tomllib
import unittest
from pathlib import Path

from scripts.ci_checks.process import RunOptions, run, tool

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path("scripts/hook_canary.py")


class HookCanaryTests(unittest.TestCase):
    def test_provider_commands(self):
        codex = tomllib.loads((ROOT / ".codex/config.toml").read_text())["hooks"]
        claude = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]
        with tempfile.TemporaryDirectory() as temp:
            fixture_home = Path(temp) / "home"
            fixture_home.mkdir()
            root = Path(temp) / "checkout with $ and spaces"
            nested = root / "nested"
            nested.mkdir(parents=True)
            (root / SCRIPT.parent).mkdir()
            shutil.copyfile(ROOT / SCRIPT, root / SCRIPT)
            env = {
                "HOME": str(fixture_home),
                "PATH": os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p)),
                "CLAUDE_PROJECT_DIR": str(root),
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            }
            options = RunOptions(cwd=nested, env=env, timeout=3, limit=1024)
            init = run([tool("git", env["PATH"]), "init", "--quiet", str(root)], options)
            self.assertEqual(init.returncode, 0, init.stderr)
            for provider, hooks in [("codex", codex), ("claude", claude)]:
                for event in ("SessionStart", "Stop"):
                    with self.subTest(provider=provider, event=event):
                        (group, handler), = [
                            (group, handler) for group in hooks[event] for handler in group["hooks"]
                            if any("hook_canary.py" in arg for arg in [handler.get("command", ""), *handler.get("args", [])])
                        ]
                        self.assertEqual(group.get("matcher"), "^startup$" if event == "SessionStart" else None)
                        self.assertEqual(handler["type"], "command")
                        self.assertEqual(handler["timeout"], options.timeout)
                        if provider == "codex":
                            argv = ["/bin/sh", "-c", handler["command"]]
                        else:
                            self.assertEqual(handler["command"], "python3")
                            python = shutil.which(handler["command"], path=env["PATH"])
                            self.assertIsNotNone(python)
                            argv = [python, *(arg.replace("${CLAUDE_PROJECT_DIR}", str(root))
                                              for arg in handler["args"])]
                        payload = {"hook_event_name": event, "cwd": "absent/path",
                                   "transcript_path": "unused", "last_assistant_message": "private fixture"}
                        if event == "SessionStart":
                            payload["source"] = "startup"
                        result = run(argv, options, input_data=json.dumps(payload).encode())
                        self.assertEqual(result.returncode, 0, result.stderr)
                        self.assertEqual(result.stderr, b"")
                        self.assertEqual(json.loads(result.stdout),
                                         {"systemMessage": f"agent-platform canary / {provider} / {event}"})
            self.assertEqual(list(nested.iterdir()), [])
            self.assertEqual(set(root.iterdir()), {nested, root / ".git", root / SCRIPT.parent})
            self.assertEqual(list((root / SCRIPT.parent).iterdir()), [root / SCRIPT])

    def test_unusable_input_returns_empty_response(self):
        module = runpy.run_path(str(ROOT / SCRIPT))
        response = module["response"]
        for body in (b"", b"{", b"[]", b"null", b'"Stop"', b"\xff", b"[" * 2000 + b"]" * 2000,
                     b'{"hook_event_name":"Stop"}', b'{"hook_event_name":"SessionStart","source":"resume"}'):
            with self.subTest(body=body[:80]):
                self.assertEqual(response(["codex", "SessionStart"], io.BytesIO(body)), {})
        valid = b'{"hook_event_name":"Stop"}'
        for args in ([], ["other", "Stop"], ["claude", "other"]):
            self.assertEqual(response(args, io.BytesIO(valid)), {})
        limit = module["MAX_INPUT"]
        self.assertEqual(limit, 64 * 1024, "documented maximum input size")
        self.assertEqual(response(["claude", "Stop"], io.BytesIO(valid.ljust(limit))),
                         {"systemMessage": "agent-platform canary / claude / Stop"})
        oversized = io.BytesIO(valid.ljust(limit * 2))
        self.assertEqual(response(["claude", "Stop"], oversized), {})
        self.assertEqual(oversized.tell(), limit + 1)
