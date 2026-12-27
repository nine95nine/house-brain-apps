"""0.9.64 (deep-dive R1 slice S2, "decide in one sitting"): the noon summary as the one daily "decide these" push.

Pure text helpers (no I/O) used by ``watch.Watcher._maybe_summary`` and the weekly health score:

* ``decision_lines``: what waits on the Maintenance page ("Needs your decision"), one line each, with the AI
  verdict when there is one. The page is where the owner decides; this only names the items.
* ``ask_line``: the S2 measures (R1 §5.6): phone asks in 24 hours, page decisions in 7 days with their median wait,
  items waiting and the oldest one's wait. Read from the App's own audit and page list ($0, no new call).
* ``known_line``: problems the owner marked "Known, leave it" and until when.
* ``waiting_part``: the second number of the two-part health score ("waiting on you").

Nothing here decides, approves or switches anything (``CONTROL_AUTHORITY=NONE``).
"""
from __future__ import annotations

import time

from . import issues as I

MAX_LINES = 6
TITLE_CHARS = 90
PREFIX = "Maintenance: "


def _title(text) -> str:
    t = I.scrub_message(str(text or ""), 200).strip()
    if t.startswith(PREFIX):
        t = t[len(PREFIX):]
    return t[:TITLE_CHARS] or "an item"


def decision_lines(items: list[dict] | None, limit: int = MAX_LINES) -> tuple[int, list[str]]:
    """(how many wait, up to ``limit`` lines). An item the owner already decided (waiting to run) is not listed, nor
    (0.9.79, MB-FABRIC-254) one that needs no answer: the weekly update ask and the updates on its list."""
    rows = [r for r in (items or []) if isinstance(r, dict) and not r.get("decision")]
    rows = [r for r in rows if not r.get("no_answer")]
    lines = []
    for r in rows[:limit]:
        verdict = str(r.get("ai_verdict") or "").strip()
        lines.append(f"Decide: {_title(r.get('title'))}" + (f" (AI review: {I.scrub_message(verdict, 20)})" if verdict else ""))
    if len(rows) > limit:
        lines.append(f"and {len(rows) - limit} more on the Maintenance page")
    return len(rows), lines


def ask_line(stats: dict | None) -> str:
    """One plain line with the S2 measures; "" when nothing is known."""
    if not isinstance(stats, dict):
        return ""
    parts = []
    pushes = stats.get("pushes_24h")
    if isinstance(pushes, int):
        parts.append(f"{pushes} phone ask{'s' if pushes != 1 else ''} in 24 h")
    decided = stats.get("decided_7d")
    if isinstance(decided, int):
        median = stats.get("median_wait_h")
        parts.append(f"{decided} decided on the page in 7 days"
                     + (f" (median wait {median:g} h)" if isinstance(median, (int, float)) else ""))
    waiting = stats.get("waiting")
    if isinstance(waiting, int):
        oldest = stats.get("oldest_h")
        parts.append(f"{waiting} waiting" + (f", oldest {oldest:g} h" if isinstance(oldest, (int, float)) and waiting
                                             else ""))
    return ("Asks: " + "; ".join(parts)) if parts else ""


def known_line(known: dict | None, titles: dict | None = None) -> str:
    """Problems marked "Known, leave it" (left out of this summary and the score) and when each comes back."""
    if not known:
        return ""
    titles = titles or {}
    shown = []
    for key, until in sorted(known.items(), key=lambda kv: kv[1])[:4]:
        day = time.strftime("%Y-%m-%d", time.localtime(float(until)))
        shown.append(f"{_title(titles.get(key) or key)} (until {day})")
    more = f" and {len(known) - 4} more" if len(known) > 4 else ""
    return f"Known, leave it ({len(known)}): " + "; ".join(shown) + more


def waiting_part(stats: dict | None) -> str:
    """The health score's second number: decisions waiting on the owner and the oldest one's age in days."""
    if not isinstance(stats, dict) or not isinstance(stats.get("waiting"), int):
        return "Waiting on you: not known"
    waiting = stats["waiting"]
    oldest = stats.get("oldest_h")
    days = f", oldest {float(oldest) / 24.0:.1f} days" if waiting and isinstance(oldest, (int, float)) else ""
    return f"Waiting on you: {waiting} decision{'s' if waiting != 1 else ''}{days}"


def without_known(open_recs: dict, known: dict | None) -> dict:
    """The open problems the house score counts: every one except those marked "Known, leave it"."""
    known = known or {}
    return {k: v for k, v in (open_recs or {}).items() if k not in known}
