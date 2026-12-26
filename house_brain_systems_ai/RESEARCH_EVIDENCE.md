# Where public research comes from, and when it still counts

**In plain words:** when the MacBook looks something up on public pages for a problem, Systems AI keeps a small note of
where it came from and which App version it was about. If that App is updated, the old research is hidden. Public
research is only a hint: it can never prove that a repair worked, and it never starts one. You do not have to do
anything here. This works only while the MacBook link is set up with its certificates.

## What each label means

| Label | Meaning | Shown as a possible cause? |
|---|---|---|
| Current | The App version was read in the last 15 minutes and is the one the research is about. | Yes |
| Version could not be read | The version is not readable just now (a kill-switch hold, a Supervisor restart). From 0.3.43. | Yes, marked "not confirmed" |
| Version changed | The App was updated since, also when that was seen just before a gap. | No |
| Expired, from the future, or needs review | Older than 30 days, a wrong clock, or a page that tried to give instructions. | No |

The stored research is never rewritten; only what is shown changes.

## How it works (for an engineer)

1. A question sent over the mutual-TLS link offers `house_brain_research_evidence.v1`. Exactly one
   `APP:<slug>:<problem>` target gives the observed Supervisor version, when that observation is at most 900 seconds
   old. Display names, several targets, unknown versions and a running version that differs do not bind.
2. App and version are part of the question's revision; the time of the observation is not.
3. The answer carries source status, public HTTPS addresses, content hashes, scope, expiry and a flag for pages that
   look like instructions. An address that exists only at home is left empty, never sent.
4. The receipt transaction checks the question and version again when it applies an answer, so an update in between
   cannot let old research in. The list keeps a summary with at most 3 sources and a count of the rest; the whole
   message stays in the receipt archive.
5. The signed O&M case answers carry that summary. `record_sha256` names the full record; the semantic digest leaves
   out times, so reading the same page again is not progress.
6. A message is refused for the shape of a real token or password (0.3.43). An evidence block that only trips the
   older word check is left out and the plain answer is kept.

Limits: 64 KiB a message, 2 MB for a list, the kill switch and the daily counts as before. A digest identifies the
captured bytes; it does not show that a publisher is right. "Current" is not proof of the program that is running, of a
fix that fits, or of a repaired cause.

The build history of this format is in the repository's records:
[design review](../../docs/validation/ONM_RESEARCH_EVIDENCE_BRIDGE_DESIGN_REVIEW_2026-12-16.md),
[source evidence](../../evidence/onm-research-evidence-2026-12-16/qualification.json) and
[0.3.43](../../docs/validation/SYSTEMS_AI_0_3_43_DESIGN_REVIEW_2026-12-26.md).
