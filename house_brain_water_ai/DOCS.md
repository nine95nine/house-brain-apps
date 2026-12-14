# House Brain Water AI

Version 0.2.1 (shadow; 0.1.1 added `GET /answer`, A4; 0.2.0 adds the AZMET weather comparison, Stage A,
design `docs/house-brain/WATER_AI_AZMET_STAGE_A_DESIGN_2026-11-21.md`, build review
`docs/validation/WATER_AI_AZMET_STAGE_A_DESIGN_REVIEW_2026-12-14.md`, owner picks 2026-12-13: the
median of four Phoenix-area stations and the Penman-Monteith ET0; 0.2.1 fixes what the first live read showed,
build review `docs/validation/WATER_AI_0_2_1_FIRST_READ_FIXES_REVIEW_2026-12-14.md`). Boot is manual. Only `SHADOW` mode exists. Design:
`docs/house-brain/WATER_AI_DESIGN_R1.md` (owner pop-ups 2026-10-26 "RO + yard ledger, slots
reserved", "Reserve a slot now", "Separate Apps", "Approve design").

## What it does

- **Reads, never writes.** Every request is a `GET` through the Supervisor's Core proxy:
  - `/core/api/states`, cut down at once to the listed water and garden ids. Only id, state and times are kept; attributes are dropped before anything is stored.
  - `/core/api/history/period/...` for the listed series only (RO pressure, the three active timers' valve, battery, next watering and rain delay, v2.2's Orbit totals, the garden temperature): states only, at most 26 hours a read.

  There is no POST, state write or service call anywhere in the App, and no Supervisor API (`hassio_api: false`). Nothing about people, presence or location is read. B-hyve keeps watering control.
- **One outside read (0.2.0): AZMET station weather.** `GET https://api.azmet.arizona.edu/v1/observations/daily/{station}/{day}T00:00/P6D` for four fixed public stations: Phoenix Encanto (az15), Phoenix Greenway (az12), Desert Ridge (az27) and Buckeye (az26). No key, no sign-in. Only the station id and a date go out: no coordinate, house detail or Home Assistant data, and a generic User-Agent. https only, no redirect, no proxy, replies capped at 1 MB, 20-second timeout. After 01:00 Arizona time (AZMET publishes about 00:08) it reads each station's last 7 days once (4 calls a night); a failed station is tried again 30 minutes later, at most 6 times a night; the first time, it also reads 35 earlier days (5 more calls per station, one call a minute at most). A hard cap of 40 calls a day covers everything. The kill switch holds it with everything else. A reply in a shape it does not know is refused whole (`AZMET_SHAPE_UNKNOWN`): nothing is stored and the zones read `HOLD`. Re-read days that changed are updated and the old value is logged; nothing is deleted.
- **RO tank, in psi only.** From the one-a-minute pressure it finds:
  - refills (rising), with their minutes, psi per hour and the pressure they settle at;
  - draws (falling fast), with their psi drop, sorted into small and large where this tank's own draw sizes fall into two groups (sizes only: which device or tap made a draw is never claimed);
  - the overnight idle bleed (psi per hour, quiet nights only).

  The slope that counts as rising or falling is learned from the device's own noise, never below 0.5 psi/h. An episode must move at least 1 psi. These limits only decide what is an episode; they are not alerts. **Gallons are not available.** They need the RO bench values (membrane rating, precharge, shut-off fraction) and a second calibration point, and they are never worked out from runtime or a ratio. The fish-room probes on the RO monitor are shown but treated as not commissioned: a disconnected leak lead reads dry, so its `off` is not proof of dry.
- **Yard ledger** for the three active hose timers (front yard, back yard by the pool, pool equipment):
  - **Runs:** each run is the valve open to closed.
  - **Gallons:** the rise in v2.2's Orbit-reported total between a run's start and the next run (or three hours after it). Until that window closes, a run with no rise yet is **waiting for Orbit**; after it, a run with no rise is **not reported**: a null Orbit volume is a gap, never runtime × GPM, and never zero. A valve that goes unavailable mid-run makes that run a gap; `opening` and `closing` neither start nor end a run.
  - **Renamed entities:** the pool-equipment timer's renamed `_2` entities are read as the same series. When both spellings hold a reading, the one that changed last wins, so a stale old entity never hides its replacement.
  - **Schedule kept:** each scheduled start is on time, missed, skipped for a rain delay, or the run was unscheduled. When the valve was a gap around the scheduled time it is **no data**, never missed. One run keeps one scheduled start.
  - **Battery:** a trend, with the date it reaches *your own* v2.2 low-battery threshold. No date without that threshold; a date more than a year out reads "beyond a year".
  - **Orbit-reported flow** per zone, with a note when the last runs reported a different flow. That note is advisory; v2.2's flow-anomaly sensor stays the alert source.
  - **Garden temperature against gallons:** context only, never a water need.
- **Watering vs this week's weather (0.2.0; 0.2.1)**, per zone, for yesterday, scored again as soon as a weather call stores new days:
  - **ET0:** each day, the median of the good stations' Penman-Monteith reference ET0 (`eto_pen_mon_in`); a station value flagged for review or missing is left out; fewer than 2 good stations and the day is missing. The AZMET-equation value is shown beside it, never used.
  - **Index:** the zone's Orbit-reported gallons over 7 days ÷ max(7-day ET0, 0.05 in). The 7-day ET0 needs 6 of the 7 days (mean × 7). All 7 days of the zone must be complete: a run Orbit did not report, a run with an unknown end, a run still waiting for Orbit, or a time Water AI could not read the valve, and that window is not scored (`HOLD`, with the reason). From 0.2.1 a short valve gap (at most 15 minutes, and at most 30 minutes in a day, for example Home Assistant restarting or B-hyve reconnecting) does not count when the valve read closed on both sides and every number Orbit's total reported from the gap up to the next seen run, or 3 hours later, equals the number before it (a total that resets is not flat). Only gallons Orbit reports more than 3 hours late could be missed, the same limit a seen run's gallons have; water that shows up with the next seen run is counted with that run. The zone's 7-day gallons are shown even when the weather is missing.
  - **Against the zone's own usual:** the median index of the scored days in the previous 28 days (needs 21; until then `LEARNING`). More than 1.40 times usual is **more than usual** (it stays until below 1.25); less than 0.60 times is **less than usual** (it stays until above 0.75); otherwise **about usual**. A change needs 2 scored days in a row. A zone with no watering in its last 4 weeks is **not watering**.
  - **Rain:** the house has no rain gauge, so rain is not subtracted. It is only a check: in a week where any station measured 0.10 in or more, or that zone's own B-hyve rain delay was on (each timer's delay counts only for its own zone from 0.2.1), "less than usual" shows as **it may have rained** instead, and the page says which of the two it was. Station rain is shown as a range, never averaged.
  - Words on the page and in answers only. It never says when to water, proposes nothing and changes nothing.
- **Forecasts, scored honestly:**
  - RO time to full after a draw, against the last refill;
  - each zone's next-run gallons, against the last run (reported runs only);
  - battery in 14 days, against no change.

  Each is called a forecast only after it beat its baseline on at least 5 scored days. A forecast is frozen before what it forecasts has happened. It is scored only once the outcome is complete: a refill that has settled, and a run whose Orbit window has closed.
- **Waiting for hardware:** leak sensors (#124), a rain gauge at the house, indoor plant watering, and the 31 offline timers. Each reads not connected; none ever reads dry, OK or zero. When indoor plant watering exists, it joins as a Water AI update, and its own controller keeps control.

## History

Home Assistant keeps full detail for 40 days. Once started, Water AI reads those days for its 17 listed series, one series-day a minute, oldest first, never today: about 11 hours once, then one day a night. A renamed timer's two spellings are read together and kept as one series. The RO pressure day is read in four 6-hour pieces, so no reply comes near the 4 MB cap. It keeps everything in its own database for 120 days, at most one numeric reading a minute; valve edges and gaps are always kept. A failed read is retried at most 3 times, 15 and then 30 minutes apart, and never filled in. One missed minute in the RO pressure holds the previous reading; a longer gap stays a gap.

## Outputs

- **Ingress page** (sidebar): plain words first, full evidence behind "tap to open".
- **Internal network only** (the /23 holding the Supervisor proxy address, and loopback; never the LAN):
  - `GET /health`: its own `house_brain_app_health.v1`.
  - `GET /digest`: one line of at most 255 characters.
  - `GET /proposals`: always empty.
  - `GET /answer?topic=<topic>` (0.1.1, `house_brain_specialist_answer.v1`, design A4 R1, owner pop-up 2026-11-09 "Approve and merge"): Systems AI's questions, answered only from what the App already holds (no Home Assistant read, no network call, no store read). Topics: `self` (its own health detail: reasons, last cycle, inputs, store) and `water_data` (the RO monitor, the yard timers (zone keys only), the history read, and from 0.2.0 one fact with each zone's watering against the week's weather, or `weather:AZMET_WEATHER_STALE` when the station weather is more than 48 hours old; leak sensors and the R7 probes are always named as not checked; as of the last cycle). The query must be exactly `topic=<topic>`; anything else, or another App's topic, is a 200 `NOT_MY_TOPIC` answer. At most 5 facts of at most 160 characters, each with its evidence and age; `ANSWERED`, `NOTHING_SEEN`, `NOT_CHECKED` (with reasons) or `NOT_MY_TOPIC`. A kill-switch hold, no finished cycle, an unreadable Core API or an overdue loop is `NOT_CHECKED`, never "nothing seen"; a missing or unusable input is a fact and is also named as not checked. Nothing beyond what the page shows, and `authority: NO_EXECUTION_AUTHORITY`.
- It raises no alerts and sends nothing to the phone. v2.2's problem sensors and the planned fish-room notices stay the alert sources.
- Any other method (POST, PUT, PATCH, DELETE, HEAD, OPTIONS) gets HTTP 405 `READ_ONLY_APP`.

## Kill switch

Every cycle reads `sensor.house_brain_ai_kill_switch_effective`. FULL_STOP holds collection, history reads and learning and shows `HELD`; that is not a problem. A missing, stale, future-dated or unknown state also holds, and is reported as a problem. `READ_ONLY`, the owner's steady state, allows everything this App does, because it never writes.

## Bounds

- About 1,472 local requests a day: states each minute (1,440), plus 32 history reads a night after the first catch-up (1,248 once, over about 11 hours). Outside Home Assistant: at most 40 AZMET calls a day (4 on a normal night). No paid API.
- Python standard library only.
- 256 MiB address cap. App-owned SQLite (mode 0600, at most 64 MB): the RO minute series and the change points for 120 days (about 20 MB). If the database cannot be written, the cycle fails and is reported as a problem; the App keeps running.

Health names `AZMET_WEATHER_STALE` only when the newest usable weather day ended more than 48 hours ago (one failed call is not a problem); before any weather arrives it is idle for 48 hours.

## Not in 0.2

- Any action, proposal, YAML suggestion, push or Home Assistant sensor.
- RO gallons before the bench values and the second calibration point.
- Telling you when or how much to water (Stage B, the soil bucket, needs its own review and stays shadow only).
- Leak handling before the #124 hardware.
- Indoor plants before their hardware.

## Recovery

Stop the App; it holds nothing that needs undoing. Its database can be deleted to start learning again. The last 40 days come back from the recorder, and the weather comes back from AZMET; anything older is gone. Going back to 0.1.1 is safe: its weather tables are simply unused.
