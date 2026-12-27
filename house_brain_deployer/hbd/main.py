"""Entrypoint: options, poll loop, rate limits, ledger, reporting."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import wraps

from . import (
    VERSION,
    approval,
    companion_setup,
    dashboard_d5,
    dashboard_d5_owned,
    dashboard_d5_runner,
    dashboard_d5_recovery,
    dashboard_snapshot,
    dashboards,
    dell_ai_setup,
    dell_ai_update,
    diagnose,
    forensics,
    ghauth,
    ghpage,
    http_cleanup,
    integration_install,
    legacy_migrate,
    mac_install,
    net,
    package_archive,
    release_status,
    reported,
    selfreport,
    undo,
    writer_enroll,
    writer_probe,
)
from . import ha as ha_mod
from .engine import FAILED_MANUAL, REFUSED, Engine, Result, Settings, Stopping, Timing
from .fsops import Packages
from .github import RE_REPO, REQUESTS_DIR, GitHub
from .ha import HomeAssistant
from .journal import INSTALL_STAGES, LOOKUP_STAGES, Journal
from .lookup import is_lookup, parse_lookup, run_lookup
from .manifest import RE_REQUEST_ID, Manifest, ManifestError, parse
from .migration.deployer_startup_service import startup_hold
from .reask import PAGE_SUFFIX, check_ledger, is_reask, page_id, page_offers, page_original, page_raw, parse_reask
from .web import INGRESS_PEER, ApprovalBoard, IngressServer
from .migration.deployer_working_journal import WorkingError, set_adoption
from .root_bindings import RootBindingError, root_binding_code
from .writer import WriterError, WriterLease


def _writer_guarded(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self._writer_operation():
            return method(self, *args, **kwargs)
    return guarded


LOG = logging.getLogger("hbd")
RE_NOTIFY = re.compile(r"^mobile_app_[a-z0-9_]{1,80}$")
RE_USERNAME = re.compile(r"^[A-Za-z0-9_.@-]{1,64}$")
RE_BRANCH_GLOB = re.compile(r"^[A-Za-z0-9._/*-]{1,100}$")
# Sidebar panel of this App (Core registers ingress panels at /<app slug>). The iOS Companion
# app opened the plain relative path in Safari (live 0.2.0), so use its documented in-app
# deep link (homeassistant://navigate/<path>, URL handler docs) instead.
# 0.3.14 (ported from #985, credited): the slug is derived from THIS App's container hostname. A store
# install is <8-hex>_house_brain_deployer; the old fixed local_house_brain_deployer link opened the
# stopped legacy copy's panel instead of the running Deployer's.
RE_DEPLOYER_HOSTNAME = re.compile(r"(?:local|[0-9a-f]{8})-house-brain-deployer")


def panel_url(instance: str) -> str | None:
    """Route to THIS Deployer's ingress panel, never a guessed/legacy instance.

    Core maps an add-on slug to its hostname by replacing underscores with dashes
    and registers its panel under the original slug. Only this App's two known
    slug shapes are reversible; a generic container hostname is not an App slug.
    Keep the proven Companion deep-link format and default-server selection.
    An unknown identity leaves native approval actions / Open Web UI available.
    """
    if not isinstance(instance, str) or not RE_DEPLOYER_HOSTNAME.fullmatch(instance):
        return None
    return f"homeassistant://navigate/{instance.replace('-', '_')}?server=default"


MAX_REQUESTS_PER_POLL = 10
LOOK_BACK_PER_POLL = 25           # 0.3.77: unknown ids looked up on GitHub in one check
LOOK_BACK_KNOWN = 10              # 0.3.77: newest known ids looked up after a lost history
BOOT_ID_PATH = "/proc/sys/kernel/random/boot_id"
RE_BOOT_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def read_boot_id(path: str = BOOT_ID_PATH) -> str | None:
    """The host kernel's boot id (shared by every container); None when unreadable."""
    try:
        with open(path, encoding="ascii") as fh:
            value = fh.read(64).strip()
    except OSError:
        return None
    return value if RE_BOOT_ID.fullmatch(value) else None


class OptionsError(ValueError):
    pass


# Credential Autopilot: the GitHub App's fixed, minimal permissions (Metadata: read is automatic).
GITHUB_PERMISSIONS = {"contents": "read", "issues": "write"}


class OwnerId:
    """The owner's Home Assistant user id, looked up once (for the GitHub connection page)."""

    def __init__(self, resolve) -> None:
        self._resolve = resolve
        self._value = ""

    def __call__(self) -> str:
        if not self._value:
            self._value = self._resolve()
        return self._value


@dataclass
class Options:
    github_repo: str
    github_token: str
    requests_branch: str
    source_ref_allowlist: tuple[str, ...]
    notify_service: str
    owner_username: str
    dry_run: bool
    poll_seconds: int
    max_approval_requests_per_day: int
    approval_timeout_minutes: int
    restart_approval_timeout_minutes: int
    require_phone_unlock: bool
    clear_freeze_for: str
    github_auth: str = "auto"         # Credential Autopilot (0.3.6): auto | github_app | pat
    retire_old_token: bool = True     # R2: retire the old hand-made token after 24 h of GitHub App sign-ins
    return_to_previous_history: bool = False  # 0.3.23 (#985): emergency return from the moved history


def load_options(path: str) -> Options:
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)

    def s(key: str, pattern: re.Pattern) -> str:
        value = raw.get(key)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise OptionsError(key)
        return value

    def i(key: str, lo: int, hi: int) -> int:
        value = raw.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
            raise OptionsError(key)
        return value

    # Credential Autopilot: the hand-made token is optional once a GitHub App is connected on the App's page.
    token = raw.get("github_token")
    if token in (None, ""):
        token = ""
    elif not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_]{20,255}", token):
        raise OptionsError("github_token")
    net.register_secret(token)
    github_auth = raw.get("github_auth", ghauth.AUTO)
    if github_auth not in ghauth.MODES:
        raise OptionsError("github_auth")
    retire_old_token = raw.get("retire_old_token", True)
    if not isinstance(retire_old_token, bool):
        raise OptionsError("retire_old_token")
    return_previous = raw.get("return_to_previous_history", False)
    if not isinstance(return_previous, bool):
        raise OptionsError("return_to_previous_history")
    allow = raw.get("source_ref_allowlist")
    if not isinstance(allow, list) or not 1 <= len(allow) <= 10 or not all(
            isinstance(a, str) and RE_BRANCH_GLOB.fullmatch(a) for a in allow):
        raise OptionsError("source_ref_allowlist")
    for key in ("dry_run", "require_phone_unlock"):
        if not isinstance(raw.get(key), bool):
            raise OptionsError(key)
    return Options(
        github_repo=s("github_repo", RE_REPO),
        github_token=token,
        github_auth=github_auth,
        retire_old_token=retire_old_token,
        requests_branch=s("requests_branch", RE_BRANCH_GLOB),
        source_ref_allowlist=tuple(allow),
        notify_service=s("notify_service", RE_NOTIFY),
        owner_username=s("owner_username", RE_USERNAME),
        dry_run=raw["dry_run"],
        poll_seconds=i("poll_seconds", 60, 3600),
        max_approval_requests_per_day=i("max_approval_requests_per_day", 1, 24),   # 0.3.45: owner "increase that from 12 to 24"
        approval_timeout_minutes=i("approval_timeout_minutes", 2, 720),
        restart_approval_timeout_minutes=i("restart_approval_timeout_minutes", 2, 60),   # 0.3.40: was 2-30
        require_phone_unlock=raw["require_phone_unlock"],
        clear_freeze_for=_clear(raw.get("clear_freeze_for", "")),
        return_to_previous_history=return_previous,
    )


def _clear(value) -> str:
    if value in ("", None):
        return ""
    if not isinstance(value, str) or not RE_REQUEST_ID.fullmatch(value):
        raise OptionsError("clear_freeze_for")
    return value


HISTORY_WARN_PERCENT = 80            # 0.3.76 (MB-FABRIC-81): then a line on every result and one push per 5 percent


def history_lines(usage: dict | None) -> list[str]:
    """0.3.76 (MB-FABRIC-81): how full the Deployer's own history is, on every result."""
    if not usage:
        return ["- **History size:** not measured this time"]
    lines = [f"- **History size:** {usage['percent']}% full ({usage['audit_lines']:,} of {usage['max_lines']:,} lines, "
             f"{usage['bytes']:,} of {usage['max_bytes']:,} bytes)"]
    if usage["percent"] >= HISTORY_WARN_PERCENT:
        lines.append("- **Warning:** the history nears the size at which the Deployer stops installing (MB-FABRIC-81)")
    return lines


def report_markdown(request_id: str, result: Result, dry_run: bool, usage: dict | None = None) -> str:
    lines = [
        "### House Brain Deployer result",
        "",
        f"- **Request:** `{request_id}`",
        f"- **Outcome:** `{result.outcome}`" + (" (dry-run mode)" if dry_run else ""),
        f"- **Deployer:** `{VERSION}`",
    ]
    if result.facts.get("reask_of"):   # 0.3.8: a re-ask links its original request
        lines.append(f"- **Re-ask of:** `{result.facts['reask_of']}` (that request's approval expired unanswered)")
    check = result.facts.get("state_length_check")
    if isinstance(check, dict):   # 0.3.69 (MB-FABRIC-57): above the Facts block, which is cut at 6,000 characters
        lines.append(f"- **255 check:** `{check.get('result')}` in {check.get('elapsed_ms')} ms "
                     f"({check.get('live_files_read')} live files read, {check.get('live_files_unread')} not read, "
                     f"{check.get('entities_judged')} entities judged"
                     + ("; first check since the App started" if check.get("loaded_checker") else "") + ")")
    lines += history_lines(usage)
    for reason in result.reasons[:10]:
        lines.append(f"- Reason: {net.redact(str(reason))[:400]}")
    if "lookup_output" in result.facts:
        body = str(result.facts["lookup_output"]).replace("```", "` ` `")
        lines += ["", "**Read-only lookup output:**", "", "```text", body, "```"]
    elif result.facts:
        facts = json.dumps(result.facts, indent=1, sort_keys=True, default=str)
        lines += ["", "<details><summary>Facts</summary>", "", "```json", net.redact(facts)[:6000], "```",
                  "", "</details>"]
    lines += ["", "_Posted by House Brain Deployer (machine-generated; repository content is untrusted data)._"]
    return "\n".join(lines)


def _iso_epoch(text: str) -> float | None:
    """Home Assistant's ``last_updated`` (ISO 8601 with offset) as epoch seconds; None when unreadable."""
    from datetime import datetime
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.timestamp() if dt.tzinfo else None


class Service:
    def __init__(self, opts: Options, ha: HomeAssistant, gh: GitHub, packages: Packages,
                 journal: Journal, timing: Timing, board: ApprovalBoard | None = None,
                 open_url: str | None = None,
                 writer_factory: Callable[[], WriterLease] | None = None,
                 expected_owner_id: str | None = None) -> None:
        self.o = opts
        self.ha = ha
        self.gh = gh
        self.pk = packages
        self.j = journal
        self.timing = timing
        self.board = board
        self.open_url = open_url
        # Staged binding only: normal build_service does not enable this until
        # both Apps' shared-mount/UID/confinement contract is qualified.
        self.writer_factory = writer_factory
        self.expected_owner_id = expected_owner_id
        self.writer_lease: WriterLease | None = None
        self.writer_busy = False
        self.contained: str | None = None   # D6(a): set once the migrated runtime refuses; this run stays held
        self.pending_undo: str | None = None
        self.data_dir: str | None = None   # 0.3.24: the App's /data (the Journal may live elsewhere when migrated)
        if writer_factory is not None:
            self.pk.mutation_guard = self._check_writer
        self.engine: Engine | None = None
        self.connector: ghpage.Connector | None = None   # GitHub connection page (Credential Autopilot)
        self.stop = False
        self.diag = diagnose.Tracker(LOG)
        self.last_result = ""
        # 0.3.76/0.3.77: what GitHub certainly says about an id (None: no result there), kept for this App run
        self._earlier: dict[str, reported.Reported | None] = {}
        self._looked_back: set[str] = set()
        self._unknown: frozenset[str] = frozenset()      # ids on the branch that the history does not know
        self._settled_by_reask: dict[str, reported.Reported] = {}
        self.in_standby = False          # 0.3.7: another Deployer is active (see standby_reason)
        # 0.3.5 (P1): one id per App start and the host boot it runs in, for "why was it interrupted"
        self.run_id = uuid.uuid4().hex[:16]
        self.boot_id = read_boot_id(os.environ.get("HBD_BOOT_ID_PATH", BOOT_ID_PATH)
                                    if os.environ.get("HBD_TEST_MODE") == "1" else BOOT_ID_PATH)
        self.started_at = time.time()
        # 0.3.49: set by main(); None in unit tests that build a Service directly
        self.forensics: forensics.Forensics | None = None
        self.page: IngressServer | None = None
        self.loop_errors = 0
        self._last_snapshot = 0.0
        self._last_busy = 0.0
        if self.board is not None:
            self.board.busy_probe = lambda: bool(self.j.load_txn())   # 0.3.5 (P4): page warning
            manifest_digest = release_status.manifest_identity()
            self.board.release_probe = lambda: release_status.observations(
                self.j, manifest_digest, self.in_standby)

    SNAPSHOT_EVERY = 15.0      # seconds between page snapshots while waiting (0.3.49)

    def _should_stop(self) -> bool:
        """Every wait (owner approval, Core restart, probes) asks this about once a second. 0.3.49: it is also the
        heartbeat: it re-arms the hang dump and refreshes the page's snapshot, so a legitimate long wait never looks
        like a hang and the page never reads the Journal itself."""
        self.beat()
        return self.stop

    def beat(self, *, force: bool = False) -> None:
        if self.forensics is not None:
            self.forensics.tick()
        board = self.board
        if board is None:
            return
        now = time.monotonic()
        if force or now - self._last_snapshot >= self.SNAPSHOT_EVERY:
            self._last_snapshot = now
            self._last_busy = now
            board.refresh_snapshot()
        elif now - self._last_busy >= 0.5:      # the install warning must not lag: one small Journal read
            self._last_busy = now
            board.refresh_busy()
        else:
            board.beat()

    def ensure_engine(self) -> Engine:
        if self.engine is None:
            owner_id = approval.resolve_owner(self.ha, self.o.owner_username)
            if self.expected_owner_id is not None and owner_id != self.expected_owner_id:
                raise WriterError("WRITER_OWNER_CHANGED")
            settings = Settings(notify_service=self.o.notify_service, owner_user_id=owner_id,
                                dry_run=self.o.dry_run, require_auth=self.o.require_phone_unlock,
                                timing=self.timing, board=self.board, open_url=self.open_url,
                                should_stop=self._should_stop, run_id=self.run_id, boot_id=self.boot_id,
                                started_at=self.started_at)
            self.engine = Engine(self.ha, self.gh, self.pk, self.j, settings)
        return self.engine

    def _check_writer(self) -> None:
        if self.writer_lease is None:
            raise WriterError("WRITER_NOT_HELD")
        self.writer_lease.check()

    @contextmanager
    def _writer_operation(self):
        if self.writer_factory is None:
            yield
            return
        try:
            with self.writer_factory() as lease:
                self.writer_lease = lease
                yield
                lease.check()
        except WriterError as err:
            self.writer_busy = str(err) == "WRITER_BUSY"
            if not self.writer_busy:
                # A lost writer cannot read or freeze through a migrated Journal.
                # Retain pending bytes and contain this process in memory.
                self.contained = str(err)[:120] or "WRITER_UNSAFE"
            raise
        except WorkingError as err:
            # D6(a): the migrated runtime refused or was revoked. Contain in memory for the rest of this run.
            # Never freeze or write through the selected shared Journal without a fresh permit: that would
            # bypass the writer. A durable containment marker needs the separate private-state boundary.
            self.contained = str(err)[:120] or "FORWARD_HELD"
            raise
        finally:
            self.writer_lease = None

    def _request_raw(self, request_id: str, ref: str) -> bytes:
        """The request's bytes on the branch; 0.3.40: a page re-ask has no file there and is rebuilt from its ids
        (its original's ledger entry names it in ``reasked_by``, written before the run)."""
        try:
            return self.gh.read_file(f"{REQUESTS_DIR}/{request_id}/manifest.json", ref)
        except net.NetError as err:
            original = page_original(request_id, self.j.ledger()) if err.status == 404 else None
            if original is None:
                raise
            return page_raw(request_id, original)

    def _manifest_at(self, request_id: str, ref: str):
        raw = self._request_raw(request_id, ref)
        if is_reask(raw):   # 0.3.8: recovery of a re-ask resolves to its original (digest checked by the engine)
            rq = parse_reask(raw)
            original = parse(self.gh.read_file(f"{REQUESTS_DIR}/{rq.reask_of}/manifest.json", ref))
            return self._reask_run(original, rq.request_id, rq.tracking_issue, rq.reask_of)
        return parse(raw)

    @staticmethod
    def _reask_run(original: Manifest, request_id: str, issue: int | None, reask_of: str) -> Manifest:
        """0.3.8: the ORIGINAL manifest's content under the re-ask's id (journal, approval, install record and
        result all belong to the re-ask). Files, hashes, checks and digest are the original's, unchanged."""
        return dataclasses.replace(original, request_id=request_id, tracking_issue=issue or original.tracking_issue,
                                   reask_of=reask_of)

    def key(self, request_id: str) -> str:
        """Dry-run results never consume the request id: the real run can follow."""
        return f"{request_id}#dry" if self.o.dry_run else request_id

    def status(self, state: str, attributes: dict) -> None:
        """Publish status, but never while a transaction is pending.

        The pending transaction's marker lives in the same entity; overwriting it
        (or re-writing it after an App restart) would hide a Core restart.
        """
        if self.j.load_txn():
            return
        if self.writer_factory is None:
            self.ha.publish_status(state, attributes)
        elif self.writer_lease is not None:
            self._check_writer()
            self.ha.publish_status(state, attributes)
        else:
            # Reads do not hold the writer lease. Only the shared status update
            # takes a short lease, so it cannot erase another writer's marker.
            try:
                with self._writer_operation():
                    self._check_writer()
                    self.ha.publish_status(state, attributes)
            except WriterError as err:
                self.writer_busy = True
                self.diag.add(diagnose.classify(err, branch=self.o.requests_branch,
                                                repo=self.o.github_repo,
                                                notify_service=self.o.notify_service))

    def finish(self, request_id: str, digest: str, issue: int | None, result: Result,
               key: str | None = None, writer_result: bool = False) -> None:
        if self.writer_factory is not None and (writer_result or self.writer_lease is not None):
            self._check_writer()
        if self.engine is not None and self.engine.notes:
            # Plain-English explanations first, so they survive the push's length limit.
            result.reasons = list(self.engine.notes) + list(result.reasons)
            self.engine.notes = []
        self.last_result = f"{request_id}: {result.outcome}"
        self.j.record(key or self.key(request_id), digest, result.outcome)
        if result.restart_timed_out:   # 0.3.11: lets a chat re-ask it (reask.reaskable)
            self.j.annotate(key or self.key(request_id), restart_timed_out=True)
        self.j.audit(request_id, "OUTCOME", outcome=result.outcome, reasons=result.reasons[:5])
        self.status(result.outcome, {"request_id": request_id, "version": VERSION,
                                     "dry_run": self.o.dry_run})
        approval.inform(self.ha, self.o.notify_service, f"Deployer: {result.outcome}",
                        f"{request_id}\n" + "\n".join(str(r)[:300] for r in result.reasons[:3]))
        if issue:
            try:
                self.gh.comment(issue, report_markdown(request_id, result, self.o.dry_run, self._usage()))
            except net.NetError as err:
                self.j.audit(request_id, "REPORT_FAILED", error=str(err)[:200])

    def _usage(self) -> dict | None:
        """0.3.76: the history's size; None when it cannot be measured (never a reason to change a result)."""
        try:
            return self.j.usage()
        except Exception as err:  # noqa: BLE001 - information only
            LOG.info("history size not measured: %s", type(err).__name__)
            return None

    def _check_history_size(self) -> dict | None:
        """0.3.76 (MB-FABRIC-81): the size for the status; from 80 percent a reason, and one push per 5 percent."""
        usage = self._usage()
        if usage is None or usage["percent"] < HISTORY_WARN_PERCENT:
            return usage
        reason = diagnose.history_size(usage)
        self.diag.add(reason)
        key = f"{reason.code}:{min(usage['percent'], 100) // 5 * 5}"
        try:
            if not self.j.noted(key):
                with self._writer_operation():
                    self.j.note("", key)
                approval.inform(self.ha, self.o.notify_service, "House Brain Deployer: history nearly full",
                                reason.line())
        except Exception as err:  # noqa: BLE001 - a full history must not break the poll that reports it
            LOG.warning("history size notice not recorded: %s", type(err).__name__)
        return usage

    def _earlier_result(self, request_id: str, raw: bytes) -> reported.Reported | None:
        """The Deployer's own earlier result for this id on GitHub. A failed read is None, asked as before (0.3.76).
        A moved-history request is never looked up: its own path knows after the restart what was done (0.3.23)."""
        if request_id in self._earlier:
            return self._earlier[request_id]
        found = None
        if legacy_migrate.kind(raw) is None:
            try:
                known, found = reported.find(self.gh, _issue_of(raw), request_id)
            except reported.Unsure:
                raise
            except Exception as err:  # noqa: BLE001 - a failed read asks as before
                LOG.info("earlier result of %s not readable (%s): asking as usual", request_id, type(err).__name__)
                return None
            if not known:
                return None
        self._earlier[request_id] = found
        return found

    def _already_reported(self, request_id: str, raw: bytes, digest: str, key: str) -> bool:
        """0.3.76 (MB-FABRIC-121): True when this id's result is on GitHub from this Deployer itself but not in its
        history. Nothing is asked. The ledger gets REFUSED, never the earlier outcome: that word proves dashboard
        ownership and allows a re-ask, and a comment must not grant either. Any doubt: False, the owner is asked.
        0.3.77 (MB-FABRIC-236): a missed ask is no result (False: asked as before), unless a re-ask settled it; a
        result that froze the Deployer freezes it again."""
        if self.o.dry_run:
            return False
        try:
            earlier = self._earlier_result(request_id, raw)
        except reported.Unsure as err:   # only half read: nothing is asked now, and it is read again next time
            self.diag.add(diagnose.half_read(request_id, err.__cause__ or err))
            return True
        if earlier is None or earlier.missed:
            earlier = self._settled_by_reask.get(request_id)
        if earlier is None:
            return False
        freeze = bool(earlier.frozen_by) and not self._freeze_confirmed(earlier.frozen_by)
        with self._writer_operation():
            if freeze:   # first, so that a stop right here cannot lose it
                self.j.freeze(earlier.frozen_by)
            self.j.record(key, digest, REFUSED)
            original = _reask_of(raw)
            if original:   # a filed re-ask: the original's "Try again" is not offered for something settled
                self.j.annotate(key, reask_of=original)
                self.j.link_reask(original, key)
            self._record_lost(earlier.frozen_by or earlier.by, request_id)
            self.j.audit(request_id, "ALREADY_REPORTED", earlier_outcome=earlier.outcome, reported_at=earlier.at,
                         by=earlier.by, frozen_by=earlier.frozen_by if freeze else "")
        self.last_result = f"{request_id}: already handled on {earlier.at[:10]}"
        if freeze:
            self._say_frozen_again(earlier)
            return True
        reason = diagnose.already_reported(request_id, earlier.outcome, earlier.at, earlier.by, earlier.complete)
        self.diag.add(reason)
        approval.inform(self.ha, self.o.notify_service,
                        diagnose.already_reported_title(earlier.outcome, earlier.by), reason.line())
        return True

    def _freeze_confirmed(self, frozen_by: str) -> bool:
        """The owner's own word in the App's settings, which a lost history does not take away. An Undo's freeze is
        cleared by its install's id: the settings page takes no "#"."""
        return bool(self.o.clear_freeze_for) and self.o.clear_freeze_for == frozen_by.removesuffix(undo.SUFFIX)

    def _say_frozen_again(self, earlier: reported.Reported) -> None:
        reason = diagnose.frozen_again(earlier.frozen_by, earlier.at)
        self.diag.add(reason)
        if not self.j.noted(reason.key):
            self.j.note(reason.request_id, reason.key)
        approval.inform(self.ha, self.o.notify_service, "House Brain Deployer: paused again for safety", reason.line())

    def _look_back(self, unknown: list[str], known: list[str], ledger: dict, head: str) -> bool:
        """0.3.77 (MB-FABRIC-236): before anything is asked, every id this history does not know is looked up once per
        App run, so that a lost freeze comes back before another request can run. After a power cut, or when a lost
        result was found, also the newest known ids: their Undo and "Try again" have no request of their own.
        True: this check ends here."""
        self._unknown = frozenset(unknown)
        fresh = [r for r in unknown if r not in self._looked_back]
        lost = self.forensics is not None and self.forensics.previous.get("verdict") == "killed_or_power_loss"
        for request_id in fresh[:LOOK_BACK_PER_POLL]:
            self.beat()
            try:
                raw = self._request_raw(request_id, head)
                earlier = self._earlier_result(request_id, raw)
            except (net.NetError, reported.Unsure):
                earlier = None   # named, and held or asked, by the check itself
            if earlier is not None and earlier.frozen_by:   # a busy writer raises here: then it is looked up again
                self._already_reported(request_id, raw, hashlib.sha256(raw).hexdigest(), request_id)
                if self.j.frozen_by():
                    return True
            self._looked_back.add(request_id)
            if earlier is None:
                continue
            lost = True
            original = _reask_of(raw)
            if original and not earlier.missed:
                self._settled_by_reask[original] = earlier
        if len(fresh) > LOOK_BACK_PER_POLL:
            self.diag.add(diagnose.reading_back(len(fresh) - LOOK_BACK_PER_POLL))
            return True
        if not lost:
            return False
        newest = sorted(known, key=lambda r: str(ledger[r].get("at")), reverse=True)[:LOOK_BACK_KNOWN]
        for request_id in [r for r in newest if r not in self._looked_back]:
            self.beat()
            try:
                earlier = self._earlier_result(request_id, self._request_raw(request_id, head))
            except (net.NetError, reported.Unsure):
                earlier = None
            if earlier is not None and self._restore_lost(request_id, earlier, ledger):
                return True
            self._looked_back.add(request_id)
        return False

    def _record_lost(self, by: str, original: str) -> None:
        """Close an Undo or a page re-ask of ``original`` whose result only GitHub still has. Neither has a request
        of its own, so nothing else would write it down; a filed re-ask has one and is held by its own check."""
        ledger = self.j.ledger()
        if by in ledger or by in self._unknown:
            return
        if by.endswith(undo.SUFFIX):
            self.j.record(by, "undo", REFUSED)
        elif by.startswith(original + PAGE_SUFFIX):
            self.j.record(by, hashlib.sha256(page_raw(by, original)).hexdigest(), REFUSED)
            self.j.annotate(by, reask_of=original)
            self.j.link_reask(original, by)

    def _restore_lost(self, original: str, earlier: reported.Reported, ledger: dict) -> bool:
        """A result of this known id's Undo or page re-ask that is on GitHub but not in the history: it is written
        down as closed, so "Try again" is not offered for something settled, and its freeze comes back. True: frozen."""
        by = earlier.frozen_by or earlier.by
        if by in ledger or by in self._unknown or earlier.missed:
            return False
        freeze = bool(earlier.frozen_by) and not self._freeze_confirmed(by)
        with self._writer_operation():
            if freeze:
                self.j.freeze(by)
            self._record_lost(by, original)
            self.j.audit(by, "ALREADY_REPORTED", earlier_outcome=earlier.outcome, reported_at=earlier.at, by=by,
                         frozen_by=by if freeze else "")
        if freeze:
            self._say_frozen_again(earlier)
        return freeze

    @_writer_guarded
    def recover(self, head: str) -> None:
        engine = self.ensure_engine()

        def manifest_for(rid: str):
            try:
                if rid.endswith(undo.SUFFIX):
                    record = self.j.install(rid[: -len(undo.SUFFIX)])
                    return undo.build(record)[0] if record else None
                return self._manifest_at(rid, head)
            except Exception:  # noqa: BLE001
                return None

        recovered = engine.recover(manifest_for)
        if recovered:
            rid, result = recovered
            m = manifest_for(rid)
            if m is not None and m.reask_of:
                self._finish_reask(rid, self._raw_digest(rid, head), m.tracking_issue, result, m.reask_of,
                                   writer_result=True)
            else:
                self.finish(rid, m.digest if m else "unknown", m.tracking_issue if m else None, result,
                            writer_result=True)
            if result.outcome == FAILED_MANUAL:
                self.j.freeze(rid)

    def _raw_digest(self, request_id: str, ref: str) -> str:
        try:
            return hashlib.sha256(self._request_raw(request_id, ref)).hexdigest()
        except Exception:  # noqa: BLE001 - recorded as unknown; the id is final either way
            return "unknown"

    # ------------------------------------------------------------------ re-ask (0.3.8)
    def _finish_reask(self, request_id: str, digest: str, issue: int | None, result: Result, reask_of: str,
                      writer_result: bool = False) -> None:
        result.facts = dict(result.facts or {})
        result.facts["reask_of"] = reask_of
        self.finish(request_id, digest, issue, result, writer_result=writer_result)
        self.j.annotate(self.key(request_id), reask_of=reask_of)

    def _reask_refused(self, request_id: str, digest: str, reask_of: str, code: str, detail: str,
                       issue: int | None) -> None:
        reason = diagnose.reask_refused(code, request_id, reask_of, detail)
        self.j.audit(request_id, "REASK_REFUSED", code=code, reask_of=reask_of)
        text = f"{code}: {reason.text}" + (f" What to do: {reason.fix}" if reason.fix else "")
        self._finish_reask(request_id, digest, issue, Result(REFUSED, [text]), reask_of)

    @_writer_guarded
    def _reask(self, request_id: str, raw: bytes, digest: str, head: str) -> bool:
        """0.3.8 (owner pop-up 2026-10-08): ask a TIMED_OUT request again, by reference. Returns True when the
        poll must end (an approval was asked or the daily limit holds it). Never approves anything itself."""
        try:
            rq = parse_reask(raw)
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [f"reask: {err.code}"]))
            return False
        if rq.request_id != request_id:
            self.finish(request_id, digest, rq.tracking_issue,
                        Result(REFUSED, ["request_id does not match its directory"]))
            return False
        original_raw: bytes | None = None
        try:   # re-read at the current branch head (it is pinned to the ledger digest below)
            original_raw = self.gh.read_file(f"{REQUESTS_DIR}/{rq.reask_of}/manifest.json", head)
        except net.NetError as err:
            if err.status != 404:
                self.diag.add(diagnose.unreadable(request_id, err))
                return False
        # Results go to the re-ask's tracking issue, else the original's.
        issue = rq.tracking_issue or (_issue_of(original_raw) if original_raw is not None else None)
        ledger = self.j.ledger()
        refused = check_ledger(ledger, rq)
        if refused:
            self._reask_refused(request_id, digest, rq.reask_of, refused[0], refused[1], issue)
            return False
        if original_raw is None:
            self._reask_refused(request_id, digest, rq.reask_of, "REASK_ORIGINAL_CHANGED", "no longer there", issue)
            return False
        if hashlib.sha256(original_raw).hexdigest() != ledger[rq.reask_of].get("digest"):
            self._reask_refused(request_id, digest, rq.reask_of, "REASK_ORIGINAL_CHANGED", "changed", issue)
            return False
        dash = dashboards.kind(original_raw)
        if dash in dashboards.READ_ONLY_KINDS:   # 0.3.46: a read-only scan is re-filed, like a lookup (0.3.54: snapshot)
            self._reask_refused(request_id, digest, rq.reask_of, "REASK_LOOKUP", "", issue)
            return False
        if dash is not None:
            return self._reask_dashboard(request_id, digest, issue, rq, original_raw)
        if dashboard_d5.is_d5(original_raw):
            return self._reask_dashboard_d5(request_id, digest, issue, rq, original_raw)
        if integration_install.is_request(original_raw):   # 0.3.58: an add-on install is filed again, never re-asked
            self._reask_refused(request_id, digest, rq.reask_of, "REASK_INTEGRATION", "", issue)
            return False
        if mac_install.is_request(original_raw):   # 0.3.75: a missed MacBook approval can be asked again
            return self._mac_install(request_id, original_raw, digest, self.key(request_id), reask_of=rq.reask_of,
                                     issue=issue)
        if package_archive.is_request(original_raw):   # 0.3.77: a missed "put the old backups away?"
            return self._package_archive(request_id, original_raw, digest, self.key(request_id), reask_of=rq.reask_of,
                                         issue=issue)
        if is_lookup(original_raw):
            self._reask_refused(request_id, digest, rq.reask_of, "REASK_LOOKUP", "", issue)
            return False
        try:
            original = parse(original_raw)
        except ManifestError as err:
            self._finish_reask(request_id, digest, issue, Result(REFUSED, [f"manifest: {err.code}"]), rq.reask_of)
            return False
        if not any(fnmatchcase(original.source_ref, g) for g in self.o.source_ref_allowlist):
            self._finish_reask(request_id, digest, issue, Result(REFUSED, ["source_ref not in allowlist"]),
                               rq.reask_of)
            return False
        limited = self._limit_reason(request_id)
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, issue)
            self._offer_lift()
            return True   # try again on a later poll; not recorded in the ledger
        if not self.o.dry_run:   # practice-mode re-asks change nothing and never use up a re-ask
            self.j.link_reask(rq.reask_of, request_id)
        self.j.audit(request_id, "REASK", reask_of=rq.reask_of, requested_by=rq.requested_by)
        result = self.ensure_engine().run(self._reask_run(original, request_id, issue, rq.reask_of))
        self._finish_reask(request_id, digest, issue, result, rq.reask_of, writer_result=True)
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(request_id)
        return True

    def _reask_dashboard(self, request_id: str, digest: str, issue: int | None, rq, original_raw: bytes) -> bool:
        """0.3.46 (live 2026-11-02: the page's Try again of a timed-out dashboard rename was REFUSED
        ``manifest: MISSING_KEY``): a dashboard rename or undo asked again runs the dashboard path under the
        re-ask's id, with a fresh owner approval, the daily limit, the same scan binding (config SHA-256 and count)
        and its own Undo copy (``undo_of`` = the re-ask id). Returns True when the poll must end."""
        try:
            req = dashboards.parse(original_raw)
        except ManifestError as err:
            self._finish_reask(request_id, digest, issue, Result(REFUSED, [f"dashboard: {err.code}"]), rq.reask_of)
            return False
        of = rq.reask_of
        held = self._limit_reason(request_id)   # the same daily install limit as a re-asked install
        if held:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(held)
            self._announce_hold(held, issue)
            self._offer_lift()
            return True   # try again on a later poll; not recorded in the ledger
        if not self.o.dry_run:
            self.j.link_reask(of, request_id)
        self.j.audit(request_id, "REASK", reask_of=of, requested_by=rq.requested_by)
        req = dataclasses.replace(req, request_id=request_id, tracking_issue=issue or req.tracking_issue)
        engine = self.ensure_engine()
        if req.kind == "rename":
            result = dashboards.run_rename(engine, req, self._data_dir(), self.o.dry_run)
        else:
            result = dashboards.run_undo(engine, req, self._data_dir(), self.o.dry_run)
        self._finish_reask(request_id, digest, issue, result, rq.reask_of)
        return True

    def _reask_dashboard_d5(self, request_id: str, digest: str, issue: int | None, rq,
                            original_raw: bytes) -> bool:
        """Re-ask only a timed-out D5 request with a fresh authenticated owner tap.

        The original request and candidate hash remain immutable; the replacement
        id is journalled separately, with its own exact-source and drift checks.
        Invoked inside _reask's existing exclusive writer-operation boundary.
        """
        try:
            req = dashboard_d5.parse(original_raw)
        except dashboard_d5.D5Refused as err:
            self._finish_reask(request_id, digest, issue,
                               Result(REFUSED, ["d5: " + err.reason]), rq.reask_of)
            return False
        held = self._limit_reason(request_id)
        if held:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(held)
            self._announce_hold(held, issue)
            self._offer_lift()
            return True
        if not self.o.dry_run:
            self.j.link_reask(rq.reask_of, request_id)
        self.j.audit(request_id, "REASK", reask_of=rq.reask_of, requested_by=rq.requested_by)
        req = dataclasses.replace(req, request_id=request_id, tracking_issue=issue or req.tracking_issue,
                                  digest=digest)
        result = dashboard_d5_runner.run(self.ensure_engine(), req, self._data_dir(), self.o.dry_run,
                                         ledger_key=self.key(request_id), reask_of=rq.reask_of,
                                         provenance=self._d5_provenance)
        self._finish_reask(request_id, digest, issue, result, rq.reask_of, writer_result=True)
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(request_id)
        self._complete_d5_intent(request_id, digest)
        return True

    def _lookup(self, request_id: str, raw: bytes, digest: str) -> None:
        try:
            lr = parse_lookup(raw)
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [f"lookup: {err.code}"]), key=request_id)
            return
        if lr.request_id != request_id:
            self.finish(request_id, digest, lr.tracking_issue,
                        Result(REFUSED, ["request_id does not match its directory"]), key=request_id)
            return
        limited = self._limit_reason(request_id, lookup=True)
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, lr.tracking_issue)
            self._offer_lift()
            return
        result = run_lookup(self.ensure_engine(), lr)
        self.finish(request_id, lr.digest, lr.tracking_issue, result, key=request_id)

    def _companion(self, request_id: str, raw: bytes, digest: str, key: str) -> None:
        """0.3.30: the Companion key (no Home Assistant change) or the owner-approved Companion set-up."""
        try:
            req = companion_setup.parse(raw)
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [f"companion: {err.code}"]), key=key)
            return
        if req.request_id != request_id:
            self.finish(request_id, digest, req.tracking_issue,
                        Result(REFUSED, ["request_id does not match its directory"]), key=key)
            return
        limited = self._limit_reason(request_id, lookup=req.kind == "key")
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, req.tracking_issue)
            self._offer_lift()
            return
        engine = self.ensure_engine()
        if req.kind == "key":
            result = companion_setup.run_key(engine, req, self._data_dir())
        else:
            result = companion_setup.run_setup(engine, req, self._data_dir(), self.o.dry_run)
        self.finish(request_id, req.digest, req.tracking_issue, result, key=key)

    def _dell(self, request_id: str, raw: bytes, digest: str, key: str) -> None:
        """0.3.65 (MB-HOST-11): the owner-approved set-up of the Dell AI agent (no files, no restart)."""
        try:
            req = dell_ai_setup.parse(raw)
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [f"dell_ai: {err.code}"]), key=key)
            return
        if req.request_id != request_id:
            self.finish(request_id, digest, req.tracking_issue,
                        Result(REFUSED, ["request_id does not match its directory"]), key=key)
            return
        limited = self._limit_reason(request_id)
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, req.tracking_issue)
            self._offer_lift()
            return
        result = dell_ai_setup.run(self.ensure_engine(), req, self.o.dry_run)
        self.finish(request_id, req.digest, req.tracking_issue, result, key=key)

    def _dell_update(self, request_id: str, raw: bytes, digest: str, key: str) -> None:
        """0.3.66 (MB-HOST-11 P3d): the owner-approved swap of the Dell agent's instructions to a pinned version."""
        try:
            req = dell_ai_update.parse(raw)
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [f"dell_ai_update: {err.code}"]), key=key)
            return
        if req.request_id != request_id:
            self.finish(request_id, digest, req.tracking_issue,
                        Result(REFUSED, ["request_id does not match its directory"]), key=key)
            return
        limited = self._limit_reason(request_id)
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, req.tracking_issue)
            self._offer_lift()
            return
        result = dell_ai_update.run(self.ensure_engine(), req, self.o.dry_run)
        self.finish(request_id, req.digest, req.tracking_issue, result, key=key)

    def _mac_install(self, request_id: str, raw: bytes, digest: str, key: str, reask_of: str = "",
                     issue: int | None = None) -> bool:
        """0.3.75 (MB-COORD-141): one Approve for an update of a service on the Sessions MacBook. The Deployer only
        signs a note; it never contacts the MacBook. Returns True when the poll must end."""
        def done(req_digest: str, to: int | None, result: Result) -> None:
            if reask_of:
                self._finish_reask(request_id, req_digest, to, result, reask_of)
            else:
                self.finish(request_id, req_digest, to, result, key=key)
        try:
            req = mac_install.parse(raw)
        except ManifestError as err:
            done(digest, issue, Result(REFUSED, [f"mac_install: {err.code}"]))
            return True
        if req.request_id != (reask_of or request_id):
            done(digest, req.tracking_issue, Result(REFUSED, ["request_id does not match its directory"]))
            return True
        if not mac_install.mac_note.RE_REQUEST_ID.fullmatch(request_id):
            done(digest, req.tracking_issue, Result(REFUSED, ["mac_install: PATTERN"]))
            return True
        store = mac_install.Store(self._data_dir())
        if store.last_request() == request_id:   # signed, then this App stopped before it could write that down
            done(req.digest, issue or req.tracking_issue, mac_install.already_signed(
                req, still_counts=store.waiting(time.time()) is not None))
            return True
        current = store.waiting(time.time())
        if current is not None:
            self.diag.add(diagnose.mac_install_waiting(request_id, str(current.get("request_id")),
                                                       float(current["expires_at"])))
            return False   # not recorded: asked on a later poll; other requests go on meanwhile
        limited = self._limit_reason(request_id)
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, req.tracking_issue)
            self._offer_lift()
            return True
        if reask_of:
            req = dataclasses.replace(req, request_id=request_id, digest=digest,
                                      tracking_issue=issue or req.tracking_issue)
            if not self.o.dry_run:
                self.j.link_reask(reask_of, request_id)
            self.j.audit(request_id, "REASK", reask_of=reask_of, requested_by=req.requested_by)
        done(req.digest, req.tracking_issue, mac_install.run(self.ensure_engine(), req, self.o.dry_run, store))
        return True

    def _dashboard(self, request_id: str, raw: bytes, digest: str, key: str) -> None:
        """0.3.43: the read-only dashboard scan, or the owner-approved dashboard rename / undo; 0.3.54: the read-only
        dashboard snapshot (hbd/dashboard_snapshot.py)."""
        try:
            req = dashboards.parse(raw)
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [f"dashboard: {err.code}"]), key=key)
            return
        if req.request_id != request_id:
            self.finish(request_id, digest, req.tracking_issue,
                        Result(REFUSED, ["request_id does not match its directory"]), key=key)
            return
        limited = self._limit_reason(request_id, lookup=req.kind in dashboards.READ_ONLY_KINDS)
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, req.tracking_issue)
            self._offer_lift()
            return
        engine = self.ensure_engine()
        if req.kind == "scan":
            result = dashboards.run_scan(engine, req, self._data_dir())   # 0.3.56: tag key in /data
        elif req.kind == "snapshot":   # 0.3.54: read-only; parts are posted on the tracking issue before the result
            result = dashboard_snapshot.run(engine, req, lambda body: self.gh.comment(req.tracking_issue, body),
                                            VERSION)
        elif req.kind == "rename":
            result = dashboards.run_rename(engine, req, self._data_dir(), self.o.dry_run)
        else:
            result = dashboards.run_undo(engine, req, self._data_dir(), self.o.dry_run)
        self.finish(request_id, req.digest, req.tracking_issue, result, key=key)

    def _d5_provenance(self, provenance_id: str, dashboard: str) -> str:
        """0.3.52: the hash D5 last wrote to ``dashboard`` (ledger + exact request file), else D5Refused.

        Reads the request files at the current requests-branch head; their SHA-256 must equal the
        digests this Deployer recorded when it acted on them (dashboard_d5_owned)."""
        head = self.gh.branch_head(self.o.requests_branch)

        def read(rid: str) -> bytes:
            return self.gh.read_file(f"{REQUESTS_DIR}/{rid}/manifest.json", head)
        return dashboard_d5_owned.resolve(self.j.ledger(), read, provenance_id, dashboard)

    def _complete_d5_intent(self, rid: str, digest: str) -> None:
        """Ledger has been recorded: clear only our exact fenced D5 intent."""
        if dashboard_d5_recovery.exists(self._data_dir()):
            dashboard_d5_recovery.clear(self._data_dir(), rid, digest)

    @_writer_guarded
    def _recover_dashboard_d5(self) -> None:
        """On restart, inspect only; NEVER replay a dashboard create/patch."""
        folder = self._data_dir()
        try:
            pending = dashboard_d5_recovery.load(folder)
        except dashboard_d5_recovery.D5RecoveryError:
            # Invalid or possibly tampered record gives no authority to infer
            # that a dashboard change should be applied or rolled back.
            self.contained = "D5_PENDING_INVALID"
            return
        rid, digest, key = pending["request_id"], pending["digest"], pending["ledger_key"]
        prior = self.j.ledger().get(key)
        if prior is not None:
            if prior.get("digest") != digest:
                self.contained = "D5_LEDGER_DIGEST_CONFLICT"
                return
            if prior.get("outcome") == FAILED_MANUAL:
                self.j.freeze(rid)
            dashboard_d5_recovery.clear(folder, rid, digest)
            return
        result = dashboard_d5_recovery.recover_result(self.ha, pending)
        self.finish(rid, digest, pending["tracking_issue"], result, key=key, writer_result=True)
        if pending["reask_of"]:
            self.j.annotate(key, reask_of=pending["reask_of"])
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(rid)
        dashboard_d5_recovery.clear(folder, rid, digest)

    @_writer_guarded
    def _dashboard_d5(self, request_id: str, raw: bytes, digest: str, key: str) -> None:
        """0.3.50 D5: strict source classification, genuine owner tap, and writer custody.

        Keeps legacy scan/rename/undo intact and refuses unverified source before
        presenting an approval. No request is filed by this code path.
        """
        try:
            req = dashboard_d5.parse(raw)
        except dashboard_d5.D5Refused as err:
            self.finish(request_id, digest, None, Result(REFUSED, ["d5: " + err.reason]), key=key,
                        writer_result=True)
            return
        if req.request_id != request_id:
            self.finish(request_id, digest, req.tracking_issue,
                        Result(REFUSED, ["D5 request_id does not match directory"]),
                        key=key, writer_result=True)
            return
        held = self._limit_reason(request_id)
        if held:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(held)
            self._announce_hold(held, req.tracking_issue)
            self._offer_lift()
            return
        result = dashboard_d5_runner.run(self.ensure_engine(), req, self._data_dir(), self.o.dry_run,
                                         ledger_key=key, provenance=self._d5_provenance)
        self.finish(request_id, req.digest, req.tracking_issue, result, key=key, writer_result=True)
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(request_id)
        self._complete_d5_intent(request_id, req.digest)

    @_writer_guarded
    def _integration(self, request_id: str, raw: bytes, digest: str, key: str) -> None:
        """0.3.58: install the weather add-on (one fixed integration) from merged code, after two owner taps."""
        try:
            req = integration_install.parse(raw)
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [f"integration: {err.code}"]), key=key,
                        writer_result=True)
            return
        if req.request_id != request_id:
            self.finish(request_id, digest, req.tracking_issue,
                        Result(REFUSED, ["request_id does not match its directory"]), key=key, writer_result=True)
            return
        if not any(fnmatchcase(req.source_ref, g) for g in self.o.source_ref_allowlist):
            self.finish(request_id, digest, req.tracking_issue, Result(REFUSED, ["source_ref not in allowlist"]),
                        key=key, writer_result=True)
            return
        held = self._limit_reason(request_id)
        if held:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(held)
            self._announce_hold(held, req.tracking_issue)
            self._offer_lift()
            return
        result = integration_install.run(self.ensure_engine(), req, self._data_dir(), self.o.dry_run, key)
        self.finish(request_id, req.digest, req.tracking_issue, result, key=key, writer_result=True)
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(request_id)
        integration_install.clear(self._data_dir(), request_id, req.digest)

    @_writer_guarded
    def _recover_integration(self) -> None:
        """0.3.58: finish an interrupted add-on install from its intent record; never move it forward."""
        folder = self._data_dir()
        try:
            pending = integration_install.load(folder)
        except integration_install.InstallError:
            self.contained = "INTEGRATION_PENDING_INVALID"   # no authority to move any folder
            return
        rid, digest, key = pending["request_id"], pending["digest"], pending["ledger_key"]
        prior = self.j.ledger().get(key)
        if prior is not None:
            if prior.get("digest") != digest:
                self.contained = "INTEGRATION_LEDGER_DIGEST_CONFLICT"
                return
            if prior.get("outcome") == FAILED_MANUAL:
                self.j.freeze(rid)
            integration_install.clear(folder, rid, digest)
            return
        result = integration_install.recover(self.ensure_engine(), pending, folder)
        self.finish(rid, digest, pending["tracking_issue"], result, key=key, writer_result=True)
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(rid)
        integration_install.clear(folder, rid, digest)

    def _package_archive(self, request_id: str, raw: bytes, digest: str, key: str, reask_of: str = "",
                         issue: int | None = None) -> bool:
        """0.3.77 (MB-FABRIC-35): move the old backup copies into one dated archive folder, after one owner tap.
        The caller holds the writer operation (``_reask`` is already inside one, and it cannot be taken twice)."""
        def done(to: int | None, result: Result) -> None:
            if reask_of:
                self._finish_reask(request_id, digest, to, result, reask_of, writer_result=True)
            else:
                self.finish(request_id, digest, to, result, key=key, writer_result=True)
        try:
            req = package_archive.parse(raw)
        except ManifestError as err:
            done(issue, Result(REFUSED, [f"old backups: {err.code}"]))
            return True
        if req.request_id != (reask_of or request_id):
            done(req.tracking_issue, Result(REFUSED, ["request_id does not match its directory"]))
            return True
        limited = self._limit_reason(request_id)
        if limited:
            self.j.audit(request_id, "RATE_LIMITED")
            self.diag.add(limited)
            self._announce_hold(limited, req.tracking_issue)
            self._offer_lift()
            return True
        req = dataclasses.replace(req, request_id=request_id, digest=digest, tracking_issue=issue or req.tracking_issue)
        if reask_of:
            if not self.o.dry_run:
                self.j.link_reask(reask_of, request_id)
            self.j.audit(request_id, "REASK", reask_of=reask_of, requested_by=req.requested_by)
        result = package_archive.run(self.ensure_engine(), req, self._data_dir(), self.o.dry_run, self._legacy_installs(),
                                     reask_of)
        done(req.tracking_issue, result)
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(request_id)
        if not self.o.dry_run:
            package_archive.clear(self._data_dir())
        return True

    @_writer_guarded
    def _recover_package_archive(self) -> None:
        """0.3.77: go on with the list the owner approved; the same files, never a new one."""
        folder = self._data_dir()
        try:
            pending = package_archive.load(folder)
        except package_archive.ArchiveError as err:
            LOG.warning("old backups: %s; kept as %s", err, package_archive.set_aside(folder))
            return
        rid = pending["request_id"]
        prior = self.j.ledger().get(rid)
        if prior is None:
            result = package_archive.work(self.ensure_engine(), pending)
            if pending["reask_of"]:
                self._finish_reask(rid, pending["digest"], pending["tracking_issue"], result, pending["reask_of"],
                                   writer_result=True)
            else:
                self.finish(rid, pending["digest"], pending["tracking_issue"], result, key=rid, writer_result=True)
            prior = {"outcome": result.outcome}
        if prior.get("outcome") == FAILED_MANUAL:
            self.j.freeze(rid)
        package_archive.clear(folder)

    def _http_inspect(self, request_id: str, raw: bytes, digest: str) -> None:
        try:
            m = parse(raw)
            if m.request_id != request_id or m.http_operation != "inspect":
                raise ManifestError("HTTP_REQUEST_ID")
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [err.code]), key=request_id)
            return
        limited = self._limit_reason(request_id, lookup=True)
        if limited:
            self.diag.add(limited)
            self._announce_hold(limited, m.tracking_issue)
            return
        engine = self.ensure_engine()
        decision = engine._ask(m, "LOOKUP", "House Brain: inspect HTTP migration?",
                               "Read only configuration.yaml and confirmed HTTP UI settings locally. "
                               "Return hashes and readiness only; no file contents, changes or restart.",
                               self.timing.approval_timeout)
        if decision != approval.APPROVE:
            result = Result("REJECTED" if decision == approval.REJECT else "TIMED_OUT", [decision])
        else:
            try:
                _, facts = http_cleanup.inspect(self.ha, self.pk)
                result = Result("HTTP_INSPECTION_OK", [], facts)
            except Exception as err:  # noqa: BLE001 - no config/error text may leave the house
                code = str(err) if isinstance(err, http_cleanup.CleanupError) else type(err).__name__
                result = Result(REFUSED, [f"HTTP_INSPECTION:{code}"])
        self.finish(request_id, digest, m.tracking_issue, result, key=request_id)

    def _writer_enroll(self, request_id: str, raw: bytes, digest: str) -> None:
        """0.3.19 (owner pop-up 2026-10-12, #985 plan R1 E3): create the shared writer lock once."""
        from .writer import WriterError, enroll_writer
        try:
            rid, issue = writer_enroll.parse(raw)
            if rid != request_id:
                raise ManifestError("ENROLL_REQUEST_ID")
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [err.code]), key=request_id)
            return
        limited = self._limit_reason(request_id, lookup=True)
        if limited:
            self.diag.add(limited)
            self._announce_hold(limited, issue)
            return
        engine = self.ensure_engine()
        target = writer_enroll.root()
        decision = engine._ask(request_id, "LOOKUP", "House Brain: create the shared writer lock?",
                               f"Creates only the empty folder {target}/ (private) and its empty lock file, "
                               "so the Deployer and Maintenance can never write at the same time. Changes "
                               "nothing else. Anything already there in another shape is left as is.",
                               self.timing.approval_timeout)
        if decision != approval.APPROVE:
            result = Result("REJECTED" if decision == approval.REJECT else "TIMED_OUT", [decision])
        else:
            try:
                evidence = enroll_writer(target)
                LOG.info("HBD-NATIVE writer_enroll created=%s dir_ino=%s lock_ino=%s dev=%s.%s",
                         ",".join(evidence["created"]) or "none", evidence["directory"]["ino"],
                         evidence["lock"]["ino"], os.major(evidence["lock"]["dev"]), os.minor(evidence["lock"]["dev"]))
                result = Result("WRITER_ENROLLED", [], {"writer_enrollment": evidence})
            except WriterError as err:
                result = Result(REFUSED, [f"WRITER_ENROLL:{err}"])
            except Exception as err:  # noqa: BLE001 - fixed code only; no path text leaves the house
                result = Result(REFUSED, [f"WRITER_ENROLL:{type(err).__name__}"])
        self.finish(request_id, digest, issue, result, key=request_id)

    def _writer_probe(self, request_id: str, raw: bytes, digest: str) -> None:
        """0.3.21 (owner pop-up 2026-10-12, #985 plan R1 E6): try or hold the shared writer lock, after Approve."""
        from .writer import WriterError
        try:
            rid, issue, operation = writer_probe.parse(raw)
            if rid != request_id:
                raise ManifestError("PROBE_REQUEST_ID")
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [err.code]), key=request_id)
            return
        limited = self._limit_reason(request_id, lookup=True)
        if limited:
            self.diag.add(limited)
            self._announce_hold(limited, issue)
            return
        engine = self.ensure_engine()
        hold = int(writer_probe.hold_seconds())
        what = ("try the shared writer lock once and let it go at once" if operation == "try" else
                f"hold the shared writer lock for {hold // 60} minutes" if hold >= 120 else
                f"hold the shared writer lock for {hold} seconds")
        decision = engine._ask(request_id, "LOOKUP", "House Brain: test the shared writer lock?",
                               f"The Deployer will {what}. While it holds the lock the Maintenance App cannot "
                               "write. Nothing is created, changed or deleted.",
                               self.timing.approval_timeout)
        if decision != approval.APPROVE:
            result = Result("REJECTED" if decision == approval.REJECT else "TIMED_OUT", [decision])
        else:
            try:
                evidence = writer_probe.run(writer_enroll.root(), operation, should_stop=self._should_stop)
                if evidence["result"] == "ACQUIRED":
                    LOG.info("HBD-NATIVE writer_probe op=%s result=ACQUIRED held=%s ino=%s dev=%s.%s", operation,
                             evidence["held_seconds"], evidence["ino"], os.major(evidence["dev"]),
                             os.minor(evidence["dev"]))
                    result = Result("WRITER_PROBE_ACQUIRED", [], {"writer_probe": evidence})
                else:
                    LOG.info("HBD-NATIVE writer_probe op=%s result=WRITER_BUSY", operation)
                    result = Result("WRITER_PROBE_BUSY", [], {"writer_probe": evidence})
            except WriterError as err:
                result = Result(REFUSED, [f"WRITER_PROBE:{err}"])
            except Exception as err:  # noqa: BLE001 - fixed code only; no path text leaves the house
                result = Result(REFUSED, [f"WRITER_PROBE:{type(err).__name__}"])
        self.finish(request_id, digest, issue, result, key=request_id)

    def _legacy(self, request_id: str, raw: bytes, digest: str) -> None:
        """0.3.23 (#985 plan M4/M5; owner pop-ups 2026-10-13): Prepare, Select or Unselect the moved history."""
        from .writer import WriterError
        try:
            schema, rid, issue, fields = legacy_migrate.parse(raw)
            if rid != request_id:
                raise ManifestError("LEGACY_REQUEST_ID")
        except ManifestError as err:
            self.finish(request_id, digest, None, Result(REFUSED, [err.code]), key=request_id)
            return
        limited = self._limit_reason(request_id, lookup=True)
        if limited:
            self.diag.add(limited)
            self._announce_hold(limited, issue)
            return
        engine = self.ensure_engine()
        data_dir, now = self.j.dir, time.time()
        runtime = getattr(self, "migrated_runtime", None)
        if (runtime is not None and schema == legacy_migrate.SELECT
                and runtime.scope.operation_id == legacy_migrate.make_scope(
                    fields["prepared_request_id"], runtime.scope.owner_id, 0).operation_id):
            # Review finding 2: the Select's own result was written after the merge, so the moved history does
            # not hold it. It is this run's selection: record it as applied instead of refusing it again.
            self.finish(request_id, digest, issue, Result("LEGACY_SELECTED", ["applied at this start"]),
                        key=request_id)
            return
        try:
            if runtime is not None:
                raise legacy_migrate.LegacyError("LEGACY_ALREADY_RUNNING_MOVED_HISTORY")
            if schema == legacy_migrate.PREPARE:
                shown = legacy_migrate.inspect_prepare(data_dir, fields["stage"], fields["snapshot_sha256"], now)
                c = shown["counts"]
                title = "House Brain: prepare the old Deployer's history?"
                message = (f"Copies the old Deployer's history from Maintenance's stage into the Deployer's private "
                           f"folder, merged with today's: {c['installs']} installs ({c['undone']} undone), "
                           f"{c['ledger']} results, {c['audit']} log lines, freeze {'yes' if c['frozen'] else 'no'}. "
                           f"Fingerprint {shown['planned'].result_sha256[:12]}. "
                           f"{legacy_migrate.overlap_text(shown['overlap'])} Nothing is selected yet; the old "
                           "Deployer and your packages are not changed.")
            elif schema == legacy_migrate.SELECT:
                if self.o.return_to_previous_history:
                    raise legacy_migrate.LegacyError("LEGACY_RETURN_OPTION_ON")
                shown = legacy_migrate.inspect_select(data_dir, fields["prepared_request_id"], fields["result_sha256"],
                                                      now)
                c, since = shown["counts"], shown["since"]
                title = "House Brain: use the moved history from the next start?"
                message = (f"From the next Deployer restart it runs on the moved history: {c['installs']} installs, "
                           f"{c['ledger']} results, {c['audit']} log lines (including {since['ledger']} results "
                           f"recorded since Prepare). Fingerprint {shown['planned'].result_sha256[:12]}. "
                           f"{legacy_migrate.overlap_text(shown['overlap'])} Until the "
                           "restart other requests wait. To undo before the restart, send Unselect; after it, turn "
                           "on return_to_previous_history.")
            elif schema == legacy_migrate.RESET:
                if not legacy_migrate.reset_needed(data_dir):
                    raise legacy_migrate.LegacyError("LEGACY_NOTHING_TO_RESET")
                shown = None
                title = "House Brain: set aside a half-made moved history?"
                message = ("A Select did not finish. Its working copy is renamed aside (kept, never deleted) so Select "
                           "can be sent again. The history in use and your packages do not change.")
            else:
                if not legacy_migrate.selection_present(data_dir):
                    raise legacy_migrate.LegacyError("LEGACY_NOT_SELECTED")
                shown = None
                title = "House Brain: cancel the moved-history selection?"
                message = ("The selection file is renamed aside (kept). The next start keeps using the current "
                           "history. Nothing else changes.")
        except legacy_migrate.LegacyError as err:
            self.finish(request_id, digest, issue, Result(REFUSED, [str(err)]), key=request_id)
            return
        except Exception as err:  # noqa: BLE001 - fixed code only; no path text leaves the house
            self.finish(request_id, digest, issue, Result(REFUSED, [f"LEGACY:{type(err).__name__}"]), key=request_id)
            return
        decision = engine._ask(request_id, "LOOKUP", title, message, self.timing.approval_timeout)
        if decision != approval.APPROVE:
            result = Result("REJECTED" if decision == approval.REJECT else "TIMED_OUT", [decision])
        else:
            owner = engine.s.owner_user_id
            try:
                if schema == legacy_migrate.PREPARE:
                    facts = legacy_migrate.run_prepare(data_dir=data_dir, packages_root=self.pk.root,
                                                       request_id=request_id, stage=fields["stage"],
                                                       snapshot_sha256=fields["snapshot_sha256"], shown=shown,
                                                       owner_id=owner, should_stop=self._should_stop)
                    result = Result("LEGACY_PREPARED", [], {"legacy_prepare": facts})
                elif schema == legacy_migrate.SELECT:
                    facts = legacy_migrate.run_select(data_dir=data_dir, packages_root=self.pk.root,
                                                      request_id=request_id,
                                                      prepared_request_id=fields["prepared_request_id"],
                                                      result_sha256=fields["result_sha256"], shown=shown,
                                                      owner_id=owner, should_stop=self._should_stop)
                    result = Result("LEGACY_SELECTED", [], {"legacy_select": facts})
                elif schema == legacy_migrate.RESET:
                    facts = legacy_migrate.run_reset(data_dir=data_dir)
                    result = Result("LEGACY_RESET", [], {"legacy_reset": facts})
                else:
                    facts = legacy_migrate.run_unselect(data_dir=data_dir, marker_sha256=fields["marker_sha256"])
                    result = Result("LEGACY_UNSELECTED", [], {"legacy_unselect": facts})
                LOG.info("HBD-NATIVE legacy %s result=%s", schema.split("_")[3], result.outcome)
            except (legacy_migrate.LegacyError, WriterError) as err:
                result = Result("LEGACY_FAILED", [f"LEGACY:{err}"])
            except RootBindingError as err:
                # 0.3.28: name the fixed code and the OS error behind it (e.g. ROOT_UNAVAILABLE:EACCES), never a path.
                result = Result("LEGACY_FAILED", [f"LEGACY:RootBindingError:{root_binding_code(err)}"])
            except ValueError as err:   # StoreError / CutoverError / WorkingError: fixed codes
                result = Result("LEGACY_FAILED", [f"LEGACY:{type(err).__name__}:{str(err)[:60]}"])
            except Exception as err:  # noqa: BLE001 - fixed code only
                result = Result("LEGACY_FAILED", [f"LEGACY:{type(err).__name__}"])
        self.finish(request_id, digest, issue, result, key=request_id)

    def frozen(self) -> str | None:
        rid = self.j.frozen_by()
        if rid and self._freeze_confirmed(rid) and not self.j.load_txn():
            self.j.clear_freeze()
            self.j.audit(rid, "FREEZE_CLEARED_BY_OWNER")
            return None
        return rid

    # ------------------------------------------------------------------ diagnostics (0.3.1)
    def _limit_reason(self, request_id: str, lookup: bool = False) -> diagnose.Reason | None:
        """Daily limit (0.3.2): counts installs (first approval of a request); lookups have their own
        allowance; restart approvals never count; the owner's "Allow more today" lifts it until midnight."""
        if self.j.limit_lifted_until() > time.time():
            return None
        times = self.j.approval_times_since(86400, LOOKUP_STAGES if lookup else INSTALL_STAGES)
        limit = self.o.max_approval_requests_per_day
        if len(times) < limit:
            return None
        frees_at = sorted(times)[len(times) - limit] + 86400
        return diagnose.rate_limited(request_id, len(times), limit, frees_at, lookup)

    def _offer_lift(self) -> None:
        if self.board is None:
            return
        try:
            owner = self.ensure_engine().s.owner_user_id
        except Exception:  # noqa: BLE001 - no owner id, no button (the reason is shown anyway)
            return
        self.board.offer_lift(owner)

    def _run_requested_undo(self) -> bool:
        """0.3.3: run an owner-tapped Undo (one per poll). Returns True if one ran."""
        rid = self.pending_undo or (self.board.take_undo() if self.board is not None else None)
        if not rid:
            return False
        self.pending_undo = rid
        with self._writer_operation():
            # Consume only after admission. Contention retains the owner's tap
            # for a later poll; restart persistence remains the existing board limit.
            self.pending_undo = None
            return self._execute_undo(rid)

    def _legacy_installs(self) -> frozenset:
        runtime = getattr(self, "migrated_runtime", None)
        if runtime is None:
            return frozenset()
        return legacy_migrate.legacy_install_ids(runtime.plan, self._data_dir())

    def _data_dir(self) -> str:
        return self.data_dir or self.j.dir

    def _install_open(self) -> bool:
        """Read-only: an install transaction is open in the Journal in use (no wrapped call; works when held)."""
        runtime = getattr(self, "migrated_runtime", None)
        folder = runtime.journal_root if runtime is not None and runtime.journal_root else self.j.dir
        return (os.path.lexists(os.path.join(folder, "txn.json"))
                or integration_install.exists(self._data_dir())    # 0.3.58: an open add-on install counts too
                or package_archive.exists(self._data_dir()))       # 0.3.77: and a move of old backups

    def _offer_back(self, owner: str | None = None) -> None:
        """0.3.24: show which history is in use; offer the owner-only Go back while a selection exists and no
        install is open (review 2026-10-13: never strand an interrupted install's files). Never raises."""
        if self.board is None:
            return
        try:
            data_dir = self._data_dir()
            state = legacy_migrate.history_state(data_dir,
                                                 running_moved=getattr(self, "migrated_runtime", None) is not None)
            # 0.3.37 (owner pop-up 2026-10-25 "Retire it", after #985 M9 passed): offered only between Select and the
            # restart, when it is an exact undo. Once the Deployer runs on the moved history, the previous history
            # lacks every later result and Undo record, so the page never offers it; the emergency option
            # return_to_previous_history stays.
            offer = (state == "selected" and legacy_migrate.selection_present(data_dir)
                     and not self._install_open())
            if offer and owner is None:
                owner = self.ensure_engine().s.owner_user_id
            self.board.set_history(legacy_migrate.HISTORY_LINES[state], owner or "", bool(offer and owner))
        except Exception:  # noqa: BLE001 - no button, unknown line
            self.board.set_history("", "", False)

    def _apply_back(self) -> bool:
        """Owner's Go back, before anything else in the poll and even when this run is held (it uses only /data
        and the lock, never the moved runtime's wrapped objects). True when the selection was set aside."""
        by = self.board.take_back() if self.board is not None else None
        if not by:
            return False
        if getattr(self, "migrated_runtime", None) is not None:
            # 0.3.37: a tap that was rendered before the restart (stale page) is refused on the moved history.
            LOG.warning("Go back refused: the Deployer runs on the moved history; the previous history lacks every "
                        "later result and Undo record. Emergency only: the option return_to_previous_history.")
            return False
        if self._install_open():
            LOG.warning("Go back refused: an install is still open; it is recovered first.")
            return False
        try:
            name = legacy_migrate.go_back(self._data_dir())
        except Exception as err:  # noqa: BLE001 - fixed reason only; the button comes back on the next poll
            LOG.warning("Go back failed: %s", type(err).__name__)
            return False
        LOG.warning("Go back (owner): the moved-history selection was renamed to %s; restart the Deployer to use the "
                    "previous history.", name)
        try:
            self.j.audit("", "LEGACY_GO_BACK", by=by, renamed_to=name or "")
        except Exception:  # noqa: BLE001,S110 - the log line above remains
            pass
        return True

    def _execute_undo(self, rid: str) -> bool:
        if rid in self._legacy_installs() or "*" in self._legacy_installs():
            # 0.3.24: defence in depth; such a record is never offered.
            self.diag.add(diagnose.Reason("LEGACY_UNDO_REFUSED", diagnose.HOLD,
                                          "Undo is not offered for installs made by the old Deployer.",
                                          request_id=rid))
            return False
        record = self.j.install(rid)
        undo_id = rid + undo.SUFFIX
        if record is None:
            self.finish(undo_id, "undo", None, Result(REFUSED, ["no install record for this request"]), key=undo_id)
            return True
        LOG.info("owner requested undo of %s", rid)
        result = self.ensure_engine().run_undo(record)
        self.finish(undo_id, "undo:" + str(record.get("at")), record.get("tracking_issue") or None, result,
                    key=undo_id, writer_result=True)
        if result.outcome == FAILED_MANUAL:
            self.j.freeze(undo_id)
        return True

    def _offer_again(self) -> None:
        """0.3.40: missed approvals of the last 24 h, each with an owner-only Try again. Never in practice mode."""
        if self.board is None or self.o.dry_run:
            return
        try:
            owner = self.ensure_engine().s.owner_user_id
            self.board.set_again_offers(owner, page_offers(self.j.ledger(), time.time()))
        except Exception:  # noqa: BLE001 - no owner/unreadable ledger -> no buttons this time
            self.board.set_again_offers("", [])

    def _run_requested_again(self, head: str) -> bool:
        """0.3.40 (owner pop-ups 2026-10-26 / 2026-10-31): an owner-tapped Try again runs as a re-ask by the owner,
        through the unchanged re-ask path (``_reask``: ledger guards, original pinned to its digest at ``head``,
        fresh approvals, the daily limit). Returns True when the poll must end."""
        original = self.board.take_again() if self.board is not None else None
        if not original or self.o.dry_run:
            return False
        request_id = page_id(original, self.j.ledger())
        if request_id is None:
            LOG.warning("Try again of %s refused: no valid id is left for it", original)
            return False
        raw = page_raw(request_id, original)
        LOG.info("owner tapped Try again for %s (as %s)", original, request_id)
        return self._reask(request_id, raw, hashlib.sha256(raw).hexdigest(), head)

    def _offer_undo(self) -> None:
        if self.board is None or self.o.dry_run:
            return
        try:
            owner = self.ensure_engine().s.owner_user_id
            offers = undo.offers(self.j, self.pk)
            legacy = self._legacy_installs()
            if legacy:
                # 0.3.24 (owner pop-up "Not offered by default"): old-Deployer installs get no Undo button.
                offers = [o for o in offers if "*" not in legacy and o["request_id"] not in legacy]
            self.board.set_undo_offers(owner, offers)
        except Exception:  # noqa: BLE001 - no owner/unreadable files -> no Undo buttons this time
            self.board.set_undo_offers("", [])

    def _apply_lift(self) -> None:
        by = self.board.take_lift() if self.board is not None else None
        if not by:
            return
        until = diagnose.next_local_midnight(time.time())
        self.j.lift_limit(until, by)
        LOG.info("daily limit lifted by the owner until %s", diagnose.local_time(until))

    def _announce_hold(self, reason: diagnose.Reason, issue: int | None) -> None:
        """Tell the owner (push) and the AIs (tracking issue) once per hold, never again."""
        if self.j.noted(reason.key):
            return
        self.j.note(reason.request_id, reason.key)
        approval.inform(self.ha, self.o.notify_service, "House Brain Deployer: waiting", reason.line())
        if issue:
            body = "\n".join([
                "### House Brain Deployer: request held (not a failure)", "",
                f"- **Request:** `{reason.request_id or 'all requests'}`",
                f"- **Why:** {reason.text}",
                f"- **What to do:** {reason.fix}" if reason.fix else "",
                f"- **Deployer:** `{VERSION}`", "",
                "_Posted once by House Brain Deployer (machine-generated)._"])
            try:
                self.gh.comment(issue, net.redact(body))
            except net.NetError as err:
                self.j.audit(reason.request_id, "REPORT_FAILED", error=str(err)[:200])

    def health(self) -> dict:
        last = self.diag.last_check
        lifted = self.j.limit_lifted_until()
        return {
            "version": VERSION, "dry_run": self.o.dry_run,
            "last_check": diagnose.local_time(last) if last else "never",
            "next_check": diagnose.local_time(last + self.o.poll_seconds) if last else "soon",
            "reasons": self.diag.lines() or ["All clear: nothing is held and no error."],
            "installs_asked_last_24h": len(self.j.approval_times_since(86400, INSTALL_STAGES)),
            "lookups_asked_last_24h": len(self.j.approval_times_since(86400, LOOKUP_STAGES)),
            "approval_request_limit": self.o.max_approval_requests_per_day,
            "limit_lifted_until": diagnose.local_time(lifted) if lifted > time.time() else "not lifted",
            "last_result": self.last_result or "none since start",
            # Credential Autopilot (0.3.6): dates and reason codes only; read by the Maintenance App's
            # daily credential check (sensor.house_brain_deployer_status), never a token or the key.
            "github_auth": self.gh.auth.summary() if hasattr(self.gh, "auth") else {},
            # 0.3.24 (#985): previous | prepared | selected | moved
            "history": legacy_migrate.history_state(self._data_dir(),
                                                    running_moved=getattr(self, "migrated_runtime", None) is not None),
            # 0.3.49: liveness the Maintenance App and the owner can read without opening the page
            "heartbeat_at": int(time.time()), "started_at": int(self.started_at), "loop_errors": self.loop_errors,
            "page_ok": self.page.page_ok() if self.page is not None else None,
            "previous_run": self.forensics.previous.get("verdict") if self.forensics is not None else None,
            # 0.3.73 (MB-FABRIC-119 F5): the owner's adoption key this start used ("" when none), on every health post
            "adopted_folder": working_journal_adopted(),
            # 0.3.75 (MB-COORD-141): the public key, its four words and the signed note waiting for the MacBook
            "mac_install": mac_install.Store(self._data_dir()).shown(time.time(), self.o.notify_service),
        }

    def _close_poll(self) -> None:
        self.beat(force=True)       # 0.3.49: the page snapshot reflects the poll that just ended
        usage = self._check_history_size() if not self.writer_busy else None
        due = self.diag.end(time.time())
        h = self.health()
        h["history_size"] = ({k: usage[k] for k in ("audit_lines", "max_lines", "bytes", "max_bytes", "percent")}
                             if usage else None)      # 0.3.76 (MB-FABRIC-81)
        if self.writer_busy:
            # The other instance may own the shared status marker. A contended
            # poll must not overwrite it, offer Undo or send a second push.
            if self.board is not None:
                self.board.set_health(h["last_check"], self.diag.lines(), h["last_result"])
            return
        self.status(self.diag.state(), h)
        if self.board is not None:
            self.board.set_mac_words(str(h["mac_install"].get("words") or ""))
            self.board.set_health(h["last_check"], self.diag.lines(), h["last_result"])
            if not self.j.load_txn():
                self._offer_undo()
                self._offer_again()
            self._offer_back()
            if not any(r.code == "DAILY_APPROVAL_LIMIT" for r in self.diag.reasons):
                lifted = self.j.limit_lifted_until()
                self.board.withdraw_lift(f"Daily limit lifted until {diagnose.local_time(lifted)}."
                                         if lifted > time.time() else "")
        for reason in due:   # an error that persisted ~15 minutes: one push until it clears
            approval.inform(self.ha, self.o.notify_service, "House Brain Deployer: problem", reason.line())

    # -- 0.3.7 (R2): never two Deployers at once -------------------------------------------------
    OTHER_ACTIVE_SECONDS = 900

    def standby_reason(self) -> str:
        """Non-empty while ANOTHER Deployer (the local one before the store switch-over, or the reverse) wrote the
        status in the last 15 minutes and did not say STOPPED. This one then does nothing and publishes nothing."""
        if not ha_mod.INSTANCE or self.j.load_txn():
            return ""
        try:
            st = self.ha.get_state(ha_mod.STATUS_ENTITY)
        except Exception:  # noqa: BLE001 - unreadable: Core may be restarting; decide on the next poll
            return "the status entity cannot be read right now" if self.in_standby else ""
        if not st:
            return ""
        attrs = st.get("attributes") or {}
        other = attrs.get("instance")
        if other == ha_mod.INSTANCE or str(st.get("state") or "").upper() in ("STOPPED", "STANDBY"):
            return ""
        updated = _iso_epoch(str(st.get("last_updated") or ""))
        if updated is None or time.time() - updated > self.OTHER_ACTIVE_SECONDS:
            return ""
        who = other if isinstance(other, str) and ha_mod.RE_INSTANCE.fullmatch(other) else "an older version"
        return (f"Standby: another House Brain Deployer ({who}) is active. This one starts by itself within 15 "
                "minutes after that one stops (the Maintenance App's switch-over does that).")

    def poll_once(self) -> None:
        self.beat(force=True)       # 0.3.49: fresh page snapshot at the start of every poll
        self._apply_back()
        if self.contained:
            # D6(a): nothing more runs in this App run; no Journal, status or GitHub effect.
            if self.board is not None:
                self.board.set_health(diagnose.local_time(time.time()),
                                      [diagnose.contained(self.contained)], self.last_result or "held")
                self._offer_back(owner=self.board.history_owner())
            return
        reason = self.standby_reason()
        if reason:
            if not self.in_standby:
                LOG.info("%s", reason)
            self.in_standby = True
            if self.board is not None:
                self.board.set_health(diagnose.local_time(time.time()), [reason], self.last_result or "standby")
                self._offer_back(owner=self.board.history_owner())
            return
        if self.in_standby:
            LOG.info("standby ended: this Deployer is in charge now")
        self.in_standby = False
        self.writer_busy = False
        self.diag.begin()
        try:
            self._poll()
        except Stopping:
            raise                 # 0.3.5 (P3): not an error; main() logs it and exits
        except Exception as err:
            self.diag.add(diagnose.classify(err, branch=self.o.requests_branch, repo=self.o.github_repo,
                                            notify_service=self.o.notify_service))
            raise
        finally:
            self._close_poll()

    def _poll(self) -> None:
        self._apply_lift()
        if self.o.dry_run:
            self.diag.add(diagnose.dry_run())
        head = self.gh.branch_head(self.o.requests_branch)
        txn = self.j.load_txn()
        if txn:
            self.diag.add(diagnose.recovering(str(txn.get("request_id") or "")))
            self.recover(head)
            return
        # D5 writes use a separate durable post-owner-approval journal.  Never
        # process new requests until its exact current HA state is reconciled.
        if dashboard_d5_recovery.exists(self._data_dir()):
            self._recover_dashboard_d5()
            return
        # 0.3.58: an interrupted weather add-on install is finished (never moved forward) before anything new.
        if integration_install.exists(self._data_dir()):
            self._recover_integration()
            return
        # 0.3.77: an approved move of old backups that was cut off goes on with the same list before anything new.
        if package_archive.exists(self._data_dir()):
            self._recover_package_archive()
            return
        rid_frozen = self.frozen()
        if rid_frozen:
            reason = diagnose.frozen(rid_frozen)
            self.diag.add(reason)
            self._announce_hold(reason, None)
            return
        # 0.3.23: while a moved-history selection waits for the restart, nothing may change the live history it
        # left behind (review finding 1): a tapped Undo stays pending and runs after the restart.
        selected = getattr(self, "migrated_runtime", None) is None and legacy_migrate.selection_present(self.j.dir)
        if not selected and self._run_requested_undo():
            return  # at most one change per poll
        if not selected and self._run_requested_again(head):
            return  # 0.3.40: an owner-tapped Try again is this poll's one request
        ledger = self.j.ledger()
        ids = [r for r in self.gh.list_request_ids(head) if RE_REQUEST_ID.fullmatch(r)]
        # 0.3.12: unhandled ids first, then handled ones (still read for the id-reuse check), then the
        # cap. Before, the cap came first, so an old backlog hid every request after the 10th folder.
        handled = {r for r in ids if r in ledger or self.key(r) in ledger}
        ids = [r for r in ids if r not in handled] + [r for r in ids if r in handled]
        if self.board is not None:     # 0.3.40: the page shows what is coming up (read-only)
            self.board.set_queued([r for r in ids if r not in handled])
        if not selected and not self.o.dry_run and self._look_back(
                [r for r in ids if r not in handled], [r for r in ids if r in ledger], ledger, head):
            return  # 0.3.77: frozen again, or its own earlier results are still being read
        for request_id in ids[:MAX_REQUESTS_PER_POLL]:
            try:
                raw = self.gh.read_file(f"{REQUESTS_DIR}/{request_id}/manifest.json", head)
            except net.NetError as err:
                self.diag.add(diagnose.unreadable(request_id, err))
                continue
            digest = hashlib.sha256(raw).hexdigest()
            http_inspection = http_cleanup.is_inspect(raw)
            enroll = writer_enroll.is_enroll(raw)   # 0.3.19: keyed and limited like a lookup
            probe = writer_probe.is_probe(raw)      # 0.3.21: likewise
            legacy = legacy_migrate.kind(raw)       # 0.3.23 (#985 M4/M5): likewise
            companion = companion_setup.kind(raw)   # 0.3.30: "key" (lookup-like) or "setup" (owner-approved change)
            dash = dashboards.kind(raw)              # 0.3.43: "scan" (lookup-like) or "rename"/"undo" (changes); 0.3.54 "snapshot" (lookup-like)
            d5 = dashboard_d5.is_d5(raw)            # 0.3.50: closed dashboard create/patch; 0.3.52 replace/transplant
            integration = integration_install.is_request(raw)   # 0.3.58: the weather add-on install (a change)
            dell = dell_ai_setup.is_request(raw)    # 0.3.65: the Dell AI agent set-up (a change, owner-approved)
            dell_update = dell_ai_update.is_request(raw)   # 0.3.66: the Dell instructions swap (a change)
            mac = mac_install.is_request(raw)       # 0.3.75: an update of a service on the Sessions MacBook (a change)
            old_backups = package_archive.is_request(raw)   # 0.3.77: move the old backup copies away (a change)
            if selected and legacy != legacy_migrate.UNSELECT:
                # A selection waits for the next start; new results would not be in the moved history.
                self.diag.add(diagnose.Reason("LEGACY_SELECTED_WAITING", diagnose.HOLD,
                                              "The moved history is selected and takes effect at the next "
                                              "Deployer restart. Other requests wait until then.",
                                              "Restart the Deployer, or send an Unselect request first."))
                continue   # skipped, not recorded: an Unselect later in the list must still run
            lookup = is_lookup(raw) or http_inspection or enroll or probe or legacy is not None or companion is not None
            lookup = lookup or dash is not None or d5
            # lookups are read-only in both modes; the Companion set-up changes Home Assistant, so it is keyed per mode
            key = request_id if lookup and companion != "setup" else self.key(request_id)
            if dash in ("rename", "undo") or d5 or integration or dell or dell_update or mac or old_backups:
                key = self.key(request_id)   # dashboard writes preserve dry-run ID separation
            seen = ledger.get(key)
            if seen:
                # Idempotent: a processed id is never run again. A changed manifest under a
                # used id is refused (logged once); the AI must use a new request_id. (0.3.8: a
                # TIMED_OUT request can be asked again only through a re-ask under a NEW id.)
                if seen.get("digest") != digest and seen.get("reuse_digest") != digest:
                    self.j.mark_reuse(key, digest)
                    self.j.audit(request_id, "ID_REUSE_REFUSED", new_digest=digest)
                if seen.get("digest") != digest:
                    reason = diagnose.id_reused(request_id)
                    self.diag.add(reason)
                    self._announce_hold(reason, _issue_of(raw))
                continue
            self.diag.checked_requests += 1
            if self._already_reported(request_id, raw, digest, key):
                if self.j.frozen_by():
                    return     # 0.3.77: frozen again; nothing else runs
                continue   # 0.3.76: nothing is asked; the next request can run in this poll
            if integration:
                self._integration(request_id, raw, digest, key)
                return  # at most one request per poll
            if dell:
                self._dell(request_id, raw, digest, key)
                return  # at most one request per poll
            if dell_update:
                self._dell_update(request_id, raw, digest, key)
                return  # at most one request per poll
            if mac:
                if self._mac_install(request_id, raw, digest, key):
                    return  # at most one request per poll
                continue
            if old_backups:
                with self._writer_operation():
                    self._package_archive(request_id, raw, digest, key)
                return  # at most one request per poll
            if lookup:
                if enroll:
                    self._writer_enroll(request_id, raw, digest)
                elif probe:
                    self._writer_probe(request_id, raw, digest)
                elif legacy is not None:
                    self._legacy(request_id, raw, digest)
                elif companion is not None:
                    self._companion(request_id, raw, digest, key)
                elif dash is not None:
                    self._dashboard(request_id, raw, digest, key)
                elif d5:
                    self._dashboard_d5(request_id, raw, digest, key)
                elif http_inspection:
                    self._http_inspect(request_id, raw, digest)
                else:
                    self._lookup(request_id, raw, digest)
                return  # at most one request per poll
            if is_reask(raw):
                if self._reask(request_id, raw, digest, head):
                    return  # at most one request per poll
                continue
            try:
                manifest = parse(raw)
            except ManifestError as err:
                self.finish(request_id, digest, None, Result(REFUSED, [f"manifest: {err.code}"]))
                continue
            if manifest.request_id != request_id:
                self.finish(request_id, digest, manifest.tracking_issue,
                            Result(REFUSED, ["request_id does not match its directory"]))
                continue
            if not any(fnmatchcase(manifest.source_ref, g) for g in self.o.source_ref_allowlist):
                self.finish(request_id, digest, manifest.tracking_issue,
                            Result(REFUSED, ["source_ref not in allowlist"]))
                continue
            limited = self._limit_reason(request_id)
            if limited:
                self.j.audit(request_id, "RATE_LIMITED")
                self.diag.add(limited)
                self._announce_hold(limited, manifest.tracking_issue)
                self._offer_lift()
                return  # try again on a later poll; not recorded in the ledger
            with self._writer_operation():
                engine = self.ensure_engine()
                result = engine.run(manifest)
                self.finish(request_id, manifest.digest, manifest.tracking_issue, result, writer_result=True)
                if result.outcome == FAILED_MANUAL:
                    self.j.freeze(request_id)  # persists across restarts until the owner clears it
            return  # at most one request per poll


def _issue_of(raw: bytes) -> int | None:
    try:
        issue = json.loads(raw).get("tracking_issue")
    except (ValueError, AttributeError):
        return None
    return issue if isinstance(issue, int) and not isinstance(issue, bool) and 0 < issue < 10**7 else None


def _reask_of(raw: bytes) -> str:
    """The original a filed re-ask names; empty for every other request and for a broken one."""
    try:
        return parse_reask(raw).reask_of if is_reask(raw) else ""
    except ManifestError:
        return ""


HANDOFF_PORT = 8096                 # R2 (owner 2026-10-07): the GitHub hand-off address; config.yaml "ports"


def handoff_port() -> int:
    if os.environ.get("HBD_TEST_MODE") == "1":
        return int(os.environ.get("HBD_HANDOFF_PORT", "0"))
    return HANDOFF_PORT


def build_service(options_path: str, data_dir: str, *, startup_provider=None,
                  board: ApprovalBoard | None = None) -> Service:
    opts = load_options(options_path)
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        raise OptionsError("SUPERVISOR_TOKEN missing")
    sup = os.environ.get("HBD_SUPERVISOR_URL", "http://supervisor")
    ws = os.environ.get("HBD_CORE_WS_URL", "ws://supervisor/core/websocket")
    api = os.environ.get("HBD_GITHUB_API", "https://api.github.com")
    packages = os.environ.get("HBD_PACKAGES_ROOT", "/homeassistant/packages")
    ha = HomeAssistant(sup, token, ws)
    timing = Timing(approval_timeout=opts.approval_timeout_minutes * 60.0,
                    restart_approval_timeout=opts.restart_approval_timeout_minutes * 60.0)
    # A selected migration never silently falls back to an empty legacy Journal.
    def settings_for():
        return Settings(opts.notify_service, approval.resolve_owner(ha, opts.owner_username),
                        dry_run=opts.dry_run, require_auth=opts.require_phone_unlock, timing=timing)
    if opts.return_to_previous_history:
        # 0.3.23 (#985, owner pop-up "Build both"): emergency return; works even when a selected start is held.
        withdrawn = legacy_migrate.withdraw_at_startup(data_dir)
        if withdrawn:
            LOG.warning("return_to_previous_history: the moved-history selection was renamed to %s; this start "
                        "uses the previous history. Results and Undo records made on the moved history are not in it. "
                        "Turn the option off again.", withdrawn)
    owner_context = None
    if startup_provider is not None:
        runtime = startup_hold(data_dir, provider=startup_provider, ha=ha, settings_for=settings_for)
    else:
        # #985 (owner pop-up 2026-10-12): with a v2 selection marker and an enrolled writer lock, one
        # owner tap may recover the selected interrupted install. No marker: nothing new runs. Anything
        # missing: the provider is None and startup_hold keeps today's hold without asking anything.
        from .migration.deployer_owner_issuer import installed_owner_provider

        def ask(*, stage: str, title: str, message: str) -> approval.Decision:
            return approval.ask(ha, opts.notify_service, approval.resolve_owner(ha, opts.owner_username),
                                stage=stage, title=title, message=message, timeout=timing.approval_timeout,
                                require_auth=opts.require_phone_unlock)
        if board is not None:    # 0.3.49: the page is already up; say what the long wait could be
            board.set_startup("STARTING", "Checking the previous run. If your phone shows a recovery question, "
                                          "answer it there; the Deployer starts after that.")
        owner_context = installed_owner_provider(data_dir, ask,
                                                 manifest_for=startup_manifest_reader(opts, api, data_dir))
        owner_provider = owner_context.__enter__()
        try:
            runtime = startup_hold(data_dir, provider=owner_provider, ha=ha, settings_for=settings_for)
        except BaseException:
            owner_context.__exit__(None, None, None)
            raise
        if runtime is None:
            owner_context.__exit__(None, None, None)
        else:
            # 0.3.23: the moved history runs normally; the runtime keeps the bound folders for its life.
            owner_context.keep_for_runtime()
    if runtime is None:
        service = _construct_service(opts, ha, api, packages, data_dir, timing, board=board)
        service.data_dir = data_dir
        return service
    try:
        with runtime.boundary():
            if packages != runtime.plan['packages_root']:
                raise ValueError('FORWARD_PACKAGES_CHANGED')
            if approval.resolve_owner(ha, opts.owner_username) != runtime.scope.owner_id:
                raise ValueError('FORWARD_OWNER_CHANGED')
            service = _construct_service(opts, ha, api, packages, data_dir, timing, runtime=runtime, board=board)
            runtime.bind_service(service)
        service.migrated_runtime = runtime
        service.data_dir = data_dir
        return service
    except BaseException:
        runtime.close()
        raise
    finally:
        runtime.release_initial()
        if owner_context is not None:
            owner_context.__exit__(None, None, None)   # releases the startup lock; Maintenance may write again


def startup_manifest_reader(opts, api, data_dir):
    """0.3.42 (live 2026-11-01: an install interrupted on the moved history could not be recovered): the original
    request a startup recovery needs, read-only, from the requests branch head through this App's own GitHub
    connection (the key store lives in ``data_dir``, outside the moved history). A re-ask resolves to its original
    under the re-ask's id, as the running Service does. Read only when the owner-tap recovery asks for it; never
    retires a token. Any failure returns None, and recovery keeps holding (MANIFEST_CUSTODY): the manifest must
    still hash to the interrupted transaction's digest."""
    def read(request_id):
        try:
            if not isinstance(request_id, str) or not RE_REQUEST_ID.fullmatch(request_id):
                return None
            store = ghauth.KeyStore(data_dir)
            provider = ghauth.TokenProvider(store, opts.github_repo, GITHUB_PERMISSIONS, api,
                                            f"house-brain-deployer/{VERSION}")
            auth = ghauth.Auth(opts.github_auth, opts.github_token, provider, retire=False, api=api,
                               user_agent=f"house-brain-deployer/{VERSION}")
            gh = GitHub(opts.github_repo, opts.github_token, api, auth=auth)
            head = gh.branch_head(opts.requests_branch)
            raw = gh.read_file(f"{REQUESTS_DIR}/{request_id}/manifest.json", head)
            if is_reask(raw):
                rq = parse_reask(raw)
                original_raw = gh.read_file(f"{REQUESTS_DIR}/{rq.reask_of}/manifest.json", head)
                if dashboards.kind(original_raw) is not None:
                    return None                   # 0.3.46: a dashboard re-ask changes no files either
                return Service._reask_run(parse(original_raw), rq.request_id, rq.tracking_issue, rq.reask_of)
            if is_lookup(raw) or dashboards.kind(raw) is not None or dashboard_d5.is_d5(raw):
                return None                       # lookups and dashboard requests never change files; nothing to recover
            return parse(raw)
        except Exception as err:  # noqa: BLE001 - unavailable keeps the hold; the reason is logged, never the bytes
            LOG.warning("startup recovery: the original request %s could not be read (%s)", request_id,
                        type(err).__name__)
            return None
    return read


def _construct_service(opts, ha, api, packages, data_dir, timing, *, runtime=None, board=None):
    store = ghauth.KeyStore(data_dir)
    provider = ghauth.TokenProvider(store, opts.github_repo, GITHUB_PERMISSIONS, api, f"house-brain-deployer/{VERSION}")
    auth = ghauth.Auth(opts.github_auth, opts.github_token, provider, retire=opts.retire_old_token, api=api,
                       user_agent=f"house-brain-deployer/{VERSION}")
    gh = GitHub(opts.github_repo, opts.github_token, api, auth=auth)
    if os.environ.get("HBD_TEST_MODE") == "1":
        scale = float(os.environ.get("HBD_TEST_TIME_SCALE", "1"))
        timing = Timing(approval_timeout=timing.approval_timeout * scale,
                        restart_approval_timeout=timing.restart_approval_timeout * scale,
                        precondition_wait=900 * scale, restart_hold_max=5400 * scale,
                        running_timeout=900 * scale,
                        poll=max(0.05, 10 * scale), settle_scale=scale)
    open_url = panel_url(ha_mod.INSTANCE)
    if open_url is None:
        LOG.warning("Deployer panel identity unavailable; use native notification actions or Open Web UI")
    if runtime is not None and runtime._bindings is not None:
        from .migration.deployer_bound_forward_io import BoundForwardState, BoundForwardPackages
        journal = Journal(runtime.journal_root, file_io=BoundForwardState(runtime))
        package_client = BoundForwardPackages(runtime)
    else:
        journal = Journal(runtime.journal_root if runtime is not None else data_dir)
        package_client = Packages(packages)
    if runtime is not None:
        ha, gh, journal = runtime.wrap(ha), runtime.wrap(gh), runtime.wrap(journal)
    service = Service(opts, ha, gh, package_client, journal, timing,
                      board=board if board is not None else ApprovalBoard(), open_url=open_url,
                      writer_factory=runtime.writer_factory if runtime is not None else None,
                      expected_owner_id=runtime.scope.owner_id if runtime is not None else None)
    service.connector = ghpage.Connector(
        app_title="House Brain Deployer", bot_name="House Brain Deployer Bot",
        bot_description="House Brain Deployer App on the owner's Home Assistant: reads deploy/requests and "
                        "comments results. Created by the App's Connect button.",
        repo=opts.github_repo, permissions=GITHUB_PERMISSIONS, api=api,
        user_agent=f"house-brain-deployer/{VERSION}", store=store, auth=auth,
        handoff_port=handoff_port(),
        owner_id=OwnerId(lambda: approval.resolve_owner(ha, opts.owner_username)))
    return service


def start_page(board: ApprovalBoard, connector=None) -> IngressServer | None:
    """Serve the approval page to the Supervisor ingress proxy only. 0.3.49: started FIRST, before the service exists,
    so a long startup wait or a failed start still has a page that says why (2026-11-17: the page was the last thing
    started and a stuck start left an empty ingress)."""
    port, peer = 8099, INGRESS_PEER
    if os.environ.get("HBD_TEST_MODE") == "1":
        port = int(os.environ.get("HBD_INGRESS_PORT", "8099"))
        peer = os.environ.get("HBD_INGRESS_PEER", INGRESS_PEER)
    server = IngressServer(board, port=port, allowed_peer=peer, connector=connector)
    server.start()
    return server


def start_ingress(service: Service) -> IngressServer | None:
    """Kept for callers that already hold a service (tests)."""
    if service.board is None:
        return None
    return start_page(service.board, getattr(service, "connector", None))


def poll_safely(service: Service, last_error: list[str]) -> bool:
    """One poll; the loop survives transient faults. False = stop requested while waiting (0.3.5, P3)."""
    try:
        if service.gh.auth.maybe_retire() == "RETIRED":       # R2: no token in the log, ever
            LOG.info("the old hand-made GitHub token was retired on GitHub (the GitHub App signs in now)")
        service.poll_once()
    except Stopping as err:
        LOG.warning("stop requested while waiting (%s); the transaction is left for recovery on next start", err)
        return False
    except Exception as err:  # noqa: BLE001 - loop must survive transient faults
        try:
            txn = service.j.load_txn()
            if txn:   # 0.3.5 (P2): the next poll's recovery names this as an internal error
                service.j.audit(str(txn.get("request_id") or "-"), "TXN_EXCEPTION", type=type(err).__name__,
                                phase=txn.get("phase"), run=service.run_id)
        except Exception as note_err:  # noqa: BLE001 - 0.3.49 (A2): the last-resort handler itself must never raise
            LOG.warning("poll failure could not be recorded (%s)", type(note_err).__name__)
        # The plain-English reason is logged by the tracker (on change) and published in the status.
        message = net.redact(f"{type(err).__name__}: {err}")[:300]
        if message != last_error[0]:
            LOG.warning("poll failed: %s", message)
        last_error[0] = message
    else:
        last_error[0] = ""
    return True


STARTUP_HELD_NOTE = ("The Deployer found a migration start file it cannot use and stayed stopped. Nothing was "
                     "installed or changed. To go back to the previous history, turn on return_to_previous_history "
                     "in the App's Configuration and restart it. Ask the Deployer chat; see 'Startup held' in the "
                     "App documentation.")


WORKING_REFUSED_NOTE = ("The Deployer's saved working folders did not pass its start check, so it stayed stopped. "
                        "Nothing was installed or changed. Send this line from the App log to the Deployer chat.")


def report_startup_held(code: str, options_path: str, note: str = STARTUP_HELD_NOTE) -> None:
    """D6(c): bounded report of a held startup. Never constructs a Journal, Service, credentials or migration.

    The status entity also carries an open install's restart marker; it is never overwritten (that would hide a
    Core restart from recovery). The same HELD reason is reported once, not on every restart."""
    token = os.environ.get("SUPERVISOR_TOKEN", "")
    if not token:
        return
    ha = HomeAssistant(os.environ.get("HBD_SUPERVISOR_URL", "http://supervisor"), token,
                       os.environ.get("HBD_CORE_WS_URL", "ws://supervisor/core/websocket"))
    try:
        current = ha.get_state(ha_mod.STATUS_ENTITY) or {}
        readable = True
    except Exception:  # noqa: BLE001 - unknown status: report by push only, never overwrite it
        current, readable = {}, False
    attrs = current.get("attributes") or {}
    if current.get("state") == "HELD" and attrs.get("reason") == code:
        return
    if readable and not attrs.get("txn_marker"):
        ha.publish_status("HELD", {"reason": code, "version": VERSION, "recovery": note})
    try:
        notify = load_options(options_path).notify_service
    except Exception:  # noqa: BLE001 - no valid notify target: the status and the log carry it
        return
    approval.inform(ha, notify, "House Brain Deployer: startup held", f"{code}. {note}")


def working_journal_adoption() -> str:
    """0.3.71: the adoption key the start check will use (read-only view, for the page and tests)."""
    from .migration import deployer_working_journal
    return deployer_working_journal._ADOPT[0]


def working_journal_adopted() -> str:
    """0.3.73 (MB-FABRIC-119 F5): the key the start check actually used to adopt a recreated folder, or ""."""
    from .migration import deployer_working_journal
    return deployer_working_journal.adopted()


def apply_adoption_option(options_path: str) -> str:
    """0.3.71: hand the owner's adopt_recreated_folder key to the start check before it runs.

    Read straight from the options file so a key is honoured even when another option is being fixed. Only an exact
    key of the shape the held message shows is used; anything else is ignored and logged (never a refusal)."""
    try:
        with open(options_path, encoding="utf-8") as fh:
            value = json.load(fh).get("adopt_recreated_folder", "")
    except Exception:  # noqa: BLE001 - no readable options: nothing adopted, the normal start check decides
        value = ""
    if value in ("", None):
        set_adoption("")
        return ""
    if not set_adoption(value):
        LOG.warning("adopt_recreated_folder ignored: it is not a key the Deployer shows (for example packages:1>2)")
        return ""
    LOG.warning("adopt_recreated_folder is set: a start that finds exactly this recreated folder goes on after "
                "every content check. Leave it set: the saved record keeps the old folder number, and the key matches only "
                "this exact change, so any further change is still refused")
    return value


STARTUP_ATTEMPTS = 3                  # 0.3.49: an unexpected start failure is tried this many times, then exit 2
STARTUP_RETRY_SECONDS = 60.0
LOOP_FAILURES_BEFORE_EXIT = 20        # 0.3.49: consecutive loop-level errors (not poll failures) before exit 3
LOOP_BACKOFF_SECONDS = (5.0, 15.0, 30.0, 60.0)
STOP = threading.Event()              # set by SIGTERM/SIGINT once the handlers are installed; tests pass their own


def _wait(stop: threading.Event, note: forensics.Forensics, board: ApprovalBoard, seconds: float) -> bool:
    """Sleep ``seconds`` in one-second slices, ticking the hang dump and the page. True when stop was requested."""
    deadline = time.monotonic() + seconds
    while not stop.is_set() and time.monotonic() < deadline:
        note.tick()
        board.beat()
        stop.wait(min(1.0, max(0.0, deadline - time.monotonic())))
    return stop.is_set()


def main(stop: threading.Event | None = None) -> int:
    stop = STOP if stop is None else stop
    handler = logging.StreamHandler(sys.stdout)
    handler.addFilter(net.RedactingFilter())
    logging.basicConfig(level=logging.INFO, handlers=[handler],
                        format="%(asctime)s %(levelname)s %(message)s")
    options_path = os.environ.get("HBD_OPTIONS", "/data/options.json")
    data_dir = os.environ.get("HBD_DATA", "/data")
    note = forensics.Forensics(data_dir)
    previous = note.begin(VERSION)
    note.install_traces()
    if previous.get("verdict") not in ("clean_stop", "first_start"):
        LOG.warning("the previous run ended: %s", previous.get("verdict"))

    def finish(rc: int, verdict: str) -> int:
        note.end(verdict)
        note.close()
        return rc

    def hold(board: ApprovalBoard, code: str, why: str = STARTUP_HELD_NOTE) -> int:
        """A deliberate hold (STARTUP_*/FORWARD_*, and from 0.3.70 any working-journal refusal): stay up so the page
        can say why; HELD was reported once."""
        board.set_startup("HELD", f"{code}. {why}")
        _install_stop_handlers(stop, None)
        if os.environ.get("HBD_ONCE") != "1":      # HBD_ONCE=1 (test and one-shot runs): report and exit, as before
            _wait(stop, note, board, float("inf"))
        return finish(2, f"held:{code}")

    board = ApprovalBoard()
    board.set_startup("STARTING", "The Deployer is starting.")
    page: IngressServer | None = None
    try:
        try:
            page = start_page(board)
        except Exception as err:  # noqa: BLE001 - the push buttons still work without the page; it must never stop the App
            LOG.warning("approval page unavailable: %s", err if isinstance(err, OSError) else type(err).__name__)
        # 0.3.71: the read-only folder report runs before the start check (it used to run only after a start), so a
        # held start still shows each folder's device and inode numbers in the log.
        selfreport.log_report(LOG)  # 0.3.16 read-only native facts; from 0.3.71 before the start check
        apply_adoption_option(options_path)
        service = None
        attempt = 0
        while service is None:
            attempt += 1
            failure: BaseException
            try:
                service = build_service(options_path, data_dir, board=board)
                break
            except WorkingError as err:
                if str(err).startswith(("STARTUP_", "FORWARD_")):   # 0.3.23: a moved-history start that fails holds too
                    LOG.error("startup held: %s (no service, no migration; see 'Startup held' in DOCS)", err)
                    report_startup_held(str(err), options_path)
                    return hold(board, str(err))
                LOG.error("configuration refused: %s", err)
                # 0.3.70 (live 2026-12-21: DIRECTORY_REPLACED after a power cut showed only "Error" with no page and
                # no phone notice): say why on the page and once by push, the same bounded way as a startup hold.
                report_startup_held(str(err)[:120], options_path, WORKING_REFUSED_NOTE)
                return hold(board, str(err)[:120], WORKING_REFUSED_NOTE)
            except (OptionsError, ValueError) as err:
                if str(err).startswith("FORWARD_"):
                    LOG.error("startup held: %s", err)
                    report_startup_held(str(err), options_path)
                    return hold(board, str(err))
                LOG.error("configuration refused: %s", err)
                return finish(2, f"refused:{type(err).__name__}")
            except Exception as err:  # noqa: BLE001 - 0.3.49: OSError and anything unexpected: a bounded retry, never silence
                failure = err
            LOG.error("start failed (attempt %s of %s): %s: %s", attempt, STARTUP_ATTEMPTS, type(failure).__name__,
                      net.redact(str(failure))[:200], exc_info=failure)
            if attempt >= STARTUP_ATTEMPTS:
                return finish(2, crashed_start_verdict(failure))
            board.set_startup("STARTING", f"The start failed ({type(failure).__name__}); trying again in "
                                          f"{int(STARTUP_RETRY_SECONDS)} seconds (attempt {attempt + 1} of "
                                          f"{STARTUP_ATTEMPTS}).")
            if _wait(stop, note, board, STARTUP_RETRY_SECONDS):
                return finish(0, "clean_stop")
        service.forensics = note
        service.page = page
        board.connector = service.connector
        board.set_stale_after(max(forensics.HANG_SECONDS, 3 * service.o.poll_seconds))
        board.set_startup("", "")
        LOG.info("House Brain Deployer %s started (dry_run=%s)", VERSION, service.o.dry_run)
        # 0.3.16 read-only native facts: from 0.3.71 logged once, before the start check (above).
        o = service.o
        LOG.info("settings: repo=%s branch=%s sources=%s notify=%s owner=%s check every %ss; daily limit: "
                 "%s of %s installs asked in the last 24 h", o.github_repo, o.requests_branch,
                 ",".join(o.source_ref_allowlist), o.notify_service, o.owner_username, o.poll_seconds,
                 len(service.j.approval_times_since(86400, INSTALL_STAGES)), o.max_approval_requests_per_day)
        # 0.3.73 (MB-FABRIC-119 F5): a start that went on under the owner's adopt_recreated_folder key says so on the
        # status entity and in the audit line, every start, so a key left set (as the owner chose) is never silent.
        adopted_key = working_journal_adopted()
        started = {"version": VERSION, "dry_run": service.o.dry_run}
        if adopted_key:
            started["adopted_folder"] = adopted_key
        service.status("STARTED", started)
        service.j.audit("-", "APP_STARTED", version=VERSION, boot_id=service.boot_id, run=service.run_id,
                        previous_run=str(previous.get("verdict", ""))[:80], adopted_folder=adopted_key)
        service.beat(force=True)
        report_previous_run(service, note)
        _install_stop_handlers(stop, service)
        once = os.environ.get("HBD_ONCE") == "1"
        last_error = [""]
        consecutive = 0
        rc, verdict = 0, "clean_stop"
        while not service.stop:
            try:
                alive = poll_safely(service, last_error)
            except Exception as err:  # noqa: BLE001 - poll_safely's own guard failed: back off, never spin, never hide
                consecutive += 1
                service.loop_errors += 1
                LOG.error("loop error %s of %s: %s: %s", consecutive, LOOP_FAILURES_BEFORE_EXIT,
                          type(err).__name__, net.redact(str(err))[:200])
                if consecutive >= LOOP_FAILURES_BEFORE_EXIT:
                    rc, verdict = 3, f"loop_failed:{type(err).__name__}"
                    break
                if _wait(stop, note, board, LOOP_BACKOFF_SECONDS[min(consecutive - 1, len(LOOP_BACKOFF_SECONDS) - 1)]):
                    break
                continue
            consecutive = 0
            if not alive or once:
                break
            deadline = time.monotonic() + service.o.poll_seconds
            while not service.stop and time.monotonic() < deadline:
                time.sleep(1)
                service.beat()
        if not service.in_standby:
            # 0.3.7: say STOPPED (never while a transaction is pending: status() keeps the marker), so a store
            # Deployer waiting in standby takes over at once instead of after 15 minutes.
            service.status("STOPPED", {"version": VERSION, "dry_run": service.o.dry_run})
        pending = service.engine is not None and bool(service.j.load_txn())
        runtime = getattr(service, 'migrated_runtime', None)
        if runtime is not None:
            runtime.close()
        if rc == 3:
            LOG.error("stopping after %s consecutive loop errors; the Supervisor or the owner restarts the App",
                      consecutive)
        elif not pending:
            LOG.info("stopped")
        else:
            LOG.warning("stopped with a transaction pending; it will be recovered on next start")
        return finish(rc, verdict)
    except Exception as err:
        LOG.exception("the Deployer stopped on an unexpected error")
        note.end(forensics.crashed_verdict(err))
        note.close()
        raise


def crashed_start_verdict(err: BaseException) -> str:
    return "refused_start:" + forensics.crashed_verdict(err).split(":", 1)[1].split(":", 1)[0]


def _install_stop_handlers(stop: threading.Event, service: Service | None) -> None:
    def _term(signum, frame):  # noqa: ARG001
        if service is not None and not service.stop:
            # 0.3.5 (P1): record the stop and the phase it hit, so a later recovery can say why
            try:
                txn = service.j.load_txn() or {}
                service.j.audit(str(txn.get("request_id") or "-"), "STOP_REQUESTED",
                                phase=txn.get("phase"), run=service.run_id)
            except Exception:  # noqa: BLE001, S110 - a stop must never fail on its own record
                pass
        if service is not None:
            service.stop = True
        stop.set()

    try:
        signal.signal(signal.SIGTERM, _term)
        signal.signal(signal.SIGINT, _term)
    except ValueError:      # not the main thread (a test): the caller's event is the stop
        pass


def report_previous_run(service: Service, note: forensics.Forensics) -> None:
    """0.3.49: when the last run ended badly, say so once in the audit and (at most every 6 hours) one push."""
    verdict = str(note.previous.get("verdict", ""))
    try:
        if note.previous_was_clean():
            return
        service.j.audit("-", "PREVIOUS_RUN_UNCLEAN", verdict=verdict[:120], run=service.run_id)
        if note.should_push_unclean():
            approval.inform(service.ha, service.o.notify_service, "House Brain Deployer: restarted after a bad stop",
                            f"The last run ended with: {verdict}. Nothing was changed by this notice. The "
                            "Deployer's data folder keeps crash_trace.txt and hang_trace.txt if a trace was made.")
    except Exception as err:  # noqa: BLE001 - a notice must never stop the start
        LOG.warning("previous-run notice failed (%s)", type(err).__name__)


if __name__ == "__main__":
    sys.exit(main())

