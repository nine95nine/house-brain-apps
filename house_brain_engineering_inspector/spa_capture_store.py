"""House Brain Engineering Inspector 0.2.38: the newest spa-session panel capture, kept across restarts (MB-FABRIC-147 A1).

The pool panel reader keeps its captures in memory, so an App restart used to erase the one reading that shows what the
Jandy panel reports while the spa runs. This module keeps that reading in the App's own private ``/data`` folder:

* one small file per spa session (``/data/spa_sessions/spa-session-<UTC start>.json``), holding the newest capture of
  that session, already in the closed shape and screened (``pool_panel_probe``); never a raw Home Assistant answer;
* each save writes a temporary file, forces it to disk and renames it over the session's own file, so a power cut leaves
  the old capture or the new one, never half of one;
* a file of an earlier session is never changed and never deleted. A session file is a few KB.

A file that cannot be read, has another shape or is too large is skipped, and the next older one is used. Nothing here
can stop the entity snapshot: every problem is a plain word for the App log.
"""
from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path
import re
from typing import Any, Final

import pool_panel_probe

FILE_SCHEMA: Final = "house_brain_inspector_spa_capture.v1"
FOLDER: Final = Path("/data/spa_sessions")
TEMP_NAME: Final = "spa-session.tmp"
NAME_RE: Final = re.compile(r"\Aspa-session-([0-9]{8}T[0-9]{6}Z)(?:-([0-9]{1,2}))?\.json\Z")
# Captures at most this far apart belong to one session (the spa is read every 5 minutes; an App update takes minutes).
SESSION_GAP_S: Final = 1800
# Half of the sender's 24 KiB pool_panel cap, so a kept capture can never crowd the current reading out.
MAX_FILE_BYTES: Final = 12288
MAX_FILES_TRIED: Final = 20
MAX_SAME_NAME: Final = 99
CLOCK_SKEW_S: Final = 300        # the perimeter refuses a capture more than 5 minutes ahead of the snapshot


def stamp_ts(stamp: str) -> float:
    """Epoch seconds of the sender's ``YYYY-MM-DDTHH:MM:SSZ`` stamp; ValueError for anything else."""
    return _dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=_dt.timezone.utc).timestamp()


class SpaCaptureStore:
    def __init__(self, folder: Path = FOLDER) -> None:
        self.folder = folder
        self._name: str | None = None      # this session's file
        self._last_ts = 0.0

    def load(self, now_ts: float) -> tuple[dict[str, Any], float] | None:
        """(capture, its time) of the newest readable session file, or None."""
        try:
            found = [m for m in map(NAME_RE.fullmatch, os.listdir(self.folder)) if m]
        except OSError:
            return None                    # no folder yet: no spa session has been captured
        found.sort(key=lambda m: (m.group(1), int(m.group(2) or 1)), reverse=True)
        for name in [m.group(0) for m in found[:MAX_FILES_TRIED]]:
            try:
                with open(self.folder / name, "rb") as fh:
                    data = fh.read(MAX_FILE_BYTES + 1)
                if len(data) > MAX_FILE_BYTES:
                    continue
                kept = json.loads(data)
                if type(kept) is not dict or set(kept) != {"schema", "capture"} or kept["schema"] != FILE_SCHEMA:
                    continue
                cap = kept["capture"]
                if not pool_panel_probe.capture_ok(cap) or cap["spa_session_active"] is not True:
                    continue
                ts = stamp_ts(cap["observed_at"])
            except (OSError, ValueError, RecursionError):
                continue
            if ts > now_ts + CLOCK_SKEW_S:
                continue
            self._name, self._last_ts = name, ts
            return cap, ts
        return None

    def save(self, cap: dict[str, Any], now_ts: float) -> str:
        """Keep one spa capture; "saved" or a plain word for the log. Never raises."""
        try:
            data = json.dumps({"schema": FILE_SCHEMA, "capture": cap}, sort_keys=True, separators=(",", ":"),
                              ensure_ascii=True, allow_nan=False).encode("ascii")
            if len(data) > MAX_FILE_BYTES or not pool_panel_probe.capture_ok(cap):
                return "refused"
            self.folder.mkdir(mode=0o700, exist_ok=True)
            same = self._name is not None and 0 <= now_ts - self._last_ts <= SESSION_GAP_S
            name = self._name if same else self._new_name(cap["observed_at"])
            if name is None:
                return "refused"
            temp = self.folder / TEMP_NAME
            with open(temp, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp, self.folder / name)
            self._name, self._last_ts = name, now_ts
            folder_fd = os.open(self.folder, os.O_RDONLY)
            try:
                os.fsync(folder_fd)
            finally:
                os.close(folder_fd)
            return "saved"
        except (OSError, ValueError, TypeError, RecursionError):
            return "failed"

    def _new_name(self, observed_at: str) -> str | None:
        """A name no other session has: an existing file is an earlier record and is never replaced."""
        stamp_ts(observed_at)
        base = "spa-session-" + observed_at.replace("-", "").replace(":", "")
        for n in range(1, MAX_SAME_NAME + 1):
            name = f"{base}.json" if n == 1 else f"{base}-{n}.json"
            if not os.path.lexists(self.folder / name):
                return name
        return None
