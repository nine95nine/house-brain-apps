"""0.9.75 (MB-FABRIC-131): a damaged history database is an urgent problem the first time Home Assistant says so.

Live finding 2026-12-21/22: after a Pi power cycle Home Assistant's recorder found ``home-assistant_v2.db`` damaged,
renamed it ``home-assistant_v2.db.corrupt.<time>`` and started an empty database. History and energy totals from before
then were missing from Home Assistant. Maintenance listed the two recorder log errors (keys ``md35de43d3d`` and
``m72ea5be0d2``) as ordinary one-off warnings, an AI review called them WATCH, and the owner heard about it five hours
later from another chat.

Now those recorder messages are matched by their logger and their message format (Home Assistant 2026.12.2 source,
``components/recorder/util.py`` and ``core.py``), never by line number, and become ONE problem per episode:

* ``recorder:set_aside:<id>`` "Home Assistant set the history database aside" (any of: "corrupt or malformed",
  "will rename the corrupt database file", "Unrecoverable sqlite3 database corruption detected"; Core always renames
  the file after each of them), and
* ``recorder:stopped:<id>`` "Home Assistant stopped recording history" (the backlog queue reached its limit; the
  recorder stops until Core restarts; Core's own words name a damaged database as one cause).

Each is CRITICAL, alerted at first sight (no second poll), pushed once (never repeated, never "a week open" again),
and no review can lower it (``LOCKED_PREFIXES``: the problem review keeps only FIX_NOW and OWNER_ACTION for it, no rule
speaks about it and the free lane never drafts it). The log rows themselves no longer become "Error from Recorder"
warnings. The episode is remembered in this App's own ``recorder_db`` doc, so the problem stays listed after a Core
restart empties the system log, for ``HOLD_SECONDS`` after the message was last seen, and then leaves without saying
"fixed" (the lost history is not back; recovery is tracked on the tracking issue). A new damaged file (a new set-aside
name, or the rename counted again in the same Core run) is a new episode with its own push.

Pure functions plus one small doc. Read-only towards Home Assistant; deletes nothing. ``CONTROL_AUTHORITY=NONE``. $0.
"""
from __future__ import annotations

import hashlib
import re
import time
from datetime import datetime, timezone

DOC = "recorder_db"
SOURCE = "recorder"
KEY_PREFIX = "recorder:"
LOCKED_PREFIXES = (KEY_PREFIX,)          # problems.py, rules.py and freelane.py: no review may lower these
SET_ASIDE, STOPPED = "set_aside", "stopped"
# The fixed review stored for every locked problem (``ProblemReviews.rule``): it counts as reviewed, so the review queue
# does not ask the AIs for a verdict they may not give and the reviewer watchdog does not wait on one.
RULE_ID = "RDB"
RULE_SUMMARY = ("Home Assistant's history database: keep the set-aside file and every backup from before it; "
                "recovery is tracked on this issue.")
RULE_STEPS = ("Do not delete home-assistant_v2.db.corrupt.* or any backup from before the set-aside time.",
              "Recover the lost history from the set-aside file or a backup (tools/history_recovery).")
KINDS = (SET_ASIDE, STOPPED)
LOGGER = "homeassistant.components.recorder"
HOLD_SECONDS = 3 * 86400                 # listed this long after the message was last seen (under the 7-day escalation)
MAX_EPISODES = 50                        # newest kept; each episode is also an audit line (RECORDER_DB_EPISODE)
ID_CHARS = 10
ADOPT_SECONDS = 3600                     # a nameless "corrupt" episode takes the rename seen within this long
ASIDE_CHARS = 120

# (kind, part, format). The formats are the recorder's own, read from the Home Assistant 2026.12.2 source:
# components/recorder/util.py validate_sqlite_database / move_away_broken_database, core.py _handle_database_error /
# _async_check_queue. A message matches when the logger is the recorder's (or one of its modules) and the whole
# message fits the format, so a moved line, another database path or another Core build of the same text still match.
FORMATS = (
    (SET_ASIDE, "malformed", "The database at %s is corrupt or malformed"),
    (SET_ASIDE, "rename", "The system will rename the corrupt database file %s to %s in order to allow startup to "
                          "proceed"),
    (SET_ASIDE, "unrecoverable", "Unrecoverable sqlite3 database corruption detected: %s"),
    (STOPPED, "backlog", "The recorder backlog queue reached the maximum size of %s events; usually, the system is CPU "
                         "bound, I/O bound, or the database is corrupt due to a disk problem; The recorder will stop "
                         "recording events to avoid running out of memory"),
)


def _rx(fmt: str) -> re.Pattern:
    parts = fmt.split("%s")
    return re.compile("(.+?)".join(re.escape(p) for p in parts), re.DOTALL)


_FORMATS = tuple((kind, part, _rx(fmt)) for kind, part, fmt in FORMATS)
RE_ISO = re.compile(r"\.corrupt\.(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:\d{2}|Z)?)$")
RE_ASIDE_SAFE = re.compile(r"[^A-Za-z0-9_.:+-]")


def recorder_logger(name) -> bool:
    name = str(name or "")
    return name == LOGGER or name.startswith(LOGGER + ".")


def match(row: dict) -> tuple[str, str, re.Match] | None:
    """(kind, part, match) for a recorder database message, else None. Only the logger and the message are read."""
    if not isinstance(row, dict) or not recorder_logger(row.get("name")):
        return None
    msg = row.get("message")
    text = msg[0] if isinstance(msg, list) and msg else msg
    if not isinstance(text, str):
        return None
    text = text.strip()
    for kind, part, rx in _FORMATS:
        m = rx.fullmatch(text)
        if m:
            return kind, part, m
    return None


def split(rows: list) -> tuple[list[dict], list[tuple[dict, str, str, re.Match]]]:
    """(the other log rows, the recorder database rows with their kind, part and match)."""
    other, hits = [], []
    for row in rows or []:
        hit = match(row)
        if hit is None:
            other.append(row)
        else:
            hits.append((row, *hit))
    return other, hits


def aside_name(m: re.Match, part: str) -> str:
    """The set-aside file's name (no folder) from the rename message, else ""."""
    if part != "rename" or m.lastindex is None or m.lastindex < 2:
        return ""
    name = m.group(2).strip().replace("\\", "/").rsplit("/", 1)[-1]
    return RE_ASIDE_SAFE.sub("_", name)[:ASIDE_CHARS]


def aside_time(aside: str) -> float | None:
    """When Core set the file aside, from the name's ``.corrupt.<UTC time>`` (None when not readable)."""
    m = RE_ISO.search(aside or "")
    if not m:
        return None
    raw = m.group(1).replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).timestamp()


def _count(row: dict) -> int:
    c = row.get("count")
    return c if isinstance(c, int) and not isinstance(c, bool) and c > 0 else 1


def _new_id(kind: str, seed: str) -> str:
    return hashlib.sha256(f"{kind}\x1f{seed}".encode("utf-8")).hexdigest()[:ID_CHARS]


def load(doc) -> dict:
    doc = doc if isinstance(doc, dict) else {}
    eps = [e for e in (doc.get("episodes") or []) if isinstance(e, dict) and e.get("kind") in KINDS
           and isinstance(e.get("id"), str)]
    return {"episodes": eps[-MAX_EPISODES:]}


def note(doc: dict, hits: list, now: float) -> list[dict]:
    """Record what the recorder rows read now say. Returns the episodes that are new this time.

    * A rename message names the set-aside file: a name not seen before is a new episode, unless the open episode
      (seen within ``HOLD_SECONDS``) has no name yet (its "corrupt or malformed" line came first); the same name with a
      higher count than recorded means Core set a file aside again in the same run (its row keeps the first name).
    * Lines without a name join the newest open episode of their kind, else start one.
    """
    eps = doc.setdefault("episodes", [])
    new: list[dict] = []

    def open_of(kind: str) -> dict | None:
        for e in reversed(eps):
            if e.get("kind") == kind and now - float(e.get("last_seen") or 0) <= HOLD_SECONDS:
                return e
        return None

    def start(kind: str, aside: str, seed: str) -> dict:
        e = {"id": _new_id(kind, seed), "kind": kind, "first": now, "last_seen": now, "parts": [], "aside": aside,
             "renames": 0, "at": aside_time(aside)}
        eps.append(e)
        new.append(e)
        return e

    # names first, so a "malformed" line read in the same check joins the rename's episode
    order = sorted(hits, key=lambda h: 0 if h[2] == "rename" else 1)
    for row, kind, part, m in order:
        if kind == SET_ASIDE and part == "rename":
            aside, count = aside_name(m, part), _count(row)
            known = next((e for e in reversed(eps) if e.get("kind") == SET_ASIDE and aside and e.get("aside") == aside),
                         None)
            if known is not None:
                prior = int(known.get("renames") or 0)
                ep = start(kind, aside, f"{aside}#{count}") if 0 < prior < count else known   # set aside again
            else:
                cur = open_of(kind)
                if cur is not None and not cur.get("aside") and now - float(cur.get("first") or 0) <= ADOPT_SECONDS:
                    ep = cur                                           # its "corrupt" line came first: name it
                else:
                    ep = start(kind, aside, aside or f"{now}")
                ep["aside"] = aside
                ep["at"] = aside_time(aside)
            ep["renames"] = max(int(ep.get("renames") or 0), count)
        else:
            ep = open_of(kind) or start(kind, "", f"{kind}:{now}")
        ep["last_seen"] = now
        if part not in ep["parts"]:
            ep["parts"].append(part)
    if len(eps) > MAX_EPISODES:
        del eps[:len(eps) - MAX_EPISODES]
    return new


def key_of(e: dict) -> str:
    return f"{KEY_PREFIX}{e['kind']}:{e['id']}"


def open_episodes(doc: dict, now: float) -> list[dict]:
    return [e for e in doc.get("episodes") or [] if now - float(e.get("last_seen") or 0) <= HOLD_SECONDS]


def _when(t: float | None, localtime) -> str:
    if not t:
        return ""
    lt = localtime(t)
    hour = lt.tm_hour % 12 or 12
    return f"{hour}:{lt.tm_min:02d} {'AM' if lt.tm_hour < 12 else 'PM'} on {time.strftime('%b', lt)} {lt.tm_mday}"


def findings(doc: dict, now: float, localtime=time.localtime) -> list:
    """One CRITICAL finding per open episode (``issues.Finding``)."""
    from . import issues as I
    out = []
    for e in open_episodes(doc, now):
        kind = e["kind"]
        when = _when(e.get("at") or e.get("first"), localtime)
        exact = bool(e.get("at"))
        aside = str(e.get("aside") or "")
        facts = {"episode": e["id"], "parts": list(e.get("parts") or [])[:4], "aside": aside,
                 "at": e.get("at"), "first_seen": e.get("first"), "kind": kind}
        if kind == SET_ASIDE:
            stamp = (f"at {when}" if exact else f"(I noticed it at {when})") if when else ""
            happened = (f"Home Assistant found its history database damaged {stamp} and started a new, empty one. "
                        "History and energy totals from before then are missing from Home Assistant.").replace("  ", " ")
            kept = f"renamed the damaged file to {aside} and kept it" if aside else "renamed the damaged file and kept it"
            done = f"Nothing was deleted: Home Assistant {kept}. I posted the details on the GitHub tracking issue."
            todo = ("Do not delete the set-aside file or any backup from before then: they hold the lost history.",
                    "Recovery is tracked on the GitHub tracking issue; nothing else is needed from you now.")
            if_ignored = ("Nothing breaks: Home Assistant records into the new database. The old history stays missing "
                          "until it is put back from the set-aside file or a backup.")
            title = "Home Assistant set the history database aside"
            detail = (happened,
                      "Home Assistant's recorder said: " + ", ".join(e.get("parts") or [])
                      + (f"; set-aside file {aside}" if aside else "; set-aside file name not seen"),
                      "Matched by the recorder's own message wording (Home Assistant 2026.12.2), not by line.")
        else:
            stamp = f"(I noticed it at {when})" if when else ""
            happened = (f"Home Assistant stopped recording history {stamp}: its recorder queue was full. Nothing new is "
                        "kept in history or the energy totals until Home Assistant restarts.").replace("  ", " ")
            done = "Nothing yet: I only noticed it. I posted the details on the GitHub tracking issue."
            todo = ("Restart Home Assistant when convenient (Settings -> System -> power icon -> Restart Home "
                    "Assistant); do not delete the history database or backups.",
                    "Recovery is tracked on the GitHub tracking issue.")
            if_ignored = ("History and energy totals stay missing from now until Home Assistant restarts. Core names a "
                          "slow or full disk, or a damaged database, as the usual causes.")
            title = "Home Assistant stopped recording history"
            detail = (happened, "Home Assistant's recorder said its backlog queue reached the maximum size and it "
                                "stopped recording events.",
                      "Matched by the recorder's own message wording (Home Assistant 2026.12.2), not by line.")
        out.append(I.Finding(key_of(e), SOURCE, I.CRITICAL, title, detail=detail, steps=todo, link=None,
                             announce_clear=False, facts=facts, done=done, todo=todo, if_ignored=if_ignored))
    return out


def mark_alerted(doc: dict, key: str) -> None:
    for e in doc.get("episodes") or []:
        if key_of(e) == key:
            e["alerted"] = True


def locked(key) -> bool:
    return str(key or "").startswith(LOCKED_PREFIXES)
