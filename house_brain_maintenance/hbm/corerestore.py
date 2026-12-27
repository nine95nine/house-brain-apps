"""0.9.77 (MB-FABRIC-189, MB-FABRIC-190): the evidence behind "the update did not happen" and "restored".

On 2026-12-21 a Core update's call was lost, the Supervisor put the old version back, and this App then restored a
backup over a Home Assistant that was running. The restore was cut by a power cycle and still reported as done.

Pure functions and one small watcher; nothing here changes anything:

* ``CoreWatch``: looks at Core while the update call runs. "Never seen down" is evidence the Supervisor cannot give:
  it answers HTTP 400 for a refused download *and* for an update whose own roll-back failed.
* ``restore_start`` / ``restore_done``: the receipt of a finished restore in the Supervisor's own log (source read:
  2026.10.5 and 2026.12.4, ``backups/manager.py``; the "done" line is written only when the restore succeeded).
* ``update_ran``: lines that say a Core was started or rolled back after the last update line for a version.
* ``marker``: a machine line on the tracking issue that a power-plug watchdog can read while Core is down (MB-HOST-17).
  It always carries an expiry time, so one left behind never blocks a watchdog for good.
"""
from __future__ import annotations

import json
import re
import threading

RE_ANSI = re.compile(r"\x1b\[[0-9;]*m")
BACKUPS_LOGGER = "[supervisor.backups.manager]"
RE_RESTORE = re.compile(r"(?:Partial|Full)-Restore (\S+) (start|done)\s*$")
ROLLBACK_TEXT = "update failed -> rollback!"
STARTED_TEXT = "Successfully started Home Assistant"
MARKER = "house_brain_core_restore.v1"
FAILED_NOTICES = frozenset({"update_rollback", "update_failed"})      # Supervisor resolution issue types


def _lines(text: str) -> list[str]:
    return [RE_ANSI.sub("", line).rstrip() for line in (text or "").splitlines()]


def _restores(text: str, slug: str) -> list[tuple[str, str]]:
    """(start | done, the whole line) of every restore line for exactly this backup, in log order."""
    out = []
    for line in _lines(text):
        head, found, tail = line.partition(BACKUPS_LOGGER)
        m = RE_RESTORE.fullmatch(tail.strip()) if found else None
        if m and m.group(1) == slug:
            out.append((m.group(2), line))
    return out


def restore_start(text: str, slug: str) -> str:
    """The last "restore start" line for this backup, or "" when the log has none."""
    return next((line for what, line in reversed(_restores(text, slug)) if what == "start"), "")


def restore_done(text: str, slug: str, before: str | None) -> bool:
    """Did a restore of this backup that started *after* ``before`` finish? ``before`` is ``restore_start`` as read
    right before the call; None (it could not be read) proves nothing."""
    if before is None:
        return False
    rows = _restores(text, slug)
    starts = [i for i, (what, _) in enumerate(rows) if what == "start"]
    if not starts or rows[starts[-1]][1] == before:
        return False
    return any(what == "done" for what, _ in rows[starts[-1] + 1:])


def update_ran(text: str, version: str) -> bool:
    """Does the log show a Core started or rolled back after the last "Updating Home Assistant to <version>"?"""
    lines = _lines(text)
    want = f"to version {version}"
    at = [i for i, line in enumerate(lines) if "Updating Home Assistant" in line and line.endswith(want)]
    return any(ROLLBACK_TEXT in line or STARTED_TEXT in line for line in lines[at[-1] + 1:]) if at else False


def marker(state: str, *, work: str, backup: str, started_at: float, expires_at: float) -> str:
    return f"<!-- {MARKER} " + json.dumps(
        {"state": state, "work": work, "backup": str(backup)[:40], "started_at": int(started_at),
         "expires_at": int(expires_at)}, sort_keys=True) + " -->"


class CoreWatch:
    """``with CoreWatch(ha.core_alive, poll) as w:`` around the update call. ``stayed_up`` is True only when at least
    one look was made and every look found Core answering."""

    def __init__(self, alive, poll: float) -> None:
        self._alive, self._poll = alive, poll
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="core-watch", daemon=True)
        self.looks = 0
        self.missed = 0

    def _look(self) -> None:
        try:
            ok = bool(self._alive())
        except Exception:  # noqa: BLE001 - a look that fails is not an answer
            ok = False
        self.looks += 1
        self.missed += 0 if ok else 1

    def _run(self) -> None:
        while not self._stop.is_set():
            self._look()
            self._stop.wait(self._poll)

    def __enter__(self) -> "CoreWatch":
        self._thread.start()
        return self

    def __exit__(self, *exc) -> bool:
        self._stop.set()
        self._thread.join(30)
        if self._thread.is_alive():
            self.missed += 1                      # a look that hangs is not an answer either
        else:
            self._look()                          # one more after the call returned
        return False

    @property
    def stayed_up(self) -> bool:
        return self.looks > 0 and self.missed == 0
