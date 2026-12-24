"""House Brain MacBook installs: the signed note both sides agree on (MB-COORD-141).

One file, two homes, byte for byte the same (``tests/test_mac_install_macbook.py`` checks it):
  * ``apps/house_brain_deployer/hbd/mac_note.py``   the Deployer writes and signs the note after the owner's Approve;
  * ``ops/macbook/mac-install/mac_note.py``         the MacBook installer checks it.
Standard library only, no I/O. Everything here is a pure function, so both sides decide the same way.

The note names one host, one request, one service, the exact files (SHA-256 and size), what must be installed now, and
when it stops counting. It holds no secret: anyone may read it, only the Deployer's key can make one.
Design: docs/validation/MACBOOK_PASSWORD_FREE_INSTALL_DESIGN_REVIEW_2026-12-23.md
"""
from __future__ import annotations

import hashlib
import json
import re

SCHEMA = "house_brain_mac_install_approval.v1"
DOMAIN = b"house_brain_mac_install_approval.v1\n"   # signed in front of the note, so no other signature fits
HOSTS = frozenset({"sessions"})
LIFETIME_SECONDS = 30 * 60
CLOCK_SLACK_SECONDS = 120
MAX_NOTE_BYTES = 14_000      # Home Assistant's recorder keeps at most 16 KiB of attributes per state
MAX_FILES = 80
MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 4_000_000
MAX_UNIT_BYTES = 32_768

# The only services this route can update. ``live`` is swapped as one whole folder. ``source`` is where the files
# come from in the repository; ``unit`` is the service file. A new service, account, firewall, key or package is not
# an update and stays on the password route.
SERVICES = {
    "hb-research": {"live": "/opt/house-brain/research/research", "source": "services/house-brain-research/research",
                    "needs": "service.py"},
    "hb-onm": {"live": "/opt/house-brain/onm/lib", "source": "services/house-brain-onm", "needs": "service.py"},
    "hb-pi-watch": {"live": "/opt/house-brain/pi-watch", "source": "services/pi-watchdog-macbook",
                    "needs": "pi_watchdog_tuya.py"},
}
UNIT_SOURCE = "ops/macbook/systemd"

RE_REQUEST_ID = re.compile(r"^[a-z0-9][a-z0-9-]{7,63}$")
RE_SHA256 = re.compile(r"^[0-9a-f]{64}$")
RE_COMMIT = re.compile(r"^[0-9a-f]{40}$")
# One optional folder level (research/_vendor). No leading dot, so no hidden file and no "..".
RE_NAME = re.compile(r"^(?:[A-Za-z0-9_][A-Za-z0-9_-]{0,40}/)?[A-Za-z0-9_][A-Za-z0-9_.-]{0,60}$")
NOTE_KEYS = {"schema", "host", "request_id", "service", "commit", "files", "unit", "expected_installed",
             "expected_unit", "issued_at", "expires_at"}

# A service file may change only in these keys: restart and timing behavior, memory and CPU limits, and its own
# description. Anything about who it runs as, what it runs, or what it may reach needs the password.
UNIT_KEYS = frozenset({"Restart", "RestartSec", "RestartSteps", "RestartMaxDelaySec", "RestartPreventExitStatus",
                       "TimeoutStopSec", "TimeoutStartSec", "MemoryMax", "CPUQuota", "Description", "Documentation"})


class NoteError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail


def unit_name(service: str) -> str:
    return f"{service}.service"


def fingerprint(files: dict[str, str]) -> str:
    """One hash for a whole folder: every relative name with its SHA-256."""
    return hashlib.sha256("".join(f"{n} {files[n]}\n" for n in sorted(files)).encode()).hexdigest()


def canonical(note: dict) -> bytes:
    return json.dumps(note, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def signed_bytes(note_bytes: bytes) -> bytes:
    return DOMAIN + note_bytes


def key_words(public_key: bytes) -> str:
    """The Deployer key as four easy words (a proquint of 64 bits of its hash), for a person or a command to compare."""
    if len(public_key) != 32:
        raise NoteError("KEY_SIZE")
    con, vow = "bdfghjklmnprstvz", "aiou"
    raw = hashlib.sha256(b"house_brain_mac_install_key\n" + public_key).digest()[:8]
    words = []
    for i in range(0, 8, 2):
        v = raw[i] << 8 | raw[i + 1]
        words.append(con[v >> 12] + vow[v >> 10 & 3] + con[v >> 6 & 15] + vow[v >> 4 & 3] + con[v & 15])
    return "-".join(words)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _entry(value, limit: int) -> bool:
    return (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str)
            and RE_SHA256.fullmatch(value[0]) is not None and _is_int(value[1]) and 0 <= value[1] <= limit)


def check_names(service: str, names) -> None:
    names = list(names)
    if not 1 <= len(names) <= MAX_FILES:
        raise NoteError("FILE_COUNT", str(len(names)))
    for name in names:
        if not isinstance(name, str) or not RE_NAME.fullmatch(name) or name.endswith((".pyc", ".pth")):
            raise NoteError("FILE_NAME", str(name)[:60])
    if len({n.lower() for n in names}) != len(names):
        raise NoteError("FILE_NAME", "two names differ only by case")
    tops = {n for n in names if "/" not in n}
    if tops & {n.split("/", 1)[0] for n in names if "/" in n}:
        raise NoteError("FILE_NAME", "a file and a folder share a name")
    if SERVICES[service]["needs"] not in names:
        raise NoteError("MAIN_FILE_MISSING", SERVICES[service]["needs"])


def build(*, host: str, request_id: str, service: str, commit: str, files: dict, unit: list, expected_installed: str,
          expected_unit: str, now: int) -> bytes:
    note = {"schema": SCHEMA, "host": host, "request_id": request_id, "service": service, "commit": commit,
            "files": files, "unit": unit, "expected_installed": expected_installed, "expected_unit": expected_unit,
            "issued_at": int(now), "expires_at": int(now) + LIFETIME_SECONDS}
    raw = canonical(note)
    parse(raw, host=host, now=now)
    return raw


def parse(raw: bytes, *, host: str, now: float) -> dict:
    """The one strict reading of a note. The signature is checked by the caller BEFORE this is called."""
    if len(raw) > MAX_NOTE_BYTES:
        raise NoteError("NOTE_TOO_LARGE")

    def no_dupes(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise NoteError("NOTE_SHAPE", "duplicate key")
            out[key] = value
        return out

    try:
        note = json.loads(raw.decode("ascii"), object_pairs_hook=no_dupes)
    except NoteError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as err:
        raise NoteError("NOTE_SHAPE") from err
    if not isinstance(note, dict) or set(note) != NOTE_KEYS or note["schema"] != SCHEMA or canonical(note) != raw:
        raise NoteError("NOTE_SHAPE")
    if not isinstance(note["host"], str) or note["host"] not in HOSTS or note["host"] != host:
        raise NoteError("OTHER_MACHINE", str(note["host"])[:40])
    if not isinstance(note["request_id"], str) or not RE_REQUEST_ID.fullmatch(note["request_id"]):
        raise NoteError("NOTE_SHAPE", "request_id")
    if not isinstance(note["service"], str) or note["service"] not in SERVICES:
        raise NoteError("SERVICE_NOT_ALLOWED", str(note["service"])[:40])
    if not isinstance(note["commit"], str) or not RE_COMMIT.fullmatch(note["commit"]):
        raise NoteError("NOTE_SHAPE", "commit")
    for key in ("expected_installed", "expected_unit"):
        if not isinstance(note[key], str) or not RE_SHA256.fullmatch(note[key]):
            raise NoteError("NOTE_SHAPE", key)
    if not isinstance(note["files"], dict):
        raise NoteError("NOTE_SHAPE", "files")
    check_names(note["service"], note["files"])
    if not all(_entry(v, MAX_FILE_BYTES) for v in note["files"].values()) or not _entry(note["unit"], MAX_UNIT_BYTES):
        raise NoteError("NOTE_SHAPE", "file entry")
    if sum(v[1] for v in note["files"].values()) > MAX_TOTAL_BYTES:
        raise NoteError("TOO_LARGE")
    issued, expires = note["issued_at"], note["expires_at"]
    if not _is_int(issued) or not _is_int(expires) or not 0 < expires - issued <= LIFETIME_SECONDS:
        raise NoteError("NOTE_SHAPE", "times")
    if now > expires:
        raise NoteError("EXPIRED")
    if issued > now + CLOCK_SLACK_SECONDS:
        raise NoteError("NOT_YET_VALID", "the clocks of the two machines differ")
    return note


def _unit_lines(raw: bytes) -> tuple[list[str], dict[tuple[str, str], list[str]]]:
    """(every line that may not change, {(section, key): values} for the keys that may)."""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise NoteError("UNIT_TEXT") from err
    if len(raw) > MAX_UNIT_BYTES or any(ord(c) < 32 and c not in "\n\t" for c in text):
        raise NoteError("UNIT_TEXT")
    fixed: list[str] = []
    free: dict[tuple[str, str], list[str]] = {}
    section = ""
    for line in text.split("\n"):
        stripped = line.strip()
        if stripped.endswith("\\"):
            raise NoteError("UNIT_TEXT", "a continued line is not supported")   # it could hide a second setting
        if not stripped or stripped[0] in "#;":
            continue
        if stripped.startswith("["):
            section = stripped
            fixed.append(stripped)
            continue
        key, eq, value = stripped.partition("=")
        if eq and key.strip() in UNIT_KEYS:
            free.setdefault((section, key.strip()), []).append(value.strip())
        else:
            fixed.append(stripped)
    return fixed, free


def unit_changes(old: bytes, new: bytes) -> list[str]:
    """The keys a service file changes; raises UNIT_CHANGE_NEEDS_PASSWORD when anything else differs."""
    old_fixed, old_free = _unit_lines(old)
    new_fixed, new_free = _unit_lines(new)
    if old_fixed != new_fixed:
        extra = [x for x in new_fixed if x not in old_fixed] or [x for x in old_fixed if x not in new_fixed]
        raise NoteError("UNIT_CHANGE_NEEDS_PASSWORD", (extra or ["the order of lines"])[0][:80])
    return sorted({key for (_, key) in set(old_free) | set(new_free)
                   if any(old_free.get((s, key)) != new_free.get((s, key))
                          for s in {s for s, k in set(old_free) | set(new_free) if k == key})})
