"""0.3.77 (MB-FABRIC-35): move the old backup copies out of the packages folder into one dated archive folder.

One closed job, one owner tap, no restart. A request names nothing but itself: no path, no file, no pattern.

* What moves is decided here, by one exact rule on the file name (``RE_BACKUP``): a plain file directly in
  ``/config/packages`` whose name ends in ``.bak`` or ``.backup``, with at most four digits after it. Home Assistant
  loads none of these. Every other name stays: active packages, ``.disabled`` files, links, folders, hidden files.
* A backup that an Undo still needs stays where it is (the newest install of each file that was not undone).
* The archive is ``/config/.hbd_integrations/package_backups_<date>_<request id>``: the App's own hold folder of
  0.3.58, which already keeps old copies and never loses any. So this job needs no new permission.
* Every file is copied, written to the disk and read back before the first original is removed. A copy that is not
  exactly the same stops the job with every original still in place. Nothing is deleted that is not in the archive.
* The list the owner approved is kept in ``/data`` until the job is finished. After a power cut the same list goes on
  where it stopped; a file that changed meanwhile is left alone, and one whose copy cannot be proven freezes the App.
* When Home Assistant's own check complains afterwards, every file is put back.
"""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass

from . import approval
from .engine import (
    ABORTED,
    ALREADY_APPLIED,
    DRY_RUN_OK,
    FAILED_MANUAL,
    REFUSED,
    REJECTED,
    ROLLED_BACK,
    SUCCEEDED,
    TIMED_OUT,
    Result,
    Stopping,
)
from .integration_install import HOLD, InstallError, config_root
from .manifest import RE_REQUEST_ID, RE_SHA256, REQUESTERS, ManifestError
from .undo import _claims

SCHEMA = "house_brain_package_archive_request.v1"
RE_BACKUP = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._ -]{0,200}\.(?:bak|backup)[0-9]{0,4}")
RE_FOLDER = re.compile(r"package_backups_[0-9]{4}-[0-9]{2}-[0-9]{2}_[a-z0-9][a-z0-9-]{2,63}")
MAX_REQUEST_BYTES = 4096
MAX_ENTRIES = 2000
MAX_FILE_BYTES = 16 * 1024 * 1024
MAX_TOTAL_BYTES = 128 * 1024 * 1024
SPARE_BYTES = 256 * 1024 * 1024           # must stay free on the disk beside the copies
INTENT = "package_archive_pending.json"
INTENT_SCHEMA = "hbd_package_archive_pending.v1"
INTENT_FIELDS = {"schema", "request_id", "digest", "ledger_key", "tracking_issue", "reask_of", "folder", "files", "kept",
                 "left"}
MAX_INTENT_BYTES = 1024 * 1024


class ArchiveError(RuntimeError):
    """Plain words for the result; never a path outside the packages folder."""


@dataclass(frozen=True)
class ArchiveRequest:
    request_id: str
    requested_by: str
    tracking_issue: int
    digest: str


@dataclass(frozen=True)
class Plan:
    files: tuple[tuple[str, str, int], ...]   # (name, SHA-256, bytes), sorted by name
    kept: tuple[str, ...]                     # backups an Undo still needs
    left: tuple[str, ...]                     # backup names that are not plain files, or too big

    @property
    def total(self) -> int:
        return sum(size for _, _, size in self.files)


def is_request(raw_bytes: bytes) -> bool:
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("schema") == SCHEMA


def parse(raw_bytes: bytes) -> ArchiveRequest:
    if len(raw_bytes) > MAX_REQUEST_BYTES:
        raise ManifestError("TOO_LARGE")

    def _no_dupes(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ManifestError("DUPLICATE_KEY", str(key)[:40])
            out[key] = value
        return out

    try:
        data = json.loads(raw_bytes.decode("utf-8", errors="strict"), object_pairs_hook=_no_dupes)
    except ManifestError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as err:
        raise ManifestError("JSON") from err
    required = {"schema", "request_id", "requested_by", "tracking_issue"}
    if not isinstance(data, dict):
        raise ManifestError("TYPE")
    if data.get("schema") != SCHEMA:
        raise ManifestError("SCHEMA_VERSION")
    if required - set(data):
        raise ManifestError("MISSING_KEY", sorted(required - set(data))[0])
    if set(data) - required:
        raise ManifestError("UNKNOWN_KEY", sorted(set(data) - required)[0][:40])
    rid, issue = data["request_id"], data["tracking_issue"]
    if not isinstance(rid, str) or not RE_REQUEST_ID.fullmatch(rid):
        raise ManifestError("PATTERN", "request_id")
    if data["requested_by"] not in REQUESTERS:
        raise ManifestError("REQUESTER")
    if isinstance(issue, bool) or not isinstance(issue, int) or not 1 <= issue <= 10_000_000:
        raise ManifestError("RANGE", "tracking_issue")
    return ArchiveRequest(rid, data["requested_by"], issue, hashlib.sha256(raw_bytes).hexdigest())


# ---------------------------------------------------------------------------------------------- reading
def _read(path: str) -> bytes | None:
    """The bytes of one plain, unshared file; None when it is not there. Never follows a link."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as err:
        raise ArchiveError("a link or an unreadable file" if err.errno == errno.ELOOP else "unreadable") from err
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise ArchiveError("not a plain file")
    with os.fdopen(fd, "rb") as fh:
        data = fh.read(MAX_FILE_BYTES + 1)
    if len(data) > MAX_FILE_BYTES:
        raise ArchiveError("too big")
    return data


def _sha(data: bytes | None) -> str | None:
    return None if data is None else hashlib.sha256(data).hexdigest()


def needed_by_undo(installs: list[dict], legacy: frozenset) -> set[str]:
    """Backup names of the newest install of each file that was not undone. An older install is never offered again;
    installs of the old Deployer never are (0.3.24), unless it cannot be told which those are ("*")."""
    claimed: set[str] = set()
    names: set[str] = set()
    for record in sorted(installs, key=lambda r: r.get("at", 0), reverse=True):
        mine = _claims(record)
        newest = not mine & claimed and not record.get("undone_by")
        claimed |= mine
        if newest and (record.get("request_id") not in legacy or "*" in legacy):
            paths = [f.get("backup_as") for f in record.get("files", [])] + [r["rename_to"] for r in record.get("retire", [])]
            names |= {str(p).rsplit("/", 1)[-1] for p in paths if p}
    return names


def make_plan(engine, legacy: frozenset) -> Plan:
    root = engine.pk.root
    if os.path.islink(root) or not os.path.isdir(root):
        raise ArchiveError("the packages folder is not there")
    names = sorted(os.listdir(root))
    if len(names) > MAX_ENTRIES:
        raise ArchiveError("too many files in the packages folder")
    needed = needed_by_undo(engine.j.installs(), legacy)
    files, kept, left, total = [], [], [], 0
    for name in names:
        if not RE_BACKUP.fullmatch(name):
            continue
        if name in needed:
            kept.append(name)
            continue
        try:
            data = _read(os.path.join(root, name))
        except ArchiveError:
            left.append(name)
            continue
        if data is None:
            continue
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ArchiveError("the backups are bigger than this job allows")
        files.append((name, hashlib.sha256(data).hexdigest(), len(data)))
    return Plan(tuple(files), tuple(kept), tuple(left))


# ---------------------------------------------------------------------------------------------- the approved list
def _intent_path(data_dir: str) -> str:
    return os.path.join(data_dir, INTENT)


def exists(data_dir: str) -> bool:
    return os.path.lexists(_intent_path(data_dir))


def _fsync_dir(folder: str) -> None:
    fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _write(path: str, data: bytes, mode: int, mtime_ns: int | None = None) -> None:
    """Whole or not at all: a hidden part file, on the disk, then renamed onto a name that must not exist."""
    folder, name = os.path.split(path)
    part = os.path.join(folder, f".{name}.part")
    try:
        os.unlink(part)                    # this job's own leftover from a power cut, never a finished copy
    except FileNotFoundError:
        pass
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fchmod(fd, mode)
        os.fsync(fd)
    if mtime_ns is not None:
        os.utime(part, ns=(mtime_ns, mtime_ns))
    if os.path.lexists(path):
        raise ArchiveError("the name is taken")
    os.rename(part, path)
    _fsync_dir(folder)


def save(data_dir: str, intent: dict) -> None:
    raw = (json.dumps(intent, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
    if set(intent) != INTENT_FIELDS or len(raw) > MAX_INTENT_BYTES:
        raise ArchiveError("the list does not fit")
    _write(_intent_path(data_dir), raw, 0o600)


def load(data_dir: str) -> dict:
    try:
        raw = _read(_intent_path(data_dir))
        data = json.loads((raw or b"").decode("utf-8"))
    except (ArchiveError, UnicodeDecodeError, ValueError, RecursionError) as err:
        raise ArchiveError("the kept list is unreadable") from err
    ok = (isinstance(data, dict) and set(data) == INTENT_FIELDS and data["schema"] == INTENT_SCHEMA
          and isinstance(data["request_id"], str) and RE_REQUEST_ID.fullmatch(data["request_id"])
          and isinstance(data["digest"], str) and RE_SHA256.fullmatch(data["digest"])
          and data["ledger_key"] == data["request_id"] and isinstance(data["reask_of"], str)
          and type(data["tracking_issue"]) is int
          and isinstance(data["folder"], str) and RE_FOLDER.fullmatch(data["folder"])
          and all(isinstance(data[k], list) and all(isinstance(n, str) for n in data[k]) for k in ("kept", "left"))
          and isinstance(data["files"], list) and 0 < len(data["files"]) <= MAX_ENTRIES
          and all(isinstance(f, list) and len(f) == 3 and isinstance(f[0], str) and RE_BACKUP.fullmatch(f[0])
                  and isinstance(f[1], str) and RE_SHA256.fullmatch(f[1]) and type(f[2]) is int for f in data["files"]))
    if not ok:
        raise ArchiveError("the kept list is not valid")
    return data


def clear(data_dir: str) -> None:
    try:
        os.unlink(_intent_path(data_dir))
    except FileNotFoundError:
        return
    _fsync_dir(data_dir)


def set_aside(data_dir: str) -> str:
    """An unreadable list gives no authority to move anything. It is kept under another name; every file is then
    either still in the packages folder or already in the archive with a proven copy, so nothing is lost."""
    name = f"{INTENT}.unreadable-{int(time.time())}"
    os.rename(_intent_path(data_dir), os.path.join(data_dir, name))
    _fsync_dir(data_dir)
    return name


# ---------------------------------------------------------------------------------------------- the job
def _question(plan: Plan, folder: str) -> str:
    text = (f"Moves {len(plan.files)} old backup copies ({plan.total / 1048576:.1f} MB) out of the packages folder into "
            f"/config/{HOLD}/{folder}. Home Assistant does not load these files. Each one is copied and checked first; "
            "nothing is deleted and nothing is restarted.")
    if plan.kept:
        text += f" {len(plan.kept)} stay, because an Undo still needs them."
    if plan.left:
        text += f" {len(plan.left)} stay, because they are not plain files."
    return text


def run(engine, req: ArchiveRequest, data_dir: str, dry_run: bool, legacy: frozenset, reask_of: str = "",
        now: float | None = None) -> Result:
    engine.j.audit(req.request_id, "RECEIVED", digest=req.digest, requested_by=req.requested_by)
    folder = time.strftime("package_backups_%Y-%m-%d_", time.localtime(now)) + req.request_id
    try:
        config = config_root(engine)
        plan = make_plan(engine, legacy)
        _free_enough(config, plan)
    except (ArchiveError, InstallError, OSError) as err:
        return Result(REFUSED, [f"old backups: {getattr(err, 'code', '') or err or type(err).__name__}"[:200]])
    facts = {"old_backups": len(plan.files), "bytes": plan.total, "kept_for_undo": list(plan.kept), "left": list(plan.left),
             "archive": f"/config/{HOLD}/{folder}"}
    if not plan.files:
        return Result(ALREADY_APPLIED, ["there is no old backup to move"], facts)
    timeout = engine.s.timing.approval_timeout
    if dry_run:
        outcome = engine._ask(req.request_id, "DRYRUN", "House Brain Deployer: DRY RUN (nothing will change)",
                              _question(plan, folder), timeout)
        if outcome != approval.APPROVE:
            return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome], facts)
        return Result(DRY_RUN_OK, [], facts)
    outcome = engine._ask(req.request_id, "DEPLOY", "House Brain Deployer: put the old backups away?",
                          _question(plan, folder), timeout)
    if outcome != approval.APPROVE:
        return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome], facts)
    try:
        if make_plan(engine, legacy) != plan:
            return Result(ABORTED, ["the backups changed while waiting for the approval; nothing was moved"], facts)
        problems = engine.strict_config_check()
        if problems:
            return Result(ABORTED, ["Home Assistant's check was not clean before the move; nothing was moved"] + problems,
                          facts)
        intent = {"schema": INTENT_SCHEMA, "request_id": req.request_id, "digest": req.digest,
                  "ledger_key": req.request_id, "tracking_issue": req.tracking_issue, "reask_of": reask_of,
                  "folder": folder, "files": [list(f) for f in plan.files], "kept": list(plan.kept),
                  "left": list(plan.left)}
        engine.pk.check_writer()
        save(data_dir, intent)
    except (ArchiveError, OSError) as err:
        return Result(ABORTED, [f"nothing was moved: {err or type(err).__name__}"[:200]], facts)
    return work(engine, intent)


def _free_enough(config: str, plan: Plan) -> None:
    disk = os.statvfs(config)
    if disk.f_bavail * disk.f_frsize < plan.total + SPARE_BYTES:
        raise ArchiveError("not enough free space on the disk for the copies")


def _pause(engine) -> None:
    if engine.s.should_stop is not None and engine.s.should_stop():
        raise Stopping("old backups")       # the kept list goes on at the next start
    engine.pk.check_writer()


def work(engine, intent: dict) -> Result:
    """Copy and prove everything, then remove the originals. Safe to run again from any point."""
    packages, hold = engine.pk.root, os.path.join(config_root(engine), HOLD)
    archive = os.path.join(hold, intent["folder"])
    facts = {"old_backups": len(intent["files"]), "archive": f"/config/{HOLD}/{intent['folder']}",
             "kept_for_undo": intent["kept"], "left": intent["left"]}
    changed: list[str] = []
    moved: list[tuple[str, str]] = []
    try:
        for folder in (hold, archive):
            _pause(engine)
            if not os.path.lexists(folder):
                os.mkdir(folder, 0o755)
                _fsync_dir(os.path.dirname(folder))
            if os.path.islink(folder) or not os.path.isdir(folder):
                raise ArchiveError("the archive folder is not a folder")
        index = (json.dumps({"request_id": intent["request_id"], "files": intent["files"]}, indent=1) + "\n").encode("utf-8")
        facts["index"] = f"INDEX-{hashlib.sha256(index).hexdigest()[:12]}.json"
        _keep(os.path.join(archive, facts["index"]), index, 0o644)
        lost: list[str] = []
        for name, sha, _ in intent["files"]:
            _pause(engine)
            source, copy = os.path.join(packages, name), os.path.join(archive, name)
            data = _read(source)
            if data is None:
                if _sha(_read(copy)) != sha:
                    lost.append(name)       # not in the packages folder and no proven copy: someone else moved it
                else:
                    moved.append((name, sha))
            elif _sha(data) != sha:
                changed.append(name)
            else:
                info = os.stat(source, follow_symlinks=False)
                _keep(copy, data, stat.S_IMODE(info.st_mode), info.st_mtime_ns)
                moved.append((name, sha))
        if lost:
            return Result(FAILED_MANUAL, ["not in the packages folder and not in the archive: " + ", ".join(lost[:10])], facts)
    except (ArchiveError, OSError) as err:
        return Result(ABORTED, [f"a copy could not be made or proven, so no original was removed: "
                                f"{err or type(err).__name__}"[:300]], facts)
    engine.j.audit(intent["request_id"], "BACKUP_OK", archive=facts["archive"], files=len(moved))
    for name, sha in moved:
        _pause(engine)
        try:
            source = os.path.join(packages, name)
            data = _read(source)
            if data is None:
                continue
            if _sha(data) != sha or _sha(_read(os.path.join(archive, name))) != sha:
                changed.append(name)
                continue
            os.unlink(source)
        except (ArchiveError, OSError):
            changed.append(name)
    _fsync_dir(packages)
    gone = [(n, s) for n, s in moved if n not in changed]
    problems = engine.strict_config_check()
    if problems:
        return _put_back(engine, packages, archive, gone, ["Home Assistant's check complained afterwards"] + problems, facts)
    unproven = [n for n, s in gone if _try_sha(os.path.join(archive, n)) != s]
    if unproven:
        return Result(FAILED_MANUAL, ["the archive copy is not right any more: " + ", ".join(unproven[:10])], facts)
    facts.update(moved=len(gone), left_changed=sorted(set(changed)))
    engine.j.audit(intent["request_id"], "PACKAGE_TIDY_DONE", operation="archive_old_backups", moved=len(gone))
    reasons = [f"{len(gone)} old backups are now in {facts['archive']}; every copy was read back and is the same"]
    if changed:
        reasons.append(f"{len(set(changed))} stayed, because they changed meanwhile: " + ", ".join(sorted(set(changed))[:10]))
    return Result(SUCCEEDED, reasons, facts)


def _keep(path: str, data: bytes, mode: int, mtime_ns: int | None = None) -> None:
    """Write a file of the archive unless exactly it is there; read it back from the disk; never overwrite another."""
    if _read(path) is None:
        _write(path, data, mode, mtime_ns)
    if _read(path) != data:
        raise ArchiveError(f"{os.path.basename(path)} is not the same in the archive")


def _try_sha(path: str) -> str | None:
    try:
        return _sha(_read(path))
    except (ArchiveError, OSError):
        return None


def _put_back(engine, packages: str, archive: str, gone: list[tuple[str, str]], reasons: list[str], facts: dict) -> Result:
    """The copies stay in the archive as well."""
    missing = []
    for name, sha in gone:
        engine.pk.check_writer()
        source, copy = os.path.join(packages, name), os.path.join(archive, name)
        try:
            data = _read(copy)
            if data is None or _sha(data) != sha:
                raise ArchiveError("no proven copy")
            info = os.stat(copy, follow_symlinks=False)
            _keep(source, data, stat.S_IMODE(info.st_mode), info.st_mtime_ns)
        except (ArchiveError, OSError):
            missing.append(name)
    if missing:
        return Result(FAILED_MANUAL, reasons + ["not put back: " + ", ".join(missing[:10])], facts)
    return Result(ROLLED_BACK, reasons + ["every backup is back in the packages folder"], facts)
