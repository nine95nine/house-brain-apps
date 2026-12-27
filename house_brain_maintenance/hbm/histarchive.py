"""0.9.54 HISTORY_ARCHIVE: keep every day of history, compressed, for the House Brain AIs (history archive proposal
R1, ``docs/architecture/HOUSE_BRAIN_HISTORY_ARCHIVE_PROPOSAL_R1.md``; owner pop-ups 2026-10-24 "Design the compressed
archive" and 2026-11-08 "Build only": "save it somewhere, compress it, so that the AIs can learn from it").

Home Assistant deletes raw history after 40 days (``purge_keep_days``). This job reads whole UTC days through Core's
own read-only WebSocket APIs (the 0.9.27 ``HISTORY_MEASURE`` reader: ``history/history_during_period`` with attributes,
``recorder/statistics_during_period`` for the 5-minute statistics) and writes each day to

    /share/house_brain_history_archive/YYYY/MM/YYYY-MM-DD.jsonl.xz      (xz, Python standard library)
    /share/house_brain_history_archive/YYYY/MM/YYYY-MM-DD.meta.json     (counts, sha256, what was left out)
    /share/house_brain_history_archive/index.json                       (every archived day, newest last)

Day file format (JSON Lines, one object per line):
  line 1: {"schema": "house_brain_history_archive.v1", "day_utc", "window_utc", "start_epoch", "row": [...]}
  then:   {"e": entity_id, "r": [[seconds since window start, state, changed attributes only], ...]}
          (a carried entity, below, also has "carried_from": "YYYY-MM-DD")
  then:   {"st": statistic_id, "p": "5minute", "r": [statistics rows as Core returns them]}
  then:   {"st": statistic_id, "p": "hour", "r": [...]}                (0.9.78; day files before it have none)

Rules:
* Read-only toward Home Assistant; writes only under the archive root.
* A day is written to a temporary name, read back and checked (line count and SHA-256), then renamed. A finished day
  is never overwritten. A day that hits the time cap is discarded and tried again later: never a partial day.
* Privacy: restricted domains (``contracts/house_brain_privacy_data_classes.v1.json`` ``restricted_ha_domains``),
  free-text helpers (``input_text``) and the owner's deny prefixes (read policy) are never read. The archive stays on
  the Pi; nothing is posted anywhere except counts.
* Disk guard: nothing is written while free space under the root is below ``MIN_FREE_BYTES``.
* Only days Core still holds are attempted (the last 39 complete UTC days); older days are reported as gone.

0.9.72 (MB-EXT-18, ``docs/validation/MB_EXT_18_HISTORY_ENTITY_DROP_2026-12-15.md``): Core's purge deletes every state
row older than 40 days, the last one too. An entity whose value has not changed for 40 days therefore has NO row at
all for the day, and it used to vanish from the archive (183 entities on 2026-12-12: unchanged since the Core restart
of 2026-11-01 19:09 UTC). Now:
* **Carry:** an entity with no row for the day that (a) is in the previous day's archive file, (b) has the same state
  in Core now as its last row there, and (c) was last updated in Core before the day began or after it ended, gets
  one row at second 0 with the previous day's state and attributes, marked ``"carried_from"``. Nothing new is
  learned: every value comes from the archive itself; Core's own state only proves nothing changed. An entity never
  archived is never carried. "After it ended" (design review A1): a Core restart writes a fresh row and time for every
  entity, and restarts usually come in the evening, after the UTC day ended and before the night's run; a row
  written during the day would still be in Core (the archive only reads days younger than the purge), so no row
  means no change that day. Those carries are counted apart (``carried_core_updated_after_day``).
* **Flag:** an entity in the previous day's file that is still in Core, has no row, is not carried and was not
  unreadable is an unexplained drop: counted and named in the meta (``gone_since_previous_day``, which also says
  whether Core's states could be read: ``core_states_read``) and named FIRST in the result (A2: the log line is cut
  at 400 characters).

0.9.73 (MB-EXT-18 follow-up F1, ``docs/validation/MB_EXT_18_F1_F2_DESIGN_REVIEW_2026-12-15.md``): ``recent_drops``
reads the newest night's day records back from the archive folder, so an unexplained drop becomes one problem-list
warning (``issues.from_history_drops``) that survives an App restart and clears by itself after the next clean night.
It reads only the archive's own small ``.meta.json`` files (at most ``RECENT_SCAN_DAYS``), again only when
``index.json`` changed.

0.9.78 (MB-FABRIC-132 and the detector half of MB-FABRIC-133): on 2026-12-21 Home Assistant's history database was
replaced at about 23:08Z. The hourly long-term statistics lived only in it, and that day's copy was filed as clean.
* **Hourly statistics** of the day are kept in the same day file (``"p": "hour"``), counted in the meta. Before the
  day is finished they are read back from the file alone and compared with a second read from Core (``hourly_check``);
  a difference is reported, the day is kept.
* **Partial day:** Core answers every full day with each entity's value at 00:00Z. When the earliest row of the whole
  house is more than ``PARTIAL_AFTER`` later, its database began during that day. The meta says so (``partial_day``)
  and one warning is raised. On such a day nothing is carried: "no row" then means "not known", not "unchanged"
  (seen: the copy of 2026-12-21 says a sensor that changed all day was unchanged).

0.9.79 (MB-FABRIC-246, MB-FABRIC-257), what the copy does not know:
* **Left out on purpose:** a sensor on an installed recorder exclude list (``leftout.py``) has no history of its own from
  the list's install on. Its line is marked ``"left_out"`` (list and version) and ``"left_out_from"`` (seconds), the meta
  counts it (``left_out_on_purpose``), and its later absence is explained, not a warning. It is carried only when Core
  says that its value is older than the day: "no row" proves nothing here. The data overrules the list: a row of its
  own later than ``LEFT_OUT_GRACE`` after that time makes it an ordinary sensor, and the result says so.
* **Only a starting value:** a line whose one row is the value from before the day is marked ``"start_only"``. Core does
  not say how old it is.
* **Hole:** more than ``PARTIAL_AFTER`` without one row from the whole house (``holes`` in the meta, to the minute): Home
  Assistant was off, or its database was put back from an older copy. Handled like a partial day.
* ``rebuilt_day`` joins such a day with rows from a backup, for the one-time rebuild of 2026-12-21 (MB-FABRIC-133). This
  App never calls it.
``CONTROL_AUTHORITY=NONE``.
"""
from __future__ import annotations

import calendar
import hashlib
import json
import lzma
import os
import re
import shutil
import time
from datetime import datetime

from . import issues as I, leftout as LO
from .histmeasure import WS_MAX_BYTES, archive_rows, day_window
from .jobs import DONE, FAILED, REFUSED, Result

ARCHIVE_ROOT = "/share/house_brain_history_archive"
SCHEMA = "house_brain_history_archive.v1"
PRESET = 6
MIN_FREE_BYTES = 20 * 1024 ** 3          # stop writing below 20 GB free
KEEP_DAYS = 39                           # Core keeps 40 days; the oldest is already being purged
RESTRICTED_DOMAINS = frozenset({"alarm_control_panel", "camera", "device_tracker", "geo_location", "image", "lock",
                                "person", "zone"})
FREE_TEXT_DOMAINS = frozenset({"input_text"})
DENY_PREFIXES = ("sensor.hb_health_", "binary_sensor.hb_health_")
STAT_PERIOD = "5minute"
HOUR_PERIOD = "hour"                     # 0.9.78: Core keeps these for ever, but only in the one database
STAT_CHUNK = 50
MAX_HOUR_ROWS = 25                       # one day of hourly rows; more means Core answered another question
PARTIAL_AFTER = 3600.0                   # the house's first row this long after 00:00Z: the database began that day
HOLE_MIN_ENTITIES = 100                  # fewer sensors with a row of their own: an hour without one means nothing
LEFT_OUT_GRACE = 900.0                   # the restart that starts a new exclude list
MAX_RANGE_DAYS = 45
MAX_NAMED = 50                           # ids named in the meta per list
RECENT_SCAN_DAYS = KEEP_DAYS + 1         # 0.9.73 F1: day records read back for the newest night (a catch-up night
                                         # writes at most every day Core still holds)
SAME_NIGHT_SECONDS = 12 * 3600           # days written within this of the newest one belong to the same night
DROP_STALE_SECONDS = 48 * 3600           # no night written for this long: the warning is left to the step error
DROP_NAMES_SHOWN = 5
RE_ENTITY_LINE = re.compile(rb'^\{"e":"([a-z0-9_]+\.[A-Za-z0-9_]+)"')
_monotonic = time.monotonic              # tests replace it
_now = time.time


def allowed(entity_id: str) -> bool:
    domain = entity_id.split(".", 1)[0]
    return (domain not in RESTRICTED_DOMAINS and domain not in FREE_TEXT_DOMAINS
            and not entity_id.startswith(DENY_PREFIXES))


def day_paths(root: str, day: str) -> tuple[str, str]:
    folder = os.path.join(root, day[:4], day[5:7])
    return os.path.join(folder, f"{day}.jsonl.xz"), os.path.join(folder, f"{day}.meta.json")


def oldest_available(now: float | None = None) -> str:
    """The oldest UTC day Core can still return in full (today - KEEP_DAYS)."""
    t = (now if now is not None else _now()) - KEEP_DAYS * 86400
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def yesterday(now: float | None = None) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime((now if now is not None else _now()) - 86400))


def days_between(first: str, last: str) -> list[str]:
    a = calendar.timegm(time.strptime(first, "%Y-%m-%d"))
    b = calendar.timegm(time.strptime(last, "%Y-%m-%d"))
    return [time.strftime("%Y-%m-%d", time.gmtime(t)) for t in range(a, b + 1, 86400)]


def previous_day(day: str) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(calendar.timegm(time.strptime(day, "%Y-%m-%d")) - 86400))


def _line(obj) -> bytes:
    return json.dumps(obj, separators=(",", ":"), default=str).encode() + b"\n"


def _epoch(value) -> float | None:
    """An ISO time from Core (``2026-11-01T19:09:03.123+00:00``) as epoch seconds, or None."""
    if not isinstance(value, str) or not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.timestamp() if dt.tzinfo is not None else None


def core_snapshot(ha) -> dict[str, tuple[str | None, float | None]]:
    """(state, last updated epoch) of every allowed entity Core knows right now. Attributes are dropped unread: the
    carry only proves that nothing changed; every value it writes comes from the archive."""
    lease = ha.shared_ws()
    try:
        states = lease.command({"type": "get_states"}, timeout=60)
    finally:
        lease.close()
    out: dict[str, tuple[str | None, float | None]] = {}
    for row in (states if isinstance(states, list) else [])[:20000]:
        if not isinstance(row, dict) or not isinstance(row.get("entity_id"), str) or not allowed(row["entity_id"]):
            continue
        state = row.get("state")
        out[row["entity_id"]] = (None if state is None else str(state),
                                 _epoch(row.get("last_updated")) or _epoch(row.get("last_changed")))
    return out


def previous_entities(root: str, day: str, wanted: set[str] | None = None) -> tuple[set[str], dict[str, list]] | None:
    """The entity ids in the previous day's archive file and, for ids in ``wanted``, their rows. None when the
    previous day is not archived (or its file is damaged: then nothing is carried or flagged)."""
    final, meta_path = day_paths(root, previous_day(day))
    if not (os.path.exists(final) and os.path.exists(meta_path)):
        return None
    ids: set[str] = set()
    rows: dict[str, list] = {}
    try:
        with lzma.open(final, "rb") as fh:
            for raw in fh:
                m = RE_ENTITY_LINE.match(raw)
                if not m:
                    continue
                eid = m.group(1).decode()
                ids.add(eid)
                if wanted and eid in wanted:
                    obj = json.loads(raw)
                    if isinstance(obj.get("r"), list):
                        rows[eid] = obj["r"]
    except (OSError, ValueError, lzma.LZMAError, EOFError):
        return None
    return ids, rows


def carried_row(prev_rows: list) -> list | None:
    """The previous day's end state as one row at second 0: [0.0, last state, all attributes at the end]."""
    attrs: dict = {}
    last = None
    for r in prev_rows:
        if not (isinstance(r, list) and len(r) >= 2):
            continue
        if len(r) >= 3 and isinstance(r[2], dict):
            for k, v in r[2].items():
                if v is None:
                    attrs.pop(k, None)
                else:
                    attrs[k] = v
        last = r
    if last is None:
        return None
    return [0.0, last[1], dict(attrs)]


class CapReached(Exception):
    """The time cap came before the day was complete; the temporary file is discarded."""


def _read_entities(ha, sock_holder: list, start_iso: str, end_iso: str, ids: list[str], chunk: int, deadline: float,
                   on_rows) -> list[str]:
    """Read ``ids`` in chunks (split on failure, like HISTORY_MEASURE); call ``on_rows(eid, rows)``; return unread."""
    unread: list[str] = []
    queue = [ids[i:i + chunk] for i in range(0, len(ids), chunk)]
    while queue:
        if _monotonic() >= deadline:
            raise CapReached()
        part_ids = queue.pop(0)
        try:
            part = ha.history_full(sock_holder[0], start_iso, end_iso, part_ids)
        except Exception:  # noqa: BLE001 - Core said no or the answer was too big: split, on a fresh socket
            try:
                sock_holder[0].close()
            except Exception:  # noqa: BLE001
                pass
            sock_holder[0] = ha.ws(max_size=WS_MAX_BYTES)
            if len(part_ids) > 1:
                mid = len(part_ids) // 2
                queue[0:0] = [part_ids[:mid], part_ids[mid:]]
            else:
                unread.append(part_ids[0])
            continue
        for eid in part_ids:
            rows = part.get(eid) if isinstance(part, dict) else None
            on_rows(eid, rows if isinstance(rows, list) else [])
        del part
    return unread


def _read_hourly(ha, sock_holder: list, start_iso: str, end_iso: str, sids: list[str], deadline: float,
                 on_rows) -> list[str]:
    """0.9.78: the day's hourly statistics, ``STAT_CHUNK`` ids a call, split on failure like ``_read_entities``."""
    unread: list[str] = []
    queue = [sids[i:i + STAT_CHUNK] for i in range(0, len(sids), STAT_CHUNK)]
    while queue:
        if _monotonic() >= deadline:
            raise CapReached()
        ids = queue.pop(0)
        try:
            part = ha.statistics_full(sock_holder[0], start_iso, end_iso, ids, HOUR_PERIOD)
        except Exception:  # noqa: BLE001 - Core said no: split, on a fresh socket
            try:
                sock_holder[0].close()
            except Exception:  # noqa: BLE001
                pass
            sock_holder[0] = ha.ws(max_size=WS_MAX_BYTES)
            if len(ids) > 1:
                queue[0:0] = [ids[:len(ids) // 2], ids[len(ids) // 2:]]
            else:
                unread += ids
            continue
        for sid in ids:
            rows = part.get(sid) if isinstance(part, dict) else None
            if isinstance(rows, list) and len(rows) > MAX_HOUR_ROWS:
                unread.append(sid)
            elif isinstance(rows, list) and rows:
                on_rows(sid, rows)
    return unread


def hourly_series(path: str) -> dict[str, list]:
    """0.9.78: one day's hourly statistics, rebuilt from its archive file alone. {} for a day file before 0.9.78."""
    out: dict[str, list] = {}
    with lzma.open(path, "rb") as fh:
        for raw in fh:
            if raw.startswith(b'{"st":'):
                obj = json.loads(raw)
                if obj.get("p") == HOUR_PERIOD:
                    out[str(obj["st"])] = obj["r"]
    return out


def check_hourly(ha, path: str, start_iso: str, end_iso: str, sids: list[str], deadline: float) -> dict | None:
    """0.9.78: the hourly series in this file against a second read from Core. None: it could not be done (no time, no
    answer); that never costs the day."""
    kept = hourly_series(path)
    live: dict[str, list] = {}
    try:
        holder = [ha.ws(max_size=WS_MAX_BYTES)]
        try:
            unread = _read_hourly(ha, holder, start_iso, end_iso, sids, deadline,
                                  lambda sid, rows: live.update({sid: json.loads(_line(rows))}))
        finally:
            holder[0].close()
    except Exception:  # noqa: BLE001 - CapReached included
        return None
    same = [s for s in live if kept.get(s) == live[s]]
    differ = sorted((set(kept) | set(live)) - set(same) - set(unread))
    return {"series": len(same) + len(differ), "rows": sum(len(live[s]) for s in same), "differ": len(differ),
            "differ_ids": [I.scrub(s, 200) for s in differ[:MAX_NAMED]], "not_compared": len(unread)}


def partial_day(root: str, day: str, first_row_s: float | None) -> dict | None:
    """0.9.78 (MB-FABRIC-133): the house's first row of the day comes hours after 00:00Z, so Core's database began
    during it. None for a normal day. Also names the days just before it that have no copy at all."""
    if first_row_s is None or first_row_s <= PARTIAL_AFTER:
        return None
    before, d = [], previous_day(day)
    while len(before) < KEEP_DAYS and not os.path.exists(day_paths(root, d)[1]):
        before.append(d)
        d = previous_day(d)
    return {"first_row_s": round(first_row_s, 1), "hours_covered": round((86400 - first_row_s) / 3600, 1),
            "why": "Home Assistant's history database began during this day",
            "days_missing_before": sorted(before) if len(before) < KEEP_DAYS else []}


def silent_spans(minutes: bytearray) -> list[list[float]]:
    """0.9.79 (MB-FABRIC-257): stretches of more than ``PARTIAL_AFTER`` in which no minute has a row from any sensor, as
    [from, to] in seconds since 00:00Z. The minute grid makes them a little short, never long."""
    out: list[list[float]] = []
    began = None
    for i, seen in enumerate([*minutes, 1]):
        if seen:
            if began is not None and (i - began) * 60 >= PARTIAL_AFTER:
                out.append([began * 60.0, i * 60.0])
            began = None
        elif began is None:
            began = i
    return out


def not_saved(eid: str, kept: list, start_epoch: float) -> tuple[str, float] | bool | None:
    """0.9.79 (MB-FABRIC-246): (list and version, second from which it is not saved) for a sensor left out on purpose that
    day; False when it is on a list but has a row of its own after that; None when it is on no list."""
    hit = LO.left_out(eid)
    if hit is None or hit[1] >= start_epoch + 86400:
        return None
    since = max(0.0, hit[1] - start_epoch)
    if any(r[0] is not None and r[0] > (since + LEFT_OUT_GRACE if since else 0.0) for r in kept):
        return False
    return hit[0], since


def marks(kept: list, left) -> dict:
    """0.9.79: what a reader must know about one sensor's line."""
    out: dict = {}
    if len(kept) == 1 and kept[0][0] is not None and kept[0][0] <= 0:
        out["start_only"] = True
    if left:
        out["left_out"], out["left_out_from"] = left
    return out


def rebuilt_day(day: str, kept: list[dict], from_backup: dict[str, list]) -> tuple[list[dict], dict]:
    """0.9.79 (MB-FABRIC-257, for the rebuild of 2026-12-21 in MB-FABRIC-133): the sensor lines of a day whose first hours
    are only in a backup. ``kept``: the lines of the day's file. ``from_backup``: sensor -> rows of that day from the
    backup, in the same form (seconds since 00:00Z, state, changed attributes). Returns the new lines and what is still
    not known. A line with ``carried_from`` in such a file says "unchanged" where nobody looked: it is never used, and
    without a row from the backup the sensor is named as not known. Rows Home Assistant kept itself are all kept."""
    own = {str(x["e"]): x["r"] for x in kept if "e" in x and "carried_from" not in x}
    carried = {str(x["e"]) for x in kept if "e" in x and "carried_from" in x}
    lines, not_known = [], []
    for eid in sorted({*own, *carried, *from_backup}):
        rows = [list(r) for r in from_backup.get(eid) or []]
        if not rows and eid in carried and eid not in own:
            not_known.append(eid)
            continue
        end = carried_row(rows)
        for i, r in enumerate(own.get(eid) or []):
            attrs = dict(r[2]) if len(r) > 2 and isinstance(r[2], dict) else {}
            if i == 0 and end is not None:                          # its first row lists every attribute: say the difference
                attrs = {**{k: v for k, v in attrs.items() if end[2].get(k) != v}, **{k: None for k in end[2] if k not in attrs}}
            rows.append([r[0], r[1], attrs])
        lines.append({"e": eid, "r": rows, **({"from_backup": len(from_backup[eid])} if from_backup.get(eid) else {})})
    return lines, {"day_utc": day, "carried_lines_not_used": len(carried), "not_known": len(not_known),
                   "not_known_ids": not_known}


def archive_day(ha, day: str, root: str, chunk: int, deadline: float, ids: list[str] | None = None,
                snapshot: dict | None = None) -> dict:
    """Archive one UTC day. Returns a status dict: status in {WRITTEN, EXISTS, CAP, EMPTY}."""
    final, meta_path = day_paths(root, day)
    if os.path.exists(final) and os.path.exists(meta_path):
        return {"day": day, "status": "EXISTS"}
    start_iso, end_iso, start_epoch = day_window(day)
    all_ids = ids if ids is not None else ha.entity_ids()
    if snapshot is None:
        snapshot = _safe_snapshot(ha)
    keep = [e for e in all_ids if allowed(e)]
    left_out = len(all_ids) - len(keep)
    os.makedirs(os.path.dirname(final), exist_ok=True)
    tmp = final + ".tmp"
    counts = {"entities": 0, "entities_with_rows": 0, "rows": 0, "statistics_ids": 0, "statistics_rows": 0,
              "hourly_ids": 0, "hourly_rows": 0}
    first_row: float | None = None
    no_rows: list[str] = []
    minutes, own_rows, start_only = bytearray(1440), 0, 0            # 0.9.79: a hole, and lines with only a start value
    left: dict[str, tuple[str, float]] = {}
    not_true: list[str] = []
    sock_holder = [ha.ws(max_size=WS_MAX_BYTES)]
    try:
        with lzma.open(tmp, "wb", preset=PRESET) as out:
            out.write(_line({"schema": SCHEMA, "day_utc": day, "window_utc": [start_iso, end_iso],
                             "start_epoch": start_epoch, "row": ["t_since_window_start_s", "state",
                                                                 "changed_attributes"]}))
            lines = 1

            def on_rows(eid, rows):
                nonlocal lines, first_row, own_rows, start_only
                counts["entities"] += 1
                if rows:
                    counts["entities_with_rows"] += 1
                    counts["rows"] += len(rows)
                    kept = archive_rows(rows, start_epoch)
                    known = not_saved(eid, kept, start_epoch)
                    mark = marks(kept, known)
                    out.write(_line({"e": eid, "r": kept, **mark}))
                    lines += 1
                    start_only += "start_only" in mark
                    if known:
                        left[eid] = known
                    elif known is False:
                        not_true.append(eid)
                    own = [int(r[0] // 60) for r in kept if r[0] is not None and 0 < r[0] < 86400]
                    own_rows += bool(own)
                    for m in own:
                        minutes[m] = 1
                    if kept and kept[0][0] is not None:
                        first_row = kept[0][0] if first_row is None else min(first_row, kept[0][0])
                else:
                    no_rows.append(eid)
                    known = not_saved(eid, [], start_epoch)
                    if known:
                        left[eid] = known

            unread = _read_entities(ha, sock_holder, start_iso, end_iso, keep, chunk, deadline, on_rows)
            partial = partial_day(root, day, first_row)
            holes = silent_spans(minutes) if own_rows >= HOLE_MIN_ENTITIES else []
            if partial is not None:
                holes = [h for h in holes if h[0] > 0]                  # its start is told already
            left = {e: v for e, v in left.items() if e not in set(unread)}
            carried, gone = _carry(root, day, start_epoch, set(keep), set(no_rows), set(unread), snapshot,
                                   partial or holes or None, set(left))
            for eid, row in carried:
                counts["rows"] += 1
                out.write(_line({"e": eid, "r": [row], "carried_from": previous_day(day)}))
                lines += 1
            sids = [s for s in ha.statistic_ids(sock_holder[0]) if allowed(s)]
            counts["statistics_ids"] = len(sids)
            for i in range(0, len(sids), STAT_CHUNK):
                if _monotonic() >= deadline:
                    raise CapReached()
                part = ha.statistics_full(sock_holder[0], start_iso, end_iso, sids[i:i + STAT_CHUNK], STAT_PERIOD)
                for sid in sids[i:i + STAT_CHUNK]:
                    rows = part.get(sid) if isinstance(part, dict) else None
                    if isinstance(rows, list) and rows:
                        counts["statistics_rows"] += len(rows)
                        out.write(_line({"st": sid, "p": STAT_PERIOD, "r": rows}))
                        lines += 1
                del part

            def on_hourly(sid, rows):
                nonlocal lines
                counts["hourly_ids"] += 1
                counts["hourly_rows"] += len(rows)
                out.write(_line({"st": sid, "p": HOUR_PERIOD, "r": rows}))
                lines += 1

            hourly_unread = _read_hourly(ha, sock_holder, start_iso, end_iso, sids, deadline, on_hourly)
    except CapReached:
        _discard(tmp)
        return {"day": day, "status": "CAP"}
    except BaseException:
        _discard(tmp)
        raise
    finally:
        try:
            sock_holder[0].close()
        except Exception:  # noqa: BLE001
            pass
    if counts["entities_with_rows"] == 0:
        _discard(tmp)
        return {"day": day, "status": "EMPTY"}
    digest, size, read_back = _verify(tmp)
    if read_back != lines:
        _discard(tmp)
        raise OSError(f"ARCHIVE_READBACK_MISMATCH:{day}")
    hourly = check_hourly(ha, tmp, start_iso, end_iso, [s for s in sids if s not in set(hourly_unread)], deadline)
    meta = {"schema": SCHEMA + ".meta", "day_utc": day, "window_utc": [start_iso, end_iso], "file": os.path.basename(final),
            "sha256": digest, "bytes": size, "lines": lines, **counts, "unread": len(unread),
            "unread_ids": [I.scrub(e, 200) for e in unread[:20]], "left_out_private": left_out,
            "left_out_rules": ["restricted_ha_domains", "input_text", "owner_deny_prefixes"],
            "carried_forward": len(carried), "carried_ids": [I.scrub(e, 200) for e, _ in carried[:MAX_NAMED]],
            "gone_since_previous_day": gone, "partial_day": partial, "hourly_check": hourly,
            "holes": holes, "start_only": start_only,
            "left_out_on_purpose": {"lists": [li.label for li in LO.LISTS], "sensors": len(left),
                                    "ids": [I.scrub(e, 200) for e in sorted(left)[:MAX_NAMED]],
                                    "saved_after_all": len(not_true),
                                    "saved_after_all_ids": [I.scrub(e, 200) for e in sorted(not_true)[:MAX_NAMED]]},
            "hourly_unread": len(hourly_unread), "hourly_unread_ids": [I.scrub(s, 200) for s in hourly_unread[:20]],
            "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(_now())), "control_authority": "NONE"}
    os.replace(tmp, final)
    with open(meta_path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=1, sort_keys=True)
    os.replace(meta_path + ".tmp", meta_path)
    _update_index(root, meta)
    return {"day": day, "status": "WRITTEN", "bytes": size, "rows": counts["rows"], "unread": len(unread),
            "carried": len(carried), "unexplained": gone.get("unexplained") if gone else None, "partial": partial,
            "hourly_rows": counts["hourly_rows"], "hourly_unread": len(hourly_unread), "hourly_check": hourly,
            "holes": holes, "left_out": (gone or {}).get("left_out_on_purpose", 0), "saved_after_all": len(not_true)}


def _safe_snapshot(ha) -> dict:
    try:
        return core_snapshot(ha)
    except Exception:  # noqa: BLE001 - without Core's states nothing is carried; drops are still flagged
        return {}


def _carry(root: str, day: str, start_epoch: float, keep: set[str], no_rows: set[str], unread: set[str],
           snapshot: dict, partial: dict | list | None = None,
           left_out: set[str] = frozenset()) -> tuple[list[tuple[str, list]], dict | None]:
    """(carried (id, row) pairs, the day-over-day comparison for the meta; None when the previous day is not
    archived). ``partial``: the partial day or its holes, None for a whole day."""
    prev = previous_entities(root, day, no_rows)
    if prev is None:
        return [], None
    prev_ids, prev_rows = prev
    carried: list[tuple[str, list]] = []
    after = 0                                          # carried although Core's time is after the day (a restart)
    for eid in sorted(no_rows & prev_ids) if partial is None else ():     # 0.9.78: no row proves nothing that day
        now = snapshot.get(eid)
        row = carried_row(prev_rows.get(eid) or [])
        if now is None or row is None:
            continue
        state, updated = now
        if updated is None or start_epoch < updated < start_epoch + 86400 or state is None or str(row[1]) != state:
            continue                                   # changed during the day, or no proof it did not
        if eid in left_out and updated > start_epoch:
            continue                                   # 0.9.79: it is not saved, so "no row" is no proof either
        carried.append((eid, row))
        if updated >= start_epoch + 86400:
            after += 1
    carried_ids = {e for e, _ in carried}
    removed = sorted(prev_ids - keep)
    unexplained = sorted((prev_ids & no_rows) - carried_ids - unread)
    planned = [e for e in unexplained if e in left_out]                          # 0.9.79: left out on purpose
    unexplained = [e for e in unexplained if e not in left_out]
    gone = {"previous_day": previous_day(day), "previous_entities": len(prev_ids),
            "removed_from_core": len(removed), "removed_ids": [I.scrub(e, 200) for e in removed[:MAX_NAMED]],
            "unexplained": len(unexplained), "unexplained_ids": [I.scrub(e, 200) for e in unexplained[:MAX_NAMED]],
            "left_out_on_purpose": len(planned), "left_out_ids": [I.scrub(e, 200) for e in planned[:MAX_NAMED]],
            "unread": len(prev_ids & unread), "core_states_read": bool(snapshot),
            "carried_core_updated_after_day": after}
    if partial is not None:                            # explained: the partial day has its own warning
        gone.update(unexplained=0, unexplained_ids=[], not_known_partial_day=len(unexplained),
                    not_known_partial_day_ids=gone["unexplained_ids"])
    return carried, gone


def _discard(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


def _verify(path: str) -> tuple[str, int, int]:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    lines = 0
    with lzma.open(path, "rb") as fh:
        for raw in fh:
            json.loads(raw)                        # every line must be valid JSON
            lines += 1
    return h.hexdigest(), os.path.getsize(path), lines


def _update_index(root: str, meta: dict) -> None:
    path = os.path.join(root, "index.json")
    try:
        with open(path, encoding="utf-8") as fh:
            idx = json.load(fh)
        if not isinstance(idx, dict) or not isinstance(idx.get("days"), dict):
            raise ValueError
    except (OSError, ValueError):
        idx = {"schema": SCHEMA + ".index", "days": {}}
    idx["days"][meta["day_utc"]] = {k: meta.get(k) for k in ("file", "sha256", "bytes", "rows", "entities_with_rows",
                                                             "statistics_rows", "hourly_rows", "unread")}
    if meta.get("partial_day"):
        idx["days"][meta["day_utc"]]["partial"] = True
    if meta.get("holes"):                                               # 0.9.79: not a whole day either
        idx["days"][meta["day_utc"]]["partial"] = True
    idx["days"] = dict(sorted(idx["days"].items()))
    idx["format"] = "see the day file's first line; rows are [seconds since window start, state, changed attributes]"
    with open(path + ".tmp", "w", encoding="utf-8") as fh:
        json.dump(idx, fh, indent=1, sort_keys=True)
    os.replace(path + ".tmp", path)


def free_bytes(root: str) -> int:
    probe = root
    while not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return shutil.disk_usage(probe).free


def span_text(span: list) -> str:
    """[seconds, seconds] of a day as "from 09:45 to 15:10"."""
    a, b = (int(x) // 60 for x in span)
    return f"from {a // 60:02d}:{a % 60:02d} to {b // 60:02d}:{b % 60:02d}"


def _add_hourly(total: dict, day: str, st: dict) -> None:
    """One day's hourly numbers into the run's; only days with something to say are named (a catch-up run writes up to
    39 days and its result has a size limit; every day's own numbers are in its meta)."""
    total["rows"] += st["hourly_rows"]
    check = st["hourly_check"]
    if st["hourly_unread"]:
        total["unread"][day] = st["hourly_unread"]
    if check is None:
        total["not_compared"].append(day)
        return
    total["series"] += check["series"]
    total["match"] += check["series"] - check["differ"]
    if check["differ"]:
        total["differ"][day] = check["differ"]


def run_range(ha, root: str, first: str, last: str, chunk: int, minutes: int) -> Result:
    """Archive every missing day in [first, last] that Core still holds, oldest first, inside ``minutes``."""
    began = _monotonic()
    deadline = began + minutes * 60
    floor = oldest_available()
    days = days_between(first, last)
    gone = [d for d in days if d < floor]
    todo = [d for d in days if d >= floor]
    if free_bytes(root) < MIN_FREE_BYTES:
        return Result(REFUSED, [f"less than {MIN_FREE_BYTES // 1024 ** 3} GB free under the archive folder; "
                                "nothing was written"], {"free_bytes": free_bytes(root), "days": len(days)})
    ids = ha.entity_ids() if todo else []
    snapshot = _safe_snapshot(ha) if todo else {}
    written, existing, capped, empty = [], [], [], []
    carried: dict[str, int] = {}
    unexplained: dict[str, int] = {}
    partial: dict[str, dict] = {}
    holes: dict[str, list] = {}
    planned: dict[str, int] = {}
    not_true: dict[str, int] = {}
    hourly: dict = {"rows": 0, "series": 0, "match": 0, "differ": {}, "unread": {}, "not_compared": []}
    total_bytes = 0
    for day in todo:
        if _monotonic() >= deadline:
            capped.append(day)
            continue
        if free_bytes(root) < MIN_FREE_BYTES:
            capped.append(day)
            continue
        st = archive_day(ha, day, root, chunk, deadline, ids, snapshot)
        if st["status"] == "WRITTEN":
            written.append(day)
            total_bytes += st["bytes"]
            if st.get("carried"):
                carried[day] = st["carried"]
            if st.get("unexplained"):
                unexplained[day] = st["unexplained"]
            if st["partial"]:
                partial[day] = st["partial"]
            for total, value in ((holes, st["holes"]), (planned, st["left_out"]), (not_true, st["saved_after_all"])):
                if value:
                    total[day] = value
            _add_hourly(hourly, day, st)
        elif st["status"] == "EXISTS":
            existing.append(day)
        elif st["status"] == "CAP":
            capped.append(day)
        else:
            empty.append(day)
    facts = {"range_utc": [first, last], "written": written, "already_archived": len(existing),
             "not_done_yet": capped, "empty": empty, "gone_before_archive": gone, "bytes_written": total_bytes,
             "carried_forward": carried, "unexplained_drops": unexplained, "partial_days": partial, "hourly": hourly,
             **({"holes": dict(list(holes.items())[-10:])} if holes else {}),
             **({"left_out_on_purpose": planned} if planned else {}),
             **({"left_out_list_not_true": dict(list(not_true.items())[-3:])} if not_true else {}),
             "seconds": round(_monotonic() - began, 1), "root": root, "control_authority": "NONE"}
    reasons = [f"archived {len(written)} day(s) ({total_bytes / 1024 ** 2:.1f} MB compressed); "
               f"{len(existing)} already archived; {len(capped)} left for the next run"]
    if gone:
        reasons.append(f"{len(gone)} day(s) older than Home Assistant keeps ({gone[0]} .. {gone[-1]}) could not be read")
    if empty:
        reasons.append(f"{len(empty)} day(s) had no history in Home Assistant ({empty[0]} .. {empty[-1]}); no copy made")
    if written:
        reasons.append(f"hourly statistics: {hourly['rows']} rows kept; {hourly['match']} of {hourly['series']} series "
                       "read back from the file alone match Home Assistant"
                       + "".join(f"; {what}: {', '.join(hourly[k])}" for k, what in (
                           ("differ", "a difference on"), ("unread", "not all readable on"),
                           ("not_compared", "not compared on")) if hourly[k]))
    if carried:
        reasons.append("unchanged entities carried from the day before: "
                       + ", ".join(f"{d} {n}" for d, n in carried.items()))
    reasons[:0] = [f"ENTITY_DROP {day}: {n} entities archived the day before are still in Home Assistant but have no "
                   "history this day and could not be carried (named in the day's meta)"
                   for day, n in unexplained.items()]          # first: the nightly log line is cut at 400 chars
    reasons[:0] = [f"partial day {day}: Home Assistant's history database began during it; the copy covers its last "
                   f"{p['hours_covered']} hours" for day, p in partial.items()]
    reasons[:0] = [f"hole in {day}: nothing was recorded {' and '.join(span_text(h) for h in spans[:3])} UTC (Home Assistant "
                   "was off, or its history database was put back from an older copy)" for day, spans in list(holes.items())[-5:]]
    if planned:
        reasons.append("left out of Home Assistant's history on purpose, no value from here on: "
                       + ", ".join(f"{d} {n} sensors" for d, n in planned.items())
                       + f" (lists: {', '.join(li.label for li in LO.LISTS)})")
    if not_true:
        d, n = list(not_true.items())[-1]
        reasons.append(f"the list of left-out sensors in this App is not true for {n} sensors on {d}: Home Assistant saves "
                       "them (named in the day's meta); they were kept like any other")
    reasons.append("read-only toward Home Assistant; files only under the archive folder")
    if not written and not existing and todo and not capped:
        return Result(FAILED, reasons, facts)
    return Result(DONE, reasons, facts)


def run(ha, m, root: str | None = None) -> Result:
    """The job (``maint/requests``): ``from``..``to`` UTC days."""
    return run_range(ha, root or ARCHIVE_ROOT, str(m.archive_from), str(m.archive_to), int(m.archive_chunk),
                     int(m.archive_minutes))


def nightly(ha, root: str | None = None, minutes: int = 45, chunk: int = 25) -> Result:
    """Automatic catch-up: every missing day Core still holds, up to yesterday, oldest first."""
    return run_range(ha, root or ARCHIVE_ROOT, oldest_available(), yesterday(), chunk, minutes)


# -- 0.9.73 F1: the newest night's unexplained drops, read back from the archive folder ---------------------------------
_recent_cache: dict = {}


def _is_span(h) -> bool:
    return isinstance(h, list) and len(h) == 2 and all(isinstance(x, (int, float)) and 0 <= x <= 86400 for x in h)


def _scan_recent(root: str) -> dict:
    """{"newest_written": epoch or None, "days": [drop dicts]} from the archive folder (no Home Assistant read)."""
    try:
        with open(os.path.join(root, "index.json"), encoding="utf-8") as fh:
            idx = json.load(fh)
        days = sorted(d for d in (idx.get("days") or {}) if isinstance(d, str))[-RECENT_SCAN_DAYS:]
    except (OSError, ValueError, AttributeError):
        return {"newest_written": None, "days": []}
    metas: list[tuple[float, str, dict]] = []
    for day in days:
        try:
            with open(day_paths(root, day)[1], encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            continue                               # a damaged or missing record is skipped, never guessed
        written = _epoch(meta.get("written_at")) if isinstance(meta, dict) else None
        if written is not None:
            metas.append((written, day, meta))
    if not metas:
        return {"newest_written": None, "days": []}
    newest = max(w for w, _, _ in metas)
    out = []
    for written, day, meta in sorted(metas, key=lambda m: m[1]):
        gone = meta.get("gone_since_previous_day")
        if newest - written > SAME_NIGHT_SECONDS:
            continue
        part = meta.get("partial_day")
        gaps = [span_text(h) for h in meta.get("holes") or [] if _is_span(h)] if isinstance(meta.get("holes"), list) else []
        if not isinstance(part, dict) and gaps:    # 0.9.79: a hole, in the same warning
            missing = gone.get("not_known_partial_day") if isinstance(gone, dict) else 0
            out.append({"day": day, "unexplained": 0, "partial": {
                "hours": None, "sensors": missing if isinstance(missing, int) else 0, "days_before": [], "holes": gaps[:5]}})
            continue
        if isinstance(part, dict):                 # 0.9.78: its missing sensors are part of the same warning
            missing = gone.get("not_known_partial_day") if isinstance(gone, dict) else 0
            before = part.get("days_missing_before")
            hours = part.get("hours_covered")
            out.append({"day": day, "unexplained": 0,
                        "partial": {"hours": hours if isinstance(hours, (int, float)) else None,
                                    "sensors": missing if isinstance(missing, int) else 0,
                                    "days_before": [str(d)[:10] for d in before] if isinstance(before, list) else [],
                                    **({"holes": gaps[:5]} if gaps else {})}})
            continue
        if not isinstance(gone, dict):
            continue
        try:
            n = int(gone.get("unexplained") or 0)
        except (TypeError, ValueError):
            continue
        if n <= 0:
            continue
        names = [str(e) for e in (gone.get("unexplained_ids") or []) if isinstance(e, str)][:DROP_NAMES_SHOWN]
        out.append({"day": day, "unexplained": n, "names": names,
                    "core_states_read": gone.get("core_states_read") is not False,
                    "previous_entities": int(gone.get("previous_entities") or 0)})
    return {"newest_written": newest, "days": out}


def recent_drops(root: str | None = None, now: float | None = None) -> list[dict]:
    """0.9.73 F1: the days written in the newest archive night that have an unexplained drop, oldest first; [] when
    there is none, or when no night was written in the last ``DROP_STALE_SECONDS`` (an archive that stopped is a
    step error of its own, and an old drop must not stay open for ever). Cached on ``index.json``'s size and time."""
    root = root or ARCHIVE_ROOT
    try:
        st = os.stat(os.path.join(root, "index.json"))
        stamp = (st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    cached = _recent_cache.get(root)
    if cached is None or cached[0] != stamp:
        cached = (stamp, _scan_recent(root))
        _recent_cache[root] = cached
    scan = cached[1]
    t = now if now is not None else _now()
    if scan["newest_written"] is None or t - scan["newest_written"] > DROP_STALE_SECONDS:
        return []
    return [dict(d) for d in scan["days"]]
