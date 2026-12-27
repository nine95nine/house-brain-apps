# Changelog

Plain-words notes for each version of this App, newest first. Home Assistant shows them on the Update screen.

## 0.2.4 — 2026-12-27

**What changed:** Two things. First, the Pi has no battery for its clock, so after a power cut it can run on a wrong time for a few minutes. Water AI now asks the Pi whether its clock has been set. Until it has, readings are kept apart and nothing is learned from them. If the clock was right after all, they are put back; if it was wrong, they are kept but never used. An ordinary stop or update is never mistaken for a wrong clock. Second, readings older than 120 days are no longer thrown away: each old day is packed small, stored for good, checked, and only then taken out of the working list.
**Why it helps:** A power cut can no longer put a made-up refill, watering or battery reading into what Water AI learns, and your rule that records are never deleted now holds here too.
**Anything to watch:** Right after a power cut the History part of the page may say it is waiting for the clock; that is normal and ends when the internet is back (after a day without internet it goes on anyway). The first old day is packed about 120 days after Water AI's oldest reading. Nothing new is read from Home Assistant or sent anywhere, and it still changes nothing. One line was added to what the App may read on the Pi: the random name the Pi gives itself at each start. Going back to 0.2.3 is safe, but 0.2.3 deletes readings older than 120 days again.

## 0.2.3 — 2026-12-26

**What changed:** Water AI now starts by itself when the Pi starts, and Home Assistant can restart it if it hangs. You said yes to both on December 24. The start needs nothing from you, unless you moved the Start on boot switch before: then your setting stays. The restart needs one switch only you can turn on: on your iPhone, open Home Assistant, tap Settings, Apps, House Brain Water AI, and turn on Watchdog; check there that Start on boot is on too. Also fixed: if the Pi's clock ran ahead and was put right, Water AI stopped learning until the wrong time came round again; now it carries on at once.
**Why it helps:** After a power cut Water AI is back without you doing anything, so the tank and yard records have no long hole, and a frozen App does not stay frozen.
**Anything to watch:** Nothing new is read or sent, and it still changes nothing. It is only restarted when it has done nothing for more than 3 minutes, or does not answer, twice in a row; never for being slow, paused by the kill switch, or waiting for Home Assistant to start. If you stop it on purpose, turn Start on boot off too, or it comes back with the next Pi start. Going back to 0.2.2 is safe.

## 0.2.2 — 2026-12-23

**What changed:** Fixes from a full review of the installed 0.2.1. The timer battery dates now aim at the same low-battery threshold your irrigation package uses: your helper reads 0 % today, which the package treats as "use 40 %", so Water AI now uses 40 % too (before, it aimed at an empty battery), and the page says where the number came from. Each timer now has a weekly count of the times Water AI could not read its valve, by how long, so the short-gap limits added in 0.2.1 can be checked against real gaps. The page and status show how big Home Assistant's list of states is (Water AI downloads the whole list each minute and refuses one over 4 MB), and say so once it passes half of that. A slow history read no longer makes the same minute wait for a weather call too. An unexpected error in one minute is now reported as a failed minute and the App carries on, instead of stopping. The App runs under its own locked-down AppArmor profile. The notes say how long each kind of data is kept, and no longer suggest deleting the database.
**Why it helps:** Battery warnings on the page now agree with your irrigation package, a growing house or a slow history read shows up before it causes blind spots, and the App keeps running through a one-off error.
**Anything to watch:** Nothing new is read or sent, and it still changes nothing. On the page, under "Yard watering", check the line "Low-battery threshold: 40 % (irrigation default; your helper reads 0 %)", and under "History" the size of Home Assistant's state list. If the App does not start after the update, the new AppArmor profile is the first thing to check (it is new in this version); going back to 0.2.1 is safe.

## 0.2.1 — 2026-12-14

**What changed:** Four fixes from the first day of the weather comparison. A short blip in a timer's valve reading (up to 15 minutes, for example when Home Assistant restarts) no longer stops that whole day from being compared, as long as the valve was closed before and after and Orbit reported no extra water. A B-hyve rain delay now counts only for its own zone, and the page says whether "possible rain" came from a station or from that timer's rain delay. The page shows each zone's 7-day gallons even when the weather is missing, and says why when they are not complete. The comparison now updates as soon as new weather arrives, instead of up to 5 minutes later.
**Why it helps:** The back yard and pool timers had blips that left them with few or no compared days, and the page was blaming the gallons when only the weather was missing.
**Anything to watch:** Nothing new is read or sent; it still only shows words and never changes B-hyve. A blip that could hide a watering (valve open on either side, longer than 15 minutes, more than 30 minutes of blips in one day, or any change in Orbit's total in the next 3 hours) still stops the day from being compared. Orbit reporting a watering more than 3 hours late is the one case it cannot see, the same limit every run already has. The back yard and pool timers start their 21-day learning from the days that are now readable.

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
