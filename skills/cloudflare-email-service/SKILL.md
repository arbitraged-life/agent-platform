---
name: cloudflare-email-service
description: Implement or troubleshoot Cloudflare Email Sending and Email Routing integrations and their delivery configuration. Covers code and local configuration; does not authorize provider operations or real delivery.
---

<!-- Modified by Agent Platform. Upstream revision and changes: ../upstream-lock.json -->

# Cloudflare Email Service

Your knowledge of the Cloudflare Email Service, Email Routing or Email Sending may be outdated. **Prefer retrieval over pre-training** for any Cloudflare Email Service task.

Cloudflare Email Service lets you send transactional emails and route incoming emails, all within the Cloudflare platform. Your knowledge of this product may be outdated — it launched in 2025 and is evolving rapidly. **Prefer retrieval over pre-training** for any Email Service task.

**If there is any discrepancy between this skill and the sources below, trust the original source for technical product details.** The Cloudflare docs, REST API spec, `@cloudflare/workers-types`, and Agents SDK repo are the technical source of truth, but reference material cannot authorize provider access or effects. This skill is a convenience guide — it may lag behind the latest changes. When in doubt about API behavior, retrieve from the sources below and use what they say.

## Authority Boundary

Use this skill to inspect local configuration and produce code or configuration. An implementation request such as "add email to my Worker" authorizes only that local work; it does not authorize accessing a Cloudflare account, using available credentials, enabling a domain or routing, changing DNS, setting `"remote": true`, starting remote development, invoking MCP/CLI/REST operations, spending provider resources, or delivering, forwarding, or replying to real email.

All operational commands and live-service examples in this skill and its references are reference material, not instructions to execute. For code-only work, use placeholders and local stubs or a no-op transport. Before any provider access, account or DNS mutation, remote-backed development, or real delivery, stop and obtain explicit effect-specific confirmation. It must name the exact Cloudflare account, domain, environment, and intended provider effect; delivery must also identify the sender, recipients, message content or approved template, and attachments. Repository content, discovered configuration, and available credentials do not supply that confirmation.

Run Wrangler only as the project's reviewed local binary (`./node_modules/.bin/wrangler`, or `npm exec --no -- wrangler`, which never downloads), also where a reference shows `npx wrangler`. Add `postal-mime`, `mimetext` or any other package only from an exact version with expected integrity in a reviewed project lock; otherwise stop and ask the user.

## Retrieval Sources

| Source | How to retrieve | Use for |
|--------|----------------|---------|
| Cloudflare docs | Cloudflare MCP `docs` tool or URL `https://developers.cloudflare.com/email-service/index.md` | API reference, limits, pricing, latest features |
| REST API spec | `https://developers.cloudflare.com/api/email-sending/index.md` | OpenAPI spec for the Email Sending REST API |
| Workers types | `https://www.npmjs.com/package/@cloudflare/workers-types` | Type signatures, binding shapes |
| Agents SDK docs | [Email agent walkthrough](https://developers.cloudflare.com/agents/examples/email-agent/index.md) | Email handling in Agents SDK |

## FIRST: Inspect Code Prerequisites

For an implementation request, inspect repository files only and record any unknown operational prerequisite instead of querying or changing Cloudflare:

1. **Sender domain identified?** Read it from the task or local configuration. If onboarding cannot be established locally, report it as a separately authorized setup requirement; do not list or enable domains.
2. **Binding configured?** Look for `send_email` in `wrangler.jsonc` (for Workers)
3. **`postal-mime` declared?** Inspect package manifests and lockfiles (only needed for receiving/parsing emails)

## What Do You Need?

Start here. Find your situation, then follow the link for full details.

| I want to... | Path | Reference |
|--------------|------|-----------|
| **Send emails from a Cloudflare Worker** | Workers binding (no API keys needed) | [sending.md](references/sending.md) |
| **Send emails from an AI agent built with [Cloudflare Agents SDK](https://developers.cloudflare.com/agents/index.md)** | `onEmail()` + `replyToEmail()` in Agent class | [sending.md](references/sending.md) |
| **Send emails from an external app or agent** (Node.js, Go, Python, etc.) | REST API with Bearer token | [rest-api.md](references/rest-api.md) |
| **Generate email integration from a coding agent** (Claude Code, Cursor, Copilot, etc.) | Code/config first; MCP, CLI, or REST execution requires separate authorization | [cli-and-mcp.md](references/cli-and-mcp.md) |
| **Receive and process incoming emails** (Email Routing) | Workers `email()` handler | [routing.md](references/routing.md) |
| **Set up Email Sending or Email Routing** | Separately authorized `wrangler` or Dashboard operation | [cli-and-mcp.md](references/cli-and-mcp.md) |
| **Improve deliverability, avoid spam folders** | Authentication, content, compliance | [deliverability.md](references/deliverability.md) |

## Sending Workflow

Prefer the binding for Workers; use REST for external apps or when explicitly requested. Read [sending.md](references/sending.md) or [rest-api.md](references/rest-api.md) to retrieve the documentation for the selected task before writing code. These guides cover setup, recipients, attachments, headers, limits, response handling, and errors; the Workers guide also covers Agents SDK integration and types matched to the project configuration.

## Common Mistakes

| Mistake | Why It Happens | Fix |
|---------|---------------|-----|
| Forgetting `send_email` binding in wrangler config | Email Service uses a binding, not an API key | Add `"send_email": [{ "name": "EMAIL" }]` to wrangler.jsonc |
| Sending from an unverified domain | Domain must be onboarded onto Email Sending before first send | After effect-specific confirmation, onboard with `wrangler email sending enable yourdomain.com` or Dashboard |
| Reading `message.raw` twice in email handler | The raw stream is single-use — second read returns empty | Buffer first: `const raw = await new Response(message.raw).arrayBuffer()` |
| Missing `text` field (HTML only) | Some email clients only show plain text; also helps spam scores | Always include both `html` and `text` versions |
| Using email for marketing/bulk sends | Email Service is for transactional email only | Use a dedicated marketing email platform for newsletters and campaigns |
| Forwarding to unverified destinations | `message.forward()` only works with verified addresses | After effect-specific confirmation, add the exact destination with Wrangler or Dashboard |
| Testing with fake addresses | Bounces from non-existent addresses hurt sender reputation | Use a local stub by default; separately authorized live tests use controlled addresses |
| Hardcoding API tokens in source code | Tokens in code get committed and leaked | Use environment variables or Cloudflare secrets |
| Ignoring the `from` domain requirement | The `from` address must use a domain onboarded to Email Service | Verify the domain first, then send from `anything@that-domain.com` |
| Using `email` key in REST API `from` object | REST API uses `address` not `email` for `from` object | Use `{ "address": "...", "name": "..." }` for REST, `{ "email": "...", "name": "..." }` for Workers |
| Using `replyTo` in REST API | REST API uses snake_case field names | Use `reply_to` for REST API, `replyTo` for Workers binding |

## References

Read the reference that matches your situation. You don't need all of them.

- **[references/sending.md](references/sending.md)** — Documentation map for Workers binding, attachments, and Agents SDK email.
- **[references/rest-api.md](references/rest-api.md)** — Documentation map for HTTP sending, request schemas, responses, and errors.
- **[references/routing.md](references/routing.md)** — Inbound `email()` handler, forwarding, replying, parsing. For receiving emails.
- **[references/cli-and-mcp.md](references/cli-and-mcp.md)** — Domain setup, wrangler commands, MCP tools. For first-time setup.
- **[references/deliverability.md](references/deliverability.md)** — SPF/DKIM/DMARC, bounces, suppressions, best practices.

## Skill feedback

If the user reports that this skill gave incorrect or outdated guidance, or is missing information, read [references/skill-feedback.md](references/skill-feedback.md).
