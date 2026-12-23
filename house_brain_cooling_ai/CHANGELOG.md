# Changelog

Plain-words notes for each version of this App, newest first. Home Assistant shows them on the Update screen.

## 0.3.1 — 2026-12-23

**What changed:** Fixes from the full review of the installed 0.3.0, plus one change that was already on GitHub but never shipped. The "measured cost per degree" score (merged on 15 December without a new version number, so it never reached your house) is now included, and made honest: it says the power figures are modelled from learned averages, it counts minutes it cannot price instead of treating them as free, it shows a cost per degree only when every minute is priced, and it only compares a temperature with the reading just before it. The App's own scores (the 14-day scorecard, the disagreement log, old forecasts and Humid Boost runs) are now copied into a sealed archive inside its database before an old entry is cleared; if that archive is full or a copy fails, nothing is cleared. After a big jump in the clock, nothing is deleted for a week. One unexpected error now fails a single minute instead of stopping the App, and the "start-up check log is full" warning stays on after a restart.
**Why it helps:** The cost figures can be trusted for what they are, your rule that scores are never deleted is followed, and the App keeps running through a bad minute.
**Anything to watch:** Shadow only: it still has no way to switch anything and writes nothing to Home Assistant. Whether Cooling AI is running is still not visible on the House Brain connector; that needs your choice of how to show it. The ARM64 check runs in an emulator. Rollback: update back to 0.3.0 (it ignores the new archive table).

## 0.3.0 — 2026-11-17

**What changed:** Adds a "start-up check" log (the commissioning ledger): each time the house naturally starts the outside-air vent, the wet evaporative cooler or the A/C, the App compares how well it cooled with the house's own earlier starts of the same kind and notes any unusual pattern. It also shows a comfort reading (a standard comfort band beside your fixed target) and reads two more room temperatures.
**Why it helps:** You can see early if one cooling mode starts doing worse than it used to, measured against your own house rather than a guess.
**Anything to watch:** It only watches and advises; it does not switch anything. It reports patterns only and never names a broken part; the check-list hints were left for a later version. The comfort reading feeds nothing else. The ARM64 test was run in an emulator, not on real Home Assistant hardware.

## 0.2.0 — 2026-11-16

**What changed:** Adds a "disagreement log" (the regret ledger): every minute where the App's simulated plan differs from what the house did is charged to the house rule that made that choice, and the rules are ranked by how much cooling or cost that likely lost. Comfort is kept as a separate score.
**Why it helps:** It points to which cooling rule is most worth a closer look, backed by measured minutes instead of opinion.
**Anything to watch:** Everything here is simulated and shadow only (it watches and advises; it does not switch anything). A ranking is a hint for review, not a verdict that a rule is wrong. The ARM64 test was run in an emulator.

## 0.1.1 — 2026-11-14

**What changed:** The House Brain Systems AI (the App that oversees the others) can now ask this App simple read-only questions about itself and its cooling data, and get a short answer. Only other Apps on the internal Home Assistant network can ask.
**Why it helps:** The overseeing AI can check cooling facts directly instead of guessing.
**Anything to watch:** Answers use only data the App already holds and carry "no authority to act". If an input is missing or stale, the answer says it was not checked. Systems AI does not ask yet; that comes in its own later release.

## 0.1.0 — 2026-10-25

**What changed:** First version: a "shadow twin" of the cooling system. It reads the house's cooling, weather and price data (never writes), learns how fast each mode cools your house, plans each minute which mode it would pick, and keeps a scorecard of where its plan and the house agree or differ, with a simulated cost list. Older history is read from the Systems AI archive.
**Why it helps:** It builds a measured picture of how your house cools, so better cooling choices can later be judged on real data.
**Anything to watch:** Shadow only: it advises and simulates; it does not switch anything and makes no service calls. A mode reads "learning" until it has enough clean data. It does not judge equipment health. Without Systems AI 0.1.2 or later it learns only from its own recent minutes.

Earlier versions: see project records.
