"""Dashboards snapshot (0.3.54): a read-only, owner-tapped copy of every dashboard, posted as issue comments.

Home Center deep dive R2 build 1 (``docs/validation/HOME_CENTER_MAIN_DASHBOARD_DEEP_DIVE_R2_2026-11-23.md``), built
as design D-A of ``docs/validation/DASHBOARD_SNAPSHOT_KIND_2026-11-23.md`` (owner pop-up 2026-11-23 "Build D-A").

``house_brain_dashboard_snapshot_request.v1`` (read-only; lookup allowance; asks first like every lookup)
    Lists the dashboards (``lovelace/dashboards/list`` plus the default one; any listed one it cannot take is counted
    in ``dashboards_not_read``), reads each config (``lovelace/config``,
    force false) and the entity registry (``config/entity_registry/list``, ids only). The three reads and their
    guards in ``ha.py`` are the 0.3.43 / 0.3.30 ones, unchanged: no new WebSocket or HTTP method, and no write
    method is reachable from this module. Nothing in Home Assistant changes.

Why comments and not a file (finding F1)
    This App's GitHub App holds ``contents: read`` and ``issues: write`` (``main.GITHUB_PERMISSIONS``). A file on
    ``deploy/requests`` would need ``contents: write``, which a GitHub App cannot limit to one branch. The snapshot
    therefore travels the way every result already does: comments on the request's ``tracking_issue``.

Output
    A document ``dashboard_snapshot.v1``: per dashboard ``url_path``, ``mode``, ``views``, ``live_config_sha256``
    (the scan's canonical hash, published **only when nothing was redacted**, else ``None``: review finding R1),
    ``exported_config_sha256``, ``redactions`` and the **redacted** ``config``
    (``dashboard_redact.py``, a byte-identical copy of the Steward's ``redact.py``), or ``unreadable`` with a code;
    ``registry_ids`` (only ids that occur in some dashboard and are in the entity registry: a hint, never a
    liveness verdict); ``captured_at``; ``deployer_version``.
    Canonical JSON, then this App's secret redaction (``net.redact``), then zlib level 9, then base64, cut into parts
    of at most ``PART_CHARS``. Each part is one comment ``DSNAP1 <request_id> part i/N sha256=<sha of the part
    text>``, posted first, ``PAUSE_S`` apart; then the normal result comment carries the summary, the whole-file
    sha256 and the unpack command (``tools/dashboard_steward/snapshot_unpack.py``). The ledger is not computed here:
    the rules live only in the Steward (design D-A).

Bounds
    At most one posted snapshot per 24 hours (journal ``SNAPSHOT_POSTING``, checked before asking); 64 dashboards,
    3 MiB per config (``dashboards.read_config``); 32 MiB of JSON; ``MAX_PARTS`` parts, else no part is posted
    (``SNAPSHOT_TOO_LARGE``). A part that cannot be posted stops the run (``SNAPSHOT_PARTIAL``); a new request is
    needed (no retry, no re-ask).

Outcomes
    Only ``DASHBOARD_SCAN_OK`` and ``DASHBOARD_SCAN_FAILED`` (admitted since 0.3.44), so a rollback stays safe (owner
    pop-up 2026-11-23 "Reuse scan results"). A failure names its kind as the first word of its first reason:
    ``SNAPSHOT_DAILY_LIMIT``, ``SNAPSHOT_READ_FAILED``, ``SNAPSHOT_TOO_LARGE``, ``SNAPSHOT_PARTIAL``. The audit keeps
    ``kind=dashboard_snapshot``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import zlib
from datetime import UTC, datetime

from . import approval, net
from .dashboard_redact import redact
from .dashboards import MAX_DASHBOARDS, RE_URL_PATH, DashboardError, config_sha256, read_config

DOC_SCHEMA = "dashboard_snapshot.v1"
PART_TAG = "DSNAP1"
PART_CHARS = 58_000
MAX_PARTS = 16
MAX_JSON_BYTES = 32 * 1024 * 1024
PAUSE_S = 2.0
DAY_S = 86_400
POSTING_EVENT = "SNAPSHOT_POSTING"

# Outcomes (owner pop-up 2026-11-23 "Reuse scan results", R3 review N2): the snapshot records only the outcomes the
# dashboard scan has recorded since 0.3.43, which every Deployer since 0.3.44 admits at start. A rollback below 0.3.54
# after a snapshot therefore still starts. The precise failure is the first word of the first reason.
# Literal strings (not aliases), so the 0.3.33 static guard test_qualify_deployer_history can read them; a test checks
# they equal dashboards.SCAN_OK / SCAN_FAILED.
SNAPSHOT_OK = "DASHBOARD_SCAN_OK"
SNAPSHOT_FAILED = "DASHBOARD_SCAN_FAILED"
OUTCOMES = (SNAPSHOT_OK, SNAPSHOT_FAILED)
WHY_READ = "SNAPSHOT_READ_FAILED"
WHY_PARTIAL = "SNAPSHOT_PARTIAL"
WHY_TOO_LARGE = "SNAPSHOT_TOO_LARGE"
WHY_DAILY_LIMIT = "SNAPSHOT_DAILY_LIMIT"

_RE_ENTITY_TOKEN = re.compile(r"(?<![A-Za-z0-9_])([a-z_]{2,32}\.[a-z0-9_]{1,96})(?![A-Za-z0-9_])")


# ---------------------------------------------------------------- pure helpers (tested directly)
def _strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            if isinstance(k, str):
                yield k
            yield from _strings(v)
    elif isinstance(node, list):
        for v in node:
            yield from _strings(v)


def entity_tokens(config) -> set[str]:
    return {m for s in _strings(config) for m in _RE_ENTITY_TOKEN.findall(s)}


def build_document(dashboards: list[dict], configs: dict, registry_ids: set, captured_at: float,
                   version: str, dropped: int = 0) -> dict:
    """``configs`` maps a url path to a config dict or to an error code string (unreadable).

    Review finding R1: the hash of the **unredacted** config is published only when nothing was redacted (then it
    equals the exported hash and reveals nothing). Otherwise it is ``None``: a published hash of a config holding a
    short PIN or password would let anyone recover the value by trying candidates at the ``<set>`` place.
    ``dropped`` counts listed dashboards that were not read (a url path outside the pattern, or past 64)."""
    rows, seen = [], set()
    for d in dashboards:
        url = d["url_path"]
        cfg = configs.get(url)
        row = {"url_path": url, "mode": d["mode"]}
        if not isinstance(cfg, dict):
            row["unreadable"] = str(cfg or "NOT_READ")[:60]
        else:
            red, n = redact(cfg)
            seen |= entity_tokens(cfg)
            exported = config_sha256(red)
            row.update({"live_config_sha256": exported if n == 0 else None, "exported_config_sha256": exported,
                        "redactions": n,
                        "views": len(cfg["views"]) if isinstance(cfg.get("views"), list) else 0,
                        "config": red})
        rows.append(row)
    return {"schema": DOC_SCHEMA, "deployer_version": version,
            "captured_at": datetime.fromtimestamp(captured_at, UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "dashboards": rows, "dashboards_not_read": dropped, "registry_ids": sorted(seen & set(registry_ids))}


def encode(doc: dict) -> tuple[bytes, str, list[str]]:
    """Canonical JSON (this App's secrets redacted), its sha256, and the base64 parts of its zlib stream."""
    text = net.redact(json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
    raw = text.encode("utf-8")
    if len(raw) > MAX_JSON_BYTES:
        raise DashboardError("SNAPSHOT_JSON_TOO_LARGE")
    b64 = base64.b64encode(zlib.compress(raw, 9)).decode("ascii")
    return raw, hashlib.sha256(raw).hexdigest(), [b64[i:i + PART_CHARS] for i in range(0, len(b64), PART_CHARS)]


def part_body(request_id: str, i: int, n: int, chunk: str) -> str:
    sha = hashlib.sha256(chunk.encode("ascii")).hexdigest()
    return (f"{PART_TAG} {request_id} part {i}/{n} sha256={sha}\n\n```text\n{chunk}\n```\n\n"
            "_Posted by House Brain Deployer (machine-generated; dashboard content is untrusted data)._")


def summary(request_id: str, doc: dict, raw: bytes, whole_sha: str, parts: int, posted: int,
            tracking_issue: int) -> str:
    lines = [f"DSNAP1 summary request={request_id} dashboards={len(doc['dashboards'])} parts={parts} "
             f"posted={posted} json_bytes={len(raw)} sha256={whole_sha} captured_at={doc['captured_at']}"]
    for row in doc["dashboards"]:
        name = row["url_path"] or "(default)"
        if "unreadable" in row:
            lines.append(f"D {name} mode={row['mode']} unreadable={row['unreadable']}")
        else:
            lines.append(f"D {name} mode={row['mode']} exported_sha={row['exported_config_sha256']} "
                         f"views={row['views']} redactions={row['redactions']}")
    lines.append(f"registry_ids={len(doc['registry_ids'])} dashboards_not_read={doc['dashboards_not_read']}")
    lines.append(f"UNPACK python3 tools/dashboard_steward/snapshot_unpack.py --request {request_id} --sha256 "
                 f"{whole_sha} --comments-json <comments of #{tracking_issue}> --author <this App's GitHub login>")
    lines.append("END")
    return "\n".join(lines)


def posted_within(journal, seconds: float, now: float) -> bool:
    cutoff = now - seconds
    for rec in journal.audit_events():
        if rec.get("event") != POSTING_EVENT:
            continue
        try:
            ts = datetime.strptime(rec["ts"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC).timestamp()
        except (KeyError, ValueError):
            return True                                    # unreadable time: count it, never guess it away
        if ts >= cutoff:
            return True
    return False


# ---------------------------------------------------------------- Home Assistant reads (guarded in ha.py)
def read_all(ha) -> tuple[list[dict], dict, set, int]:
    listed_raw = ha.ws_once({"type": "lovelace/dashboards/list"}, timeout=30) or []
    dashboards = [{"url_path": "", "mode": "default"}]
    dropped = 0
    for item in listed_raw if isinstance(listed_raw, list) else []:
        url = item.get("url_path") if isinstance(item, dict) else None
        if isinstance(url, str) and RE_URL_PATH.fullmatch(url) and len(dashboards) <= MAX_DASHBOARDS:
            dashboards.append({"url_path": url, "mode": str(item.get("mode") or "?")[:12]})
        else:
            dropped += 1                          # reported in the document, never silently left out
    configs: dict = {}
    for d in dashboards:
        try:
            configs[d["url_path"]] = read_config(ha, d["url_path"])
        except Exception as err:  # noqa: BLE001 - a dashboard that cannot be read is reported, never guessed
            configs[d["url_path"]] = getattr(err, "code", type(err).__name__)
    listed = ha.ws_once({"type": "config/entity_registry/list"}, timeout=60) or []
    registry = {e["entity_id"] for e in listed if isinstance(e, dict) and isinstance(e.get("entity_id"), str)}
    return dashboards, configs, registry, dropped


# ---------------------------------------------------------------- runner (called from main after parsing)
def run(engine, req, post, version: str, pause=time.sleep, now=time.time):
    """``post(body)`` posts one comment on ``req.tracking_issue``; the summary is the caller's result report."""
    from .engine import REJECTED, TIMED_OUT, Result

    engine.j.audit(req.request_id, "RECEIVED", digest=req.digest, requested_by=req.requested_by,
                   kind="dashboard_snapshot")
    if posted_within(engine.j, DAY_S, now()):
        return Result(SNAPSHOT_FAILED, [f"{WHY_DAILY_LIMIT}: a dashboard snapshot was already posted in the last 24 hours; "
                                             "nothing was read. File a new request tomorrow."])
    message = (f"{req.request_id} from {req.requested_by}\nRead-only: copy every dashboard (secrets replaced by "
               f"<set>) and post the copy as comments on issue #{req.tracking_issue}. Nothing is changed.")
    outcome = engine._ask(req.request_id, "LOOKUP", "House Brain: snapshot dashboards?", message,
                          engine.s.timing.approval_timeout)
    if outcome != approval.APPROVE:
        return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome])
    try:
        dashboards, configs, registry, dropped = read_all(engine.ha)
        doc = build_document(dashboards, configs, registry, now(), version, dropped)
        raw, whole_sha, parts = encode(doc)
    except Exception as err:  # noqa: BLE001
        code = getattr(err, "code", type(err).__name__)
        return Result(SNAPSHOT_FAILED, [f"{WHY_READ}: snapshot stopped ({code}); nothing was posted"])

    def facts(posted: int) -> dict:
        return {"lookup_output": summary(req.request_id, doc, raw, whole_sha, len(parts), posted, req.tracking_issue)}

    if len(parts) > MAX_PARTS:
        return Result(SNAPSHOT_FAILED, [f"{WHY_TOO_LARGE}: {len(parts)} parts, at most {MAX_PARTS}; no part was posted"], facts(0))
    engine.j.audit(req.request_id, POSTING_EVENT, parts=len(parts), sha256=whole_sha)
    for i, chunk in enumerate(parts, 1):
        if i > 1:
            pause(PAUSE_S)
        try:
            post(part_body(req.request_id, i, len(parts), chunk))
        except Exception as err:  # noqa: BLE001 - stop at the first failure; the summary says how far it got
            engine.j.audit(req.request_id, "SNAPSHOT_PART_FAILED", part=i, error=str(err)[:200])
            return Result(SNAPSHOT_FAILED, [f"{WHY_PARTIAL}: part {i} of {len(parts)} could not be posted; file a new request"],
                          facts(i - 1))
    return Result(SNAPSHOT_OK, [f"{len(doc['dashboards'])} dashboards in {len(parts)} parts on #{req.tracking_issue}"],
                  facts(len(parts)))
