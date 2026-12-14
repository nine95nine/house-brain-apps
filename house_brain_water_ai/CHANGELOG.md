# Changelog

Plain-words notes for each version of this App, newest first. Home Assistant shows them on the Update screen.

## 0.2.0 — 2026-12-14

**What changed:** Water AI now compares each yard zone's watering with the weather. Once a night it reads how much water plants lose to heat, sun and wind (called ET0) from four University of Arizona AZMET weather stations around Phoenix, and uses the middle value. For each zone it then says whether the last 7 days of watering were about usual, more than usual or less than usual for that week's weather, measured against the zone's own last 4 weeks. The first time it runs it also reads about 6 earlier weeks of station weather, so it can start comparing within a day or two.
**Why it helps:** You can see at a glance when a zone is getting more water than the weather calls for (for example a summer schedule left on into winter), or less than usual, without working it out yourself.
**Anything to watch:** It only gives words on its page; it never says "water now", never changes B-hyve and sends nothing to your phone. This is the first time Water AI talks to anything outside Home Assistant: one public weather site, a few calls a night, no key, and nothing about your house is sent. The house has no rain gauge, so when a station saw rain or a B-hyve rain delay was on, a "less than usual" reading shows as "it may have rained" instead. A day with a run that Orbit did not report is not compared. On its page, under "Watering vs this week's weather", the four stations should show yesterday as their newest day; if it says the reply shape is unknown, the weather part is paused and everything else works as before.

## 0.1.1 — 2026-11-14

**What changed:** Water AI can now answer short questions from Systems AI (the App that watches the other House Brain Apps). It answers two topics: about itself, and about the water data it already holds (the RO tank monitor, the yard watering timers and its history reads). It answers only from what it already knows: no new Home Assistant read and no network call.
**Why it helps:** Later, Systems AI can ask Water AI directly what it sees, instead of guessing, so problems are explained more clearly.
**Anything to watch:** It only watches and answers; it does not switch anything. Leak sensors and the fish-room probes are always reported as "not checked", and when the App is paused or behind it says "not checked", never "all fine". Systems AI does not ask these questions yet; that comes in its own later update.

## 0.1.0 — 2026-10-26

**What changed:** First version. Water AI reads the RO (reverse osmosis drinking-water) tank pressure and keeps a ledger of the yard watering: each run, the gallons the Orbit timers report, whether the schedule was kept, and battery trends. It learns refills, draws and the overnight bleed of the RO tank in psi.
**Why it helps:** You get one clear page about the house's water use, with forecasts that are only called forecasts after they have proven themselves.
**Anything to watch:** It only watches and advises; it does not switch anything. B-hyve keeps watering control, and nothing touches the RO or fish-room devices. RO gallons are not available yet (they need bench values and a second calibration point). Leak sensors, rain or evaporation data and indoor plant watering are reserved slots, shown as "not connected", never as dry or OK.

Earlier versions: see project records.
