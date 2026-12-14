---
name: dagu-view
description: Use when opening or troubleshooting the Dagu page in BB, configuring its local web port, or distinguishing this view from scheduled BB automations.
---

# Dagu view

This plugin opens the native Dagu UI through BB’s URL navigation. It does not
start a server, own schedules, copy workflow data, or register agent tools.

Open **Dagu** in BB navigation. BB Desktop’s in-app Browser displays the UI;
other clients follow their link-opening preference. The URL is loopback on the
browser’s computer, not the BB server. Remote Dagu access is not provided.

The `port` setting defaults to 8080. Configure it through the plugin’s settings
or `bb plugin config dagu set port 8085`. Only integer TCP ports are accepted.
The host must already run a loopback-bound `dagu server` on that port. Do not
start `dagu start-all` alongside an existing scheduler.

Dagu rejects iframe embedding. Preserve its security headers; use the native
Browser or external address link. If connection fails, check the local web
service separately from the scheduler. Disabling this plugin does not stop
Dagu, and stopping BB does not stop an independently supervised Dagu service.

Dagu remains the owner of host jobs and fixed pipelines. BB Automations owns
BB-scoped scripts and scheduled agent threads. Register each job with only one
scheduler. Changing this view does not authorize running or editing workflows.
