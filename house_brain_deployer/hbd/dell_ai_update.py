"""House Brain Dell AI instructions update (0.3.66, MB-HOST-11 P3d). One closed request kind, no free values.

Owner pop-up 2026-12-21 (Claude chat "Dell laptop setup"): "Yes, build it, but make sure you go through the full
improvement prompt and incorporate any discoveries" for the Dell button and "more house data". Design review:
``docs/validation/DELL_BUTTON_AND_MORE_HOUSE_DATA_DESIGN_REVIEW_2026-12-21.md`` (findings L1-L6, M1-M8).

``house_brain_dell_ai_update_request.v1`` names one PINNED instructions version (``ha.DELL_INSTRUCTIONS``: today
"1.1-R3", or "1.1-R2" to put the old one back). After the owner's approval, and only then:
  1. finds the one Dell agent: exactly one Ollama conversation entity in the entity registry, whose subentry is
     titled "House Brain (Dell)";
  2. opens Home Assistant's own re-configure form for that agent and reads it before saving anything: only known
     fields, the pinned model listed as "(downloaded)" (nothing is ever downloaded), NO AI tools selected now, and
     the instructions it holds now must be one of the pinned versions (an owner hand edit stops it);
  3. saves the pinned model, settings and the requested instructions, with NO ``llm_hass_api`` key;
  4. checks the agent does not report the CONTROL feature and asks it the one fixed question.
If step 4 fails, it saves the instructions it found in step 2 back (they are pinned too) and reports that.
Every body is pinned by ``ha._body_guard`` / ``ha._ws_guard``; this request cannot name an entry, agent, model, URL
or text.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass

from . import approval, net
from .companion_setup import CONTROL_FEATURE, RE_SUBENTRY_FLOW_ID, SetupError, _expect, _flow_id
from .dell_ai_setup import MAX_ANSWER_CHARS, VERIFY_SECONDS, _answer_text
import re

from .ha import (DELL_AGENT_NAME, DELL_DOMAIN, DELL_FORM_FIELDS, DELL_INSTRUCTIONS, DELL_MAX_TEXT, DELL_MODEL,
                 DELL_MODELS, DELL_SELECTABLE_MODELS, DELL_WITHDRAWN, RE_CONVERSATION_ENTITY, RE_DELL_LABEL,
                 RE_ENTRY_ID, dell_instructions_version, dell_reconfigure_body, register_dell_texts)
from .manifest import RE_REQUEST_ID, REQUESTERS, ManifestError

SCHEMA = "house_brain_dell_ai_update_request.v1"
# 0.3.72 (G1 + G5, DELL_INSTRUCTIONS_FROM_REPO_DESIGN_REVIEW_2026-12-22.md): v2 names a catalogue label, a reviewed
# model and the commit on main to read the catalogue at. The text is never in the request: the Deployer reads the
# catalogue and each listed file at that commit, checks every SHA-256 and size, and only then asks the owner.
SCHEMA_V2 = "house_brain_dell_ai_update_request.v2"
CATALOGUE_PATH = "production/candidates/companion-offline/dell_instructions_catalogue.v1.json"
CATALOGUE_SCHEMA = "house_brain_dell_instructions_catalogue.v1"
RE_CATALOGUE_FILE = re.compile(r"^production/candidates/companion-offline/house_brain_offline_instructions_v1_1_R([0-9]{1,3})\.jinja$")
RE_COMMIT = re.compile(r"^[0-9a-f]{40}$")
MAX_CATALOGUE_ENTRIES = 12
# 0.3.76 (MB-FABRIC-120, MB-FABRIC-122; DEPLOYER_0_3_76_DESIGN_REVIEW_2026-12-26.md): the v2 list also says which
# versions are withdrawn, which models each one's graded test passed, and which review record covers it. What it says
# about that is always read from main as it is NOW, never at the request's commit (an older commit would hide a
# withdrawal). It can only narrow: ha.DELL_WITHDRAWN and ha.DELL_SELECTABLE_MODELS still apply first (parse()).
CATALOGUE_V2_PATH = "production/candidates/companion-offline/dell_instructions_catalogue.v2.json"
CATALOGUE_V2_SCHEMA = "house_brain_dell_instructions_catalogue.v2"
CATALOGUE_V2_OPTIONAL = frozenset({"withdrawn", "eligible_models", "review"})
RE_REVIEW_FILE = re.compile(r"^docs/validation/[A-Z0-9_]{1,100}_DESIGN_REVIEW_[0-9]{4}-[0-9]{2}-[0-9]{2}\.md$")
RE_REVIEW_HEADER = re.compile(r"^\*\*Reviewed Dell instructions:\*\*(.*)$", re.MULTILINE)
MAX_REVIEW_BYTES = 512 * 1024
REVIEW_SECTIONS = 12
# 1.1-R6 was reviewed and approved by the owner on 2026-12-22, before the rule that a record needs every section of the
# full prompt. This one version, with exactly these bytes, keeps its record. Nothing may be added here.
REVIEWED_BEFORE_RULE = {
    "1.1-R6": ("docs/validation/DELL_INSTRUCTIONS_1_1_R6_DESIGN_REVIEW_2026-12-22.md",
               "25b1bd6dcc7179005f2d8216aa9a9a0ff80c6694a0f13ec934fcea6d584582ee"),
}
UPDATE_DONE = "DELL_AI_UPDATE_DONE"
UPDATE_FAILED = "DELL_AI_UPDATE_FAILED"
ALREADY_CURRENT = "DELL_AI_ALREADY_CURRENT"
# Home Assistant's re-configure form for an existing subentry has no name field (ollama_config_option_schema with
# is_new False); model is the one required field.
RECONFIGURE_FIELDS = DELL_FORM_FIELDS - {"name"}
RECONFIGURE_REQUIRED = frozenset({"model"})


@dataclass(frozen=True)
class UpdateRequest:
    request_id: str
    requested_by: str
    tracking_issue: int
    digest: str
    instructions: str
    model: str = DELL_MODEL               # 0.3.72: v1 requests keep the pinned model
    catalogue_commit: str | None = None   # 0.3.72: v2 only


def is_request(raw_bytes: bytes) -> bool:
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(data, dict) and data.get("schema") in (SCHEMA, SCHEMA_V2)


def parse(raw_bytes: bytes) -> UpdateRequest:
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
    if data.get("schema") not in (SCHEMA, SCHEMA_V2):
        raise ManifestError("SCHEMA_VERSION")
    v2 = data["schema"] == SCHEMA_V2
    required = {"schema", "request_id", "requested_by", "tracking_issue", "instructions"}
    if v2:
        required |= {"model", "catalogue_commit"}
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
    if v2:
        # 0.3.73 (MB-FABRIC-119 F2): a version its own review withdrew is refused before anything is read or asked.
        if (not isinstance(data["instructions"], str) or not RE_DELL_LABEL.fullmatch(data["instructions"])
                or data["instructions"] in DELL_WITHDRAWN):
            raise ManifestError("PATTERN", "instructions")
        # 0.3.73 (F1): only a model the graded Dell test found eligible may be chosen (DellAI v5 failed qwen3:8b).
        if not isinstance(data["model"], str) or data["model"] not in DELL_SELECTABLE_MODELS:
            raise ManifestError("PATTERN", "model")
        if not isinstance(data["catalogue_commit"], str) or not RE_COMMIT.fullmatch(data["catalogue_commit"]):
            raise ManifestError("PATTERN", "catalogue_commit")
        return UpdateRequest(rid, data["requested_by"], issue, hashlib.sha256(raw_bytes).hexdigest(),
                             data["instructions"], data["model"], data["catalogue_commit"])
    if not isinstance(data["instructions"], str) or data["instructions"] not in DELL_INSTRUCTIONS:
        raise ManifestError("PATTERN", "instructions")
    return UpdateRequest(rid, data["requested_by"], issue, hashlib.sha256(raw_bytes).hexdigest(),
                         data["instructions"])


def _read_catalogue(gh, commit: str) -> list[dict]:
    """The checked entries of the list at ``commit``: the v2 file, or the v1 file where v2 does not exist (yet)."""
    v2 = True
    try:
        raw = gh.read_file(CATALOGUE_V2_PATH, commit)
    except net.NetError as err:
        if err.status != 404:
            raise
        v2, raw = False, gh.read_file(CATALOGUE_PATH, commit)
    if not isinstance(raw, bytes) or len(raw) > 16384:
        raise SetupError("CATALOGUE_SIZE")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise SetupError("CATALOGUE_JSON") from err
    entries = data.get("entries") if isinstance(data, dict) else None
    if (not isinstance(data, dict) or set(data) != {"schema", "entries"}
            or data["schema"] != (CATALOGUE_V2_SCHEMA if v2 else CATALOGUE_SCHEMA)
            or not isinstance(entries, list) or not 1 <= len(entries) <= MAX_CATALOGUE_ENTRIES):
        raise SetupError("CATALOGUE_SHAPE")
    seen: set[str] = set()
    for e in entries:
        keys = set(e) if isinstance(e, dict) else set()
        if not {"label", "path", "sha256"} <= keys or keys - {"label", "path", "sha256"} - (CATALOGUE_V2_OPTIONAL if v2 else set()):
            raise SetupError("CATALOGUE_ENTRY")
        label, path, sha = e["label"], e["path"], e["sha256"]
        m = RE_CATALOGUE_FILE.fullmatch(path) if isinstance(path, str) else None
        if (not isinstance(label, str) or not RE_DELL_LABEL.fullmatch(label) or m is None
                or label != f"1.1-R{m.group(1)}" or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
                or label in seen):
            raise SetupError("CATALOGUE_ENTRY", str(label)[:20])
        seen.add(label)
        why, models, review = e.get("withdrawn"), e.get("eligible_models"), e.get("review")
        if ("withdrawn" in e and (not isinstance(why, str) or not 0 < len(why.strip()) <= 300)
                or "eligible_models" in e and (not isinstance(models, list) or not all(isinstance(x, str) for x in models))
                or "review" in e and (not isinstance(review, str) or not RE_REVIEW_FILE.fullmatch(review))):
            raise SetupError("CATALOGUE_ENTRY", label)
    return entries


def check_policy(gh, req: UpdateRequest, sha: str) -> str:
    """0.3.76: everything the list on main says NOW about the version and model asked for. Refuses with SetupError;
    returns the approval line that names the review ("" for a version pinned in this App, which has its own)."""
    head = gh.branch_head("main")
    entry = next((e for e in _read_catalogue(gh, head) if e["label"] == req.instructions), None)
    if entry is not None:
        if entry.get("withdrawn"):
            raise SetupError("VERSION_WITHDRAWN", f"{req.instructions}: {net.redact(entry['withdrawn'])[:120]}")
        if entry["sha256"] != sha:
            raise SetupError("TEXT_CHANGED_ON_MAIN", f"{req.instructions} on main is not the text of that commit")
        if "eligible_models" in entry and req.model not in entry["eligible_models"]:
            raise SetupError("MODEL_NOT_ELIGIBLE", f"{req.model} did not pass the graded test for {req.instructions}")
    if req.instructions in DELL_INSTRUCTIONS:
        return ""
    if entry is None:
        raise SetupError("NOT_ON_MAIN_NOW", f"{req.instructions} is no longer in the list on main")
    return check_review(gh, head, req.instructions, sha, entry.get("review"))


def check_review(gh, head: str, label: str, sha: str, path: str | None) -> str:
    """0.3.76 (MB-FABRIC-122): the owner's improvement prompt was run on exactly this text. The record on main names
    the version (title or header line), holds the text's SHA-256 and has every section of the full prompt."""
    fix = f"run the full improvement prompt on {label} and name its record in the list"
    older = REVIEWED_BEFORE_RULE.get(label)
    before_rule = older is not None and older[1] == sha and path in (None, older[0])
    if before_rule:
        path = older[0]
    if not path:
        raise SetupError("NO_REVIEW", f"{label} has no review record: {fix}")
    try:
        raw = gh.read_file(path, head)
    except net.NetError as err:
        if err.status != 404:
            raise
        raise SetupError("NO_REVIEW", f"the review record of {label} is not on main: {fix}") from err
    if not isinstance(raw, bytes) or not 0 < len(raw) <= MAX_REVIEW_BYTES:
        raise SetupError("REVIEW_SIZE", label)
    text = raw.decode("utf-8", errors="replace")
    title = next((line for line in text.splitlines() if line.startswith("# ")), "")
    named = " ".join([title] + RE_REVIEW_HEADER.findall(text))
    if not re.search(rf"(?<![0-9A-Za-z.\-]){re.escape(label)}(?![0-9A-Za-z\-]|\.[0-9])", named):
        raise SetupError("REVIEW_NOT_FOR_IT", f"the record does not name {label}: {fix}")
    if sha not in text:
        raise SetupError("REVIEW_OTHER_TEXT", f"the record does not hold the fingerprint of this text: {fix}")
    name = path.rsplit("/", 1)[-1]
    if before_rule:
        return f"- reviewed: {name} (before the full-review rule)"
    missing = [n for n in range(REVIEW_SECTIONS) if not re.search(rf"^##+\s+{n}\.\s+\S", text, re.MULTILINE)]
    if missing:
        raise SetupError("REVIEW_NOT_FULL", f"section(s) {', '.join(map(str, missing))} missing: {fix}")
    return f"- reviewed: {name}"


def load_catalogue(gh, commit: str) -> dict:
    """0.3.72: read the catalogue and every text it lists at ``commit`` (which must be on main), check each, and
    register them for this run. Returns {label: (path, sha256, lines)}. Any mismatch refuses; nothing is registered."""
    if not RE_COMMIT.fullmatch(commit or ""):
        raise SetupError("CATALOGUE_COMMIT")
    if not gh.is_ancestor(commit, "main"):
        raise SetupError("CATALOGUE_NOT_ON_MAIN", "the catalogue commit is not on main")
    entries = _read_catalogue(gh, commit)
    texts: dict[str, str] = {}
    shown: dict[str, tuple] = {}
    for e in entries:
        label, path, sha = e["label"], e["path"], e["sha256"]
        body = gh.read_file(path, commit)
        if not isinstance(body, bytes) or not 0 < len(body) <= DELL_MAX_TEXT:
            raise SetupError("CATALOGUE_TEXT_SIZE", label)
        if hashlib.sha256(body).hexdigest() != sha:
            raise SetupError("CATALOGUE_TEXT_HASH", label)
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError as err:
            raise SetupError("CATALOGUE_TEXT_UTF8", label) from err
        if label in DELL_INSTRUCTIONS:
            # a pinned version keeps its pinned bytes; the App's copy wins. 0.3.73 (F4): a catalogue that lists a
            # pinned label with other bytes contradicts this App, so the whole catalogue is refused.
            if sha != DELL_INSTRUCTIONS[label][1]:
                raise SetupError("CATALOGUE_TEXT_HASH", label)
            continue
        texts[label] = text
        shown[label] = (path, sha, text.count("\n") + 1)
    register_dell_texts(texts)
    return shown


def _suggested(field: dict):
    return (field.get("description") or {}).get("suggested_value")


def check_reconfigure_form(form: dict, target_model: str = DELL_MODEL) -> tuple[str, str]:
    """Read the re-configure form before saving. Returns (the approved version the agent holds now, its model).
    0.3.72: the model now in use must be one of DELL_MODELS, and ``target_model`` must be listed as downloaded."""
    fields = form.get("data_schema")
    if not isinstance(fields, list) or not all(isinstance(f, dict) for f in fields):
        raise SetupError("FORM_SHAPE")
    by_name = {str(f.get("name")): f for f in fields}
    names = set(by_name)
    required = {n for n, f in by_name.items() if f.get("required")}
    if not names <= RECONFIGURE_FIELDS:
        raise SetupError("FORM_UNKNOWN_FIELD", ",".join(sorted(names - RECONFIGURE_FIELDS))[:120])
    if required != RECONFIGURE_REQUIRED:
        raise SetupError("FORM_REQUIRED_CHANGED", ",".join(sorted(required ^ RECONFIGURE_REQUIRED))[:120])
    options = ((by_name["model"].get("selector") or {}).get("select") or {}).get("options")
    if not isinstance(options, list):
        raise SetupError("FORM_MODEL_LIST")
    downloaded = {o.get("value") for o in options
                  if isinstance(o, dict) and str(o.get("label", "")).endswith(" (downloaded)")}
    if target_model not in DELL_MODELS or target_model not in downloaded:
        raise SetupError("MODEL_NOT_ON_DELL", f"{len(downloaded)} downloaded model(s) listed")
    model_now = _suggested(by_name["model"])
    if model_now not in DELL_MODELS:
        raise SetupError("MODEL_CHANGED", "the agent does not use a reviewed model now")
    if "llm_hass_api" in by_name and _suggested(by_name["llm_hass_api"]):
        raise SetupError("CONTROL_SELECTED", "the agent has AI tools selected now")
    current = dell_instructions_version(_suggested(by_name.get("prompt", {})))
    if current is None:
        raise SetupError("INSTRUCTIONS_NOT_RECOGNISED", "the agent's instructions are not an approved version")
    return current, model_now


def find_agent(ha) -> tuple[str, str, str]:
    """(entry_id, subentry_id, entity_id) of the one Dell agent, or SetupError."""
    rows = [e for e in ha.ws_once({"type": "config/entity_registry/list"}, timeout=60) or []
            if isinstance(e, dict) and e.get("platform") == DELL_DOMAIN
            and RE_CONVERSATION_ENTITY.fullmatch(str(e.get("entity_id")))]
    if len(rows) != 1:
        raise SetupError("AGENT_NOT_FOUND" if not rows else "AGENT_NOT_UNIQUE", f"{len(rows)} Ollama agent(s)")
    row = rows[0]
    entry, sub = str(row.get("config_entry_id")), str(row.get("config_subentry_id"))
    if not RE_ENTRY_ID.fullmatch(entry) or not RE_ENTRY_ID.fullmatch(sub):
        raise SetupError("AGENT_IDS_SHAPE")
    subs = ha.ws_once({"type": "config_entries/subentries/list", "entry_id": entry}) or []
    match = [s for s in subs if isinstance(s, dict) and s.get("subentry_id") == sub]
    if len(match) != 1 or match[0].get("title") != DELL_AGENT_NAME or match[0].get("subentry_type") != "conversation":
        raise SetupError("AGENT_NOT_THE_DELL", "the Ollama agent is not \"House Brain (Dell)\"")
    return entry, sub, str(row["entity_id"])


def _save(ha, entry: str, sub: str, version: str, model: str = DELL_MODEL) -> tuple[str, str]:
    """One re-configure run: open the form, check it, save ``version`` with ``model``. Returns what was found."""
    form = _expect(ha.subentry_flow(None, {"handler": [entry, "conversation"], "subentry_id": sub}), "form",
                   "set_options")
    flow = _flow_id(form, RE_SUBENTRY_FLOW_ID)
    found = check_reconfigure_form(form, model)
    saved = ha.subentry_flow(flow, dell_reconfigure_body(version, model))
    if saved.get("type") != "abort" or saved.get("reason") != "reconfigure_successful":
        raise SetupError("AGENT_NOT_SAVED", f"{saved.get('type')}/{saved.get('step_id') or saved.get('reason')}")
    return found


def _ready_without_control(ha, agent: str, sleep, monotonic) -> None:
    deadline = monotonic() + VERIFY_SECONDS
    while True:
        state = ha.get_state(agent) or {}
        features = (state.get("attributes") or {}).get("supported_features")
        if isinstance(features, int) and state.get("state") != "unavailable":
            if features & CONTROL_FEATURE:
                raise SetupError("CONTROL_ON", f"supported_features={features}")
            return
        if monotonic() > deadline:
            raise SetupError("AGENT_NOT_READY", f"state={state.get('state')}")
        sleep(1.0)


def update(ha, version: str, sleep=time.sleep, monotonic=time.monotonic, progress: dict | None = None,
           model: str = DELL_MODEL) -> dict:
    facts: dict = progress if progress is not None else {}
    dell_reconfigure_body(version, model)   # refuses before any call if those bytes are not the approved ones
    entry, sub, agent = find_agent(ha)
    facts["agent"] = agent
    # Read first, so "already current" changes nothing.
    form = _expect(ha.subentry_flow(None, {"handler": [entry, "conversation"], "subentry_id": sub}), "form",
                   "set_options")
    found, model_now = check_reconfigure_form(form, model)
    facts["before"] = found
    if model_now != model or model != DELL_MODEL:
        facts["model_before"], facts["model"] = model_now, model
    if found == version and model_now == model:
        facts["unchanged"] = True
        return facts
    facts["saved_from"] = found        # the caller restores this approved version if a later step fails
    facts["saved_model_from"] = model_now
    facts["ids"] = (entry, sub)
    saved = ha.subentry_flow(_flow_id(form, RE_SUBENTRY_FLOW_ID), dell_reconfigure_body(version, model))
    if saved.get("type") != "abort" or saved.get("reason") != "reconfigure_successful":
        raise SetupError("AGENT_NOT_SAVED", f"{saved.get('type')}/{saved.get('step_id') or saved.get('reason')}")
    facts["after"] = version
    _ready_without_control(ha, agent, sleep, monotonic)
    facts["control"] = "none"
    answer = _answer_text(ha.conversation_check(agent))
    if not answer:
        raise SetupError("NO_ANSWER")
    facts["first_answer"] = answer[:MAX_ANSWER_CHARS]
    return facts


def run(engine, req: UpdateRequest, dry_run: bool):
    """0.3.73 (MB-FABRIC-119 F3): the catalogue texts registered for this run are cleared when it ends, whatever the
    outcome, so they are registered for one run only (as the 0.3.72 design said) and no later run, guard or restart
    depends on what an earlier request read."""
    try:
        return _run(engine, req, dry_run)
    finally:
        register_dell_texts({})


def _run(engine, req: UpdateRequest, dry_run: bool):
    from .engine import REJECTED, TIMED_OUT, Result

    engine.j.audit(req.request_id, "RECEIVED", digest=req.digest, requested_by=req.requested_by,
                   kind="dell_ai_update")
    source, review_line = "pinned in this App", ""
    try:
        if req.catalogue_commit:
            shown = load_catalogue(engine.gh, req.catalogue_commit)
            if req.instructions not in shown and req.instructions not in DELL_INSTRUCTIONS:
                raise SetupError("NOT_IN_CATALOGUE", req.instructions)
            if req.instructions in shown:
                path, sha, lines = shown[req.instructions]
                source = f"{path.rsplit('/', 1)[-1]}, {lines} lines, from main at {req.catalogue_commit[:10]}"
            else:
                sha = DELL_INSTRUCTIONS[req.instructions][1]
            review_line = check_policy(engine.gh, req, sha)
        else:
            sha = DELL_INSTRUCTIONS[req.instructions][1]
        dell_reconfigure_body(req.instructions, req.model)
    except Exception as err:  # noqa: BLE001 - nothing was asked or changed
        return Result(UPDATE_FAILED, [f"stopped before asking: {net.redact(str(err))[:200]}"],
                      {"error": getattr(err, "code", type(err).__name__)})
    model_line = f"- model {req.model} (passed the Dell's graded test)"   # 0.3.73 F1: only an eligible model
    message = (f"{req.request_id} from {req.requested_by}\nChange the instructions of the Dell's AI "
               f"(\"{DELL_AGENT_NAME}\") to version {req.instructions} (SHA-256 {sha[:12]}; {source}).\n"
               + (f"{review_line}\n" if review_line else "") +
               f"{model_line}, still NO device control\n- nothing is downloaded\n- ask it one test question; "
               "if it does not answer, the old instructions are put back\nNo files, no restart.")
    outcome = engine._ask(req.request_id, "DEPLOY", "House Brain Deployer: update the Dell's AI instructions?",
                          message, engine.s.timing.approval_timeout)
    if outcome != approval.APPROVE:
        return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome])
    if dry_run:
        return Result("DRY_RUN_OK", ["Dry-run mode: nothing was changed."],
                      {"would_do": ["read the agent's form", f"save instructions {req.instructions}",
                                    "one test question"]})
    progress: dict = {}
    try:
        facts = update(engine.ha, req.instructions, progress=progress, model=req.model)
    except Exception as err:  # noqa: BLE001 - every failure is reported, and undone when something was saved
        reasons = [f"update stopped: {net.redact(str(err))[:300]}"]
        old, ids = progress.get("saved_from"), progress.get("ids")
        if old and ids and progress.get("after"):
            try:
                _save(engine.ha, ids[0], ids[1], old, progress.get("saved_model_from") or DELL_MODEL)
                reasons.append(f"the instructions were put back to {old}")
                progress["restored"] = old
            except Exception as undo_err:  # noqa: BLE001
                reasons.append(f"UNDO FAILED: put instructions {old} back by hand ({str(undo_err)[:120]})")
        facts = {k: v for k, v in progress.items() if k != "ids"}
        facts["error"] = getattr(err, "code", type(err).__name__)
        return Result(UPDATE_FAILED, reasons, facts)
    facts.pop("ids", None)
    if facts.pop("unchanged", False):
        return Result(ALREADY_CURRENT, [f"The Dell's AI already uses instructions {req.instructions}; nothing changed."],
                      facts)
    return Result(UPDATE_DONE, [f"The Dell's AI now uses instructions {req.instructions}. It explains; it cannot "
                                "switch anything."], facts)
