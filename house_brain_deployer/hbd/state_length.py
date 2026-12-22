"""0.3.64 (MB-FABRIC-32): the 255-character estate check on the files of every package install request.

Home Assistant stores a state longer than 255 characters as ``unknown`` (MB-FABRIC-21: the pool advice read
``unknown`` every cold morning for a week). The repository's estate check (``tools/ha_state_length.py``,
MB-FABRIC-27/33) works out an upper bound for the state text of every entity a package writes. This module runs
the same checker, shipped inside the App as ``hbd/ha_state_length.py``, on the new bytes of an install request,
before anything is asked or written:

* the estate is the live top-level package files (``/config/packages/*.yaml|*.yml``), with the request's targets
  and retired files taken out and the request's new bytes put in, so a sensor that prints another package's text
  is measured against that text's own bound (not only the 96-character assumption);
* only the request's own entities are judged. One that can pass 255 (``over``, ``unbounded``, ``invalid``) and is
  not on the App's copy of the known list (``hbd/ha_state_length_baseline.v1.json``) refuses the request with
  ``STATE_TOO_LONG``; a known one passes and is named in the approval message;
* it fails closed: a request file that is not readable as one YAML mapping (``STATE_LENGTH_UNREADABLE``), a
  checker that cannot load or finish (``STATE_LENGTH_CHECK_UNAVAILABLE`` / ``STATE_LENGTH_UNREADABLE``) and a
  packages folder that cannot be listed (``STATE_LENGTH_ESTATE_UNREADABLE``) refuse. A live file that cannot be
  read (a link, a folder, too large, not YAML) does not block the install: the approval message names it, and the
  entities it defines count at the 96-character assumption.

Read-only: it opens package files without following links, never writes, and sends nothing anywhere. The refusal
reason names file names, sensor keys and numbers only, never file text.

0.3.69 (MB-FABRIC-57): ``measured`` runs the same check and also returns its time on this computer, as numbers only
(elapsed milliseconds, live files read and not read, entities judged, the result code, and whether this call loaded
the checker's libraries). The engine writes them as one ``STATE_LENGTH_CHECKED`` audit event per package request
and puts them in the result's Facts, so the Pi time is read exactly, not bounded by the gap between two events.
"""
from __future__ import annotations

import errno
import json
import os
import stat
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .lookup import MAX_PACKAGE_ENTRIES, MAX_PACKAGE_TOTAL_BYTES, package_kind
from .policy import MAX_FILE_BYTES

LIMIT = 255
BASELINE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ha_state_length_baseline.v1.json")
MAX_SHOWN = 5  # risks named in one refusal; the rest are counted
REQUEST = "request:"
LIVE = "live:"
CHECKER = __name__.rsplit(".", 1)[0] + ".ha_state_length"
CHECK_OK = "PASS"   # the result code of a check that refused nothing
TIMING_KEYS = ("elapsed_ms", "live_files_read", "live_files_unread", "entities_judged", "result", "loaded_checker")


class CheckRefused(Exception):
    """The install is refused. ``code`` is stable; ``detail`` is plain words with names and numbers only."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.outcome: Outcome | None = None   # 0.3.69: what was counted before the refusal (for the timing)


@dataclass
class Outcome:
    checked: int = 0                                   # free-text entities judged in the request's files
    flags: list[str] = field(default_factory=list)     # lines for the approval message
    known_kept: list[str] = field(default_factory=list)
    estate_files: int = 0
    estate_unread: list[str] = field(default_factory=list)


def _checker():
    try:
        from . import ha_state_length as hsl
    except Exception as err:  # noqa: BLE001 - a missing or broken library refuses, never passes
        raise CheckRefused("STATE_LENGTH_CHECK_UNAVAILABLE",
                           f"the 255-character check could not load ({type(err).__name__})") from None
    return hsl


def load_baseline(path: str = BASELINE) -> tuple[dict[str, int], set[str]]:
    """``(assumptions, known ids)`` from the App's copy of the repository contract; any doubt refuses."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        assumptions = {str(k): int(v) for k, v in data["assumptions"].items()}
        known = {str(k["id"]) for k in data["known"]}
        if data.get("limit") != LIMIT or not assumptions or min(assumptions.values()) < 0:
            raise ValueError("limit")
        for key in ("unknown_entity_state", "unknown_variable", "attribute_text", "payload_field"):
            if not 0 < assumptions[key] <= LIMIT:
                raise ValueError(key)
    except Exception as err:  # noqa: BLE001
        raise CheckRefused("STATE_LENGTH_CHECK_UNAVAILABLE",
                           f"the known-list copy could not be read ({type(err).__name__})") from None
    return assumptions, known


def _read_regular(path: str) -> tuple[bytes | None, str]:
    """Bytes of one regular file opened without following a link, or ``(None, code)``."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError as err:
        return None, "LINK" if err.errno == errno.ELOOP else "UNREADABLE"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, "NOT_REGULAR"
        if st.st_size > MAX_FILE_BYTES:
            return None, "TOO_LARGE"
        chunks, size = [], 0
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            size += len(chunk)
            if size > MAX_FILE_BYTES:
                return None, "TOO_LARGE"
            chunks.append(chunk)
        return b"".join(chunks), ""
    except OSError:
        return None, "UNREADABLE"
    finally:
        os.close(fd)


def live_estate(root: str, skip: set[str]) -> tuple[list[tuple[str, bytes]], list[str]]:
    """``([(name, bytes)], [unread "name (CODE)"])`` for the active package files at the top of ``root``.

    Hidden names, backups and non-YAML files are not loaded by Home Assistant and are left out; ``skip`` names
    (the request's targets and retired files) are replaced by the request. Never follows a link, never enters a
    folder. A packages root that cannot be listed refuses (the estate would be unknown)."""
    try:
        if os.path.islink(root) or not os.path.isdir(root):
            raise OSError("root")
        with os.scandir(root) as listing:
            entries = []
            for entry in listing:
                entries.append(entry)
                if len(entries) > MAX_PACKAGE_ENTRIES:
                    raise OSError("too many entries")
    except OSError:
        raise CheckRefused("STATE_LENGTH_ESTATE_UNREADABLE",
                           "the packages folder could not be listed, so the check cannot see the other "
                           "packages") from None
    files, unread, total = [], [], 0
    for entry in sorted(entries, key=lambda e: e.name):
        name = entry.name
        if name.startswith(".") or name in skip or package_kind(name) != "active_yaml":
            continue
        if total > MAX_PACKAGE_TOTAL_BYTES:
            unread.append(f"{name} (TOTAL_CAP)")
            continue
        data, code = _read_regular(os.path.join(root, name))
        if data is None:
            unread.append(f"{name} ({code})")
            continue
        total += len(data)
        files.append((name, data))
    return files, unread


def _parse(hsl, data: bytes):
    doc = hsl.load_yaml(data)
    if not isinstance(doc, dict):
        raise ValueError("not a mapping")
    return doc


def check(new_files: dict[str, bytes], packages_root: str, skip: set[str], baseline: str = BASELINE) -> Outcome:
    """Judge every entity the request's files write. ``new_files``: target file name -> new bytes.

    Raises ``CheckRefused`` when the request must not go on (its ``outcome`` holds what was counted so far);
    returns the approval-message flags otherwise."""
    out = Outcome()
    try:
        return _check(new_files, packages_root, skip, baseline, out)
    except CheckRefused as err:
        err.outcome = out
        raise


def measured(new_files: dict[str, bytes], packages_root: str, skip: set[str], baseline: str = BASELINE,
             clock: Callable[[], float] = time.monotonic) -> tuple[Outcome, CheckRefused | None, dict]:
    """0.3.69 (MB-FABRIC-57): ``check`` with its time. Returns ``(outcome, refusal or None, timing)``.

    ``timing`` holds numbers, one result code and one flag only (``TIMING_KEYS``), never a file name or file text,
    so it can go in the audit and in the public result comment. ``loaded_checker`` is true when this call loaded
    the checker and its libraries (the first check after the App starts pays that once)."""
    loaded = sys.modules.get(CHECKER) is None
    started = clock()
    refusal: CheckRefused | None = None
    try:
        out = check(new_files, packages_root, skip, baseline)
    except CheckRefused as err:
        refusal, out = err, err.outcome or Outcome()
    elapsed = max(0, int(round((clock() - started) * 1000)))
    timing = {"elapsed_ms": elapsed, "live_files_read": out.estate_files,
              "live_files_unread": len(out.estate_unread), "entities_judged": out.checked,
              "result": refusal.code if refusal is not None else CHECK_OK, "loaded_checker": loaded}
    return out, refusal, timing


def _check(new_files: dict[str, bytes], packages_root: str, skip: set[str], baseline: str, out: Outcome) -> Outcome:
    hsl = _checker()
    assumptions, known = load_baseline(baseline)
    pkgs = []
    for name in sorted(new_files):
        try:
            pkgs.append((name, REQUEST + name, _parse(hsl, new_files[name])))
        except Exception as err:  # noqa: BLE001 - an unreadable package is refused, never passed
            raise CheckRefused("STATE_LENGTH_UNREADABLE",
                               f"{name} could not be read as one YAML mapping ({type(err).__name__}), so its "
                               "state text cannot be checked") from None
    live, out.estate_unread = live_estate(packages_root, set(skip) | set(new_files))
    estate = []
    for name, data in live:
        try:
            estate.append((name, LIVE + name, _parse(hsl, data)))
        except Exception as err:  # noqa: BLE001 - noted in the approval message, never silent
            out.estate_unread.append(f"{name} ({type(err).__name__})")
    out.estate_files = len(estate)
    pkgs = estate + pkgs
    risks: list[str] = []
    try:
        sensors, est = hsl.build_from(pkgs, assumptions)
        for s in sensors:
            if not s.path.startswith(REQUEST) or s.typed:
                continue
            out.checked += 1
            b = est.sensor_bound(s)
            verdict = ("invalid" if s.kind == "template_text" else "unbounded" if b.n >= hsl.INF
                       else "over" if b.n > LIMIT else "fits")
            if verdict == "fits":
                continue
            ident = f"{s.package}#{s.key}"
            if ident in known:
                out.known_kept.append(ident)
                continue
            size = {"invalid": "not a Home Assistant entity type",
                    "unbounded": "no upper limit"}.get(verdict, f"up to {b.n} characters")
            risks.append(f"{s.package}: {s.key} ({s.kind}) can pass 255: {size}")
    except CheckRefused:
        raise
    except Exception as err:  # noqa: BLE001 - a checker that cannot finish refuses
        raise CheckRefused("STATE_LENGTH_UNREADABLE",
                           f"the 255-character check could not finish ({type(err).__name__})") from None
    if risks:
        more = f"; and {len(risks) - MAX_SHOWN} more" if len(risks) > MAX_SHOWN else ""
        raise CheckRefused("STATE_TOO_LONG", "; ".join(risks[:MAX_SHOWN]) + more +
                           ". Home Assistant would show such a state as unknown; shorten it or move the long "
                           "text to an attribute")
    if out.known_kept:
        out.flags.append("255 check: keeps known long-text risks " + ", ".join(sorted(out.known_kept)[:MAX_SHOWN]))
    if out.estate_unread:
        extra = len(out.estate_unread) - MAX_SHOWN
        out.flags.append("255 check could not read " + ", ".join(out.estate_unread[:MAX_SHOWN])
                         + (f" and {extra} more" if extra > 0 else "")
                         + f"; what they define counts at the {assumptions['unknown_entity_state']}-character"
                         " assumption")
    return out
