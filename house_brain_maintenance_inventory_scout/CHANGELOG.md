# Changelog

## 0.1.3 — Tighter address check and steadier error handling (2026-12-23)

- **What changed:** The Scout now sends its App list only to your own Maintenance Broker address on your own Cloudflare account; before, a worker with the same name on any account would have passed the check. Slow or broken answers from the Supervisor or the Broker now stop within 30 seconds with a short, named reason, the same way the Engineering Observer handles them. A new test makes sure the Scout's one Supervisor request stays a single read of the App list.
- **Why it helps:** Its key can only ever go to your Broker, a stuck answer cannot hold the run open, and any later change that tried to make the Scout start, stop or change an App would fail the tests before it could ship.
- **Anything to watch:** It still runs only when you approve "run the Scout once" in the Maintenance App, still holds the same `manager` permission (dropping it needs a check on the house first), and still reports the same list fields. If its Broker address option ever points somewhere else, the run stops with `broker_url_host_not_allowlisted` and sends nothing.

## 0.1.2 — Real Supervisor App-list shape (2026-09-29)

- fix: Supervisor `GET /addons` rows have no `installed` field (the route lists installed Apps only;
  verified Supervisor 2024.06.0 to 2026.09.3). 0.1.1 required that field and failed its first live run
  with `reason=addons_inventory_installed_invalid` before publishing anything. A missing field now means
  installed; an explicit `false` is still excluded; any non-boolean value still fails closed;
- tests now use the exact Supervisor 2026.09.3 row key set;
- still reports `producer_version` `0.1.0`, the exact value the live Broker 0.3.0 accepts; base image,
  permissions, AppArmor, options and Broker contract unchanged.

## 0.1.1 — Base image security refresh (2026-09-29)

- rebuild on Home Assistant base `3.14-alpine3.24-2026.08.0` (digest-pinned), replacing `2026.06.1`
  (Trivy, linux/arm64: 1 CRITICAL + 95 HIGH → 0 CRITICAL + 50 HIGH);
- no code change: still reports `producer_version` `0.1.0`, the exact value the live Broker 0.3.0 accepts.

## 0.1.0 — 2026-09-18

- Initial one-shot, privilege-isolated all-App inventory producer.
- Exact `GET /addons` Supervisor read only.
- Dedicated inventory-only Broker credential and endpoint.
- Strict destination, schema, size, privacy and authority fences.
