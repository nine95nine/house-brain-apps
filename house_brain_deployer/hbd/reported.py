"""0.3.76 (MB-FABRIC-121): was this request's result already posted? The Deployer's own results as a second history.

A power cut can roll the Deployer's local history back past work it finished (2026-12-21). Then a request id it does
not know is still on the branch, and the owner would be asked again for something already done. Before anything is
asked for an unknown id, the Deployer reads its OWN result comments on that request's tracking issue.

It can only make the Deployer ask less, never do more:
* only a comment posted by this Deployer's own GitHub App counts (GitHub's own author fields: a Bot, the App's bot
  name and the App's number) and only when it was never edited; text is never identity;
* only the fixed first lines of a real (not practice mode) result are read, never the free text under them;
* a read failure, the page limit, no App sign-in or no tracking issue answer "not known": the owner is asked as today.

0.3.77 (MB-FABRIC-236): what the found result means. One change can have more than one result: its own, those of a
re-ask of it ("Re-ask of" line) and those of its Undo. They are read together, in the order GitHub gives them:
* "timed out" counts only when nothing else was ever posted for that change; then it is asked as before. Any other
  result wins over it, so a missed ask that "Try again" settled later is never asked, or installed, a second time;
* a result that froze the Deployer freezes it again, unless a later result of another id of the same change proves
  that the freeze was lifted since (nothing runs while it is frozen);
* a read that stops half way after a "timed out" is not an answer: nothing is asked, and it is read again.
"""
from __future__ import annotations

import calendar
import re
import time
from dataclasses import dataclass, field

from .engine import FAILED_MANUAL, TIMED_OUT
from .undo import SUFFIX

PAGE_SIZE = 100
MAX_PAGES = 5
MARGIN_S = 2 * 86400            # start reading this long before the date in the request id
UNDATED_S = 30 * 86400          # an id without a date
RE_DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})-")
_HEAD = (r"### House Brain Deployer result\r?\n\r?\n- \*\*Request:\*\* `([^`\r\n]{1,120})`\r?\n"
         r"- \*\*Outcome:\*\* `([A-Z][A-Z0-9_]{1,59})`[ ]*")
RE_RESULT = re.compile(_HEAD + r"(?:\r?\n|$)")
RE_REASK_OF = re.compile(_HEAD + r"\r?\n- \*\*Deployer:\*\* `[^`\r\n]{1,20}`\r?\n"
                                 r"- \*\*Re-ask of:\*\* `([^`\r\n]{1,120})` ")


@dataclass(frozen=True)
class Reported:
    outcome: str
    at: str                      # the comment's own time, as GitHub gives it
    by: str = field(default="", compare=False)          # the id that result belongs to: the change's, a re-ask's or its Undo's
    frozen_by: str = field(default="", compare=False)   # the id whose result froze the Deployer, when nothing ran after it
    complete: bool = field(default=True, compare=False)  # every page was read

    @property
    def missed(self) -> bool:
        """Certainly only a missed ask: nothing was changed and nothing was decided. The request is asked as before.
        A missed question of an Undo is not one: an Undo exists only for a change that was installed."""
        return self.complete and self.outcome == TIMED_OUT and not self.by.endswith(SUFFIX)


class Unsure(Exception):
    """Only a missed ask was read before the reading failed; a later result may exist. Not an answer."""


def since(request_id: str, now: float) -> str:
    """The start of the period to read, from the date in the id (never in the future), else UNDATED_S back."""
    start = now - UNDATED_S
    match = RE_DATED.match(request_id)
    if match:
        try:
            start = min(calendar.timegm(time.strptime(match.group(1), "%Y-%m-%d")), now) - MARGIN_S
        except (ValueError, OverflowError):
            pass
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(max(0, start)))


def own_comment(comment: object, slug: str, app_id: int) -> bool:
    """Posted by this Deployer's own GitHub App, and not edited since. Every field comes from GitHub, none from text."""
    if not isinstance(comment, dict) or not slug or not isinstance(app_id, int) or isinstance(app_id, bool):
        return False
    user, app = comment.get("user"), comment.get("performed_via_github_app")
    if not isinstance(user, dict) or not isinstance(app, dict):
        return False
    created = comment.get("created_at")
    return (user.get("type") == "Bot" and user.get("login") == f"{slug}[bot]"
            and app.get("id") == app_id and app.get("slug") == slug
            and isinstance(created, str) and bool(created) and comment.get("updated_at") == created)


def result_of(comment: dict) -> tuple[str, str] | None:
    """(request id, outcome) from the fixed first lines of a result comment, else None. A practice-mode result has
    "(dry-run mode)" after the outcome and so never matches."""
    body = comment.get("body")
    match = RE_RESULT.match(body) if isinstance(body, str) else None
    return (match.group(1), match.group(2)) if match else None


def reask_of(comment: dict) -> str:
    """The original a re-ask's result names, from the fixed fourth and fifth line only; else empty."""
    body = comment.get("body")
    match = RE_REASK_OF.match(body) if isinstance(body, str) else None
    return match.group(3) if match else ""


class _Story:
    """All results of one change, fed oldest first."""

    def __init__(self, request_id: str) -> None:
        self.ids = {request_id}
        self.missed: Reported | None = None
        self.settled: Reported | None = None
        self.frozen_by = ""

    def add(self, comment: dict) -> None:
        got = result_of(comment)
        if got is None:
            return
        rid, outcome = got
        if not {rid, rid.removesuffix(SUFFIX), reask_of(comment)} & self.ids:
            return
        self.ids.add(rid)
        row = Reported(outcome, str(comment["created_at"])[:25], rid)
        if outcome == TIMED_OUT:
            self.missed = row
        else:
            self.settled = row
        if outcome == FAILED_MANUAL:
            self.frozen_by = rid
        elif rid != self.frozen_by:
            self.frozen_by = ""

    def answer(self, complete: bool) -> Reported | None:
        row = self.settled or self.missed
        return None if row is None else Reported(row.outcome, row.at, row.by, self.frozen_by, complete)


def find(gh, issue: int | None, request_id: str, now: float | None = None) -> tuple[bool, Reported | None]:
    """(known, result). ``known`` is False when the answer is not certain; the caller then asks as before.
    Raises what ``gh`` raises on a failed read that found nothing, and ``Unsure`` when it found only a missed ask."""
    identity = gh.app_identity()
    if issue is None or identity is None:
        return False, None
    slug, app_id = identity
    start = since(request_id, time.time() if now is None else now)
    story = _Story(request_id)
    for page in range(1, MAX_PAGES + 1):
        try:
            comments = gh.issue_comments(issue, since=start, page=page, per_page=PAGE_SIZE)
        except Exception as err:  # noqa: BLE001 - what was read so far decides
            partial = story.answer(False)
            if partial is None:
                raise
            if story.settled is None:
                raise Unsure("read stopped after a missed ask") from err
            return True, partial
        for comment in comments:
            if own_comment(comment, slug, app_id):
                story.add(comment)
        if len(comments) < PAGE_SIZE:
            return True, story.answer(True)
    found = story.answer(False)
    return found is not None, found
