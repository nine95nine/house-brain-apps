"""Core and OS updates (0.6.0, owner decision 2026-10-06, "Core/OS update gate").

Owner-approved design, verbatim: "The Maintenance App would post a review whenever Core or OS has an
update; I add the release-note check. You tap Approve on your phone. The App then takes a full backup,
updates (Core and OS separately, never automatically), checks health, and restores the backup on its own
if Core fails. OS falls back to its previous version if it can't boot."

* Detection is read-only (``/core/info``, ``/os/info``), on the App-update cadence. One review per offered
  version is posted to the tracking issue; the phone asks no earlier than ``lead_seconds`` later, so the
  AI's release-note check can land first. Never automatic: ``update_mode`` and ``auto_low_risk`` do not
  apply here, every Core/OS update needs the owner's Approve. One item per cycle (Core first), so there
  is one pending Core/OS approval at a time and Core and OS never run together (nor with an App update).
* Core (journal ``txn.json``, kind ``system``):
  BACKING_UP -> BACKED_UP -> UPDATING -> (DONE | RESTORING -> ROLLED_BACK | FAILED_MANUAL).
  A full backup is made and verified first (no backup, no update). After the update Core must answer,
  report the new version, run normally (not safe/recovery mode) and add no Supervisor unhealthy reason;
  otherwise Home Assistant only is restored from that backup and the old version is verified. A restore
  that does not bring the old version back is FAILED_MANUAL, which pauses all work (as for App updates).
  0.9.77 (MB-FABRIC-189/190; owner pop-up 2026-12-23 "Keep running, I choose"): first wait until the Supervisor
  answers and no Core job runs, then one of three: a clear refusal (Core never went down) changes nothing and may
  be tried again, three times at most; the old version back and well keeps running and the page asks Keep or
  Restore (record ``core_choice``); anything else is restored by itself, as before. "Restored" needs a receipt:
  the restore call's own OK or the Supervisor's "done" log line for this very restore. Never re-run by itself.
* OS (0.8.3; Supervisor >= 2026.07.0 installs without rebooting, verified in supervisor/os/manager.py):
  BACKING_UP -> BACKED_UP -> OS_INSTALLING (journalled before the call) -> OS_STAGED (``version_pending`` is the
  target: written to the spare slot, the old OS still runs) -> the phone asks "restart now?" (owner pop-up
  2026-10-11 "Ask me, then reboot") -> config check -> OS_REBOOTING (``/host/reboot``) -> after the boot: new
  version + Core healthy -> DONE; old version -> ROLLED_BACK ("OS fell back ... (RAUC A/B)"); new version but
  Core unhealthy -> OS_ROLLBACK_OFFER: the phone offers the previous OS (``/os/boot-slot``) -> OS_ROLLING_BACK.
  A restart nobody asked for (power cut; on a Pi 4 any restart activates the staged slot) is verified the same
  way. Waiting for the owner never pauses the App; a Reject keeps the OS installed until the next restart.
  The App reboots the host only to finish an OS install, or to roll one back, each after its own Approve.
  Older Supervisors reboot during the call: a changed boot after OS_INSTALLING is verified as above.
"""
from __future__ import annotations

import datetime as dt
import re
import time
from dataclasses import dataclass

from . import approval, corerestore as CR, issues as I, net, reasks, recorderdb, upgradeinfo
from .ha import ForbiddenCall, HAError, HomeAssistant, OsState, SystemInfo
from .journal import Journal
from . import evidence as EV
from .updates import VERSION_OF
from .manifest import RE_UPDATE_VERSION
from .updates import DONE, DRY_RUN_OK, FAILED, FAILED_MANUAL, REFUSED, REJECTED, Outcome, missed_note, utc_iso

ROLLED_BACK = "ROLLED_BACK"
KINDS = ("core", "os")                  # Core first: one item per cycle
JOBS = {"core": "UPDATE_CORE", "os": "UPDATE_OS"}
LABEL = {"core": "Home Assistant Core", "os": "Home Assistant OS"}
RELEASE_NOTE_LINE = "Release-note check: by the AI in chat; approve only after it"
FELL_BACK = "OS fell back to previous version (RAUC A/B)"
MIN_FREE_GB = 2.0
DOC = "system_updates"
CHOICE_DOC = "core_choice"          # 0.9.77: the old version runs again; Keep or Restore is the owner's
CHOICE_DAYS = 7.0                   # no answer: it keeps running, and the question ends
CHOICE_STAGE = "COREBACK"
REFUSED_TRIES = 3                   # 0.9.77: a clear refusal is tried this often by itself ...
REFUSED_WAIT = 24 * 3600.0          # ... this far apart; the owner can always ask again
MARKER_SECONDS = 4 * 3600.0         # a "restore running" marker is worth nothing after this
BROKEN = ("setup_error", "migration_error")          # an integration that will not come back by itself
OS_DOC = "os_activation"            # 0.8.3: a staged OS update between install and restart (not a transaction)
OS_STAGES = ("OS_STAGED", "OS_REBOOTING", "OS_ROLLBACK_OFFER", "OS_ROLLING_BACK")
OS_BLOCKING = ("OS_REBOOTING", "OS_ROLLING_BACK")   # a restart this App started: nothing else starts meanwhile


@dataclass
class SystemPolicy:
    lead_seconds: float = 3600.0        # the review is on the tracking issue this long before the phone asks
    reask_hours: float = 6.0            # 0.6.5: no answer asks again after this (owner option update_reask_hours)
    practice_hours: float = 24.0        # dry run: each version is reported once per this period (unchanged)
    boot_seconds: float = 900.0         # Core must be back and healthy within this time
    settle_seconds: float = 60.0        # ... and still healthy this much later
    reboot_seconds: float = 3600.0      # OS: an old Supervisor's own reboot, or ours, is seen within this time
    poll: float = 5.0
    job_seconds: float = 3600.0         # 0.9.77: wait in line this long for a running Core update to end
    restore_seconds: float = 3 * 3600.0  # ... and for a restore (one took 40 minutes for 10 GB)
    check_seconds: float = 30.0         # pause between looks of the full check of the old version
    history_hours: float = 0.25         # was history recording before the update? (this far back)


def request_id_for(kind: str, version: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", f"sys-{kind}-{version[:40]}".lower()).strip("-")[:64]


def required_free_gb(backups: list[tuple]) -> float:
    """Free space needed for the full backup: twice the newest full backup, at least ``MIN_FREE_GB``."""
    sizes = [row[2] for row in sorted(backups, key=lambda r: r[1]) if row[3] == "full" and row[2]]
    return round(max(MIN_FREE_GB, 2 * sizes[-1]) if sizes else MIN_FREE_GB, 1)


def latest_backup_age_days(backups: list[tuple], now: float) -> float | None:
    """Age of the newest backup that includes Home Assistant (days), or None when there is none."""
    stamps = []
    for kind, date, _gb, _content in backups:
        if kind != "full":
            continue
        try:
            stamps.append(dt.datetime.fromisoformat(date.replace("Z", "+00:00")).timestamp())
        except ValueError:
            continue
    return round((now - max(stamps)) / 86400, 1) if stamps else None


class SystemUpdater:
    def __init__(self, ha: HomeAssistant, journal: Journal, settings, policy: SystemPolicy, report) -> None:
        self.ha = ha
        self.j = journal
        self.s = settings              # jobs.Settings (notify service, owner, dry_run, approval board ...)
        self.p = policy
        self.report = report           # posts one markdown text to the tracking issue (or nowhere)
        self.holds = None              # 0.7.3: the hold list (holds.Holds); a held update is never asked
        self.ai = None                 # 0.8.9: aireview.AiReviews (no ask before the AI review, or 48 h)
        self.queue: dict[str, dict] = {}   # 0.8.9: Core/OS updates offered and why they are (not) asked yet
        self.on_done = None            # 0.7.3: after-update check hook (kind, txn) on a DONE result
        self.snapshot = None           # 0.7.3: () -> integrations running now (afterupdate.loaded_snapshot)
        self.offered: dict[str, str] = {}   # 0.7.2: kind -> offered version, as the last check read them
        self.asking = ""                    # 0.7.2: the update whose ask is on the phone right now
        self.upgrade_info = None            # 0.8.4: upgradeinfo.UpgradeInfo (known issues, release notes); None = off
        self._intel: dict[str, dict] = {}   # 0.8.4: target -> facts of the last read (review and ask share it)
        self.tiers = False                  # 0.9.57: update_mode tiers (Core x.y.1+ and OS join the weekly batch)
        self.evidence = None                # 0.9.57: evidence.Evidence
        self.batch = None                   # 0.9.57: batch.Batch
        self.messenger = None               # 0.9.77: messages.Messenger (the "do not unplug" message)
        self.offers_at = 0.0                # 0.9.68: time of the last complete read of the Core/OS offers
        self._read_ok = False

    # -- memory ------------------------------------------------------------------------
    def _mem(self) -> dict:
        mem = self.j.load_doc(DOC, {})
        for key in ("reviewed", "asked", "declined", "practiced", "held", "quarantine", "hold_noted", "timeouts",
                    "refused"):
            mem.setdefault(key, {})
        return mem

    def blocked(self, item: str) -> str | None:
        """0.9.77: why this exact item can not install by itself, in the weekly list's words, or None."""
        mem = self._mem()
        kind, _, version = item.partition("@")
        if mem["declined"].get(item):
            return "DECLINED"
        if mem["quarantine"].get(item):
            return "BLOCKED_HERE"
        return "ON_HOLD" if self.held(kind, version) else None

    def refused_wait(self, key: str) -> str | None:
        """0.9.77: a version the Supervisor clearly refused waits a day; after three tries only the owner starts it."""
        row = self._mem()["refused"].get(key)
        if not isinstance(row, dict):
            return None
        n, at = int(row.get("n") or 0), float(row.get("at") or 0)
        if n >= REFUSED_TRIES:
            return (f"the Supervisor refused it {n} times (nothing changed); not tried again by itself; Approve on "
                    "the Maintenance page tries once more")
        if time.time() - at < REFUSED_WAIT:
            return f"the Supervisor refused it (nothing changed); tried again from {utc_iso(at + REFUSED_WAIT)}"
        return None

    def _save(self, mem: dict) -> None:
        self.j.save_doc(DOC, mem)

    # -- detection (read-only) -------------------------------------------------------------
    def pending(self) -> list[SystemInfo]:
        out = []
        self._read_ok = True
        for kind in KINDS:
            try:
                info = self.ha.system_info(kind)
            except (HAError, net.NetError):
                self._read_ok = False           # 0.9.68: an incomplete read decides nothing about batch rows
                continue                        # e.g. no /os/info on a non-OS install: nothing to offer
            if info.update_available and info.version and info.version_latest and info.version != info.version_latest:
                out.append(info)
        self.offered = {i.kind: str(i.version_latest) for i in out}
        return out

    def offer_snapshot(self):
        """0.9.68: (time of the last complete read of the offers, the exact batch items offered then), or None before
        the first complete read. Read only; the weekly batch uses it to drop rows that are settled."""
        if not self.offers_at:
            return None
        return self.offers_at, frozenset(r["item"] for r in self.queue.values() if isinstance(r, dict) and r.get("item"))

    def waiting(self) -> list[dict]:
        """0.7.2: Core/OS updates still offered whose ask timed out (``waiting_reask``) or whose review is posted
        and the phone has not asked yet (``waiting_review_lead``). Not declined, not quarantined, not on the phone
        right now. Pure memory read; no Supervisor call. Empty in dry run."""
        if self.s.dry_run:
            return []
        mem = self._mem()
        out = []
        for kind in KINDS:
            version = self.offered.get(kind)
            if version is None or not RE_UPDATE_VERSION.fullmatch(version):
                continue
            key = f"{kind}@{version}"
            if key == self.asking or mem["declined"].get(key) or mem["quarantine"].get(key) or self.held(kind, version) \
                    or self.refused_wait(key):
                continue                                  # 0.7.3: a held update is not "waiting" either
            asked, reviewed = mem["asked"].get(key), mem["reviewed"].get(key)
            if asked:
                out.append({"kind": kind, "version": version, "asked_at": utc_iso(float(asked)),
                            "next_reask_at": utc_iso(float(asked) + reasks.wait_seconds(
                                self.p.reask_hours, int(mem["timeouts"].get(key) or 0))),
                            "state": "waiting_page" if not reasks.phone_allowed(int(mem["timeouts"].get(key) or 0))
                            else "waiting_reask"})
            elif reviewed:
                out.append({"kind": kind, "version": version, "asked_at": None,
                            "next_reask_at": utc_iso(float(reviewed) + self.p.lead_seconds),
                            "state": "waiting_review_lead"})
        return out

    def _facts(self, info: SystemInfo) -> dict:
        backups = self.ha.backup_list()
        disk = self.ha.disk()
        facts = {"kind": info.kind.upper(), "from": info.version, "to": info.version_latest, "automatic": False,
                 "latest_backup_age_days": latest_backup_age_days(backups, time.time()),
                 "free_gb": round(disk[1], 1) if disk else None, "needed_free_gb": required_free_gb(backups)}
        if info.kind == "core" and self.upgrade_info is not None and info.version_latest:
            intel = self.upgrade_info.for_core(str(info.version_latest), self.ha.loaded_components())
            self._intel[str(info.version_latest)] = intel
            issues = intel.get("known_issues")
            notes = intel.get("notes") or {}
            facts.update(known_issues=None if issues is None else [i["integration"] for i in issues],
                         breaking_changes=notes.get("breaking_total") if notes.get("read") else None)
        return facts

    def _lines(self, rid: str, info: SystemInfo, facts: dict) -> list[str]:
        age = facts["latest_backup_age_days"]
        free = facts["free_gb"]
        plan = ("Plan: full backup -> update Core only -> health check (Core answers, runs normally, not in safe "
                "mode). If it fails and the old version is back and well, it keeps running and you choose Keep or "
                "Restore; if it is not well, Home Assistant is restored from that backup automatically."
                if info.kind == "core" else
                "Plan: full backup -> install the new OS into the spare slot (the Pi keeps running) -> your phone "
                "asks before the Pi restarts -> health check. If the new OS cannot boot, the Pi falls back by itself "
                "(A/B); if Home Assistant is not healthy on it, your phone offers a one-tap rollback to this OS.")
        intel = self._intel.get(str(info.version_latest)) if info.kind == "core" else None
        return [f"Update {LABEL[info.kind]} {info.version} -> {info.version_latest}?",
                f"Kind: {facts['kind']}",
                "Latest backup with Home Assistant: " + (f"{age:g} days old" if age is not None else "none found"),
                "Free disk: " + (f"{free:g} GB" if free is not None else "unknown")
                + f" (the backup needs {facts['needed_free_gb']:g} GB)",
                *([upgradeinfo.phone_line(intel)] if intel else []),
                self._ai_text(info),
                plan,
                "Never automatic. The Supervisor, Apps and this App are not updated."]

    def _ai_text(self, info: SystemInfo) -> str:
        """0.8.9: the AI-review line (before 0.8.9 a request to the AI in chat that nothing ever sent)."""
        if self.ai is None:
            return RELEASE_NOTE_LINE
        key = f"{info.kind}@{info.version_latest}"
        reviewed = self._mem()["reviewed"].get(key)
        gate = self.ai.gate(key, float(reviewed) if reviewed else None)
        if gate.state == "wait":
            return (f"AI review: requested on the tracking issue as `{key}`; the phone asks after it (or from "
                    f"{self.ai.ask_anyway_at(float(reviewed) if reviewed else None)} at the latest)")
        return gate.line

    def _review_text(self, rid: str, info: SystemInfo, facts: dict) -> str:
        from . import VERSION
        lines = ["### House Brain Maintenance review: " + f"{LABEL[info.kind]} update", "",
                 f"- **Request:** `{rid}`", f"- **Kind:** `{facts['kind']}`",
                 f"- **From → to:** `{info.version}` → `{info.version_latest}`"]
        lines += [f"- {line}" for line in self._lines(rid, info, facts)[2:]]
        intel = self._intel.get(str(info.version_latest)) if info.kind == "core" else None
        if intel:                                       # 0.8.4: details on GitHub, the phone gets one line
            lines += [f"- {line}" if not line.startswith("  ") else line for line in upgradeinfo.review_lines(intel)]
        lines += [f"- The phone asks for Approve in about {max(1, int(self.p.lead_seconds // 60))} minutes; "
                  "no answer or Reject changes nothing.", f"- **App:** `{VERSION}`", "",
                  "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._"]
        return "\n".join(lines)

    # -- one cycle -------------------------------------------------------------------------
    def cycle(self) -> Outcome | None:
        """At most one Core/OS item per call; Core before OS. None when there is nothing to do now."""
        mem = self._mem()
        pending = self.pending()
        old = self.queue
        self.queue = {f"{i.kind}@{i.version_latest}": {
            "kind": i.kind, "item": f"{i.kind}@{i.version_latest}", "name": LABEL[i.kind], "from": i.version,
            "to": i.version_latest, "state": (old.get(f"{i.kind}@{i.version_latest}") or {}).get("state", "")}
            for i in pending}
        if self._read_ok:
            self.offers_at = time.time()

        def note(key: str, state: str) -> None:
            if key in self.queue:
                self.queue[key]["state"] = state
        pending.sort(key=lambda i: not approval.decided("SYSTEM", request_id_for(i.kind, str(i.version_latest))))
        for info in pending:
            key = f"{info.kind}@{info.version_latest}"
            decided = approval.decided("SYSTEM", request_id_for(info.kind, str(info.version_latest)))   # 0.9.0
            if mem["declined"].get(key) or mem["quarantine"].get(key):
                note(key, "you rejected this version (final)" if mem["declined"].get(key)
                     else "failed here before; not offered again")
                continue
            rid = request_id_for(info.kind, str(info.version_latest))
            why = self.held(info.kind, str(info.version_latest))
            if why:
                note(key, f"held: {why}")
                if mem["hold_noted"].get(key) != why:     # said once on the tracking issue, never on the phone
                    try:
                        self.report(self._held_text(rid, info, why))
                    except net.NetError as err:
                        self.j.audit(rid, "SYSTEM_HOLD_POST_FAILED", error=net.redact(str(err))[:200])
                        continue
                    mem["hold_noted"][key] = why
                    self._save(mem)
                    self.j.audit(rid, "SYSTEM_HELD", kind=info.kind, to=info.version_latest, why=why)
                continue
            wait = self.refused_wait(key)
            if wait and not decided:                      # 0.9.77: limited retries of a clear refusal
                note(key, wait)
                continue
            facts = self._facts(info)
            now = time.time()
            if self.s.dry_run:
                practiced = mem["practiced"].get(key)
                if practiced and now - float(practiced) < self.p.practice_hours * 3600:
                    return None
                mem["practiced"][key] = now
                self._save(mem)
                return Outcome(rid, DRY_RUN_OK, ["dry run: reviewed, nothing asked or changed"], facts)
            unhealthy, _ = self.ha.health_flags()
            if unhealthy:
                why = "Home Assistant reports it is unhealthy: " + ", ".join(sorted(unhealthy))[:120]
                if mem["held"].get(key) == why:
                    return None
                mem["held"][key] = why
                self._save(mem)
                return Outcome(rid, REFUSED, [f"update held: {why}"], facts)
            reviewed = mem["reviewed"].get(key)
            if not reviewed:
                try:
                    self.report(self._review_text(rid, info, facts))
                except net.NetError as err:
                    self.j.audit(rid, "SYSTEM_REVIEW_POST_FAILED", error=net.redact(str(err))[:200])
                    return None
                mem["reviewed"][key] = now
                self._save(mem)
                self.j.audit(rid, "SYSTEM_REVIEW_POSTED", kind=info.kind, to=info.version_latest)
                if not decided:
                    return None
                reviewed = now
            if now - float(reviewed) < self.p.lead_seconds and not decided:
                note(key, "review posted; the phone asks after the lead time")
                return None
            if self.tiers and not decided and self.batch is not None and self.evidence is not None:
                # 0.9.57: tier B (Core x.y.1+, the OS): the weekly batch, never a phone ask one by one; a Core .0 is
                # on the hold list before this point, so it never gets here
                if self.batch.due(key):
                    c = self.card(info, float(reviewed))
                    if c["verdict"] != EV.CLEAN:
                        note(key, "weekly batch: the evidence card is not clean; waits for the next batch: " + "; ".join(c["reasons"])[:160])
                        self.batch.card_held(key, "; ".join(c["reasons"]))
                        self.evidence.post_once(c, VERSION_OF(), "held before the install")
                        continue
                    self.evidence.post_once(c, VERSION_OF(), "installing by itself (weekly batch)")
                    facts.update(automatic=True, automatic_reason="tier B: weekly batch on a clean evidence card",
                                 tier=EV.TIER_B, evidence=c["checks"])
                    note(key, "installing by itself now (weekly batch)")
                    self.j.audit(rid, "BATCH_INSTALL", kind=info.kind, to=info.version_latest)
                    result = self.apply(rid, info, facts)
                    if result is not None:
                        result.facts = {**facts, **result.facts}
                        self.evidence.note_auto(LABEL[info.kind], str(info.version), str(info.version_latest), result.result_outcome,
                                                kind=info.kind, slug=info.kind, rid=rid)     # 0.9.58: soak watch
                        self.batch.finished(key, result.result_outcome, retry=result.result_outcome == REFUSED)
                    return result
                self.batch.enlist(key, kind=info.kind, name=LABEL[info.kind], from_version=str(info.version),
                                  to_version=str(info.version_latest), engine="system")
                note(key, self.batch.note_for(key))
                continue
            if self.ai is not None and not decided and not self.ai.gate(key, float(reviewed)).proceed:
                note(key, f"waiting for the AI review (asked after it, or from {self.ai.ask_anyway_at(float(reviewed))})")
                continue
            asked = mem["asked"].get(key)
            if asked and not decided:
                n = int(mem["timeouts"].get(key) or 0)
                if n and approval.owner_decided_since(float(asked)):   # 0.9.39: the owner is back
                    mem["timeouts"].pop(key, None)
                    self._save(mem)
                    n = 0
                if not reasks.phone_allowed(n):                          # 0.9.39: three unanswered asks: page only
                    note(key, reasks.PAGE_ONLY_NOTE)
                    continue
                if now - float(asked) < reasks.wait_seconds(self.p.reask_hours, n):
                    note(key, reasks.next_ask_note(float(asked), self.p.reask_hours, n))
                    return None
            if not decided:
                ok, why = reasks.budget(self.s)                          # 0.9.39: the daily ask limit
                if not ok:
                    note(key, why)
                    continue
            note(key, "asking on your phone now")
            return self._ask_then_apply(rid, key, info, facts)
        return None

    def held(self, kind: str, version: str) -> str | None:
        return self.holds.why_held(kind, version) if self.holds is not None else None

    def card(self, info: SystemInfo, reviewed: float) -> dict:
        """0.9.57: the evidence card for a Core/OS update: release age from the review time, the alerts feed for the
        loaded integrations (Core), the held-boards feed, new GitHub issues naming the version, this house's history
        and the security urgency of the installed Core version."""
        from . import feeds as FD
        from .review import bump_kind
        kind, to = info.kind, str(info.version_latest)
        try:
            comps = set(self.ha.loaded_components()) if kind == "core" else set()
        except Exception:  # noqa: BLE001
            comps = set()
        return self.evidence.for_item(item=f"{kind}@{to}", name=LABEL[kind], kind=kind,
                                      bump=bump_kind(str(info.version), to) if kind == "core" else "patch", verdict="low",
                                      from_version=str(info.version), to_version=to, slug=kind, first_seen=reviewed,
                                      domains=comps or None, ledger_prefix=request_id_for(kind, "") + "-",
                                      crowd_repo=FD.CROWD_REPOS.get(kind, ""),
                                      security=("PyPI", "homeassistant", str(info.version)) if kind == "core" else None)

    def _held_text(self, rid: str, info: SystemInfo, why: str) -> str:
        from . import VERSION
        item = f"{info.kind}@{info.version_latest}"
        return "\n".join([f"### House Brain Maintenance: {LABEL[info.kind]} update held", "",
                          f"- **Request:** `{rid}`", f"- **From → to:** `{info.version}` → `{info.version_latest}`",
                          f"- Held: {why}. Your phone is **not** asked.",
                          f"- To let it through, tell the AI; it files `RELEASE_UPDATE` `{item}`.",
                          f"- **App:** `{VERSION}`", "",
                          "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted "
                          "data)._"])

    def _ask_then_apply(self, rid: str, key: str, info: SystemInfo, facts: dict) -> Outcome | None:
        """The one path to a Core/OS update: ask -> full backup -> update -> health check -> restore/fallback."""
        mem = self._mem()
        asked = mem["asked"][key] = time.time()
        self._save(mem)
        self.asking = key
        try:
            decision = self._ask(rid, info, facts)
        finally:
            self.asking = ""
        mem = self._mem()
        if decision == approval.TIMEOUT:                                 # 0.9.39: counted, for the back-off
            mem["timeouts"][key] = int(mem["timeouts"].get(key) or 0) + 1
        else:
            mem["timeouts"].pop(key, None)
        if decision == approval.REJECT:
            mem["declined"][key] = True
        self._save(mem)
        if decision != approval.APPROVE:
            if decision == approval.TIMEOUT and reasks.phone_allowed(int(mem["timeouts"][key])):
                missed_note(self.ha, self.s.notify_service, f"{LABEL[info.kind]} {info.version_latest}",
                            asked + reasks.wait_seconds(self.p.reask_hours, int(mem["timeouts"][key])),
                            url=getattr(self.s, "open_url", None))
            return Outcome(rid, REJECTED, [f"owner decision: {decision}"], facts)
        result = self.apply(rid, info, facts)
        if result is not None:
            result.facts = {**facts, **result.facts}
        return result

    def ask_now(self, kind: str, version: str) -> Outcome | None:
        """0.6.5 ``ASK_UPDATE_NOW``: ask again right away for a Core/OS update whose review is already on the
        tracking issue and that is still waiting, instead of after the re-ask wait. Everything ``cycle`` checks
        still holds (review posted and its lead time passed, Core before OS, health, Reject final, failed
        versions never again) and the same full-backup path follows. None: an OS install waits (restart ask)."""
        rid = request_id_for(kind, version)
        key = f"{kind}@{version}"
        facts = {"kind": kind.upper(), "to": version, "automatic": False}
        why = self.held(kind, version)
        if why:
            return Outcome(rid, REFUSED, [f"update held: {why}; nothing asked (release it first)"], facts)
        pending = {i.kind: i for i in self.pending()}
        info = pending.get(kind)
        if info is None or str(info.version_latest) != version:
            return Outcome(rid, REFUSED, [f"{LABEL.get(kind, kind)} {version} is not an update waiting right now; "
                                          "nothing asked"], facts)
        mem = self._mem()
        if mem["declined"].get(key):
            return Outcome(rid, REFUSED, ["you rejected this update; a Reject is final and is never asked again"],
                           facts)
        if mem["quarantine"].get(key):
            return Outcome(rid, REFUSED, ["this version failed before and is not offered again"], facts)
        core = pending.get("core")
        if kind == "os" and core is not None and not (mem["declined"].get(f"core@{core.version_latest}")
                                                       or mem["quarantine"].get(f"core@{core.version_latest}")
                                                       or self.held("core", str(core.version_latest))):
            return Outcome(rid, REFUSED, ["a Core update is waiting; Core is handled before the OS"], facts)
        reviewed = mem["reviewed"].get(key)
        if not reviewed:
            return Outcome(rid, REFUSED, ["the review of this update is not on the tracking issue yet; the App "
                                          "posts it first"], facts)
        if time.time() - float(reviewed) < self.p.lead_seconds:
            return Outcome(rid, REFUSED, [f"the review was posted less than {max(1, int(self.p.lead_seconds // 60))} "
                                          "minutes ago; the phone asks after the release-note check time"], facts)
        facts = self._facts(info)
        if self.s.dry_run:
            return Outcome(rid, DRY_RUN_OK, ["dry run: reviewed, nothing asked or changed"], facts)
        unhealthy, _ = self.ha.health_flags()
        if unhealthy:
            return Outcome(rid, REFUSED, ["update held: Home Assistant reports it is unhealthy: "
                                          + ", ".join(sorted(unhealthy))[:120]], facts)
        return self._ask_then_apply(rid, key, info, facts)

    def _ask(self, rid: str, info: SystemInfo, facts: dict) -> str:
        self.j.audit(rid, "APPROVAL_REQUESTED", job=JOBS[info.kind])
        decision = approval.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage="SYSTEM",
                                title=f"Maintenance: update {LABEL[info.kind]}?",
                                message="\n".join(self._lines(rid, info, facts)) + f"\n\nRequest: {rid}",
                                timeout=self.s.approval_timeout, require_auth=self.s.require_auth,
                                board=self.s.board, open_url=self.s.open_url,
                                should_stop=getattr(self.s, "should_stop", None),
                                urgent=self.security_urgent(info))
        self.j.audit(rid, "APPROVAL_" + decision.outcome, channel=decision.channel, ignored=decision.ignored_events)
        return decision.outcome

    def security_urgent(self, info: SystemInfo) -> bool:
        """0.9.64: a Core update whose installed version has a security advisory still rings the phone at once (page
        first otherwise). Read from the security feed only (cached a day); unknown is not urgent."""
        feeds = getattr(self.evidence, "feeds", None) if self.evidence is not None else None
        if info.kind != "core" or feeds is None:
            return False
        try:
            return bool(EV.security_check(feeds.security("PyPI", "homeassistant", str(info.version)))[2])
        except Exception:  # noqa: BLE001 - not known: not urgent (it waits on the page)
            return False

    # -- the transaction (after Approve) -------------------------------------------------------
    def apply(self, rid: str, info: SystemInfo, facts: dict) -> Outcome | None:
        kind, frm, to = info.kind, str(info.version), str(info.version_latest)
        if not self.ha.core_alive():
            return Outcome(rid, REFUSED, ["Home Assistant Core is not answering; nothing changed"])
        disk = self.ha.disk()
        need = float(facts.get("needed_free_gb") or MIN_FREE_GB)
        if disk is None or disk[1] < need:
            free = "unknown" if disk is None else f"{disk[1]:g} GB"
            return Outcome(rid, FAILED, [f"not enough free disk for the full backup ({free} free, {need:g} GB "
                                         "needed); nothing was backed up or updated"])
        core_before = self.ha.system_info("core").version
        boot, _ = self.ha.host_boot_info()
        base_unhealthy, _ = self.ha.health_flags()
        txn = {"kind": "system", "system": kind, "request_id": rid, "from": frm, "to": to, "stage": "BACKING_UP",
               "core": core_before, "boot": boot, "baseline_unhealthy": sorted(base_unhealthy), "backup": None,
               "started_at": time.time(), "loaded_before": self.snapshot() if self.snapshot else None}
        if kind == "core":
            txn["before"] = self._look_before()           # 0.9.77: what the old version must show again
        self.j.save_txn(txn)
        self.j.audit(rid, "SYSTEM_BACKING_UP", kind=kind, to=to)
        try:
            with self.ha.system_target(kind, to):
                bslug = self.ha.backup_full(f"hbm-pre-{kind}-{to}")
                found = self.ha.backup_facts(bslug)
                if found["type"] != "full" or found["homeassistant"] != core_before:
                    self.j.clear_txn()
                    return Outcome(rid, FAILED, ["the full backup could not be verified (type "
                                                 f"{found['type']}, Core {found['homeassistant']}); nothing was "
                                                 "updated"], {"backup": bslug})
                txn.update(stage="BACKED_UP", backup=bslug)
                self.j.save_txn(txn)
                now_info = self.ha.system_info(kind)
                if now_info.version != frm or now_info.version_latest != to:
                    self.j.clear_txn()
                    return Outcome(rid, REFUSED, ["the installed or offered version changed since the review; "
                                                  "nothing was updated"], {"backup": bslug})
                if kind == "core":
                    txn["stage"] = "UPDATING"
                    self.j.save_txn(txn)
                    self.j.audit(rid, "SYSTEM_UPDATING", kind=kind, backup=bslug)
                    call = {"answer": "ok"}
                    watch = CR.CoreWatch(self.ha.core_alive, self.p.poll)
                    with watch:
                        try:
                            self.ha.update_core(to)
                        except (HAError, net.NetError) as err:
                            self.j.audit(rid, "UPDATE_CALL_ERROR", error=net.redact(str(err))[:200])
                            status = getattr(err, "status", 0)
                            call = {"answer": "refused" if 400 <= status < 500 else "lost" if not status else "error",
                                    "error": net.redact(str(err))[:200]}
                    txn["call"] = {**call, "stayed_up": watch.stayed_up}
                    self.j.save_txn(txn)
                else:
                    txn.update(stage="OS_INSTALLING", started_at=time.time())
                    self.j.save_txn(txn)                   # before the call: an old Supervisor reboots during it
                    self.j.audit(rid, "SYSTEM_UPDATING", kind=kind, backup=bslug)
                    try:
                        self.ha.update_os(to)
                    except (HAError, net.NetError) as err:
                        refused = isinstance(err, HAError) or 400 <= err.status < 500
                        self.j.audit(rid, "UPDATE_CALL_ERROR", error=net.redact(str(err))[:200])
                        if refused and self._os_nothing_staged(txn):
                            self.j.clear_txn()
                            return Outcome(rid, FAILED, ["the Supervisor refused the OS update "
                                                         f"({net.redact(str(err))[:120]}); nothing changed"],
                                           {"backup": bslug})
        except ForbiddenCall as err:
            self.j.clear_txn()
            return Outcome(rid, REFUSED, [f"not allowed: {err}"])
        except (HAError, net.NetError) as err:
            self.j.clear_txn()
            return Outcome(rid, FAILED, [f"stopped before the update ({net.redact(str(err))[:200]}); "
                                         "nothing was updated"])
        if kind == "core":
            return self._verify_core(txn)
        return self._os_progress(txn)

    # -- health -------------------------------------------------------------------------------
    def _core_check(self, expect: str, baseline: list) -> tuple[bool, str]:
        try:
            if not self.ha.core_alive():
                return False, "Home Assistant Core is not answering"
            version = self.ha.system_info("core").version
            if version != expect:
                return False, f"Core version is {version}, expected {expect}"
            state = self.ha.core_state()
            if state["safe_mode"] or state["recovery_mode"]:
                return False, "Core started in safe or recovery mode"
            if state["state"] != "RUNNING":
                return False, f"Core state is {state['state']}"
            unhealthy, _ = self.ha.health_flags()
        except (HAError, net.NetError) as err:
            return False, f"health read failed ({net.redact(str(err))[:80]})"
        new = sorted(set(unhealthy) - set(baseline or []))
        if new:
            return False, "Home Assistant became unhealthy: " + ", ".join(new)[:120]
        return True, "healthy"

    def _core_health(self, expect: str, baseline: list) -> tuple[bool, str]:
        """Core must reach ``expect`` and be healthy within ``boot_seconds``, and still be after ``settle``."""
        deadline = time.monotonic() + self.p.boot_seconds
        while True:
            ok, why = self._core_check(expect, baseline)
            if ok:
                time.sleep(self.p.settle_seconds)
                ok, why = self._core_check(expect, baseline)
                if ok:
                    return True, why
            if time.monotonic() >= deadline:
                return False, why
            time.sleep(self.p.poll)

    # -- Core ---------------------------------------------------------------------------------
    def _look_before(self) -> dict:
        """0.9.77: what runs before the update: integrations, history recording, known database damage. A part that
        cannot be read is None: it is then not compared, and the owner is told so."""
        out: dict = {"loaded": None, "damage": None, "recording": self._recording(self.p.history_hours)}
        try:
            seen = self.ha.core_problems()
            out["loaded"] = [{k: e.get(k, "") for k in ("entry_id", "domain", "title")} for e in seen["entries"]
                             if e.get("state") == "loaded" and not e.get("disabled")]
            out["damage"] = self._damage(seen)
        except (HAError, net.NetError, KeyError, TypeError):
            pass
        return out

    def _recording(self, hours: float) -> bool | None:
        try:
            return bool(self.ha.history_row_counts(hours))
        except (HAError, net.NetError):
            return None

    @staticmethod
    def _damage(seen: dict) -> list[str]:
        """The history database's own damage reports in Home Assistant's log, as stable names."""
        return sorted({f"{kind}:{part}" for _, kind, part, _ in recorderdb.split(seen.get("log") or [])[1]})

    def _busy(self) -> bool | None:
        """Is the Supervisor away or running a Core or restore job? None: its job list can not be read at all."""
        try:
            return bool(self.ha.core_jobs())
        except net.NetError as err:
            return None if 400 <= err.status < 500 else True
        except HAError:
            return None

    def _settled(self, txn: dict, limit: float) -> bool | None:
        """0.9.77: wait until the Supervisor answers and no Core job runs (two looks in a row). A lost connection does
        not stop the Supervisor: judging or restoring while it still works is what damages files. True: it is quiet.
        None: the list can not be read (the older waits apply). False: still busy; the caller comes back next poll."""
        deadline = time.monotonic() + (0 if txn.get("wait_noted") else limit)
        stop = getattr(self.s, "should_stop", None)
        quiet = 0
        while True:
            busy = self._busy()
            if busy is None:
                return None
            quiet = 0 if busy else quiet + 1
            if quiet >= 2:
                return True
            if busy and time.monotonic() >= deadline:
                if not txn.get("wait_noted"):
                    txn["wait_noted"] = True
                    self.j.save_txn(txn)
                    self.j.audit(txn["request_id"], "SUPERVISOR_STILL_BUSY", stage=txn.get("stage"))
                    what = "restore" if txn.get("stage") == "RESTORING" else "update"
                    self._tell("Do not unplug the Pi: Home Assistant is still busy",
                               f"The {what} is taking longer than expected. Maintenance keeps watching and changes nothing "
                               "until it ends.")
                return False
            if callable(stop) and stop():
                return False
            time.sleep(self.p.poll)

    def _runs(self) -> str | None:
        try:
            return self.ha.system_info("core").version
        except (HAError, net.NetError):
            return None

    def _verify_core(self, txn: dict) -> Outcome | None:
        rid = txn["request_id"]
        quiet = self._settled(txn, self.p.job_seconds)
        if quiet is False:
            return None
        txn.pop("wait_noted", None)
        if self._clearly_refused(txn):
            return self._refused(txn)
        now = self._runs()
        if quiet and now == txn["from"]:                  # nothing runs any more: the new version will not come
            ok, why = False, f"Core version is {now}, expected {txn['to']}"
        else:
            ok, why = self._core_health(txn["to"], txn.get("baseline_unhealthy") or [])
        if ok:
            self.j.clear_txn()
            self.j.audit(rid, "SYSTEM_HEALTHY", kind="core", to=txn["to"])
            self._done(txn)
            return Outcome(rid, DONE, [f"updated Home Assistant Core {txn['from']} -> {txn['to']}; healthy "
                                       "after the check"], {"backup": txn.get("backup")})
        if self._runs() == txn["to"]:
            return self._restore(txn, why)                # the new version runs and is not well: as before
        ok, sick = self._core_health(txn["from"], txn.get("baseline_unhealthy") or [])
        if not ok:
            return self._restore(txn, f"{why}; the old version is not well either: {sick}")
        bad, notes = self._full_check(txn)
        if bad:
            return self._restore(txn, f"{why}; the old version runs, but {bad}")
        return self._came_back(txn, why, notes)

    def _clearly_refused(self, txn: dict) -> bool:
        """Case 1: the Supervisor said no and Home Assistant never went down. Its "no" alone is not enough: an update
        whose own roll-back failed answers the same way."""
        call = txn.get("call") or {}
        if call.get("answer") != "refused" or not call.get("stayed_up"):
            return False
        ok, _ = self._core_check(txn["from"], txn.get("baseline_unhealthy") or [])
        if not ok:
            return False
        try:
            notices = [r for r in self.ha.resolution()["issues"] if r["type"] in CR.FAILED_NOTICES
                       and r["context"] == "core" and r["reference"] in ("", txn["to"])]
        except (HAError, net.NetError):
            return False
        return not notices and not CR.update_ran(self._supervisor_log() or "", txn["to"])

    def _refused(self, txn: dict) -> Outcome:
        rid, key = txn["request_id"], f"core@{txn['to']}"
        mem = self._mem()
        n = int((mem["refused"].get(key) or {}).get("n") or 0) + 1
        mem["refused"][key] = {"n": n, "at": time.time()}
        self._save(mem)
        self.j.clear_txn()
        self.j.audit(rid, "SYSTEM_UPDATE_REFUSED", kind="core", to=txn["to"], n=n)
        more = (f"try {n} of {REFUSED_TRIES}; it may be tried again after a day" if n < REFUSED_TRIES else
                f"refused {n} times; not tried again by itself")
        return Outcome(rid, REFUSED, [f"the update to {txn['to']} did not happen, nothing changed: Home Assistant never "
                                      f"went down ({(txn.get('call') or {}).get('error', '')[:120]})", more],
                       {"backup": txn.get("backup"), "refused_times": n})

    def _supervisor_log(self) -> str | None:
        try:
            return self.ha.supervisor_log_tail()
        except (HAError, net.NetError, ForbiddenCall):
            return None

    def _full_check(self, txn: dict) -> tuple[str, list[str]]:
        """Case 2's check of the old version: (why it is not well or "", what the owner should know). The same
        integrations as before, history recording if it was, no new database damage. An integration that keeps trying
        (its cloud or device is away) or waits for a sign-in is named, never a reason to switch the house off."""
        before = txn.get("before") if isinstance(txn.get("before"), dict) else {}
        loaded = before.get("loaded")
        since, deadline = time.time(), time.monotonic() + self.p.boot_seconds
        recording = before.get("recording") is not True   # only what worked before has to work again
        while True:
            hard, soft = [], []
            try:
                seen = self.ha.core_problems()
                new = sorted(set(self._damage(seen)) - set(before.get("damage") or []))
                if new and before.get("damage") is not None:
                    return "its history database reports new damage", []
                now = {e["entry_id"]: e for e in seen["entries"]}
                logins = set(seen.get("reauth") or [])
                for e in loaded or []:
                    cur = now.get(e["entry_id"])
                    name = str(e.get("title") or e.get("domain") or "an integration")[:40]
                    if cur is None or (cur.get("state") in BROKEN and e["entry_id"] not in logins
                                       and not cur.get("disabled")):
                        hard.append(name)
                    elif cur.get("state") != "loaded":
                        soft.append(name)
            except (HAError, net.NetError, KeyError, TypeError):
                hard = ["(the integrations could not be read)"] if loaded is not None else []
            if not recording:
                recording = self._recording(max(time.time() - since, 10.0) / 3600) is True
            if not hard and not soft and recording:
                break
            if time.monotonic() >= deadline:
                if hard:
                    return "these integrations did not come back: " + ", ".join(hard)[:200], []
                if not recording:
                    return "it does not record history", []
                break
            time.sleep(self.p.check_seconds)
        notes = [f"still trying to connect: {', '.join(soft)[:200]}"] if soft else []
        if before.get("recording") is False:
            notes.append("history was not recording before the update either")
        missing = [text for key, text in (("loaded", "integrations"), ("recording", "history recording"),
                                          ("damage", "the history database")) if before.get(key) is None]
        if missing:
            notes.append("could not be compared with before the update: " + ", ".join(missing))
        return "", notes

    def _came_back(self, txn: dict, why: str, notes: list[str]) -> Outcome:
        """Case 2 (owner pop-up 2026-12-23): the old version is back and well. It keeps running; the owner chooses."""
        rid = txn["request_id"]
        mem = self._mem()
        mem["quarantine"][f"core@{txn['to']}"] = True
        self._save(mem)
        self.j.save_doc(CHOICE_DOC, {"request_id": rid, "from": txn["from"], "to": txn["to"], "backup": txn["backup"],
                                     "failure": why, "notes": notes, "at": time.time(),
                                     "baseline_unhealthy": txn.get("baseline_unhealthy") or [],
                                     "before": txn.get("before")})
        self.j.clear_txn()
        self.j.audit(rid, "SYSTEM_CAME_BACK", kind="core", runs=txn["from"], reason=why, backup=txn["backup"])
        return Outcome(rid, FAILED, [f"the update to {txn['to']} failed; Home Assistant runs {txn['from']} again and passed "
                                     "the check; nothing was restored", *notes,
                                     "choose Keep or Restore on the Maintenance page; no answer keeps it running",
                                     f"{txn['to']} will not be offered again"],
                       {"backup": txn["backup"], "failure": why, "quarantined": txn["to"]})

    def core_step(self) -> Outcome | None:
        """0.9.77, every poll: the Keep or Restore question after a failed update whose old version came back. None with
        a transaction in the journal: the chosen restore still runs."""
        doc = self.j.load_doc(CHOICE_DOC, {})
        if not isinstance(doc, dict) or not doc.get("request_id") or self.s.dry_run:
            return None
        rid, frm, to, backup = doc["request_id"], str(doc["from"]), str(doc["to"]), str(doc["backup"])
        if doc.get("asked_at") and not approval.decided(CHOICE_STAGE, rid) \
                and time.time() - float(doc["at"]) < CHOICE_DAYS * 86400:
            return None
        now = self._runs()
        if now is None:
            return None                                   # read again next poll
        if now != frm or time.time() - float(doc["at"]) >= CHOICE_DAYS * 86400:
            self.j.save_doc(CHOICE_DOC, {})
            self.j.audit(rid, "CORE_CHOICE_ENDED", runs=now)
            return None
        if self._busy() or self._busy():
            return None                                   # a decision waits until the Supervisor is quiet
        lines = [f"The update to Home Assistant {to} failed. {frm} is running again and passed the check.",
                 *[f"Note: {n}." for n in doc.get("notes") or []],
                 "Approve = Restore: go back to the backup made right before the update. Home Assistant is off for about "
                 "40 minutes or more, and everything recorded or changed since then is lost.",
                 "Decline = Keep: leave it running as it is. No answer also keeps it running.",
                 f"Backup: {backup}.", f"Request: {rid}"]
        self.j.audit(rid, "APPROVAL_REQUESTED", job="CORE_CHOICE")
        decision = approval.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage=CHOICE_STAGE,
                                title="Maintenance: keep Home Assistant as it is, or restore?", message="\n".join(lines),
                                timeout=self.s.approval_timeout, require_auth=self.s.require_auth,
                                board=self.s.board, open_url=self.s.open_url,
                                should_stop=getattr(self.s, "should_stop", None))
        self.j.audit(rid, "APPROVAL_" + decision.outcome, channel=decision.channel, job="CORE_CHOICE")
        if decision.outcome not in (approval.APPROVE, approval.REJECT):
            if decision.detail != "shutting down":        # it waits on the page now; an App stop asks again later
                doc["asked_at"] = time.time()
                self.j.save_doc(CHOICE_DOC, doc)
            return None
        facts = {"backup": backup, "from": frm, "to": to}
        if decision.outcome == approval.REJECT:
            self.j.save_doc(CHOICE_DOC, {})
            return Outcome(rid, REJECTED, [f"you kept Home Assistant {frm} running; nothing was restored",
                                           f"backup {backup} is kept"], facts)
        try:
            with self.ha.system_target("core", to, backup=backup):      # the only block that may read a backup
                found = self.ha.backup_facts(backup)
        except (HAError, net.NetError, ForbiddenCall) as err:
            found = {"error": net.redact(str(err))[:80]}
        if found.get("type") != "full" or found.get("homeassistant") != frm:
            self.j.save_doc(CHOICE_DOC, {})
            return Outcome(rid, FAILED, [f"backup {backup} could not be verified, so nothing was restored; Home Assistant "
                                         f"{frm} keeps running"], facts)
        txn = {"kind": "system", "system": "core", "request_id": rid, "from": frm, "to": to, "backup": backup,
               "chosen": True, "failure": doc.get("failure"), "baseline_unhealthy": doc.get("baseline_unhealthy") or [],
               "started_at": time.time(), "stage": "RESTORING"}
        out = self._start_restore(txn)
        if out is not None:
            out.facts = {**facts, **out.facts}
        return out

    def _done(self, txn: dict) -> None:
        if self.on_done is not None:
            try:
                self.on_done(str(txn.get("system")), txn)
            except Exception as err:  # noqa: BLE001 - the check is extra; it never turns a DONE into a failure
                self.j.audit(str(txn.get("request_id")), "AFTER_UPDATE_START_FAILED", error=str(err)[:200])

    def undo(self, rid: str, frm: str, to: str, backup: str, why: str) -> Outcome:
        """0.7.3 owner-approved Undo (after-update check): Home-Assistant-only restore of the full backup the
        update to ``to`` took, back to ``frm``. Same calls and the same verification as the automatic restore."""
        try:
            now = self.ha.system_info("core").version
        except (HAError, net.NetError) as err:
            return Outcome(rid, FAILED, [f"undo: Core version could not be read ({net.redact(str(err))[:120]}); "
                                         "nothing changed"])
        if now != to:
            return Outcome(rid, FAILED, [f"undo: Core runs {now}, not {to}; nothing changed"], {"backup": backup})
        if self._busy() or self._busy():                  # 0.9.77: never a second job on top of a running one
            return Outcome(rid, FAILED, ["undo: the Supervisor is still busy with Home Assistant; nothing changed"],
                           {"backup": backup})
        base_unhealthy, _ = self.ha.health_flags()
        txn = {"kind": "system", "system": "core", "request_id": rid, "from": frm, "to": to, "stage": "RESTORING",
               "backup": backup, "undo": True, "failure": why, "baseline_unhealthy": sorted(base_unhealthy),
               "started_at": time.time()}
        self.j.audit(rid, "SYSTEM_UNDO", kind="core", backup=backup, reason=why)
        out = self._start_restore(txn)
        return out if out is not None else Outcome(
            rid, FAILED_MANUAL, ["undo: the restore is still running; Maintenance reports again when it ends",
                                 "do not unplug the Pi"], {"backup": backup})

    def _restore(self, txn: dict, why: str) -> Outcome | None:
        rid = txn["request_id"]
        mem = self._mem()
        mem["quarantine"][f"core@{txn['to']}"] = True
        self._save(mem)
        txn.update(stage="RESTORING", failure=why)
        self.j.audit(rid, "SYSTEM_RESTORING", kind="core", reason=why, backup=txn.get("backup"))
        return self._start_restore(txn)

    def _tell(self, title: str, text: str) -> None:
        """One critical phone message (quiet hours do not hold it). It goes through Home Assistant, so it may not go
        out; the tracking issue has it too. Never stops the work it announces."""
        try:
            if self.messenger is not None:
                self.messenger.send(self.messenger.store.add("problem", title, happened=text, severity="critical",
                                                             once=True), critical=True)
        except Exception as err:  # noqa: BLE001
            self.j.audit("core-restore", "MESSAGE_FAILED", error=net.redact(str(err))[:120])

    def _mark(self, txn: dict, state: str) -> None:
        """The marker a power-plug watchdog can read while Home Assistant is down (MB-HOST-17), with its end time."""
        from . import VERSION
        at = float(txn.get("restore_at") or time.time())
        busy = state == "busy"
        text = "\n".join([
            "### House Brain Maintenance: " + ("Home Assistant is being restored" if busy else "the restore has ended"), "",
            ("- **Do not unplug the Pi.** Home Assistant is off until this is finished, often 40 minutes or more."
             if busy else "- The restore no longer runs. Its result is in the next post."),
            f"- **Request:** `{txn['request_id']}`", f"- **Backup:** `{txn.get('backup')}`", f"- **App:** `{VERSION}`", "",
            "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._", "",
            CR.marker(state, work="restore", backup=str(txn.get("backup")), started_at=at,
                      expires_at=at + MARKER_SECONDS if busy else time.time())])
        try:
            self.report(text)
        except Exception as err:  # noqa: BLE001 - a post never stops a restore
            self.j.audit(txn["request_id"], "RESTORE_MARKER_FAILED", error=net.redact(str(err))[:120])

    def _start_restore(self, txn: dict) -> Outcome | None:
        """0.9.77: the one way a Home Assistant restore starts (automatic, chosen and Undo). Runs once: a restart of
        this App continues at the proof, never at the call."""
        rid, backup = txn["request_id"], txn["backup"]
        self._tell("Do not unplug the Pi: Home Assistant is being restored",
                   f"Home Assistant is off, often 40 minutes or more. Going back to {txn['from']} from backup {backup}.")
        log = self._supervisor_log()
        txn.update(restore_at=time.time(), log_before=None if log is None else CR.restore_start(log, backup))
        self.j.save_txn(txn)
        if txn.get("chosen"):
            self.j.save_doc(CHOICE_DOC, {})
        self._mark(txn, "busy")
        try:
            with self.ha.system_target("core", txn["to"], backup=backup):
                self.ha.restore_core(backup)
            txn["receipt"] = "call"
        except (HAError, net.NetError, ForbiddenCall) as err:
            self.j.audit(rid, "RESTORE_CALL_ERROR", error=net.redact(str(err))[:200])
            if getattr(err, "status", -1) != 0:           # an answer, not a lost connection
                txn["call_failed"] = net.redact(str(err))[:120]
        self.j.save_txn(txn)
        return self._verify_restore(txn)

    def _history_line(self) -> str:
        """The history database after a restore, in one line."""
        try:
            damage = self._damage(self.ha.core_problems())
        except (HAError, net.NetError, KeyError, TypeError):
            return "history database: could not be checked"
        if damage:
            return "history database: Home Assistant reports damage; do not delete the backup"
        rec = self._recording(self.p.history_hours)
        return ("history database: no damage reported, " + ("recording" if rec else "but nothing recorded yet")
                if rec is not None else "history database: could not be checked")

    def _verify_restore(self, txn: dict) -> Outcome | None:
        rid, backup = txn["request_id"], txn.get("backup")
        if not txn.get("receipt") and self._settled(txn, self.p.restore_seconds) is False:
            return None                                   # it still copies: look again next poll
        ok, why = self._core_health(txn["from"], txn.get("baseline_unhealthy") or [])
        if not txn.get("receipt") and CR.restore_done(self._supervisor_log() or "", str(backup), txn.get("log_before")):
            txn["receipt"] = "log"
        proof = txn.get("receipt")
        history = self._history_line()
        self.j.audit(rid, "RESTORE_PROOF", receipt=proof or "none", healthy=ok, backup=backup)
        self._mark(txn, "clear")
        self.j.clear_txn()
        by_hand = f"restore backup {backup} by hand (Settings > System > Backups); automation is paused"
        cut = (f"the restore of backup {backup} failed ({txn['call_failed']}); it may be incomplete" if txn.get("call_failed")
               else f"the restore may have been cut short: there is no proof that backup {backup} was put back completely")
        state = f"Home Assistant {'runs ' + txn['from'] if ok else 'is not well (' + why + ')'}"
        if txn.get("undo"):
            facts = {"backup": backup, "reason": txn.get("failure"), "undone": txn["to"], "receipt": proof}
            if not proof:
                return Outcome(rid, FAILED_MANUAL, [f"undo: {cut}", state, history, by_hand], facts)
            if ok:
                return Outcome(rid, ROLLED_BACK, [f"undo approved ({txn.get('failure')}): Home Assistant was "
                                                  f"restored from backup {txn.get('backup')} and runs {txn['from']} "
                                                  f"again", f"{txn['to']} is on your hold list", history], facts)
            return Outcome(rid, FAILED_MANUAL, [f"undo: the restore did not bring back {txn['from']} ({why})", by_hand],
                           facts)
        facts = {"backup": backup, "failure": txn.get("failure"), "quarantined": txn["to"], "receipt": proof}
        if not proof:
            return Outcome(rid, FAILED_MANUAL, [cut, state, history, by_hand], facts)
        if ok:
            return Outcome(rid, ROLLED_BACK, [("you chose Restore" if txn.get("chosen") else
                                               f"Core update to {txn['to']} failed ({txn.get('failure')})")
                                              + f"; Home Assistant was restored from backup {backup} and runs "
                                              f"{txn['from']} again", history, f"{txn['to']} will not be offered again"], facts)
        return Outcome(rid, FAILED_MANUAL, [f"Core update failed ({txn.get('failure')}) and the restore "
                                            f"did not bring back {txn['from']} ({why})", by_hand], facts)

    # -- OS (0.8.3) -------------------------------------------------------------------------------
    def _os_read(self) -> tuple[str | None, OsState]:
        boot, _ = self.ha.host_boot_info()
        return boot, self.ha.os_state()

    def _os_nothing_staged(self, txn: dict) -> bool:
        """After a refused install call: fresh evidence that nothing was written (the original OS runs, no
        pending version, same boot). Anything else keeps the transaction (a concurrent install may be staged)."""
        try:
            boot, st = self._os_read()
        except (HAError, net.NetError):
            return False
        return st.running == txn["from"] and st.pending is None and (boot is None or boot == txn.get("boot"))

    def _os_progress(self, txn: dict) -> Outcome | None:
        """The install step (journalled transaction). Once the image is staged, the wait for the restart moves
        to its own record (``os_activation``), so waiting for the owner never blocks other work."""
        rid, now = txn["request_id"], time.time()
        try:
            boot, st = self._os_read()
        except (HAError, net.NetError):
            return None                                  # read again next poll
        if boot is not None and txn.get("boot") is not None and boot != txn.get("boot"):
            self.j.clear_txn()                           # an old Supervisor rebooted during the call
            return self._os_after_boot({**txn, "stage": "OS_STAGED"}, boot, st, planned=False)
        if st.pending == txn["to"] and st.running == txn["from"]:
            self._os_save({**txn, "stage": "OS_STAGED", "staged_at": now})
            self.j.clear_txn()
            self.j.audit(rid, "OS_STAGED", to=txn["to"])
            return self._os_activate_ask(self._os_load())
        if now - float(txn.get("started_at") or 0) < self.p.reboot_seconds:
            return None                                  # an old Supervisor may still reboot by itself
        self.j.clear_txn()
        return Outcome(rid, FAILED, [f"the OS install of {txn['to']} could not be confirmed: nothing waits for a "
                                     f"restart and the Pi runs OS {st.running}; nothing switched"],
                       {"backup": txn.get("backup"), "os_now": st.running})

    def _os_load(self) -> dict:
        doc = self.j.load_doc(OS_DOC, {})
        return doc if isinstance(doc, dict) and doc.get("stage") in OS_STAGES else {}

    def _os_save(self, doc: dict) -> None:
        self.j.save_doc(OS_DOC, doc)

    def _os_clear(self) -> None:
        self.j.save_doc(OS_DOC, {})

    def os_step(self) -> tuple[Outcome | None, bool]:
        """0.8.3, every poll: one step of a staged OS update. (outcome, blocking): blocking is True only while
        a restart this App started is under way (nothing else may start then)."""
        doc = self._os_load()
        out, blocking = self._os_step(doc)
        if out is not None:
            out.facts = {"kind": "OS", "from": doc.get("from"), "to": doc.get("to"), **out.facts}
        return out, blocking

    def _os_step(self, doc: dict) -> tuple[Outcome | None, bool]:
        if not doc or self.s.dry_run:
            return None, False
        rid, stage, now = doc["request_id"], doc["stage"], time.time()
        try:
            boot, st = self._os_read()
        except (HAError, net.NetError):
            return None, stage in OS_BLOCKING
        rebooted = boot is not None and doc.get("boot") is not None and boot != doc.get("boot")
        if stage == "OS_STAGED":
            if rebooted:
                return self._os_after_boot(doc, boot, st, planned=False), False
            if st.pending != doc["to"]:
                self._os_clear()
                return Outcome(rid, FAILED, [f"OS {doc['to']} no longer waits for a restart (the Pi runs OS "
                                             f"{st.running}); nothing switched"],
                               {"backup": doc.get("backup"), "os_now": st.running}), False
            return self._os_activate_ask(doc), False
        if stage == "OS_REBOOTING":
            if rebooted:
                return self._os_after_boot(doc, boot, st, planned=True), False
            if now - float(doc.get("rebooting_at") or 0) < self.p.reboot_seconds:
                return None, True
            self._os_save({**doc, "stage": "OS_STAGED", "activate_asked_at": now})
            return Outcome(rid, FAILED, [f"the Pi did not restart within {int(self.p.reboot_seconds // 60)} minutes "
                                         f"after your Approve; OS {doc['to']} still waits and your phone asks again "
                                         "later"], {"backup": doc.get("backup")}), False
        if stage == "OS_ROLLBACK_OFFER":
            return self._os_rollback_ask(doc, st), False
        # OS_ROLLING_BACK
        if rebooted:
            ok, why = self._core_health(str(doc.get("core")), doc.get("baseline_unhealthy") or [])
            facts = {"backup": doc.get("backup"), "os_now": st.running, "core_health": why}
            self._os_clear()
            self._quarantine(doc)
            if st.running == doc["from"] and ok:
                return Outcome(rid, ROLLED_BACK, [f"rolled back to OS {doc['from']} as you approved; Core is healthy",
                                                  f"{doc['to']} will not be offered again"], facts), False
            return Outcome(rid, FAILED_MANUAL, [f"after the rollback the Pi runs OS {st.running} and Core is "
                                                f"{'healthy' if ok else 'not healthy (' + why + ')'}",
                                                "check Settings > System; automation is paused"], facts), False
        if now - float(doc.get("rollback_at") or 0) < self.p.reboot_seconds:
            return None, True
        self._os_clear()
        return Outcome(rid, FAILED_MANUAL, [f"the rollback to OS {doc['from']} did not restart the Pi within "
                                            f"{int(self.p.reboot_seconds // 60)} minutes",
                                            "check Settings > System; automation is paused"],
                       {"backup": doc.get("backup")}), False

    def _quarantine(self, doc: dict) -> None:
        mem = self._mem()
        mem["quarantine"][f"os@{doc['to']}"] = True
        self._save(mem)

    def _os_after_boot(self, doc: dict, boot: str, st: OsState, planned: bool) -> Outcome | None:
        rid = doc["request_id"]
        how = "the Pi restarted as you approved" if planned else \
            "the Pi restarted without this App asking (a power cut or a manual restart)"
        if st.pending == doc["to"] and st.running == doc["from"]:
            self._os_save({**doc, "stage": "OS_STAGED", "boot": boot})   # restarted, the update still waits
            return None
        ok, why = self._core_health(str(doc.get("core")), doc.get("baseline_unhealthy") or [])
        facts = {"backup": doc.get("backup"), "os_now": st.running, "core_health": why, "planned": planned}
        if st.running == doc["to"]:
            if ok:
                self._os_clear()
                self.j.audit(rid, "SYSTEM_HEALTHY", kind="os", to=doc["to"])
                self._done(doc)
                return Outcome(rid, DONE, [f"updated Home Assistant OS {doc['from']} -> {doc['to']}; {how} and "
                                           "Core is healthy"], facts)
            doc = {**doc, "stage": "OS_ROLLBACK_OFFER", "boot": boot, "failure": why}
            self._os_save(doc)
            self.j.audit(rid, "OS_UNHEALTHY", reason=why)
            return self._os_rollback_ask(doc, st)
        self._os_clear()
        if st.running == doc["from"]:
            self._quarantine(doc)
            if ok:
                return Outcome(rid, ROLLED_BACK, [FELL_BACK, f"the Pi runs OS {doc['from']} again and Core is "
                                                             "healthy", f"{doc['to']} will not be offered again"],
                               facts)
            return Outcome(rid, FAILED_MANUAL, [FELL_BACK, f"Core is not healthy ({why}); automation is paused"],
                           facts)
        return Outcome(rid, FAILED_MANUAL, [f"after the OS update the Pi runs OS {st.running}, neither "
                                            f"{doc['from']} nor {doc['to']}; automation is paused"], facts)

    def _due(self, doc: dict, field_name: str) -> bool:
        asked = doc.get(field_name)
        return not asked or time.time() - float(asked) >= self.p.reask_hours * 3600

    def _os_activate_ask(self, doc: dict) -> Outcome | None:
        """The one question before this App restarts the Pi (owner pop-up 2026-10-11 "Ask me, then reboot")."""
        rid, to, frm = doc["request_id"], doc["to"], doc["from"]
        if doc.get("activation_declined") or not (self._due(doc, "activate_asked_at")
                                                  or approval.decided("OSBOOT", rid)):
            return None
        doc["activate_asked_at"] = time.time()
        self._os_save(doc)
        lines = [f"Home Assistant OS {to} is installed and waits for a restart.",
                 "Restart the Pi now to finish it? Home Assistant is down for about 2 to 5 minutes.",
                 "Until then, any restart or power cut switches to the new OS.",
                 f"After the restart: health check; if Home Assistant is not healthy, your phone offers a one-tap "
                 f"rollback to OS {frm}.", f"Request: {rid}"]
        self.j.audit(rid, "APPROVAL_REQUESTED", job="OS_ACTIVATE")
        decision = approval.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage="OSBOOT",
                                title="Maintenance: restart to finish the OS update?", message="\n".join(lines),
                                timeout=self.s.approval_timeout, require_auth=self.s.require_auth,
                                board=self.s.board, open_url=self.s.open_url,
                                should_stop=getattr(self.s, "should_stop", None))
        self.j.audit(rid, "APPROVAL_" + decision.outcome, channel=decision.channel, job="OS_ACTIVATE")
        if decision.outcome == approval.TIMEOUT:
            missed_note(self.ha, self.s.notify_service, f"OS {to} (the restart that finishes it)",
                        float(doc["activate_asked_at"]) + self.p.reask_hours * 3600,
                        url=getattr(self.s, "open_url", None))
            return None
        if decision.outcome != approval.APPROVE:
            self._os_save({**doc, "activation_declined": True})
            return Outcome(rid, REJECTED, [f"you chose not to restart now; OS {to} stays installed and starts at the "
                                           "next restart (a power cut too); this App does not ask again"],
                           {"backup": doc.get("backup")})
        try:
            with self.ha.os_activation_target("reboot", to):
                ok, why = self.ha.core_config_check()
                if not ok:
                    return Outcome(rid, FAILED, [f"not restarted: {why}; fix the configuration first (Settings > "
                                                 "System > Logs); your phone asks again later"],
                                   {"backup": doc.get("backup")})
                self._os_save({**doc, "stage": "OS_REBOOTING", "rebooting_at": time.time()})
                self.j.audit(rid, "OS_REBOOTING", to=to)    # recorded before the call: the host goes down in it
                try:
                    self.ha.reboot_host()
                except HAError as err:
                    self._os_save({**doc, "stage": "OS_STAGED"})
                    return Outcome(rid, FAILED, [f"the Supervisor refused the restart ({err.code}); OS {to} still "
                                                 "waits; your phone asks again later"], {"backup": doc.get("backup")})
                except net.NetError as err:              # the connection may drop as the host goes down
                    self.j.audit(rid, "REBOOT_CALL_ERROR", error=net.redact(str(err))[:200])
        except ForbiddenCall as err:
            return Outcome(rid, REFUSED, [f"not allowed: {err}"])
        return None

    def _os_rollback_ask(self, doc: dict, st: OsState) -> Outcome | None:
        rid, to, frm = doc["request_id"], doc["to"], doc["from"]
        slot = next((name for name, ver in sorted(st.slots.items()) if ver == frm and name != st.boot), None)
        if slot is None:
            self._os_clear()
            self._quarantine(doc)
            return Outcome(rid, FAILED_MANUAL, [f"Home Assistant is not healthy on OS {to} ({doc.get('failure')}) and "
                                                f"OS {frm} is not in the other slot, so there is no rollback",
                                                "automation is paused"], {"backup": doc.get("backup")})
        if not (self._due(doc, "rollback_asked_at") or approval.decided("OSBACK", doc.get("request_id", ""))):
            return None
        doc["rollback_asked_at"] = time.time()
        self._os_save(doc)
        lines = [f"After the update to OS {to}, Home Assistant is not healthy: {doc.get('failure')}.",
                 f"Roll back to OS {frm}? The Pi restarts into the previous OS (about 2 to 5 minutes).",
                 f"Reject keeps OS {to}.", f"Request: {rid}"]
        self.j.audit(rid, "APPROVAL_REQUESTED", job="OS_ROLLBACK")
        decision = approval.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage="OSBACK",
                                title="Maintenance: roll back the OS?", message="\n".join(lines),
                                timeout=self.s.approval_timeout, require_auth=self.s.require_auth,
                                board=self.s.board, open_url=self.s.open_url,
                                should_stop=getattr(self.s, "should_stop", None), urgent=True)   # 0.9.64
        self.j.audit(rid, "APPROVAL_" + decision.outcome, channel=decision.channel, job="OS_ROLLBACK")
        if decision.outcome == approval.TIMEOUT:
            return None
        if decision.outcome != approval.APPROVE:
            self._os_clear()
            self._quarantine(doc)
            return Outcome(rid, FAILED, [f"you chose to keep OS {to} although Home Assistant is not healthy "
                                         f"({doc.get('failure')})"], {"backup": doc.get("backup")})
        try:
            with self.ha.os_activation_target("boot_slot", frm, slot):
                self._os_save({**doc, "stage": "OS_ROLLING_BACK", "rollback_at": time.time(), "rollback_slot": slot})
                self.j.audit(rid, "OS_ROLLING_BACK", slot=slot, to=frm)
                try:
                    self.ha.set_os_boot_slot(slot)
                except HAError as err:
                    self._os_save({**doc, "stage": "OS_ROLLBACK_OFFER"})
                    return Outcome(rid, FAILED, [f"the Supervisor refused the rollback ({err.code}); your phone "
                                                 "asks again later"], {"backup": doc.get("backup")})
                except net.NetError as err:
                    self.j.audit(rid, "REBOOT_CALL_ERROR", error=net.redact(str(err))[:200])
        except ForbiddenCall as err:
            return Outcome(rid, REFUSED, [f"not allowed: {err}"])
        return None

    def findings(self) -> list[I.Finding]:
        """0.8.3: an OS update that is installed but not running yet (any origin). On a Pi 4 any restart or power
        cut switches to it, so the owner should know it is there."""
        st = self.ha.os_state()
        if not st.pending:
            return []
        doc = self._os_load()
        mine = doc.get("to") == st.pending and doc.get("stage") == "OS_STAGED" and not doc.get("activation_declined")
        return [I.Finding(f"os:pending:{st.pending}", "os_pending", I.WARNING,
                          f"Home Assistant OS {st.pending} is installed and waits for a restart",
                          steps=("Until then, any restart or power cut switches to it.",
                                 "Your phone asks before this App restarts the Pi." if mine else
                                 "Restart when it suits you: Settings > System > Repairs (Reboot required)."),
                          facts={"running": st.running, "pending": st.pending})]

    # -- recovery after a restart ---------------------------------------------------------------
    def recover(self, txn: dict) -> Outcome | None:
        stage = txn.get("stage")
        rid = str(txn.get("request_id", "unknown"))
        try:
            if stage in ("BACKING_UP", "BACKED_UP"):
                self.j.clear_txn()
                return Outcome(rid, FAILED, ["the App restarted before the update; nothing was updated"])
            if txn.get("system") == "os" and stage in ("OS_INSTALLING", "OS_UPDATING"):   # OS_UPDATING: 0.6.0-0.8.2
                return self._os_progress(txn)
            if stage == "UPDATING" and txn.get("system") == "core":
                return self._verify_core(txn)
            if stage == "RESTORING" and txn.get("system") == "core":
                return self._verify_restore(txn)
        except (HAError, net.NetError) as err:
            return Outcome(rid, FAILED_MANUAL, [f"recovery read-back failed: {net.redact(str(err))[:200]}"])
        self.j.clear_txn()
        return Outcome(rid, FAILED_MANUAL, ["unknown journalled Core/OS stage"])
