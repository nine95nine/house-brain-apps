# Changelog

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
