"""Scout job catalog: rotate the Scout inventory key safely, run the Scout once.

Every mutating job follows the same shape: read-only preflight -> owner approval (fixed
template; the manifest's note is shown only as an advisory line) -> journal -> one bounded
change -> read-back. No answer, another user, a lost socket or a timeout is a rejection.

Key rotation never breaks a working Scout (owner decision 2026-09-29, "keep it, fixed"):
1. ``ROTATE_SCOUT_KEY phase=prepare`` (no approval; changes nothing outside this App):
   generate a new key, keep it in this App's /data only, report its SHA-256 fingerprint
   and the fingerprint of the key the Scout uses today.
2. An AI session commits the new fingerprint to the Broker config; the owner taps Deploy.
3. ``ROTATE_SCOUT_KEY phase=activate`` (approval): first proves the Broker already accepts
   the new key (an empty ``POST /v1/inventory`` answers 400 for a known key and 401 for an
   unknown one; nothing is stored either way), then writes it into the Scout's options.
The key itself never leaves this Home Assistant; only fingerprints are reported.
"""
from __future__ import annotations

import os
import re
import secrets
import time
import urllib.parse
from dataclasses import dataclass, field

from . import approval, net, readback as RB
from .ha import AppView, ForbiddenCall, HAError, HomeAssistant, fingerprint
from .journal import Journal
from . import logwindow
from .manifest import (APP_LOG_WINDOW, AUDIT_LOOKUP, CHECK_BROKER, HISTORY_ARCHIVE, HISTORY_MEASURE, HISTORY_UPLOAD, LEGACY_STAGE, RETIRE_LOCAL_APP, ROTATE_SCOUT_KEY,
                       RUN_SCOUT_ONCE, WRITER_PROBE, Manifest)
from .writer import WriterError
from .web import ApprovalBoard

DONE = "DONE"
DRY_RUN_OK = "DRY_RUN_OK"
REJECTED = "REJECTED"
REFUSED = "REFUSED"
FAILED = "FAILED"
FAILED_MANUAL = "FAILED_MANUAL"

# 0.9.78 (MB-FABRIC-177): the owner's own Maintenance Broker, the exact host the Observer and the Scout pin (owner
# decision 2026-10-02 "Allow this one address"). Until 0.9.77 only the worker name was checked, so a worker of the same
# name on another Cloudflare account would have been given the Scout's key. Every copy of this literal equals
# contracts/house_brain_maintenance_broker_host.v1.json (tests/test_maintenance_broker_host_pin.py).
BROKER_HOST = "house-brain-maintenance-broker.nine95nine.workers.dev"
BROKER_HOST_RE = re.compile(re.escape(BROKER_HOST))
INVENTORY_PATH = "/v1/inventory"
HEALTH_PATH = "/healthz"
RE_BROKER_VERSION = re.compile(r"^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$")
SCOUT_RESULT_RE = re.compile(r"maintenance_inventory_scout=(?:pass|failed)\b[^\r\n]{0,300}")
SCOUT_PASS_RE = re.compile(
    r"^maintenance_inventory_scout=pass count=([0-9]{1,4}) truncated=false "
    r"disposition=(accept|accept_idempotent) control_authority=none$")
SCOUT_FAIL_RE = re.compile(r"^maintenance_inventory_scout=failed reason=([A-Za-z0-9_]{1,80})$")
SCOUT_OPTION_KEYS = ("broker_inventory_write_key", "broker_url")
STOPPED_STATES = ("stopped", "unknown", "error")
PENDING_DOC = "pending_scout_key"


@dataclass
class Result:
    outcome: str
    reasons: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    text: list[str] = field(default_factory=list)   # 0.5.4: scrubbed, capped lines (APP_LOG_WINDOW, AUDIT_LOOKUP)


@dataclass
class Settings:
    notify_service: str
    owner_user_id: str
    dry_run: bool
    require_auth: bool
    approval_timeout: float
    board: ApprovalBoard | None = None
    open_url: str | None = None
    scout_run_timeout: float = 600.0
    poll: float = 5.0
    should_stop: object = None
    ask_allowed: object = None   # 0.9.39: () -> bool, the daily phone-ask limit (reasks.budget)


def checked_inventory_url(url: str | None) -> str:
    """The Scout's own Broker URL, accepted only as the owner's pinned Broker host (0.9.78) in the exact expected shape."""
    if not isinstance(url, str) or url != url.strip():
        raise HAError("SCOUT_BROKER_URL")
    try:
        parsed = urllib.parse.urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise HAError("SCOUT_BROKER_URL") from None
    if (parsed.scheme != "https" or parsed.username or parsed.password or parsed.query
            or parsed.fragment or port not in (None, 443) or parsed.path != INVENTORY_PATH
            or not host or not BROKER_HOST_RE.fullmatch(host)):
        raise HAError("SCOUT_BROKER_URL")
    return f"https://{host}{INVENTORY_PATH}"


def is_own_broker(url: str | None) -> bool:
    """0.9.79 (MB-FABRIC-255): an ``https`` address on the owner's pinned Broker host, whatever its path. The moves to
    the store copy (Observer, Inspector, Scout) hand a key on together with this address, so it is checked first: a
    worker of the same name on another Cloudflare account is refused."""
    if not isinstance(url, str) or url != url.strip():
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        return False
    return (parsed.scheme == "https" and not (parsed.username or parsed.password or parsed.query or parsed.fragment)
            and port in (None, 443) and bool(host) and BROKER_HOST_RE.fullmatch(host) is not None)


def parse_scout_result(logs: str) -> tuple[str, dict]:
    """(outcome, safe facts) from the Scout's latest-run log; never returns raw log text."""
    lines = [m.group(0).strip() for m in SCOUT_RESULT_RE.finditer(logs)]
    if not lines:
        return "none", {}
    last = lines[-1]
    passed = SCOUT_PASS_RE.fullmatch(last)
    if passed:
        return "pass", {"app_count": int(passed.group(1)), "disposition": passed.group(2)}
    failed = SCOUT_FAIL_RE.fullmatch(last)
    return "failed", {"scout_reason": failed.group(1) if failed else "unparsed_result"}


def broker_version(inventory_url: str, timeout: float = 20.0) -> str:
    """The live Broker version from its public ``/healthz`` (no key is sent); ``unknown`` when unreadable."""
    host = urllib.parse.urlsplit(inventory_url).hostname
    try:
        _, data = net.request("GET", f"https://{host}{HEALTH_PATH}", {}, timeout=timeout)
    except net.NetError as err:
        return f"unknown (HTTP {err.status})"
    version = data.get("version") if isinstance(data, dict) else None
    return version if isinstance(version, str) and RE_BROKER_VERSION.fullmatch(version) else "unknown"


def broker_accepts(inventory_url: str, key: str, timeout: float = 20.0) -> tuple[bool, str]:
    """Probe: does the Broker accept this inventory key? Sends an empty body (never stored)."""
    try:
        net.request("POST", inventory_url, {"Authorization": f"Bearer {key}"}, body={}, timeout=timeout)
    except net.NetError as err:
        if err.status == 400:
            return True, "accepted (empty test body refused as invalid, nothing stored)"
        if err.status == 401:
            return False, "the Broker does not accept the new key yet (401)"
        return False, f"Broker probe failed (HTTP {err.status})"
    return False, "unexpected: the Broker accepted an empty inventory"


PROBE_HOLD_SECONDS = 600.0         # 0.9.7 WRITER_PROBE hold: fixed 10 minutes, like the Deployer's half (0.3.22)
PROBE_CHECK_EVERY = 5.0


class Engine:
    def __init__(self, ha: HomeAssistant, journal: Journal, settings: Settings) -> None:
        self.ha = ha
        self.j = journal
        self.s = settings
        self.writer = None                # 0.9.4: the shared writer lock (writer.SharedWriter), set by the service
        self.probe_hold_seconds = PROBE_HOLD_SECONDS
        self.legacy_stage_root = None     # 0.9.5: None = legacystage.STAGE_ROOT (tests point it elsewhere)
        self.history_archive_root = None  # 0.9.54: None = histarchive.ARCHIVE_ROOT (tests point it elsewhere)
        self.history_upload = None        # 0.9.60: () -> (histupload.DataRepo | None, refusal reason), set by the service

    # -- helpers --------------------------------------------------------------
    def _ask(self, m: Manifest, title: str, lines: list[str]) -> str:
        text = "\n".join(lines)
        if m.note:
            text += f"\n\nAI note (advisory, not part of what you approve):\n{m.note}"
        text += f"\n\nRequest: {m.request_id}"
        self.j.audit(m.request_id, "APPROVAL_REQUESTED", job=m.job)
        decision = approval.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage="JOB",
                                title=title, message=text, timeout=self.s.approval_timeout,
                                require_auth=self.s.require_auth, board=self.s.board,
                                open_url=self.s.open_url, should_stop=self.s.should_stop)
        self.j.audit(m.request_id, "APPROVAL_" + decision.outcome, channel=decision.channel,
                     ignored=decision.ignored_events)
        return decision.outcome

    def _scout_ready(self, m: Manifest) -> tuple[AppView, str | None]:
        view = self.ha.scout_view()
        if view.version != m.expect_scout_version:
            return view, f"Scout version is {view.version}, request expects {m.expect_scout_version}"
        if view.state not in STOPPED_STATES:
            return view, f"Scout is {view.state}; it must be stopped"
        if tuple(sorted(view.option_keys)) != SCOUT_OPTION_KEYS:
            return view, "the Scout's settings are not exactly broker_url + broker_inventory_write_key"
        return view, None

    def _pending(self) -> dict | None:
        doc = self.j.load_doc(PENDING_DOC, None)
        if isinstance(doc, dict) and isinstance(doc.get("key"), str):
            net.register_secret(doc["key"])
            return doc
        return None

    # -- jobs -----------------------------------------------------------------
    def run(self, m: Manifest) -> Result:
        try:
            if m.job == ROTATE_SCOUT_KEY and m.phase == "prepare":
                return self._prepare(m)
            if m.job == ROTATE_SCOUT_KEY and m.phase == "activate":
                return self._activate(m)
            if m.job == RUN_SCOUT_ONCE:
                return self._run_scout(m)
            if m.job == CHECK_BROKER:
                return self._check_broker(m)
            if m.job == APP_LOG_WINDOW:
                return self._app_log_window(m)
            if m.job == AUDIT_LOOKUP:                       # 0.9.63: this App's own audit file, read-only
                from . import auditlookup
                return auditlookup.run(self.j.audit_path, m)
            if m.job == HISTORY_MEASURE:                    # 0.9.27: read-only, no approval, keeps nothing
                from . import histmeasure
                return histmeasure.run(self.ha, m)
            if m.job == HISTORY_ARCHIVE:                    # 0.9.54: read-only toward HA; writes only its archive folder
                from . import histarchive
                return histarchive.run(self.ha, m, self.history_archive_root)
            if m.job == HISTORY_UPLOAD:                     # 0.9.60: the data repository only, its own token
                from . import histupload
                client, why = self.history_upload() if self.history_upload else (None, "HISTORY_UPLOAD_OFF")
                return histupload.run(client, why, m, self.history_archive_root)
            if m.job == WRITER_PROBE:
                return self._writer_probe(m)
            if m.job == LEGACY_STAGE:                       # 0.9.5: #985 test plan M2/M3
                from .legacystage import STAGE_ROOT, LegacyStager
                return LegacyStager(self, self.legacy_stage_root or STAGE_ROOT).run(m)
            if m.job == RETIRE_LOCAL_APP:                   # 0.9.43: the two local rollback copies
                from .retire import Retirer
                return Retirer(self).run(m)
        except (HAError, net.NetError) as err:
            reason = net.redact(str(err))[:200]
            if self.j.load_txn():
                return Result(FAILED_MANUAL, [f"read-back failed ({reason}); it is retried on the next poll"])
            return Result(FAILED, [f"preflight: {reason}"])
        return Result(REFUSED, ["unknown job"])

    def _prepare(self, m: Manifest) -> Result:
        scout, problem = self._scout_ready(m)
        if problem:
            return Result(REFUSED, [problem])
        url = checked_inventory_url(scout.broker_url)
        facts = {"scout_version": scout.version, "broker_host": urllib.parse.urlsplit(url).hostname,
                 "current_fingerprint": scout.key_fingerprint}
        if self.s.dry_run:
            return Result(DRY_RUN_OK, ["dry run: preflight passed, no key generated"], facts)
        pending = self._pending()
        if pending is None:
            key = secrets.token_urlsafe(48)            # 64 chars, 384 random bits
            net.register_secret(key)
            pending = {"key": key, "fingerprint": fingerprint(key), "created": time.time()}
            self.j.save_doc(PENDING_DOC, pending)
            os.chmod(os.path.join(self.j.dir, f"{PENDING_DOC}.json"), 0o600)
        facts["new_fingerprint"] = pending["fingerprint"]
        return Result(DONE, ["new key generated and kept in this App only; the Scout is unchanged",
                             "next: put new_fingerprint in the Broker config, Deploy, then phase=activate"], facts)

    def _activate(self, m: Manifest) -> Result:
        scout, problem = self._scout_ready(m)
        if problem:
            return Result(REFUSED, [problem])
        pending = self._pending()
        if pending is None or pending.get("fingerprint") != m.expect_new_fingerprint:
            return Result(REFUSED, ["no prepared key with that fingerprint; run phase=prepare first"])
        url = checked_inventory_url(scout.broker_url)
        host = urllib.parse.urlsplit(url).hostname
        facts = {"scout_version": scout.version, "broker_host": host,
                 "old_fingerprint": scout.key_fingerprint, "new_fingerprint": pending["fingerprint"]}
        accepted, why = broker_accepts(url, pending["key"])
        facts["broker_probe"] = why
        if not accepted:
            return Result(REFUSED, [why, "the Scout keeps its current (working) key"], facts)
        lines = [
            "Switch the Scout to its NEW inventory key.",
            f"Scout: {self.ha.scout} {scout.version} (stopped; it is not started)",
            f"Broker: {host} - already accepts the new key (checked just now)",
            f"Key fingerprint: {str(scout.key_fingerprint)[:12]} -> {pending['fingerprint'][:12]}",
            "The key never leaves this Home Assistant. Only fingerprints go to GitHub.",
        ]
        if self.s.dry_run:
            return Result(DRY_RUN_OK, ["dry run: preflight and Broker check passed, nothing changed"],
                          {**facts, "would_ask": lines})
        outcome = self._ask(m, "Maintenance: switch Scout key", lines)
        if outcome != approval.APPROVE:
            return Result(REJECTED, [f"owner decision: {outcome}"], facts)
        self.j.save_txn({"request_id": m.request_id, "job": m.job, "stage": "WRITING", "digest": m.digest,
                         "issue": m.tracking_issue, "fingerprint": pending["fingerprint"], "broker_url": url})
        self.j.audit(m.request_id, "ROTATE_WRITING", fingerprint_prefix=pending["fingerprint"][:12])
        write_error = None
        try:
            self.ha.set_scout_options(url, pending["key"])
        except (HAError, net.NetError) as err:
            write_error = f"write: {net.redact(str(err))[:200]}"
        return self._activate_readback(m.request_id, pending["fingerprint"], url, write_error)

    def _activate_readback(self, rid: str, fp: str, url: str, write_error: str | None) -> Result:
        view = self.ha.scout_view()
        self.j.clear_txn()
        facts = {"new_fingerprint": fp, "scout_version": view.version,
                 "broker_host": urllib.parse.urlsplit(url).hostname}
        if view.key_fingerprint == fp and view.broker_url == url:
            self.j.save_doc(PENDING_DOC, {})
            reasons = ["Scout options hold the new key (read back by fingerprint)"]
            if write_error:
                reasons.append(f"write reported an error but read-back matches: {write_error}")
            self.j.audit(rid, "ROTATE_DONE", fingerprint_prefix=fp[:12])
            return Result(DONE, reasons, facts)
        return Result(FAILED, [write_error or "read-back does not match the new key",
                               "the Scout still holds its previous key; activate again with a new request"], facts)

    def _run_scout(self, m: Manifest) -> Result:
        scout, problem = self._scout_ready(m)
        if problem:
            return Result(REFUSED, [problem])
        if m.expect_key_fingerprint and scout.key_fingerprint != m.expect_key_fingerprint:
            return Result(REFUSED, ["the Scout's key fingerprint does not match the request"])
        checked_inventory_url(scout.broker_url)
        lines = [
            "Run the Scout once. It lists your Apps (short ids, versions, state; no names and no settings) and sends "
            "that list to your own Broker. It changes nothing and stops by itself.",
            f"Scout: {self.ha.scout} {scout.version}",
            f"Key fingerprint: {str(scout.key_fingerprint)[:12]}",
        ]
        facts = {"scout_version": scout.version, "fingerprint_prefix": str(scout.key_fingerprint)[:12],
                 "broker_version": broker_version(checked_inventory_url(scout.broker_url))}
        if self.s.dry_run:
            return Result(DRY_RUN_OK, ["dry run: preflight passed, nothing changed"],
                          {**facts, "would_ask": lines})
        outcome = self._ask(m, "Maintenance: run the Scout once", lines)
        if outcome != approval.APPROVE:
            return Result(REJECTED, [f"owner decision: {outcome}"], facts)
        self.j.save_txn({"request_id": m.request_id, "job": m.job, "stage": "RUNNING", "digest": m.digest,
                         "issue": m.tracking_issue, "started_at": time.time()})
        self.j.audit(m.request_id, "SCOUT_STARTING")
        try:
            self.ha.start_scout()
        except (HAError, net.NetError) as err:
            self.j.clear_txn()
            return Result(FAILED, [f"start: {net.redact(str(err))[:200]}"], facts)
        return self._scout_readback(m.request_id, time.monotonic() + self.s.scout_run_timeout, facts)

    def _check_broker(self, m: Manifest) -> Result:
        """Read-only, no approval: the Broker the Scout publishes to, and the version live there now."""
        scout = self.ha.scout_view()
        url = checked_inventory_url(scout.broker_url)
        version = broker_version(url)
        facts = {"broker_host": urllib.parse.urlsplit(url).hostname, "broker_version": version,
                 "scout_version": scout.version, "fingerprint_prefix": str(scout.key_fingerprint)[:12]}
        if not RE_BROKER_VERSION.fullmatch(version):
            return Result(FAILED, ["the Broker's /healthz could not be read"], facts)
        return Result(DONE, [f"the Broker answers with version {version}; nothing was changed"], facts)

    def _app_log_window(self, m: Manifest) -> Result:
        """Read-only, no approval: one House Brain App's log lines in a UTC window (scrubbed, capped)."""
        facts = {"app": m.target_slug, "boot": m.boot,
                 "window_utc": [logwindow._iso(m.since), logwindow._iso(m.until)],
                 "keywords": list(m.keywords)}
        boots = self.ha.host_boots()
        facts["boots_kept"] = len(boots)
        if m.boot not in boots:
            return Result(FAILED, [f"the host journal no longer holds boot {m.boot} (oldest kept: "
                                   f"{min(boots) if boots else 'none'})"], facts)
        try:
            log = self.ha.app_log_boot(m.target_slug, m.boot)
        except ForbiddenCall as err:
            return Result(REFUSED, [f"not allowed: {str(err)[:120]}"], facts)
        lines, found = logwindow.window(log, m.since, m.until, list(m.keywords))
        facts.update(found)
        reasons = [f"{found['matched']} matching line(s) in the window; nothing was changed"]
        if not found["reaches_window_start"]:
            reasons.append(f"this boot's log starts after the window start (first line {found['log_from']})")
        if found["matched"] > found["shown"]:
            reasons.append(f"only the first {found['shown']} lines are shown")
        return Result(DONE, reasons, facts, lines)

    def _writer_probe(self, m: Manifest) -> Result:
        """0.9.4 E6, Maintenance half: ``try`` takes the shared writer lock without waiting and lets it go at once;
        ``hold`` keeps it for PROBE_HOLD_SECONDS (10 minutes from 0.9.7), re-checking its identity, and lets it go at
        once when the App is stopping. Owner-approved; the lock is never created (``create=False``) and nothing else
        is written."""
        op = m.probe_operation
        facts = {"operation": op, **(self.writer.identity() if self.writer is not None else {"state": "none"})}
        if facts.get("state") != "enrolled":
            return Result(REFUSED, [f"the shared writer lock is not usable here ({facts.get('state')}); nothing "
                                    "was asked or changed"], facts)
        hold = int(self.probe_hold_seconds)
        span = f"{hold // 60} minutes" if hold >= 120 and hold % 60 == 0 else f"{hold} s"
        lines = ["Test the shared writer lock with the Deployer (two-way busy test, step E6)?",
                 (f"Plan: take the lock, keep it {span} while checking it is still the same file, then let it go."
                  if op == "hold" else "Plan: try to take the lock once without waiting, then let it go at once."),
                 f"Lock: device {facts.get('dev')}, inode {facts.get('ino')}. Nothing else is read or written; "
                 "the Deployer is not stopped."]
        if self.s.dry_run:
            return Result(DRY_RUN_OK, ["dry run: nothing asked or taken"], facts)
        outcome = self._ask(m, "Maintenance: test the shared writer lock?", lines)
        if outcome != approval.APPROVE:
            return Result(REJECTED, [f"owner decision: {outcome}"], facts)
        try:
            with self.writer.hold() as lease:
                if lease is None:
                    return Result(REFUSED, ["the shared writer lock is no longer enrolled; nothing taken"], facts)
                st = os.fstat(lease._file)
                facts.update(probe="ACQUIRED", held_dev=f"{os.major(st.st_dev)}.{os.minor(st.st_dev)}",
                             held_ino=st.st_ino)
                self.j.audit(m.request_id, "WRITER_PROBE_ACQUIRED", operation=op, ino=st.st_ino)
                if op == "try":
                    return Result(DONE, [f"ACQUIRED: the lock (device {facts['held_dev']}, inode {st.st_ino}) was "
                                         "free; taken and let go at once"], facts)
                checks, start = 0, time.monotonic()
                deadline = start + self.probe_hold_seconds
                stop = self.s.should_stop if callable(self.s.should_stop) else (lambda: False)
                while (left := deadline - time.monotonic()) > 0:
                    if stop():                     # 0.9.7: an App stop or update lets the lock go at once
                        held = int(time.monotonic() - start)
                        facts.update(probe="RELEASED_EARLY", held_seconds=held, checks=checks)
                        return Result(DONE, [f"released early after {held} s: the App is stopping; the lock "
                                             f"(device {facts['held_dev']}, inode {st.st_ino}) was let go"], facts)
                    time.sleep(min(PROBE_CHECK_EVERY, left))
                    lease.check()
                    checks += 1
                facts.update(probe="HELD", held_seconds=hold, checks=checks)
                return Result(DONE, [f"HELD: the lock (device {facts['held_dev']}, inode {st.st_ino}) was kept "
                                     f"{span}, identity checked {checks} times, then let go"], facts)
        except WriterError as err:
            code = str(err)
            facts["probe"] = code
            self.j.audit(m.request_id, "WRITER_PROBE_REFUSED", operation=op, code=code)
            if code == "WRITER_BUSY":
                return Result(DONE, ["WRITER_BUSY: another holder (the Deployer) has the lock; nothing taken"], facts)
            return Result(FAILED, [f"{code}: the lock could not be used; nothing else was touched"], facts)

    def _scout_readback(self, request_id: str, deadline: float, facts: dict) -> Result:
        # The Scout is one-shot: once it is stopped again, /logs/latest holds exactly that run.
        while True:
            state = self.ha.scout_view().state
            if state in STOPPED_STATES:
                break
            if time.monotonic() > deadline:
                self.j.clear_txn()
                RB.note_scout(self.j, "failed", None, "not_finished", time.time())          # 0.9.78 MB-FABRIC-187
                return Result(FAILED_MANUAL, [f"the Scout did not finish in time (state {state})",
                                              "nothing is stopped automatically; check the Scout log"], facts)
            time.sleep(self.s.poll)
        outcome, parsed = parse_scout_result(self.ha.scout_latest_logs())
        self.j.clear_txn()
        facts = {**facts, **parsed}
        RB.note_scout(self.j, "pass" if outcome == "pass" else "failed", parsed.get("app_count"),
                      parsed.get("scout_reason") or (None if outcome == "pass" else "no_result_line"), time.time())
        if outcome == "pass":
            self.j.audit(request_id, "SCOUT_PASS", count=parsed["app_count"])
            return Result(DONE, ["the Scout published a complete inventory to the Broker"], facts)
        if outcome == "none":
            return Result(FAILED, ["the Scout stopped without a result line"], facts)
        return Result(FAILED, [f"the Scout reported failure: {parsed['scout_reason']}"], facts)

    # -- recovery ---------------------------------------------------------------
    def recover(self, txn: dict) -> tuple[str, str, Result]:
        rid = str(txn.get("request_id", "unknown"))
        job = str(txn.get("job", "?"))
        try:
            if job == ROTATE_SCOUT_KEY:
                return rid, job, self._activate_readback(rid, str(txn.get("fingerprint", "")),
                                                         str(txn.get("broker_url", "")),
                                                         "the App restarted during the write")
            if job == RUN_SCOUT_ONCE:
                started = float(txn.get("started_at", 0.0))
                remaining = max(0.0, started + self.s.scout_run_timeout - time.time())
                return rid, job, self._scout_readback(rid, time.monotonic() + remaining, {"recovered": True})
        except (HAError, net.NetError) as err:
            return rid, job, Result(FAILED_MANUAL, [f"recovery read-back failed: {net.redact(str(err))[:200]}"])
        self.j.clear_txn()
        return rid, job, Result(FAILED_MANUAL, ["unknown journalled job"])
