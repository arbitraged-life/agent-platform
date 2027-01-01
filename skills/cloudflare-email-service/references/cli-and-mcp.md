<!-- Modified by Agent Platform. Upstream revision and changes: ../../upstream-lock.json -->

# CLI, MCP, and Project Setup

Manage Cloudflare Email Service from the command line and coding agents.

**Authority boundary:** This file is operational reference material. An implementation-only request authorizes code and local configuration work, not Cloudflare account access, domain or DNS changes, `"remote": true`, MCP execution, CLI/REST calls, provider spending, or real email. Keep code-only work on placeholders and local stubs. Before any listed operation, obtain explicit effect-specific confirmation naming the exact account, domain, environment, and intended effect; a delivery must also name its sender, recipients, content or approved template, and attachments. Existing configuration or credentials are not confirmation.

For full CLI reference, run `npx wrangler email --help`. For Dashboard setup, see the [getting started docs](https://developers.cloudflare.com/email-service/get-started/index.md).

## Wrangler Email Commands

```
wrangler email routing
├── enable/disable   <domain>          # Toggle email routing
├── dns get          <domain>          # Show required DNS records
├── rules list/create/update/delete    # Manage routing rules
└── addresses list/create/delete       # Destination addresses (account-scoped)

wrangler email sending
├── enable/disable   <domain>          # Toggle email sending
├── dns get          <domain>          # Show sending DNS records (SPF, DKIM)
├── send             --from --to ...   # Send an email (builder flags)
└── send-raw         --from --to ...   # Send a raw MIME email
```

## Domain Setup

### Via Dashboard

1. Navigate to **Compute & AI** > **Email Service** > **Email Sending** (or **Email Routing**)
2. Select **Onboard Domain** > choose domain > **Add records and onboard**

This auto-adds SPF (TXT) and DKIM (CNAME/TXT) records. DNS usually propagates within 5-15 minutes.

### Via CLI

Run these account-mutating commands only after the domain, account, environment, and DNS effect have been explicitly confirmed:

```bash
# OPERATIONAL EXAMPLE — do not run without effect-specific confirmation.
npx wrangler email sending enable yourdomain.com
npx wrangler email sending dns get yourdomain.com   # Verify records
```

## Local Development

For implementation-only work, keep development local and replace the email transport with a stub or no-op. Do not add `"remote": true` or start remote-backed development.

After the exact live-test environment, sender, recipients, and message have been separately confirmed, `"remote": true` sends real emails during `wrangler dev`:

```jsonc
{ "send_email": [{ "name": "EMAIL", "remote": true }] }
```

```bash
# OPERATIONAL EXAMPLE — this can deliver real email.
npx wrangler dev
```

Emails are actually sent. Stay within the confirmed recipients and content, and remove `"remote": true` before deploying.

## Cloudflare MCP Server

If you have the [Cloudflare MCP server](https://github.com/cloudflare/mcp) (`https://mcp.cloudflare.com/mcp`) configured, it can manage Email Service through its `search` and `execute` tools after the corresponding provider access has been separately authorized. Merely having the server configured does not authorize a call.

Use `search` to find email sending endpoints:

```javascript
// search tool — find all email sending API endpoints
async () => {
  const results = [];
  for (const [path, methods] of Object.entries(spec.paths)) {
    if (path.includes('email/sending')) {
      for (const [method, op] of Object.entries(methods)) {
        results.push({ method: method.toUpperCase(), path, summary: op.summary });
      }
    }
  }
  return results;
}
```

After effect-specific confirmation for the exact account and operation, `execute` can call them. Sending additionally requires confirmation of the exact delivery details:

```javascript
// execute tool — check sending quota
// OPERATIONAL EXAMPLE — execute only for the confirmed account and read.
async () => {
  return cloudflare.request({
    method: "GET",
    path: `/accounts/${accountId}/email/sending/limits`
  });
}

// execute tool — send an email
// OPERATIONAL EXAMPLE — this sends real email; require confirmed delivery details.
async () => {
  return cloudflare.request({
    method: "POST",
    path: `/accounts/${accountId}/email/sending/send`,
    body: {
      to: "user@example.com",
      from: { address: "notifications@yourdomain.com", name: "My App" },
      subject: "Deployment Complete",
      html: "<h1>Deployed!</h1>",
      text: "Deployed!"
    }
  });
}
```

GraphQL analytics queries also work through `execute` — see [deliverability.md](deliverability.md#graphql-analytics-api) for query examples. Note that email analytics are **zone-level** datasets (`emailSendingAdaptiveGroups`, `emailSendingAdaptive`) queried under `viewer > zones`, and require the **Analytics Read** token permission.

## Sending from CLI / Agents

These commands send real email. Execute them only after effect-specific confirmation of the exact account, domain, environment, sender, recipients, subject, body, and attachments.

```bash
# OPERATIONAL EXAMPLE — this sends real email.
npx wrangler email sending send \
  --from "agent@yourdomain.com" \
  --to "developer@company.com" \
  --subject "Deployment Complete" \
  --text "Your Worker was deployed successfully."
```

Or via REST API:

```bash
# OPERATIONAL EXAMPLE — this sends real email.
curl "https://api.cloudflare.com/client/v4/accounts/${CLOUDFLARE_ACCOUNT_ID}/email/sending/send" \
  --header "Authorization: Bearer ${CLOUDFLARE_API_TOKEN}" \
  --header "Content-Type: application/json" \
  --data '{
    "to": "developer@company.com",
    "from": {"address": "agent@yourdomain.com", "name": "Build Agent"},
    "subject": "Deployment Complete",
    "text": "Your Worker was deployed successfully."
  }'
```
