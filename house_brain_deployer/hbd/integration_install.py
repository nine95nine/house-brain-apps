"""0.3.58: install ONE fixed custom integration (the weather add-on) from merged code, after two owner taps.

Owner, 2026-12-14 ("Figure it out" at 03:07Z, then "Go with your pics" at 03:10Z on the pick "build it, and let
0.3.2 wait for it"): the weather add-on (``custom_components/hb_weather_observer``) should reach the Pi without his
manual Studio Code steps. Until now it was "installed by the owner from the reviewed archive, never by the
Deployer" (an AI-written rule from 2026-10-24, #1136; the owner never set it).

One closed request kind, ``house_brain_integration_install_request.v1``. Nothing in the request can name a path,
an integration or a file: the domain, the 15 files and the repository path each comes from are literals here and
match ``tools/supplementary_weather/build_observer.py`` (a test keeps the two equal). The request only pins WHICH
merged commit, the version its manifest must carry, the SHA-256 of the whole file set, and the version that must be
live now.

Real run (owner Approve on DEPLOY, then on RESTART):
  1. read the 15 files at the commit (which must be on the allowed branch), check sizes, the manifest's domain and
     version, the file-set hash, and that every ``.py`` compiles (compiled, never run) and every ``.json`` parses;
  2. inspect the live copy: no links or special files, the version it reports must be the one the request expects;
  3. ask DEPLOY; re-inspect; strict config check; Home Assistant RUNNING; note which config entries are loaded;
  4. partial backup; status marker; durable intent in this App's /data (NOT txn.json: the package recovery
     validates that file strictly as a package transaction);
  5. write the new copy to ``/homeassistant/.hbd_integrations/<id>.stage`` and verify it; move the live copy to
     ``<id>.previous`` and the new copy into place (two same-filesystem renames); verify;
  6. config check (a failure puts the old copy back); ask RESTART (no Approve puts the old copy back);
  7. restart; health = RUNNING, Home Assistant reports the new version for the integration, every config entry
     that was loaded before is loaded again, and no unhandled error from the integration's own code or from
     Home Assistant's loader/setup in the log;
  8. a failed health check puts the old copy back and restarts once more on its own (said in the DEPLOY ask).
Nothing is ever deleted: the old copy stays in ``<id>.previous`` after success, and a failed new copy is moved to
``<id>.failed``. Copies live OUTSIDE ``custom_components`` because Home Assistant loads every folder there that holds
a manifest.json (loader._get_custom_components).

Recovery (poll start, before any new request) never moves forward: before the restart it puts the old copy back;
after the restart it runs the health check; any state it cannot identify exactly ends in FAILED_MANUAL and a freeze.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import time
from dataclasses import dataclass, field

from . import approval
from .engine import (ABORTED, ALREADY_APPLIED, DRY_RUN_BLOCKED, DRY_RUN_OK, FAILED_MANUAL, REFUSED, REJECTED,
                     ROLLED_BACK, ROLLED_BACK_RESTARTED, SUCCEEDED, TIMED_OUT, Result, Stopping)
from .manifest import RE_REF, RE_REQUEST_ID, RE_SHA1, RE_SHA256, REQUESTERS, ManifestError

SCHEMA = "house_brain_integration_install_request.v1"
DOMAIN = "hb_weather_observer"
LABEL = "weather add-on"
_CANDIDATE = "production/candidates/supplementary-weather/custom_components/hb_weather_observer/"
_TOOLS = "tools/supplementary_weather/"
# installed name -> repository path at the request's commit (identical to build_observer.build()).
SOURCES: dict[str, str] = {
    "__init__.py": _CANDIDATE + "__init__.py",
    "manifest.json": _CANDIDATE + "manifest.json",
    "config_flow.py": _CANDIDATE + "config_flow.py",
    "sensor.py": _CANDIDATE + "sensor.py",
    "services.yaml": _CANDIDATE + "services.yaml",
    "strings.json": _CANDIDATE + "strings.json",
    "translations/en.json": _CANDIDATE + "strings.json",
    "ble_acquisition.py": _TOOLS + "ble_acquisition.py",
    "ha_ble_bridge.py": _TOOLS + "ha_ble_bridge.py",
    "wu_credentials.py": _TOOLS + "wu_credentials.py",
    "wu_payload.py": _TOOLS + "wu_payload.py",
    "wu_sender.py": _TOOLS + "wu_sender.py",
    "wu_one_shot.py": _TOOLS + "wu_one_shot.py",
    "wu_async_transport.py": _TOOLS + "wu_async_transport.py",
    "wu_publisher.py": _TOOLS + "wu_publisher.py",
}
RE_VERSION = re.compile(r"^\d{1,4}\.\d{1,4}\.\d{1,4}$")
MAX_REQUEST_BYTES = 4096
MAX_FILE_BYTES = 512 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024
MAX_LIVE_FILES = 64
MAX_LIVE_DEPTH = 3
SETTLE_SECONDS = 180.0
SKIP_DIRS = frozenset({"__pycache__"})   # Python's own byte-code cache; never part of a copy's identity
HOLD = ".hbd_integrations"               # beside custom_components, same filesystem, never loaded by Home Assistant
INTENT = "integration_install_pending.json"
INTENT_SCHEMA = "hbd_integration_install_pending.v1"
MAX_INTENT_BYTES = 8192
# Log entries that fail the health check: an unhandled error (with a traceback) from the integration's own code, or
# an ERROR/CRITICAL from Home Assistant's loader/setup/config-entry code that names the integration.
LOADER_LOGGERS = ("homeassistant.loader", "homeassistant.setup", "homeassistant.config_entries")
FAIL_LEVELS = ("ERROR", "CRITICAL")


class InstallError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class InstallRequest:
    request_id: str
    requested_by: str
    tracking_issue: int
    source_ref: str
    source_commit: str
    version: str
    tree_sha256: str
    expect_current_version: str
    digest: str


@dataclass
class Plan:
    req: InstallRequest
    contents: dict[str, bytes]
    live_version: str
    live_tree_sha256: str
    facts: dict = field(default_factory=dict)


# ------------------------------------------------------------------------------------------------ request
def is_request(raw_bytes: bytes) -> bool:
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return False
    return isinstance(data, dict) and data.get("schema") == SCHEMA


def parse(raw_bytes: bytes) -> InstallRequest:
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
    if not isinstance(data, dict):
        raise ManifestError("TYPE")
    if data.get("schema") != SCHEMA:
        raise ManifestError("SCHEMA_VERSION")
    required = {"schema", "request_id", "requested_by", "tracking_issue", "integration", "source_ref",
                "source_commit", "version", "tree_sha256", "expect_current_version"}
    if required - set(data):
        raise ManifestError("MISSING_KEY", sorted(required - set(data))[0])
    if set(data) - required:
        raise ManifestError("UNKNOWN_KEY", sorted(set(data) - required)[0][:40])
    rid = data["request_id"]
    if not isinstance(rid, str) or not RE_REQUEST_ID.fullmatch(rid):
        raise ManifestError("PATTERN", "request_id")
    if data["requested_by"] not in REQUESTERS:
        raise ManifestError("REQUESTER")
    issue = data["tracking_issue"]
    if isinstance(issue, bool) or not isinstance(issue, int) or not 1 <= issue <= 10_000_000:
        raise ManifestError("RANGE", "tracking_issue")
    if data["integration"] != DOMAIN:
        raise ManifestError("INTEGRATION")       # the only integration this job can ever install
    ref = data["source_ref"]
    if (not isinstance(ref, str) or not RE_REF.fullmatch(ref) or ".." in ref or ref.endswith("/")
            or "//" in ref):
        raise ManifestError("PATTERN", "source_ref")
    if ref != "main":
        raise ManifestError("SOURCE_REF_NOT_MAIN")   # only reviewed, merged code; never a cooling/* or request branch
    commit = data["source_commit"]
    if not isinstance(commit, str) or not RE_SHA1.fullmatch(commit):
        raise ManifestError("PATTERN", "source_commit")
    for name in ("version", "expect_current_version"):
        if not isinstance(data[name], str) or not RE_VERSION.fullmatch(data[name]):
            raise ManifestError("PATTERN", name)
    if data["version"] == data["expect_current_version"]:
        raise ManifestError("SAME_VERSION")       # a reinstall of the same version is never needed
    tree = data["tree_sha256"]
    if not isinstance(tree, str) or not RE_SHA256.fullmatch(tree):
        raise ManifestError("PATTERN", "tree_sha256")
    return InstallRequest(rid, data["requested_by"], issue, ref, commit, data["version"], tree,
                          data["expect_current_version"], hashlib.sha256(raw_bytes).hexdigest())


# ------------------------------------------------------------------------------------------------ file sets
def tree_sha256(files: dict[str, str]) -> str:
    """One hash for a file set: sorted ``name NUL sha256 LF`` lines (also computed by the request maker)."""
    text = "".join(f"{name}\0{files[name]}\n" for name in sorted(files))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def contents_tree(contents: dict[str, bytes]) -> str:
    return tree_sha256({name: hashlib.sha256(data).hexdigest() for name, data in contents.items()})


def read_tree(path: str) -> dict[str, str]:
    """Hashes of every regular file below ``path`` (``__pycache__`` skipped). Refuses links, special files,
    depth over 3, more than 64 files or 2 MiB. Raises InstallError; FileNotFoundError when ``path`` is absent."""
    st = os.lstat(path)
    if not stat.S_ISDIR(st.st_mode):
        raise InstallError("NOT_A_FOLDER")
    out: dict[str, str] = {}
    total = 0

    def walk(folder: str, prefix: str, depth: int) -> None:
        nonlocal total
        if depth > MAX_LIVE_DEPTH:
            raise InstallError("TOO_DEEP")
        with os.scandir(folder) as entries:
            items = sorted(entries, key=lambda e: e.name)
        for entry in items:
            st = os.lstat(entry.path)
            name = prefix + entry.name
            if stat.S_ISDIR(st.st_mode):
                if entry.name in SKIP_DIRS:
                    continue
                walk(entry.path, name + "/", depth + 1)
            elif stat.S_ISREG(st.st_mode):
                total += st.st_size
                if len(out) >= MAX_LIVE_FILES or total > MAX_TOTAL_BYTES:
                    raise InstallError("TOO_LARGE")
                fd = os.open(entry.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
                with os.fdopen(fd, "rb") as fh:
                    out[name] = hashlib.sha256(fh.read(MAX_TOTAL_BYTES + 1)).hexdigest()
            else:
                raise InstallError("LINK_OR_SPECIAL_FILE")

    walk(path, "", 1)
    return out


def _manifest_version(data: bytes) -> str:
    try:
        manifest = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as err:
        raise InstallError("MANIFEST_UNREADABLE") from err
    if not isinstance(manifest, dict) or manifest.get("domain") != DOMAIN:
        raise InstallError("MANIFEST_DOMAIN")
    version = manifest.get("version")
    if not isinstance(version, str) or not RE_VERSION.fullmatch(version):
        raise InstallError("MANIFEST_VERSION")
    return version


def config_root(engine) -> str:
    """``/homeassistant`` in the App: the folder that holds the packages folder (refused for any other layout)."""
    packages = os.path.normpath(engine.pk.root)
    if os.path.basename(packages) != "packages":
        raise InstallError("PACKAGES_ROOT_LAYOUT")
    return os.path.dirname(packages)


def paths(root: str, rid: str) -> dict[str, str]:
    hold = os.path.join(root, HOLD)
    return {"components": os.path.join(root, "custom_components"),
            "live": os.path.join(root, "custom_components", DOMAIN), "hold": hold,
            "stage": os.path.join(hold, f"{rid}.stage"), "previous": os.path.join(hold, f"{rid}.previous"),
            "failed": os.path.join(hold, f"{rid}.failed")}


def _live(p: dict[str, str]) -> tuple[str, str]:
    """(version, tree hash) of the live copy; InstallError when it is absent or not plain files."""
    if not os.path.isdir(p["components"]) or os.path.islink(p["components"]):
        raise InstallError("CUSTOM_COMPONENTS_MISSING")
    try:
        files = read_tree(p["live"])
    except FileNotFoundError as err:
        raise InstallError("NOT_INSTALLED") from err
    if "manifest.json" not in files:
        raise InstallError("LIVE_MANIFEST_MISSING")
    fd = os.open(os.path.join(p["live"], "manifest.json"), os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, "rb") as fh:
        version = _manifest_version(fh.read(MAX_FILE_BYTES))
    return version, tree_sha256(files)


def _hold_ready(p: dict[str, str]) -> None:
    hold = p["hold"]
    if os.path.lexists(hold) and (os.path.islink(hold) or not os.path.isdir(hold)):
        raise InstallError("HOLD_NOT_A_FOLDER")
    for name in ("stage", "previous", "failed"):
        if os.path.lexists(p[name]):
            raise InstallError("HOLD_NAME_IN_USE")


# ------------------------------------------------------------------------------------------------ prepare
def prepare(engine, req: InstallRequest) -> Plan:
    """Everything that can be checked without changing anything. Raises InstallError."""
    try:
        on_branch = engine.gh.is_ancestor(req.source_commit, req.source_ref)
    except Exception as err:  # noqa: BLE001 - unknown is not on the branch
        raise InstallError("COMMIT_UNREADABLE") from err
    if not on_branch:
        raise InstallError("COMMIT_NOT_ON_BRANCH")
    contents: dict[str, bytes] = {}
    read: dict[str, bytes] = {}
    for name, source in SOURCES.items():
        if source not in read:
            try:
                read[source] = engine.gh.read_file(source, req.source_commit)
            except Exception as err:  # noqa: BLE001
                raise InstallError("SOURCE_UNREADABLE") from err
        data = read[source]
        if not isinstance(data, bytes) or len(data) > MAX_FILE_BYTES:
            raise InstallError("SOURCE_TOO_LARGE")
        contents[name] = data
    if sum(len(d) for d in contents.values()) > MAX_TOTAL_BYTES:
        raise InstallError("SOURCE_TOO_LARGE")
    if contents_tree(contents) != req.tree_sha256:
        raise InstallError("TREE_MISMATCH")
    if _manifest_version(contents["manifest.json"]) != req.version:
        raise InstallError("VERSION_MISMATCH")
    for name, data in contents.items():
        try:
            text = data.decode("utf-8")
            if name.endswith(".py"):
                compile(text, f"{DOMAIN}/{name}", "exec", dont_inherit=True)   # compiled only, never run
            elif name.endswith(".json"):
                json.loads(text)
        except (UnicodeDecodeError, SyntaxError, ValueError) as err:
            raise InstallError("SOURCE_INVALID") from err
    p = paths(config_root(engine), req.request_id)
    version, live_tree = _live(p)
    if live_tree == req.tree_sha256:
        return Plan(req, contents, version, live_tree, {"already": True})
    if version != req.expect_current_version:
        raise InstallError(f"LIVE_VERSION_IS_{version}")
    _hold_ready(p)
    return Plan(req, contents, version, live_tree)


def _summary(plan: Plan) -> str:
    req = plan.req
    return (f"Weather add-on {plan.live_version} -> {req.version} (15 files from merged commit "
            f"{req.source_commit[:7]}). Backup first. The restart needs a 2nd tap. If the add-on does not load "
            "after the restart, the old copy goes back and Home Assistant restarts once more on its own. "
            "The old copy is kept, never deleted.")


# ------------------------------------------------------------------------------------------------ intent
def _intent_path(data_dir: str) -> str:
    return os.path.join(data_dir, INTENT)


def exists(data_dir: str) -> bool:
    return os.path.lexists(_intent_path(data_dir))


def _fsync_dir(folder: str) -> None:
    fd = os.open(folder, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


INTENT_FIELDS = {"schema", "request_id", "digest", "ledger_key", "tracking_issue", "phase", "marker",
                 "rollback_marker", "backup_slug", "old_version", "old_tree", "new_version", "new_tree",
                 "loaded_entries", "facts"}
PHASES = ("APPLYING", "CHECKING", "AWAITING_RESTART", "RESTARTING", "HEALTH", "ROLLING_BACK",
          "AWAITING_ROLLBACK_RESTART", "ROLLBACK_RESTARTING")


def save(data_dir: str, intent: dict) -> None:
    if set(intent) != INTENT_FIELDS or intent["phase"] not in PHASES:
        raise InstallError("INTENT_FIELDS")
    raw = (json.dumps(intent, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
                      allow_nan=False) + "\n").encode("utf-8")
    if len(raw) > MAX_INTENT_BYTES:
        raise InstallError("INTENT_TOO_LARGE")
    path = _intent_path(data_dir)
    temporary = path + ".next"
    try:
        os.unlink(temporary)          # a leftover from a crash mid-write; the record itself is never touched here
    except FileNotFoundError:
        pass
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(raw)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(temporary, path)
    _fsync_dir(data_dir)


def load(data_dir: str) -> dict:
    path = _intent_path(data_dir)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        with os.fdopen(fd, "rb") as fh:
            raw = fh.read(MAX_INTENT_BYTES + 1)
        data = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError) as err:
        raise InstallError("INTENT_UNREADABLE") from err
    if (len(raw) > MAX_INTENT_BYTES or not isinstance(data, dict) or set(data) != INTENT_FIELDS
            or data["schema"] != INTENT_SCHEMA or data["phase"] not in PHASES
            or not isinstance(data["request_id"], str) or not RE_REQUEST_ID.fullmatch(data["request_id"])
            or not isinstance(data["digest"], str) or not RE_SHA256.fullmatch(data["digest"])
            or data["ledger_key"] not in (data["request_id"], data["request_id"] + "#dry")
            or not all(isinstance(data[k], str) and RE_SHA256.fullmatch(data[k]) for k in ("old_tree", "new_tree"))
            or not all(isinstance(data[k], str) and RE_VERSION.fullmatch(data[k])
                       for k in ("old_version", "new_version"))
            or not isinstance(data["loaded_entries"], list)
            or not all(isinstance(e, str) and 1 <= len(e) <= 64 for e in data["loaded_entries"])
            or not isinstance(data["facts"], dict)):
        raise InstallError("INTENT_INVALID")
    return data


def clear(data_dir: str, rid: str, digest: str) -> None:
    """Remove the intent only when it is exactly this request's (after its result is in the ledger)."""
    try:
        current = load(data_dir)
    except InstallError:
        return
    if current["request_id"] == rid and current["digest"] == digest:
        os.unlink(_intent_path(data_dir))
        _fsync_dir(data_dir)


# ------------------------------------------------------------------------------------------------ disk moves
def _write_stage(engine, p: dict[str, str], contents: dict[str, bytes]) -> None:
    engine.pk.check_writer()
    if not os.path.lexists(p["hold"]):
        os.mkdir(p["hold"], 0o755)
        _fsync_dir(os.path.dirname(p["hold"]))
    os.mkdir(p["stage"], 0o755)
    for name in sorted(contents):
        target = os.path.join(p["stage"], name)
        parent = os.path.dirname(target)
        if not os.path.isdir(parent):
            os.mkdir(parent, 0o755)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        with os.fdopen(fd, "wb") as fh:
            fh.write(contents[name])
            fh.flush()
            os.fsync(fh.fileno())
    for folder in sorted({os.path.dirname(os.path.join(p["stage"], n)) for n in contents}, reverse=True):
        _fsync_dir(folder)
    _fsync_dir(p["hold"])


def _move(engine, src: str, dst: str) -> None:
    """Rename one folder onto a name that must not exist (a folder rename onto an EMPTY folder would replace it)."""
    engine.pk.check_writer()
    if os.path.lexists(dst):
        raise InstallError("MOVE_TARGET_EXISTS")
    os.rename(src, dst)
    _fsync_dir(os.path.dirname(src))
    if os.path.dirname(dst) != os.path.dirname(src):
        _fsync_dir(os.path.dirname(dst))


def _tree_or_none(path: str) -> str | None:
    try:
        return tree_sha256(read_tree(path))
    except FileNotFoundError:
        return None


def _restore(engine, intent: dict, root: str) -> str:
    """Put the old copy back in ``custom_components``. Returns "untouched" (the old copy never moved) or "restored";
    raises InstallError when the folders are in any state other than the four this job can leave behind."""
    p = paths(root, intent["request_id"])
    live, previous = _tree_or_none(p["live"]), _tree_or_none(p["previous"])
    if live == intent["old_tree"] and previous is None:
        return "untouched"
    if previous != intent["old_tree"]:
        raise InstallError("OLD_COPY_NOT_FOUND")
    if live is None:
        _move(engine, p["previous"], p["live"])                 # stopped between the two renames
    elif live == intent["new_tree"]:
        _move(engine, p["live"], p["failed"])                   # the new copy is kept, never deleted
        _move(engine, p["previous"], p["live"])
    else:
        raise InstallError("LIVE_COPY_UNKNOWN")
    if _tree_or_none(p["live"]) != intent["old_tree"] or os.path.lexists(p["previous"]):
        raise InstallError("RESTORE_NOT_VERIFIED")
    return "restored"


# ------------------------------------------------------------------------------------------------ health
def loaded_entries(engine) -> list[str]:
    entries = engine.ha.ws_once({"type": "config_entries/get", "domain": DOMAIN})
    if not isinstance(entries, list):
        raise InstallError("ENTRIES_SHAPE")
    return sorted(str(e.get("entry_id")) for e in entries
                  if isinstance(e, dict) and e.get("domain") == DOMAIN and e.get("state") == "loaded")


def _loaded_version(engine) -> str | None:
    try:
        manifest = engine.ha.ws_once({"type": "manifest/get", "integration": DOMAIN})
    except Exception:  # noqa: BLE001 - not found / unreadable: not the new version
        return None
    return manifest.get("version") if isinstance(manifest, dict) else None


def _log_problems(engine) -> list[str]:
    try:
        sock = engine.ha.ws()
        try:
            entries = engine.ha_ws_system_log(sock)
        finally:
            sock.close()
    except Exception as err:  # noqa: BLE001 - an unreadable log is not a pass
        return [f"log unavailable: {type(err).__name__}"]
    hits = []
    for entry in entries:
        if not isinstance(entry, dict) or entry.get("level") not in FAIL_LEVELS:
            continue
        name = str(entry.get("name") or "")
        message = entry.get("message")
        text = " ".join(str(x) for x in (message if isinstance(message, list) else [message]))
        own = name == f"custom_components.{DOMAIN}" or name.startswith(f"custom_components.{DOMAIN}.")
        if (own and entry.get("exception")) or (name in LOADER_LOGGERS and DOMAIN in f"{text} {entry.get('source')}"):
            hits.append(f"log {entry.get('level')}: {name[:60]}")
    return hits[:5]


def health(engine, intent: dict) -> list[str]:
    t = engine.s.timing
    if not engine.ha.wait_running(t.running_timeout, t.poll, should_stop=engine.s.should_stop):
        engine._check_stop("HEALTH")
        return ["Home Assistant did not reach RUNNING"]
    deadline = time.monotonic() + SETTLE_SECONDS * t.settle_scale
    while True:
        engine._check_stop("HEALTH")
        problems = []
        version = _loaded_version(engine)
        if version != intent["new_version"]:
            problems.append(f"Home Assistant reports the add-on as {version or 'not loaded'}, "
                            f"not {intent['new_version']}")
        try:
            now = set(loaded_entries(engine))
            missing = [e for e in intent["loaded_entries"] if e not in now]
            if missing:
                problems.append(f"{len(missing)} of the add-on's {len(intent['loaded_entries'])} set-ups "
                                "did not load")
        except Exception as err:  # noqa: BLE001
            problems.append(f"set-ups unreadable: {type(err).__name__}")
        if not problems or time.monotonic() >= deadline:
            break
        engine.sleep(t.poll)
    return problems or _log_problems(engine)


# ------------------------------------------------------------------------------------------------ run
def run(engine, req: InstallRequest, data_dir: str, dry_run: bool, ledger_key: str) -> Result:
    engine.j.audit(req.request_id, "RECEIVED", digest=req.digest, requested_by=req.requested_by,
                   commit=req.source_commit, integration=DOMAIN)
    try:
        plan = prepare(engine, req)
    except InstallError as err:
        return Result(REFUSED, [f"integration: {err.code}"])
    except OSError as err:
        return Result(REFUSED, [f"integration: {type(err).__name__}"])
    facts = {"integration": DOMAIN, "live_version": plan.live_version, "version": req.version,
             "source_commit": req.source_commit, "tree_sha256": req.tree_sha256}
    if plan.facts.get("already"):
        return Result(ALREADY_APPLIED, [], facts)
    t = engine.s.timing
    if dry_run:
        outcome = engine._ask(req.request_id, "DRYRUN", "House Brain Deployer: DRY RUN (nothing will change)",
                              _summary(plan), t.approval_timeout)
        if outcome != approval.APPROVE:
            return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome], facts)
        reasons = engine.strict_config_check()
        try:
            facts["loaded_entries"] = len(loaded_entries(engine))
        except Exception as err:  # noqa: BLE001
            reasons.append(f"set-ups unreadable: {type(err).__name__}")
        facts["would_do"] = [f"stage {DOMAIN} {req.version}", f"move {DOMAIN} {plan.live_version} aside",
                             f"move {DOMAIN} {req.version} into place", "restart (2nd tap)"]
        return Result(DRY_RUN_BLOCKED if reasons else DRY_RUN_OK, reasons, facts)
    outcome = engine._ask(req.request_id, "DEPLOY", "House Brain Deployer: install the weather add-on?",
                          _summary(plan), t.approval_timeout)
    if outcome != approval.APPROVE:
        return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome], facts)
    root = config_root(engine)
    p = paths(root, req.request_id)
    try:
        version, live_tree = _live(p)
        _hold_ready(p)
    except (InstallError, OSError) as err:
        return Result(ABORTED, [f"the live add-on changed while waiting: {getattr(err, 'code', type(err).__name__)}"],
                      facts)
    if (version, live_tree) != (plan.live_version, plan.live_tree_sha256):
        return Result(ABORTED, ["the live add-on changed while waiting for approval"], facts)
    if engine.ha.core_state() != "RUNNING":
        return Result(ABORTED, ["Home Assistant not RUNNING"], facts)
    baseline = engine.strict_config_check()
    if baseline:
        return Result(ABORTED, ["baseline config not clean (no changes made)"] + baseline, facts)
    try:
        loaded = loaded_entries(engine)
    except Exception as err:  # noqa: BLE001
        return Result(ABORTED, [f"cannot read the add-on's set-ups: {type(err).__name__}"], facts)
    facts["loaded_entries"] = len(loaded)
    if not loaded:
        # Without one running set-up before the install, the health check could not tell a broken new copy from
        # an add-on that was already down, so nothing is changed.
        return Result(ABORTED, ["the weather add-on is not running now (no loaded set-up); nothing was changed"],
                      facts)
    held = engine.wait_restart_hold(req.request_id)    # 0.3.62: nothing moves while the spa restart hold is on
    if held:
        return Result(ABORTED, [held, "no changes made; try again after the spa session"], facts)
    backup_name = f"HBD {req.request_id} pre-deploy"
    try:
        before = {b.get("slug") for b in engine.ha.backups()}
        engine.pk.check_writer()
        engine.ha.backup_partial(backup_name)
        new = [b for b in engine.ha.backups() if b.get("slug") not in before and b.get("name") == backup_name]
    except Exception as err:  # noqa: BLE001
        return Result(ABORTED, [f"backup failed: {type(err).__name__}"], facts)
    if len(new) != 1:
        return Result(ABORTED, ["backup not found after creation"], facts)
    facts["backup_slug"] = new[0].get("slug")
    engine.j.audit(req.request_id, "BACKUP_OK", slug=facts["backup_slug"])
    marker = secrets.token_hex(8)
    try:
        engine.pk.check_writer()
        engine.ha.set_marker(marker, req.request_id)
    except Exception as err:  # noqa: BLE001
        return Result(ABORTED, [f"cannot write status marker: {type(err).__name__}"], facts)
    intent = {"schema": INTENT_SCHEMA, "request_id": req.request_id, "digest": req.digest,
              "ledger_key": ledger_key, "tracking_issue": req.tracking_issue, "phase": "APPLYING",
              "marker": marker, "rollback_marker": "", "backup_slug": str(facts["backup_slug"] or ""),
              "old_version": plan.live_version, "old_tree": plan.live_tree_sha256, "new_version": req.version,
              "new_tree": req.tree_sha256, "loaded_entries": loaded, "facts": facts}
    try:
        engine.pk.check_writer()
        save(data_dir, intent)
    except Exception as err:  # noqa: BLE001 - nothing moved yet
        return Result(ABORTED, [f"cannot record the install: {type(err).__name__}"], facts)
    try:
        _write_stage(engine, p, plan.contents)
        if tree_sha256(read_tree(p["stage"])) != req.tree_sha256:
            raise InstallError("STAGE_NOT_VERIFIED")
        _move(engine, p["live"], p["previous"])
        intent["facts"]["new_copy_moved_in"] = True     # from here on Core may load the new copy if it restarts
        save(data_dir, intent)
        _move(engine, p["stage"], p["live"])
        if tree_sha256(read_tree(p["live"])) != req.tree_sha256:
            raise InstallError("INSTALL_NOT_VERIFIED")
    except Stopping:
        raise
    except Exception as err:  # noqa: BLE001
        return _rollback(engine, intent, data_dir, [f"install failed: {getattr(err, 'code', type(err).__name__)}"],
                         restart="if_needed")
    engine.j.audit(req.request_id, "FILES_APPLIED", integration=DOMAIN)
    intent["phase"] = "CHECKING"
    save(data_dir, intent)
    problems = engine.strict_config_check()
    if problems:
        return _rollback(engine, intent, data_dir, ["config check failed"] + problems, restart="if_needed")
    intent["phase"] = "AWAITING_RESTART"
    save(data_dir, intent)
    outcome = engine._ask(req.request_id, "RESTART", "House Brain Deployer: approve restart?",
                          f"{req.request_id}: weather add-on {req.version} is in place, config check clean.\n"
                          "Approve restarts Home Assistant now. Reject/no answer puts the old copy back.",
                          t.restart_approval_timeout)
    if outcome != approval.APPROVE:
        return _rollback(engine, intent, data_dir, [f"restart not approved ({outcome})"], restart="if_needed")
    if tree_sha256(read_tree(p["live"])) != req.tree_sha256:
        return _rollback(engine, intent, data_dir, ["the add-on changed while waiting for the restart approval"],
                         restart="if_needed")
    held = engine.wait_restart_hold(req.request_id)
    if held:
        return _rollback(engine, intent, data_dir, ["restart held: " + held], restart="if_needed")
    return _restart_and_verify(engine, intent, data_dir)


def _restart_and_verify(engine, intent: dict, data_dir: str) -> Result:
    rid = intent["request_id"]
    engine.pk.check_writer()
    intent["phase"] = "RESTARTING"
    save(data_dir, intent)
    engine.j.audit(rid, "RESTART_REQUESTED")
    try:
        engine.ha.restart()
    except Exception as err:  # noqa: BLE001 - the health check decides what happened
        engine.j.audit(rid, "RESTART_CALL_ERROR", error=type(err).__name__)
    intent["phase"] = "HEALTH"
    save(data_dir, intent)
    return _health_then_finish(engine, intent, data_dir, [])


def _health_then_finish(engine, intent: dict, data_dir: str, notes: list[str]) -> Result:
    problems = health(engine, intent)
    if problems:
        return _rollback(engine, intent, data_dir, notes + ["health check failed"] + problems, restart="always")
    engine.pk.check_writer()
    facts = dict(intent["facts"])
    facts["kept_old_copy"] = f"{HOLD}/{intent['request_id']}.previous"
    engine.j.audit(intent["request_id"], "INTEGRATION_INSTALLED", integration=DOMAIN, version=intent["new_version"])
    return Result(SUCCEEDED, notes, facts)


def _lease_lost(engine, intent: dict, reasons: list[str]) -> Result | None:
    from .migration.deployer_bound_files import BoundFileError
    from .migration.deployer_working_journal import WorkingError
    from .writer import WriterError
    try:
        engine.pk.check_writer()
    except (WriterError, WorkingError, BoundFileError) as err:
        return Result(FAILED_MANUAL, reasons + [
            f"write lease lost ({err}): nothing was moved back. Check custom_components/{DOMAIN} and "
            f"{HOLD}/{intent['request_id']}.previous before restarting Home Assistant."], intent["facts"])
    return None


def _rollback(engine, intent: dict, data_dir: str, reasons: list[str], restart: str) -> Result:
    """Put the old copy back. ``restart``: "if_needed" (only when Core restarted on its own meanwhile, and then
    only after the owner approves) or "always" (after the owner-approved restart: health failed)."""
    lost = _lease_lost(engine, intent, reasons)
    if lost is not None:
        return lost
    if intent["phase"] not in ("ROLLING_BACK", "AWAITING_ROLLBACK_RESTART", "ROLLBACK_RESTARTING"):
        intent["facts"]["rollback_from"] = intent["phase"]
    intent["phase"] = "ROLLING_BACK"
    save(data_dir, intent)
    engine.j.audit(intent["request_id"], "ROLLBACK_FILES", reasons=reasons[:3])
    try:
        how = _restore(engine, intent, config_root(engine))
    except Exception as err:  # noqa: BLE001
        return Result(FAILED_MANUAL, reasons + [
            f"could not put the old copy back ({getattr(err, 'code', type(err).__name__)}). Check "
            f"custom_components/{DOMAIN} and {HOLD}/{intent['request_id']}.previous before restarting."],
            intent["facts"])
    if restart == "always":
        return _rollback_restart(engine, intent, data_dir, reasons)
    if how == "untouched" and not intent["facts"].get("new_copy_moved_in"):
        return Result(ROLLED_BACK, reasons, intent["facts"])     # the new copy was never in custom_components
    engine.ha.wait_running(engine.s.timing.running_timeout, engine.s.timing.poll)
    if engine.ha.marker_present(intent["marker"]):
        return Result(ROLLED_BACK, reasons, intent["facts"])     # Core did not restart while it was there
    # Core restarted on its own while the new copy may have been in place: ask before restarting again.
    reasons = reasons + ["Home Assistant restarted during the install; the old copy is back on disk"]
    intent["phase"] = "AWAITING_ROLLBACK_RESTART"
    save(data_dir, intent)
    outcome = engine._ask(intent["request_id"], "ROLLBACK", "House Brain Deployer: restart to finish rollback?",
                          f"{intent['request_id']}: Home Assistant restarted while the new weather add-on was in "
                          "place. The old copy is back. Approve restarts Home Assistant on the old copy.",
                          engine.s.timing.restart_approval_timeout)
    if outcome != approval.APPROVE:
        return Result(FAILED_MANUAL, reasons + [f"rollback restart not approved ({outcome}); Home Assistant may "
                                                "be running the new add-on until it restarts"], intent["facts"])
    return _rollback_restart(engine, intent, data_dir, reasons)


def _rollback_restart(engine, intent: dict, data_dir: str, reasons: list[str]) -> Result:
    ok, detail = engine.ha.supervisor_check()
    if not ok:
        return Result(FAILED_MANUAL, reasons + ["the old copy fails the config check; not restarting",
                                                detail[:200]], intent["facts"])
    rollback_marker = secrets.token_hex(8)
    try:
        engine.pk.check_writer()
        engine.ha.set_marker(rollback_marker, intent["request_id"])
    except Exception as err:  # noqa: BLE001
        return Result(FAILED_MANUAL, reasons + [f"cannot write status marker before the restart: "
                                                f"{type(err).__name__}"], intent["facts"])
    intent["rollback_marker"] = rollback_marker
    intent["phase"] = "ROLLBACK_RESTARTING"
    save(data_dir, intent)
    return _send_rollback_restart(engine, intent, reasons)


def _send_rollback_restart(engine, intent: dict, reasons: list[str]) -> Result:
    engine.pk.check_writer()
    try:
        engine.ha.restart()
    except Exception as err:  # noqa: BLE001
        engine.j.audit(intent["request_id"], "RESTART_CALL_ERROR", error=type(err).__name__)
    if not engine.ha.wait_running(engine.s.timing.running_timeout, engine.s.timing.poll):
        return Result(FAILED_MANUAL, reasons + ["Home Assistant not RUNNING after the rollback restart"],
                      intent["facts"])
    return Result(ROLLED_BACK_RESTARTED, reasons, intent["facts"])


# ------------------------------------------------------------------------------------------------ recovery
def recover(engine, intent: dict, data_dir: str) -> Result:
    """After a Deployer stop or crash: never move forward. Before the restart, put the old copy back; after it,
    check health; a rollback restart that was cut short is finished."""
    rid, phase = intent["request_id"], intent["phase"]
    engine.j.audit(rid, "RECOVERY", phase=phase, integration=DOMAIN)
    note = f"interrupted during {phase}"
    if phase in ("APPLYING", "CHECKING", "AWAITING_RESTART", "ROLLING_BACK"):
        restart = "always" if intent["facts"].get("rollback_from") in ("RESTARTING", "HEALTH") else "if_needed"
        return _rollback(engine, intent, data_dir, [note], restart=restart)
    if phase == "RESTARTING":
        engine.ha.wait_running(engine.s.timing.running_timeout, engine.s.timing.poll)
        if engine.ha.marker_present(intent["marker"]):
            return _rollback(engine, intent, data_dir, [note, "the restart was never sent"], restart="if_needed")
        intent["phase"] = "HEALTH"
        save(data_dir, intent)
        return _health_then_finish(engine, intent, data_dir, [note])
    if phase == "HEALTH":
        return _health_then_finish(engine, intent, data_dir, [note])
    if phase == "AWAITING_ROLLBACK_RESTART":
        return _rollback(engine, intent, data_dir, [note], restart="if_needed")
    # ROLLBACK_RESTARTING: the old copy is already back; finish the restart that may not have gone out.
    p = paths(config_root(engine), rid)
    if _tree_or_none(p["live"]) != intent["old_tree"] or os.path.lexists(p["previous"]):
        return Result(FAILED_MANUAL, [note, "the old copy is not where it should be; nothing was changed"],
                      intent["facts"])
    engine.ha.wait_running(engine.s.timing.running_timeout, engine.s.timing.poll)
    if not engine.ha.marker_present(intent["rollback_marker"]):
        return Result(ROLLED_BACK_RESTARTED, [note], intent["facts"])
    return _send_rollback_restart(engine, intent, [note])
