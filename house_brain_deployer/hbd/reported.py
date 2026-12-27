"""0.3.76 (MB-FABRIC-121): was this request's result already posted? The Deployer's own results as a second history.

A power cut can roll the Deployer's local history back past work it finished (2026-12-21). Then a request id it does
not know is still on the branch, and the owner would be asked again for something already done. Before anything is
asked for an unknown id, the Deployer reads its OWN result comments on that request's tracking issue.

It can only make the Deployer ask less, never do more:
* only a comment posted by this Deployer's own GitHub App counts (GitHub's own author fields: a Bot, the App's bot
  name and the App's number) and only when it was never edited; text is never identity;
* only the fixed first lines of a real (not practice mode) result are read, never the free text under them;
* a read failure, the page limit, no App sign-in or no tracking issue answer "not known": the owner is asked as today.
"""
from __future__ import annotations

import calendar
import re
import time
from dataclasses import dataclass

PAGE_SIZE = 100
MAX_PAGES = 5
MARGIN_S = 2 * 86400            # start reading this long before the date in the request id
UNDATED_S = 30 * 86400          # an id without a date
RE_DATED = re.compile(r"^(\d{4}-\d{2}-\d{2})-")
RE_RESULT = re.compile(r"### House Brain Deployer result\r?\n\r?\n- \*\*Request:\*\* `([^`\r\n]{1,120})`\r?\n"
                       r"- \*\*Outcome:\*\* `([A-Z][A-Z0-9_]{1,59})`[ ]*(?:\r?\n|$)")


@dataclass(frozen=True)
class Reported:
    outcome: str
    at: str                      # the comment's own time, as GitHub gives it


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


def find(gh, issue: int | None, request_id: str, now: float | None = None) -> tuple[bool, Reported | None]:
    """(known, result). ``known`` is False when the answer is not certain; the caller then asks as before.
    The newest matching result wins. Raises what ``gh`` raises on a failed read."""
    identity = gh.app_identity()
    if issue is None or identity is None:
        return False, None
    slug, app_id = identity
    start = since(request_id, time.time() if now is None else now)
    found: Reported | None = None
    for page in range(1, MAX_PAGES + 1):
        comments = gh.issue_comments(issue, since=start, page=page, per_page=PAGE_SIZE)
        for comment in comments:
            if own_comment(comment, slug, app_id) and (result_of(comment) or ("", ""))[0] == request_id:
                found = Reported(result_of(comment)[1], str(comment["created_at"])[:25])
        if len(comments) < PAGE_SIZE:
            return True, found
    return found is not None, found
