# Pull-request quality controls

The public platform provides reusable **mechanical** controls for repositories
that use coding agents. Repository-specific people, team names, ticket formats,
and proprietary examples belong in the consuming repository or work-local
knowledge layer.

## Controls

| Concern | Reusable asset | Boundary |
| --- | --- | --- |
| CI failure signal | `actions/ci-failure-notify/` | One failure event → one concise HTTPS webhook; no polling or remediation |
| Reviewer ownership | `examples/pr-quality/CODEOWNERS` + `scripts/pr/validate_codeowners.py` | Real handles must come from the target repo/team |
| PR structure | `examples/pr-quality/PULL_REQUEST_TEMPLATE.md` + `scripts/pr/validate_pr_contract.py` | Validator checks structure/evidence presence, not whether semantic Why/What claims are true |
| Code-generation budgets | `scripts/quality/codegen_budget.py` + example config | Hard size budgets fail; comment/test ratios are advisory by default |
| Team style | Work-repository instructions (`AGENTS.md`, review guide) | Derive rules from accepted target-repo PRs/review feedback; never invent or publish proprietary examples here |
| Tool-free review verdict | `scripts/review/stream_verdict.py` + `scripts/review/adversarial-review-gate.sh` | PASS requires empty findings; FAIL requires nonblank findings; a valid shape does not establish factual review quality |
| Autonomous PR lifecycle | `scripts/pr/lifecycle.py`, `scripts/pr/lifecycle.workflow`, `scripts/pr/lifecycle_trigger.py` | Exact-head independent reviews and protected merge; deployment identities, native provider selection and private state stay consumer-owned |

Required PR headings and minimum content must be visible outside HTML comments.
An unterminated comment hides the remaining body. Matched inline-code spans and
escaped comment delimiters remain literal; code spans do not cross paragraph or
block boundaries. Fenced examples do not create sections, and only a matching
fence character of sufficient length closes them. Fence markers permit zero to
three leading spaces relative to their list container. A nested fence ends when
its list container ends; literal comments inside it do not hide later sections.
Thematic breaks take precedence over list prefixes. An ordered list may interrupt
a paragraph only when it starts at 1; other start numbers remain valid after
block boundaries and for subsequent list items.
Closed raw HTML blocks (`pre`, `script`, `style`, and `textarea`) also end the
paragraph context. Their contents do not open Markdown lists or fences; inline
or escaped tags are not block boundaries.
At document level, four-space and tab-indented pseudo-closers remain code content
and cannot expose hidden section headings.
The purity checker rejects standard, diff3, and longer Git conflict blocks
without an ignore-tag bypass. A standalone equals run in Markdown may be a
Setext heading underline; opening, base, and closing conflict markers still fail.

The tool-free review gate waits for the completed assistant `message_end`, not
an intermediate `text_end` block. It validates the complete text, rejects
duplicate JSON fields and trailing non-JSON content, and fails closed on an
invalid completed response even if a later message contains a valid PASS.
Error-bearing completions are rejected even when their error field is null.
JSON decoder failures follow the same rejection and child-cleanup path.

The lifecycle's controller receipt is evidence structure, not authentication or
an assurance that model findings are correct. Its native workflow supplies
separate repair, correctness-review, and security-review contexts; GitHub
supplies authoritative checks, discussions, reviews, and branch enforcement.
See [merge automation](merge-automation.md) for bounded dispatch, hold labels,
deployment ownership, and exceptional blockers.

## Intended work-repository rollout

1. Resolve real CODEOWNERS handles and path boundaries from the work repository.
2. Copy/adapt the deterministic PR template and contract.
3. Pick conservative code-generation budgets from recent accepted PRs, then
   tighten only after measuring false positives.
4. Wire the CI failure action to an already-approved repository/team webhook.
5. Review 20–40 accepted team PRs and reviewer feedback and record the
   resulting style rules in the work repository's own instructions, not here.
6. Validate on a holdout set before making any rule merge-blocking.

Do not use public `agent-platform` as a store for employer-specific reviewer
identities, PR excerpts, code samples, or internal URLs.
