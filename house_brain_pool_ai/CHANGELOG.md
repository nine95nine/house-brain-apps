# Changelog

## 0.1.4 (2026-12-27)

**In plain words:** the Pi has no battery for its clock, so after a power cut it can run on a wrong time for a few
minutes. Pool AI now asks the Pi whether its clock has been set. Until it has, readings are kept apart and nothing is
learned from them. If the clock was right after all, they are put back; if it was wrong, they are kept but never used.
Before this version, a clock that ran ahead and was put right could stop Pool AI's learning for days.

- Why it helps: a power cut can no longer put a made-up pump run or chlorine reading into what Pool AI learns, and an
  ordinary stop or update is never mistaken for a wrong clock.
- A water test you log while the Pi's clock runs ahead is not used. If you log one within minutes of a power cut, log it
  again a little later.
- After the clock moves ahead by more than two days, old readings are not cleared for a week.
- Also in this version: readings older than 45 days are no longer thrown away. Each old day is packed small, stored for
  good, opened again and compared, and only then taken out of the working list. If that ever fails or the room runs out,
  nothing is taken out, and the page and the App's health say so. The room is 80 MB, enough for years, so the App's
  database may now grow to 144 MB (was 64).
- Anything to watch: right after a power cut the History part of the page may say it is waiting for the clock. That is
  normal and ends when the internet is back; after a day without internet it goes on anyway. Nothing new is read from
  Home Assistant, and Pool AI still changes nothing. Going back to 0.1.3 is safe: it leaves the
  kept days alone, but it throws away readings older than 45 days again.

## 0.1.3 (2026-12-20)

**In plain words:** if you log a real pool water test and then, within 30 minutes, **Log Pool Water Test** is
pressed again while the boxes show a reset (free chlorine 0, stabilizer 0, which can happen right after a Home
Assistant restart), Pool AI now keeps your real test. Before, that second press replaced the real test and then
was thrown away, so one real test was lost. Pool AI learns how fast your pool uses chlorine from these tests, so
keeping every real one helps it learn a little faster and more accurately.

- The reset press is counted on the Pool AI page under "Tests not used: zero test reset", as before.
- If you press again with real numbers within the 30 minutes, that is still a correction and the newer entry wins.
- A real test lost this way in about the last six weeks comes back on its own after the update.
- Anything to watch: nothing to do. Pool AI's health does not change with this update.
- Still advice only: no dosing, and no pump, heater or chlorinator control.

## 0.1.2 (2026-11-29)

**In plain words:** after a Home Assistant restart, the three pool test boxes can fall back to their lowest
values (free chlorine 0, stabilizer 0). If **Log Pool Water Test** is pressed then, Pool AI no longer treats that
as a real test. It counts it as "no test taken", so it cannot learn a fake chlorine rise or give you wrong pool
advice from a blank entry. While the boxes look reset, the Pool AI page shows one quiet line: "Test boxes look
reset (FC 0, CYA 0): enter your next test." That is a page line only: no alert, and no change to Pool AI's health.

- A free chlorine 0 with a real stabilizer reading is still a real test.
- Older stored tests like it are skipped and kept; nothing is deleted.
- Anything to watch: nothing to do. Enter your next real test as usual.
- Still advice only: no dosing, and no pump, heater or chlorinator control.

## 0.1.1 (2026-11-09)

Pool AI can answer Systems AI's questions about its own health and the pool readings it already holds (read-only
`/answer`). No new reads of your house, no control.

## 0.1.0 (2026-11-08)

First version. Pool AI watches the pool readings and your logged water tests and learns how fast chlorine is used.
Watch-only ("shadow"): no dosing, and no pump, heater or chlorinator control.
