"""Exercise the checked-in command declarations with synthetic provider input."""
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = Path("scripts/hook_canary.py")


class HookCanaryTests(unittest.TestCase):
    def test_provider_commands(self):
        codex = tomllib.loads((ROOT / ".codex/config.toml").read_text())["hooks"]
        claude = json.loads((ROOT / ".claude/settings.json").read_text())["hooks"]
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "checkout with $ and spaces"
            nested = root / "nested"
            nested.mkdir(parents=True)
            (root / SCRIPT.parent).mkdir()
            shutil.copyfile(ROOT / SCRIPT, root / SCRIPT)
            env = {"PATH": os.environ["PATH"], "CLAUDE_PROJECT_DIR": str(root)}
            subprocess.run(["git", "init", "--quiet", str(root)], env=env, check=True)
            for provider, hooks in [("codex", codex), ("claude", claude)]:
                for event in ("SessionStart", "Stop"):
                    with self.subTest(provider=provider, event=event):
                        (group, handler), = [
                            (group, handler) for group in hooks[event] for handler in group["hooks"]
                            if any("hook_canary.py" in arg for arg in [handler.get("command", ""), *handler.get("args", [])])
                        ]
                        self.assertEqual(group.get("matcher"), "^startup$" if event == "SessionStart" else None)
                        self.assertEqual(handler["type"], "command")
                        self.assertEqual(handler["timeout"], 3)
                        if provider == "codex":
                            argv = ["sh", "-c", handler["command"]]
                        else:
                            argv = [handler["command"], *(arg.replace("${CLAUDE_PROJECT_DIR}", str(root))
                                                         for arg in handler["args"])]
                        payload = {"hook_event_name": event, "cwd": "absent/path",
                                   "transcript_path": "unused", "last_assistant_message": "private fixture"}
                        if event == "SessionStart":
                            payload["source"] = "startup"
                        result = subprocess.run(argv, cwd=nested, env=env, input=json.dumps(payload),
                                                capture_output=True, text=True, timeout=handler["timeout"], check=True)
                        self.assertEqual(result.stderr, "")
                        self.assertEqual(json.loads(result.stdout),
                                         {"systemMessage": f"agent-platform canary / {provider} / {event}"})
            self.assertEqual(list(nested.iterdir()), [])
            self.assertEqual(set(root.iterdir()), {nested, root / ".git", root / SCRIPT.parent})
            self.assertEqual(list((root / SCRIPT.parent).iterdir()), [root / SCRIPT])

    def test_unusable_input_returns_empty_response(self):
        response = runpy.run_path(str(ROOT / SCRIPT))["response"]
        for body in (b"", b"{", b"[]", b"null", b'"Stop"', b"\xff", b"[" * 2000 + b"]" * 2000,
                     b'{"hook_event_name":"Stop"}', b'{"hook_event_name":"SessionStart","source":"resume"}'):
            with self.subTest(body=body[:80]):
                self.assertEqual(response(["codex", "SessionStart"], io.BytesIO(body)), {})
        valid = b'{"hook_event_name":"Stop"}'
        for args in ([], ["other", "Stop"], ["claude", "other"]):
            self.assertEqual(response(args, io.BytesIO(valid)), {})
        limit = 64 * 1024
        self.assertIn("systemMessage", response(["claude", "Stop"], io.BytesIO(valid.ljust(limit))))
        oversized = io.BytesIO(valid.ljust(limit * 2))
        self.assertEqual(response(["claude", "Stop"], oversized), {})
        self.assertEqual(oversized.tell(), limit + 1)
