"""0.9.78 What a read-only session can read back from ``sensor.house_brain_maintenance_status`` (MB-FABRIC-47, -187).

Two facts that until 0.9.77 lived only in this App's private audit file or in a log the owner had to open:

* **the log-key move** (0.9.74, ``hbm/logkeys.py``): how many open problems and how many entries in the other lists were
  moved to their stable key since 0.9.74, how many log lines the key memory holds and when the last move was. The
  moves before 0.9.78 are counted once from the audit file (``LOG_KEYS_MIGRATED``), so the 2026-12-20 move shows too;
* **the Inventory Scout's last run**: pass or fail, how many Apps it listed, its own reason code and the time, for a
  run this App started and for one started by hand (read from the Scout's own log, at most once an hour).

Counts, times and reason codes only: never a log message, a key, an App name or an address. What is not known is None,
never 0 or an old guess. Read-only towards Home Assistant; writes only two small files of this App's own.
``CONTROL_AUTHORITY=NONE``. $0.
"""
from __future__ import annotations

import json
import re
import time

from . import logkeys as LK, logwindow as LW

LOG_DOC = "log_key_moves"
SCOUT_DOC = "scout_last"
LOG_EVENT = "LOG_KEYS_MIGRATED"
LOG_ATTRS = ("log_moves_open", "log_moves_other", "log_lines_known", "log_moves_last")
SCOUT_ATTRS = ("scout_last_result", "scout_last_count", "scout_last_reason", "scout_last_at")
ATTRS = LOG_ATTRS + SCOUT_ATTRS
SCOUT_READ_EVERY = 3600.0
SCOUT_LOG_LINES = 200
CLOCK_SLACK = 300.0                     # a log time further ahead than this is a wrong clock, not a run
MAX_COUNT = 10**9
RE_REASON = re.compile(r"^[A-Za-z0-9_]{1,80}$")
RE_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _count(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and 0 <= v < MAX_COUNT else None


def _time(v) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 4e9 else None


def iso(ts) -> str | None:
    t = _time(ts)
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t)) if t is not None else None


# -- the log-key move --------------------------------------------------------------------------------------------------
def _moves(raw) -> dict | None:
    """The stored counts, or None when there are none yet or the file is not what this App wrote."""
    if not isinstance(raw, dict) or _count(raw.get("open")) is None or _count(raw.get("other")) is None:
        return None
    last = raw.get("last")
    return {"open": raw["open"], "other": raw["other"],
            "last": last if isinstance(last, str) and RE_TS.fullmatch(last) else None}


def moves_from_audit(path: str) -> dict | None:
    """Every ``LOG_KEYS_MIGRATED`` line of the audit file, added up. No file yet: nothing was ever moved. A file that
    cannot be read gives None (not known), and it is tried again on the next check."""
    out = {"open": 0, "other": 0, "last": None}
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if LOG_EVENT not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict) or rec.get("event") != LOG_EVENT:
                    continue
                out["open"] += _count(rec.get("open")) or 0
                out["other"] += _count(rec.get("other")) or 0
                ts = rec.get("ts")
                if isinstance(ts, str) and RE_TS.fullmatch(ts):
                    out["last"] = ts if out["last"] is None else max(out["last"], ts)
    except FileNotFoundError:
        return out
    except OSError:
        return None
    return out


def _load_moves(journal) -> tuple[dict | None, bool]:
    """(the counts, read from the audit file just now)."""
    kept = _moves(journal.load_doc(LOG_DOC, None))
    if kept is not None:
        return kept, False
    fresh = moves_from_audit(journal.audit_path)
    if fresh is not None:
        journal.save_doc(LOG_DOC, fresh)
    return fresh, True


def note_moves(journal, moved: int, others: int, now: float) -> None:
    """One move, called right after its audit line was written (so a first count from the audit has it already)."""
    doc, fresh = _load_moves(journal)
    if doc is None or fresh:
        return
    journal.save_doc(LOG_DOC, {"open": doc["open"] + (_count(moved) or 0), "other": doc["other"] + (_count(others) or 0),
                               "last": iso(now)})


def log_attrs(journal, key_doc) -> dict:
    doc, _ = _load_moves(journal)
    if key_doc is None:                 # no problem check has run since this App started: what it kept
        key_doc = journal.load_doc(LK.DOC, None)
    rows = key_doc.get("rows") if isinstance(key_doc, dict) else None
    return {"log_moves_open": doc["open"] if doc else None, "log_moves_other": doc["other"] if doc else None,
            "log_lines_known": len(rows) if isinstance(rows, dict) else None, "log_moves_last": doc["last"] if doc else None}


# -- the Inventory Scout's last run ------------------------------------------------------------------------------------
def _run(raw) -> dict | None:
    if not isinstance(raw, dict) or raw.get("result") not in ("pass", "failed") or _time(raw.get("at")) is None:
        return None
    reason = raw.get("reason")
    passed = raw["result"] == "pass"
    return {"result": raw["result"], "count": _count(raw.get("count")) if passed else None, "at": float(raw["at"]),
            "reason": None if passed else reason if isinstance(reason, str) and RE_REASON.fullmatch(reason) else "unparsed_result"}


def note_scout(journal, result: str, count, reason, at: float) -> bool:
    """Keep this run when it is newer than the one kept (a kept time in the future came from a wrong clock and gives
    way). True when it was kept. Never raises: this is a note about a run, it must not change the run's own result."""
    new = _run({"result": result, "count": count, "reason": reason, "at": at})
    try:
        old = _run(journal.load_doc(SCOUT_DOC, None))
        if new is None or (old is not None and new["at"] <= old["at"] <= time.time() + CLOCK_SLACK):
            return False
        journal.save_doc(SCOUT_DOC, new)
    except (OSError, ValueError):
        return False
    return True


def scout_run_from_log(log: str, parse, now: float) -> dict | None:
    """The newest result line of the Scout's own log with its time, or None. ``parse`` is ``jobs.parse_scout_result``
    (one text -> outcome and safe facts), so a run reads the same whoever started it."""
    best = None
    for raw in str(log or "").splitlines():
        m = LW.RE_ENTRY.match(raw)
        at = LW._ts(m.group(1)) if m else None
        if at is None or at > now + CLOCK_SLACK:
            continue
        outcome, facts = parse(m.group(2))
        if outcome != "none" and (best is None or at >= best["at"]):
            best = {"result": outcome, "count": facts.get("app_count"), "reason": facts.get("scout_reason"), "at": at}
    return _run(best)


def scout_attrs(journal) -> dict:
    doc = _run(journal.load_doc(SCOUT_DOC, None))
    if doc is None:
        return dict.fromkeys(SCOUT_ATTRS)
    return {"scout_last_result": doc["result"], "scout_last_count": doc["count"], "scout_last_reason": doc["reason"],
            "scout_last_at": iso(doc["at"])}
