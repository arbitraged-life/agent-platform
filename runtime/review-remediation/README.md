# Review remediation

`scripts/review/remediate.mjs` is the entrypoint. The caller supplies a trusted repository policy and a fully qualified container image pinned by SHA-256 digest; this package contains no account or machine configuration.

The controller accepts allowlisted GitHub review events, reserves a signed attempt on the PR, exports its exact head without Git credentials, invokes the existing coding agent in a container, and checks the resulting patch with a separate offline verifier. Publication uses `createCommitOnBranch` with `expectedHeadOid`, never a force push. The agent has no GitHub token and cannot publish or resolve threads.

## Contract

- `inspect`: read-only eligibility and deduplication report.
- `remediate`: at most two reserved attempts per PR across all heads. Timeout, failure, and interrupted reservations consume the budget; no automatic reset.
- `finalize`: no model invocation. Resolve only signed, failing-before/passing-after proof for an unchanged discussion, the exact current head, and successful required checks from the configured GitHub App.
- `route`: turn supported GitHub event payloads into a per-PR Actions matrix. PR issue comments, summaries, billing notices, and unrelated bots are not remediation events.

One verifier result can authorize at most one selected thread. Ambiguous mappings and partial fixes remain unverified and cannot publish. A pending CI receipt blocks another mutation until finalized; interrupted reservations and uncertain publication require explicit reconciliation.

Verifier exit values inside the JSON report are `0` (passes), `1` (reproduced failure), and `2` (unavailable). The `syntax` check must pass after editing. A finding without a matching trusted regression oracle remains open; existing green tests alone are not proof that a review finding was fixed.

Verifier expressions come only from the trusted runtime policy, never PR feedback. Review them for bounded matching against untrusted paths and comments; the 96 KiB feedback ceiling is not a regular-expression execution timeout.

`authorIds`, when supplied, is an array of positive integer IDs; malformed values fail closed. `protectedBranches` adds consumer-specific protected head names to `main`, `master`, and the PR base.

Runtime policy supplies reviewer IDs and logins, PR author IDs, allowed patch paths, model and inference credential name, independent check mappings, `finalizationWorkflowNames` (workflow display names), CI check names, App ID and numeric `checkWorkflowId`, and optional offline generator commands. Workflow names and check-run names are separate contracts. Both patch-prefix lists are required, with at most 100 nonblank relative entries
of at most 4,096 characters each; the allowed list cannot be empty.
Directory prefixes end in `/`; other allowed paths match exactly. Protect the controller, policy, verification files, workflows, and credential paths from agent edits.

The caller must serialize all mutations using one concurrency key per repository/PR. The CLI is not a distributed locking service. On GitHub, use one workflow's per-PR concurrency group for review events, manual runs, and CI completion callbacks. Run the controller from trusted revisions, never the PR checkout. GitHub authentication and ledger signing use separate credentials. Supply `REMEDIATION_SIGNING_KEYS` as a secret-manager-provided JSON array of one to four keys of at least 32 characters. The first key signs new receipts; all configured keys verify history. Retain prior signing keys during rotation. Changing the GitHub token for the same controller identity preserves both budgets and proofs. An unverifiable controller-authored receipt blocks automatic attempts until its signing history is reconciled. Changing the controller account also requires explicit ledger reconciliation.

Archive symlinks, including outward-pointing links, are preserved as metadata rather than followed. Extraction prepares every parent directory before creating any links, so filesystem case/normalization aliases cannot turn directory creation into traversal through an earlier link. Host snapshots use `lstat`/`readlink`, never target contents. Agent and verifier execution occurs in containers, where links cannot access unmounted host paths. Symlink changes are rejected rather than published. The controller and Docker daemon must share the filesystem used for workspace bind mounts; a remote daemon cannot mount the controller's local temporary directory.

The extracted controller copy is a bounded, read-only comparison baseline and is never exposed to candidate processes as writable storage. Candidate mutation occurs in a per-run Docker local volume backed by `tmpfs`, with kernel-enforced ceilings of 512 MiB and 100,000 inodes. Every writable workspace command runs under a guard that kills its process group as either ceiling approaches; the kernel ceiling remains effective if the process interferes with that guard. Host bind mounts are accepted only read-only, so a writable run cannot bypass the volume. Each workspace command container also keeps its existing private `/tmp` tmpfs (512 MiB, discarded with the container and charged to its 2 GiB memory limit; the holder and inference proxy use smaller limits); `/tmp` is scratch space and never part of the proposed patch. The image must provide Node.js, which already runs the inference proxy and now also runs the guard and workspace holder. The daemon must support local-driver `tmpfs` volumes or preparation fails closed. Post-run snapshot limits of 200 MiB and 50,000 entries remain patch-validation limits rather than resource enforcement.

`review-remediation:hold` on a PR pauses both remediation and resolution. Changed heads, human replies, missing/pending/failed checks, unavailable host evidence, and uncertain agent output fail closed. No automatic merge or deployment is implemented.

Archive downloads stop and cancel when streamed bytes exceed 100 MiB. Docker cleanup must confirm resource removal before an operation can report ordinary success. A failed receipt update after commit publication is a recovery condition: the published commit remains, the workspace is cleaned, and no review thread is resolved without a durable verified receipt.

## Validation

```sh
node --test tests/unit/review-remediation*.test.mjs
```

The tests exercise event identity, fork/author restrictions, durable budgets, signed receipts, pagination, compare-and-swap publication, process timeouts, archive traversal, special-file rejection, credential isolation, and CI-gated resolution. A repository adapter must also test its independent oracles against both failing and fixed fixtures.

`model` is the trusted agent adapter selector (for example `review-proxy/vendor/model`); `upstreamModel` is the exact model identifier accepted by the proxy. The credential provider is independent of the adapter prefix. Private adapters must be tested against the proxy before activation. Authenticated requests reserve their attempt budget before body buffering, including malformed requests. Docker bind paths containing commas, quotes, or newlines are rejected explicitly.

Host subprocess supervision requires POSIX process groups. Timeout and output-limit termination kill owned descendants, and Windows hosts are rejected. The CLI returns failure for unverified work and reconciliation-required states.

Resolution evidence comes from the configured Actions workflow ID at the current PR head, with a pull-request event and explicit PR association. The newest PR run must be completed successfully; queued reruns and same-name push/manual checks cannot authorize resolution. The controller credential needs Actions read permission. Missing or ambiguous provenance fails closed. Merge-SHA evidence is not inferred from a matching name.

The inference proxy supports OpenAI-compatible chat-completions providers (`openai` and `openrouter`). Native Anthropic API policies are rejected; Anthropic models may be selected through an OpenRouter endpoint. Signed receipts retain at most 128 status codes with bounded identifiers, excluding verifier diagnostics. The controller budgets the complete proof receipt before publishing a patch.

Finalization marks old-head pending receipts as superseded and records externally resolved threads without posting replies or claiming controller resolution. These attempts remain in the signed budget ledger. After resolving, or when recovering its own earlier resolution, the controller rereads the PR, thread and checks; a resolution that is no longer authorized, or whose mutation or reread failed, is reverted and the run fails, and a failed reversal records `reconciliation-required`. Run finalization after CI completion or an independent head/thread change to release completed pending work.
