# Claude host adapter

Apply [the shared router](../SKILL.md) first. This reference maps its decisions
to Claude surfaces; it is not a second routing policy, a connector grant, or a
record that any particular connector, plugin, or skill is installed. Discover
the tools actually available in the current session before choosing a route.

## Surfaces

| Surface | Runs where | Typical route |
| --- | --- | --- |
| Claude chat or project thread | Anthropic cloud | `owner-tool` through connected apps |
| Claude Code on the web (cloud session) | Ephemeral cloud container with a cloned repository | `delegated-agent` for repository edit/test/PR work |
| Claude Code local CLI, IDE, or desktop | The user's machine | `direct-local` |
| Remote Control | The user's machine, driven from another surface | `direct-local` on that pinned device |
| Scheduled task | New cloud session per run | Recurring work with a single registered owner |
| Claude in Chrome | The user's own browser profile | Browser actions that need the user's sign-ins |

A cloud session has only the repositories attached to it, the network hosts
its environment allows, and the connectors the user enabled. It does not see
the user's local files, local credentials, or browser sessions. Work that
needs those belongs on a local surface or Remote Control, chosen explicitly;
switching between cloud and device is a new authorized operation, not a retry.

## Repository work

Read the owning repository's root and narrower instructions (for example
`AGENTS.md` or `CLAUDE.md`) before planning or writing. Repository hooks run
only where the surface executes them; when a cloud surface does not, run the
repository's own validation explicitly and never bypass hooks
(`--no-verify`). Push only to a branch, open a pull request for review, and
treat merge and deployment as separate authorized steps.

## Skills, memory, and schedules

Skills can exist in several places (account skills, project skills, plugins,
repository `skills/` folders). Treat the owning repository as the source and
the others as copies to keep in sync; a saved account skill is not proof the
repository matches. Project memory and account memory are context, not
authoritative records: verify facts against the owning system. Before
creating a scheduled task, check the consuming installation's schedule
registry so each recurring job keeps one owner.
