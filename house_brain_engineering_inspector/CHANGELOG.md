# Changelog

Plain-words notes for each version of this App, newest first. Home Assistant shows them on the Update screen.

The Engineering Inspector is a read-only helper. It reads the house's sensor values, removes private details, and sends a short summary so the AI helpers can see how the house is doing. It reads and reports; it does not control or switch anything.

## 0.2.40 — 2026-12-30

**What changed:** The AI helpers can now read the last 24 hours of changes for 17 more weather values: the 13 weather advisory sensors (hb_weather_*) plus the garden Bluetooth link, the patio Bluetooth link, Weather Underground publishing and the quality of your own weather station. The history list (history_list) grows from 35 to 52 entries, and the limit (MAX_HISTORY_IDS) from 40 to 60.
**Why it helps:** After a hot afternoon or a gap in readings, an AI can look back to see whether the yard ran hotter than the neighbors, whether dew point drifted, or when a Bluetooth sensor stopped reporting.
**Anything to watch:** Only these named weather and status values are added. The same privacy filter applies, and this App still only reads and reports; it does not switch anything.

## 0.2.39 — 2026-12-27

**What changed:** The AI helpers can now see which House Brain Apps are running and which are not, for example Water AI and House Health AI. Until now they saw only each App's version number, and a line that was cut off with "+6 more". Uses read rules version 1.20.0.
**Why it helps:** After an update or a power cut, an AI can check that every App came back, without asking you for a screenshot.
**Anything to watch:** Only App names and one plain word each are shared, such as "stopped". The list can be up to 30 minutes old, because Maintenance passes it on that often. If it cannot be read it says "not shown" or "unknown", never "running". Systems AI 0.3.44 makes the list say "unknown" when it is old, so install that one too. It still only reads and reports.

## 0.2.38 — 2026-12-24

**What changed:** The last pool panel reading from a spa session is now kept on the Pi, so an update or restart no longer loses it. The AI helpers can also read: the House Health AI version, Home Assistant's own version number, the last 24 hours of the "smoke or CO detector is not reporting" sensor, and Ring's one-word link status ("ok" or "error") for the living room and master bedroom detectors. Pool panel names and Bluetooth names now go through the same privacy filter as every sensor. Two finished one-time checks (family sensors, cooling release 18) and their setting are gone, a damaged settings file is reported as exactly that, and only one send runs at a time.
**Why it helps:** The spa temperature question can be answered from a real spa hour, even after a restart. The AIs can say since when a detector has been silent, and read the installed versions without asking you.
**Anything to watch:** After the first weekend spa hour, the pool panel reading should show a "last spa session" that stays after a restart. Each spa session keeps one small file (a few KB) in this App's own folder; nothing is deleted. In a full snapshot the pool panel part takes its few KB before the 24-hour history does, so history can be shortened to fit (true since 0.2.36, not said there). It still only reads and reports; it does not switch anything.

## 0.2.37 — 2026-12-24

**What changed:** Uses read rules version 1.18.0. The AI helpers can now read which smoke or carbon monoxide detector is not reporting, how many cooling messages went out today by kind, which MacBook checks are failing or warning, how many mail accounts the bill updater read, when the backup mail alert last went to the phone, the Deployer's folder key, and the AI Access mode and version.
**Why it helps:** When something is off at home, the AIs can see which part it is without asking the owner for screenshots.
**Anything to watch:** Only names of parts, counts, short codes and times are shared. A list with anything unexpected in it is replaced by "not_shown". It only reads and reports; it does not switch anything.

## 0.2.36 — 2026-12-15

**What changed:** Reads Home Assistant's own iAquaLink (Jandy) diagnostics every 15 minutes, and every 5 minutes while the spa is in use. It shares only the raw panel values, such as the spa temperature, spa pump and pool temperature readings, with the AI helpers. This version also carries 0.2.34 unchanged. There is no 0.2.35 from this change; that number is held by another draft.
**Why it helps:** Home Assistant never shows a spa temperature from the Jandy panel, and the spa pump switch stayed off during the last spa hour. The AIs can now see exactly what the Jandy cloud reports, without anyone saving a diagnostics file by hand.
**Anything to watch:** Serial numbers, the account name, ids and Home Assistant system details are never shared. Odd values are blanked and counted. It only reads and reports; it does not switch anything. Install it only after the House Brain read connector 0.4.18 is live, because older versions refuse snapshots that carry the new panel part.

## 0.2.34 — 2026-12-14

**What changed:** Adds an optional, one-time status report for the two living-room fan lights. The pilot is off by default.
**Why it helps:** A family helper can answer from one recent Home Assistant observation.
**Anything to watch:** The pilot needs a separate enrollment before use. It reads the two lights and does not switch them.

## 0.2.33 — 2026-12-14

**What changed:** Uses read rules version 1.17.0. The AI helpers can now read the spa "stop record": whether a spa stop is still owed, how many automatic tries and phone messages it took, and when the stop was due and the last message went out. They can also see the last 24 hours of the "stop owed" switch and of the Jandy panel-link watcher, and which Systems AI version Home Assistant has installed.
**Why it helps:** After a weekend spa night, the AIs can confirm on their own that the spa really turned off, or see exactly where a stop got stuck, without asking the owner for screenshots.
**Anything to watch:** Only on/off states, counts and times are shared; the free-text stop result stays private. The automatic hosted checks were not run for this build. It only reads and reports; it does not switch anything.

## 0.2.32 — 2026-11-29

**What changed:** The AI helpers can now read the past values of the "family cause code", a short code that says why the AI family's status is not OK (for example, which App has the problem). This version also includes 0.2.31: the "history list" (the list of sensors whose past values may be shared) can now hold up to 40 sensors instead of 32. It uses read rules version 1.16.0.
**Why it helps:** When the family status turns bad, the AIs can see the reason and how it changed over time, without asking the owner.
**Anything to watch:** Only one new code value is shared, with no extra details. The automatic hosted checks were not run for this build. It only reads and reports; it does not switch anything.

## 0.2.31 — 2026-11-23

**What changed:** Raised the most sensors allowed on the history list from 32 to 40. This version was never sent out on its own; 0.2.32 carries it unchanged.
**Why it helps:** Leaves room to add a few more useful sensors to the history list later.
**Anything to watch:** No new sensor was added by this version itself. Read-only.

## 0.2.30 — 2026-11-22

**What changed:** The past values of the AI family status word (one word such as OK, or a warning word) join the history list. Read rules version 1.15.0.
**Why it helps:** The AIs can see when the family status changed, not only what it says right now.
**Anything to watch:** Only the word is shared, not its details. Read-only.

## 0.2.29 — 2026-11-18

**What changed:** The AI helpers can now read the AI family status sensor and three of its details: its text, when it was written, and where it came from. Read rules version 1.14.0. This also includes 0.2.28.
**Why it helps:** The AIs can check how the whole AI family is doing in one place.
**Anything to watch:** The list of single Apps inside that sensor stays hidden. Read-only.

## 0.2.28 — 2026-11-15

**What changed:** Updated the built-in privacy map (the list that says what kind of data each item is) with a row for the AI specialist answer format. No code change. This also includes the never-sent 0.2.27.
**Why it helps:** Keeps the privacy checks complete, so nothing is shared without a privacy rule.
**Anything to watch:** Nothing new to watch.

## 0.2.27 — 2026-11-09

**What changed:** Added privacy map rows for the new history-archive lookup, which lets an AI read one sensor's daily summary from the house's own history store. Never sent out on its own; 0.2.28 carries it.
**Why it helps:** The new lookup is covered by the same privacy rules as everything else.
**Anything to watch:** Read-only. Nothing new to watch.

## 0.2.26 — 2026-11-08

**What changed:** The AI helpers can now see whether the AI safety "heartbeat" (a regular check-in signal) gets through, and how many AI requests were refused during an outage. Read rules version 1.13.0. This also includes 0.2.25.
**Why it helps:** The AIs can tell when their own safety link is having trouble.
**Anything to watch:** Only result codes, times and counts are shared. Read-only.

## 0.2.25 — 2026-11-07

**What changed:** The AI helpers can read the pool season settings (whether the pool chose its season automatically or by hand) and the past values of the kitchen temperature sensor. Read rules version 1.12.0.
**Why it helps:** Lets the AIs confirm the pool picks its season on its own and check the new kitchen sensor over time.
**Anything to watch:** Read-only; it does not change any pool or kitchen setting.

## 0.2.24 — 2026-11-02

**What changed:** Added read-only Bluetooth and storage health checks: the Bluetooth adapters, the small Bluetooth relay boxes around the house, and the storage drive's status. This also includes 0.2.23, which lets the AIs read the evaporative cooler's health trend (read rules version 1.11.0) and makes the summary smaller.
**Why it helps:** The AIs can check Bluetooth and the storage drive directly, without asking the owner for screenshots.
**Anything to watch:** It cannot control any device or change Home Assistant. Device names are cleaned of address-like text before sharing.

Earlier versions: see project records.
