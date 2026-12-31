"""Fake-HA-qualified Dashboard D5 transaction runner (wired into main since 0.3.50; replace/transplant 0.3.52).

It reuses Deployer's authenticated owner _ask, partial backup, dashboard
read/save, and Undo custody; it never accepts a model's claim as a
substitute for the authenticated DEPLOY approval.  The dispatcher must
later surround this with the existing shared writer lease and the
startup-history/ledger compatibility guards before release.

The create path is fail-closed and deletes only the exact newly created
id if its config write/readback fails; it never deletes a preexisting
dashboard, changes a YAML-mode dashboard, or restarts Home Assistant.
"""
from __future__ import annotations

from . import approval, dashboard_d5, dashboard_d5_owned, dashboard_d5_recovery, dashboards
from .engine import Result, REJECTED, TIMED_OUT, FAILED_MANUAL
from .companion_setup import CONTROL_FEATURE
from .ha import DELL_PIPELINE, RE_CONVERSATION_ENTITY, HAError, dashboard_storage_id_matches

PATCHED = "D5_DASHBOARD_PATCHED"
CREATED = "D5_DASHBOARD_CREATED"
REPLACED = dashboard_d5_owned.REPLACED          # 0.3.52
TRANSPLANTED = dashboard_d5_owned.TRANSPLANTED  # 0.3.52
PROMOTED = dashboard_d5_owned.PROMOTED          # 0.3.53
ADOPTED = dashboard_d5_owned.ADOPTED            # 0.3.53
DONE = {"patch": PATCHED, "replace": REPLACED, "transplant": TRANSPLANTED, "promote": PROMOTED}
APPROVAL_MESSAGE_LIMIT = 900   # approval.ask shows at most 900 characters; a cut list is never shown
FAILED = "D5_DASHBOARD_FAILED"
ROLLBACK_FAILED = "D5_DASHBOARD_MANUAL_RECOVERY"


# Checked against seven public Home Assistant Core tags (2026.11.2 added
# 2026-11-22: the owner's installed Core; its lovelace dashboard/const/websocket
# and helpers/collection blobs equal 2026.11.1's. 0.3.57, 2026-12-13: 2026.11.3,
# the owner's installed Core, has a lovelace + hassio tree identical to
# 2026.11.2's; 2026.12.2, the approved 2026-12-19 batch, keeps the D5 files
# dashboard.py, websocket.py and helpers/collection.py unchanged, and its
# lovelace/const.py change only adds a LovelaceService enum. 0.3.60,
# 2026-12-20, MB-HOME-34: 2026.12.3 keeps all four D5 files and the whole
# lovelace tree and helpers/collection.py byte-identical to 2026.12.2; its only
# hassio change is the Supervisor update entity, which D5 never calls. 0.3.78,
# 2026-12-30, MB-HOME-29: 2026.12.4, compared directly with 2026.12.2, keeps
# the same four D5 files, the whole lovelace tree, helpers/collection.py and
# hassio/services.py byte-identical; its only hassio change is that same
# Supervisor update entity). Runtime Core must match an examined tag exactly;
# an unknown version is a no-write HOLD, never an assumption that a newer or
# older API remains compatible.
QUALIFIED_CORE_VERSIONS = frozenset({
    "2026.8.3", "2026.9.2", "2026.10.1", "2026.11.1", "2026.11.2",
    "2026.11.3", "2026.12.2", "2026.12.3", "2026.12.4",
})


def _qualified_core(ha) -> None:
    """Preflight existing Supervisor GET /core/info; no extra authority."""
    try:
        info = ha.core_info()
        ver = info.get("version") if type(info) is dict else None
    except Exception as err:  # noqa: BLE001 - no runtime detail leaves device
        raise dashboard_d5.D5Refused("HA_CORE_VERSION_UNAVAILABLE") from err
    if type(ver) is not str or ver not in QUALIFIED_CORE_VERSIONS:
        raise dashboard_d5.D5Refused("HA_CORE_VERSION_NOT_QUALIFIED")


def _existing(ha, path: str):
    """Read raw storage registry rows; legacy list_dashboards intentionally removes IDs.

    A rollback MUST prove exact ID and URL ownership from fresh Core data.
    No registry contents are reported to the caller or leaked into audit.
    """
    rows = ha.ws_once({"type": "lovelace/dashboards/list"}, timeout=30)
    if type(rows) is not list or len(rows) > dashboards.MAX_DASHBOARDS:
        raise dashboard_d5.D5Refused("DASHBOARD_LIST_UNVERIFIED")
    found = []
    for row in rows:
        if type(row) is not dict:
            raise dashboard_d5.D5Refused("DASHBOARD_LIST_UNVERIFIED")
        url = row.get("url_path")
        if url is not None and type(url) is not str:
            raise dashboard_d5.D5Refused("DASHBOARD_LIST_UNVERIFIED")
        if url == path:
            found.append(row)
    if len(found) > 1:
        raise dashboard_d5.D5Refused("DASHBOARD_DUPLICATE")
    return found[0] if found else None


def _preview_live(engine, req, owned_sha=None, source_owned_sha=None):
    """Read live state and recompute the exact candidate. Returns (before, candidate, source)."""
    current = _existing(engine.ha, req.dashboard)
    if req.kind in dashboard_d5.REWRITE_KINDS or req.kind == "adopt":
        if current is None or current.get("mode") != "storage":
            raise dashboard_d5.D5Refused("STORAGE_DASHBOARD_REQUIRED")
        if req.kind in dashboard_d5.OWNED_KINDS:
            # 0.3.52: only a dashboard D5 itself created, still exactly as D5 last wrote it.
            if owned_sha is None:
                raise dashboard_d5.D5Refused("NOT_D5_OWNED")
            if req.kind == "adopt":
                # 0.3.53: adopt is only for a D5 address whose live config is NOT what D5 last wrote.
                if owned_sha == req.expect_config_sha256:
                    raise dashboard_d5.D5Refused("ADOPT_ALREADY_OWNED")
            elif owned_sha != req.expect_config_sha256:
                raise dashboard_d5.D5Refused("PROVENANCE_HASH_MISMATCH")
        before = dashboards.read_config(engine.ha, req.dashboard)
        source = None
        if req.kind in ("transplant", "promote"):
            row = _existing(engine.ha, req.source_dashboard)
            if row is None:
                raise dashboard_d5.D5Refused("SOURCE_DASHBOARD_MISSING")
            if req.kind == "promote":
                # 0.3.53: the source must be D5-owned too, and still exactly as D5 last wrote it.
                if row.get("mode") != "storage":
                    raise dashboard_d5.D5Refused("SOURCE_NOT_STORAGE")
                if source_owned_sha is None:
                    raise dashboard_d5.D5Refused("SOURCE_NOT_D5_OWNED")
                if source_owned_sha != req.expect_source_config_sha256:
                    raise dashboard_d5.D5Refused("SOURCE_PROVENANCE_HASH_MISMATCH")
            source = dashboards.read_config(engine.ha, req.source_dashboard)
        candidate = dashboard_d5.preview(req, before, source)
        _assist_check(engine.ha, before, candidate)
        return before, candidate, source
    if current is not None:
        raise dashboard_d5.D5Refused("CREATE_TARGET_EXISTS")
    candidate = dashboard_d5.preview(req, None)
    _assist_check(engine.ha, None, candidate)
    return None, candidate, None


def new_assist_pipelines(before, candidate) -> set:
    return dashboard_d5.assist_pipelines(candidate) - (dashboard_d5.assist_pipelines(before) if before else set())


def _assist_check(ha, before, candidate) -> None:
    """0.3.66: an "assist" action the change ADDS may open only the live "House Brain (Dell)" pipeline, and only while
    that pipeline's agent cannot control the house. Read live before the owner's tap and again after it."""
    added = new_assist_pipelines(before, candidate)
    if not added:
        return
    listed = ha.ws_once({"type": "assist_pipeline/pipeline/list"}) or {}
    pipelines = {p.get("id"): p for p in listed.get("pipelines") or [] if isinstance(p, dict)}
    for pid in sorted(added):
        pipe = pipelines.get(pid)
        if not pipe or pipe.get("name") != DELL_PIPELINE:
            raise dashboard_d5.D5Refused("ASSIST_PIPELINE_NOT_THE_DELL")
        agent = str(pipe.get("conversation_engine"))
        if not RE_CONVERSATION_ENTITY.fullmatch(agent):
            raise dashboard_d5.D5Refused("ASSIST_AGENT_SHAPE")
        features = ((ha.get_state(agent) or {}).get("attributes") or {}).get("supported_features")
        if not isinstance(features, int) or features & CONTROL_FEATURE:
            raise dashboard_d5.D5Refused("ASSIST_AGENT_CAN_CONTROL")


def _compact(ids) -> str:
    """0.3.53: entity ids grouped by domain ("input_number: a, b; script: c") so more fit one tap."""
    groups: dict[str, list[str]] = {}
    for e in sorted(ids):
        dom, _, obj = e.partition(".")
        groups.setdefault(dom, []).append(obj)
    return "; ".join(f"{d}: {', '.join(v)}" for d, v in groups.items())


def _message(req, before, source, candidate=None) -> str:
    """The owner's phone text. Every control the change brings is listed; too long = refused, never cut."""
    head = f"{req.request_id} by {req.requested_by}\nDashboard: {req.dashboard}\n"
    if candidate is not None and new_assist_pipelines(before, candidate):
        # 0.3.66: _assist_check has proved each one is the Dell's explain-only pipeline.
        head += f"Adds a button that opens Assist on \"{DELL_PIPELINE}\" (explains only; cannot control anything).\n"
    live = dashboard_d5.live_markdown_labels(candidate) - dashboard_d5.live_markdown_labels(before)
    if live:   # 0.3.74: only a reviewed text, matched whole, can be here (dashboard_d5.LIVE_MARKDOWN)
        head += f"Shows live text, read only: {', '.join(sorted(live))}.\n"
    tail = (("Backup first; Undo kept. " if req.kind in dashboard_d5.REWRITE_KINDS
             else "" if req.kind == "adopt" else "Backup first. ")
            + "No restart, package install or device control. An AI's claimed approval is not trusted.")
    if req.kind == "transplant":
        inv = dashboard_d5.inventory([t for _p, t in dashboard_d5.transplant_copies(req, before, source)])
        have = set(dashboard_d5.inventory([before])["controls"])
        new = [c for c in inv["controls"] if c not in have]
        n = len(req.plan["operations"])
        what = f"{n} section/card(s)" if not _badge_ops(req) else _parts(req, before, source)
        body = (f"COPY {what} verbatim from {req.source_dashboard} "
                f"({req.expect_source_config_sha256[:12]}) to the end. Source not changed.\n"
                f"Templates: {'yes' if inv['templates'] else 'no'}; custom cards: "
                f"{'yes' if inv['custom_cards'] else 'no'}; entities: {len(inv['entities'])}.\n"
                + (("New controls that can change the house: " + _compact(new) + "\n") if new
                   else "No new control that can change the house.\n")
                + (f"Controls already on this dashboard: {len(inv['controls']) - len(new)}\n"
                   if len(inv["controls"]) > len(new) else "")
                + (("Actions it can run: " + ", ".join(inv["actions"]) + "\n") if inv["actions"] else ""))
        text = head + body + tail
        if len(text) > APPROVAL_MESSAGE_LIMIT:
            raise dashboard_d5.D5Refused("TRANSPLANT_TOO_MANY_FOR_ONE_TAP")
        return text
    if req.kind == "promote":
        result, rebased, other = dashboard_d5.promote_result(req, source)
        diff = dashboard_d5.control_diff(before, result)
        body = (f"PROMOTE: make it {'a' if req.rebase_navigation else 'a byte-for-byte'} copy of {req.source_dashboard} "
                f"({req.expect_source_config_sha256[:12]}), which D5 owns. Source not changed.\n"
                + (f"Navigation rebased to this dashboard: {rebased} paths"
                   + (f" ({other} other mentions of {req.source_dashboard} kept)" if other else "") + ".\n"
                   if req.rebase_navigation else "")
                + (("Adds controls: " + _compact(diff["added"]) + "\n") if diff["added"] else "Adds no control.\n")
                + (("Removes controls: " + _compact(diff["removed"]) + "\n") if diff["removed"]
                   else "Removes no control.\n")
                + (("New actions: " + ", ".join(diff["actions_added"]) + "\n") if diff["actions_added"] else ""))
        # 0.3.55 (item f): readouts the promote drops. Listed when it fits one tap; otherwise the count only
        # (a count is never a cut list).
        gone = diff["readouts_removed"]
        listed = ("Removes readouts: " + _compact(gone) + "\n") if gone else "Removes no readout.\n"
        if gone and len(head + body + listed + tail) > APPROVAL_MESSAGE_LIMIT:
            listed = f"Removes readouts: {len(gone)} (too many for one tap; the done report lists up to 60).\n"
        body += listed
        text = head + body + tail
        if len(text) > APPROVAL_MESSAGE_LIMIT:
            raise dashboard_d5.D5Refused("PROMOTE_DIFF_TOO_LONG_FOR_ONE_TAP")
        return text
    if req.kind == "adopt":
        text = (head + f"ADOPT: it was edited after D5's last write ({req.provenance_request_id}). "
                f"Keep it exactly as it is now ({req.expect_config_sha256[:12]}) and let D5 revise it again "
                "later. Nothing is changed now.\n" + tail)
        if len(text) > APPROVAL_MESSAGE_LIMIT:
            raise dashboard_d5.D5Refused("APPROVAL_TEXT_TOO_LONG")
        return text
    op = {"replace": "REPLACE whole dashboard (D5-created, unchanged since "
                     f"{req.provenance_request_id})"}.get(req.kind, req.kind.upper() + " display-only")
    text = (head + f"Operation: {op}\nProposal: {req.proposal_id}\nCandidate SHA: {req.expect_candidate_sha256}\n"
            + (("It can show these, which can change the house (their own Home Assistant controls): "
                + ", ".join(req.allowed_controls) + "\n") if req.allowed_controls
               else "It adds nothing that can change the house.\n")
            + tail)
    if len(text) > APPROVAL_MESSAGE_LIMIT:
        raise dashboard_d5.D5Refused("APPROVAL_TEXT_TOO_LONG")
    return text


def _badge_ops(req) -> int:
    return sum(1 for op in req.plan["operations"] if op.get("op") == "append_view_badges")


def _parts(req, before, source) -> str:
    """0.3.55: what a transplant with badge ops copies, by part type ("1 section(s), 22 badge(s))."""
    ops = req.plan["operations"]
    badges = sum(1 for p, _t in dashboard_d5.transplant_copies(req, before, source) if p[2] == "badges")
    counts = [(sum(1 for op in ops if op.get("op") == "copy_section"), "section(s)"),
              (sum(1 for op in ops if op.get("op") == "copy_card"), "card(s)"), (badges, "badge(s)")]
    return ", ".join(f"{n} {name}" for n, name in counts if n)


def _canon(value) -> bytes:
    return dashboards.config_sha256(value).encode()


def _transplant_readback(ha, req, before, source):
    """After the target hash matched: every copied subtree equals its source (canonical JSON)
    and the source dashboard still has its bound hash (it was never written)."""
    copies = dashboard_d5.transplant_copies(req, before, source)
    after = dashboards.read_config(ha, req.dashboard)
    for pointer, tree in copies:
        if _canon(dashboard_d5.at_pointer(after, pointer)) != _canon(tree):
            return False, None
    source_now = dashboards.config_sha256(dashboards.read_config(ha, req.source_dashboard))
    return True, source_now == req.expect_source_config_sha256


def _errcode(err):
    return getattr(err, "code", getattr(err, "reason", type(err).__name__))


def _rollback_created(ha, dashboard_id: str | None, url_path: str) -> bool:
    """Delete only an unchanged, empty, exact-ID dashboard we just created.

    On an uncertain owner/concurrent edit, never delete the dashboard.
    """
    if not dashboard_storage_id_matches(dashboard_id, url_path):
        return False
    try:
        row = _existing(ha, url_path)
        if row is None:
            return True  # already absent: no deletion required
        if row.get("id") != dashboard_id or row.get("mode") != "storage":
            return False
        try:
            current = dashboards.read_config(ha, url_path)
        except HAError as err:
            # Core reports an existing storage dashboard with no saved config
            # separately from a dashboard URL that it cannot resolve.
            if err.code != "WS_LOVELACE_CONFIG_EMPTY":
                return False
        else:
            if current != {"views": []}:
                return False
        if _existing(ha, url_path) != row:
            return False
        ha.ws_once({"type": "lovelace/dashboards/delete", "dashboard_id": dashboard_id}, timeout=60)
        return _existing(ha, url_path) is None
    except Exception:  # noqa: BLE001 - ambiguous ownership always manual
        return False


def run(engine, req: dashboard_d5.D5Request, data_dir: str, dry_run: bool, *,
        ledger_key: str | None = None, reask_of: str | None = None, provenance=None) -> Result:
    """Call only under the Deployer's exclusive writer lease (main wires it so).

    ``provenance(provenance_request_id, dashboard) -> sha`` (main: the ledger +
    request-file proof in dashboard_d5_owned) is required for replace/transplant.
    """
    engine.j.audit(req.request_id, "RECEIVED", digest=req.digest,
                   requested_by=req.requested_by, kind="dashboard_d5_" + req.kind)
    owned_sha = source_owned_sha = None
    try:
        _qualified_core(engine.ha)
        if req.kind in dashboard_d5.OWNED_KINDS:
            if provenance is None:
                raise dashboard_d5.D5Refused("NOT_D5_OWNED")
            owned_sha = provenance(req.provenance_request_id, req.dashboard)
            if req.kind == "promote":
                source_owned_sha = provenance(req.source_provenance_request_id, req.source_dashboard)
        before, candidate, source = _preview_live(engine, req, owned_sha, source_owned_sha)
        message = _message(req, before, source, candidate)
    except Exception as err:  # noqa: BLE001 - fail closed before owner prompt
        return Result(FAILED, ["D5 preliminary validation: " + str(_errcode(err))[:80]])
    target = req.dashboard
    outcome = engine._ask(req.request_id, "DEPLOY", "House Brain: apply D5 dashboard?",
                          message, engine.s.timing.approval_timeout)
    if outcome != approval.APPROVE:
        return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome])
    if dry_run:
        return Result("DRY_RUN_OK", ["No dashboard changed in dry run."])
    # TOCTOU: always verify current config and exact candidate AGAIN after owner action.
    try:
        _qualified_core(engine.ha)
        next_before, next_candidate, next_source = _preview_live(engine, req, owned_sha, source_owned_sha)
        if next_before != before or next_candidate != candidate or next_source != source:
            raise dashboard_d5.D5Refused("LIVE_CHANGED_AFTER_APPROVAL")
    except Exception as err:  # noqa: BLE001
        return Result(FAILED, ["D5 post-approval drift: " + str(_errcode(err))[:80]])
    if req.kind == "adopt":
        # 0.3.53: no write, no backup needed. The ledger outcome (owning) is the whole effect.
        return Result(ADOPTED, ["D5 adopted the dashboard as it is now; nothing was changed."],
                      {"dashboard": target, "config_sha256_after": req.expect_config_sha256,
                       "adopted_over": owned_sha})
    try:
        engine.ha.backup_partial(f"house-brain-d5-{req.request_id}"[:60])
    except Exception as err:  # noqa: BLE001
        return Result(FAILED, ["D5 backup not proven: " + str(_errcode(err))[:80]])
    if req.kind in dashboard_d5.REWRITE_KINDS:
        # Undo is an exact before/after hash, compatible with the older
        # separately owner-approved dashboard undo request type.
        try:
            dashboards._write_undo(
                data_dir, req.request_id,
                {"dashboard": target, "config": before,
                 "sha_before": req.expect_config_sha256,
                 "sha_after": req.expect_candidate_sha256},
            )
        except Exception as err:  # noqa: BLE001
            return Result(FAILED, ["D5 Undo custody failed: " + str(_errcode(err))[:80]])
        try:
            dashboard_d5_recovery.begin(data_dir, req, ledger_key=ledger_key, reask_of=reask_of)
        except Exception:  # noqa: BLE001 - no write if durable admission fails
            return Result(FAILED_MANUAL, ["D5 durable intent unavailable; no dashboard write"])
        # A write is not an atomic compare-and-swap against Core's dashboard
        # editor. If a third party edits between our save and readback, blindly
        # restoring 'before' would destroy that owner's newer changes. Never
        # write over an unknown post-save state; force manual recovery instead.
        try:
            if dashboards.config_sha256(dashboards.read_config(engine.ha, target)) != req.expect_config_sha256:
                return Result(FAILED, ["D5 stale just before save; nothing changed"])
            dashboards.save_config(engine.ha, target, candidate)
            current_hash = dashboards.config_sha256(dashboards.read_config(engine.ha, target))
        except Exception:  # noqa: BLE001 - save may or may not have committed
            try:
                current_hash = dashboards.config_sha256(dashboards.read_config(engine.ha, target))
            except Exception:  # noqa: BLE001 - unknown outcome: preserve remote state
                return Result(FAILED_MANUAL, [
                    "D5 post-save state unreadable; inspect backup and dashboard manually."])
            if current_hash == req.expect_config_sha256:
                return Result(FAILED, ["D5 save did not apply; original remains unchanged."])
            # Even if it matches our candidate, the server write acknowledgement
            # failed; do not fabricate a successful execution receipt.
            return Result(FAILED_MANUAL, [
                "D5 save acknowledgement failed; preserve current dashboard and inspect manually."])
        if current_hash == req.expect_candidate_sha256:
            facts: dict[str, object] = {"dashboard": target, "config_sha256_after": req.expect_candidate_sha256}
            if req.kind == "patch":
                return Result(PATCHED, ["D5 patched exact dashboard; Undo is available."], facts)
            facts["config_sha256_before"] = req.expect_config_sha256
            if req.kind == "replace":
                return Result(REPLACED, ["D5 replaced its own dashboard exactly; Undo is available."], facts)
            if req.kind == "promote":
                result, rebased, _other = dashboard_d5.promote_result(req, source)
                diff = dashboard_d5.control_diff(before, result)
                facts["navigation_rebased"] = rebased
                facts.update({"source_dashboard": req.source_dashboard,
                              "controls_added": diff["added"][:60], "controls_removed": diff["removed"][:60],
                              "readouts_removed_total": len(diff["readouts_removed"]),
                              "readouts_removed": diff["readouts_removed"][:60]})
                return Result(PROMOTED, ["D5 promoted its own dashboard byte for byte; Undo is available."], facts)
            try:
                same, source_unchanged = _transplant_readback(engine.ha, req, before, source)
            except Exception:  # noqa: BLE001 - target hash matched, but the copy proof is unknown
                same, source_unchanged = None, None
            if not same:
                return Result(FAILED_MANUAL, [
                    "D5 transplant read-back of the copied parts not proven; inspect manually (Undo kept)."], facts)
            inv = dashboard_d5.inventory([t for _p, t in dashboard_d5.transplant_copies(req, before, source)])
            facts.update({"source_dashboard": req.source_dashboard,
                          "source_config_sha256": req.expect_source_config_sha256,
                          "source_unchanged_after": source_unchanged,
                          "copied_count": len(req.plan["operations"]),
                          "copied_badges": sum(1 for p, _t in dashboard_d5.transplant_copies(req, before, source)
                                               if p[2] == "badges"),
                          "copied_controls": inv["controls"][:60],
                          "copied_entities_total": len(inv["entities"]),
                          "copied_entities": inv["entities"][:60],
                          "copied_actions": inv["actions"][:20],
                          "templates": inv["templates"], "custom_cards": inv["custom_cards"]})
            return Result(TRANSPLANTED, ["D5 copied the sections/cards/badges verbatim; Undo is available."]
                          if _badge_ops(req) else ["D5 copied the sections/cards verbatim; Undo is available."], facts)
        if current_hash == req.expect_config_sha256:
            return Result(FAILED, ["D5 write not applied; original remains unchanged."])
        return Result(FAILED_MANUAL, [
            "D5 post-save content differs; preserve concurrent changes and review backup manually."])

    try:
        dashboard_d5_recovery.begin(data_dir, req, ledger_key=ledger_key, reask_of=reask_of)
    except Exception:  # noqa: BLE001
        return Result(FAILED_MANUAL, ["D5 durable create intent unavailable; no dashboard write"])
    # CREATE: only a brand-new, admin-only, not-in-sidebar storage dashboard.
    new_id = None
    try:
        if _existing(engine.ha, target) is not None:
            return Result(FAILED, ["D5 target appeared before create; no change"])
        created = engine.ha.ws_once({
            "type": "lovelace/dashboards/create",
            "title": req.title,
            "url_path": target,
            "mode": "storage",
            "require_admin": True,
            "show_in_sidebar": False,
        }, timeout=60)
        new_id = created.get("id") if isinstance(created, dict) else None
        if not dashboard_storage_id_matches(new_id, target):
            # An unrelated or unverified ID cannot justify a save or cleanup.
            return Result(FAILED_MANUAL, [
                "D5 create returned no verified dashboard id; inspect manually."])
        row = _existing(engine.ha, target)
        if row is None or row.get("id") != new_id or row.get("mode") != "storage":
            return Result(FAILED_MANUAL, [
                "D5 created dashboard registry identity changed; inspect manually."])
        dashboard_d5_recovery.created(data_dir, req.request_id, new_id)
        engine.ha.ws_once({"type": "lovelace/config/save",
                           "url_path": target, "config": candidate}, timeout=60)
        readback = dashboards.config_sha256(dashboards.read_config(engine.ha, target))
        if readback == req.expect_candidate_sha256:
            return Result(CREATED, ["D5 created admin-only storage dashboard; no restart."],
                          {"dashboard": target, "config_sha256_after": readback})
    except Exception:  # noqa: BLE001 - rollback below
        pass
    if _rollback_created(engine.ha, new_id, target):
        return Result(FAILED, ["D5 create/config readback failed; new dashboard removed."])
    return Result(FAILED_MANUAL, [
        "D5 create rollback unverified; check dashboard listing and backup manually."])
