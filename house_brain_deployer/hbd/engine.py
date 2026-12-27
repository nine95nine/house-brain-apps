"""Deployment transaction state machine.

Order (real mode):
  prepare (fetch/build/verify, no side effects)
  -> owner approval #1 (deploy)            no answer = reject
  -> re-verify snapshot, preconditions, strict baseline config check
  -> partial backup
  -> journaled file steps (retire -> replace -> create)
  -> strict config check (Supervisor errors + Core errors/warnings)
                                           fail -> undo files, no restart
  -> owner approval #2 (restart)           no answer = undo files, no restart
  -> preconditions again -> restart -> health (running, post-checks,
     unchanged entities, log scan)         fail -> undo files, check, restart
Every file step is journaled before it runs; recovery after a crash only
ever completes a rollback or finishes the health check, never moves forward
into new changes.
"""
from __future__ import annotations

import logging
import os
import secrets
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from . import approval, diagnose, http_cleanup, recipe, state_length, undo
from .fsops import FsError, Packages
from .github import GitHub
from .writer import WriterError
from .ha import HomeAssistant
from .journal import Journal
from .manifest import Manifest, StateCheck
from .policy import DEFAULT_SENSITIVE_PATTERNS, PolicyError, basename, scan_package
from .web import ApprovalBoard

LOG = logging.getLogger("hbd")

# Terminal outcomes
SUCCEEDED = "SUCCEEDED"
DRY_RUN_OK = "DRY_RUN_OK"
DRY_RUN_BLOCKED = "DRY_RUN_BLOCKED"
ALREADY_APPLIED = "ALREADY_APPLIED"
REFUSED = "REFUSED"
REJECTED = "REJECTED"
TIMED_OUT = "TIMED_OUT"
ABORTED = "ABORTED"  # nothing changed
ROLLED_BACK = "ROLLED_BACK"  # files restored, no restart was needed
ROLLED_BACK_RESTARTED = "ROLLED_BACK_RESTARTED"  # files restored + restart
FAILED_MANUAL = "FAILED_MANUAL"  # could not prove a safe state; owner must look


class Stopping(Exception):
    """0.3.5 (P3): the App was asked to stop while waiting. The journal is left exactly as it is; the next
    start's recovery decides (it only rolls back or finishes the health check). Never a forward step."""

# 0.3.62 (MB-HOME-22, owner "Build both" 2026-12-20): Home Assistant's own read-only template sensor from
# /config/packages/spa_session_helpers.yaml. It is on while a managed spa session runs and in the weekend spa
# window. A Core restart then makes the spa fail-safe send All Off (it ended the 2026-12-19 spa hour 25 minutes
# early). Only an exact "on" holds a restart: missing, unknown or unavailable never blocks one.
RESTART_HOLD_ENTITY = "binary_sensor.house_brain_restart_hold"
RESTART_HOLD_REASONS = ("spa session running", "weekend spa window")

NO_CHANGE_OUTCOMES = {DRY_RUN_OK, DRY_RUN_BLOCKED, ALREADY_APPLIED, REFUSED, REJECTED, TIMED_OUT, ABORTED}


@dataclass
class Timing:
    approval_timeout: float = 900.0
    restart_approval_timeout: float = 600.0
    precondition_wait: float = 900.0
    restart_hold_max: float = 5400.0     # 0.3.62: longest wait for the spa restart hold (a weekend spa hour)
    running_timeout: float = 900.0
    poll: float = 10.0
    settle_scale: float = 1.0


@dataclass
class Settings:
    notify_service: str
    owner_user_id: str
    dry_run: bool = True
    require_auth: bool = True
    sensitive_patterns: tuple[str, ...] = DEFAULT_SENSITIVE_PATTERNS
    timing: Timing = field(default_factory=Timing)
    board: ApprovalBoard | None = None
    open_url: str | None = None
    # 0.3.5 (P1/P3): who is running (one id per App start, the host's kernel boot id) and the stop flag
    should_stop: Callable[[], bool] | None = None
    run_id: str = ""
    boot_id: str | None = None
    started_at: float = 0.0


@dataclass
class Result:
    outcome: str
    reasons: list[str] = field(default_factory=list)
    facts: dict[str, Any] = field(default_factory=dict)
    # 0.3.11: the restart approval expired unanswered (not Reject) and the old files are back without a restart
    restart_timed_out: bool = False


class Refused(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code


@dataclass
class Prepared:
    manifest: Manifest
    contents: dict[str, bytes]  # target -> bytes
    flags: list[str]
    pre: dict[str, str | None]


def check_state(check: StateCheck, state: dict | None) -> bool:
    if state is None:
        return False
    if check.attribute:
        value = (state.get("attributes") or {}).get(check.attribute)
    else:
        value = state.get("state")
    if value is None:
        return False
    if check.number is not None:
        try:
            return abs(float(value) - check.number) < 1e-6
        except (TypeError, ValueError):
            return False
    text = str(value)
    if check.equals is not None:
        return text == check.equals
    return text in (check.one_of or ())


def describe(check: StateCheck) -> str:
    target = check.entity_id + (f"[{check.attribute}]" if check.attribute else "")
    if check.number is not None:
        return f"{target} == {check.number:g}"
    if check.equals is not None:
        return f"{target} == {check.equals}"
    return f"{target} in {list(check.one_of or ())}"


class Engine:
    def __init__(self, ha: HomeAssistant, gh: GitHub, packages: Packages, journal: Journal,
                 settings: Settings, sleep: Callable[[float], None] = time.sleep) -> None:
        self.ha = ha
        self.gh = gh
        self.pk = packages
        self.j = journal
        self.s = settings
        self.sleep = sleep
        self.notes: list[str] = []   # plain-English explanations added to the next result (0.3.1)
        self.check_time: dict | None = None   # 0.3.69 (MB-FABRIC-57): the last request's 255 check time

    def _check_stop(self, where: str) -> None:
        if self.s.should_stop is not None and self.s.should_stop():
            raise Stopping(where)

    # ------------------------------------------------------------------ prepare
    def prepare(self, m: Manifest) -> Prepared:
        self.check_time = None   # 0.3.69: set only when this request's 255 check ran
        if m.http_operation == "remove":
            try:
                data, facts = http_cleanup.inspect(self.ha, self.pk)
            except http_cleanup.CleanupError as err:
                raise Refused(str(err)) from None
            except Exception as err:  # noqa: BLE001 - never return raw configuration or transport content
                raise Refused("HTTP_INSPECTION_UNAVAILABLE:" + type(err).__name__) from None
            op = m.files[0]
            if (facts["expect_current_sha256"] != op.expect_current_sha256
                    or facts["candidate_sha256"] != op.sha256
                    or facts["stable_http_sha256"] != m.stable_http_sha256):
                raise Refused("HTTP_INSPECTION_CHANGED")
            return Prepared(m, {op.target: data}, ["Only obsolete HTTP YAML removed; confirmed UI settings unchanged"],
                            self.pk.snapshot(m.touched_paths()))
        if m.tidy_operation:
            # 0.3.24: fixed literal rename (package_tidy). No GitHub source, no new bytes, nothing to scan.
            self.pk.check_root()
            return Prepared(m, {}, [], self.pk.snapshot(m.touched_paths()))
        if not self.gh.is_ancestor(m.source_commit, m.source_ref):
            raise Refused("SOURCE_NOT_ON_REF")
        contents: dict[str, bytes] = {}
        flags: list[str] = []
        for op in m.files:
            if op.source.kind == "blob":
                data = self.gh.read_file(op.source.path, m.source_commit)
                if recipe.sha256(data) != op.sha256:
                    raise Refused("SHA_MISMATCH", basename(op.target))
            else:
                recipe_bytes = self.gh.read_file(op.source.path, m.source_commit)
                baseline = self.gh.read_file(op.source.baseline or "", m.source_commit)
                try:
                    data = recipe.build(recipe_bytes, baseline, op.source.baseline or "", op.sha256)
                except recipe.RecipeError as err:
                    raise Refused(err.code, basename(op.target)) from None
            errors, file_flags = scan_package(data, self.s.sensitive_patterns)
            if errors:
                raise Refused("CONTENT_POLICY", f"{basename(op.target)}: {', '.join(errors[:5])}")
            flags.extend(f"{basename(op.target)} {f}" for f in file_flags)
            contents[op.target] = data
        # 0.3.64 (MB-FABRIC-32): a package whose state text can pass Home Assistant's 255 characters (and is not on
        # the known list) is refused here, before any ask or write. Fails closed; Undo is never checked.
        skip = {basename(op.target) for op in m.files} | {basename(r.path) for r in m.retire}
        if contents:
            # 0.3.69 (MB-FABRIC-57): the check's own time, one audit event per package request (pass or refusal),
            # one log line and the result's Facts. Numbers and a result code only, never file names or text.
            out, refusal, timing = state_length.measured({basename(t): d for t, d in contents.items()},
                                                         self.pk.root, skip)
            self.check_time = timing
            self.j.audit(m.request_id, "STATE_LENGTH_CHECKED", **timing)
            LOG.info("255 check: %s %s ms, %s live files read (%s not read), %s entities judged%s", timing["result"],
                     timing["elapsed_ms"], timing["live_files_read"], timing["live_files_unread"],
                     timing["entities_judged"], ", libraries loaded" if timing["loaded_checker"] else "")
            if refusal is not None:
                raise Refused(refusal.code, refusal.detail) from None
            flags.extend(out.flags)
        self.pk.check_root()
        pre = self.pk.snapshot(m.touched_paths())
        return Prepared(m, contents, flags, pre)

    def _applied(self, p: Prepared) -> bool:
        m = p.manifest
        for op in m.files:
            if p.pre[op.target] != op.sha256:
                return False
            if op.backup_as is not None and p.pre[op.backup_as] is None:
                return False
        for rop in m.retire:
            if p.pre[rop.path] is not None or p.pre[rop.rename_to] is None:
                return False
        return True

    def _state_problems(self, p: Prepared) -> list[str]:
        m, pre = p.manifest, p.pre
        problems: list[str] = []
        for op in m.files:
            name = basename(op.target)
            if op.mode == "create" and pre[op.target] is not None:
                problems.append(f"{name} already exists")
            if op.mode == "replace" and op.backup_as is not None:
                current = pre[op.target]
                if current is None:
                    problems.append(f"{name} missing")
                elif op.expect_current_sha256 and current != op.expect_current_sha256:
                    problems.append(f"{name} live hash {current[:12]} != expected "
                                    f"{op.expect_current_sha256[:12]}")
                if pre[op.backup_as] is not None:
                    problems.append(f"{basename(op.backup_as)} already exists")
        for rop in m.retire:
            name = basename(rop.path)
            current = pre[rop.path]
            if current is None:
                problems.append(f"{name} missing")
            elif rop.expect_current_sha256 and current != rop.expect_current_sha256:
                problems.append(f"{name} live hash {current[:12]} != expected "
                                f"{rop.expect_current_sha256[:12]}")
            if pre[rop.rename_to] is not None:
                problems.append(f"{basename(rop.rename_to)} already exists")
        return problems

    def plan_steps(self, p: Prepared) -> list[dict]:
        m = p.manifest
        steps: list[dict] = []
        for rop in m.retire:
            sha = p.pre[rop.path]
            steps.append({"op": "link", "src": rop.path, "dst": rop.rename_to, "sha": sha})
            steps.append({"op": "retire_unlink", "path": rop.path, "keep": rop.rename_to, "sha": sha})
        for index, op in enumerate(m.files):
            stage = self.pk.stage_path(m.request_id, index)
            steps.append({"op": "stage", "stage": stage, "sha": op.sha256, "target": op.target})
            if op.mode == "replace":
                old = p.pre[op.target]
                steps.append({"op": "link", "src": op.target, "dst": op.backup_as, "sha": old})
                steps.append({"op": "swap", "stage": stage, "target": op.target, "backup": op.backup_as,
                              "old": old, "sha": op.sha256})
            else:
                steps.append({"op": "create", "stage": stage, "target": op.target, "sha": op.sha256})
                steps.append({"op": "unstage", "stage": stage})
        return steps

    # --------------------------------------------------------------- file steps
    def _do(self, step: dict, contents: dict[str, bytes]) -> None:
        self.pk.check_writer()
        L = self.pk.local
        kind = step["op"]
        if kind == "link":
            if self.pk.file_sha(L(step["src"])) != step["sha"]:
                raise FsError("UNEXPECTED_CONTENT", basename(step["src"]))
            self.pk.link_noclobber(L(step["src"]), L(step["dst"]), expected_sha=step["sha"])
        elif kind == "retire_unlink":
            if self.pk.file_sha(L(step["keep"])) != step["sha"]:
                raise FsError("BACKUP_NOT_VERIFIED", basename(step["keep"]))
            self.pk.unlink_if(L(step["path"]), step["sha"])
        elif kind == "stage":
            self.pk.write_stage(step["stage"], contents[step["target"]], step["sha"])
            if step["target"] == http_cleanup.TARGET:
                fd = os.open(step["stage"], os.O_RDONLY | os.O_NOFOLLOW)
                try:
                    self.pk.check_writer()
                    os.fchmod(fd, stat.S_IMODE(os.stat(L(step["target"]), follow_symlinks=False).st_mode))
                    os.fsync(fd)
                finally:
                    os.close(fd)
        elif kind == "swap":
            if step["target"] == http_cleanup.TARGET and self.pk.file_sha(L(step["target"])) != step["old"]:
                raise FsError("HTTP_TARGET_CHANGED_BEFORE_SWAP")
            if self.pk.file_sha(L(step["backup"])) != step["old"]:
                raise FsError("BACKUP_NOT_VERIFIED", basename(step["backup"]))
            if self.pk.file_sha(step["stage"]) != step["sha"]:
                raise FsError("STAGE_HASH")
            self.pk.replace_with(step["stage"], L(step["target"]), expected_stage=step["sha"], expected_target=step["old"])
        elif kind == "create":
            if self.pk.file_sha(step["stage"]) != step["sha"]:
                raise FsError("STAGE_HASH")
            self.pk.link_noclobber(step["stage"], L(step["target"]), expected_sha=step["sha"])
        elif kind == "unstage":
            self.pk.unlink_if(step["stage"], None)
        else:  # pragma: no cover - plan is internal
            raise FsError("UNKNOWN_STEP")

    def _undo(self, step: dict) -> None:
        """Idempotent inverse. Never removes the last copy of original bytes."""
        self.pk.check_writer()
        L = self.pk.local
        kind = step["op"]
        if kind == "link":
            src, dst = L(step["src"]), L(step["dst"])
            if self.pk.file_sha(dst) == step["sha"] and self.pk.file_sha(src) == step["sha"]:
                self.pk.unlink_if(dst, step["sha"])
        elif kind == "retire_unlink":
            path, keep = L(step["path"]), L(step["keep"])
            if self.pk.file_sha(path) is None:
                if self.pk.file_sha(keep) != step["sha"]:
                    raise FsError("CANNOT_RESTORE", basename(step["path"]))
                self.pk.link_noclobber(keep, path, expected_sha=step["sha"])
        elif kind == "stage":
            self.pk.unlink_if(step["stage"], None)
        elif kind == "swap":
            target, backup = L(step["target"]), L(step["backup"])
            current = self.pk.file_sha(target)
            if current == step["old"]:
                return
            if step["target"] == http_cleanup.TARGET and current != step["sha"]:
                raise FsError("HTTP_EXTERNAL_EDIT_PRESERVED")
            if self.pk.file_sha(backup) != step["old"]:
                raise FsError("CANNOT_RESTORE", basename(step["target"]))
            tmp = step["stage"] + ".restore"
            self.pk.unlink_if(tmp, None)
            self.pk.link_noclobber(backup, tmp, expected_sha=step["old"])
            self.pk.replace_with(tmp, target, expected_stage=step["old"], expected_target=current)
        elif kind == "create":
            self.pk.unlink_if(L(step["target"]), step["sha"])
        elif kind == "unstage":
            return

    def _apply(self, txn: dict, contents: dict[str, bytes]) -> None:
        for index, step in enumerate(txn["steps"]):
            if index < txn["done"]:
                continue
            txn["intent"] = index
            txn["applied_any"] = True
            self.j.save_txn(txn)
            self._do(step, contents)
            txn["done"] = index + 1
            self.j.save_txn(txn)

    def _undo_all(self, txn: dict) -> list[str]:
        last = max(txn.get("intent", -1), txn.get("done", 0) - 1)
        for index in range(last, -1, -1):
            self._undo(txn["steps"][index])
        for step in txn["steps"]:
            if step["op"] == "stage":
                self.pk.unlink_if(step["stage"], None)
                self.pk.unlink_if(step["stage"] + ".restore", None)
        txn["done"] = 0
        txn["intent"] = -1
        self.j.save_txn(txn)
        now = self.pk.snapshot(list(txn["pre"]))
        return [basename(p) for p, sha in txn["pre"].items() if now.get(p) != sha]

    # ----------------------------------------------------------------- checks
    def strict_config_check(self, http_only: bool = False) -> list[str]:
        problems: list[str] = []
        if not http_only:
            ok, detail = self.ha.supervisor_check()
            if not ok:
                problems.append(f"Supervisor check failed: {detail[:300]}")
        try:
            result, errors, warnings = self.ha.core_check()
            if result != "valid" or errors:
                problems.append("Core check errors (details retained in Home Assistant)" if http_only
                                else f"Core check errors: {str(errors)[:300]}")
            if warnings:
                problems.append("Core check warnings (details retained in Home Assistant)" if http_only
                                else f"Core check warnings: {str(warnings)[:300]}")
        except Exception as err:  # noqa: BLE001 - unknown check result is a failure
            problems.append(f"Core check unavailable: {type(err).__name__}")
        return problems

    def safe_state(self, entity_id: str) -> dict | None:
        try:
            return self.ha.get_state(entity_id)
        except Exception:  # noqa: BLE001 - unreadable (e.g. 502 while Core starts) == not satisfied
            return None

    def unmet(self, checks: tuple[StateCheck, ...]) -> list[str]:
        out = []
        for check in checks:
            state = self.safe_state(check.entity_id)
            if not check_state(check, state):
                out.append(describe(check))
        return out

    def wait_preconditions(self, m: Manifest) -> list[str]:
        deadline = time.monotonic() + self.s.timing.precondition_wait
        while True:
            self._check_stop("PRECONDITIONS")
            unmet = self.unmet(m.preconditions)
            if not unmet or time.monotonic() >= deadline:
                return unmet
            self.sleep(self.s.timing.poll)

    def wait_restart_hold(self, request_id: str) -> str | None:
        """0.3.62: wait while the House Brain Restart Hold is on, up to ``restart_hold_max``.

        Returns None when a restart may go ahead, else ``RESTART_HOLD_ACTIVE:<reason>``. Fail-open by design:
        only the exact state "on" holds, so a missing package, a Core start (502) or an unavailable template can
        never strand an install. The reason shown is one of two fixed phrases, never text from Home Assistant."""
        deadline = time.monotonic() + self.s.timing.restart_hold_max
        held = False
        while True:
            self._check_stop("RESTART_HOLD")
            state = self.safe_state(RESTART_HOLD_ENTITY)
            if not isinstance(state, dict) or state.get("state") != "on":
                if held:
                    self.j.audit(request_id, "RESTART_HOLD_CLEARED")
                return None
            attrs = state.get("attributes")
            raw = attrs.get("reason") if isinstance(attrs, dict) else None
            raw = raw.strip() if isinstance(raw, str) else None
            reason = raw if raw in RESTART_HOLD_REASONS else "hold on"
            if not held:
                held = True
                self.j.audit(request_id, "RESTART_HELD", reason=reason)
            if time.monotonic() >= deadline:
                self.j.audit(request_id, "RESTART_HOLD_GAVE_UP", reason=reason)
                return f"RESTART_HOLD_ACTIVE:{reason}"
            self.sleep(self.s.timing.poll)

    def capture_unchanged(self, m: Manifest) -> dict[str, str | None]:
        out: dict[str, str | None] = {}
        for entity in m.expect_unchanged:
            state = self.safe_state(entity)
            out[entity] = state.get("state") if state else None
        return out

    def health(self, txn: dict, m: Manifest) -> list[str]:
        t = self.s.timing
        running = self.ha.wait_running(t.running_timeout, t.poll, should_stop=self.s.should_stop)
        self._check_stop("HEALTH")
        if not running:
            return ["Home Assistant did not reach RUNNING"]
        if m.http_operation:
            try:
                if self.pk.file_sha(self.pk.local(http_cleanup.TARGET)) != m.files[0].sha256:
                    return ["HTTP_CANDIDATE_CHANGED_AFTER_RESTART"]
                if http_cleanup.fingerprint(http_cleanup.stable_configuration(self.ha)) != m.stable_http_sha256:
                    return ["HTTP_UI_SETTINGS_CHANGED_AFTER_RESTART"]
                if self.ha.http_repair_ids():
                    return ["HTTP_REPAIR_STILL_PRESENT_AFTER_RESTART"]
            except Exception as err:  # noqa: BLE001 - unreadable never passes
                return [f"HTTP_HEALTH_UNAVAILABLE:{type(err).__name__}"]
            return []
        deadline = time.monotonic() + m.settle_seconds * t.settle_scale
        while True:
            self._check_stop("HEALTH")
            problems = self.unmet(m.post_checks)
            for entity, before in txn["unchanged"].items():
                state = self.safe_state(entity)
                now = state.get("state") if state else None
                if now != before:
                    problems.append(f"{entity} changed {before} -> {now}")
            if not problems or time.monotonic() >= deadline:
                break
            self.sleep(t.poll)
        if problems:
            return problems
        return self.log_scan(m)

    def log_scan(self, m: Manifest) -> list[str]:
        if not m.log_tokens:
            return []
        try:
            sock = self.ha.ws()
            try:
                entries = self.ha_ws_system_log(sock)
            finally:
                sock.close()
        except Exception as err:  # noqa: BLE001 - an unreadable log is not a pass
            return [f"log scan unavailable: {type(err).__name__}"]
        hits = []
        for entry in entries:
            if not isinstance(entry, dict) or entry.get("level") not in m.log_fail_levels:
                continue
            message = entry.get("message")
            if isinstance(message, list):
                message = " ".join(str(x) for x in message)
            text = " ".join(str(x) for x in (entry.get("name"), message, entry.get("source"))).lower()
            if any(token in text for token in m.log_tokens):
                hits.append(f"log {entry.get('level')}: {str(entry.get('name'))[:60]}")
        return hits[:10]

    @staticmethod
    def ha_ws_system_log(sock) -> list:
        result = sock.command({"type": "system_log/list"})
        return result if isinstance(result, list) else []

    # --------------------------------------------------------------- messages
    def _summary(self, p: Prepared) -> str:
        m = p.manifest
        lines = [f"{m.request_id} from {m.requested_by} @ {m.source_commit[:8]}"]
        if m.reask_of:
            lines.append(f"ASKED AGAIN: {m.reask_of} expired unanswered; same files, same checks")
        for op in m.files:
            size = len(p.contents[op.target]) // 1024
            verb = "NEW" if op.mode == "create" else "REPLACE"
            lines.append(f"{verb} {basename(op.target)} ({size} KB, {op.sha256[:8]})")
            if op.backup_as:
                lines.append(f"  old -> {basename(op.backup_as)}")
        for rop in m.retire:
            lines.append(f"RETIRE {basename(rop.path)} -> {basename(rop.rename_to)}")
        if p.flags:
            lines.append("REVIEW: " + "; ".join(p.flags[:4]))
        lines.append(f'AI title: "{m.title}"')
        if m.summary:
            lines.append(f'AI summary: "{m.summary}"')
        return "\n".join(lines)

    # ------------------------------------------------------------------ owner undo (0.3.3)
    def run_undo(self, record: dict) -> Result:
        """Reverse one recorded install with bytes from its on-disk .bak copies (owner tap = approval)."""
        if self.s.dry_run:
            return Result(REFUSED, ["Undo is not available in practice mode (dry_run)"])
        try:
            m, sources = undo.build(record)
        except (undo.UndoError, PolicyError, KeyError, TypeError, ValueError) as err:
            return Result(REFUSED, [f"cannot build the undo: {err}"])
        self.j.audit(m.request_id, "RECEIVED", digest=m.digest, requested_by="owner", commit="local")
        contents: dict[str, bytes] = {}
        try:
            self.pk.check_root()
            for target, (src, sha) in sources.items():
                path = self.pk.local(src)
                if self.pk.file_sha(path) != sha:
                    return Result(REFUSED, [f"UNDO_SOURCE_CHANGED: {basename(src)} is no longer the saved copy"])
                data = self.pk.read_bytes(path)
                errors, _ = scan_package(data, self.s.sensitive_patterns)
                if errors:
                    return Result(REFUSED, [f"CONTENT_POLICY: {basename(src)}: {', '.join(errors[:5])}"])
                contents[target] = data
            pre = self.pk.snapshot(m.touched_paths())
        except FsError as err:
            return Result(REFUSED, [str(err)])
        p = Prepared(m, contents, [], pre)
        facts: dict[str, Any] = {"undo_of": record.get("request_id"),
                                 "live_sha256": {basename(k): v for k, v in pre.items()}}
        problems = self._state_problems(p)
        if problems:
            return Result(REFUSED, ["STATE_MISMATCH (files changed since that install): " + "; ".join(problems)],
                          facts)
        return self._real(p, facts, approved_by_tap=True)

    # ------------------------------------------------------------------ run
    def run(self, m: Manifest) -> Result:
        self.j.audit(m.request_id, "RECEIVED", digest=m.digest, requested_by=m.requested_by,
                     commit=m.source_commit)
        try:
            p = self.prepare(m)
        except (Refused, FsError) as err:
            # 0.3.69 (MB-FABRIC-57): a refusal after the 255 check still shows its time in the #561 Facts.
            return Result(REFUSED, [str(err)], {"state_length_check": self.check_time} if self.check_time else {})
        facts: dict[str, Any] = {
            "live_sha256": {basename(k): v for k, v in p.pre.items()},
            "flags": p.flags,
        }
        if self.check_time:
            facts["state_length_check"] = self.check_time
        if m.http_operation:
            facts["http_cleanup"] = True
            facts["stable_http_sha256"] = m.stable_http_sha256
        spaced = self.pk.space_named_files()
        if spaced:
            facts["space_named_files_in_packages"] = spaced[:10]
        if self._applied(p):
            return Result(ALREADY_APPLIED, [], facts)
        problems = self._state_problems(p)
        if problems:
            return Result(REFUSED, ["STATE_MISMATCH: " + "; ".join(problems)], facts)
        if self.s.dry_run:
            return self._dry_run(p, facts)
        return self._real(p, facts)

    def _ask(self, m: Manifest | str, stage: str, title: str, message: str, timeout: float) -> str:
        rid = m if isinstance(m, str) else m.request_id
        self.j.audit(rid, "APPROVAL_REQUESTED", stage=stage)
        # 0.3.20 (owner pop-up 2026-10-12): one line per ask and per answer, so the time a prompt went out is
        # readable through the Maintenance log window. Request id and stage only; never the message text.
        LOG.info("approval asked: %s stage=%s expires in %s min", rid, stage, max(1, round(timeout / 60)))
        decision = approval.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage=stage,
                                title=title, message=message, timeout=timeout,
                                require_auth=self.s.require_auth, board=self.s.board,
                                open_url=self.s.open_url, should_stop=self.s.should_stop)
        LOG.info("approval answered: %s stage=%s outcome=%s channel=%s", rid, stage, decision.outcome,
                 decision.channel or "-")
        if decision.outcome == approval.STOPPED:
            self.j.audit(rid, "APPROVAL_STOPPED", stage=stage)
            raise Stopping(stage)
        self.j.audit(rid, "APPROVAL_DECISION", stage=stage, outcome=decision.outcome,
                     ignored_events=decision.ignored_events, detail=decision.detail,
                     channel=decision.channel)
        if decision.outcome == approval.UNAVAILABLE:
            self.notes.append(diagnose.approval_problem(decision.detail, self.s.notify_service))
        elif decision.outcome == approval.TIMEOUT:
            after = {"RESTART": "the new files were taken out again and the previous ones put back",
                     "ROLLBACK": "see the result below for what was done",
                     "LOOKUP": "nothing was read or changed"}.get(stage, "nothing was changed")
            if stage == "RESTART" and self._is_undo(rid):
                after = "the install you had before this Undo stays in place"
            self.notes.append(f"No answer to the {stage.lower()} approval before it expired. That counts as "
                              f"Reject: {after}.")
        return decision.outcome

    def _dry_run(self, p: Prepared, facts: dict) -> Result:
        m = p.manifest
        outcome = self._ask(m, "DRYRUN", "House Brain Deployer: DRY RUN (nothing will change)",
                            self._summary(p), self.s.timing.approval_timeout)
        if outcome != approval.APPROVE:
            return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome], facts)
        reasons = self.strict_config_check(bool(m.http_operation))
        unmet = self.unmet(m.preconditions)
        if unmet:
            reasons.append("preconditions not met now: " + "; ".join(unmet))
        try:
            info = self.ha.supervisor_info()
            facts["supervisor"] = {"version": info.get("supervisor"), "channel": info.get("channel")}
            facts["core_version"] = self.ha.core_info().get("version")
        except Exception as err:  # noqa: BLE001 - informational facts only
            facts["platform_info_error"] = type(err).__name__
        facts["would_do"] = [s["op"] + " " + basename(str(s.get("target") or s.get("dst") or s.get("path")
                                                          or s.get("stage") or "")) for s in self.plan_steps(p)]
        return Result(DRY_RUN_BLOCKED if reasons else DRY_RUN_OK, reasons, facts)

    def _real(self, p: Prepared, facts: dict, approved_by_tap: bool = False) -> Result:
        m, t = p.manifest, self.s.timing
        if approved_by_tap:
            # 0.3.3 Undo: the owner's authenticated single-use tap on the page is the deploy approval.
            outcome = approval.APPROVE
            self.j.audit(m.request_id, "DEPLOY_APPROVED_BY_OWNER_TAP")
        else:
            after = ("\nOnly a rename of a .bak file: no restart. Auto-rollback on failure." if m.tidy_operation
                     else "\nRestart needs a 2nd tap. Auto-rollback on failure.")
            outcome = self._ask(m, "DEPLOY", "House Brain Deployer: approve deploy?", self._summary(p) + after,
                                t.approval_timeout)
        if outcome != approval.APPROVE:
            return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome], facts)

        if self.pk.snapshot(list(p.pre)) != p.pre:
            return Result(ABORTED, ["files changed while waiting for approval"], facts)
        unmet = self.wait_preconditions(m)
        if unmet:
            return Result(ABORTED, ["preconditions not met: " + "; ".join(unmet)], facts)
        if not m.tidy_operation:
            # 0.3.62: nothing is written while a spa session (or the weekend spa window) holds restarts.
            held = self.wait_restart_hold(m.request_id)
            if held:
                return Result(ABORTED, [held, "no changes made; try again after the spa session"], facts)
        baseline = self.strict_config_check(bool(m.http_operation))
        if baseline:
            return Result(ABORTED, ["baseline config not clean (no changes made)"] + baseline, facts)
        if self.ha.core_state() != "RUNNING":
            return Result(ABORTED, ["Home Assistant not RUNNING"], facts)
        if m.http_operation:
            try:
                _, current = http_cleanup.inspect(self.ha, self.pk)
                if current["stable_http_sha256"] != m.stable_http_sha256:
                    return Result(ABORTED, ["HTTP_UI_CHANGED_DURING_APPROVAL"], facts)
            except Exception as err:  # noqa: BLE001
                return Result(ABORTED, [f"HTTP_PREFLIGHT:{type(err).__name__}"], facts)
        unchanged = self.capture_unchanged(m)
        unreadable = [e for e, v in unchanged.items() if v in (None, "unknown", "unavailable")]
        if unreadable:
            return Result(ABORTED, ["cannot read entities that must stay unchanged: " + ", ".join(unreadable)],
                          facts)

        backup_name = f"HBD {m.request_id} pre-deploy"
        try:
            before = {b.get("slug") for b in self.ha.backups()}
            self.pk.check_writer()
            self.ha.backup_partial(backup_name)
            new = [b for b in self.ha.backups()
                   if b.get("slug") not in before and b.get("name") == backup_name]
        except Exception as err:  # noqa: BLE001
            return Result(ABORTED, [f"backup failed: {type(err).__name__}: {str(err)[:120]}"], facts)
        if len(new) != 1:
            return Result(ABORTED, ["backup not found after creation"], facts)
        facts["backup_slug"] = new[0].get("slug")
        self.j.audit(m.request_id, "BACKUP_OK", slug=facts["backup_slug"])

        marker = secrets.token_hex(8)
        try:
            self.pk.check_writer()
            self.ha.set_marker(marker, m.request_id)
        except Exception as err:  # noqa: BLE001 - without the marker a Core restart could go unnoticed
            return Result(ABORTED, [f"cannot write status marker: {type(err).__name__}"], facts)
        txn = {
            "request_id": m.request_id, "digest": m.digest, "phase": "APPLYING",
            "steps": self.plan_steps(p), "done": 0, "intent": -1, "pre": p.pre,
            "unchanged": unchanged, "restarted": False, "marker": marker,
            "backup_slug": facts["backup_slug"], "facts": facts,
            # 0.3.5 (P1): which App run and which host boot opened this transaction
            "app_run": self.s.run_id, "boot_id": self.s.boot_id, "opened_at": time.time(),
        }
        self.j.save_txn(txn)
        try:
            self._apply(txn, p.contents)
        except Exception as err:  # noqa: BLE001
            return self._rollback_files(txn, [f"apply failed: {err}"])
        txn["post"] = self.pk.snapshot(list(p.pre))
        self.j.audit(m.request_id, "FILES_APPLIED")

        txn["phase"] = "CHECKING"
        self.j.save_txn(txn)
        problems = self.strict_config_check(bool(m.http_operation))
        if problems:
            return self._rollback_files(txn, ["config check failed"] + problems)
        if m.tidy_operation:
            return self._finish_tidy(txn, m)

        txn["phase"] = "AWAITING_RESTART"
        self.j.save_txn(txn)
        outcome = self._ask(m, "RESTART", self._restart_title(m.request_id), self._restart_text(m),
                            t.restart_approval_timeout)
        if outcome != approval.APPROVE:
            return self._restart_refused(txn, outcome, [])
        return self._restart_after_approval(txn, m)

    # 0.3.76 (MB-FABRIC-227): an Undo's restart question starts with "Undo" and names the install, so it can never be
    # taken for the restart of a new install.
    @staticmethod
    def _is_undo(request_id: str) -> bool:
        return str(request_id).endswith(undo.SUFFIX)

    @classmethod
    def _restart_title(cls, request_id: str) -> str:
        return "Undo: approve restart?" if cls._is_undo(request_id) else "House Brain Deployer: approve restart?"

    @classmethod
    def _restart_text(cls, m: Manifest, extra: str = "") -> str:
        if cls._is_undo(m.request_id):
            return (f"{m.title}\n{m.request_id}: the earlier files are back in place, config check clean.{extra}\n"
                    "Approve restarts Home Assistant now. Reject/no answer keeps the install you have now.")
        return (f"{m.request_id}: files installed, config check clean.{extra}\n"
                "Approve restarts Home Assistant now. Reject/no answer restores the old files.")

    def _finish_tidy(self, txn: dict, m: Manifest) -> Result:
        """0.3.24: a package tidy renames inert .bak files only, so it ends after the config check, with no
        restart ask and no restart. The old name must be gone and the new name must hold the old bytes."""
        post = self.pk.snapshot(list(txn["pre"]))
        if any(post.get(r.path) is not None or post.get(r.rename_to) != txn["pre"].get(r.path) for r in m.retire):
            return self._rollback_files(txn, ["TIDY_RESULT_NOT_VERIFIED"])
        txn["facts"]["post_sha256"] = {basename(k): v for k, v in post.items()}
        txn["facts"]["restart"] = "not needed (only a .bak file was renamed)"
        self._record_install(m, txn)
        self.pk.check_writer()
        self.j.clear_txn()
        return Result(SUCCEEDED, [], txn["facts"])

    def _restart_refused(self, txn: dict, outcome: str, reasons: list[str]) -> Result:
        result = self._rollback_files(txn, reasons + [f"restart not approved ({outcome})"])
        result.restart_timed_out = outcome == approval.TIMEOUT and result.outcome == ROLLED_BACK
        return result

    def _restart_after_approval(self, txn: dict, m: Manifest) -> Result:
        """The checks between the owner's restart Approve and the restart (0.3.15: shared with recovery)."""
        if self.pk.snapshot(list(txn["pre"])) != txn["post"]:
            return self._rollback_files(txn, ["files changed while waiting for restart approval"])
        unmet = self.wait_preconditions(m)
        if unmet:
            return self._rollback_files(txn, ["preconditions not met before restart: " + "; ".join(unmet)])
        held = self.wait_restart_hold(m.request_id)
        if held:
            # 0.3.62: a session started between the two taps. Never restart into it; old files go back.
            return self._rollback_files(txn, ["restart held: " + held])
        if m.http_operation:
            try:
                if http_cleanup.fingerprint(http_cleanup.stable_configuration(self.ha)) != m.stable_http_sha256:
                    return self._rollback_files(txn, ["HTTP_UI_CHANGED_BEFORE_RESTART"])
            except Exception as err:  # noqa: BLE001
                return self._rollback_files(txn, [f"HTTP_UI_UNAVAILABLE:{type(err).__name__}"])
        return self._restart_and_verify(txn, m)

    def _restart_and_verify(self, txn: dict, m: Manifest) -> Result:
        self.pk.check_writer()
        txn["phase"] = "RESTARTING"
        txn["restarted"] = True
        self.j.save_txn(txn)
        self.j.audit(m.request_id, "RESTART_REQUESTED")
        self.pk.check_writer()
        try:
            self.ha.restart()
        except Exception as err:  # noqa: BLE001 - health decides what actually happened
            self.j.audit(m.request_id, "RESTART_CALL_ERROR", error=type(err).__name__)
        txn["phase"] = "HEALTH"
        self.j.save_txn(txn)
        problems = self.health(txn, m)
        if problems:
            return self._rollback_restart(txn, m, ["health check failed"] + problems)
        txn["facts"]["post_sha256"] = {basename(k): v for k, v in self.pk.snapshot(list(txn["pre"])).items()}
        self._record_install(m, txn)
        self.pk.check_writer()
        self.j.clear_txn()
        return Result(SUCCEEDED, [], txn["facts"])

    def _record_install(self, m: Manifest, txn: dict) -> None:
        """0.3.3: remember what a successful install did, so the owner can undo it from the page."""
        self.pk.check_writer()
        if m.http_operation:
            # Generic package Undo must never reinsert ignored HTTP YAML. Crash/health rollback still works.
            self.j.audit(m.request_id, "HTTP_CLEANUP_ACCEPTED", candidate_sha256=m.files[0].sha256)
            return
        if m.tidy_operation:
            # The page's Undo only rebuilds <slug>.yaml installs; the renamed bytes stay in the new name.
            self.j.audit(m.request_id, "PACKAGE_TIDY_DONE", operation=m.tidy_operation)
            return
        try:
            undo.record_success(self.j, m, txn["pre"], self.pk.snapshot(list(txn["pre"])))
        except Exception as err:  # noqa: BLE001 - never turn a success into a failure; undo just won't be offered
            self.j.audit(m.request_id, "INSTALL_RECORD_FAILED", error=type(err).__name__)

    def _lease_lost(self, txn: dict, reasons: list[str]) -> Result | None:
        """D6(b), owner decision 2026-10-11 "Freeze, don't touch files": without the write lease no rollback runs.
        The transaction is left exactly as it was (intent preserved) and the result is FAILED_MANUAL."""
        from .migration.deployer_bound_files import BoundFileError
        from .migration.deployer_working_journal import WorkingError
        try:
            self.pk.check_writer()
        except (WriterError, WorkingError, BoundFileError) as err:
            # The selected Journal is also a write boundary. Reporting must not
            # audit/freeze through it after custody is lost, even on legacy I/O.
            return Result(FAILED_MANUAL, reasons + [
                f"write lease lost ({err}): no file was touched and nothing was rolled back; the install may be "
                "half-applied. The open transaction is kept. Stop the other House Brain writer, then restart the "
                "Deployer: it recovers this transaction under a fresh lease."], txn["facts"])
        return None

    def _rollback_files(self, txn: dict, reasons: list[str]) -> Result:
        lost = self._lease_lost(txn, reasons)
        if lost is not None:
            return lost
        txn["phase"] = "ROLLING_BACK"
        self.j.save_txn(txn)
        self.j.audit(txn["request_id"], "ROLLBACK_FILES", reasons=reasons[:3])
        try:
            diff = self._undo_all(txn)
        except Exception as err:  # noqa: BLE001
            return Result(FAILED_MANUAL, reasons + [f"rollback error: {err}"], txn["facts"])
        if diff:
            return Result(FAILED_MANUAL, reasons + ["not restored: " + ", ".join(diff)], txn["facts"])
        if txn.get("marker") and txn.get("applied_any") and self._core_restarted(txn):
            return self._finish_rollback_restart(txn, reasons)
        self.pk.check_writer()
        self.j.clear_txn()
        return Result(ROLLED_BACK, reasons, txn["facts"])

    def _core_restarted(self, txn: dict) -> bool:
        self.ha.wait_running(self.s.timing.running_timeout, self.s.timing.poll)
        return not self.ha.marker_present(txn["marker"])

    def _finish_rollback_restart(self, txn: dict, reasons: list[str]) -> Result:
        """Core restarted outside the Deployer while new files were in place.

        The old files are back on disk, but Home Assistant may be running the new
        ones. Restarting was never approved for this case, so ask the owner.
        """
        reasons = reasons + ["Home Assistant restarted during the deployment; old files restored on disk"]
        txn["phase"] = "AWAITING_ROLLBACK_RESTART"
        self.j.save_txn(txn)
        who = "Undo: " if self._is_undo(txn["request_id"]) else "House Brain Deployer: "
        outcome = self._ask(txn["request_id"], "ROLLBACK", who + "restart to finish rollback?",
                            f"{txn['request_id']}: Home Assistant restarted while new files were installed. "
                            "Old files are restored. Approve restarts Home Assistant on the old files.",
                            self.s.timing.restart_approval_timeout)
        if outcome != approval.APPROVE:
            return Result(FAILED_MANUAL, reasons + [f"rollback restart not approved ({outcome}); "
                                                    "Home Assistant may be running the new files until restarted"],
                          txn["facts"])
        ok, detail = self._rollback_check(txn)
        if not ok:
            return Result(FAILED_MANUAL, reasons + ["restored files fail the config check; not restarting",
                                                    detail[:200]], txn["facts"])
        txn["phase"] = "ROLLBACK_RESTARTING"
        txn["restarted"] = True
        self.j.save_txn(txn)
        self.pk.check_writer()
        try:
            self.ha.restart()
        except Exception as err:  # noqa: BLE001
            self.j.audit(txn["request_id"], "RESTART_CALL_ERROR", error=type(err).__name__)
        if not self.ha.wait_running(self.s.timing.running_timeout, self.s.timing.poll):
            return Result(FAILED_MANUAL, reasons + ["Home Assistant not RUNNING after rollback restart"],
                          txn["facts"])
        self.pk.check_writer()
        self.j.clear_txn()
        return Result(ROLLED_BACK_RESTARTED, reasons, txn["facts"])

    def _rollback_restart(self, txn: dict, m: Manifest | None, reasons: list[str]) -> Result:
        lost = self._lease_lost(txn, reasons)
        if lost is not None:
            return lost
        txn["phase"] = "ROLLING_BACK"
        self.j.save_txn(txn)
        self.j.audit(txn["request_id"], "ROLLBACK_RESTART", reasons=reasons[:3])
        try:
            diff = self._undo_all(txn)
        except Exception as err:  # noqa: BLE001
            return Result(FAILED_MANUAL, reasons + [f"rollback error: {err}"], txn["facts"])
        if diff:
            return Result(FAILED_MANUAL, reasons + ["not restored: " + ", ".join(diff)], txn["facts"])
        ok, detail = self._rollback_check(txn)
        if not ok:
            return Result(FAILED_MANUAL, reasons + ["restored files fail the config check; not restarting",
                                                    detail[:200]], txn["facts"])
        txn["phase"] = "ROLLBACK_RESTARTING"
        self.j.save_txn(txn)
        self.pk.check_writer()
        try:
            self.ha.restart()
        except Exception as err:  # noqa: BLE001
            self.j.audit(txn["request_id"], "RESTART_CALL_ERROR", error=type(err).__name__)
        if not self.ha.wait_running(self.s.timing.running_timeout, self.s.timing.poll):
            return Result(FAILED_MANUAL, reasons + ["Home Assistant not RUNNING after rollback restart"],
                          txn["facts"])
        self.pk.check_writer()
        self.j.clear_txn()
        return Result(ROLLED_BACK_RESTARTED, reasons, txn["facts"])

    def _rollback_check(self, txn: dict) -> tuple[bool, str]:
        if txn.get("facts", {}).get("http_cleanup"):
            problems = self.strict_config_check(http_only=True)
            return not problems, "; ".join(problems)
        return self.ha.supervisor_check()

    # ---------------------------------------------------------------- recovery
    def recover(self, manifest_for: Callable[[str], Manifest | None]) -> tuple[str, Result] | None:
        txn = self.j.load_txn()
        if not txn:
            return None
        rid = txn["request_id"]
        phase = txn.get("phase")
        cause, details = self.interruption(txn)
        self.j.audit(rid, "RECOVERY", phase=phase, cause=cause)
        txn.setdefault("facts", {})["recovery"] = details
        note = f"interruption: {cause} during {phase}"
        if phase in ("RESTARTING", "HEALTH"):
            m = manifest_for(rid)
            if phase == "RESTARTING" and txn.get("marker") and not self._core_restarted(txn):
                return rid, self._recover_unsent_restart(txn, m, note)
            if m is None or m.digest != txn["digest"]:
                return rid, self._rollback_restart(txn, None, ["recovered after crash; manifest unavailable", note])
            txn["phase"] = "HEALTH"
            self.j.save_txn(txn)
            problems = self.health(txn, m)
            if problems:
                return rid, self._rollback_restart(txn, m, ["recovered after crash; health failed", note] + problems)
            self._record_install(m, txn)
            self.pk.check_writer()
            self.j.clear_txn()
            return rid, Result(SUCCEEDED, ["completed after recovery", note], txn.get("facts", {}))
        if phase in ("ROLLING_BACK", "ROLLBACK_RESTARTING") and txn.get("restarted"):
            return rid, self._rollback_restart(txn, None, ["recovered after crash during rollback", note])
        return rid, self._rollback_files(txn, [f"recovered after crash in {phase}", note])

    def _recover_unsent_restart(self, txn: dict, m: Manifest | None, note: str) -> Result:
        """0.3.15 (owner pop-up 2026-10-11 "Ask restart again"): the App stopped after journaling RESTARTING but
        before Core was restarted (its marker is still there). Health checks would only see the old configuration,
        so never record success here: ask for the restart again. Approve runs the normal pre-restart checks and
        restart; Reject or no answer restores the old files (no answer stays re-askable, as in 0.3.11)."""
        rid = txn["request_id"]
        txn["phase"] = "AWAITING_RESTART"   # a crash during this ask rolls back, like any restart wait
        txn["restarted"] = False
        self.j.save_txn(txn)
        self.j.audit(rid, "RESTART_NOT_SENT")
        reasons = ["recovered after crash: Home Assistant was not restarted", note]
        if m is None or m.digest != txn["digest"]:
            return self._rollback_files(txn, reasons + ["manifest unavailable"])
        outcome = self._ask(m, "RESTART", self._restart_title(rid), self._restart_text(m, " The Deployer stopped "
                            "before it could restart Home Assistant."),
                            self.s.timing.restart_approval_timeout)
        if outcome != approval.APPROVE:
            return self._restart_refused(txn, outcome, reasons)
        return self._restart_after_approval(txn, m)

    def interruption(self, txn: dict) -> tuple[str, dict]:
        """0.3.5 (P1/P5): why a transaction was left open, from the journal and the audit trail only."""
        rid = txn["request_id"]
        run = txn.get("app_run")
        events = [e for e in self.j.audit_events() if e.get("run") == run] if run else []
        stop = next((e for e in reversed(events) if e.get("event") == "STOP_REQUESTED"), None)
        error = next((e for e in reversed(events) if e.get("event") == "TXN_EXCEPTION"
                      and e.get("request_id") == rid), None)
        if not run:
            cause = "unknown (opened by an older Deployer version)"
        elif run == self.s.run_id:
            cause = f"internal error {error.get('type') if error else 'unknown'} (the App kept running)"
        elif txn.get("boot_id") and self.s.boot_id and txn["boot_id"] != self.s.boot_id:
            cause = "the host rebooted"
        elif stop is not None:
            cause = "the App was stopped (App update, options save or restart)"
        else:
            cause = "the App ended without a stop signal (killed or crashed)"
        saved = txn.get("saved_at")
        marker = txn.get("marker")
        details = {
            "phase": txn.get("phase"),
            "cause": cause,
            "journal_age_seconds": int(time.time() - saved) if isinstance(saved, (int, float)) else None,
            "core_restarted": (not self.ha.marker_present(marker)) if marker else None,
            "stop_requested_at": stop.get("ts") if stop else None,
            "app_started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.s.started_at))
            if self.s.started_at else None,
        }
        return cause, details
