"""0.3.75 (MB-COORD-141): one Approve tap for an update of a service on the Sessions MacBook. One closed request kind.

Owner 2026-12-23: "Build it but also run it thru the improvement prompt". Design and reviews:
``docs/validation/MACBOOK_PASSWORD_FREE_INSTALL_DESIGN_REVIEW_2026-12-23.md`` and
``docs/validation/MACBOOK_PHONE_INSTALL_BUILD_DESIGN_REVIEW_2026-12-24.md``.

``house_brain_mac_install_request.v1`` names a service (three are possible), the commit on main to install and the
commit that is installed now. It carries no path, no file content and no command. The Deployer reads the files at both
commits itself, shows the owner what changes, and after Approve writes one signed note (``mac_note``) that names every
file by SHA-256. It never contacts the MacBook: the note is shown on the Deployer's own status sensor, the MacBook
picks it up, checks all of it again and installs, or refuses. The note counts once, for one machine, for 30 minutes.

The signing key is made on this Pi, stays in /data (the App's private folder) and is never shown, logged or sent; only
the public half and its four words are. To go back to an older version, the request simply names the older commit.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from . import approval, mac_note, net
from .manifest import REQUESTERS, ManifestError

SCHEMA = "house_brain_mac_install_request.v1"
APPROVED = "MAC_INSTALL_APPROVED"
REFUSED_BEFORE_ASKING = "MAC_INSTALL_REFUSED"
HOST = "sessions"
REQUIRED = {"schema", "request_id", "requested_by", "tracking_issue", "service", "commit", "installed_commit",
            "review_record"}
RE_REVIEW = re.compile(r"^docs/validation/[A-Z0-9][A-Z0-9_]{3,100}_\d{4}-\d{2}-\d{2}\.md$")
RE_SUM_LINE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9_][A-Za-z0-9_.-]{0,60})$")
ONM_LIST = "ops/macbook/onm/lib.sha256"
NAMES = {"hb-research": "the research service", "hb-onm": "the maintenance investigator", "hb-pi-watch": "the Pi watch"}


class MacError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass(frozen=True)
class MacRequest:
    request_id: str
    requested_by: str
    tracking_issue: int
    digest: str
    service: str
    commit: str
    installed_commit: str
    review_record: str
    installed_fingerprint: str | None = None


def is_request(raw_bytes: bytes) -> bool:
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("schema") == SCHEMA


def parse(raw_bytes: bytes) -> MacRequest:
    if len(raw_bytes) > 4096:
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
    if not isinstance(data, dict):
        raise ManifestError("TYPE")
    if data.get("schema") != SCHEMA:
        raise ManifestError("SCHEMA_VERSION")
    if REQUIRED - set(data):
        raise ManifestError("MISSING_KEY", sorted(REQUIRED - set(data))[0])
    extra = set(data) - REQUIRED - {"installed_fingerprint"}
    if extra:
        raise ManifestError("UNKNOWN_KEY", sorted(extra)[0][:40])
    if data["requested_by"] not in REQUESTERS:
        raise ManifestError("REQUESTER")
    issue = data["tracking_issue"]
    if isinstance(issue, bool) or not isinstance(issue, int) or not 1 <= issue <= 10_000_000:
        raise ManifestError("RANGE", "tracking_issue")
    for key, pattern in (("request_id", mac_note.RE_REQUEST_ID), ("commit", mac_note.RE_COMMIT),
                         ("installed_commit", mac_note.RE_COMMIT), ("review_record", RE_REVIEW)):
        if not isinstance(data[key], str) or not pattern.fullmatch(data[key]):
            raise ManifestError("PATTERN", key)
    if not isinstance(data["service"], str) or data["service"] not in mac_note.SERVICES:
        raise ManifestError("PATTERN", "service")
    seen = data.get("installed_fingerprint")
    if seen is not None and (not isinstance(seen, str) or not mac_note.RE_SHA256.fullmatch(seen)):
        raise ManifestError("PATTERN", "installed_fingerprint")
    return MacRequest(data["request_id"], data["requested_by"], issue, hashlib.sha256(raw_bytes).hexdigest(),
                      data["service"], data["commit"], data["installed_commit"], data["review_record"], seen)


class Store:
    """The signing key and the one note that may be waiting for the MacBook, in the App's private folder."""

    def __init__(self, data_dir: str) -> None:
        self.dir = os.path.join(data_dir, "mac_install")
        self.key_path = os.path.join(self.dir, "signing.key")
        self.note_path = os.path.join(self.dir, "note.json")

    def _write(self, path: str, data: bytes) -> None:
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        tmp = path + ".tmp"
        if os.path.lexists(tmp):
            os.unlink(tmp)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        folder = os.open(self.dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)

    def key(self) -> Ed25519PrivateKey:
        """Made once. An unreadable key is never replaced silently: the MacBook would stop trusting this Deployer."""
        try:
            with open(self.key_path, "rb") as fh:
                raw = fh.read(64)
        except FileNotFoundError:
            raw = Ed25519PrivateKey.generate().private_bytes(
                serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
            self._write(self.key_path, raw)
        if len(raw) != 32:
            raise MacError("MAC_KEY_UNREADABLE", "the MacBook signing key file is damaged")
        net.register_secret(base64.b64encode(raw).decode())
        net.register_secret(raw.hex())
        return Ed25519PrivateKey.from_private_bytes(raw)

    def public(self) -> bytes:
        return self.key().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    def sign(self, note: bytes, now: float) -> None:
        sig = base64.b64encode(self.key().sign(mac_note.signed_bytes(note))).decode()
        body = json.loads(note)
        self._write(self.note_path, json.dumps({"note": note.decode("ascii"), "sig": sig, "saved_at": int(now),
                                                "expires_at": body["expires_at"],
                                                "request_id": body["request_id"]}).encode())

    def last_request(self) -> str:
        """The request the newest note was signed for, used or not."""
        try:
            with open(self.note_path, encoding="utf-8") as fh:
                return str(json.load(fh)["request_id"])
        except (OSError, ValueError, KeyError, TypeError):
            return ""

    def waiting(self, now: float) -> dict | None:
        """The signed note that still counts, or None. A damaged file is the same as none: a new Approve is needed."""
        try:
            with open(self.note_path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if now <= data["expires_at"] and isinstance(data["note"], str) else None
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def shown(self, now: float, notify_service: str) -> dict:
        """What the status sensor shows. Everything here is public: nobody can make a note from it."""
        try:
            public = self.public()
        except Exception as err:  # noqa: BLE001 - never breaks the status post; the problem itself is shown
            return {"key": None, "problem": getattr(err, "code", type(err).__name__), "note": None, "sig": None}
        note = self.waiting(now)
        return {"key": base64.b64encode(public).decode(), "words": mac_note.key_words(public),
                "note": note["note"] if note else None, "sig": note["sig"] if note else None,
                "notify": notify_service}


def _names(gh, service: str, commit: str) -> list[str]:
    """The files a service is made of at ``commit``: a fixed list for two of them, the whole folder for research."""
    if service == "hb-pi-watch":
        return [mac_note.SERVICES[service]["needs"]]
    if service == "hb-onm":
        raw = gh.read_file(ONM_LIST, commit)
        rows = [RE_SUM_LINE.fullmatch(x) for x in raw.decode("ascii", "replace").splitlines() if x.strip()]
        if not rows or not all(rows):
            raise MacError("FILE_LIST", ONM_LIST)
        return [m.group(2) for m in rows]
    names = []
    todo = [""]
    while todo:
        rel = todo.pop()
        path = mac_note.SERVICES[service]["source"] + ("/" + rel.rstrip("/") if rel else "")
        for item in gh.list_folder(path, commit):
            name, kind = item.get("name"), item.get("type")
            if kind == "dir" and not rel and isinstance(name, str) and name != "__pycache__":
                todo.append(name + "/")
            elif kind == "file" and isinstance(name, str):
                names.append(rel + name)
            else:
                raise MacError("FILE_LIST", f"unexpected {kind} {rel}{name}"[:100])
            if len(names) + len(todo) > mac_note.MAX_FILES:
                raise MacError("FILE_LIST", "too many files")
    return names


def read_version(gh, service: str, commit: str, cache: dict) -> tuple[dict[str, bytes], bytes]:
    """(files, unit) of a service at a commit. ``cache`` keeps bytes already read (same commit and path)."""
    source = mac_note.SERVICES[service]["source"]
    names = _names(gh, service, commit)
    mac_note.check_names(service, names)

    def get(path: str, limit: int) -> bytes:
        if (commit, path) not in cache:
            data = gh.read_file(path, commit)
            if not isinstance(data, bytes) or len(data) > limit:
                raise MacError("FILE_SIZE", path[-80:])
            cache[(commit, path)] = data
        return cache[(commit, path)]

    files = {n: get(f"{source}/{n}", mac_note.MAX_FILE_BYTES) for n in names}
    if sum(map(len, files.values())) > mac_note.MAX_TOTAL_BYTES:
        raise MacError("FILE_SIZE", "together")
    if service == "hb-onm":      # the repository's own checksum list must agree with the repository's files
        listed = dict(reversed(line.split("  ")) for line in
                      get(ONM_LIST, 20_000).decode("ascii").splitlines() if line.strip())
        wrong = sorted(n for n in files if hashlib.sha256(files[n]).hexdigest() != listed.get(n))
        if wrong:
            raise MacError("CHECKSUM_LIST", f"{ONM_LIST} is out of date for {wrong[0]}")
    return files, get(f"{mac_note.UNIT_SOURCE}/{mac_note.unit_name(service)}", mac_note.MAX_UNIT_BYTES)


def _hashes(files: dict[str, bytes]) -> dict[str, str]:
    return {n: hashlib.sha256(b).hexdigest() for n, b in files.items()}


def prepare(gh, req: MacRequest) -> dict:
    """Everything read and checked before the owner is asked anything."""
    for commit in {req.commit, req.installed_commit}:
        if not gh.is_ancestor(commit, "main"):
            raise MacError("NOT_ON_MAIN", f"{commit[:10]} is not merged")
    try:
        review = gh.read_file(req.review_record, "main").decode("utf-8", "replace")
    except net.NetError as err:
        raise MacError("REVIEW_MISSING", req.review_record) from err
    source = mac_note.SERVICES[req.service]["source"]
    cache: dict = {}
    new, new_unit = read_version(gh, req.service, req.commit, cache)
    old, old_unit = read_version(gh, req.service, req.installed_commit, cache)
    new_h, old_h = _hashes(new), _hashes(old)
    changed = sorted(n for n in set(new_h) | set(old_h) if new_h.get(n) != old_h.get(n))
    unit_keys = mac_note.unit_changes(old_unit, new_unit)
    fingerprint = mac_note.fingerprint(old_h)
    known_start = req.installed_fingerprint in (None, fingerprint)
    if req.installed_fingerprint == mac_note.fingerprint(new_h) and not known_start:
        raise MacError("WRONG_START", "the files said to be installed are the new version itself")
    # An unknown start hides what changes, so the review must always name the service then.
    if (changed or unit_keys or not known_start) and source not in review and mac_note.unit_name(req.service) not in review:
        raise MacError("REVIEW_IS_FOR_SOMETHING_ELSE", f"{req.review_record} does not name {source}")
    back = req.commit != req.installed_commit and gh.is_ancestor(req.commit, req.installed_commit)
    return {"new": new, "new_unit": new_unit, "changed": changed, "unit_keys": unit_keys, "back": back,
            "expected_unit": hashlib.sha256(old_unit).hexdigest(),
            "expected_installed": req.installed_fingerprint or fingerprint,
            "known_start": known_start}


def message(req: MacRequest, plan: dict) -> tuple[str, str]:
    what = NAMES[req.service]
    names = [n for n in plan["changed"][:5]]
    more = len(plan["changed"]) - len(names)
    lines = [f"{req.request_id} from {req.requested_by}"]
    if not plan["changed"] and not plan["unit_keys"] and plan["known_start"]:
        title = "MacBook practice run?"
        lines.append(f"A practice run for {what} on the Sessions MacBook. Every check runs; nothing changes.")
    elif not plan["known_start"]:       # comparing with installed_commit would mislead, so that is not shown
        title = f"MacBook: replace all files of {what}?"
        lines.append(f"The files of {what} on the Sessions MacBook match no saved version, so I cannot show what changes "
                     f"or whether they are newer. All {len(plan['new'])} files are replaced with the saved version below. "
                     "A copy of what is there is kept. No password needed.")
        if plan["unit_keys"]:
            lines.append(f"- service settings: {', '.join(plan['unit_keys'])}")
    else:
        title = f"MacBook: go back to the older version of {what}?" if plan["back"] else f"MacBook: update {what}?"
        lines.append(f"{'Go back to an older version of' if plan['back'] else 'Update'} {what} on the Sessions MacBook. "
                     "No password needed.")
        if names:
            lines.append(f"- changed files: {', '.join(names)}" + (f" and {more} more" if more else ""))
        if plan["unit_keys"]:
            lines.append(f"- service settings: {', '.join(plan['unit_keys'])}")
    if plan["changed"] or plan["unit_keys"] or not plan["known_start"]:
        lines.append("- only this service restarts. The MacBook watches it for 90 seconds and puts the old version "
                     "back if it stops")
    start = f"from main {req.installed_commit[:10]} to" if plan["known_start"] else "to main"
    lines.append(f"- {start} {req.commit[:10]}, reviewed in "
                 f"{req.review_record.rsplit('/', 1)[-1]}")
    lines.append("You get one message with the result.")
    return title, "\n".join(lines)


def run(engine, req: MacRequest, dry_run: bool, store: Store, now=time.time):
    from .engine import REJECTED, TIMED_OUT, Result

    engine.j.audit(req.request_id, "RECEIVED", digest=req.digest, requested_by=req.requested_by, kind="mac_install")
    try:
        plan = prepare(engine.gh, req)
        mac_note.build(host=HOST, request_id=req.request_id, service=req.service, commit=req.commit,
                       now=int(now()), **_note_fields(plan))     # proves the note fits before anyone is asked
        store.public()
    except net.NetError as err:
        if err.status != 404:
            raise                   # GitHub hiccup: the next poll tries again; nothing is recorded or asked
        return Result(REFUSED_BEFORE_ASKING, ["stopped before asking: GitHub does not have a commit or file this "
                                              "request names"], {"error": "NOT_FOUND"})
    except (MacError, mac_note.NoteError) as err:
        return Result(REFUSED_BEFORE_ASKING, [f"stopped before asking: {net.redact(str(err))[:200]}"],
                      {"error": err.code})
    title, text = message(req, plan)
    outcome = engine._ask(req.request_id, "DEPLOY", f"House Brain Deployer: {title}", text,
                          engine.s.timing.approval_timeout)
    if outcome != approval.APPROVE:
        return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome])
    facts = {"service": req.service, "commit": req.commit, "changed": plan["changed"],
             "service_settings": plan["unit_keys"], "files": len(plan["new"])}
    if dry_run:
        return Result("DRY_RUN_OK", ["Dry-run mode: nothing was signed."], facts)
    note = mac_note.build(host=HOST, request_id=req.request_id, service=req.service, commit=req.commit,
                          now=int(now()), **_note_fields(plan))
    store.sign(note, now())
    engine.j.audit(req.request_id, "MAC_NOTE_SIGNED", note_sha256=hashlib.sha256(note).hexdigest())
    return Result(APPROVED, ["Approved. The MacBook installs it within about 2 minutes and sends you the result. If no "
                             "message comes in 30 minutes, nothing was installed and the approval has ended."],
                  {**facts, "approval_ends_at": json.loads(note)["expires_at"]})


def already_signed(req: MacRequest, still_counts: bool = True):
    """The owner approved this and the note was signed; only the record is missing. Never ask twice."""
    from .engine import Result
    return Result(APPROVED, ["You approved this before the Deployer restarted, and the approval was passed on. The "
                             "MacBook's own message says whether it was installed."
                             + ("" if still_counts else " If none came, the 30 minutes ran out and nothing was "
                                "installed: Claude can ask again.")],
                  {"service": req.service, "commit": req.commit, "finished_after_restart": True})


def _note_fields(plan: dict) -> dict:
    return {"files": {n: [hashlib.sha256(b).hexdigest(), len(b)] for n, b in plan["new"].items()},
            "unit": [hashlib.sha256(plan["new_unit"]).hexdigest(), len(plan["new_unit"])],
            "expected_installed": plan["expected_installed"], "expected_unit": plan["expected_unit"]}
