---
name: status-report
description: Use when handing completed engineering work back to the user, opening or merging a pull request, checking whether a session is safe to close, or switching tasks after substantive repository changes.
---

# Engineering Status Report

Report what actually changed, what was verified, what remains uncertain, and the exact repository state. This skill is a reporting layer; it does not authorize additional cleanup, commits, pushes, merges, or follow-up work.

## Evidence to collect

- branch and HEAD
- concise working-tree status
- files/components materially changed
- verification commands actually run and their observed results
- known failures, skipped checks, blockers, or external dependencies
- publication/deployment state when relevant

## Output

1. **Completed work** — one concise outcome statement plus material changes.
2. **Verification** — commands/checks and results; distinguish focused tests from full-suite coverage.
3. **Repository state** — branch, commit, dirty/clean state, push/PR status if observed.
4. **Risks and limits** — unresolved failures, unverified behavior, environment gaps, or permission blocks.
5. **Remaining work** — only real outstanding items; do not invent optimization tasks to fill this section.

Use exact evidence and paths where helpful. Do not claim checks, reviews, deployment, runtime health, or clean state that were not observed. If another installed planning/review skill owns the next phase, reference that canonical capability generically instead of hard-coding a local duplicate.

## Safe-to-close check

When asked whether work is wrapped up, check only repositories actually worked
on in this session or named by the user, and list that set; never claim
coverage of a repository you did not inspect. For each one, check uncommitted
and untracked files, plus relevant ignored work within the task's scope
(without exposing secrets), whether expected commits are pushed, and open PR or CI
state when it is part of the task. If a task system is connected and relevant,
check open items tied to this work; if it is unavailable, report the gap rather
than treating it as empty. Never clean, reset, stash, commit, or push to make
the result look green. Say **safe to close** only when nothing is unpreserved
and no obligation needs immediate continuation; otherwise list the blockers.

## Merge gate

The owning workflow retains merge authorization and execution; this section
only reports readiness and grants no permission to merge. Report readiness only
when every repository-required condition holds for the exact head being assessed:
head identity, required checks, blocking reviews and conversations, mergeability, and the expected base branch. A successful check
or approval from an older head does not cover a new head. A missing or
unreadable required gate is unknown, not success. Use an expected-head guard
when the platform offers one.
