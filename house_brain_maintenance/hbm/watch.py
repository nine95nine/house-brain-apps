"""Problem watch: collect findings, tell the owner once, offer safe fixes, send the morning summary.

State (``/data/issues.json``) remembers every open finding, so each problem is reported once and
its clearing is noted once. A finding must be seen on two checks in a row before anything is
said (Apps restarting, integrations reconnecting and update jobs settle on their own).

* critical, no fix  -> push now + tracking-issue report;
* has a safe fix    -> Approve/Reject push (one per check, ``max_fix_asks_per_day``); Reject
                       means never ask again while the problem stays open; no answer means ask
                       again after ``WatchPolicy.reask_hours`` (0.7.2: the owner option
                       ``update_reask_hours``, default 6; it was a fixed 24 h);
* warning           -> queued for the summary at ``digest_hour`` (local time), with clears.

In practice mode (``dry_run``) nothing is offered or run; fixable problems are reported as such.

0.5.0: a backup copy off the Pi, low batteries / devices offline for days (read at most every
``DEVICE_SWEEP_SECONDS``, reused in between) and a disk-fill forecast from one free-space sample per
``DISK_SAMPLE_SECONDS``.
"""
from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Callable

from . import appmemory as AM
from . import backupcheck as B, housekeeping as K, pihealth as P, approval, issues as I, net, drivesettings as DS
from . import digest as DG
from . import autofix as AF
from . import devicekeys as DK
from . import logkeys as LK                             # 0.9.74: stable log error keys
from . import readback as RB                            # 0.9.78: counts a read-only session can see
from . import retired as RT
from . import reauth as RA
from . import problems as PR
from . import rules as RU
from . import systemsai as SA
from . import settingsline as SL                         # 0.9.63: the summary timing line
from . import sentinel as SN                            # 0.9.71: a missed nightly report is pushed once
from . import recorderdb as RDB                         # 0.9.75 MB-FABRIC-131: a damaged history database
from .ha import AI_ACTIVITY_ENTITY, AI_CONNECTORS_ENTITY, AI_TILE_ENTITY, DEPLOYER_STATUS_ENTITY, INSPECTOR_SLUG, LOCAL_OBSERVER, ForbiddenCall, HAError, HomeAssistant, RE_SLUG
from .journal import Journal

LOG = logging.getLogger("hbm")
DOC = "issues"
LOG_REPORT_SECONDS = 7 * 86400   # the system log empties on every Core restart; report a log error once a week
CONFIRM_POLLS = 2
REDIAGNOSE_SECONDS = 6 * 3600
MAX_PUSH_PER_CHECK = 3
MAX_SUMMARY_ITEMS = 12
LIVENESS_DOC = "liveness"           # written by the Recovery Report's ping (0.5.1)
DEVICE_SWEEP_SECONDS = 6 * 3600
DISK_SAMPLE_SECONDS = 12 * 3600
DISK_SAMPLES_KEPT = 40
CREDENTIAL_SOURCES = ("credential", "credential_deployer", "credential_relay",   # 0.6.3 Credential Autopilot
                      "credential_keys",                                         # 0.8.0 automatic Broker keys
                      "credential_connector",                                    # 0.9.11 AI connector sign-ins
                      "ai_activity")                                             # 0.9.17 weekly AI activity flags
PUSH_ONCE_SOURCES = CREDENTIAL_SOURCES + (PR.STALL_SOURCE,)                      # 0.9.12 reviewer watchdog
PUSH_ONCE_SOURCES += (SN.DUE_SOURCE,)          # 0.9.71 MB-COORD-23: nightly report missing at 7 AM (once per episode)
# 0.9.75 MB-FABRIC-131 (live 2026-12-21: a damaged history database waited five hours as a "watch" log warning):
# alerted at the first check that sees it (no second poll), first in line for the push, pushed one time only (no
# 4-hourly repeat, no "a week open" push).
FIRST_SIGHT_SOURCES = (RDB.SOURCE,)
ONE_PUSH_SOURCES = (RDB.SOURCE,)
RELAY_DOC = "relay_credential"
RELAY_READ_EVERY = 20 * 3600       # the relay self-tests weekly; one read a day is plenty
FIXED = "FIXED"
NOT_FIXED = "NOT_FIXED"
# 0.9.41 (fail-safe chat hand-off 2026-10-31): a fix the owner approved that left no result within this long gets a
# terminal "no result" line on the tracking issue and the problem's message (the App restarted while it ran).
FIX_RESULT_SECONDS = 30 * 60
# 0.9.67 (P-HBM-CRIT, owner pop-up 2026-11-29 "Page after 3 misses"): a critical fix ask that rang this many times in
# a row with no answer (same problem, same severity and title) stops ringing and waits on the page (page first).
MISSED_RINGS_TO_PAGE = 3
# 0.9.67: an approved power cycle whose problem stays open is not offered again for this long (it stays visible).
POWER_CYCLE_HOLD_SECONDS = 24 * 3600
REVIEWER_SILENT_SECONDS = 24 * 3600      # 0.9.41: the morning summary says so every day of a long reviewer outage
# 0.9.23: a report comment this App posted (its address is the message link)
PAGE_FIX_KINDS = ("restart_app", "start_app", "reload_entry", "apply_suggestion", "relabel_stats", "auto_backup",
                  "drive_backup_settings")   # 0.9.23; 0.9.34 the Google Drive Backup App's two settings


def fix_rid(key: str) -> str:
    """0.9.23: the fix request id the phone ask (``_offer_fix``) and the page share."""
    return f"fix-{key}"[:80]


RE_COMMENT_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+#issuecomment-\d+")


@dataclass
class WatchPolicy:
    digest_hour: int = 8
    max_fix_asks_per_day: int = 4
    reask_hours: float = 6.0       # 0.7.2: a fix ask with no answer is asked again after this (update_reask_hours)
    verify_seconds: float = 60.0
    poll: float = 5.0
    # Power cycle of the configured switch (0.4.0, owner-approved design 2026-10-02).
    power_off_seconds: float = 10.0
    power_verify_seconds: float = 600.0
    power_cycles_per_day: int = 3
    power_cycle_gap_seconds: float = 30 * 60
    backup_report: bool = True     # 0.8.5: the monthly backup report on GitHub (+ one phone line)
    pi_health: bool = True         # 0.8.6: power/heat, disk errors, App outliers, weekly health score
    housekeeping: bool = True      # 0.8.7: failing automations, missing entities, error flood, database size
    auto_fix: str = "off"          # 0.9.45: "safe" runs the closed SAFE list without a tap (owner 2026-11-01)
    backup_verify_seconds: float = 1800.0   # 0.9.45 S2: an automatic backup takes minutes (live: 17 min)
    unretire: tuple = ()           # 0.9.45: names of retired devices to watch again


def summary_lists(summary: list[dict], cleared: list, open_keys: set[str]) -> tuple[list[dict], list[str]]:
    """0.8.3 (live summaries 2026-10-09..11): a problem that flaps (reported, gone for one check, back) was listed
    twice and also under "Cleared" while still open. Now: one item per key (the latest text); an item that is no
    longer open is marked "(cleared since)" instead of being listed again under Cleared; a "cleared" entry whose
    problem is open again is dropped. Old unkeyed (text) entries from before 0.8.3 are kept, once each."""
    latest: dict[str, dict] = {}
    for it in summary:
        latest[str(it.get("key") or it.get("title"))] = it        # keeps the first position, the latest text
    items, done = [], set()
    for key, it in latest.items():
        if key not in open_keys and it.get("key"):
            it = {**it, "title": f"{it['title']} (cleared since)"[:140]}
            done.add(key)
        items.append(it)
    out: list[str] = []
    for c in cleared:
        key, title = (c.get("key"), c.get("title")) if isinstance(c, dict) else (None, c)
        if not isinstance(title, str) or (key is not None and (key in open_keys or key in done)) or title in out:
            continue
        out.append(title)
    return items, out


class Watcher:
    def __init__(self, ha: HomeAssistant, journal: Journal, settings, policy: WatchPolicy,
                 report: Callable[[str], None], clock: Callable[[], float] = time.time) -> None:
        self.ha = ha
        self.j = journal
        self.s = settings
        self.p = policy
        self.report = report
        self.clock = clock
        # 0.6.3 Credential Autopilot: this App's own GitHub sign-in summary (set by the Service)
        self.credentials: Callable[[], dict] | None = None
        self.step_errors: dict[str, str] = {}                 # 0.9.22: poll steps that failed this poll
        self.after_report = None                              # 0.9.26: this App's own after-update reports
        # 0.6.3: the relay's public dispatch-key view (option relay_credential_url; "" = off)
        self.relay_url = ""
        self.key_findings: Callable[[], list] | None = None   # 0.8.0: automatic Broker keys (failures only)
        self.os_findings: Callable[[], list] | None = None    # 0.8.3: an OS update waiting for a restart
        # 0.9.52 (W26-C9): updates waiting that the HACS/firmware engine cannot handle (unknown platform, blind list)
        self.update_findings: Callable[[], list] | None = None
        self.history_findings: Callable[[], list] | None = None   # 0.9.73 MB-EXT-18 F1: unexplained history drops
        self.sysfs = P.SysReader()                            # 0.8.6: Pi health reads (tests point it elsewhere)
        self.pi_now: dict = {}                                # 0.8.6: this check's temperature/throttle/write rate
        self.log_now: list | None = None                      # 0.8.7: this check's system-log rows
        # 0.7.3: problem keys an open after-update check is handling (it asks Reload/Undo; no second prompt here)
        self.claimed: Callable[[], frozenset] = frozenset
        self.relay_fetch: Callable[[str], object] = lambda url: net.request("GET", url, timeout=15)[1]
        self.problem_ai: PR.ProblemReviews | None = None     # 0.9.6: AI problem reviews (set by the Service)
        self.free_lane = None                                 # 0.9.29: the free reviewer lane (set by the Service)
        self.evidence = None                                  # 0.9.56: evidence.Evidence (automatic installs overnight)
        self.update_mode = "ask"                              # 0.9.56: for the one-time tiers reminder
        self.settings_line: Callable[[], str] | None = None   # 0.9.61: mode, zone, owed posts (summary text only)
        # 0.9.12 reviewer watchdog: (name, first offered) of waiting updates without an AI review, None when not known
        self.review_waits: Callable[[], list | None] | None = None
        self.queued: list[str] = []                           # 0.9.12: problem keys in the queue line being posted
        self.messenger = None                                 # 0.9.18: kept messages + pushes (set by the Service)
        self.decisions: Callable[[], list] | None = None      # 0.9.64: the page's "Needs your decision" rows
        self.ask_stats: Callable[[], dict] | None = None      # 0.9.64: S2 measures (asks, waits)
        self.sentinel = None                                  # 0.9.64 N5: sentinel.SentinelWatch (set by the Service)
        self.queue_posts = True                               # 0.9.19: "problems waiting for AI review" posts
        self.issue_url = ""                                   # 0.9.23: the tracking issue (set by the Service)
        self.last_post_url = ""                               # 0.9.23: the newest report this App posted there
        # 0.9.30: Systems AI's internal /digest and /proposals reads (set by the Service; None = off)
        self.systems_ai: Callable[[str], dict] | None = None
        self.family_now: tuple | None = None                  # 0.9.30: (projected digest or None,); None = not installed

    # -- state -------------------------------------------------------------------------
    def _state(self) -> dict:
        st = self.j.load_doc(DOC, {})
        st.setdefault("power_cycles", [])
        for key in ("open", "declined", "asked", "log_reported"):
            st.setdefault(key, {})
        st.setdefault("summary", [])
        st.setdefault("cleared", [])
        st.setdefault("asks", [])
        st.setdefault("last_summary_day", "")
        st.setdefault("disk_samples", [])
        st.setdefault("device_sweep", {"at": 0, "rows": []})
        st.setdefault("offline_since", {})            # 0.9.38: device -> earliest offline time, across restarts
        st.setdefault("fix_running", {})              # 0.9.41: fix request id -> {at, key, label, title}
        st.setdefault("core_quiet_until", 0.0)        # 0.9.45: no auto-fix within 10 min after Core was unreadable
        st.setdefault("stopped_since", {})
        st.setdefault(PR.FP_DOC_KEY, {})               # 0.9.19: problem fingerprints (what each one says)
        st.setdefault("missed_rings", {})              # 0.9.67: key -> {n, sig}: rung fix asks with no answer in a row
        st.setdefault("cycle_hold", {})                # 0.9.67: key -> when an approved power cycle of it ran
        return st

    def _since(self, st: dict) -> dict:
        """0.9.19: problem key -> when its facts last changed; a review posted before that no longer counts."""
        since = {k: float(v[1]) for k, v in st.get(PR.FP_DOC_KEY, {}).items() if isinstance(v, list) and len(v) == 2}
        if self.problem_ai is not None:
            self.problem_ai.since = since
        return since

    # -- collection --------------------------------------------------------------------
    def kept_rollbacks(self) -> set[str]:
        """0.9.10: the local Observer / Inspector that a finished store switch stopped on purpose and keeps as the
        rollback. Supervisor shows them as ``error`` after the stop, which is not a problem to report. Only while the
        store one is in use (the switch retargets ``ha.observer`` / ``ha.inspector``)."""
        kept = set()
        if self.ha.observer != LOCAL_OBSERVER:
            kept.add(LOCAL_OBSERVER)
        if self.ha.inspector != INSPECTOR_SLUG:
            kept.add(INSPECTOR_SLUG)
        return kept

    def collect(self, first_seen: dict[str, float], now: float) -> tuple[list[I.Finding], list[str]]:
        """All current findings, plus the names of sources that could not be read this time."""
        findings: list[I.Finding] = []
        failed: list[str] = []
        self.apps_now = None              # set below only when the App list was read this time
        self.apps_manual_only = set()     # 0.9.70: stopped Apps whose own config is boot manual_only (off by design)
        self.locations_now = None         # 0.8.5: backup locations as read this time (monthly report)
        self.recorder_hits = []           # 0.9.75: the recorder's damaged-database rows read this time
        names: dict[str, str] = {}
        own = self.ha.self_slug()
        try:
            apps = self.ha.installed_apps()
            names = {a.slug: a.name for a in apps}
            self.apps_now = [(a.slug, a.state) for a in apps if a.slug not in (own, self.ha.scout)]
            self.app_versions = {a.slug: a.version for a in apps}      # 0.9.69: Systems AI's version on the family sensor
            self.app_names = names
            rows = []
            kept = self.kept_rollbacks()
            for a in apps:
                if a.slug in (own, self.ha.scout) or a.slug in kept or not RE_SLUG.fullmatch(a.slug):
                    continue
                if a.state in ("error", "stopped"):
                    # Always read the real boot setting: a manual-start App (for example a commissioning
                    # bridge kept deliberately non-running) is never restarted or started by a fix.
                    boot = self.ha.app_boot(a.slug)
                    if a.state == "stopped" and boot == "manual_only":
                        self.apps_manual_only.add(a.slug)      # 0.9.70: never "stopped for 30 days"
                    rows.append((a.slug, a.name, a.state, boot))
            for f in I.from_apps(rows, key_of=self._keys.key_of):
                hold = AF.hold_of(str((f.facts or {}).get("slug") or ""), self.ha.entity_state)   # 0.9.47
                findings.append(I.held_app(f, names.get(str((f.facts or {}).get("slug") or ""), "the App"), hold)
                                if hold else f)
            findings += I.from_skipped_apps(getattr(self.ha, "apps_skipped", {}))   # 0.9.15
        except (HAError, net.NetError, ForbiddenCall):
            failed.append("apps")
        self.disk_now = None

        def backups() -> list[I.Finding]:
            rows = self.ha.backup_list()
            out = (I.from_backups(rows, now) + I.from_backup_size(rows, now)
                   + I.from_backup_protection(getattr(self.ha, "backup_protection", [])))
            inventory = getattr(self.ha, "backup_inventory", None)
            if self.apps_now is not None and inventory is not None:     # 0.8.5: Backups you can trust
                running = sorted({s for s, st in self.apps_now if st == "started"} | {own})
                installed = [s for s, _ in self.apps_now]
                out += B.completeness(inventory, running, names)
                out += B.radio_freshness(inventory, installed, names, now)
                out = DS.attach_fix(out, installed)                  # 0.9.34
            return out

        def disk() -> list[I.Finding]:
            self.disk_now = self.ha.disk()
            return I.from_disk(self.disk_now)
        for name, fn in (("supervisor", lambda: I.from_resolution(self.ha.resolution(), names)),
                         ("disk", disk),
                         ("backups", backups)):
            try:
                findings += fn()
            except (HAError, net.NetError, ForbiddenCall):
                failed.append(name)
        try:
            core = self.ha.core_problems()
            findings += I.from_repairs(core["repairs"], key_of=self._keys.key_of)   # 0.9.47: long ids hashed
            heard = None
            if I.needs_network_check(core["entries"]):
                try:
                    heard = self.ha.ssdp_heard()
                except Exception:  # noqa: BLE001 - unreadable: the finding says it was not checked
                    heard = None
            findings += I.from_entries(core["entries"], first_seen, now, self.ha.power_cycle_entity, heard,
                                       frozenset(core.get("reauth") or ()))
            # 0.9.74 MB-FABRIC-28: stable keys (logger, file, message template) before the rows become problems;
            # the old line keys of the rows read now are moved to them in check()
            lk = getattr(self, "_log_keys", None)
            if lk is None:
                lk = self._log_keys = LK.LogKeys(self.j.load_doc(LK.DOC, {}))
            self.log_aliases = lk.resolve(core["log"], self._core_version(), now)
            # 0.9.75 MB-FABRIC-131: the recorder's damaged-database messages are one urgent problem (check()), not
            # "Error from Recorder" warnings
            other, self.recorder_hits = RDB.split(core["log"])
            findings += I.from_log(other)
            self.log_now = core["log"]                                     # 0.8.7: the error-rate trend
        except Exception:  # noqa: BLE001 - Core may be restarting; try again next check
            failed.append("core")
        try:
            try:
                drive = self.ha.drive_backup_state()
            except Exception:  # noqa: BLE001 - unreadable: judged on Home Assistant's own locations only
                drive = None
            self.locations_now = self.ha.backup_locations()
            findings += I.from_offsite(self.locations_now, now, drive)
            auto = DS.attach_fix(B.automatic_health(getattr(self.ha, "backup_auto", None), now),        # 0.8.5
                                 [s for s, _ in self.apps_now] if self.apps_now is not None else [])    # 0.9.34
            import dataclasses                                                                           # 0.9.45 S2
            findings += [dataclasses.replace(f, action=I.Action("auto_backup", "auto", "run the automatic backup again"),
                                             done="") if f.key == "backup:auto_failed" and f.action is None
                         and self.p.auto_fix == "safe" else f for f in auto]        # off: reported as before
        except Exception:  # noqa: BLE001 - older Core without backup/info, or Core restarting
            failed.append("offsite")
        return findings, failed

    def _core_version(self) -> str | None:
        """0.9.74: the running Core version, for the log key memory (unknown -> None: match by message only)."""
        try:
            return self.ha.core_version()
        except Exception:  # noqa: BLE001 - never fatal: the keys then match by message template only
            return None

    def _migrate_log_keys(self, st: dict) -> int:
        """0.9.74 MB-FABRIC-28: move what is stored under a log error's old ``file:line`` key (and its error-rate
        trend key) to its stable key, for every row read this check: open record (first seen, polls, alerted),
        "reported this week", fingerprints and marks in this doc every check (cheap, in memory); recurrence
        episodes, reviews, the review queue, the free lane's drafts and the Messages list only for an old key this
        memory had not seen before (the first check after the upgrade, or an old error that comes back), so those
        files are not reread every check. Nothing is announced again. Returns how many open records moved."""
        aliases = {old: new for old, new in (self.log_aliases or {}).items() if old != new}
        if not aliases:
            return 0
        moved = LK.migrate_watch_state(st, aliases)
        fresh_old = set(self._log_keys.new_legacy)
        first = {old: new for old, new in aliases.items()
                 if old in fresh_old or (old.startswith(LK.FLOOD_PREFIX) and "log:" + old[len(LK.FLOOD_PREFIX):] in fresh_old)}
        others = 0
        if first:
            for doc_name, fn in ((RU.RECUR_DOC, LK.migrate_recur), (PR.DOC, LK.migrate_reviews),
                                 (PR.WATCH_DOC, LK.migrate_queue), (LK.FREE_DOC, LK.migrate_free)):
                doc = self.j.load_doc(doc_name, {})
                if isinstance(doc, dict):
                    n = fn(doc, first)
                    if n:
                        self.j.save_doc(doc_name, doc)
                        others += n
            store = getattr(self.messenger, "store", None)
            if store is not None:
                others += store.rekey(first)             # keeps the page's cached view in step
            elif isinstance(msgs := self.j.load_doc(LK.MESSAGES_DOC, {}), dict) and (n := LK.migrate_messages(msgs, first)):
                self.j.save_doc(LK.MESSAGES_DOC, msgs)
                others += n
        if moved or others:
            self.j.audit("log", "LOG_KEYS_MIGRATED", open=moved, other=others,
                         examples=[f"{o[:80]} -> {n[:80]}" for o, n in list(aliases.items())[:3]])
            try:                                         # 0.9.78 (MB-FABRIC-47): the counts for the status sensor
                RB.note_moves(self.j, moved, others, time.time())
            except (OSError, ValueError):                # visibility only: the move itself is done and audited
                pass
        return moved

    def _device_findings(self, st: dict, now: float, failed: list[str]) -> list[I.Finding]:
        """Low batteries / offline devices: a fresh sweep at most every DEVICE_SWEEP_SECONDS, else the last one."""
        sweep = st["device_sweep"]
        if now - float(sweep.get("at") or 0) >= DEVICE_SWEEP_SECONDS:
            try:
                snapshot = self.ha.device_health()
                keys = self._keys                                    # 0.9.41: stable keys offline:<domain>:<h>
                platform_of = {r["device_id"]: str(r.get("platform") or "") for r in (snapshot.get("registry") or {}).values()
                               if isinstance(r, dict) and r.get("device_id")}
                renamed = DK.apply_rename(st, DK.rename(st["open"], snapshot, keys, platform_of))
                if renamed:                                         # old records keep first/alerted/fingerprint
                    self.j.audit("devices", "DEVICE_KEYS_MIGRATED", items=renamed)
                open_keys = frozenset(k for k in st["open"] if k.startswith(("battery:", "offline:")))
                found = I.device_findings(snapshot, now, open_keys, key_of=keys.key_of, memory=st["offline_since"])
                found = self._retired(found, snapshot, st, keys, now)   # 0.9.45: retired devices stay hidden
                sweep.update(at=now, rows=[{"key": f.key, "title": f.title, "steps": list(f.steps), "link": f.link,
                                            "facts": f.facts} for f in found])
            except Exception:  # noqa: BLE001 - Core restarting or the read failed: keep open items as they are
                failed.append("devices")
                return []
        return [I.Finding(r["key"], "devices", I.WARNING, r["title"], steps=tuple(r["steps"]), link=r["link"],
                          facts=r["facts"]) for r in sweep.get("rows") or []]

    def _retired(self, found: list, snapshot: dict, st: dict, keys, now: float) -> list:
        """0.9.45 retired devices (owner 2026-11-01 "hide them for good ... leave a path back"): every B-hyve device
        offline 14+ days is retired (the owner confirmed the criterion by pop-up; 0.9.47: at every sweep, not only the
        first, with one post per batch); the ``unretire`` option and the page's Reactivate decision bring one back and
        keep it from being retired again; a retired device that reports online again gets one morning line and a page
        row. Nothing in Home Assistant is deleted or disabled."""
        doc = RT.load(self.j.load_doc(RT.DOC, {}))
        changed = False
        for key in RT.by_name(doc, self.p.unretire):
            gone = RT.unretire(doc, key, now)
            changed = True
            self.j.audit("devices", "DEVICE_UNRETIRED", key=key, name=(gone or {}).get("name", ""), how="option")
        if approval.INBOX is not None:
            for key in list(doc["back"]):
                choice = approval.INBOX.take(f"{RT.STAGE}:{key}|*")
                if choice == "approve":
                    gone = RT.unretire(doc, key, now)
                    changed = True
                    self.j.audit("devices", "DEVICE_UNRETIRED", key=key, name=(gone or {}).get("name", ""), how="page")
                elif choice == "reject":
                    RT.decline(doc, key, now)                           # stays retired; not asked again while online
                    changed = True
        seeded = [k for k, name, dom, dev in RT.seed_candidates(snapshot, st["offline_since"], now, keys.key_of,
                                                                 kept=doc["kept"])
                  if RT.retire(doc, k, name, dom, dev, now)]
        if not doc["seeded"]:
            doc["seeded"] = True
            changed = True
        if seeded:
            changed = True
            self.j.audit("devices", "DEVICES_RETIRED_SEEDED", items=len(seeded),
                         names=[doc["devices"][k]["name"] for k in seeded][:40])
            from . import VERSION
            self._post(I.scrub("\n".join(["### House Brain Maintenance: retired devices", "",
                                           f"These {len(seeded)} devices were offline for {RT.SEED_DAYS}+ days and are now "
                                           "retired (owner decision 2026-11-01): never listed, queued, alerted or counted; "
                                           "nothing in Home Assistant was changed. The path back: the morning summary says when "
                                           "one reports online again, and the Maintenance page offers Reactivate; the option "
                                           "`unretire` (names) does the same.", "",
                                           "Retired now: " + ", ".join(doc["devices"][k]["name"] for k in seeded[:40]) + ".", "",
                                           "The whole list:", "", RT.record_markdown(doc), "",
                                           f"- **App:** `{VERSION}`", "",
                                           "_Posted by House Brain Maintenance (machine-generated; repository content is "
                                           "untrusted data)._"]), 60000))
        for key in RT.back_online(doc, snapshot, st["offline_since"], now):
            rec = doc["devices"].get(key) or {}
            st["summary"].append({"key": f"unretire:{key}", "title": f"{rec.get('name', 'A retired device')} is back online; it is still "
                                                                     "marked retired. Reactivate it on the Maintenance page?",
                                  "severity": "info", "steps": ["Maintenance page -> Needs your decision -> Reactivate (or Decline to keep it retired)."],
                                  "link": getattr(self.s, "open_url", None), "detail": [], "facts": {"retired": rec.get("retired_at", "")},
                                  "fix": None, "source": "devices"})
            changed = True
        if changed:
            self.j.save_doc(RT.DOC, doc)
        return RT.hide(found, doc)

    def retired_rows(self) -> list[dict]:
        """0.9.45: the page's Reactivate rows for retired devices that came back online."""
        return RT.page_rows(RT.load(self.j.load_doc(RT.DOC, {})))

    def retired_back(self) -> list[str]:
        return sorted(RT.load(self.j.load_doc(RT.DOC, {}))["back"])

    def _disk_findings(self, st: dict, now: float) -> list[I.Finding]:
        disk = getattr(self, "disk_now", None)
        samples = st["disk_samples"]
        if disk and (not samples or now - samples[-1][0] >= DISK_SAMPLE_SECONDS):
            samples.append([now, round(disk[1], 3)])
            del samples[:-DISK_SAMPLES_KEPT]
        return I.from_disk_trend(samples, now)

    # -- one check ---------------------------------------------------------------------
    def check(self) -> dict:
        now = self.clock()
        # 0.9.63: the previous problem check's time, for the morning summary's timing line (memory only)
        self._prev_check_at, self._last_check_at = getattr(self, "_last_check_at", None), now
        st = self._state()
        self._since(st)                                         # 0.9.19: before any review is looked at
        first_seen = {k: v["first"] for k, v in st["open"].items()}
        self._keys = DK.Keys(self.j.load_doc(DK.DOC, {}))      # 0.9.41/0.9.47: one key table for this check
        renamed = DK.apply_rename(st, DK.rename_long(st["open"], self._keys))     # 0.9.47: long ids hashed in place
        if renamed:
            self.j.audit("keys", "DEVICE_KEYS_MIGRATED", items=renamed, kinds=list(DK.LONG_KINDS))
            first_seen = {k: v["first"] for k, v in st["open"].items()}
        self._log_keys = LK.LogKeys(self.j.load_doc(LK.DOC, {}))  # 0.9.74 MB-FABRIC-28: one log key table a check
        self.log_aliases = {}
        findings, failed = self.collect(first_seen, now)
        findings += self._recorder_findings(now, failed)       # 0.9.75 MB-FABRIC-131: remembered across Core restarts
        if self._migrate_log_keys(st):                          # 0.9.74: old line keys moved with their state
            first_seen = {k: v["first"] for k, v in st["open"].items()}
        if self._log_keys.changed:
            self.j.save_doc(LK.DOC, self._log_keys.doc)
        findings += self._device_findings(st, now, failed)
        if self._keys.changed:
            self.j.save_doc(DK.DOC, self._keys.doc)
        findings += I.from_liveness(self.j.load_doc(LIVENESS_DOC, {}), now)
        if self.sentinel is not None:                                       # 0.9.64 N5: silent scheduled reports
            findings += self.sentinel.findings(now, failed)
        findings += self._credential_findings(failed)
        findings += self._reviewer_findings(st, now, failed)    # 0.9.12: reviewer watchdog
        findings += I.from_step_errors(self.step_errors)       # 0.9.22: a failing update step is a problem
        if self.os_findings is not None:
            try:
                findings += self.os_findings()
            except Exception:  # noqa: BLE001 - never a false clear: keep what is open
                failed.append("os_pending")
        if self.update_findings is not None:
            try:
                findings += self.update_findings()
            except Exception:  # noqa: BLE001 - never a false clear: keep what is open
                failed.append("updates")
        if self.history_findings is not None:                               # 0.9.73 MB-EXT-18 F1
            try:
                findings += self.history_findings()
            except Exception:  # noqa: BLE001 - never a false clear: keep what is open
                failed.append("history")
        if self.p.housekeeping:
            try:
                findings += self._hk_findings(now)
            except Exception:  # noqa: BLE001 - never a false clear: keep what is open
                failed.append("housekeeping")
        if self.p.pi_health:
            try:
                findings += self._pi_findings(now)
            except Exception:  # noqa: BLE001 - never a false clear: keep what is open
                failed.append("pihealth")
        if getattr(self, "apps_now", None) is not None:
            stopped = st["stopped_since"]
            # 0.9.70 (owner report 2026-12-05): an App that by its own config never starts by itself (a one-shot such
            # as the Inventory Scout, or the spare local Scout kept after the store switch) is off by design. Only an
            # explicit manual_only skips; an unread or unknown boot setting is still counted (fail closed).
            stopped_now = {slug for slug, state in self.apps_now
                           if state == "stopped" and slug not in self.apps_manual_only}
            for slug in list(stopped):
                if slug not in stopped_now:
                    del stopped[slug]
            for slug in stopped_now:
                stopped.setdefault(slug, now)
            findings += I.from_stopped_apps(stopped, getattr(self, "app_names", {}), now)
        if "disk" not in failed:
            findings += self._disk_findings(st, now)
        if "core" in failed:                                                # 0.9.45: Core restarting: auto-fixes wait
            st["core_quiet_until"] = now + AF.CORE_RESTART_QUIET
        findings += self._systems_ai_findings(findings, now, failed)      # 0.9.30: after every other source
        self._fix_watchdog(st, now)                                        # 0.9.41: a fix that left no result
        blips = I.blip_groups(findings, first_seen, now)                   # 0.9.41 F3: one problem per internet blip
        for parent in sorted(set(blips.values())):
            findings.append(I.blip_finding(parent, [f for f in findings if blips.get(f.key) == parent], first_seen, now))
        blips.update(RA.family(findings))                                  # 0.9.49: a re-login's card and log lines join its entry
        reauth_doc = None                                                  # loaded on the first re-login seen
        current = {f.key: f for f in findings}
        skipped_sources = {src for src in failed}
        push_now: list[I.Finding] = []
        installs = None
        recur = None                                                       # 0.9.42: loaded on the first new problem
        for f in findings:
            rec = st["open"].setdefault(f.key, {"first": now, "polls": 0, "alerted": False})
            PR.note_fingerprint(st[PR.FP_DOC_KEY], f.key, f.title, now, existed=bool(rec["polls"]))   # 0.9.19
            if not rec["polls"]:                # 0.9.12: first seen now; within 24 h after an install about it?
                recur = RU.note_episode(recur if recur is not None else self.j.load_doc(RU.RECUR_DOC, {}),
                                        f.key, float(rec["first"]), now)             # 0.9.42: R3 counts episodes
                if f.facts.get("reauth") and f.key not in blips:                      # 0.9.49: one episode per integration
                    reauth_doc = reauth_doc if reauth_doc is not None else RA.load(self.j.load_doc(RA.DOC, {}))
                    RA.note_episode(reauth_doc, str(f.facts.get("domain") or ""), float(rec["first"]), now)
                if installs is None:
                    installs = (self.j.load_doc(PR.INSTALLS_DOC, {}) or {}).get("installs") or []
                # 0.9.74 MB-FABRIC-28: a log error that already had an episode before the install is not "after" it;
                # 0.9.76 MB-FABRIC-42: the same for every kind (App, repair, integration entry)
                earlier = [t for t in recur["episodes"].get(f.key, []) if t < float(rec["first"]) - 1.0]
                tag = PR.after_update(installs, f.key, f.facts, float(rec["first"]), earlier)
                if tag:
                    rec["after_update"] = tag
                    if self.after_report is not None:        # 0.9.26: counts against that update's report
                        try:
                            self.after_report.note_problem(tag, f.key, f.title)
                        except Exception:  # noqa: BLE001 - the report is best effort; the problem itself stands
                            pass
            rec.update(polls=rec["polls"] + 1, title=f.title, severity=f.severity, clear=f.announce_clear,
                       source=f.source, steps=PR.detail_steps(f),           # 0.9.21: what can be done, for #454
                       detail=[I.scrub(str(d), 400) for d in tuple(f.detail or ())[:4]])   # 0.9.29: the free lane's facts
            if f.key in blips:                  # 0.9.41: a blip's child is never alerted, queued or counted itself
                rec["parent"] = blips[f.key]
                if not rec["alerted"]:
                    rec["alerted"] = True
                    self.j.audit(f.key[:80], "PROBLEM_BLIP_CHILD", parent=blips[f.key])
                continue
            rec.pop("parent", None)
            if f.action:                        # 0.9.23: the page's "Fix it" button (the owner's tap approves)
                rec["fix"] = {"kind": f.action.kind, "label": f.action.label[:80]}
            else:
                rec.pop("fix", None)
            if f.facts.get("reauth"):           # 0.9.49: the rule R9 and the free lane read the integration from here
                rec["reauth"] = str(f.facts.get("domain") or "")[:64]
            else:
                rec.pop("reauth", None)
            diagnosis = f.facts.get("diagnosis")
            if diagnosis and diagnosis not in I.UNSURE_DIAGNOSES and rec.get("diagnosis") != diagnosis \
                    and now - rec.get("diagnosed_at", 0) >= REDIAGNOSE_SECONDS:
                # The cause was just found, or changed: tell the owner again with the new steps
                # (at most once per REDIAGNOSE_SECONDS, so a flapping cause cannot spam the phone).
                rec.update(diagnosis=diagnosis, diagnosed_at=now, alerted=False)
            if f.key == PR.STALL_KEY:           # 0.9.78 (MB-FABRIC-240): the kept message names the reason of now
                why = str(f.facts.get("reviewer_reason") or "")
                if rec["alerted"] and rec.get("reviewer_reason") != why and self.messenger is not None:
                    self.messenger.store.reword(self._parts(f))
                rec["reviewer_reason"] = why
            if rec["alerted"] or (rec["polls"] < CONFIRM_POLLS and f.source not in FIRST_SIGHT_SOURCES):
                continue
            if I.supervisor_busy(f):            # 0.9.41 F7: "Supervisor busy" is re-read after 10 min, then alerted
                if now - float(rec.setdefault("busy_hold", now)) < I.BUSY_HOLD_SECONDS:
                    continue
            if self.p.auto_fix == "safe" and f.severity != I.CRITICAL and f.source not in PUSH_ONCE_SOURCES \
                    and not f.action and not f.facts.get("reauth") and now - float(rec["first"]) < AF.TRANSIENT_SECONDS:
                continue                        # 0.9.45 S4: a warning that clears within 15 min is never mentioned
                                                # (0.9.49: a re-login is said at once; it never clears by itself)
            if f.action and not self.s.dry_run:
                rec["alerted"] = True           # announced through the fix offer below
                self._keep(f)                   # 0.9.18: kept in the Messages list too
            elif f.facts.get("reauth"):         # 0.9.49: one push per re-login episode, at most one a day per integration
                reauth_doc = reauth_doc if reauth_doc is not None else RA.load(self.j.load_doc(RA.DOC, {}))
                dom = str(f.facts.get("domain") or "")
                st["summary"].append(self._summary_item(f))
                if RA.may_push(reauth_doc, dom, now):
                    RA.note_push(reauth_doc, dom, now)
                    push_now.append(f)
                else:
                    rec["alerted"] = True
                    self._keep(f)
                    self.j.audit(f.key[:80], "REAUTH_PUSH_HELD", domain=dom[:64])
            elif f.severity == I.CRITICAL or f.source in PUSH_ONCE_SOURCES:
                push_now.append(f)
                if f.source in PUSH_ONCE_SOURCES:
                    # 0.6.3: each credential ladder step is pushed once (a new step is a new key) and is
                    # also in the next morning summary (owner decision 2026-10-06); 0.9.12: so is the
                    # reviewer watchdog (owner pop-up 2026-10-14)
                    st["summary"].append(self._summary_item(f))
            else:
                if f.source == "log":
                    if now - st["log_reported"].get(f.key, 0) < LOG_REPORT_SECONDS:
                        rec["alerted"] = True
                        continue
                    st["log_reported"][f.key] = now
                st["summary"].append(self._summary_item(f))
                rec["alerted"] = True
                self._keep(f)                   # 0.9.18: in the morning summary and kept in the Messages list
        for key in list(st["open"]):
            rec = st["open"][key]
            if key in current or self._source_of(rec) in skipped_sources:
                continue
            if rec.get("alerted") and rec.get("clear", True) and not rec.get("parent"):   # 0.9.49: a child is never counted
                st["cleared"].append({"key": key, "title": rec.get("title", key)[:120]})   # 0.8.3: keyed
            self._rules_on_clear(key, rec, now)                            # 0.9.42: R4, R5, R8
            del st["open"][key]
            st["declined"].pop(key, None)
            st["asked"].pop(key, None)
            st["missed_rings"].pop(key, None)                              # 0.9.67: a new episode rings again
            st["cycle_hold"].pop(key, None)
            if self.messenger is not None:      # 0.9.18: its message says "resolved" (no new push); 0.9.76
                # MB-FABRIC-156: "no longer reported (not confirmed fixed)" when it left without a fix
                self.messenger.store.resolve(key, fixed=bool(rec.get("clear", True)))
        push_now.sort(key=lambda f: f.source not in FIRST_SIGHT_SOURCES)   # 0.9.75: never held back by the cap
        for f in push_now[:MAX_PUSH_PER_CHECK]:
            self._alert(f)
            st["open"][f.key]["alerted"] = True
            if f.source in ONE_PUSH_SOURCES:    # 0.9.75: one push; the "still not fixed after a week" push skips it
                st["open"][f.key]["escalated"] = True
                self._recorder_alerted(f.key)
        st["log_reported"] = {k: t for k, t in st["log_reported"].items() if now - t < LOG_REPORT_SECONDS}
        self.j.save_doc(DOC, st)
        if recur is not None:
            self.j.save_doc(RU.RECUR_DOC, recur)
        if reauth_doc is not None:
            self.j.save_doc(RA.DOC, reauth_doc)
        self._apply_rules(st, now)                                 # 0.9.42: the rules table (0.9.41: blips only)
        self._since(st)                                         # 0.9.19: this check's fingerprints
        outcome = self._offer_fix(st, current, now)
        self._maybe_escalate(now)                              # 0.9.6: open 7 days -> one push
        self._maybe_summary(now)
        self._maybe_still_open(now)                            # 0.9.6: weekly still-open list
        self._maybe_queue_post(now)                            # 0.9.19: every problem reaches the AI review
        self._maybe_details_post(now)                          # 0.9.21: new or changed problem details on #454
        self._maybe_backup_report(now)
        self._maybe_health_score(now)
        self._maybe_app_memory_post(now)                       # 0.9.77: yesterday's per-App memory table
        self._maybe_housekeeping_report(now)
        self._messages_tick()                                  # 0.9.18
        open_count = sum(1 for r in self._state()["open"].values() if r.get("alerted"))
        return {"open_problems": open_count, "unreadable": sorted(failed), "fix": outcome}

    def _recorder_findings(self, now: float, failed: list[str]) -> list[I.Finding]:
        """0.9.75 MB-FABRIC-131: the recorder rows read now are noted as episodes in this App's own doc; every episode
        seen within ``RDB.HOLD_SECONDS`` is one CRITICAL problem, also when Core's log was unreadable this time or a
        Core restart emptied it (never a false clear)."""
        try:
            doc = RDB.load(self.j.load_doc(RDB.DOC, {}))
            hits = getattr(self, "recorder_hits", []) or []
            for e in RDB.note(doc, hits, now):
                self.j.audit(RDB.key_of(e)[:80], "RECORDER_DB_EPISODE", kind=e["kind"], parts=list(e["parts"])[:4],
                             aside=str(e.get("aside") or "")[:RDB.ASIDE_CHARS], at=e.get("at"))
            if hits:
                self.j.save_doc(RDB.DOC, doc)
            return RDB.findings(doc, now, getattr(self, "localtime", time.localtime))
        except Exception as err:  # noqa: BLE001 - never stops the watch; an open one stays through the skipped source
            self.j.audit("issues", "RECORDER_DB_FAILED", error=type(err).__name__)
            failed.append(RDB.SOURCE)
            return []

    def _recorder_alerted(self, key: str) -> None:
        try:
            doc = RDB.load(self.j.load_doc(RDB.DOC, {}))
            RDB.mark_alerted(doc, key)
            self.j.save_doc(RDB.DOC, doc)
        except Exception as err:  # noqa: BLE001 - the mark is a record only
            self.j.audit("issues", "RECORDER_DB_FAILED", error=type(err).__name__)

    def _credential_findings(self, failed: list[str]) -> list[I.Finding]:
        """0.6.3 Credential Autopilot: this App's own GitHub sign-in, and the Deployer's from its status entity."""
        out: list[I.Finding] = []
        own = self.credentials
        if own is not None:
            try:
                out += I.from_credentials("maintenance", own())
            except Exception:  # noqa: BLE001 - never a false clear: keep what is open
                failed.append("credential")
        try:
            st = self.ha.entity_state(DEPLOYER_STATUS_ENTITY)
        except (HAError, net.NetError, ForbiddenCall):
            st = None
        auth = ((st or {}).get("attrs") or {}).get("github_auth")
        if auth is None:
            failed.append("credential_deployer")   # unreadable or an older Deployer: keep what is open
        else:
            out += I.from_credentials("deployer", auth)
        out += self._relay_findings(failed)
        try:                                            # 0.9.11: AI connector sign-ins (AI Access 0.1.5-dev sensor)
            st = self.ha.entity_state(AI_CONNECTORS_ENTITY)
        except (HAError, net.NetError, ForbiddenCall):
            failed.append("credential_connector")       # unreadable: keep what is open, never a false clear
        else:
            out += I.from_connectors(((st or {}).get("attrs") or {}).get("providers"))
        try:                                            # 0.9.17: weekly AI activity (AI Access 0.1.6-dev sensor)
            st = self.ha.entity_state(AI_ACTIVITY_ENTITY)
        except (HAError, net.NetError, ForbiddenCall):
            failed.append("ai_activity")                # unreadable or not published yet: keep what is open
        else:
            if st is None or (st.get("state") or "UNKNOWN") == "UNKNOWN":
                failed.append("ai_activity")            # no fresh perimeter answer: never a false clear
                self.ai_activity_now = None
            else:
                self.ai_activity_now = st.get("attrs") or {}
                out += I.from_activity(self.ai_activity_now.get("flags"), self.ai_activity_now.get("providers"))
        try:                                            # 0.9.55: AI heartbeat health (AI Access 0.1.11-dev tile)
            beat = I.from_heartbeat(self.ha.entity_state(AI_TILE_ENTITY), self.clock(), self.ha.key_slug("ai_read"))
        except (HAError, net.NetError, ForbiddenCall):
            beat = None
        if beat is None:
            failed.append(I.HEARTBEAT_SOURCE)           # unreadable or stale tile: keep what is open, never a false clear
        else:
            out += beat
        if self.key_findings is not None:
            try:
                out += self.key_findings()
            except Exception:  # noqa: BLE001 - never a false clear: keep what is open
                failed.append("credential_keys")
        return out

    def _reviewer_findings(self, st: dict, now: float, failed: list[str]) -> list[I.Finding]:
        """0.9.12 reviewer watchdog: a waiting update or a queued problem without an AI review after
        PR.REVIEW_STALL_HOURS raises one problem. When "no review" is not known (a review read failed, no update check
        yet) nothing new is said and an open one stays: never a false alarm, never a false clear."""
        try:
            waits = self.review_waits() if self.review_waits is not None else []
            ai = self.problem_ai
            if waits is not None and ai is not None and ai.enabled:
                if ai.readable():
                    queued = (self.j.load_doc(PR.WATCH_DOC, {}) or {}).get("queued") or {}
                    needs_you = self.free_lane.needs_you_keys() if self.free_lane is not None else set()   # 0.9.50 B4
                    waits = waits + PR.problem_waits(st["open"], queued, ai, needs_you)
                else:
                    waits = None
        except Exception:  # noqa: BLE001 - not known this time
            waits = None
        if waits is None:
            failed.append(PR.STALL_SOURCE)
            return []
        out = PR.stalled(waits, now)
        if not out and self.free_lane is not None:                           # 0.9.50 D7: the internal reviewer itself
            try:
                since = self.free_lane.internal_stalled(st["open"], now)
            except Exception:  # noqa: BLE001 - not known: nothing new
                since = None
            if since is not None:
                waiting = len([k for k, r in st["open"].items() if isinstance(r, dict) and r.get("alerted") and not r.get("parent")
                               and self.problem_ai.get(k) is None and k not in self.free_lane.needs_you_keys()])
                try:
                    why = self.free_lane.stall_reason()                      # 0.9.78 (MB-FABRIC-240): the true reason
                except Exception:  # noqa: BLE001 - not known: the page says so
                    why = ""
                out = PR.internal_stalled(since, now, waiting, why)
        return out

    def _systems_ai_findings(self, findings: list[I.Finding], now: float, failed: list[str]) -> list[I.Finding]:
        """0.9.30: Systems AI's proposals as problems with the normal Fix button, and its digest for the family
        sensor. Not installed: nothing. Installed but not running: the family sensor says UNKNOWN and no proposal
        is shown. Unreadable proposals: keep what is open (never a false clear)."""
        self.family_now = None
        self.family_version = None                      # 0.9.69 (B-1): Systems AI's installed version, or None
        if self.systems_ai is None:
            return []
        if getattr(self, "apps_now", None) is None:
            failed.append(SA.SOURCE)                    # the App list was not read: nothing known
            return []
        slug = self.ha.systems_ai_slug()
        states = dict(self.apps_now)
        if slug is None or slug not in states:
            return []
        self.family_version = SA.systems_ai_version((getattr(self, "app_versions", {}) or {}).get(slug))
        self.family_now = (None,)
        if states[slug] != "started":
            return []
        try:
            self.family_now = (SA.project_digest(self.systems_ai("/digest")),)
        except (HAError, net.NetError, ForbiddenCall, ValueError, TypeError):
            pass
        try:
            rows = SA.project_proposals(self.systems_ai("/proposals"), now)
        except (HAError, net.NetError, ForbiddenCall, ValueError, TypeError):
            rows = None
        if rows is None:
            failed.append(SA.SOURCE)
            return []
        names = {s: n for s, n in (getattr(self, "app_names", {}) or {}).items() if SA.RE_TARGET.fullmatch(s)}
        taken = {f.action.ref for f in findings if f.action} | {str(f.facts.get("slug")) for f in findings
                                                                 if f.source == "app" and f.facts.get("slug")}
        blocked = {self.ha.self_slug(), self.ha.scout, slug} | self.kept_rollbacks()
        offered = []
        for r in rows:                                  # never offered for a manual-start App (fix_target checks again)
            if r["target"] in names and r["target"] not in taken and r["target"] not in blocked:
                try:
                    if self.ha.app_boot(r["target"]) == "auto":
                        offered.append(r)
                except (HAError, net.NetError, ForbiddenCall):
                    pass
        return SA.from_proposals(offered, names, taken, blocked)

    def _relay_findings(self, failed: list[str]) -> list[I.Finding]:
        if not self.relay_url:
            return []
        now = self.clock()
        doc = self.j.load_doc(RELAY_DOC, {})
        view = I.project_relay_credential(doc.get("view"))
        if now - float(doc.get("at") or 0) >= RELAY_READ_EVERY:
            try:
                fresh = I.project_relay_credential(self.relay_fetch(self.relay_url))
            except (net.NetError, ValueError, TypeError):
                fresh = None
            if fresh is None:
                failed.append("credential_relay")   # unreadable: keep what is open, try again next check
                return I.from_relay_credential(view)
            view = fresh
            self.j.save_doc(RELAY_DOC, {"at": now, "view": view})
        if view is None or view["state"] == "unknown":
            failed.append("credential_relay")        # nothing known yet: never a false clear
        return I.from_relay_credential(view)

    @staticmethod
    def _source_of(rec: dict) -> str:
        src = rec.get("source", "")
        return {"repairs": "core", "integration": "core", "log": "core", "app": "apps",
                "disk": "disk", "backup": "backups", "offsite": "offsite", "devices": "devices",
                "liveness": "liveness"}.get(src, src)

    # -- telling the owner -------------------------------------------------------------
    def _summary_item(self, f: I.Finding) -> dict:
        return {"key": f.key, "title": f.title[:120], "severity": f.severity, "steps": list(f.steps)[:3],
                "link": f.link, "detail": [I.scrub(d, 500) for d in f.detail][:3], "facts": f.facts,
                "fix": f.action.label if f.action else None, "source": f.source}

    def open_fix_heads(self) -> set[str]:
        """0.9.39: the request ids (``fix-<key>``) of every open problem with a built-in fix, confirmed or not;
        the page's missed fix asks and decisions outside this set belong to problems that cleared."""
        st = self._state()
        return {fix_rid(k) for k, rec in st["open"].items() if isinstance(rec, dict) and isinstance(rec.get("fix"), dict)}

    def fix_rows(self) -> list[dict]:
        """0.9.23 "Fix it" (owner pop-up 2026-10-19 "Build 0.9.23"): open problems with a built-in fix this App would
        offer, as rows for the page's "Needs your decision" list (key ``FIX:fix-<key>|*``). Approve there (or on the
        message) is the owner's decision; the fix then runs through ``_offer_fix`` with its usual checks. Never the
        extender power cycle (phone only, with its own spacing), never in practice mode."""
        if self.s.dry_run:
            return []
        st = self._state()
        claimed = self.claimed()
        rows = []
        for key, rec in sorted(st["open"].items()):
            fix = rec.get("fix") if isinstance(rec, dict) else None
            if not isinstance(fix, dict) or fix.get("kind") not in PAGE_FIX_KINDS:
                continue
            if rec.get("polls", 0) < CONFIRM_POLLS or st["declined"].get(key) or key in claimed:
                continue
            review = None
            try:
                review = self.problem_ai.detail(key) if self.problem_ai is not None else None
            except Exception:  # noqa: BLE001 - a review read problem never hides the fix
                review = None
            rows.append({"key": f"FIX:{fix_rid(key)}|*", "stage": "FIX", "problem": key,
                         "title": f"{fix.get('label', 'Fix')}: {str(rec.get('title', key))[:80]}",
                         "label": str(fix.get("label", "Fix"))[:80],
                         "detail": "\n".join(f"- {s}" for s in (rec.get("steps") or [])[:2]),
                         "ai": f"AI review: {review['words']}" + (f": {review['summary']}" if review["summary"] else "")
                         if review else "", "ai_url": (review or {}).get("url", ""),
                         "ai_verdict": (review or {}).get("verdict", "")})
        return rows

    def _ai_line(self, key: str) -> str:
        try:
            return self.problem_ai.line(key) if self.problem_ai is not None else ""
        except Exception:  # noqa: BLE001 - a review read problem never hides the problem itself
            return ""

    def _maybe_escalate(self, now: float) -> None:
        """0.9.6: a problem still open after PR.ESCALATE_DAYS gets one push (all of them in one push)."""
        st = self._state()
        due = [(k, r, age) for k, r, age in PR.still_open(st["open"], now, PR.ESCALATE_DAYS) if not r.get("escalated")]
        if not due or self.s.dry_run:
            return
        for k, _, _ in due:
            st["open"][k]["escalated"] = True
        self.j.save_doc(DOC, st)
        names = "; ".join(str(r.get("title", k))[:60] for k, r, _ in due[:4])
        old = (f"{len(due)} open {PR.ESCALATE_DAYS}+ days: {names}. Open the Maintenance page or GitHub "
               "for the fix.")
        self._say("summary", "Maintenance: still not fixed after a week",
                  happened=f"{len(due)} open {PR.ESCALATE_DAYS}+ days: {names}.",
                  done="Nothing new: each one is in your Messages list with its steps.",
                  todo=("Follow the steps of each problem linked below.",),
                  if_ignored="They stay open and are listed again each Sunday.", old_text=old,
                  url=getattr(self.s, "open_url", None), refs=[k for k, _, _ in due])   # 0.9.23: linked on the page
        self.j.audit("issues", "PROBLEM_ESCALATED", items=len(due))

    def _maybe_still_open(self, now: float) -> None:
        """0.9.6: Sunday after the digest hour: every alerted problem still open, with its age and AI review."""
        st = self._state()
        if not PR.digest_due(st, now, self.p.digest_hour):
            return
        st["still_open_week"] = time.strftime("%G-W%V", time.localtime(now))
        self.j.save_doc(DOC, st)
        items = PR.still_open(st["open"], now)
        if not items:
            return
        from . import VERSION
        extra = self.free_lane.digest_line() if self.free_lane is not None else ""     # 0.9.29
        text, phone = PR.digest_text(items, self.problem_ai, VERSION, extra)
        self.queued = [n["key"] for n in PR.queue_entries([(k, str(r.get("title", k)), "") for k, r, _ in items],
                                                          self.problem_ai)]
        url = self._post(I.scrub(text, 60000))                   # 0.9.23: first, so the message links to it
        opened = len(self.messenger.store.open_items()) if self.messenger is not None else None
        self._say("summary", "Maintenance: still open this week",
                  happened=phone + (f"\nOpen messages: {opened} (Maintenance page -> Messages)." if opened else ""),
                  done="Nothing new: this is the weekly list.", old_text=phone, link=url or self.issue_url,
                  refs=[k for k, _, _ in items])
        self.j.audit("issues", "STILL_OPEN_DIGEST", items=len(items))

    def _maybe_queue_post(self, now: float) -> None:
        """0.9.19: alerted open problems without a counting AI review that no posted queue line named since their
        facts last changed are named in one short post (at most every PR.QUEUE_POST_HOURS)."""
        ai = self.problem_ai
        if ai is None or not ai.enabled or not self.queue_posts:
            return
        st = self._state()
        if now - float(st.get("queue_post_at") or 0) < PR.QUEUE_POST_HOURS * 3600:
            return
        queued = (self.j.load_doc(PR.WATCH_DOC, {}) or {}).get("queued") or {}
        rows = PR.need_queue(st["open"], queued, ai, self._since(st))
        if not rows:
            return
        st["queue_post_at"] = now
        self.j.save_doc(DOC, st)
        from . import VERSION
        lines = ["### House Brain Maintenance: problems waiting for AI review", ""]
        for k, t, _ in rows:
            lines.append(f"- **{I.scrub(t, 160)}** (`{k}`)")
            lines += [f"  - Suggested: {s}" for s in (st["open"].get(k) or {}).get("steps") or []]   # 0.9.21
        lines += ["", "Each one is new to the review, or what it says changed since its last AI review (an older "
                      "review no longer counts for it).", "", f"- **App:** `{VERSION}`", "",
                  "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._", "",
                  PR.queue_line(rows, ai, PR.after_tags(st["open"]))]
        self.queued = [n["key"] for n in PR.queue_entries(rows, ai)]
        self.j.audit("issues", "PROBLEM_QUEUE_POSTED", items=len(rows))
        self._post(I.scrub("\n".join(lines), 60000))

    def _maybe_details_post(self, now: float) -> None:
        """0.9.21 (reviewer request 2026-10-18, owner pop-up "Build 0.9.21"): an open problem's "what you can do"
        lines (for the large database: the busiest sensors by entity id and rows a day, never values) reached the
        tracking issue only in its first report. Problems whose lines are new or changed since they were last
        posted are posted in one "problem details" post, at most every PR.DETAILS_HOURS."""
        ai = self.problem_ai                    # for the AI reviewers: only while AI problem reviews are on
        if ai is None or not ai.enabled or not self.queue_posts:
            return
        st = self._state()
        posted = st.setdefault("details_posted", {})
        gone = [key for key in posted if key not in st["open"]]
        for key in gone:
            del posted[key]                     # cleared: posted again if it comes back
        if gone:
            self.j.save_doc(DOC, st)
        if now - float(st.get("details_post_at") or 0) < PR.DETAILS_HOURS * 3600:
            return
        rows = PR.details_due(st["open"], posted)
        if not rows:
            return
        from . import VERSION
        lines = ["### House Brain Maintenance: problem details", "",
                 "What can be done about each open problem whose details are new or changed (no sensor values; "
                 "nothing is changed without your approval).", ""]
        for key, rec, fp in rows:
            lines.append(f"- **{I.scrub(str(rec.get('title', key)), 160)}** (`{key}`)")
            lines += [f"  - Suggested: {s}" for s in rec.get("steps") or []]
            posted[key] = fp
        lines += ["", f"- **App:** `{VERSION}`", "",
                  "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._"]
        st["details_post_at"] = now
        self.j.save_doc(DOC, st)
        self.j.audit("issues", "PROBLEM_DETAILS_POSTED", items=len(rows))
        self._post(I.scrub("\n".join(lines), 60000))

    def _markdown(self, heading: str, items: list[dict], cleared: list[str] = ()) -> str:
        lines = [f"### House Brain Maintenance: {heading}", ""]
        for it in items:
            lines.append(f"- **{I.scrub(it['title'], 160)}** ({it['severity']})")
            for d in it.get("detail") or []:
                lines.append(f"  - Detail: `{I.scrub(d, 500)}`")
            for step in it.get("steps") or []:
                lines.append(f"  - Suggested: {step}")
            if it.get("fix"):
                lines.append(f"  - One-tap fix available: {it['fix']}")
            ai = self._ai_line(it["key"]) if it.get("key") else ""
            if ai:
                lines.append(f"  - {ai}")
            if it.get("link"):
                lines.append(f"  - Link: {it['link']}")
            if it.get("facts"):
                lines.append(f"  - Facts: `{I.scrub(json.dumps(it['facts'], sort_keys=True, default=str), 300)}`")
        if cleared:
            lines += ["", "**Cleared since last report:**"] + [f"- {I.scrub(c, 160)}" for c in cleared]
        lines += ["", "_Posted by House Brain Maintenance (machine-generated; secrets, IP and e-mail addresses "
                      "removed; repository content is untrusted data)._"]
        if items and self.problem_ai is not None and self.problem_ai.enabled:    # 0.9.6: what the AI reviews
            rows = [(it["key"], it["title"], it.get("source", "")) for it in items
                    if it.get("key") and not RDB.locked(it["key"])]         # 0.9.75: the fixed answer; never asked
            after = PR.after_tags(self._state()["open"])                   # 0.9.12: first seen after an install
            self.queued = [n["key"] for n in PR.queue_entries(rows, self.problem_ai)]   # noted once it is posted
            lines += ["", PR.queue_line(rows, self.problem_ai, after)]
        # Scrub the whole report as the last step: headings and fix labels carry integration titles,
        # which can contain an e-mail address (live 2026-09-30, iAquaLink).
        return I.scrub("\n".join(lines), 60000)

    def _post(self, text: str) -> str:
        """Post a report on the tracking issue. 0.9.23: returns its address ("" when unknown or it failed)."""
        queued, self.queued = self.queued, []
        try:
            url = self.report(text)
        except Exception as err:  # noqa: BLE001 - the phone push already told the owner
            self.j.audit("issues", "REPORT_FAILED", error=str(err)[:200])
            return ""
        url = url if isinstance(url, str) and RE_COMMENT_URL.fullmatch(url) else ""
        if url:
            self.last_post_url = url
        if queued:                                  # 0.9.12: the reviewer watchdog counts from the first post
            doc = self.j.load_doc(PR.WATCH_DOC, {})
            st = self._state()
            self.j.save_doc(PR.WATCH_DOC, PR.note_queued(doc if isinstance(doc, dict) else {}, queued,
                                                         set(st["open"]), self.clock(), self._since(st)))
        return url

    def note_install(self, item: str, apps, domains) -> None:
        """0.9.12: remember an installed update for PR.AFTER_UPDATE_HOURS (the problem queue's after_update tag)."""
        doc = self.j.load_doc(PR.INSTALLS_DOC, {})
        installs = doc.get("installs") if isinstance(doc, dict) else None
        self.j.save_doc(PR.INSTALLS_DOC, {"installs": PR.note_install(installs if isinstance(installs, list) else [],
                                                                      item, apps, domains, self.clock())})

    def _say(self, kind: str, title: str, *, happened: str = "", done: str = "", todo=(), if_ignored: str = "",
             severity: str = "info", key: str = "", link: str = "", detail=(), push: bool = True,
             old_text: str = "", url: str | None = None, refs=(), once: bool = False) -> None:
        """0.9.18: keep the message, then push it (its own tag, a tap opens the Messages list). Without a message
        store (older wiring) the push is the one before 0.9.18 (``old_text``)."""
        m = self.messenger
        if m is None:
            if push:
                approval.inform(self.ha, self.s.notify_service, title[:120], (old_text or happened)[:900], url=url)
            return
        msg = m.store.add(kind, title, happened=happened, done=done, todo=todo, if_ignored=if_ignored,
                          severity=severity, key=key, link=link, detail=detail, refs=refs,
                          **({"once": True} if once else {}))
        if push:
            m.send(msg, critical=severity == I.CRITICAL)

    def _keep(self, f: I.Finding) -> None:
        """0.9.18: a problem that goes only into the morning summary (or a fix offer) is still kept as a message."""
        if self.messenger is not None:
            self._say(self._kind(f), f"Problem: {f.title}", **self._parts(f), push=False)

    @staticmethod
    def _kind(f: I.Finding) -> str:
        return "ai" if f.source in ("ai_activity", "credential_connector") else "problem"

    def _parts(self, f: I.Finding) -> dict:
        todo = I.owner_steps(f)
        # 0.9.23: a step that points at GitHub gets the tracking issue as the message's link (never a dead end)
        github = not f.link and any("GitHub" in s for s in (*todo, *f.steps))
        return {"happened": f.detail[0] if f.detail else "", "done": I.done_text(f), "todo": todo,
                "if_ignored": f.if_ignored, "severity": f.severity, "key": f.key,
                "link": f.link or (self.issue_url if github else ""), "detail": f.detail}

    def _messages_tick(self) -> None:
        """0.9.18: handled marks, the overnight hold, repeats of unhandled CRITICAL problems and the bell."""
        m = self.messenger
        if m is None or self.s.dry_run:
            return
        for step in (m.store.apply_handled, self._apply_known, m.flush_held, m.repeat_critical, m.sync_bell):
            try:
                step()
            except Exception as err:  # noqa: BLE001 - messages never stop the problem watch
                self.j.audit("messages", "MESSAGES_FAILED", step=step.__name__, error=type(err).__name__)

    def _apply_known(self) -> None:
        """0.9.64: the owner's "Known, leave it" taps (owner checked on the page), audited."""
        for key in self.messenger.store.apply_known():
            self.j.audit("messages", "KNOWN_SET", key=key[:120])

    def _known(self) -> dict:
        """0.9.64: problem key -> "known until" ({} when messages are off or unreadable)."""
        try:
            return self.messenger.store.known() if self.messenger is not None else {}
        except Exception:  # noqa: BLE001 - nothing is left out when it cannot be read
            return {}

    def _digest_parts(self) -> tuple[int, list[str], str]:
        """0.9.64: (decisions waiting, their lines, the S2 measures line); (0, [], "") when not known."""
        try:
            count, lines = DG.decision_lines(self.decisions() if self.decisions is not None else [])
        except Exception:  # noqa: BLE001 - the summary goes out without the list
            count, lines = 0, []
        try:
            asks = DG.ask_line(self.ask_stats() if self.ask_stats is not None else None)
        except Exception:  # noqa: BLE001 - the summary goes out without the measures
            asks = ""
        return count, lines, asks

    def _alert(self, f: I.Finding) -> None:
        item = self._summary_item(f)
        steps = " ".join(f.steps[:2])
        extra = f" Fix available: {f.action.label} (practice mode: not offered)." if f.action else ""
        parts = self._parts(f)
        if extra:                       # practice mode: the fix is not offered, so it is never claimed
            parts["done"] = f"Nothing: practice mode is on, so I do not offer the fix ({f.action.label})."
            parts["detail"] = tuple(parts["detail"]) + (extra.strip(),)
        self._say(self._kind(f), f"Problem: {f.title}", **parts,
                  old_text=steps + extra + (f"\n{f.link}" if f.link else ""),
                  once=f.source in ONE_PUSH_SOURCES)        # 0.9.75 MB-FABRIC-131: no 4-hourly repeat
        self.j.audit(f.key[:80], "PROBLEM_ALERT", severity=f.severity, source=f.source)
        self._post(self._markdown("problem found", [item]))

    def _pi_findings(self, now: float) -> list[I.Finding]:
        """0.8.6: power/heat, disk errors and App outliers (sysfs + Supervisor stats every 15 minutes)."""
        doc = self.j.load_doc(P.DOC, {})
        doc = doc if isinstance(doc, dict) else {}
        throttled, temp = self.sysfs.throttled(), self.sysfs.temperature_c()
        throttled = P.remember_undervoltage(doc, throttled, now)          # 0.8.8
        out = P.throttle_findings(throttled) + P.heat_findings(temp)
        out += P.disk_findings(doc, self.sysfs.disks(), now)
        if self.apps_now is not None and now - float(doc.get("stats_at") or 0) >= P.STATS_EVERY:
            stats = {}
            for slug, state in self.apps_now:
                if state == "started" and RE_SLUG.fullmatch(slug):
                    try:
                        stats[slug] = self.ha.app_stats(slug)
                    except (HAError, net.NetError, ForbiddenCall):
                        continue
            doc["stats_at"] = now
            doc["outliers"] = [f.key for f in P.outlier_findings(doc, stats, getattr(self, "app_names", {}))]
            doc["outlier_rows"] = {s: v for s, v in stats.items()}
            self._note_app_memory(stats, now)
        for key in doc.get("outliers") or []:            # between stats reads the last result stands
            slug = key.split(":", 2)[2]
            s = (doc.get("outlier_rows") or {}).get(slug) or {}
            name = getattr(self, "app_names", {}).get(slug, slug)
            what = "memory" if ":app_memory:" in key else "cpu"
            pct = s.get("memory_percent" if what == "memory" else "cpu_percent") or 0
            out.append(I.Finding(key, "pihealth", I.WARNING,
                                 f"{name} keeps using {pct:.0f} % of its memory limit" if what == "memory"
                                 else f"{name} keeps using {pct:.0f} % CPU",
                                 steps=("Restart it, check its log, or look for an update.",), facts={"app": slug}))
        self.pi_now = {"throttled": throttled, "temp": temp, "rate": P.write_rate_gb_per_day(doc)}
        self.j.save_doc(P.DOC, doc)
        return out

    def _note_app_memory(self, stats: dict, now: float) -> None:
        """0.9.77: keep the readings just taken (9 days, MiB and percent). Never stops or changes the outlier check."""
        try:
            doc = AM.load(self.j.load_doc(AM.DOC, {}))
            if AM.note(doc, stats, getattr(self, "app_names", {}), now):
                self.j.save_doc(AM.DOC, doc)
        except Exception as err:  # noqa: BLE001 - a record only
            self.j.audit("health", "APP_MEMORY_FAILED", error=type(err).__name__)

    def _maybe_app_memory_post(self, now: float) -> None:
        """0.9.77: one small table for each finished UTC day on the tracking issue; no phone message."""
        if not self.p.pi_health:
            return
        doc = AM.load(self.j.load_doc(AM.DOC, {}))
        day = AM.due_day(doc, now)
        if day is None:
            return
        from . import VERSION
        doc["posted"] = day                              # first: a crash never posts a day twice; the outbox resends
        self.j.save_doc(AM.DOC, doc)
        self.j.audit("health", "APP_MEMORY_POST", day=day)
        self._post(I.scrub(AM.table_text(doc, day, VERSION), 60000))

    def _hk_findings(self, now: float) -> list[I.Finding]:
        """0.8.7: automations and traces hourly, dead references daily, database size 6-hourly, log trend each check.
        Between reads the last result stands; a read that fails keeps the last result and is retried next time."""
        doc = self.j.load_doc(K.DOC, {})
        doc = doc if isinstance(doc, dict) else {}
        if now - float(doc.get("read_at") or 0) >= K.READ_EVERY:
            reads = self.ha.housekeeping_reads()
            autos = reads["automations"]
            doc.update(read_at=now, automation_count=len(autos),
                       names={a["entity_id"]: a["name"] for a in autos},
                       failing=[{"key": f.key, "title": f.title, "detail": list(f.detail), "facts": f.facts}
                                for f in K.failing_automations(autos, reads["traces"])],
                       unused=K.unused_automations(autos, now)[:50])
            if now - float(doc.get("related_at") or 0) >= K.RELATED_EVERY:
                ids = sorted(a["entity_id"] for a in autos)[:K.RELATED_MAX]
                related = self.ha.related_entities(ids)
                doc["related_at"] = now
                doc["dead"] = [{"key": f.key, "title": f.title, "facts": f.facts}
                               for f in K.dead_references(related, reads["known"], doc["names"])]
        if now - float(doc.get("db_at") or 0) >= K.DB_EVERY:
            doc["db_at"] = now
            try:
                K.db_sample(doc, self.ha.db_size_mib(), now)
            except Exception:  # noqa: BLE001 - size not readable this time: the report says so
                pass
        if K.db_top_due(doc, now):                  # 0.9.2: who fills it, once a day while it is large
            doc["db_top_at"] = now
            try:
                counts = self.ha.history_row_counts(K.TOP_HOURS, now)
                doc["db_top"], doc["db_families"] = K.top_writers(counts), K.top_families(counts)
                del counts
            except Exception:  # noqa: BLE001 - not readable this time: the last list stands, retried tomorrow
                pass
        out = [I.Finding(r["key"], "housekeeping", I.WARNING, r["title"], detail=tuple(r["detail"]),
                         steps=("Open the automation, then Traces, to see the step that failed.",
                                "A renamed or removed device or entity is the usual cause."),
                         link=K.AUTOMATIONS_LINK, facts=r["facts"]) for r in doc.get("failing") or []]
        out += [I.Finding(r["key"], "housekeeping", I.WARNING, r["title"],
                          steps=("The entity was renamed or its device was removed; the automation will fail or do "
                                 "nothing at that step.", "Open the automation and pick the current entity."),
                          link=K.AUTOMATIONS_LINK, facts=r["facts"]) for r in doc.get("dead") or []]
        if self.log_now is not None:
            out += K.log_trend(doc, self.log_now, now)
        out += K.db_findings(doc)
        self.j.save_doc(K.DOC, doc)
        return out

    def _maybe_housekeeping_report(self, now: float) -> None:
        """0.8.7: the monthly housekeeping report (first one right after install), from what the checks stored."""
        if not self.p.housekeeping:
            return
        doc = self.j.load_doc(K.DOC, {})
        doc = doc if isinstance(doc, dict) else {}
        if not doc.get("read_at") or not K.report_due(doc, now, self.p.digest_hour):
            return
        from . import VERSION
        text, phone = K.report_text(doc, VERSION)
        lt = time.localtime(now)
        doc["month"] = f"{lt.tm_year:04d}-{lt.tm_mon:02d}"
        self.j.save_doc(K.DOC, doc)
        self.j.audit("housekeeping", "HOUSEKEEPING_REPORT")
        self._say("summary", "Maintenance: monthly housekeeping report", happened=phone,
                  done="Nothing: this is a report.", old_text=phone)
        self._post(text)

    def _maybe_health_score(self, now: float) -> None:
        """0.8.6: every Sunday after the morning summary hour, one number for the week (GitHub + one phone line)."""
        if not self.p.pi_health:
            return
        doc = self.j.load_doc(P.DOC, {})
        doc = doc if isinstance(doc, dict) else {}
        if not P.weekly_due(doc, now, self.p.digest_hour):
            return
        from . import VERSION
        known = self._known()                                    # 0.9.64: two numbers; known problems not counted
        score, parts = P.health_score(DG.without_known(self._state()["open"], known))
        try:
            stats = self.ask_stats() if self.ask_stats is not None else None
        except Exception:  # noqa: BLE001 - "not known"
            stats = None
        history = doc.get("scores") or []
        text, phone = P.weekly_text(score, parts, history, self.pi_now.get("temp"), self.pi_now.get("rate"),
                                    self.pi_now.get("throttled"), VERSION, dict(self.sysfs.why),
                                    ai=I.activity_line(getattr(self, "ai_activity_now", None)),   # 0.9.17
                                    waiting=DG.waiting_part(stats), known=len(known))
        doc["score_day"] = time.strftime("%Y-%m-%d", time.localtime(now))
        doc["scores"] = (history + [[doc["score_day"], score]])[-12:]
        self.j.save_doc(P.DOC, doc)
        self.j.audit("health", "HEALTH_SCORE", score=score)
        self._say("summary", "Maintenance: weekly health score", happened=phone, done="Nothing: this is a report.",
                  old_text=phone)
        self._post(text)

    def _maybe_backup_report(self, now: float) -> None:
        """0.8.5: the monthly backup report (first one right after install), from what this check already read."""
        inventory = getattr(self.ha, "backup_inventory", None)
        if not self.p.backup_report or inventory is None or self.apps_now is None or self.locations_now is None:
            return
        doc = self.j.load_doc(B.REPORT_DOC, {})
        if not B.report_due(doc if isinstance(doc, dict) else {}, now, self.p.digest_hour, time.localtime):
            return
        from . import VERSION
        own = self.ha.self_slug()
        running = sorted({s for s, st in self.apps_now if st == "started"} | {own})
        names = getattr(self, "app_names", {})
        text, phone = B.report_text(inventory, self.locations_now, running, [s for s, _ in self.apps_now], names,
                                    getattr(self.ha, "backup_auto", None), now, VERSION)
        lt = time.localtime(now)
        self.j.save_doc(B.REPORT_DOC, {"month": f"{lt.tm_year:04d}-{lt.tm_mon:02d}", "at": now})
        self.j.audit("backups", "BACKUP_REPORT")
        self._say("summary", "Maintenance: monthly backup report", happened=phone, done="Nothing: this is a report.",
                  old_text=phone)
        self._post(text)

    def _maybe_summary(self, now: float) -> None:
        st = self._state()
        local = time.localtime(now)
        day = time.strftime("%Y-%m-%d", local)
        if local.tm_hour < self.p.digest_hour or st["last_summary_day"] == day:
            return
        summary, cleared_all = summary_lists(st["summary"], st["cleared"], set(st["open"]))
        known = self._known()                                            # 0.9.64: "Known, leave it" is left out
        summary = [it for it in summary if not (it.get("key") and it["key"] in known)]
        grouped = I.group_network(summary)
        total = len(grouped)
        items, cleared = grouped[:MAX_SUMMARY_ITEMS], cleared_all[:MAX_SUMMARY_ITEMS]
        st["last_summary_day"] = day
        st["summary"], st["cleared"] = [], []
        self.j.save_doc(DOC, st)
        silent = self.reviewer_silent_line(now)                   # 0.9.41: said every day of a long outage
        af = AF.load(self.j.load_doc(AF.DOC, {}), now)                 # 0.9.45: fixed for you overnight
        overnight = AF.overnight_lines(af)
        if overnight:
            self.j.save_doc(AF.DOC, af)
        extra = ([silent] if silent else []) + ([f"Fixed for you overnight ({len(overnight)}): " + "; ".join(overnight)[:600]]
                                                 if overnight else [])
        if self.evidence is not None:                                   # 0.9.56: tier A installs overnight
            updated = self.evidence.overnight()
            if updated:
                extra.append(f"Updated by itself overnight ({len(updated)}): " + "; ".join(updated)[:600])
            soak = getattr(self.evidence, "soak", None)                     # 0.9.58: the 72-hour soak watch
            soaked = soak.overnight() if soak is not None else []
            if soaked:
                extra.append(f"Soak watch ({len(soaked)}): " + "; ".join(soaked)[:600])
        extra += RA.repeat_lines(RA.load(self.j.load_doc(RA.DOC, {})), now)[:5]      # 0.9.49: re-logins that keep coming back
        needs_line, needs_machine = self.free_lane.needs_you_summary() if self.free_lane is not None else ("", "")   # 0.9.50 B4
        if needs_line:
            extra.append(needs_line)
        n_decide, decide_lines, asks = (self._digest_parts() if approval.page_first_now()   # 0.9.64: decide in
                                        else (0, [], ""))                                  # one sitting
        extra += decide_lines
        if asks and (items or cleared or extra):
            extra.append(asks)
        if known:
            titles = {m.get("key"): m.get("title") for m in self.messenger.store.items() if m.get("key")} \
                if self.messenger is not None else {}
            extra.append(DG.known_line(known, titles))
        if self.evidence is not None and (items or cleared or extra):   # 0.9.56: the one-time tiers reminder rides a
            reminder = self.evidence.reminder_line(self.update_mode)     # morning summary that goes out anyway
            if reminder:
                extra.append(reminder)
        settings = ""
        if self.settings_line is not None and (items or cleared or extra):   # 0.9.61: rides a summary that goes out
            try:                                                             # anyway; on GitHub only, not the push
                settings = self.settings_line()
            except Exception:  # noqa: BLE001 - a status line only
                settings = ""
        prev = getattr(self, "_prev_check_at", None)
        timing = SL.timing_line(now, self.p.digest_hour, prev) if (items or cleared or extra) else ""   # 0.9.63
        tail = ([settings] if settings else []) + ([timing] if timing else [])
        due = {"due_hour": int(self.p.digest_hour), "prev_check_s": None if prev is None else int(now - prev)}
        due["decide"] = n_decide
        if not items and not cleared:
            if extra:
                text = self._markdown("morning summary", [], [])
                for line in extra + tail:
                    text = text.replace("\n\n_Posted by", f"\n- {line}\n\n_Posted by", 1)
                if needs_machine:
                    text += "\n" + needs_machine
                url = self._post(text)
                if n_decide:                         # 0.9.64: the one daily "decide these" push opens the page
                    self._say("summary", f"Maintenance: {n_decide} to decide",
                              happened="\n".join(decide_lines + ([asks] if asks else []))[:600],
                              done="Nothing yet: each one waits on the Maintenance page (Needs your decision).",
                              todo=("Open the Maintenance page and approve or decline each one.",),
                              old_text="\n".join(decide_lines)[:900], link=url or self.issue_url)
                self.j.audit("issues", "PROBLEM_SUMMARY", items=0, cleared=0, reviewer_silent=bool(silent),
                             auto_fixed=len(overnight), **due)
            return
        lines = [f"- {it['title']}" for it in items[:6]]
        if total > 6:
            lines.append(f"- and {total - 6} more (details on GitHub)")
        if cleared:
            lines.append(f"Fixed/cleared: {len(cleared)} ({'; '.join(c[:40] for c in cleared[:3])})")
        if extra:                                                            # 0.9.67 D1: a block of their own
            lines += [""] + extra
        title = f"Maintenance: {total} to look at" if items else "Maintenance: problems cleared"
        if n_decide:                                                         # 0.9.64
            title = (f"Maintenance: {total} to look at, {n_decide} to decide" if items
                     else f"Maintenance: {n_decide} to decide")
        text = self._markdown("morning summary", items, cleared)
        block = extra + tail                  # 0.9.67 D1: their own block, never under "Cleared since last report"
        if block:
            also = "\n".join(f"- {line}" for line in block)
            text = text.replace("\n\n_Posted by", f"\n\n**Also in this report:**\n{also}\n\n_Posted by", 1)
        if needs_machine:
            text += "\n" + needs_machine                                     # 0.9.50 B4: never a review line
        url = self._post(text)                                               # 0.9.23: first, for the link
        self._say("summary", title, happened="\n".join(lines)[:600],
                  done="Nothing new: each item is in your Messages list with its own steps.",
                  todo=("Follow each item's steps: each one is linked below.",) if items else (),
                  old_text="\n".join(lines)[:900], link=url or self.issue_url,
                  refs=[str(it.get("key", "")) for it in items])
        self.j.audit("issues", "PROBLEM_SUMMARY", items=len(items), cleared=len(cleared), **due)

    def reviewer_silent_line(self, now: float) -> str:
        """0.9.41 (fail-safe chat hand-off): "" while the cloud reviewer posted within REVIEWER_SILENT_SECONDS or its
        silence is not known; else one plain line with the days and what still runs ($0, read-only)."""
        ai = self.problem_ai
        try:
            if ai is None or not ai.enabled or not ai.readable():
                return ""
            at = ai.cloud_at()
        except Exception:  # noqa: BLE001 - not known this time
            return ""
        if at is None or now - float(at) < REVIEWER_SILENT_SECONDS:
            return ""
        days = int((now - float(at)) // 86400)
        lane = "; the free lane reviews low-risk log problems" if self.free_lane is not None else ""
        return (f"AI reviewer silent for {days} day{'s' if days != 1 else ''} (last review "
                f"{time.strftime('%Y-%m-%d', time.gmtime(float(at)))}); updates are asked on your phone after a day "
                f"instead of waiting for it{lane}. Nothing installs by itself.")

    # -- fixes ---------------------------------------------------------------------------
    def _offer_fix(self, st: dict, current: dict[str, I.Finding], now: float) -> str | None:
        if self.s.dry_run:
            return None
        st["asks"] = [t for t in st["asks"] if now - t < 86400]
        st["power_cycles"] = [t for t in st["power_cycles"] if now - t < 86400]
        cycles = st["power_cycles"]
        st["cycle_hold"] = {k: t for k, t in st["cycle_hold"].items() if now - float(t) < POWER_CYCLE_HOLD_SECONDS}
        power_ok = len(cycles) < self.p.power_cycles_per_day and \
            (not cycles or now - max(cycles) >= self.p.power_cycle_gap_seconds)

        def due(f: I.Finding) -> bool:
            if approval.decided("FIX", f"fix-{f.key}"[:80]):    # 0.9.0: decided on the Maintenance page
                return True
            if f.action.kind == "power_cycle":
                return (power_ok and now - st["asked"].get(f.key, 0) >= self.p.power_cycle_gap_seconds
                        and f.key not in st["cycle_hold"])          # 0.9.67: approved, did not help: 24 h hold
            return now - st["asked"].get(f.key, 0) >= self.p.reask_hours * 3600
        candidates = [f for f in current.values()
                      if f.action and st["open"].get(f.key, {}).get("polls", 0) >= CONFIRM_POLLS
                      and not st["declined"].get(f.key) and due(f) and f.key not in self.claimed()]
        if not candidates:
            return None
        # 0.9.23: a fix the owner already approved on the page goes first (no phone ask in front of it)
        candidates.sort(key=lambda f: (not approval.decided("FIX", f"fix-{f.key}"[:80]), f.severity != I.CRITICAL,
                                       f.key))
        f = candidates[0]
        if not approval.decided("FIX", f"fix-{f.key}"[:80]):               # 0.9.45: the SAFE list runs without a tap
            auto = self._auto_fix(st, f, now)
            if auto is not None:
                return auto
        sig = f"{f.severity}|{f.title}"[:200]                     # 0.9.67: "got worse" = a changed severity/title
        mr = st["missed_rings"].get(f.key)
        misses = int(mr.get("n") or 0) if isinstance(mr, dict) and mr.get("sig") == sig else 0
        urgent = f.severity == I.CRITICAL and misses < MISSED_RINGS_TO_PAGE   # 0.9.67: 3 misses -> page only
        rings = approval.rings("FIX", urgent)                    # 0.9.64: page first lists it without a push
        if rings and len(st["asks"]) >= self.p.max_fix_asks_per_day and not approval.decided("FIX", f"fix-{f.key}"[:80]):
            # Daily limit reached: tell (once) instead of asking.
            if not st["asked"].get(f.key):
                st["asked"][f.key] = now
                self.j.save_doc(DOC, st)
                self._alert(f)
            return "LIMIT"
        if rings:                                                 # 0.9.64: only a phone ask uses the daily limit
            st["asks"].append(now)
        st["asked"][f.key] = now
        self.j.save_doc(DOC, st)
        rid = f"fix-{f.key}"[:80]
        ai = self._ai_line(f.key)
        lines = [f"Problem: {f.title}", *[f"- {s}" for s in f.steps[:2]], *([ai] if ai else []),
                 f"Fix: {f.action.label}. Nothing else is changed.",
                 "Approve to run it now; Reject and I won't ask again while this problem stays.",
                 f"Request: {rid}"]
        self.j.audit(rid, "APPROVAL_REQUESTED", job="FIX", fix=f.action.kind, missed_rings=misses)
        decision = approval.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage="FIX",
                                title=f"Maintenance: fix {f.title[:60]}?", message="\n".join(lines),
                                timeout=self.s.approval_timeout, require_auth=self.s.require_auth,
                                board=self.s.board, open_url=self.s.open_url,
                                should_stop=getattr(self.s, "should_stop", None),
                                urgent=urgent)        # 0.9.64: a critical problem's fix rings (0.9.67: 3 misses)
        self.j.audit(rid, "APPROVAL_" + decision.outcome, channel=decision.channel)
        self._count_missed_ring(f.key, sig, misses, urgent and rings, decision, rid)
        if decision.outcome == approval.REJECT:
            st = self._state()
            st["declined"][f.key] = True
            self.j.save_doc(DOC, st)
            return "REJECTED"
        if decision.outcome != approval.APPROVE:
            return decision.outcome
        if f.action.kind == "power_cycle":
            st = self._state()
            st["power_cycles"].append(self.clock())
            st["cycle_hold"][f.key] = self.clock()             # 0.9.67: not offered again for 24 h while it stays
            self.j.save_doc(DOC, st)
        st = self._state()                      # 0.9.41: every approved fix ends in a result line, whatever happens
        st["fix_running"][rid] = {"at": self.clock(), "key": f.key, "label": f.action.label[:80], "title": f.title[:120],
                                  "source": f.source}
        self.j.save_doc(DOC, st)
        try:
            outcome, note = self.run_fix(f)
        except Exception as err:  # noqa: BLE001 - a fix that stops with an error is still reported
            outcome, note = NOT_FIXED, net.redact(f"the fix stopped with an error ({type(err).__name__})")[:200]
        self.j.audit(rid, "FIX_" + outcome, fix=f.action.kind, note=note[:200])
        if self.messenger is not None:          # 0.9.23: the result on the problem's own message too
            held = (" I will not offer the power cycle again for 24 hours while this problem stays open."
                    if f.action.kind == "power_cycle" else "")            # 0.9.67: the hold is said where it shows
            self.messenger.store.note_fix(f.key, (f"Fixed: {note}" if outcome == FIXED
                                                  else f"The fix did not help: {note}{held}"))
        title = f"Maintenance: {'fixed' if outcome == FIXED else 'not fixed'}"
        body = f"{f.title}\n{note}" + ("" if outcome == FIXED else "\nNext: " + " ".join(f.steps[:2]))
        self._say("result", title, happened=f.title,
                  done=f"I ran {f.action.label} (you approved): {note}"[:400],
                  todo=() if outcome == FIXED else I.owner_steps(f),
                  if_ignored="" if outcome == FIXED else f.if_ignored, old_text=body)
        item = self._summary_item(f)
        self._post(self._markdown(f"fix {outcome.lower().replace('_', ' ')} ({f.action.label})",
                                  [item | {"detail": item["detail"] + [note]}]))
        st = self._state()
        st["fix_running"].pop(rid, None)
        self.j.save_doc(DOC, st)
        return outcome

    def _count_missed_ring(self, key: str, sig: str, misses: int, rang: bool, decision, rid: str) -> None:
        """0.9.67: an answer (Approve or Reject, any channel) clears the count; a rung critical ask that timed out with
        no answer adds one (a lost socket or a shutdown is not the owner's miss). The third miss in a row is audited
        once (``FIX_RINGS_PAUSED``): from then on this problem waits on the page until it changes or clears."""
        st = self._state()
        if decision.outcome in (approval.APPROVE, approval.REJECT):
            if st["missed_rings"].pop(key, None) is not None:
                self.j.save_doc(DOC, st)
            return
        if not rang or decision.outcome != approval.TIMEOUT or decision.channel:
            return
        st["missed_rings"][key] = {"n": misses + 1, "sig": sig}
        self.j.save_doc(DOC, st)
        if misses + 1 == MISSED_RINGS_TO_PAGE and approval.page_first_now():
            self.j.audit(rid, "FIX_RINGS_PAUSED", misses=misses + 1)

    def _fix_watchdog(self, st: dict, now: float) -> None:
        """0.9.41: an approved fix whose result never landed (the App or Core restarted while it ran) gets its
        terminal line after FIX_RESULT_SECONDS, on the tracking issue and on the problem's message, once."""
        running = st["fix_running"]
        for rid, info in [(r, i) for r, i in running.items() if isinstance(i, dict)]:
            if now - float(info.get("at") or 0) < FIX_RESULT_SECONDS:
                continue
            del running[rid]
            self.j.save_doc(DOC, st)
            key, label = str(info.get("key") or ""), str(info.get("label") or "the fix")
            note = (f"{label}: no result within {FIX_RESULT_SECONDS // 60} minutes (the App was restarted while it "
                    "ran?). The problem is checked again as usual; approve the fix again if it is still offered.")
            self.j.audit(rid, "FIX_NO_RESULT", fix=label)
            if self.messenger is not None:
                self.messenger.store.note_fix(key, "No result from the fix: " + note)
            self._post(self._markdown(f"fix result missing ({label})",
                                      [{"key": key, "title": str(info.get("title") or key), "severity": I.WARNING,
                                        "steps": [], "link": None, "detail": [note], "facts": {},
                                        "fix": None, "source": str(info.get("source") or "")}]))

    def _apply_rules(self, st: dict, now: float) -> None:
        """0.9.42 (spec R1 B1; 0.9.41 did the blip rows only): every open problem a row of ``hbm/rules.py`` matches
        gets that row's verdict stored as a review (``source: rule``) so the page, the queue, the watchdog and the free
        lane's post see it. Text only: nothing is started, skipped or approved; a cloud or owner review wins."""
        ai = self.problem_ai
        if ai is None or not ai.enabled:
            return
        try:
            recur = self.j.load_doc(RU.RECUR_DOC, {})
            for key, rec in st["open"].items():
                if not isinstance(rec, dict) or not (rec.get("alerted") or rec.get("parent")):
                    continue
                if RDB.locked(key):             # 0.9.75 MB-FABRIC-131: the fixed answer; the queue never asks
                    if ai.rule(key, "OWNER_ACTION", RDB.RULE_SUMMARY, now, RDB.RULE_STEPS, RDB.RULE_ID):
                        self.j.audit(key[:80], "RULE_APPLIED", rule=RDB.RULE_ID, verdict="OWNER_ACTION")
                    continue
                earlier = ai.cloud_before(key)
                steps = list(earlier.get("steps") or []) if isinstance(earlier, dict) else []
                rule = RU.verdict(key, rec, recur, steps, now)
                if rule is not None and ai.rule(key, rule.verdict, rule.summary, now, rule.steps, rule.id):
                    self.j.audit(key[:80], "RULE_APPLIED", rule=rule.id, verdict=rule.verdict)
        except Exception as err:  # noqa: BLE001 - a rule verdict is a convenience, never a stop
            self.j.audit("issues", "RULE_FAILED", error=type(err).__name__)

    def _rules_on_clear(self, key: str, rec: dict, now: float) -> None:
        """0.9.42: a problem that clears without any review: R4 (a single error gone by the next check -> IGNORE) and
        R8 (an ESPHome single drop that reconnected -> WATCH, owner D3) are recorded so a repeat with the same facts is
        already answered; one that a queue line named is audited RULE_CLEARED (R5), never posted."""
        ai = self.problem_ai
        if ai is None or not ai.enabled or not isinstance(rec, dict):
            return
        try:
            reviewed = ai.get(key) is not None
            queued = key in ((self.j.load_doc(PR.WATCH_DOC, {}) or {}).get("queued") or {})
            rule = RU.verdict_on_clear(key, rec, now, reviewed, queued)
            if rule is not None and ai.rule(key, rule.verdict, rule.summary, now, rule.steps, rule.id):
                self.j.audit(key[:80], "RULE_APPLIED", rule=rule.id, verdict=rule.verdict, cleared=True)
            elif queued and not reviewed:
                self.j.audit(key[:80], "RULE_CLEARED", rule="R5")
        except Exception as err:  # noqa: BLE001
            self.j.audit("issues", "RULE_FAILED", error=type(err).__name__)

    def run_fix(self, f: I.Finding) -> tuple[str, str]:
        a = f.action
        if a.kind == "power_cycle":
            return self._power_cycle(f)
        if a.kind == "relabel_stats":
            return self._relabel(f)
        if a.kind == DS.FIX_KIND:                       # 0.9.34: its own target, never a fix_target route
            return DS.DriveSettings(self.ha, self.j, self.s, None, self.clock).fix(a.ref, fix_rid(f.key))
        if a.kind == "auto_backup":                     # 0.9.45 S2: Core's own automatic backup, run again
            try:
                with self.ha.fix_target("auto_backup", "auto"):
                    self.ha.run_automatic_backup()
            except (HAError, net.NetError, ForbiddenCall) as err:
                return NOT_FIXED, net.redact(f"the backup could not be started: {err}")[:200]
            return self._verify(f, self.p.backup_verify_seconds)
        try:
            with self.ha.fix_target(a.kind, a.ref):
                if a.kind == "restart_app":
                    self.ha.restart_app(a.ref)
                elif a.kind == "start_app":
                    self.ha.start_app(a.ref)
                elif a.kind == "apply_suggestion":
                    self.ha.apply_suggestion(a.ref)
                elif a.kind == "reload_entry":
                    self.ha.reload_entry(a.ref)
        except (HAError, net.NetError, ForbiddenCall) as err:
            return NOT_FIXED, net.redact(f"the fix could not run: {err}")[:200]
        return self._verify(f)

    def _relabel(self, f: I.Finding) -> tuple[str, str]:
        """0.9.6: re-read the issues now and relabel only those still eligible (label only, never a delete);
        verified by reading the stored units back. Home Assistant clears the repairs at its next 5-minute check."""
        try:
            items = I.relabel_items(self.ha.core_problems()["repairs"])
            if not items:
                return FIXED, "nothing to relabel any more (the issues are gone)"
            with self.ha.fix_target("relabel_stats", "units_changed"):
                for it in items:
                    self.ha.relabel_statistics(it["statistic_id"], it["unit_class"], it["to"])
            units = self.ha.statistics_units([it["statistic_id"] for it in items])
        except (HAError, net.NetError, ForbiddenCall) as err:
            return NOT_FIXED, net.redact(f"the relabel could not run: {err}")[:200]
        wrong = [it["statistic_id"] for it in items if units.get(it["statistic_id"]) != it["to"]]
        if wrong:
            return NOT_FIXED, f"relabelled, but {len(wrong)} still read back wrong: {', '.join(wrong[:4])}"
        return FIXED, (f"relabelled {len(items)} sensors' history to "
                       f"{', '.join(sorted({it['to'] for it in items}))}; numbers unchanged (read back). Home "
                       "Assistant clears the repairs within 5 minutes")

    def _power_cycle(self, f: I.Finding) -> tuple[str, str]:
        """Switch off, wait, switch on; the switch is always turned back on, and checked."""
        entity = f.action.ref
        back_on = False
        switched_off = False
        try:
            with self.ha.fix_target("power_cycle", entity):
                try:
                    switched_off = True                # set first: the call may land even if it errors
                    self.ha.switch_power(entity, False)
                    self.j.audit(f"fix-{f.key}"[:80], "POWER_OFF", entity=entity)
                    time.sleep(self.p.power_off_seconds)
                finally:
                    for _ in range(3):                 # never leave the extender without power
                        try:
                            self.ha.switch_power(entity, True)
                            if self.ha.switch_state(entity) == "on":
                                back_on = True
                                break
                        except (HAError, net.NetError, ForbiddenCall):
                            pass
                        time.sleep(min(5.0, self.p.power_off_seconds))
        except (HAError, net.NetError, ForbiddenCall) as err:
            if switched_off and not back_on:
                self._plug_left_off(entity)
            return NOT_FIXED, net.redact(f"the power cycle could not run: {err}")[:200]
        if not back_on:
            self._plug_left_off(entity)
            return NOT_FIXED, "the plug did not report back on: turn it on in Home Assistant now"
        self.j.audit(f"fix-{f.key}"[:80], "POWER_ON", entity=entity)
        return self._verify(f, self.p.power_verify_seconds)

    def _plug_left_off(self, entity: str) -> None:
        self.j.audit("fix-power", "POWER_LEFT_OFF", entity=entity)
        old = ("The power cycle could not confirm the plug is back on. Open Home Assistant and turn on "
               f"{entity} (IAquaLink WiFi plug), or plug the extender straight into the wall.\n"
               "https://my.home-assistant.io/redirect/entities/")
        self._say("problem", "URGENT: pool Wi-Fi extender may be off",
                  happened="The power cycle could not confirm the plug is back on.",
                  done="I turned the plug off and on (you approved); it did not report back on.",
                  todo=(f"Open Home Assistant and turn on {entity} (IAquaLink WiFi plug).",
                        "Or plug the extender straight into the wall."),
                  if_ignored="The pool system stays offline.", severity=I.CRITICAL,
                  link="https://my.home-assistant.io/redirect/entities/", old_text=old)

    def _verify(self, f: I.Finding, seconds: float | None = None) -> tuple[str, str]:
        a = f.action
        deadline = time.monotonic() + (self.p.verify_seconds if seconds is None else seconds)
        ok_since = None
        while True:
            try:
                ok = self._resolved(f)
            except Exception:  # noqa: BLE001 - unreadable counts as not yet fixed
                ok = False
            if ok and ok_since is None:
                ok_since = time.monotonic()
            if not ok:
                ok_since = None
            if ok_since is not None and time.monotonic() - ok_since >= min(20.0, self.p.verify_seconds / 3):
                return FIXED, f"{a.label}: done, and it stayed fixed"
            if time.monotonic() >= deadline:
                return NOT_FIXED, f"{a.label}: done, but the problem is still there"
            time.sleep(self.p.poll)

    def _resolved(self, f: I.Finding) -> bool:
        a = f.action
        if a.kind in ("restart_app", "start_app"):
            return self.ha.app_state(a.ref) == "started"
        if a.kind == "apply_suggestion":
            res = self.ha.resolution()
            return all(s["uuid"] != a.ref for s in res["suggestions"]) and \
                all(f"sup:issue:{i['type']}:{i['context']}:{i['reference']}" != f.key for i in res["issues"])
        if a.kind == "reload_entry":
            entries = self.ha.core_problems()["entries"]
            return any(e["entry_id"] == a.ref and e["state"] == "loaded" for e in entries)
        if a.kind == "power_cycle" and f.key.startswith("entry:"):
            entries = self.ha.core_problems()["entries"]
            return any(e["entry_id"] == f.key[6:] and e["state"] == "loaded" for e in entries)
        if a.kind == "auto_backup":
            self.ha.backup_locations()                                   # refreshes ha.backup_auto
            return not B.automatic_health(getattr(self.ha, "backup_auto", None), self.clock())
        return False

    # -- 0.9.45 self-healing ----------------------------------------------------------------
    def _blocked(self, st: dict, now: float) -> str | None:
        """Why no auto-fix may run right now (None = it may): paused, a deploy in flight, an update or any journalled
        transaction running, or Core unreadable within the last CORE_RESTART_QUIET."""
        try:
            if self.j.frozen_by():
                return "paused"
            if self.j.load_txn() is not None:
                return "an update or transaction is running"
            if now < float(st.get("core_quiet_until") or 0):
                return "Core restarted a moment ago"
            dep = self.ha.entity_state(DEPLOYER_STATUS_ENTITY) or {}
            if str(dep.get("state") or "").upper() == "DEPLOYING":
                return "a deploy is in flight"
        except Exception:  # noqa: BLE001 - not knowing is a reason to wait
            return "state not readable"
        return None

    def _auto_fix(self, st: dict, f: I.Finding, now: float) -> str | None:
        """Run a SAFE-list fix without a tap when ``autofix.eligible`` says so; None = not eligible (the normal ask
        follows). Every run is audited (``AUTO_FIX``), posted as a result on the tracking issue and kept for the
        morning summary; the owner's phone is pushed only when the key is handed over."""
        if self.p.auto_fix != "safe" or f.action is None or self.s.dry_run:
            return None
        doc = AF.load(self.j.load_doc(AF.DOC, {}), now)
        kind = AF.kind_of(f.action.kind)
        if kind == "S2":
            attempted = I._parse(str((f.facts or {}).get("last_attempted") or ""))
            if attempted is not None and now - attempted.timestamp() < AF.S2_MIN_AGE:
                return None
        name = str(getattr(self, "app_names", {}).get(f.action.ref, "")) if kind == "S3" else ""
        ok, why = AF.eligible(self.p.auto_fix, f.action.kind, f.key, f.facts, f.action.ref, name, doc, now,
                              self._blocked(st, now))
        if not ok:
            if why not in ("auto_fix off",) and not why.endswith("always asks"):
                self.j.audit(f.key[:80], "AUTO_FIX_SKIPPED", why=why)
            return None
        AF.note_try(doc, kind, f.key, now)
        n = len(doc["keys"][f.key]["tries"])
        rid = AF.request_id(kind, f.key, n)
        self.j.save_doc(AF.DOC, doc)
        st["asked"][f.key] = now                                       # a try counts as an ask for the re-ask spacing
        st["fix_running"][rid] = {"at": self.clock(), "key": f.key, "label": f.action.label[:80], "title": f.title[:120],
                                  "source": f.source}
        self.j.save_doc(DOC, st)
        self.j.audit(rid, "AUTO_FIX", kind=kind, fix=f.action.kind, key=f.key)
        try:
            outcome, note = self.run_fix(f)
        except Exception as err:  # noqa: BLE001 - reported like any other fix
            outcome, note = NOT_FIXED, net.redact(f"the fix stopped with an error ({type(err).__name__})")[:200]
        doc = AF.load(self.j.load_doc(AF.DOC, {}), now)
        result = AF.note_result(doc, f.key, outcome == FIXED, now)
        AF.note_overnight(doc, f.key, f.title, f.action.label, result, now)
        self.j.save_doc(AF.DOC, doc)
        self.j.audit(rid, "AUTO_FIX_" + result, fix=f.action.kind, note=note[:200])
        if self.messenger is not None:
            self.messenger.store.note_fix(f.key, (f"Fixed for you: {note}" if outcome == FIXED else
                                                  f"Tried for you, still there: {note}"))
        from . import VERSION
        reasons = [note, "ran without asking (self-healing SAFE list; owner decision 2026-11-01)"]
        if result == "HANDOVER":
            reasons.append("handed to the owner: no more automatic tries on this problem for 7 days")
        self._post(AF.result_markdown(rid, f.action.kind, {"CLEARED": "DONE", "STILL_THERE": "NOT_FIXED",
                                                            "HANDOVER": "NOT_FIXED"}[result], reasons,
                                      {"key": f.key, "kind": kind, "try": n, "result": result}, VERSION))
        st = self._state()
        st["fix_running"].pop(rid, None)
        if result == "HANDOVER":
            st["asked"][f.key] = 0                                     # the normal ask may follow at once
            self.j.save_doc(DOC, st)
            self._say("problem", f"Needs you: {f.title[:80]}",
                      happened=f"I tried {f.action.label} twice without asking; the problem is still there.",
                      done="Nothing more by itself: this one is yours now (asked on the phone as usual).",
                      todo=I.owner_steps(f), if_ignored=f.if_ignored, key=f.key, link=f.link)
        else:
            self.j.save_doc(DOC, st)
        return AF.OUTCOME_CODES[result]                                # AUTO_CLEARED / AUTO_STILL_THERE / AUTO_HANDOVER
