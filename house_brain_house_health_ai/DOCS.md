# House Brain House Health AI

Version 0.1.3 (shadow; 0.1.1 adds `GET /answer`, A4; 0.1.2 builds the findings of the full review of installed
0.1.1, `docs/validation/HOUSE_HEALTH_AI_0_1_1_INSTALLED_FULL_R3_DESIGN_REVIEW_2026-12-23.md`, build review
`docs/validation/HOUSE_HEALTH_AI_0_1_2_DESIGN_REVIEW_2026-12-23.md`, MB-FABRIC-153; 0.1.3 keeps every scorecard result for good, build review `docs/validation/HOUSE_HEALTH_AI_0_1_3_DESIGN_REVIEW_2026-12-23.md`, MB-FABRIC-181). Boot is manual. Only `SHADOW` mode exists. Design:
`docs/house-brain/HOUSE_HEALTH_AI_DESIGN_R1.md` (owner approval 2026-11-08 with decisions D1–D5).

## In plain words

House Health looks at readings Home Assistant already has and tells you what they mean for the house.
It never changes anything. It does not send alerts. It shows its answers on its own page, and it keeps
score against the YAML packages that do these jobs today. Those packages keep running; replacing any
of them is a separate decision for you, made only after House Health has matched them for a while.

## What it does

- **Reads, never writes.** Every request is a `GET` through the Supervisor's Core proxy:
  - `/core/api/states`, cut down at once to the listed ids. Only id, state and times are kept. Attributes are dropped, except one number: the sun's elevation (the outage check needs it).
  - `/core/api/history/period/...` for the listed series only (the five room temperatures, house humidity and dew point, the Arbiter phase, and the UPS status, runtime, charge and load): states only, at most 26 hours a read.

  There is no POST, state write or service call anywhere in the App, and no Supervisor API (`hassio_api: false`). Nothing about people, presence or location is read.
- **Rooms.** For the living room, master bedroom, Ledger's, Lake's and Mari's rooms it learns the normal temperature for six times of day (midnight–4, 4–8, 8–noon, noon–4, 4–8, 8–midnight) over the last 7 days, the same way Learning 1.4 does. A room is **drifting** when it is 2.5 °F or more from its normal for 30 minutes; it is back to normal once within 1.5 °F for 30 minutes. A missing reading is **unknown**, never normal. Each drift shows what the Cooling Arbiter was doing when it started and now. It needs 3 days before it judges a time of day.
- **Mold risk.** A slow 30-day average of the whole house's humidity and dew point:
  - humidity: **watch** at 60 %, **risk** at 70 %;
  - dew point: **watch** at 60 °F, **risk** at 65 °F;
  - it steps back down only 3 points (humidity) or 2 °F (dew point) below the line.

  These thresholds are provisional. Without enough data (80 % of the 30 days) it says **unknown**, never OK. Real-time humidity stays with Cooling's stale-air advisory and Humid Boost. It is house-level only: there are no per-room humidity sensors yet.
- **Outages.** Every minute it classes the moment as **power**, **internet (ISP)**, **home network (LAN)**, none or unknown. It uses the same rules as the Network Outage Advisory 1.0 package, then your current facts: the **Orbi main router and the ISP modem are not on the UPS**; the Orbi satellite, ZEN16, Pi and network switch are. So in a power cut, Wi-Fi from the main router and the internet are expected to go down. If the modem still answers while the UPS is on battery, utility power is reaching the modem, so House Health will not call it a full power cut; it shows that as a named difference from the package.
- **UPS.** It learns how the battery is ageing **only from real power cuts**, never from a pulled plug. A cut shorter than 2 minutes may be the UPS's own self-test and is not used. A cut that starts at 95 % charge or more, at low load, and drains at least 10 points gives an estimate of the full runtime. That is compared with the new battery: 160 minutes at 4 % load (battery replaced 2026-07-24). At 80 % or more of new it is **healthy**; below, **watch** (provisional). From 0.1.2 every finished power cut is written to a ledger that is **kept for good** (`ups_events`), and the band reads the ledger, so what one rare power cut taught it is not forgotten 45 days later (0.1.1 forgot it). The live runtime estimate is checked against two floors you approved: **45 minutes is the alarm floor**, **60 minutes the planning floor**.
- **Replacement calendar.** Each item is **good**, **soon**, **due** or **blocked**, and a blocked item names what is missing:
  - A/C filter and evap pad, from their life-remaining sensors;
  - UPS battery: replaced 2026-07-24 plus 1,095 days (about 2029-07-23); soon within 60 days; a weak measured runtime can only bring it earlier;
  - smoke/CO batteries: last checked plus 365 days, once you have confirmed the date;
  - smoke and CO alarm end of life: **blocked: date unknown** until you read the manufacture date off each alarm (a photo is enough);
  - Ecobee room-sensor batteries: blocked: no battery date recorded.

  It adds no low-battery alert: Maintenance owns low batteries and offline devices.
- **Idle or stale.** For the room temperatures, humidity and dew point it tells a sensor that is still reporting but has not changed for unusually long (more than twice its longest normal quiet spell over the week, never less than 6 hours) from one that has stopped reporting. From 0.1.2 "unchanged for" is measured from House Health's own stored readings, so a Home Assistant restart no longer makes a stuck sensor look fresh; Home Assistant's own change time is used only when its readings do not yet show the live value. Why a sensor stopped is Systems AI's job.
- **Reserved, not built:** heat safety (it needs Cooling AI's time constant first), per-room mold, leak-device lifecycle, Orbi/MoCA quality, and the aquarium, ceiling fans and CO2. Each shows as reserved on the page and in the digest.
- **Not here:** the always-on power creep (Energy AI), solar health (Energy AI), leak detection (Water AI), App health (Systems AI).

## Scorecard (shadow)

Counted, never acted on. A bar met only means a YAML retirement can be put to you as its own question.

| Measure | Against | Bar |
|---|---|---|
| Room normal temperature per time of day | Learning 1.4 | **each** of the 30 cells (5 rooms × 6 times of day): median difference 0.2 °F or less **and** 95th percentile 0.5 °F or less, over 14 full days (a full day has at least 18 hourly samples for every room) |
| Outage class | NOA 1.0 | same class in every real outage (at least 3), never a power cut called internet |
| Due dates | Predictive Maintenance 2.3 | 0 unexplained, over at least 14 compared days (a day where the package's word is missing is not compared) |
| UPS runtime | the next real power cut | within ±15 % on each of the last 3 scored power cuts (3 needed) |

From 0.1.2 these are the per-cell bars of the 2026-11-15 retirement card (`docs/validation/AI_FAMILY_LEFTOVERS_DESIGN_REVIEW_2026-11-15.md`); 0.1.1 used one pooled median, one day of due dates and one power cut, which could say "met" on too little evidence. The page shows how many of the 30 cells meet the bar.

It also checks, every minute, that its copy of the NOA 1.0 rules gives exactly what the live package shows.

## History

Home Assistant keeps full detail for about 40 days. Once started, House Health reads those days for its 12 listed series, one series-day a minute, oldest first, never today: about 8 hours once, then 12 reads a night. It keeps up to 45 days in its own database, at most one numeric reading a minute; gaps are always kept and never filled in. From 0.1.2 that is also true when House Health itself was not collecting (the App or the Pi was stopped, or the kill switch held it): after more than 2 minutes without a collection, it writes a gap for every series at the last collection plus one minute, so an old reading never covers time it did not see. The nightly read of Home Assistant's history then puts back only readings Home Assistant actually recorded in that span; if Home Assistant was down too, the span stays a gap. The same read no longer stores a second copy of a change House Health already saw live (a recorder point with the same reading less than 90 seconds before a stored one is skipped). A failed read is retried at most 3 times, 15 and then 30 minutes apart.

## Outputs

- **Ingress page** (sidebar): plain words first, full evidence behind "tap to open".
- **Internal network only** (the /23 holding the Supervisor proxy address, and loopback; never the LAN):
  - `GET /health`: its own `house_brain_app_health.v1`.
  - `GET /digest`: one line of at most 255 characters.
  - `GET /proposals`: always empty in 0.1.
  - `GET /answer?topic=<topic>` (0.1.1, `house_brain_specialist_answer.v1`, design A4 R1, owner pop-up 2026-11-09 "Approve and merge"): Systems AI's questions, answered only from what the App already holds (no Home Assistant read, no network call, no store read). Topics: `self` (its own health detail: reasons, last cycle, inputs, store) and `power_network` (the outage class, an open outage episode, NOA 1.0's live class and the learned UPS view; never a room or a person; as of the last cycle). The query must be exactly `topic=<topic>`; anything else, or another App's topic, is a 200 `NOT_MY_TOPIC` answer. At most 5 facts of at most 160 characters, each with its evidence and age; `ANSWERED`, `NOTHING_SEEN`, `NOT_CHECKED` (with reasons) or `NOT_MY_TOPIC`. A kill-switch hold, no finished cycle, an unreadable Core API or an overdue loop is `NOT_CHECKED`, never "nothing seen"; a missing or unusable input is a fact and is also named as not checked. Nothing beyond what the page shows, and `authority: NO_EXECUTION_AUTHORITY`.
- **On `/status` and the page (0.1.2):** the size of Home Assistant's states reply (`core_api_reply`: bytes, the 4 MB cap, and `near_cap` from half of it; the whole list is downloaded before it is cut down, so a much bigger house would leave the App unable to read, and it would fail closed), how many silences were marked as gaps, and the last failed cycle with its error class (`last_failure`). `/health` keeps its fixed contract and does not carry these numbers yet.
- No Home Assistant entity, no push, no alert.
- Any other method (POST, PUT, PATCH, DELETE, HEAD, OPTIONS) gets HTTP 405 `READ_ONLY_APP`.

## Kill switch

Every cycle reads `sensor.house_brain_ai_kill_switch_effective`. FULL_STOP holds collection, history reads and learning and shows `HELD`; that is not a problem. A missing, stale, future-dated or unknown state also holds, and is reported as a problem. `READ_ONLY`, the owner's steady state, allows everything this App does, because it never writes.

## Bounds

- About 1,452 local requests a day: states each minute (1,440), plus 12 history reads a night after the first catch-up (468 once, over about 8 hours). No external calls and no paid API. $0.
- Python standard library only.
- 256 MiB address cap. App-owned SQLite (mode 0600, at most 64 MB). If the database cannot be written, the cycle fails and is reported as a problem; the App keeps running.
- From 0.1.2 any other unexpected error in one cycle is also a failed cycle (`CYCLE_FAILED`, the error's class on the status), and the next minute runs as usual.
- From 0.1.2 the App declares a `watchdog` (`http://[HOST]:[PORT:8099]/health`): when the Supervisor's Watchdog switch for this App is on, the Supervisor restarts it if `/health` stops answering or answers 503 (an overdue loop). Whether it starts by itself after the Pi restarts (`boot: auto`) stays your choice; it is still `manual`.
- From 0.1.2 the App runs under its own AppArmor profile (`apparmor.txt`): Python from its own folder, its own `/data`, Arizona time zone data, local TCP to the Supervisor and its ingress port; nothing else on the host.

## What it keeps, and for how long (0.1.3)

Everything is in the App's own SQLite (`/data/house_health_ai.sqlite`), never in Home Assistant's recorder.

| Table or key | What | Kept |
|---|---|---|
| `pts` | change points of the 12 listed series | 45 days, then the oldest are pruned each hour (a learner's working copy; the recorder holds the source for about 40 days) |
| `ups_events` | one row per finished natural power cut | kept for good, never pruned; a row is refreshed only while its raw readings are still kept |
| `kv` `memory` | each room's drift state, the last mold index, the open outage episode | replaced in place |
| `scorecard_kept` | from 0.1.3: every finished outage episode, every scored UPS prediction, and every room-sample and due-date day that leaves the 21-day book | kept for good, never updated or deleted; about 1 MB a year (one room day is about 3 KB) |
| `kv` `scorecard` | room samples and due-date comparisons for the last 21 days; a short copy of the outage episodes (last 200) and UPS scores (last 50) that 0.1.2 reads after a rollback; NOA minute counts | a day, episode or score leaves this book only after it is written to `scorecard_kept` and read back unchanged; NOA counts: running totals and the last 5 differences |
| `kv` `history:days`, `series:*` | the backfill day book, the last reading per series, the last collection time, the silence count | replaced in place; day records older than 45 days drop with their points |
| `samples`, `hourly`, `events` | created empty by the store code House Health shares with the other Apps, never used here | left as they are; from 0.1.2 not pruned either |

From 0.1.3 nothing in the scorecard is thrown away (the owner's never-delete rule, MB-FABRIC-181): the scorecard bars read the `scorecard_kept` table, and the page counts what it holds ("Kept for good: ..."). If a write to it fails (for example the database reached its 64 MB limit, shown on `/status` as `db_bytes` against `db_cap_bytes`), nothing is trimmed, the failure is shown on the page, and the short book grows instead until the database write itself fails, which the App reports as a failed cycle; nothing is deleted to make room. The 45-day change points (`pts`) are still the learners' working copy and are still pruned; keeping them too is its own later change.

The App's installed version can be read in Home Assistant as `sensor.house_brain_app_house_health_ai_installed_version` (the App versions package). The read-only House Brain connection does not show that sensor yet: its privacy rule leaves out every id with the word "health", and only your review of a read-policy exemption changes that.

## Recovery

Stop the App; it holds nothing that needs undoing, and it changes nothing in the house while stopped. Do not delete its database: the UPS ledger, the outage episodes and the scorecard exist only there, not in Home Assistant's recorder. If the database itself is damaged, the App says so (`STORE_CORRUPT_RESTORE_REQUIRED`) and stops; restore it from a Home Assistant backup or ask for a reviewed fix. Going back to 0.1.2 is safe: it ignores the `scorecard_kept` table and goes on from the short copies in the book (it trims them again at 200 and 50, but everything up to the rollback stays in the table, and 0.1.3 keeps whatever 0.1.2 added when it starts again). Going back to 0.1.1 is safe: it ignores the ledger table and reads silence gaps as ordinary gaps, but it forgets measured power cuts after 45 days again and runs under the Supervisor's default AppArmor profile.
