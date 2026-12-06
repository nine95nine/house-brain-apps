# Changelog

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
