"""0.9.64 N5 ``SENTINEL_SILENT``: a dead-man check for the scheduled reports other lanes post on GitHub.

Owner pop-up 2026-11-28 "Add to 0.9.64 (Recommended)" (front desk, design item N5 of
``docs/validation/VERSION_BEACON_READBACK_REVIEW_RUN10_2026-11-28.md``): the nightly main-suite sentinel posted nothing
on #454 from 2026-11-22 09:26Z while its scheduled task showed SUCCEEDED (the wakes died on the usage limit). The check
lives here, in another failure domain: it does not depend on any AI session or its usage budget.

Once an hour (``CHECK_SECONDS``) the App reads the comments of each watched issue newer than the allowed age and looks
for one whose first lines start with the report's heading. None found: one WARNING problem ``sentinel:<name>``
(reason ``SENTINEL_SILENT``) through the normal problem list (Messages, noon summary, AI review, Companion); it clears
through the normal path when a fresh report appears. A failed read raises nothing new and clears nothing (the source
is "failed" for that check). Read-only: GET only, at most ``MAX_PAGES`` pages of 100 per issue per check ($0).

0.9.71 (MB-COORD-23, owner card 2026-12-14 "Yes to both"; design ``docs/architecture/MISSED_NIGHTLY_RUN_ALERT_R1_PROPOSAL.md``):
the nightly report is judged by a daily **deadline**, not by its age. The 30 h age rule let a late catch-up post move the
next alarm by up to a day (13 Dec: missed at 2:11 AM, first warning 2:44 PM) and a WARNING never rang the phone. Now:

* ``DEADLINES``: the report is due by 14:00Z (7:00 AM Arizona, which keeps no daylight saving) and only a report created
  at or after ``window`` seconds before that deadline counts, so a late post covers its own day only. The runner fires
  at 09:11Z (``RUNNER_UTC``); if it ever moves, the deadline moves with it in the same change (a test pins both).
* one extra read right after the deadline (the hourly read stays), so the problem opens at about 7:00 to 7:05 AM;
* only comments by the repository owner's account count (the rule ``aireview.parse`` uses; "" = not filtered);
* the problem has its own source ``DUE_SOURCE``, which the watcher pushes to the phone once per episode (then the
  noon summary only); the weekly Sense audit keeps its age rule, its source and its list-only warning;
* the episode's first missed deadline is kept (``missed_since``) so the line can say "for N nights" without more reads.
"""
from __future__ import annotations

import calendar
import time

from . import issues as I

SOURCE = "sentinel"
DUE_SOURCE = "sentinel_due"      # 0.9.71: a missed daily deadline (pushed once per episode by the watcher)
CODE = "SENTINEL_SILENT"
DOC = "sentinel"
CHECK_SECONDS = 3600.0
RETRY_SECONDS = 900.0           # 0.9.71 review fix: a failed read is tried again after 15 min, not every poll
MAX_PAGES = 3
HEAD_LINES = 3
# (name, issue, heading the report starts with, allowed age in seconds, what it is in plain words)
WATCHED = (
    ("nightly-suite", 454, "### Nightly main suite sentinel", 30 * 3600.0, "nightly main test suite report"),
    ("sense-audit", 1261, "**Weekly Sense audit", 8 * 86400.0, "weekly Sense audit"),
)
# 0.9.71: name -> (due, seconds after 00:00Z; window, seconds before the deadline a report must be created; the due
# time in Arizona words). A watched report with no entry here keeps the age rule above.
RUNNER_UTC = 9 * 3600 + 11 * 60          # the nightly runner routine fires at 2:11 AM Arizona (09:11Z)
DEADLINES = {
    "nightly-suite": (14 * 3600, 5 * 3600, "7 AM"),
}
DAY = 86400.0


def _iso(epoch: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _epoch(text) -> float | None:
    try:
        return float(calendar.timegm(time.strptime(str(text), "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        return None


def starts_with(body, heading: str) -> bool:
    """The report's heading on one of the first ``HEAD_LINES`` non-empty lines (a hidden marker may come first)."""
    lines = [ln.strip() for ln in str(body or "").splitlines() if ln.strip()][:HEAD_LINES]
    return any(ln.startswith(heading) for ln in lines)


def by_owner(comment: dict, owner: str) -> bool:
    """0.9.71: only the repository owner's account counts ("" = no filter, as before)."""
    if not owner:
        return True
    user = comment.get("user")
    return isinstance(user, dict) and str(user.get("login", "")).lower() == owner.lower()


def deadline(now: float, due: float) -> float:
    """The latest deadline at or before ``now`` (``due`` seconds after 00:00Z each day)."""
    d = now - (now % DAY) + due
    return d if d <= now else d - DAY


def newest(gh, issue: int, heading: str, since: float, owner: str = "") -> float | None:
    """Creation time of the newest comment created after ``since`` that starts with ``heading``; None when none.
    A read error is raised to the caller (the check is then "not known")."""
    best = None
    for page in range(1, MAX_PAGES + 1):
        comments = gh.issue_comments(int(issue), _iso(since), page)
        for c in comments:
            if not isinstance(c, dict) or not starts_with(c.get("body"), heading) or not by_owner(c, owner):
                continue
            at = _epoch(c.get("created_at"))
            if at is not None and at >= since and (best is None or at > best):
                best = at
        if len(comments) < 100:
            break
    return best


def finding(name: str, issue: int, heading: str, max_age: float, what: str, now: float, last: float | None) -> I.Finding:
    hours = int(max_age // 3600)
    allowed = f"{hours // 24} days" if hours >= 48 else f"{hours} hours"
    seen = (f"last one {_iso(last)}" if last else f"none in the last {allowed}")
    return I.Finding(
        f"sentinel:{name}", SOURCE, I.WARNING,
        f"No {what} on #{issue} for over {allowed}",
        detail=(f"{CODE}:{name}: no comment starting with \"{heading}\" on #{issue} ({seen}).",
                "Its scheduled task may still show SUCCEEDED when the session that posts it ran out of usage."),
        steps=("Open the scheduled task that posts it and look at its last run.",
               "Run it once by hand; this warning clears when a fresh report appears."),
        facts={"code": CODE, "sentinel": name, "issue": int(issue)})


def due_finding(name: str, issue: int, heading: str, what: str, due_words: str, due_at: float, start: float,
                nights: int) -> I.Finding:
    """0.9.71: a report missing at its daily deadline, in plain words (one push per episode; see ``DUE_SOURCE``)."""
    title = (f"Last night's code check didn't post on #{issue} by {due_words}" if nights <= 1 else
             f"The nightly code check hasn't posted on #{issue} for {nights} nights")
    return I.Finding(
        f"sentinel:{name}", DUE_SOURCE, I.WARNING, title,
        detail=(f"{CODE}:{name}: no {what} (a comment by the repository owner starting with \"{heading}\") on "
                f"#{issue} since {_iso(start)}; it was due by {_iso(due_at)}.",
                "This usually means Claude usage ran out overnight, so the 2:11 AM run stopped before it posted. "
                "Its scheduled task may still show SUCCEEDED."),
        steps=("It runs again tonight at 2:11 AM by itself.",
               "To run it now, ask the front desk to run the nightly check; this clears when the report appears."),
        if_ignored="Nothing in the house is affected; only last night's code check report is missing.",
        facts={"code": CODE, "sentinel": name, "issue": int(issue), "nights": int(nights)})


class SentinelWatch:
    def __init__(self, gh, journal, clock=time.time, watched=WATCHED, owner: str = "", deadlines=None) -> None:
        self.gh, self.j, self.clock, self.watched = gh, journal, clock, tuple(watched)
        self.owner = str(owner or "")
        self.deadlines = dict(DEADLINES if deadlines is None else deadlines)

    def findings(self, now: float, failed: list[str]) -> list[I.Finding]:
        """Problems for silent reports. Each report is read on its own (0.9.71 review fix): at most once an hour after
        its last good read, once right after its deadline passes, and a failed read is retried no sooner than
        ``RETRY_SECONDS``; a failed read keeps that report's last good result and marks only its own source failed."""
        doc = self.j.load_doc(DOC, {})
        doc = doc if isinstance(doc, dict) else {}
        state = doc.get("state") if isinstance(doc.get("state"), dict) else {}
        legacy_at = float(doc.get("at") or 0)      # 0.9.70 kept one read time for all reports
        changed = False
        for name, issue, heading, max_age, _ in self.watched:
            spec = self.deadlines.get(name)
            old = state.get(name) if isinstance(state.get(name), dict) else {}
            good = float(old.get("at", legacy_at) or 0)
            tried = float(old.get("tried", good) or 0)
            d = deadline(now, spec[0]) if spec else None
            due = spec is not None and good < d
            if not (now - good >= CHECK_SECONDS or due):
                continue
            if now - tried < RETRY_SECONDS and not (due and tried < d):
                continue
            try:
                last = newest(self.gh, issue, heading, (d - spec[1]) if spec else now - max_age, self.owner)
            except Exception as err:  # noqa: BLE001 - not known this time: nothing new, nothing cleared
                self.j.audit("sentinel", "SENTINEL_READ_FAILED", name=name, error=type(err).__name__)
                failed.append(DUE_SOURCE if spec else SOURCE)
                state[name] = dict(old, at=good, tried=now)
                changed = True
                continue
            rec = {"silent": last is None, "last": last, "at": now, "tried": now}
            if spec and last is None:                # 0.9.71: the episode's first missed deadline is kept
                since = old.get("missed_since") if old.get("silent") else None
                rec["missed_since"] = float(since) if isinstance(since, (int, float)) and since <= d else d
            state[name] = rec
            changed = True
        if changed:
            self.j.save_doc(DOC, {"at": now, "state": state})
        out = []
        for name, issue, heading, max_age, what in self.watched:
            rec = state.get(name)
            if not (isinstance(rec, dict) and rec.get("silent")):
                continue
            spec = self.deadlines.get(name)
            if spec:
                d = deadline(now, spec[0])
                since = rec.get("missed_since")
                since = float(since) if isinstance(since, (int, float)) and since <= d else d
                nights = int((d - since) // DAY) + 1
                out.append(due_finding(name, issue, heading, what, spec[2], d, since - spec[1], nights))
            else:
                out.append(finding(name, issue, heading, max_age, what, now, rec.get("last")))
        return out
