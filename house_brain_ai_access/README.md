# House Brain AI Access

**What it is.** The house end of the AI kill switch. Every 60 s it sends Cloudflare a signed message saying whether AI
may read (`READ_ONLY`) or must stop (`FULL_STOP`); if those messages stop, Cloudflare shuts every AI out within
5 minutes. With `ha_bridge` on it also follows the "House Brain AI kill switch" tile in Home Assistant every 30 s and
writes three status sensors. It cannot switch, set or move anything in the house.

**Status today.** Installed on the house's Home Assistant Pi (aarch64) since 2026-12-15 (0.1.12-dev), running in
Claude-only mode (`claude_only`): the ChatGPT tunnel program is not started. **0.1.13-dev** keeps a tile `FULL_STOP`
across App restarts (only the tile lifts it), shows `mode` and `version` on the tile sensor, refuses any tunnel start
unless the tunnel's user provably cannot read the Home Assistant key, and puts a missing kill-switch copy back (see
CHANGELOG). `-dev` is the pre-release label: the Maintenance App never installs an AI Access update by itself; the
owner installs it from the Maintenance page.

**What it may touch.** With `ha_bridge` on, exactly four Home Assistant calls, enforced in code: read the tile, and
write this App's own three sensors (`sensor.house_brain_ai_kill_switch_effective`, `sensor.house_brain_ai_connectors`,
`sensor.house_brain_ai_activity`). No service call, no other entity, no device. With `ha_bridge` off, none.

**The optional tunnel (not commissioned).** A separate, private, outbound-only connection for three House Brain
engineering reads (status, platform versions, backup readiness) through OpenAI's tunnel-client v0.0.14
(checksum-locked; the unused cloudflared executable is excluded). It exposes no Home Assistant or Supervisor API,
device, arbitrary command, public port, host networking or maintenance executor. It has never run on the Pi; its
remaining gates are in DOCS.md. The six runtime files are generated, byte-identical copies of product commit
`22d8efc83df03010e75da642cc3ba5c90bebd14b`, checked against the canonical repository files and pinned manifest. Do
not edit those copies independently.

**Defaults.** `enabled: false`, `kill_switch: FULL_STOP`, `boot: manual` (the owner may switch Start on boot on).

**Earlier versions** (as first written; the status words in them were true when written):
**0.1.12-dev — internal HAOS App candidate.** Accepts the reviewed Broker 0.6.2 envelope on the existing snapshot read path. **0.1.11-dev — internal HAOS App candidate.** 0.1.11-dev shows the edge heartbeat's own health on `sensor.house_brain_ai_kill_switch_effective` (`edge_heartbeat`, `edge_heartbeat_ok_at`, `edge_heartbeat_age_s`) and stops counting house outages as `MANY_REFUSED` (see CHANGELOG). **0.1.10-dev — internal HAOS App candidate.** 0.1.10-dev ships `boot: manual` instead of `manual_only`, so the owner can switch Start on boot on (owner pop-ups 2026-11-01; the only change, see CHANGELOG). **0.1.9-dev — internal HAOS App candidate.** 0.1.9-dev accepts live Broker `0.6.1` on the snapshot read path (the only change; see CHANGELOG). **0.1.8-dev — internal HAOS App candidate. Not install-ready or live-qualified.** 0.1.8-dev adds `<ai>_top_refused` to `sensor.house_brain_ai_activity`: the largest refusal reasons per AI. 0.1.7-dev adds flat attributes to `sensor.house_brain_ai_activity` that say which AI and which flag made it `UNUSUAL`. 0.1.6-dev (with `ha_bridge` on) also publishes `sensor.house_brain_ai_activity`, the weekly AI activity counts from AI perimeter 0.4.5. 0.1.5-dev (with `ha_bridge` on) publishes `sensor.house_brain_ai_connectors`, the AI connector sign-in heads-up from AI perimeter 0.4.4. 0.1.4-dev accepts the live Maintenance Broker 0.6.0 on the snapshot read path (the reads failed `BROKER_VERSION_UNQUALIFIED`). 0.1.3-dev added the opt-in Home Assistant kill-switch tile bridge (`ha_bridge`, off by default; see DOCS.md). 0.1.2-dev named itself to Cloudflare (live 403 fix, 2026-10-06). 0.1.1-dev added the Claude-only heartbeat mode (`claude_only`).

See [DOCS.md](DOCS.md) for the security, lifecycle and remaining acceptance gates, and CHANGELOG.md for every version.
