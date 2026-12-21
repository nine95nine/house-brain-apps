"""House Brain Dell AI set-up in Home Assistant (0.3.65, MB-HOST-11). One closed request kind, no caller values.

Owner pop-ups 2026-12-20 (Claude chat "Dell laptop setup", ~23:15 Arizona): "Yes, build it (Recommended)" for the
one-tap set-up of the Dell agent, and "Approve 1.1-R2 (Recommended)" for its instructions bytes. Design review:
``docs/validation/DELL_P3_HA_OLLAMA_AGENT_DESIGN_REVIEW_2026-12-20.md`` (findings G1, G2, G11).

``house_brain_dell_ai_setup_request.v1``
    After the owner's approval, and only then, through Home Assistant's own config flows:
      1. adds the Ollama integration for the Dell (the request's ``dell_url``, accepted only when its SHA-256 is
         ``ha.DELL_URL_SHA256``; no API key). Home Assistant itself checks it can reach the Dell (it lists the
         models) before it creates the entry;
      2. opens a NEW conversation agent form and reads it: the form may hold only the known fields (G11), and the
         pinned model must be listed as "(downloaded)" (G2: a model that is not on the Dell would be DOWNLOADED on
         save). Otherwise it stops before saving anything;
      3. saves the agent with the owner-approved instructions, the pinned model and NO ``llm_hass_api`` key, so it has
         no AI tools (G1); checks the agent does not report the CONTROL feature;
      4. asks the agent one fixed question and requires a non-empty spoken answer (the answer is reported, never acted
         on);
      5. creates the "House Brain (Dell)" Assist pipeline with that agent, copying the language and voice settings of
         the preferred pipeline (no wake word, Home Assistant's own sentence matching off). It does NOT become the
         preferred pipeline.
    Any failure after step 1 deletes the entry this run created (fail closed). Every body is pinned by
    ``ha._body_guard`` / ``ha._ws_guard``; nothing here can name another integration, URL, model or pipeline.
"""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass

from . import approval, net
from .companion_setup import CONTROL_FEATURE, RE_CONFIG_FLOW_ID, RE_SUBENTRY_FLOW_ID, SetupError, _expect, _flow_id
from .ha import (DELL_AGENT_NAME, DELL_DOMAIN, DELL_FORM_FIELDS,
                 DELL_FORM_REQUIRED, DELL_MODEL, DELL_PIPELINE, PIPELINE_KEYS, RE_CONVERSATION_ENTITY,
                 RE_ENTRY_ID, dell_subentry_body, dell_url_ok)
from .manifest import RE_REQUEST_ID, REQUESTERS, ManifestError

SCHEMA = "house_brain_dell_ai_setup_request.v1"
SETUP_DONE = "DELL_AI_SETUP_DONE"
SETUP_FAILED = "DELL_AI_SETUP_FAILED"
ALREADY_SET_UP = "DELL_AI_ALREADY_SET_UP"
VERIFY_SECONDS = 30.0
MAX_ANSWER_CHARS = 300


@dataclass(frozen=True)
class DellRequest:
    request_id: str
    requested_by: str
    tracking_issue: int
    digest: str
    url: str


def is_request(raw_bytes: bytes) -> bool:
    try:
        data = json.loads(raw_bytes.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return False
    return isinstance(data, dict) and data.get("schema") == SCHEMA


def parse(raw_bytes: bytes) -> DellRequest:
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
    required = {"schema", "request_id", "requested_by", "tracking_issue", "dell_url"}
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
    if not dell_url_ok(data["dell_url"]):
        raise ManifestError("PATTERN", "dell_url")
    return DellRequest(rid, data["requested_by"], issue, hashlib.sha256(raw_bytes).hexdigest(), data["dell_url"])


def check_form(form: dict) -> None:
    """G11 + G2: the agent form holds only known fields, requires no unknown one, and lists the pinned model as
    already downloaded. ``data_schema`` is Home Assistant's serialized voluptuous schema (a list of fields)."""
    fields = form.get("data_schema")
    if not isinstance(fields, list) or not all(isinstance(f, dict) for f in fields):
        raise SetupError("FORM_SHAPE")
    names = {str(f.get("name")) for f in fields}
    required = {str(f.get("name")) for f in fields if f.get("required")}
    if not names <= DELL_FORM_FIELDS:
        raise SetupError("FORM_UNKNOWN_FIELD", ",".join(sorted(names - DELL_FORM_FIELDS))[:120])
    if not required <= DELL_FORM_REQUIRED or not DELL_FORM_REQUIRED <= names:
        raise SetupError("FORM_REQUIRED_CHANGED", ",".join(sorted(required ^ DELL_FORM_REQUIRED))[:120])
    model = next(f for f in fields if f.get("name") == "model")
    options = ((model.get("selector") or {}).get("select") or {}).get("options")
    if not isinstance(options, list):
        raise SetupError("FORM_MODEL_LIST")
    downloaded = {o.get("value") for o in options
                  if isinstance(o, dict) and str(o.get("label", "")).endswith(" (downloaded)")}
    if DELL_MODEL not in downloaded:
        raise SetupError("MODEL_NOT_ON_DELL", f"{len(downloaded)} downloaded model(s) listed")


def _answer_text(result: dict) -> str:
    response = (result.get("service_response") or {}).get("response") or {}
    speech = ((response.get("speech") or {}).get("plain") or {}).get("speech")
    return speech.strip() if isinstance(speech, str) else ""


def setup(ha, url: str, sleep=time.sleep, monotonic=time.monotonic, progress: dict | None = None) -> dict:
    """The five steps above. Returns facts; raises SetupError. ``progress`` is filled as steps finish, so the caller
    can delete ``progress['entry_id']`` when a later step fails."""
    facts: dict = progress if progress is not None else {}
    body = dell_subentry_body()   # refuses before any call if the instructions are not the approved bytes
    # 1. server: Home Assistant lists the Dell's models before it creates the entry
    first = _expect(ha.config_flow(None, {"handler": DELL_DOMAIN, "show_advanced_options": False}), "form", "user")
    flow = _flow_id(first, RE_CONFIG_FLOW_ID)
    server = ha.config_flow(flow, {"url": url})
    if server.get("type") == "abort" and server.get("reason") == "already_configured":
        raise SetupError("ALREADY_CONFIGURED")
    if server.get("type") == "form" and (server.get("errors") or {}).get("base") == "cannot_connect":
        raise SetupError("DELL_UNREACHABLE", "Home Assistant could not reach the Dell's AI")
    created = _expect(server, "create_entry")
    entry_id = (created.get("result") or {}).get("entry_id")
    if not isinstance(entry_id, str) or not RE_ENTRY_ID.fullmatch(entry_id):
        raise SetupError("ENTRY_ID_SHAPE")
    facts["entry_id"] = entry_id
    # 2. the agent form, read before anything is saved
    form = _expect(ha.subentry_flow(None, {"handler": [entry_id, "conversation"]}), "form", "set_options")
    sub_flow = _flow_id(form, RE_SUBENTRY_FLOW_ID)
    check_form(form)
    facts["model"] = DELL_MODEL
    # 3. save the agent: approved instructions, pinned model, no AI tools
    saved = ha.subentry_flow(sub_flow, body)
    if saved.get("type") != "create_entry":
        raise SetupError("AGENT_NOT_SAVED", f"{saved.get('type')}/{saved.get('step_id') or saved.get('reason')}")
    entities = [e for e in ha.ws_once({"type": "config/entity_registry/list"}, timeout=60) or []
                if isinstance(e, dict) and e.get("config_entry_id") == entry_id
                and RE_CONVERSATION_ENTITY.fullmatch(str(e.get("entity_id")))]
    if len(entities) != 1:
        raise SetupError("AGENT_NOT_FOUND")
    agent = entities[0]["entity_id"]
    facts["agent"] = agent
    deadline = monotonic() + VERIFY_SECONDS
    while True:
        state = ha.get_state(agent) or {}
        features = (state.get("attributes") or {}).get("supported_features")
        if isinstance(features, int) and state.get("state") != "unavailable":
            if features & CONTROL_FEATURE:
                raise SetupError("CONTROL_ON", f"supported_features={features}")
            break
        if monotonic() > deadline:
            raise SetupError("AGENT_NOT_READY", f"state={state.get('state')}")
        sleep(1.0)
    facts["control"] = "none"
    # 4. one fixed question; a non-empty answer proves the Dell answers through Home Assistant
    answer = _answer_text(ha.conversation_check(agent))
    if not answer:
        raise SetupError("NO_ANSWER")
    facts["first_answer"] = answer[:MAX_ANSWER_CHARS]
    # 5. pipeline (never made the preferred one)
    listed = ha.ws_once({"type": "assist_pipeline/pipeline/list"}) or {}
    pipelines = [p for p in listed.get("pipelines") or [] if isinstance(p, dict)]
    existing = [p for p in pipelines if p.get("name") == DELL_PIPELINE]
    if existing:
        facts["pipeline"] = {"id": existing[0].get("id"), "created": False}
        return facts
    preferred = next((p for p in pipelines if p.get("id") == listed.get("preferred_pipeline")), {})
    lang = preferred.get("language") or "en"
    pipeline = {
        "conversation_engine": agent, "conversation_language": preferred.get("conversation_language") or lang,
        "language": lang, "name": DELL_PIPELINE,
        "stt_engine": preferred.get("stt_engine"), "stt_language": preferred.get("stt_language"),
        "tts_engine": preferred.get("tts_engine"), "tts_language": preferred.get("tts_language"),
        "tts_voice": preferred.get("tts_voice"), "wake_word_entity": None, "wake_word_id": None,
        "prefer_local_intents": False,
    }
    if set(pipeline) != PIPELINE_KEYS:
        raise SetupError("PIPELINE_FIELDS")
    made = ha.ws_once({"type": "assist_pipeline/pipeline/create", **pipeline}) or {}
    facts["pipeline"] = {"id": made.get("id"), "created": True}
    return facts


def run(engine, req: DellRequest, dry_run: bool):
    from .engine import REJECTED, TIMED_OUT, Result

    engine.j.audit(req.request_id, "RECEIVED", digest=req.digest, requested_by=req.requested_by, kind="dell_ai_setup")
    try:
        dell_subentry_body()
    except Exception as err:  # noqa: BLE001 - the approved instructions file is part of this App's own source
        return Result(SETUP_FAILED, [f"stopped before asking: {str(err)[:200]}"])
    message = (f"{req.request_id} from {req.requested_by}\nConnect Home Assistant to the AI on the Dell laptop:\n"
               f"- add Ollama for {req.url}\n"
               f"- add the agent \"{DELL_AGENT_NAME}\" (model {DELL_MODEL}), explain only: NO device control\n"
               "- it stops if that model is not already on the Dell (nothing is downloaded)\n"
               "- ask it one test question\n"
               f"- add the voice assistant \"{DELL_PIPELINE}\" (not made the default)\nNo files, no restart.")
    outcome = engine._ask(req.request_id, "DEPLOY", "House Brain Deployer: connect the Dell's AI?", message,
                          engine.s.timing.approval_timeout)
    if outcome != approval.APPROVE:
        return Result(REJECTED if outcome == approval.REJECT else TIMED_OUT, [outcome])
    if dry_run:
        return Result("DRY_RUN_OK", ["Dry-run mode: nothing was set up."],
                      {"would_do": ["Ollama entry for the Dell", "agent without control", "one test question",
                                    "pipeline"]})
    progress: dict = {}
    try:
        facts = setup(engine.ha, req.url, progress=progress)
    except Exception as err:  # noqa: BLE001 - every failure is reported and undone, never retried
        if isinstance(err, SetupError) and err.code == "ALREADY_CONFIGURED":
            return Result(ALREADY_SET_UP, ["An Ollama entry for the Dell already exists; nothing changed."], {})
        reasons = [f"setup stopped: {net.redact(str(err))[:300]}"]
        entry = progress.get("entry_id")
        if entry:
            try:
                engine.ha.delete_entry(entry)
                reasons.append(f"the new Ollama entry {entry} was deleted again (nothing left behind)")
            except Exception as undo_err:  # noqa: BLE001
                reasons.append(f"UNDO FAILED: delete Ollama entry {entry} by hand ({str(undo_err)[:120]})")
        facts = {k: v for k, v in progress.items() if k != "entry_id"}
        facts["error"] = getattr(err, "code", type(err).__name__)
        return Result(SETUP_FAILED, reasons, facts)
    facts.pop("entry_id", None)
    return Result(SETUP_DONE, ["The Dell's AI is connected. In the Home Assistant app: Assist, choose "
                               f"\"{DELL_PIPELINE}\". It explains; it cannot switch anything."], facts)
