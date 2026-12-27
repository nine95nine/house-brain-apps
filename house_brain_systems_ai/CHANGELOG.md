# Changelog

## 0.3.44 — 2026-12-27 (an ordinary stop is no longer mistaken for a wrong clock; the AIs can see which Apps run)

**What changed:**
- This App now asks the Pi itself two things: is this still the same start, and is the clock set from the internet? It
  sets readings aside as "noted on a wrong clock" only once the Pi says its clock is right. Before, one rare case went
  wrong: a stop of an hour, some work, a power cut, and a start with a time inside that stop. The readings of that work
  were then set aside although they were good.
- A clock that jumped ahead by mistake soon after a start, and was put right, no longer takes good readings with it.
- When only this App was restarted, it knows exactly how far the clock moved, so its open cases keep their right times.
- The list with one word per App (running, stopped, and so on) now says "unknown" when it has not been read for a quarter
  of an hour, for example while the kill switch holds this App. Together with Engineering Inspector 0.2.39, the AI helpers can
  read from it which Apps run.

**Why it helps:** Good readings stay in use after a power cut, and an AI can answer "is Water AI running?" without asking you.

**Anything to watch:** Readings set aside earlier stay where they are. Without internet the Pi does not know the right time;
then nothing is set aside until it does, and work goes on. Nothing new is asked of anyone, and it still changes nothing in
the house. Going back to 0.3.43 is safe.

## 0.3.43 — 2026-12-26 (you see that Cooling AI runs; old cases are archived; a wrong clock no longer stops it)

**This update goes from 0.3.38 straight to 0.3.43.** Versions 0.3.39, 0.3.40, 0.3.41 and 0.3.42 were never in your
store; what they brought (listed below) comes with this one.

**What changed:**
- The family line says whether **Cooling AI is running**. If that could not be checked it says "unknown", never
  "running". It also says whether the MacBook research link is on, and how many answers came today.
- You are told when MacBook research has stopped on a refused answer, and when this App's own store is filling up.
- **A wrong clock no longer stops this App.** The Pi has no battery clock. If its clock ran ahead and was put right,
  this App did nothing until that time really came, or until a restart. Now it goes on within a minute. Its
  open cases and waits go on from the right time, and readings with a time that has not come yet are set aside: kept,
  but never used as real.
- Old findings, cases and investigations are now archived, checked, and only then taken off the list. Before, they
  were deleted after 30 or 90 days.

**What is kept for good, and what is not.** For good: findings, cases, investigations, the MacBook's messages, the packed
cooling days, the daily App roster, and what is set aside after a wrong clock. When their
room is full you are told and nothing is deleted. Still cleared by age or number, as before: this App's own memory, disk and
load readings (each minute 7 days, each hour a year), the error counts per day (30 days), the last 2,000 kinds of log
message, the last 60 incident timelines, the last 200 changes, the 30-day reliability counts, old forecasts and
suggestion counts. Keeping those too is a separate item (MB-FABRIC-12).

**Also changed:**
- One late reading for an already packed cooling day no longer stops the packing of later days.
- Research stays visible, marked "not confirmed", when an App's version cannot be read for a short while.
- The read rules inside this App move to 1.19.0, so the MacBook link can also read the Home Assistant and House Health
  AI versions.
- The list "Readings no AI should trust" is right again: your new Ondilo pool probe is off it, and the Jandy
  temperature sensors are on it for when the pump is off.

**Why it helps:** Cooling AI starts by hand, so nobody saw when it had stopped. Quiet failures now say so. And the App
that watches the others keeps watching when the clock was wrong.

**Anything to watch:** the line is a little longer. It shows a change at once when its first word changes, otherwise
within 30 minutes. After a clock correction the list of changes shows one line "CLOCK". No new option, permission,
switch or cost; this App still changes nothing in your house. You can go back to 0.3.38. Never go back to 0.3.34 or older.

## 0.3.42 — 2026-12-24 (a stopped hand-start App is a warning)

**What changed:** an App you start by hand that shows "error" now makes House
Brain read WATCH instead of PROBLEMS. It is still named, with a start proposal.

**Why it helps:** one idle helper no longer hides whether something else is wrong.

**Anything to watch:** Apps that start on boot and always-on Apps still read
PROBLEMS. No option, permission or control changes.

## 0.3.41 — 2026-12-24 (read rules 1.18.0)

**What changed:** the embedded copy of the read rules moves to 1.18.0 and the
embedded snapshot builder to the same bytes as the repository (Inspector 0.2.37).
No code of its own changes: 0.3.41 is 0.3.40 plus those two embedded files, their
manifest lines and the version lines.

**Why it helps:** the House link readings show which smoke or CO detector is not
reporting, the cooling message counts, the MacBook check names and the bill
updater's counts, the same as the AI helpers see.

**Anything to watch:** only names of parts, counts, short codes and times. It adds
no option, permission, Home Assistant read, physical control or cost. Never roll
back to 0.3.34 or older; the existing retained-history warning still applies.

## 0.3.40 — 2026-12-19 (privacy map knows the new pool panel tool)

**What changed:** the embedded copy of the privacy data-class map now includes
the two rows for the House Brain read tool `get_pool_panel_diagnostics` (MB-HOME-22
F9), so it stays byte-identical to the repository map. No code change: 0.3.40 is
0.3.39 plus that one embedded file, its embedded manifest line and the version lines.

**Why it helps:** the privacy gate checks that every App's embedded copy matches
the repository. Systems AI reads no pool panel data.

**Anything to watch:** nothing new. It adds no option, permission, Home Assistant
read, physical control or cost. Never roll back to 0.3.34 or older; the existing
retained-history warning still applies.

## 0.3.39 — 2026-12-16 (traceable research that follows App versions)

**What changed:** the defect investigation can keep the source references and
content fingerprints behind public research. On its existing secure link it
checks that research still matches the observed App version, including if an
update happens while an answer is waiting. Old or expired research is kept in
history and filtered from current findings. Identical rereads do not count as
new diagnostic progress.

**Why it helps:** O&M can follow the evidence and avoid repeating work or relying
on advice for an older App version. Public research alone cannot prove that a
repair worked.

**Anything to watch:** the companion research service must support the negotiated
evidence format; older peers keep their existing format. This update does not
install that service, a MacBook package or a model. It adds no option, permission,
Home Assistant read, physical control or cost. Never roll back to 0.3.34 or older;
the existing retained-history warning still applies.

## 0.3.38 — 2026-12-15 (more reliable defect findings and complete learning coverage)

**What changed:** the defect monitor checks that security notices match the exact
component and installed version. Old, incomplete or conflicting notices no longer
clear a finding incorrectly. The learning records now cover every eligible case,
keep the original answer tied to its case, and preserve records before storage
limits are applied. This also includes the spa stop readings from 0.3.37.

**Why it helps:** fewer misleading defect reports and fewer cases silently left
out when the system checks how well its diagnosis is working.

**Anything to watch:** the new native MacBook repair package is a separate update;
this App update does not install it or start a local model. The App remains
read-only and advisory. It gains no new option, permission or Home Assistant read.
Do not roll back to 0.3.34 or older because of the retained cooling history.
No additional cost.

## 0.3.37 — 2026-12-14 (spa stop record readable)

**What changed:** only the built-in copy of the read rules (version 1.17.0). The house readings this App passes to the
MacBook now also include the spa "stop record": whether a spa stop is still owed, how many tries and phone messages
it took, and when. They also include which Systems AI version Home Assistant has installed. Nothing else changed.

**Why it helps:** after a weekend spa night, the AI helpers can check by themselves that the spa really stopped.

**Anything to watch:** this is 0.3.36 plus that copy, so the 0.3.36 warning still applies: **do not go back to 0.3.34
or older.** It only reads; it does not switch anything. No new option, permission or read of Home Assistant, $0.

## 0.3.36 — 2026-12-13 (safe reads of packed days, and no going back to 0.3.34)

**What changed:** this is 0.3.35 (cooling history kept past 120 days, below)
plus one fix. If you opened a day on the archive page at the very moment the
nightly packing moved that day into its sealed copy, one sensor could show as
"not read" even though its data was there. Now the page reads the rows and
their status together, so it always shows one or the other, never a mix.
0.3.35 was never published; install this one instead.

**Why it helps:** the archive page and Cooling AI never see a false gap in a
day that was fully saved.

**Anything to watch:** after installing this version, **do not go back to
0.3.34 or older.** Those versions would delete old days that are not packed
yet, and they cannot read the days that are packed. If 0.3.36 ever
misbehaves, stop the App and ask for a fixed newer version. No new option,
no new read of Home Assistant, no new permission, $0.

## 0.3.35 — 2026-12-13 (cooling history kept past 120 days)

**What changed:** Systems AI used to delete its detailed cooling history once
a day was 120 days old. Now it first packs that day into one small sealed
copy inside its own database, checks the copy row by row, and only then
clears the full-size rows. You can still download any packed day from the
page, exactly as before.

**Why it helps:** the cooling history from September 15 onward, and the
Cooling Arbiter's reason text, exist only here. Without this change the
oldest days would start being deleted around January 13, 2027.

**Anything to watch:** the packed copy has a 24 MB limit (about two years
of days). If it fills up, or a copy ever fails, nothing is deleted: the
full-size rows stay, the archive block on the page says `FULL` or `FAILED`,
and a warning appears. No new option, no new read of Home Assistant, no new
permission, $0.

Record: `docs/validation/SYSTEMS_AI_0_3_35_COOLING_ARCHIVE_KEEP_DESIGN_REVIEW_2026-12-13.md`.

## 0.3.34 — 2026-12-12 (MacBook House Link R3: research gets through)

**What changed:** the House link between the MacBook research service and
Systems AI now keeps a receipt for every research answer and finding it takes
in, in Systems AI's own database. If the MacBook sends the same message again
(for example after a dropped connection), it gets the same receipt back and
nothing is counted twice. The link can also run over an encrypted, two-way
checked connection (TLS 1.3) once certificates are put in the App's
`link-tls` folder; without them it works exactly as before. An answer is tied
to the version of the question it answers, so an answer to an old question is
not applied to a new one.

**Why it helps:** research from the MacBook stops getting lost or doubled when
the network or the Pi has a hiccup, and the connection can be locked down to
the MacBook alone.

**Anything to watch:** research stays read-only and findings are shown only;
nothing acts on them (`CONTROL_AUTHORITY=NONE`). Old receipts are copied whole
into the App's permanent archive before they are tidied up (archive limit
16 MB; when full, new messages are refused with "429" instead of anything being
deleted). Once the encrypted connection has been set up, the App never falls
back to the plain one. If the certificate files are wrong, research is turned
off but the signed O&M link keeps working. No new option, no new read of
Home Assistant, no new permission, $0.

Records: `docs/validation/MACBOOK_HOUSE_LINK_R3_REBASE_DESIGN_REVIEW_2026-12-12.md`
and `docs/wiki/MacBook-House-Link-R3.md`.

## 0.3.33 — 2026-12-12 (AI family roster)

**What changed:** Systems AI's page has a new "AI family roster". It has one line
for each House Brain App it watches (13 today): the version it runs next to the
newest one published, today's health, and whether it is held. Once a day each
App also gets a step: **L1 live** (on the newest version) and **L2 healthy**
(also OK in at least 95 % of checks over 7 days). A step goes down at once and
up only after 2 good days in a row. Missing data, or a step more than a day old,
shows "unknown".

**Why it helps:** one screen tells you which App is out of date, built but not
running, or often unwell. The daily rows build a track record, so later you can
decide whether deeper "is each AI learning" checks are worth building.

**Anything to watch:** the steps are information only; no App gets any
permission from them and nothing acts on them. The first steps show after
2 days, and "healthy" can first show after about a week (8 days). Systems AI
does not grade itself. The rows are kept for good in Systems AI's own database
(about 13 small rows a day); if the database is busy at midnight, the day waits
and is saved on a later check. One day can be downloaded as JSON from the page.
Turn it off with the option `family_quality: false` (kept rows stay). Nothing
else changes: no new reads, no new sensor, no new permissions, $0.

Records: `docs/validation/SYSTEMS_AI_FAMILY_ROSTER_B1_BUILD_REVIEW_2026-11-29.md`
and `docs/validation/SYSTEMS_AI_0_3_33_FAMILY_ROSTER_RELEASE_DESIGN_REVIEW_2026-12-12.md`.

## 0.3.32 — 2026-12-12 (give older problems their turn)

**What changed:** when there are too many problems to send at once, the house
keeps urgent problems near the front and also takes turns sending older ones.
It remembers its place after an ordinary restart. A problem too large to send
does not block the others, and the report shows how many were too large in the
last read.

**Why it helps:** the O&M helper can look into older problems instead of seeing
the same first group every time. The existing message size and work limits stay
the same. No new AI model or outside service is called.

**Anything to watch:** receiving different groups over time does not prove the
whole house was checked at one moment. Missing information stays unverified;
an oversized problem still needs attention. This update gives problems a turn;
it does not itself repair equipment or allow new controls. Release tests use
isolated examples; installation and live results must be verified separately.

Records: `docs/validation/ONM_BOUNDED_COVERAGE_DESIGN_REVIEW_2026-12-09.md`
and `docs/validation/ONM_0_3_32_RELEASE_DESIGN_REVIEW_2026-12-12.md`.

## 0.3.31 — 2026-12-06 (save first diagnoses for honest comparison)

**What changed:** the house saves its first rule-based diagnosis before it learns
what happened. It builds a separate packet without household identifiers for
future model comparisons, keeps old answers before removing them from the active
list, and measures whether outside help or a second feed reader might be useful.

**Why it helps:** later AI changes can be compared with the original answer,
rather than giving themselves credit after seeing the result. Missing readings
are shown as missing information. No new AI model or outside service is called.

**Anything to watch:** this is a source candidate, not an installation. Records
remain unscored until an independent outcome is available. Model availability
and engineer-pickup inputs are not connected yet, so their demand is unknown.
A full archive stops new admissions and keeps the previous records. A historical
problem code does not establish the current App or startup setting; those
packet values stay unknown until a current typed observation is available.

Record: `docs/validation/ONM_B0_DESIGN_REVIEW_2026-12-06.md`.

## 0.3.30 — 2026-11-29 (the status line says why an App is unhealthy)

**What changed:** when a House Brain App is "degraded" or "failed", the house status line now also says why, in a
few words, taken from the App's own health report. Example: `Pool degraded since 11-25 (pump unreadable)`. Each
App's own status line shows the same reason (`Pool AI: degraded (pump unreadable)`).

**Why it helps:** you and the AI helpers can see the cause straight away instead of guessing. On 2026-11-29 it took
a separate look to find out that "Pool degraded" meant the pool panel link was down.

**Anything to watch:**
- When the line is full, the reason is the first thing left out, and older version notes fold into "+N more".
  A broken App is never pushed off the line to make room. Without room for a reason, the line looks exactly as before.
- Apps that are stopped, not answering or reporting stale health show no reason: their word already says why.
- A reason you have already accepted (the Dashboard Steward running without an AI model) is never shown as the
  reason.
- Version 0.3.29 is skipped on purpose (kept for other work). Read only: this version controls nothing.

Record: `docs/validation/SYSTEMS_AI_APP_REASON_ON_LINE_DESIGN_REVIEW_2026-11-29.md`.

## 0.3.28 — 2026-11-29 (accepted "info only" problems no longer hold the house word at WATCH)

A problem you have accepted as "info only" (today only the Dashboard Steward without an AI model) no longer keeps
the family word at WATCH; the line counts it as "1 accepted" instead, so it is still visible. Systems AI also stops
investigating a case made only of accepted problems, and lists an acceptance not seen for 7 days so you can review
it. Records: `docs/validation/FAMILY_WORD_WATCH_DESIGN_REVIEW_2026-11-28.md` and its follow-ups record.

## 0.3.27 — 2026-11-29 (family cause code)

Systems AI gives a short cause code beside the family word (for example `APP_HEALTH_FAILED:pool_ai`), so the
house's status history shows why the word changed, not only that it changed. Maintenance writes it to
`sensor.house_brain_family_cause`. Record: `docs/validation/FAMILY_CAUSE_CODE_BUILD_R3_2026-11-23.md`.
