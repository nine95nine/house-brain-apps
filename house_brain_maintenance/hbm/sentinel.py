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
"""
from __future__ import annotations

import calendar
import time

from . import issues as I

SOURCE = "sentinel"
CODE = "SENTINEL_SILENT"
DOC = "sentinel"
CHECK_SECONDS = 3600.0
MAX_PAGES = 3
HEAD_LINES = 3
# (name, issue, heading the report starts with, allowed age in seconds, what it is in plain words)
WATCHED = (
    ("nightly-suite", 454, "### Nightly main suite sentinel", 30 * 3600.0, "nightly main test suite report"),
    ("sense-audit", 1261, "**Weekly Sense audit", 8 * 86400.0, "weekly Sense audit"),
)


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


def newest(gh, issue: int, heading: str, since: float) -> float | None:
    """Creation time of the newest comment created after ``since`` that starts with ``heading``; None when none.
    A read error is raised to the caller (the check is then "not known")."""
    best = None
    for page in range(1, MAX_PAGES + 1):
        comments = gh.issue_comments(int(issue), _iso(since), page)
        for c in comments:
            if not isinstance(c, dict) or not starts_with(c.get("body"), heading):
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


class SentinelWatch:
    def __init__(self, gh, journal, clock=time.time, watched=WATCHED) -> None:
        self.gh, self.j, self.clock, self.watched = gh, journal, clock, tuple(watched)

    def findings(self, now: float, failed: list[str]) -> list[I.Finding]:
        """Problems for silent reports. Read at most once an hour; between reads the last result stands."""
        doc = self.j.load_doc(DOC, {})
        doc = doc if isinstance(doc, dict) else {}
        state = doc.get("state") if isinstance(doc.get("state"), dict) else {}
        if now - float(doc.get("at") or 0) >= CHECK_SECONDS:
            fresh, ok = {}, True
            for name, issue, heading, max_age, _ in self.watched:
                try:
                    last = newest(self.gh, issue, heading, now - max_age)
                except Exception as err:  # noqa: BLE001 - not known this time: nothing new, nothing cleared
                    self.j.audit("sentinel", "SENTINEL_READ_FAILED", name=name, error=type(err).__name__)
                    ok = False
                    break
                fresh[name] = {"silent": last is None, "last": last}
            if not ok:
                failed.append(SOURCE)
                return []
            state = fresh
            self.j.save_doc(DOC, {"at": now, "state": state})
        out = []
        for name, issue, heading, max_age, what in self.watched:
            rec = state.get(name)
            if isinstance(rec, dict) and rec.get("silent"):
                out.append(finding(name, issue, heading, max_age, what, now, rec.get("last")))
        return out
