# Changelog

Plain-words notes for each version of this App, newest first. Home Assistant shows them on the Update screen.

## 0.1.15 — 2026-12-27

**What changed:** "Using power right now" can show loads the house already knows about: ones that are measured, and ones that are only an estimate (marked "estimate, not measured"). Three totals follow the list: measured, estimates, Sense's guesses. Sense's device names now carry the house's own reviewed verdict (confirmed, not proven, or "this name is wrong"). The screen says when the pool panel is not answering instead of showing nothing, says "car charging" when the car charges, and no longer repeats a fridge warning for ever. Once a day it keeps how much of the house was explained. "vs last month" became "vs 7 days ago", and Sense's own "Always On" is shown beside the house's quiet level with a sentence on why they differ.
**Why it helps:** Less power sits under "Not explained", and you can see at a glance what is a reading and what is a guess. A change in the middle of a month is no longer hidden.
**Anything to watch:** Right after this update nothing new appears in the list yet: the extra lines need one settings delivery through the Maintenance App, which you approve separately. Do the update first, then the delivery. To go back to 0.1.14 after that delivery, the old settings must be delivered first, then the App. An estimate does not notice a device that is off; if estimates are more than what is left of the house reading they are shown but not counted. The battery backup line moves in steps of about 3 W. Yesterday's share appears the day after the update. Advice only, no control of any device.

## 0.1.14 — 2026-12-27

**What changed:** Solar no longer counts as "missing" after dark for no reason. The App used to note the time and then ask Home Assistant for the readings; a reading that arrived in that short moment looked as if it came from the future and was thrown away for one minute. The App now notes the time when the answer arrives. Dark panels at 0 W also stay "idle" when the house meter itself skips a few minutes. When a short fault does happen, the status line names the house totals first with how old each reading was, and counts the Sense devices instead of listing them, so the important part is no longer cut off.
**Why it helps:** The short "DEGRADED" blips, by day and by night, should stop, so a real problem stands out. The kept record of each blip now says why it happened.
**Anything to watch:** Solar that is really missing still shows as a fault: no reading at all, a silent reading while the sun is up, or a stuck number at night. Watch the status sensor's `data_status` line for one dark night. Advice only, no control of any device. Rollback: update back to 0.1.13, which reads the same database.

## 0.1.13 — 2026-12-26

**What changed:** "Using power right now" shows three more things. Your usual quiet overnight level and how far above or below it the house is now. How much the house jumped when the pool pump (or another pool switch) started. And a note when the pool's freeze protection is on.
**Why it helps:** You can tell whether unexplained power is the normal always-on part or something new, and why the pump is running on a cold night.
**Anything to watch:** The jump is not a meter: a pump that slows down uses less than it did at the start, and another device may have switched on at the same moment. It is forgotten after a restart or 12 hours. The overnight level appears up to an hour after the App first starts. Advice only, no control of any device. Rollback: update back to 0.1.12.

## 0.1.12 — 2026-12-26

**What changed:** A new first section on the App's page, "Using power right now": the whole house in watts and cents per hour, each device that is running, and how each one is known (the appliance reports it, or it is Sense's guess). The part nobody can explain is always shown. Below it, "What just changed" lists jumps of 150 W or more and what moved with them.
**Why it helps:** You can see at a glance what is on, what it costs and how much of it is really known, instead of guesses that look like facts.
**Anything to watch:** Readings come about once a minute, so short or overlapping changes can be missed or not recognised. A large "Not explained" number is expected: only meters on the circuits can shrink it. "What just changed" starts empty after each restart. Advice only, no control of any device. Rollback: update back to 0.1.11.

## 0.1.11 — 2026-12-23

**What changed:** Fixes from the full review of 0.1.10. After the yearly true-up bill closes, the credit lines say "true-up closed on <date>" instead of offering credit that is already settled. Every line built from your power bills says which bills it rests on ("bills through 2026-07"), and when those bills are more than two months old the bank and credit projections are withheld and say a newer bill packet is needed. The panel-cleaning dollar figure uses the low true-up payout price while you have spare credit, and says it is a hint, not a measurement. Solar going quiet just after sunrise or before sunset no longer shows as a fault. The App remembers its last short "DEGRADED" spells and names the last one on the status sensor. The memory safety hold now looks at memory in use now and lifts itself after 10 good minutes, instead of staying on until a restart. It writes its saved status once an hour or on a change instead of every minute.
**Why it helps:** The advice stops showing old or already-settled numbers as if you could still act on them, short faults can be explained, and the App writes less to the Pi's storage.
**Anything to watch:** Advice only, no control of any device. With the bills the App holds today (through July 2026), the bank runway, credit and cooling-cost lines will read "withheld" until a newer bill packet is delivered through the Maintenance App. After install, check the status sensor's `data_status` line and the page's health block (current memory and `last_status_bytes`). Rollback: update back to 0.1.10, which reads the same database.

## 0.1.10 — 2026-12-15

**What changed:** No change to what the App does. This version only gives a new number to the build that now also carries these plain-words notes (the `Dockerfile` and `.dockerignore` copy `CHANGELOG.md` into the App). That change was made after 0.1.9 was published, so the store's 0.1.9 and the source's 0.1.9 were two different builds.
**Why it helps:** One version number means one build again, so the store, the source and the Pi can be compared by number, and Home Assistant shows these notes on the Update screen.
**Anything to watch:** Nothing new to check: same code, same settings, same sensors. Advice only, no control of any device. Rollback: update back to 0.1.9.

## 0.1.9 — 2026-11-18

**What changed:** Makes the electric-car tab careful about what it learns from. It learns charging only from a declared wall energy meter with written evidence, never from the car's own battery counter or the whole-home monitor's EV estimate. A meter that runs backwards or shows impossible efficiency is marked suspect. The page and a read-only `/features` view show whether each car feature is live, not in use, or suspect, and why learning is off.
**Why it helps:** Charging advice cannot quietly be built on the wrong numbers.
**Anything to watch:** Advice only: it never wakes, charges or schedules the car. The car is not connected to the App yet, so learning reads "off" for now. The ARM64 test was run in an emulator.

## 0.1.8 — 2026-11-17

**What changed:** Adds an electric-car tab: you type in a planned trip and the App suggests the cheapest window to charge for it.
**Why it helps:** Helps you charge at the lowest price without working out the rates by hand.
**Anything to watch:** Advice only: it never wakes, charges or schedules the car. Each plan ends at least 30 minutes early, an unknown charge level reads "not known", and nothing about the car goes into the exported status sensor. Until the car is connected it plans only from the kWh you type.

## 0.1.7 — 2026-11-14

**What changed:** The House Brain Systems AI (the App that oversees the others) can now ask this App simple read-only questions about itself and its power data, and get a short answer. Only other Apps on the internal Home Assistant network can ask.
**Why it helps:** The overseeing AI can check energy facts directly instead of guessing.
**Anything to watch:** Answers use only data the App already holds and carry "no authority to act". Missing or stale inputs are reported as not checked.

## 0.1.6 — 2026-10-26

**What changed:** A learned appliance pattern (a "load template") can be approved only when the Sense AI (the House Brain helper that names appliances) has confirmed which appliance it really is. Each approve or withdraw decision now shows on that pattern's row on the page.
**Why it helps:** A device name alone is not trusted, so plans are never built on a mislabelled appliance.
**Anything to watch:** An unconfirmed approval is not used for planning. Shadow only; it does not switch anything.

## 0.1.5 — 2026-10-25

**What changed:** Adds a shadow planner built from appliance patterns learned from the Sense energy monitor, used only after you approve each pattern on the page. Adds four advisors: when to use banked solar credit and the countdown to the yearly settlement, a cooling cost hint, and night power use above the always-on level. Solar reading near zero at night now counts as idle, not stale.
**Why it helps:** Gives practical money-saving advice from your own usage.
**Anything to watch:** Shadow only: it plans and advises; it does not switch anything. Nothing is planned until you approve a pattern.

## 0.1.4 — 2026-10-25

**What changed:** The "always-on" power figure is now each night's quietest hour, so cooling and pump cycles no longer inflate it. The stuck-meter check now judges only counters that normally move, so it raises far fewer false alarms. A failed status update records a short reason.
**Why it helps:** More accurate always-on power and fewer false "stuck meter" warnings.
**Anything to watch:** No control of any device.

## 0.1.3 — 2026-10-24

**What changed:** Adds a readable status sensor in Home Assistant (`sensor.house_brain_energy_ai_status`) that repeats the page's plain-words lines. It updates only when the `publish_status` option is on.
**Why it helps:** You can see the App's findings on dashboards without opening its page.
**Anything to watch:** The sensor is advice only. The House Brain emergency stop or an unreadable stop switch blocks it.

## 0.1.2 — 2026-10-24

**What changed:** Adds a self-health report at a read-only `/health` address, so the House Brain can tell whether this App is OK, degraded or failed, and whether it is running, paused or held.
**Why it helps:** Problems with the App itself are spotted sooner.
**Anything to watch:** Only the internal Home Assistant network can read it. It reports only; it does not restart anything.

## 0.1.1 — 2026-10-20

**What changed:** A Sense device that is simply switched off is now treated as idle, not as stale data. The page is easier to read.
**Why it helps:** Fewer false data warnings when appliances are just off.
**Anything to watch:** Nothing new to watch.

## 0.1.0 — 2026-10-20

**What changed:** First version: a shadow energy advisor. It reads your power, solar and rate data and shows insights on its own page: banked solar credit and how long it lasts, room left in on-peak credit, a weekly summary, solar self-use, a weather-aware load estimate, stuck-meter detection and rate-plan comparisons. It obeys the House Brain stop switch.
**Why it helps:** Shows where your electricity and solar credit go, from your own data.
**Anything to watch:** Shadow only: it advises; it does not switch anything. It needs a private settings bundle to run.

Earlier versions: see project records.
