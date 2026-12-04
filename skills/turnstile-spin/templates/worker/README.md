# turnstile-siteverify (Worker template)

A standalone Cloudflare Turnstile validation Worker maintained by Agent Platform.
The original Cloudflare MIT license is retained. This import includes the Worker
and its tests; it does not include the surrounding deployment skill or scripts.

## Manual deployment

Choose the target account and an unused Worker name, configure the allowed origin
and optional expected hostname, then use an approved Wrangler installation.

This template requires Node 24 (or Node 26+); Vitest 5.1 requires Node 22.12+ and Wrangler 4.156 requires Node 22+. The pinned Node 24 typings and TypeScript 7 remain unchanged. The Undici 7.30.2 override carries the 7.x security fixes without switching to Undici 8. Approve an absolute, preinstalled Wrangler executable outside this project and verify that it is version 4.156.1 or a newer security-reviewed release before any credential-bearing command. The local devDependency does not upgrade that external executable; do not use the vulnerable 4.156.0 release for deployment.

The `deploy` script is absent from `package.json`, so `npm run deploy` fails with a
missing-script error. This keeps credential-bearing deployments on the approved
absolute `$WRANGLER_BIN` path shown below.

The local development toolchain pins
[Wrangler 4.156.1](https://github.com/cloudflare/workers-sdk/releases/tag/wrangler%404.156.1),
which fixes Pages sibling-path traversal, unintended source-directory upload,
repeated-slash middleware bypass, and OAuth error-state callback validation.

The `ws@8.23.0` override patches Miniflare's transitive WebSocket dependency for
[CVE-2026-140009](https://github.com/advisories/GHSA-37g9-w4hg-h9qr) without changing
Wrangler or Miniflare. Keep it until the normal dependency graph supplies a patched
version; see the [remediation record](../../../../docs/security-remediation.md#worker-websocket-advisory-override-december-2026).

```sh
npm ci --ignore-scripts --include=dev   # needed for local tests, not for Wrangler deployment

# Set your Turnstile secret as a Worker secret (never commit this).
"$WRANGLER_BIN" secret put TURNSTILE_SECRET_KEY

# Deploy.
"$WRANGLER_BIN" deploy
```

Re-validate the Worker after a recovery binding; a secret write changes its deployed version.

Wrangler prints the deployed URL. Point your frontend’s form `action` (or `fetch` target) at it. Confirm the integration with a curl:

```sh
curl -sf https://<your-worker-url>/health
# {"ok":true,"version":"1.0.0"}
```

## Endpoints

| Method | Path           | Purpose                                                                |
| ------ | -------------- | ---------------------------------------------------------------------- |
| POST   | `/`            | Siteverify proxy. Accepts JSON or form-encoded body.                   |
| POST   | `/siteverify`  | Alias of `POST /`.                                                     |
| GET    | `/health`      | Health check. Returns `{"ok": true, "version": "..."}`.                |
| GET    | `/`            | Same as `/health`.                                                     |

### Request

JSON body:

```json
{
	"token": "TURNSTILE_TOKEN_FROM_WIDGET",
	"remoteip": "1.2.3.4",
	"idempotency_key": "optional-uuid"
}
```

Form-encoded body:

```
token=...&remoteip=1.2.3.4
```

`cf-turnstile-response` is accepted as an alias for `token` in both body types, so a `<form>` posting directly to the Worker works without any client-side JavaScript.

JSON, URL-encoded, and multipart bodies are limited to 16 KiB, including form
framing. The Worker counts streamed bytes before parsing, even when Content-Length
is absent or understated. An oversized body returns HTTP 413 without calling
Siteverify; a body exactly at the limit remains admissible.
Supported media types are matched exactly and case-insensitively. Parameter
values, including multipart boundary bytes, retain their original case.

### Response

```json
{
	"success": true,
	"challenge_ts": "2026-05-29T12:00:00Z",
	"hostname": "example.com",
	"action": "turnstile-spin-v1",
	"error-codes": [],
	"_worker": {
		"duration_ms": 87,
		"worker_version": "1.0.0"
	}
}
```

On token rejection, `success` is the boolean `false` and `error-codes` lists the reasons. A valid upstream 2xx verification result returns HTTP `200` regardless of token outcome; callers must check `response.success`. Worker failures return 400 for bad input, 413 for an oversized body, 415 for unsupported content type, 500 for a missing secret, or 502/504 for upstream issues. Malformed upstream 2xx JSON or response fields return 502 with `invalid-upstream-response`, without retrying that malformed result. Transport interruptions retain the bounded retry policy.
HTTP-error diagnostics always return `success: false` and string-array error
codes. Known optional diagnostic fields are retained only when they are strings;
other provider metadata remains available for existing callers.

#### Error codes

| Code                       | Meaning                                                             |
| -------------------------- | ------------------------------------------------------------------- |
| `missing-input-secret`     | `TURNSTILE_SECRET_KEY` not set                                      |
| `invalid-input-secret`     | Secret rejected by upstream                                         |
| `missing-token`            | No token in the request body                                        |
| `invalid-input-response`   | Token rejected by upstream                                          |
| `timeout-or-duplicate`     | Token expired (>5min) or already validated                          |
| `invalid-content-type`     | Body content-type was not JSON or form-encoded                      |
| `request-too-large`        | Request body exceeds 16 KiB; rejected before Siteverify             |
| `invalid-upstream-response` | Upstream 2xx response has invalid JSON or response fields          |
| `upstream-unreachable`     | Could not reach `challenges.cloudflare.com`                         |
| `upstream-timeout`         | Upstream timed out: 5 seconds per attempt, at most two attempts                                 |
| `hostname-mismatch`        | `EXPECTED_HOSTNAME` is set and the response hostname did not match  |
| `bad-request`              | Generic catch-all for malformed input                               |
| `internal-error`           | Unhandled error in the Worker                                       |

## Configuration

| Variable                | Type    | Default   | Purpose                                                             |
| ----------------------- | ------- | --------- | ------------------------------------------------------------------- |
| `TURNSTILE_SECRET_KEY`  | secret  | (required)| Widget secret. Set via `wrangler secret put TURNSTILE_SECRET_KEY`.  |
| `ALLOWED_ORIGIN`        | var     | empty       | CORS allowed origin. Empty disables cross-origin browser access; set your domain.      |
| `EXPECTED_HOSTNAME`     | var     | (unset)   | If set, reject siteverify responses where `hostname` differs.       |
| `LOG_LEVEL`             | var     | `info`    | One of `debug`, `info`, `warn`, `error`. Filters structured logs.   |

Set vars in `wrangler.toml` (`[vars]` block) or via `wrangler deploy --var KEY:value`. Secrets only via `wrangler secret put`.

`LOG_LEVEL` is a minimum severity: `warn` suppresses successful verification logs;
`error` retains Worker errors and non-2xx upstream HTTP failures. Ordinary token
rejection on upstream HTTP 200 remains `warn` and is filtered at the `error`
threshold. Missing or invalid values use `info`. Logs do not include the token,
secret, visitor IP, idempotency key, or cdata value.

## Frontend snippet

The minimum HTML that works against this Worker:

```html
<script
	src="https://challenges.cloudflare.com/turnstile/v0/api.js"
	async
	defer
></script>

<form action="https://YOUR_WORKER_URL/" method="POST">
	<input name="email" type="email" required />
	<div
		class="cf-turnstile"
		data-sitekey="YOUR_SITEKEY"
		data-action="turnstile-spin-v1"
	></div>
	<button type="submit">Submit</button>
</form>
```

The `data-action="turnstile-spin-v1"` attribute is the Spin telemetry marker. Cloudflare uses it to measure activation rates for Spin-deployed widgets. It is account-level and aggregate; no PII. See [the docs page](https://developers.cloudflare.com/turnstile/spin/#telemetry-marker).

For React, SvelteKit, Astro, Hugo, and other framework examples, see [`developers.cloudflare.com/turnstile/spin`](https://developers.cloudflare.com/turnstile/spin/#code-examples).

## Production hardening

After the first deploy, before pointing real traffic:

| Step                                                           | Why                                                                 |
| -------------------------------------------------------------- | ------------------------------------------------------------------- |
| Set `ALLOWED_ORIGIN` to your real domain in `wrangler.toml`    | Controls which browser origins may read responses; does not authenticate callers or block requests |
| Set `EXPECTED_HOSTNAME` if your widget is single-domain        | Defends against cross-site token replay                             |
| Configure Workers Observability alerts on error rate > 1%      | Catches upstream outages or secret-misconfig events                 |
| Rotate `TURNSTILE_SECRET_KEY` periodically                     | Standard secret hygiene                                             |
| Add a [Workers rate limit](https://developers.cloudflare.com/workers/runtime-apis/bindings/rate-limit/) if abuse warrants | Defends the Worker itself                       |

## Testing

```sh
npm ci --ignore-scripts --include=dev
npm test                   # offline unit and validation tests; mocked siteverify
npm run typecheck
./node_modules/.bin/wrangler deploy --dry-run  # build locally; does not deploy
npm run test:integration   # optional: real siteverify, uses Cloudflare test credentials
```

The multipart cancellation tests in `test/unit.test.ts` finish encoding
`FormData` before presenting its bytes as an incoming request stream. This
separates client-side encoding from Worker-side cancellation under Node 24.
For a manual HTTP smoke check, send chunked requests without `Content-Length`
to exercise the streamed byte limit rather than only the declared-length
rejection path.

Cloudflare's documented test secrets:

| Secret                                  | Behavior                                  |
| --------------------------------------- | ----------------------------------------- |
| `1x0000000000000000000000000000000AA`   | Always succeeds                           |
| `2x0000000000000000000000000000000AA`   | Always fails                              |
| `3x0000000000000000000000000000000AA`   | Returns `timeout-or-duplicate`            |

## Project layout

```
src/
├── index.ts          # Fetch handler, routing, CORS, body parsing
├── validate.ts       # siteverify call with retry + timeout
├── observability.ts  # Structured log emission
├── errors.ts         # SiteverifyError + response shaping
└── types.ts          # Request/response types, error codes
test/
├── unit.test.ts          # Mocked siteverify
├── integration.test.ts   # Real network, test secrets
└── validation.test.ts    # Validation surface (health, hostname, structured errors)
public/
└── post-deploy.html  # Post-deploy form for the Deploy button path
wrangler.toml         # Worker config
```

## Contributing

Three rules:

1. Keep the request/response contract stable. Customers will deploy this Worker as-is.
2. Do not add features that require additional secrets or external services. The point is "drop in, set one secret, you are done."
3. Keep the Worker entrypoint's only export the default fetch handler; workerd treats other exports as callable entrypoints. The version remains available in the health response and siteverify metadata.

PRs welcome.

## License

MIT. See [LICENSE](./LICENSE).

## Related

- [Turnstile Spin docs](https://developers.cloudflare.com/turnstile/spin/): the canonical setup flow
- [Cloudflare Turnstile docs](https://developers.cloudflare.com/turnstile/): product overview
- [Server-side validation reference](https://developers.cloudflare.com/turnstile/get-started/server-side-validation/): siteverify API
- [Agent Platform](https://github.com/arbitraged-life/agent-platform): maintained standalone template and validation
- [Pages Plugin for Turnstile](https://developers.cloudflare.com/pages/functions/plugins/turnstile/): for sites hosted on Cloudflare Pages

Default tests are offline and mock the Siteverify API. `npm run test:integration`
is explicit network acceptance using Cloudflare documented test credentials.
The deployment skill is not included in this template import.
