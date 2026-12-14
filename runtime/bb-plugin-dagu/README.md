# Dagu view for BB

A navigation page for an existing local Dagu web server. It opens the native
Dagu UI through BB’s URL navigation; it does not clone the dashboard, start a
scheduler, import workflows, or store execution history.

## Use

Requires BB 0.51 or newer with Plugin SDK 0.6.216 or newer, and a local Dagu web
server. Use BB Desktop’s in-app Browser preference to keep Dagu inside BB.
Ordinary web clients follow their link-opening preference. Dagu deliberately
sets `X-Frame-Options: DENY`; this plugin preserves that protection rather than
proxying or stripping security headers.

Select **Dagu** in BB navigation. The page opens the UI and provides shortcuts
to Workflows and Executions. **Open Dagu** reopens the UI; the address link can
open it in a separate browser tab.

The only setting is `port`, an integer from 1 through 65535, defaulting to 8080.
The destination is always `http://127.0.0.1:<port>/` on the **browser’s computer**.
This is not remote access to the BB server, and it does not add a public tunnel,
proxy, credentials, or CORS exceptions. A local server outage is shown by the
browser’s connection error; the plugin does not infer health from opening a URL.

```sh
bb plugin config dagu set port 8085
```

Run the web server independently of BB. With an existing scheduler, use
`dagu server`, not `dagu start-all`. Keep unauthenticated Dagu bound to loopback.
No server or scheduler is stopped when this plugin is disabled or BB exits.

## Build and install

From this directory:

```sh
npm ci --ignore-scripts
npm test
npm run typecheck
bb plugin types . --check
bb plugin build .
bb plugin install .
```

The source is installed in place. After code changes, build and run
`bb plugin reload dagu`. Disabling it with `bb plugin disable dagu` removes the
BB integration without touching Dagu. The plugin uses the public BB SDK and
host-provided React; it has no third-party runtime dependencies, RPC methods,
HTTP routes, background services, schedules, or agent tools.

## Ownership

Dagu owns host jobs and fixed pipelines. BB Automations owns BB-scoped scripts
and scheduled agent threads. Each automation has one scheduler owner. Viewing
Dagu does not copy, run, enable, or edit jobs. Explicit actions inside the native
Dagu UI retain Dagu’s own permissions and semantics.

Host deployment, port selection, launchd configuration, and private workflow
paths belong in the consuming platform repository, not this reusable package.
