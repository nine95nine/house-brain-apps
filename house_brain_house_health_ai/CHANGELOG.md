# Changelog

Plain-words notes for each version of this App, newest first. Home Assistant shows them on the Update screen.

## 0.1.3 — 2026-12-23

**What changed:** House Health no longer throws away any of its scorecard. Every outage it scores against the older outage package, every check of its UPS battery prediction, and every day of room and due-date comparisons is now kept for good in its own table; before, it kept only the last 200 outages, the last 50 battery checks and 21 days of comparisons. Each one is written and read back before any short list is cut. The page shows how many of each it has kept, and the status shows how full its database is.
**Why it helps:** This follows your rule never to delete records: the evidence behind a "met" or "not met" on the scorecard stays available to you and the AIs for as long as the house runs.
**Anything to watch:** Nothing new is read and nothing is sent; it still changes nothing. The kept table grows by about 1 MB a year. If a write to it ever fails, the page says so and nothing is trimmed. Going back to 0.1.2 is safe. The read-only House Brain connection still cannot show this App's version (its privacy rule hides ids with the word "health"); that waits for your review of an exemption.

## 0.1.2 — 2026-12-23

**What changed:** Fixes from a full review of the installed 0.1.1. What House Health learns about the UPS battery from a real power cut is now kept for good; before, it forgot it 45 days later and the battery went back to "learning". When the App or the Pi was stopped, or the kill switch held it, that time is now kept as a gap instead of being filled with the last reading. A stuck room or humidity sensor is no longer made to look fresh by a Home Assistant restart. The scorecard against the older YAML packages is stricter: every room and time of day must match, over 14 full days; due dates need 14 compared days; the UPS needs 3 scored power cuts. One change seen both live and in Home Assistant's history is stored once, not twice. An unexpected error in one minute is now reported as a failed minute and the App carries on, and the Supervisor can restart it if it stops answering (when its Watchdog switch is on). The page shows how big Home Assistant's list of states is. The App runs under its own locked-down AppArmor profile, and the notes say how long each kind of data is kept and no longer suggest deleting the database.
**Why it helps:** House Health's memory of rare events and of its own downtime is now honest, and a "met" on its scorecard now means the evidence is really there.
**Anything to watch:** Nothing new is read and nothing is sent; it still changes nothing. The scorecard lines on the page will read "waiting" for at least 14 days, because the bars are stricter; that is expected. If the App does not start after the update, the new AppArmor profile is the first thing to check; going back to 0.1.1 is safe. Starting by itself after the Pi restarts is still off (your choice).

## 0.1.1 — 2026-11-14

**What changed:** House Health AI can now answer short questions from Systems AI (the App that watches the other House Brain Apps). It answers two topics: about itself, and about power and the home network (the outage class, any open outage, the matching live outage advisory and what it has learned about the UPS backup battery). It answers only from what it already knows: no new Home Assistant read and no network call, and never about a room.
**Why it helps:** Later, Systems AI can ask House Health directly whether there is a power or internet problem, instead of guessing, so problems are explained more clearly.
**Anything to watch:** It only watches and answers; it does not switch anything. When the App is paused or behind it says "not checked", never "all fine". Systems AI does not ask these questions yet; that comes in its own later update.

## 0.1.0 — 2026-11-08

**What changed:** First version. House Health AI learns each room's normal temperature by time of day and notices when a room drifts. It keeps a slow 30-day mold-risk index from the house humidity and dew point, sorts outages into power, internet or home network, learns how the UPS backup battery is ageing from real power cuts only, and keeps a replacement calendar (filters, evap pad, UPS battery, smoke/CO alarms).
**Why it helps:** One page shows what the house's own readings mean for its health, and it keeps score against the older YAML packages that do these jobs today.
**Anything to watch:** It only watches and advises; it does not switch anything and sends no alerts. The mold and UPS thresholds are provisional. Smoke/CO end of life stays "blocked: date unknown" until the manufacture dates are read off the alarms. The older YAML packages keep running; replacing any of them is a separate owner decision. Heat safety, per-room mold, leak-device lifecycle and a few others are reserved, not built.

Earlier versions: see project records.
