---
name: repository-migration
description: Use when restructuring, consolidating, migrating, or cleaning up repositories, including removing obsolete files, duplicate implementations, or a retired source repository. Audits first, then migrates, verifies, and removes only listed paths.
---

# Repository Migration

Use the phases below only within the existing task authorization. An audit-only
request authorizes the audit, not migration or removal. A request that already
covers migration and cleanup needs no repeated approval for those phases;
this skill cannot expand its scope. Ask only about missing authorization or a
consequential choice outside that scope, and continue independent authorized
audit work while a decision is pending.

## 1. Audit

Inventory tracked, untracked, and ignored state, branches, worktrees, runtime
consumers, schedules, generated files, and external interfaces. Record the
source revision and a fingerprint for each path you may touch, without exposing
secrets. For each significant component, record its responsibility, owner,
consumers, dependencies, duplicates, intended canonical form, and history value.

Compare duplicate implementations by behavior and tests, and choose the
canonical one before moving either. Trace imports, configuration renderers,
installed links, deployment definitions, and remote workflow callers: a text
search alone cannot prove a component is unused. Unknown ownership stays
unresolved.

Each removal candidate needs an exact path, reason, fingerprint, consumer
evidence, and rollback strategy.

## 2. Migrate

Work in an isolated branch or worktree when the checkout is dirty; preserve
unrelated modifications, ignored configuration, and live state. Before changing
a path, compare its fingerprint with the audit and reconcile any drift instead
of overwriting. Stage only intended paths.

Move one component at a time. Update real consumers and configuration
generators, retain required licensing, and install through an explicit
versioned interface; a permanent sibling-checkout reference is not a contract.
Keep the old implementation until consumer handoff and rollback are verified.
A temporary wrapper needs an owner, a replacement, and a measurable removal
condition. Logs, empty directories, and ignored files are not disposable by
name alone.

## 3. Verify

Review the diff without performing further moves. Map every added, renamed,
and deleted path to the audit; flag unexplained additions, unlisted deletions,
and changed fingerprints. Check installed consumers and generated
configuration, not only source references, and exercise the affected behavior.
Run the repository's documented validation and its secret and privacy checks.
A skipped or unavailable check is unknown, never a pass; a baseline failure is
distinct from a regression but still needs a disposition.

## 4. Remove

Delete only the enumerated, verified set. Reject unlisted candidates and
candidates with unresolved references. Remove an empty parent directory only
when that exact parent was also approved. Never erase history, encrypted data,
or independently owned knowledge because the engineering checkout no longer
uses it. Archive a source repository only after confirming no active automation
still writes to it.

After removal, repeat phase 3 against the final diff, including every deletion,
and rerun affected consumer checks and repository validation. A pre-removal
pass does not verify the final state; report any unavailable or failed check
before claiming completion.

Record intentionally retained legacy paths and why. Report verified removals,
pending cleanup, and blockers with [status-report](../status-report/SKILL.md).
