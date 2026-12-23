# House Brain Maintenance Inventory Scout

## Purpose

Collect one sanitized installed-App overview from Home Assistant Supervisor and publish it to the
House Brain Maintenance Broker for offline maintenance-inventory composition.

## Operation

This App is intentionally:

- `startup: once`;
- `boot: manual_only`;
- manager-role only for the Supervisor API;
- non-actuating;
- non-interactive;
- one-shot.

Configure:

- `broker_url`: the exact House Brain Maintenance Broker `/v1/inventory` HTTPS URL. From 0.1.3 the host must be
  the owner's own Broker, `house-brain-maintenance-broker.nine95nine.workers.dev` (the same address the AI
  Access App pins); a worker of the same name on another Cloudflare account is refused;
- `broker_inventory_write_key`: the dedicated inventory-only Broker capability.

Starting the App performs exactly one collection/publish attempt and exits.

The collection is evidence-honest: Supervisor `GET /addons` lists installed Apps only and carries no
`installed` field, so every row is treated as installed; a row explicitly marked `installed: false` is
excluded, while malformed or ambiguous rows (including a non-boolean `installed` value) fail the entire
attempt closed instead of disappearing from a supposedly complete inventory. Supervisor redirects are not followed while the manager-role token is
present.

Every response is read against a 30-second total deadline. A slow, cut-off or malformed answer stops the run
with a bounded reason such as `supervisor_deadline_timeout`, `supervisor_protocol_error`,
`supervisor_malformed_json`, `broker_timeout` or `broker_unavailable` (the Engineering Observer's vocabulary),
never with raw detail.

## Expected successful log

`maintenance_inventory_scout=pass ... control_authority=none`

Failure logs contain bounded reason codes only. Secrets and raw Supervisor payloads are never
printed.

## Authority

This App does not install/update/restart Apps, call Home Assistant services, mutate YAML, access
devices, or perform physical actions.
