---
name: skill-audit
description: Evaluate agentic skills for overlap, quality, coverage, and compliance with architectural and purity standards.
---

# Audit a skill collection

Use the declared skill catalog/index as the source of ownership and the target
agent’s discovery output as evidence of what it can see. Neither proves the
skill was invoked.

## Inventory before comparing

- Record the source revision, install owner, scope, exposed name, resolved path
  and content digest. Compare whole skill directories, not just `SKILL.md`.
- Separate frontend aliases, generated bundles and approved overrides from
  independently maintained copies. Two skills with the same name can do
  different jobs. A receipt without a readable entrypoint is not an install.
- Compare triggers, required tools, outputs and permission boundaries. Use the
  repository's own checks for catalog membership, licenses, pins and overlays.
  A third-party quality score cannot verify these local contracts.

## Use an upstream evaluator for the question it answers

| Question | Evidence |
| --- | --- |
| Is the entry well formed? What might a harness reject? | With an approved [NVIDIA SkillEvaluator](https://github.com/NVIDIA/SkillEvaluator/tree/38ff45ea3e78c87f7f55db996a69ad239ee9cc88/skills/skillevaluator) CLI, start with `skillevaluator quality-check <skill-dir>` and `skillevaluator harness-check <skill-dir>`. Read the findings, not just the exit code. Profiles predict loading; they do not run the agent. |
| Would a revised description trigger more precisely? | Use [Anthropic Skill Creator](https://github.com/anthropics/skills/tree/6e83444ffacecd38b93d1be8381967de84a427f6/skills/skill-creator) for example prompts, assertions and iteration. Its automated trigger loop uses Claude Code; test other agents in their own harness. |
| Does a skill change task results? | Reuse existing evaluations, including an existing Promptfoo suite, or SkillEvaluator’s paired runs. Hold task, model, harness, permissions and scoring fixed. Compare no skill with each candidate; add a combined arm only for a suspected interaction. |

Start with deterministic checks. Defer semantic embeddings, model judges,
scanner downloads and live runs until the missing evidence justifies their
cost and data access. Never send private skill text to a registry or an
unapproved evaluator. If a tool is unavailable, record the untested check;
do not install it or start an evaluation service as part of discovery.

## Make a decision

For each incumbent, record **replace, extend, retain, merge, scope, retire or
evaluate**, the upstream source and license, the decisive evidence, and any
behavior that would be lost. For a replacement, verify an owner-managed install
in isolation, explicit invocation in the intended agent and a representative
task result. Keep the incumbent recoverable until the owner accepts retirement.
