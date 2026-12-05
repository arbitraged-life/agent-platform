# Repository hook pilot

Codex reads the two inline command hooks in `.codex/config.toml`. Claude
Code reads their counterparts in `.claude/settings.json`. Both call
`scripts/hook_canary.py` with the provider and expected event. The adapters
target a single POSIX Git checkout with Python 3. Codex resolves the Git root
from its session working directory. Claude passes its project root as an
argument, including when the working directory changes.

At fresh startup and at the end of a turn, the handler checks the event in
stdin and returns a fixed `systemMessage` for the task UI or hook event stream.
For example, a Codex Stop returns `agent-platform canary / codex / Stop`.
Input over 64 KiB, unreadable JSON and mismatched events receive `{}`.
Both declarations allow three seconds. The handler writes only its response
to stdout. It ignores transcript paths, session identifiers and message
contents. Completion, instruction loading and security checks are independent
of the receipt.

## Observe a native run

1. Select the reviewed revision for a fresh, disposable, read-only
   **single-repository** task. Confirm a clean checkout and record its SHA,
   provider, execution surface and provider version if visible. Review the
   helper bytes as well as the commands under normal project and hook trust.
   Inspect the effective hook list where available (`/hooks`) for project, user, managed
   or plugin duplicates before attributing a receipt to this checkout.
2. Observe the provider's startup hook event for `SessionStart`. Verify the
   source is the project configuration and read the matching canary message.
   Separately check the provider's instruction-loading view for `AGENTS.md`
   (in Claude Code, the startup notice or `/context all`). This repository
   keeps its behavioral instructions there.
3. Finish one short turn. From the host event view, check the **completed**
   `Stop` event and its matching receipt. Confirm the adapters and helper
   still match the reviewed revision. Record each event independently.
   Keep only the synthetic receipt and revision in task-owned evidence.
   A model repeating the string, or a shell command printing it, cannot
   establish native execution. If the event, its origin or the task's
   revision cannot be observed, record that event as unverified.

| Execution surface | Documented behavior |
| --- | --- |
| Codex with local orchestration and execution | Trusted project hooks can run. Nonmanaged hooks have their own trust review. |
| Codex cloud orchestration | Project command hooks are unsupported. A saved managed coding environment needs a separate observation at the pilot revision. |
| Claude Code, standalone single-repository cloud thread | Reads project settings and hooks subject to provider policy. |
| Claude Code, hosted multi-repository thread outside Projects | Only selected plugin settings load. Project hooks are skipped. |
| Claude Code, Projects cloud thread | Project hooks, permission rules and environment settings are skipped. |

On surfaces without project hooks, the repository supplies `AGENTS.md`,
portable skills, `scripts/setup`, `.githooks` and the CI validation entrypoint
`./scripts/validate`. Claude Code v2.1.277 and later can load `AGENTS.md`
directly when an applicable Claude instruction file does not take precedence.

## Consume the canary

Use the [pinned release and verification procedure](release-contract.md) during
setup. Point the two provider declarations at the already verified
`scripts/hook_canary.py` in that immutable installation. Merge only the event
entries into existing project configuration, and review those commands under
the provider's normal trust settings. Each provider should register each
canary once. Roll back the declarations or return to the previous verified
installation through the consumer's review process.

Run the offline fixture to exercise the configured commands from a nested
directory using synthetic input.

```sh
python3 -m unittest discover -s tests -p test_hook_canary.py
```

[Codex hooks](https://learn.chatgpt.com/docs/hooks) ·
[Claude Code hooks](https://code.claude.com/docs/en/hooks) ·
[Cloud settings](https://code.claude.com/docs/en/settings#settings-in-cloud-sessions) ·
[Claude Code instruction loading](https://code.claude.com/docs/en/memory#agentsmd)
