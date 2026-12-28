# Setup and recovery

Installed and running in SHADOW on the household Home Assistant (0.1.14 since
2026-12-27; this source is 0.1.15, published and installed only on the owner's
yes). Source publication, app installation, restart and control commissioning
are separate gates. Boot is manual; only SHADOW and BUILD/REPLAY are supported.

The package uses config.yaml, an immutable base-image digest and
SOURCE_MANIFEST.sha256. Python has no third-party runtime dependencies. The
proposed architecture is aarch64 and the proposed Home Assistant minimum is
2026.10.0; those are target requirements, not installed-host evidence.

A trusted release engineer prepares a version-2 household.json bundle containing
options, tariff, banking policy, accepted identity register, private safeguards
and native adapter bindings. Retained statement/credit evidence is optional.
Preparation sources and generated bundles belong outside this public package.
The runtime requires the bundle in its app-owned /data directory. A setup-only
receiver now implements the documented Supervisor app standard-input transport;
the existing release adapter and installed-host delivery remain unqualified.

Normal options retain setup_only=false. A qualified release job can explicitly
start with setup_only=true and send one bounded JSON frame through Supervisor's
stdin route. The app receives at most one frame within 60 seconds, verifies the
packaged source manifest, request expiry (at most five minutes), bundle/source
identity and current digest, then emits a redacted receipt and exits. It creates
no SQLite database, HA client, listener, notification or equipment action. It
does not start the analytics runtime after setup. A normal start requires the
release process to restore setup_only=false separately.

READBACK reports the active digest without bundle contents. ACTIVATE uses the
existing stopped-app installer and rollback rules below. An already-active
retry never overwrites the retained previous bytes; stale installer locks need
inspection. A transport success alone is not activation proof: the release
adapter must match the fresh receipt's request, artifact, source and active
digest. Standard input adds no filesystem mapping, Docker API, Supervisor API
access or physical authority to this app. Never send private payloads through
public artifacts or log their bodies.

The bundle has fixed members, exact text hashes and a source commit. It is
bounded to 2 MB and refuses duplicate/nonfinite JSON, extra/path members,
symlink/FIFO files, unsupported tariffs and control modes. Hashes establish
integrity/custody; trusted review and installation authorization are separate.
Version-1 bundles require offline regeneration from trusted private source.
No installed version is migrated automatically.

Activation binds the whole artifact digest. Replacement additionally binds the
current digest, retains household.previous.json, writes mode 0600, fsyncs and
atomically renames under an exclusive lock. A process-death lock requires
inspection. Rollback explicitly activates the retained prior bytes against the
current digest while stopped. The evidence database is not erased or downgraded.
No activation calls Home Assistant or starts/restarts an app.

The app shares one HA states poll every minute. It reads installed credit-bank,
price, advice and monitoring surfaces through private bindings. A fresh snapshot
alone does not qualify bank freshness: source meters, seed coverage, period,
units and arithmetic are checked. It neither accumulates a competing bank nor
sends duplicate monitoring notices. Retained statements are historical billing
evidence, not hourly device-model training history or the current account state.

Every cycle first reads the House Brain AI kill switch from the same poll
(sensor.house_brain_ai_kill_switch_effective, written by the AI Access App).
FULL_STOP holds the cycle (no collection, model update, forecast or plan; the
status shows KILL_SWITCH_HOLD). READ_ONLY, the owner's steady state, allows
collection and shadow analytics but blocks status publication. ARMED_NORMAL
allows publication when enabled. A missing, stale (over 5 minutes), future or
unknown kill-switch state holds everything. The app can only hold work; it never
changes the switch. Offline --replay runs have no network and are not gated.
A start without the Supervisor-provided API token exits with one
HA_API_TOKEN_REQUIRED line before opening the database.

An optional private solar_reference adapter names existing forecast entities
(per-plane next-hour and day-ahead kWh). The next-hour estimate is frozen before
its target hour and scored against later observed solar alongside the app's own
forecast. If the existing forecast is at least 5% better over 24 or more scored
hours, the solar model is not promoted. This adds no provider, key, request or
cost; a missing, stale or non-energy plane makes the reference unavailable.

A shadow scorecard folds every cycle into a local-day row (35 days kept): distinct shadow
proposals (each counted once) with the planner's modeled benefit, blocked cycles by reason and the
latest scored forecast skill. Status shows the last 7 days. Modeled benefit is the planner's own
estimate at decision time; nothing is executed, so it is never reported as measured savings.

The plan is grandfathered Legacy ET-2 with EPR-6 banking, and leaving it is permanent. A stay-put
view values, per retained statement, the imported kWh that banked credits offset at the plan's own
base energy rates (adjustors, taxes and fees excluded: a lower bound). A what-if view stays WAITING
until 90 days of hourly grid import/export are retained and the private rate_plan_alternatives
adapter lists at least one owner-verified tariff (at most four); it then prices both plans on the
same hours, base charges only. Both carry the permanence warning and never a recommendation.

Hourly read-only insights reuse the data already kept: the overnight always-on baseline per day with
its month-over-month change and yearly cost; this calendar month's base cost so far with a projected
band (bucket netting against the bank); the cost of each recent cycle on a detection binding at its
start-time rate; solar output against the frozen existing forecast as a soiling hint (Solar Health
Watch stays the authority); overnight load as hours per 10 kWh for outage planning; a plain
paragraph per statement against the same period a year earlier, with weather, EV and always-on
shares kept unknown; and an 80% forecast interval learned on older hours and checked on newer ones.
Each one waits until it has enough data, makes no recommendation and adds no alert or request.

Load templates (0.1.5): a bound Sense detection device with 3 or more runs at its usual power in the
last 7 days gets a template (watts, length, usual start, runs). The shadow planner suggests times
only for templates the owner approved on the page; nothing is switched. 0.1.6:
- only a template whose identity the Sense AI confirmed can be approved. A Sense device name alone
  is not an identity: Sense's "Heat Pump" is a nonstop load, not a shiftable heat pump (Sense R2 §14
  and §15). Such a template is listed with no Approve button until its identity is confirmed;
- an approval made before that rule is not planned, and the page asks for it to be withdrawn;
- the result of Approve or Withdraw appears on that template's line straight away.

The page starts with an "In plain words" section and a short weekly summary built from fixed
templates (no language model). It also adds a bank runway: the next 12 billing months per bucket,
each repeating that month's most recent statement, with the December true-up payout. Energy
counters (kWh, total increasing) that stay unchanged for 3 hours in the daytime while the house uses
power are listed as possibly stuck, on the page only. A monthly solar self-use share comes from the
hourly rollups already kept. The "Why / why not?" list answers the month's projected cost, the bank
runway, the stay-put value and recent appliance-run costs.

Banked on-peak credit only offsets on-peak use, and the leftover is paid out at the December true-up
rate (far below its retail value). An on-peak credit headroom view shows the smallest projected
on-peak bank between now and the true-up: that much off-peak use moved into on-peak hours before
then would use credit that would otherwise be paid out. It is information for the pool, EV and cooling
owners, not a recommendation. An optional private weather_reference adapter names the house's existing
outdoor-temperature entity. Hourly temperatures are kept with the other rollups, a temperature-aware
daily load estimate is fitted on older days and scored on later ones, and monthly cooling degree-hours
are shown. The forecast in use and its promotion rules are unchanged.

0.1.15 (Master Backlog MB-HOME-14): the live section takes an optional private `known_loads` adapter, at most 16
rows of `label`, `entity`, `kind`, `evidence_ref` and optionally `full_scale_w`, `max_age_s`, `note`. Kinds:
`MEASURED_WATTS` (a W or kW reading), `MEASURED_PERCENT` (a percent of `full_scale_w`, shown as coarse) and
`ESTIMATE_WATTS` (a label or sum figure; no freshness rule, counted last and dropped when it is more than what is
left of the house reading). A measured reading older than `max_age_s` (default 900) is named under "Not
reporting", never shown as zero. The setting is refused whole on any doubt (with the existing adapter refusal codes) and is optional: without it the App
runs as before. Version 0.1.14 and older refuse a settings bundle that carries it, so install 0.1.15 before the
delivery, and deliver the earlier bundle before going back. Also new: pool switches that read unavailable are
named as "not answering"; the private EV adapter's `charging` entity adds "Car charging" to the on/off list; a
Sense name carries the reviewed register's ruling for the same row label (a label used twice is "not
reviewed"); one record a day of the explained share is kept under the store key `power_now_days` (written at
most hourly, never deleted) and yesterday's shares join the status sensor's `always_on` line; that line compares
with the value 7 days earlier instead of last month.

0.1.14 (Master Backlog MB-FABRIC-216): readings are judged at the time Home Assistant's answer arrived, not
the time just before the request, so a reading written in between is no longer refused as "future". Solar at
or under 20 W with the sun down is idle whatever the house meter does. A kept DEGRADED spell also holds each
input's age in seconds when it went bad (`ages`; below 0 means dated after the check), and `data_status` shows
the house totals first with that age, then the Sense devices as one count.

0.1.13 (Master Backlog MB-HOME-14): the live section also shows the usual overnight level (the App's own
always-on figure) and the difference to now; the house's jump when a pool or spa switch that is on last
started (`started_with_w`, from the same 12-hour memory, not a meter); and the pool panel's freeze protection.

0.1.12 (Master Backlog MB-HOME-14): the page opens with "Using power right now". It uses the states
already read each minute, with no new request, setting or permission:
- the whole house, its cost per hour at this hour's base energy price, solar and the age of the reading;
- one line per running device: "the appliance reports it" (a refrigerator's own power reading) or
  "Sense's guess". Sense devices are recognised by the attribution Home Assistant's Sense integration
  sets. Its "Always On" and "Other" buckets are never lines, because they are what it could not name;
- "Not explained" = whole house minus the counted lines. If the lines exceed the house by more than
  100 W the page says the readings disagree instead of showing a number;
- pool and spa switches that are on are listed without watts, because none are measured;
- "What just changed": jumps of 150 W or more between readings at most three minutes apart, with the
  switch or Sense device that moved the same way. Kept in memory for 12 hours, at most 30.

0.1.11 (full review of 0.1.10, Master Backlog MB-FABRIC-146):
- after the true-up statement closes (the 2nd of the true-up month), the credit headroom and credit
  plan read `TRUE_UP_CLOSED` with the date, and show no kWh or dollars as still usable;
- every statement-based view (bank runway, credit headroom, credit plan, cooling hint) carries
  `statements_through`, the newest bill month it rests on, and the status lines say "bills through
  YYYY-MM". When that bill is more than two billing months old those four views read
  `STATEMENTS_STALE` instead of numbers and name the refresh path (a newer statement packet through
  the Maintenance App's `ENERGY_AI_SETTINGS` delivery). The month projection and the stay-put value
  keep their numbers and say which bills they rest on;
- the panel-cleaning hint values a bucket that will still have credit at the true-up at the true-up
  payout rate, not retail, and its status line says "hint, not measured";
- solar at or under 20 W counts as idle (not stale) while the sun is below 6 degrees elevation, not
  only below the horizon;
- the last 20 DEGRADED spells are kept with their start, end and causes; the status line
  `data_status` names the last finished one, so a one-minute flip can be explained later;
- the `last_status` row is written on a state change or once an hour instead of every minute; the
  health block shows its size (`last_status_bytes`).

Optional history backfill is at most 60 initial bounded entity/day requests.
Optional publication writes only the app-owned status sensor, defaults off and
adds at most 1,440 state writes/day. No equipment service route is exposed.
New external forecast, paid API and direct device-provider requests are zero.
Existing HA integrations keep their own provider budgets.

Ingress has no mapped host port. It checks ingress/loopback admission, CSRF,
request size and command-queue bounds. Owner reviews require a stable reviewed
Sense binding; display labels do not rename native Sense or grant control.
Expired planning context, overrides, missing evidence and pause block planning.
Accepted rejections and shared EV restrictions are private safeguards, not
learned identities. Model rollback persists a 24-hour promotion hold.

App-owned SQLite uses schema 1, mode 0600, seven days raw, up to 365 days hourly,
10,000 transient events and 35 days forecast audit. Corrections/checkpoints are
retained independently. Corruption or a newer schema refuses startup. Native
cold backup/restore acceptance remains required; stop the app before restoring
and retain the original privately. Confirm labels, pause, models and backfill
state after restoration. Expired action requests never become permission.

Development containment is 256 MiB address space, optional-work hold at 128 MiB
resident memory (0.1.11: the current figure from /proc, not the lifetime peak; the hold clears
after 10 cycles in a row under 128 MiB) and a 128 MiB database cap. Journal/backups need additional space. These
are not measured host budgets. Planning is at most four jobs, 96 slots and
10,000 combinations or two seconds. The private settings are delivered by House Brain
Maintenance (0.9.24 or later, request `ENERGY_AI_SETTINGS`) after the owner's Approve;
nothing else writes to this app's input.

Data health shows `IDLE` for a Sense device that reads 0 W and has not changed since it
switched off, while the Sense total is fresh (0.1.1). Idle readings are not faults and
are never stored as measurements.

Before installation, qualify the exact image on the supported architecture:
configuration schema, ingress peer/API behavior, AppArmor, start/stop/restart,
persistence, cold backup/restore and measured host CPU/RAM/storage/latency.
Local process/file mimics do not qualify Home Assistant or physical equipment.
At first-install rollback leave this app stopped and native schedules running.

Self-health (0.1.2, `house_brain_app_health.v1`): `GET /health` on the App's port answers only
peers on the internal Supervisor network (the /23 that holds the Supervisor proxy
address) and loopback, so Systems AI can read
it; the LAN is refused and nothing is written to Home Assistant. The block holds the App's
health (`OK`, `DEGRADED`, `FAILED`), its activity (`RUNNING`, `PAUSED`, `HELD`, `STARTING`),
reason codes, cycle times, input counts (good, idle, bad), peak memory and database size; no
entity ids, readings or household data. An owner pause or a kill-switch FULL_STOP is `OK`
with activity `PAUSED`/`HELD`; an unreadable kill switch, bad inputs, a resource hold or a
failed cycle is not `OK`; before the first cycle it is never `OK`. The answer is HTTP 503 only
when this App's own loop has not finished a cycle for 3 minutes; there is no Supervisor
watchdog line (owner decision 2026-10-20: report only).

Specialist answers (0.1.7, `house_brain_specialist_answer.v1`, design A4 R1, owner pop-up
2026-11-09 "Approve and merge"): `GET /answer?topic=<topic>` answers Systems AI's questions on the
same internal Supervisor network and loopback as `/health`; the LAN is refused and every other method
is 405. Topics: `self` (this App's own health detail: reasons, last cycle, inputs, store) and
`power_data` (the bound load, solar and grid readings and the Sense device count, as of the last
cycle). The query must be exactly `topic=<topic>`; anything else, or another App's topic, is a 200
`NOT_MY_TOPIC` answer. An answer is built only from what the App already holds: no Home Assistant
read, no network call and no store read. At most 5 facts of at most 160 characters, each with its
evidence (an entity id or an App record, with its time) and age. `ANSWERED`, `NOTHING_SEEN`,
`NOT_CHECKED` (with the reasons) or `NOT_MY_TOPIC`; a kill-switch hold, no finished cycle, an
overdue loop or a failed cycle is `NOT_CHECKED`, never "nothing seen". A missing or stale reading
is a fact and is also named as not checked (for example `load:STALE_OR_FUTURE`). Sense device
names are never given (counts only), nothing beyond what the page shows, and
`authority: NO_EXECUTION_AUTHORITY`: the answer is evidence, never advice or a command.

EV tab (0.1.8; AI family plan step 5; owner pop-ups 2026-11-15 "all of them, your
preference on how the priority should go" and "Bind it by settings delivery"). The page has
an "EV charging (advice only)" section. You enter a trip: when you leave, and either the
percent to charge to with the battery size, or the kWh needed, and the charger's kW. The App
then suggests one continuous charging window that finishes before you leave and costs the
least for the billing cycle, counting the banked credit in each rate period. It says why,
and when the car must be plugged in by.

What it never does: it sends nothing to a car. No wake, no charge command, no schedule. You
set the car's own schedule yourself. The second car is not compared (owner-attended hold).

Data quality: the charge level is shown with its age. It is read from Home Assistant only;
the car is never asked for a new reading. A reading up to 3 days old is still used (a parked,
sleeping car reports nothing new) and the plan then allows 30 more minutes. Older than 3 days,
unreadable or not bound reads "not known" and no plan is made from a percent target (you can
still enter the kWh needed).

Ready early on purpose: every plan ends at least 30 minutes before you leave, 30 more when
the target is above 90 percent (charging slows near full), and 30 more for an old reading.
The energy per percent is an estimate from the battery size until this car's own charging
sessions prove a better number: at least 5 scored sessions that beat the estimate. If the
learned number then loses 3 sessions in a row, the estimate is used again. A session whose
numbers cannot belong to this car (for example a counter that reset in the middle) is set
aside and counted, never learned from. The battery size and charger power you enter are kept
between trips, so sessions are scored whether or not a trip is entered.

Privacy: the trip stays in this App's own store and is forgotten after the departure time.
Nothing about the EV tab is written to the status sensor (which the AI connectors read):
even "plan ready" would tell a reader that the house empties within a day.

Bindings: the charge-level and plug sensors (and, from 0.1.9, an optional charging signal and
an optional wall meter with its evidence) arrive as the optional `ev` adapter in the private
household bundle, through the owner-approved settings delivery. Until then the tab reads "not known" and plans only from
typed kWh. Records kept: up to 60 charging sessions (percent gained and kWh, no times of
travel). Rollback: update back to 0.1.7; the `ev:*` store keys are then unused.

EV inputs (0.1.9; #1135; design review `docs/validation/ENERGY_AI_0_1_9_DESIGN_REVIEW_2026-11-18.md`;
owner pop-up "Build all of the above"). Learning the energy per percent now needs a real wall
meter: the `energy` binding must come with `energy_evidence` (a short note naming the meter on
the EV circuit), must read in kWh and must be a total that only counts up
(`state_class: total_increasing`). The car's own "energy added" counter is refused by name: it
measures energy into the battery, so charging losses of 10 to 15 percent are invisible to it.
Sense's EV energy sensors are not a meter either (a share of a load, and two cars). If the meter
goes backwards during a charge, that session is set aside; twice, and the meter is called
suspect. If the learned number would mean the car took in more energy than the meter saw (more
than 100 percent efficient), the meter cannot be the wall meter: it is called suspect and the
estimate from the battery size is used. Sessions learned under 0.1.8, or under another meter,
are moved to an archive in this App's own store, never deleted, and learning starts again.

Charging signal: the `ev` adapter's own `charging` sensor is used first, the telemetry
adapter's otherwise. "Charging" is believed only from that exact sensor and only when it was
reported within the last day; "not charging" at any age.

The page now says when learning is off and why: "the car is not bound yet", "no charging
signal", "no wall meter", or what is wrong with the meter. An "Inputs" line shows each EV
feature as ready, waiting or suspect, and since when. The same, with feature names and states
only, is served read-only at `GET /features` to the internal Supervisor network (like
`/health`). `/health` itself is unchanged: its schema is exact in every App that reads it.
Rollback: update back to 0.1.8; it ignores the new adapter fields and the `ev:features` and
`ev:sessions-archive` store keys.
