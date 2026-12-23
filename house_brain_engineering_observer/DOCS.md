# House Brain Engineering Observer

App package version **0.2.6**.

## Versions

Two version numbers appear, on purpose:

- the **package version** (0.2.6, in `config.yaml`, shown on Home Assistant's App page and logged
  at start as `package=0.2.6`) moves with every release;
- the **wire identity** `observer_version` `0.2.2` (in each snapshot and the read worker's user
  agent `read-v0.2.2`) names the snapshot format the Maintenance Broker accepts. The live Broker
  accepts only listed values, so it stays 0.2.2 until the Broker's schema changes; the installed
  package version is reported separately by Home Assistant.

## Scope

The Observer preserves the bounded maintenance-snapshot publisher and provider-neutral Engineering
Read Gateway worker while tightening the worker to Supervisor surfaces actually available to the
accepted `hassio_role: default` permission boundary.

The Observer remains continuously available and intentionally least-privileged. Complete all-App
enumeration is owned by the separate one-shot Maintenance Inventory Scout.

## Required configuration

- `broker_url`: exact HTTPS Maintenance Broker `/v1/snapshot` endpoint.
- `broker_write_key`: independent maintenance snapshot/read-worker capability.
- `publish_interval_seconds`: 60–300 seconds; default 90.

The Broker origin is derived only from a validated HTTPS snapshot URL. Redirect following is
disabled for read-worker requests so the bearer capability cannot be redirected to another origin.

Since 0.2.6 the host must be the owner's own Broker, `house-brain-maintenance-broker.nine95nine.workers.dev`
(the same pinned address the AI Access App and the Inventory Scout use). A worker with the same name
on any other Cloudflare account is refused, and the Observer stops with
`broker_url_host_not_allowlisted` before sending anything.

## Active worker operations

The active remote worker catalog is intentionally limited to:

- `ha.app.info` using one explicit `/addons/<slug>/info` GET;
- `ha.network.tailscale.identity` using only default-role `.../info` evidence. Manager-only App
  log reads are intentionally not attempted; the result reports
  `tailscale_latest_startup_logs=false` / `not_collected_default_role` rather than creating
  expected permission failures.

`ha.apps.inventory` and `ha.app.stats` are not active here because their Supervisor API routes
require manager scope. This App must remain `hassio_role: default`.

## Data minimization

The read plane does **not** expose:

- App options/configuration or environment;
- generic raw logs;
- App descriptions, documentation, repository URLs, Web UI URLs or arbitrary free text;
- credentials or Cloudflare secrets;
- Home Assistant entity/service control;
- Supervisor mutation endpoints.

The existing read-only `/addons` filesystem mapping remains solely for accepted AquaRite local
source-custody inspection and does not provide Supervisor API enumeration authority.

## Reliability and failure behavior

Read requests expire after 60 seconds and are rejected locally when stale. Broker result retention
and queue depth remain bounded.

Polling (0.2.6): after any read request the worker asks the Broker every second for five minutes;
otherwise it backs off (1, 2, 4, 8, 16 s) to one poll every 30 seconds. 30 s is half the Broker's
60-second request lifetime, so a request that arrives just after a poll is still answered in time.
At rest that is about 2,880 polls plus 960 snapshots (at the default 90 s) a day, about 3,840 Cloudflare
Worker requests, instead of about 11,760 with the old 8-second ceiling. Every Broker request is
counted per UTC day: each `maintenance_publish=` log line ends with `broker_requests_today=<n>`, and
the first request of a new day logs `broker_requests_day=<date> polls=… results=… publishes=… total=…`.
The counts are in the log only: the Broker's snapshot schema accepts no new field, so they are not
sent (a later Broker version may accept them).

Missing, malformed, stale, out-of-range or unexpected evidence fails closed. Exception text is never
returned over the remote read plane.

App 0.2.4 hardens fault containment (#91 fault-injection findings GAP-91-01..10):

- transport faults become bounded codes: `timeout`, `deadline_timeout` (a response still arriving
  after the 30 s total deadline), `unavailable` and `protocol_error` (truncated body, bad status
  line, over-long header); deeply nested JSON is `malformed_json`;
- the snapshot loop and the read worker log only the exception type of an unexpected fault and
  keep running; a stopped read worker is reported as `data_quality` source `read_worker`;
- an unreadable or unwritable `/data/observer-state.json` never stops publishing: a corrupt file
  restarts the session, and an unwritable volume is reported as `observer_state`;
- Supervisor strings with control characters are not forwarded; the affected section is named in
  `data_quality.reason_codes` (`*_CONTROL_CHARACTERS_REJECTED`);
- when `/jobs/info` or `/resolution/info` was not read, `resolution.healthy` is `false` and
  `JOBS_FACTS_UNOBSERVED` / `RESOLUTION_FACTS_UNOBSERVED` name the defaulted facts.

Every new fact uses the existing `data_quality` arrays, so the publisher wire identity stays
`observer_version` `0.2.2` and the Maintenance Broker schema is unchanged.

## Provider boundary

AI providers connect through the same accepted provider-neutral read contract. Provider
authentication is not authorization and may only reduce scopes. No provider receives the
Observer's Supervisor token or Broker write key.
