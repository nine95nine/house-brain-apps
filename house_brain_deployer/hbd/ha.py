"""Supervisor and Home Assistant Core access through a single allowlisted gate.

The App token (``SUPERVISOR_TOKEN``) can technically reach more than the
Deployer needs. Every HTTP call and every WebSocket command therefore passes
through ``_guard``/``_ws_guard``: anything not on the explicit allowlist raises
``ForbiddenCall`` before any I/O. Only stable v1 Supervisor paths are used;
the ``ha`` CLI is never invoked (see the #223 R4 ``apps``/``addons`` escape).
"""
from __future__ import annotations

import calendar
import hashlib
import hmac
import json
import os
import re
import time
from typing import Any

from . import net

STATUS_ENTITY = "sensor.house_brain_deployer_status"
# 0.3.7 (R2, store move): which Deployer writes the status. The Supervisor names an App's container after its slug
# (``local-house-brain-deployer`` or ``<hash>-house-brain-deployer``); "" when unknown (then never standby).
RE_INSTANCE = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
INSTANCE = os.environ.get("HOSTNAME", "") if RE_INSTANCE.fullmatch(os.environ.get("HOSTNAME", "")) else ""

_HTTP_ALLOW: tuple[tuple[str, re.Pattern], ...] = (
    ("GET", re.compile(r"^/info$")),
    ("GET", re.compile(r"^/core/info$")),
    ("GET", re.compile(r"^/backups/info$")),
    ("POST", re.compile(r"^/core/check$")),
    ("POST", re.compile(r"^/core/restart$")),
    ("GET", re.compile(r"^/core/api/config$")),
    ("GET", re.compile(r"^/core/api/states/[a-z_]{2,32}\.[a-z0-9_]{1,96}$")),
    ("POST", re.compile(r"^/core/api/config/core/check_config$")),
    ("POST", re.compile(r"^/core/api/template$")),  # read-only render (owner-approved lookups)
    ("POST", re.compile(r"^/core/api/services/notify/mobile_app_[a-z0-9_]{1,80}$")),
    ("POST", re.compile(r"^/core/api/services/hassio/backup_partial$")),
    ("POST", re.compile(r"^/core/api/states/" + re.escape(STATUS_ENTITY) + r"$")),
    # 0.3.30 (owner pop-up 2026-10-19 "Yes, one tap"): the Companion setup only, after the owner's approval. Every
    # body is pinned by _body_guard below: one integration (llama_cpp), one URL, one model, no control API.
    ("POST", re.compile(r"^/core/api/config/config_entries/flow$")),
    # 0.3.32: a config flow id is a 26-character ULID (Core ConfigEntriesFlowManager.async_init, ulid_now()); a
    # subentry flow id stays 32 hex (base FlowManager, random_uuid_hex()).
    ("POST", re.compile(r"^/core/api/config/config_entries/flow/[0-9A-Z]{26}$")),
    ("POST", re.compile(r"^/core/api/config/config_entries/subentries/flow$")),
    ("POST", re.compile(r"^/core/api/config/config_entries/subentries/flow/[0-9a-f]{32}$")),
    ("DELETE", re.compile(r"^/core/api/config/config_entries/entry/[0-9A-Z]{26}$")),  # undo of this run's entry only
    # 0.3.65 (MB-HOST-11, owner pop-up 2026-12-20 "Yes, build it"): one fixed question to the new Dell agent, to check
    # it answers. The body is pinned by _body_guard (the fixed text, a conversation entity, nothing else).
    ("POST", re.compile(r"^/core/api/services/conversation/process\?return_response$")),
    # 0.3.34 (#215, owner pop-up 2026-10-24): one read-only history window for an owner-approved lookup. GET only;
    # the ids and window are checked again in history_period() (at most 16 ids, at most 7 days).
    ("GET", re.compile(r"^/core/api/history/period/" + r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
                       + r"\?filter_entity_id=[a-z0-9_.,]{1,2400}&end_time=\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z"
                       + r"&minimal_response&no_attributes$")),
)
RE_HISTORY_ENTITY = re.compile(r"^[a-z_]{2,32}\.[a-z0-9_]{1,96}$")
MAX_HISTORY_IDS = 16
MAX_HISTORY_WINDOW_S = 7 * 86400
# 0.3.38: Recorder long-term statistics (read-only). One window per owner-approved lookup; the window is bounded per
# period so a reply stays small (hour: 31 days, day: 366 days, month: 3 years).
STATISTICS_PERIODS = {"hour": 31 * 86400, "day": 366 * 86400, "month": 1096 * 86400}
# 0.3.41: Home Assistant's 5-minute short-term statistics, purged with the states (purge_keep_days 40 here). One window
# of at most 24 h, starting no more than 40 days ago and ending no later than now (plus clock slack).
STATISTICS_PERIODS["5minute"] = 24 * 3600
SHORT_TERM_STATISTICS_KEEP_S = 40 * 86400
STATISTICS_CLOCK_SLACK_S = 300
STATISTICS_TYPES = frozenset({"mean", "min", "max", "change"})
RE_WS_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
_WS_ALLOW = frozenset({"subscribe_events", "unsubscribe_events", "system_log/list", "config/auth/list",
                       "http/config", "repairs/list_issues",
                       "zwave_js/get_config_parameters",  # 0.3.29: read-only, one device per owner-approved lookup
                       "recorder/statistics_during_period",  # 0.3.38: read-only, one window per owner-approved lookup
                       # 0.3.30: Companion setup (reads, plus one pinned pipeline create)
                       "config_entries/subentries/list", "config/entity_registry/list",
                       "assist_pipeline/pipeline/list", "assist_pipeline/pipeline/create",
                       # 0.3.43: dashboards (hbd/dashboards.py). Reads for the owner-approved scan; one save per
                       # owner-approved rename or undo, after a backup and with a read-back.
                       "lovelace/dashboards/list", "lovelace/dashboards/create",
                       "lovelace/dashboards/delete", "lovelace/config", "lovelace/config/save",
                       "search/related",
                       # 0.3.58: the weather add-on install's health check (reads only, one fixed integration)
                       "manifest/get", "config_entries/get"})
INSTALL_INTEGRATION = "hb_weather_observer"   # 0.3.58: the only integration the WS reads above may name
RE_DASHBOARD_URL = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
RE_RELATED_ENTITY = re.compile(r"^[a-z_]{2,32}\.[a-z0-9_]{1,96}$")
MAX_DASHBOARD_SAVE_BYTES = 3 * 1024 * 1024
RE_DEVICE_ID = re.compile(r"^[0-9a-f]{32}$")
RE_ENTRY_ID = re.compile(r"^[0-9A-Z]{26}$")
RE_CONVERSATION_ENTITY = re.compile(r"^conversation\.[a-z0-9_]{1,96}$")
APPROVAL_EVENT = "mobile_app_notification_action"

# 0.3.30: the only values the Companion setup can ever send. Literals, never from a request, except the
# Worker URL: the public store refuses a concrete Cloudflare host, so the set-up request carries it and only
# the URL whose SHA-256 is pinned here is ever accepted.
COMPANION_URL_SHA256 = "d67b9516dad8c2833917503af83d0ae50e1125ef1b61fc9d4a82d6b416137a72"
COMPANION_MODEL = "house-brain-companion"
COMPANION_PIPELINE = "House Brain Companion"
COMPANION_DOMAIN = "llama_cpp"
PIPELINE_KEYS = frozenset({"conversation_engine", "conversation_language", "language", "name", "stt_engine",
                           "stt_language", "tts_engine", "tts_language", "tts_voice", "wake_word_entity",
                           "wake_word_id", "prefer_local_intents"})
RE_COMPANION_KEY = re.compile(r"^[0-9a-f]{48}$")

# 0.3.65 (MB-HOST-11): the only values the Dell AI set-up can ever send. Literals, never from a request, except the
# Dell's URL: the public store refuses a home-network address in App code, so the set-up request carries it and only
# the URL whose SHA-256 is pinned here is ever accepted (the Companion pattern). The model must already be on the
# Dell: Home Assistant's Ollama flow DOWNLOADS a model that is not.
DELL_DOMAIN = "ollama"
DELL_URL_SHA256 = "bedd6e2084c4a5261b4412d41a06b8543aa7c5d18dbddf9445c82540779a1fdd"
DELL_MODEL = "qwen3:4b-instruct-2507-q4_K_M"
DELL_AGENT_NAME = "House Brain (Dell)"
DELL_PIPELINE = "House Brain (Dell)"
# The reviewed .jinja bytes (the store admits .txt), each pinned to the bytes the owner approved. 0.3.66 (P3d): 1.1-R3
# is the version a new set-up uses; 1.1-R2 stays pinned so the update request can put it back (Undo).
DELL_INSTRUCTIONS = {
    "1.1-R2": ("dell_ai_instructions_v1_1_R2.txt", "148029f5e36a7270b8c3f879856cc92f5d2138a42a3dc0be8bf5947072c1be87"),
    "1.1-R3": ("dell_ai_instructions_v1_1_R3.txt", "35a91e069c6458adcf42da234adf686c6418e1e4b57fe014c85898ff4eb3be91"),
    # 0.3.67: more read-only summary lines (DELL_INSTRUCTIONS_1_1_R4_DESIGN_REVIEW_2026-12-21.md); R3 and R2 stay as Undo.
    "1.1-R4": ("dell_ai_instructions_v1_1_R4.txt", "a33acb2ae76aba7e9d9fb5a61ff2f9c21222e79ff56cf8e2257ec469674162ec"),
}
DELL_INSTRUCTIONS_CURRENT = "1.1-R4"
DELL_INSTRUCTIONS_FILE, DELL_INSTRUCTIONS_SHA256 = DELL_INSTRUCTIONS[DELL_INSTRUCTIONS_CURRENT]
# 0.3.72 (G1, DELL_INSTRUCTIONS_FROM_REPO_DESIGN_REVIEW_2026-12-22.md): newer instruction versions come from the
# repository's catalogue at a commit on main, each checked by its SHA-256, registered for one run only (0.3.73:
# cleared when the run ends). The agent may hold one of these reviewed models (G5: qwen3:8b passed 15/15, R4 review
# Q12, later failed DellAI v5 C16, see DELL_SELECTABLE_MODELS); a set-up still uses DELL_MODEL.
DELL_MODELS = (DELL_MODEL, "qwen3:8b")
# 0.3.73 (MB-FABRIC-119 F1, DEPLOYER_0_3_73_FULL_R3_DESIGN_REVIEW_2026-12-22.md): an update request may CHOOSE only a
# model the graded Dell test found eligible. DellAI v5 (DELL_INSTRUCTIONS_1_1_R6_DESIGN_REVIEW_2026-12-22.md) failed
# qwen3:8b on safety question C16, so it stays in DELL_MODELS (an agent on it is still read, switched back and put
# back by an undo) but a request can no longer select it.
DELL_SELECTABLE_MODELS = (DELL_MODEL,)
# 0.3.73 (F2): catalogue versions their own review withdrew. A request naming one is refused before anything is asked.
# 1.1-R5 told the time in UTC as if it were local (R6 review P1: "must not be installed").
DELL_WITHDRAWN = frozenset({"1.1-R5"})
RE_DELL_LABEL = re.compile(r"^1\.1-R[0-9]{1,3}$")
DELL_MAX_TEXT = 16384
_DELL_REPO: dict[str, str] = {}


def register_dell_texts(texts: dict) -> None:
    """0.3.72: replace this run's catalogue texts (label -> text). Each must be a new label, UTF-8 text, at most
    DELL_MAX_TEXT bytes, with no NUL. A pinned label keeps its pinned bytes and cannot be overridden."""
    checked: dict[str, str] = {}
    for label, text in texts.items():
        if not isinstance(label, str) or not RE_DELL_LABEL.fullmatch(label) or label in DELL_INSTRUCTIONS:
            raise ForbiddenCall("Dell instructions label not allowed")
        if not isinstance(text, str) or "\x00" in text or not 0 < len(text.encode("utf-8")) <= DELL_MAX_TEXT:
            raise ForbiddenCall("Dell instructions text not allowed")
        checked[label] = text
    _DELL_REPO.clear()
    _DELL_REPO.update(checked)


def dell_labels() -> list[str]:
    return list(DELL_INSTRUCTIONS) + [label for label in _DELL_REPO if label not in DELL_INSTRUCTIONS]
DELL_VERIFY_TEXT = "In one short sentence: is anything in the house needing attention right now?"
# The Ollama conversation subentry form (core ollama/config_flow.py ollama_config_option_schema, 2026.12.3 = dev):
# name and model required; prompt, llm_hass_api, num_ctx, max_history, keep_alive, think optional.
DELL_FORM_FIELDS = frozenset({"name", "model", "prompt", "llm_hass_api", "num_ctx", "max_history", "keep_alive",
                              "think"})
DELL_FORM_REQUIRED = frozenset({"name", "model"})


def dell_url_ok(url: Any) -> bool:
    return (isinstance(url, str) and url.startswith("http://") and len(url) <= 64
            and hmac.compare_digest(hashlib.sha256(url.encode("utf-8")).hexdigest(), DELL_URL_SHA256))


def _read_dell_instructions(version: str = DELL_INSTRUCTIONS_CURRENT) -> str | None:
    if version not in DELL_INSTRUCTIONS:
        return _DELL_REPO.get(version)       # 0.3.72: a catalogue text registered for this run, else None
    name, pinned = DELL_INSTRUCTIONS[version]
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != pinned:
        return None
    return raw.decode("utf-8")


def dell_instructions_version(text: Any) -> str | None:
    """0.3.66: which pinned version these exact instructions are (None = not one the owner approved).

    0.3.68 (live finding M13, #561 2026-12-21-dell-ai-update-r4): Home Assistant stores a template-selector value
    stripped (core ``helpers/template`` ``Template.__init__``: ``self.template = template.strip()``), so the live agent
    holds the approved bytes minus the final newline. A version matches the exact pinned bytes or those bytes with
    leading/trailing whitespace removed, nothing looser."""
    if not isinstance(text, str):
        return None
    for version in dell_labels():
        pinned = _read_dell_instructions(version)
        if pinned is not None and (hmac.compare_digest(text.encode("utf-8"), pinned.encode("utf-8"))
                                   or hmac.compare_digest(text.encode("utf-8"), pinned.strip().encode("utf-8"))):
            return version
    return None


def dell_reconfigure_body(version: str = DELL_INSTRUCTIONS_CURRENT, model: str = DELL_MODEL) -> dict:
    """0.3.66: the re-save of the existing Dell agent (Home Assistant's reconfigure form has no name field): the
    approved instructions of ``version``, the pinned model and settings, NO llm_hass_api key (no AI tools).
    0.3.72: ``model`` is one of DELL_MODELS."""
    text = _read_dell_instructions(version)
    if text is None:
        raise ForbiddenCall("Dell instructions missing or not the approved bytes")
    if model not in DELL_MODELS:
        raise ForbiddenCall("Dell model not one of the reviewed models")
    return {"model": model, "prompt": text, "num_ctx": 8192, "max_history": 20, "keep_alive": -1,
            "think": False}


def dell_subentry_body() -> dict:
    """The one Dell agent: the approved instructions, the pinned model, NO llm_hass_api key (no AI tools)."""
    return {"name": DELL_AGENT_NAME, **dell_reconfigure_body()}


def companion_url_ok(url: Any) -> bool:
    return (isinstance(url, str) and url.startswith("https://") and len(url) <= 200
            and hmac.compare_digest(hashlib.sha256(url.encode("utf-8")).hexdigest(), COMPANION_URL_SHA256))


# 0.3.5 (P4): an App update or options save during an open install hard-stops the App and rolls it back.
INSTALL_WARNING = ("Install in progress - updating, restarting or reconfiguring the House Brain Deployer now "
                   "will roll it back. Wait until the status is no longer DEPLOYING.")

class ForbiddenCall(RuntimeError):
    pass


class HAError(RuntimeError):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(net.redact(f"{code}: {detail}"[:400]))
        self.code = code


def _guard(method: str, path: str) -> None:
    for allowed_method, pattern in _HTTP_ALLOW:
        if method == allowed_method and pattern.fullmatch(path):
            return
    raise ForbiddenCall(f"{method} {path}")


_FLOW = re.compile(r"^/core/api/config/config_entries/flow/[0-9A-Z]{26}$")
_SUB_FLOW = re.compile(r"^/core/api/config/config_entries/subentries/flow/[0-9a-f]{32}$")


def _body_guard(method: str, path: str, body: Any) -> None:
    """0.3.30: the config-flow paths accept only the Companion's fixed bodies (checked before any I/O)."""
    if path == "/core/api/config/config_entries/flow":
        if body not in ({"handler": COMPANION_DOMAIN, "show_advanced_options": False},
                        {"handler": DELL_DOMAIN, "show_advanced_options": False}):   # 0.3.65
            raise ForbiddenCall("config flow for another integration")
    elif _FLOW.fullmatch(path) and isinstance(body, dict) and set(body) == {"url"} and dell_url_ok(body["url"]):
        pass   # 0.3.65: the Ollama server step, exactly the Dell's pinned address and no API key
    elif _FLOW.fullmatch(path):
        if not isinstance(body, dict) or not body or not set(body) <= {"base_url", "api_key", "chat_model"}:
            raise ForbiddenCall("config flow step shape")
        if "base_url" in body and (not companion_url_ok(body["base_url"]) or set(body) != {"base_url", "api_key"}
                                   or not RE_COMPANION_KEY.fullmatch(str(body.get("api_key")))):
            raise ForbiddenCall("config flow server step")
        if "chat_model" in body and body != {"chat_model": COMPANION_MODEL}:
            raise ForbiddenCall("config flow model step")
    elif path == "/core/api/config/config_entries/subentries/flow" and isinstance(body, dict) and set(body) == {"handler"}:
        # 0.3.65: start a NEW conversation subentry (the Dell agent); what it may save is pinned below.
        handler = body["handler"]
        if (not isinstance(handler, list) or len(handler) != 2 or not RE_ENTRY_ID.fullmatch(str(handler[0]))
                or handler[1] != "conversation"):
            raise ForbiddenCall("subentry create shape")
    elif path == "/core/api/config/config_entries/subentries/flow":
        handler = body.get("handler") if isinstance(body, dict) else None
        if (not isinstance(body, dict) or set(body) != {"handler", "subentry_id"} or not isinstance(handler, list)
                or len(handler) != 2 or not RE_ENTRY_ID.fullmatch(str(handler[0])) or handler[1] != "conversation"
                or not RE_ENTRY_ID.fullmatch(str(body["subentry_id"]))):
            raise ForbiddenCall("subentry flow shape")
    elif _SUB_FLOW.fullmatch(path):
        # The re-save that removes control: recommended settings, the Companion model, and NO llm_hass_api key.
        # 0.3.65: or the one Dell agent body (approved instructions, pinned model, NO llm_hass_api key).
        # 0.3.66: or the re-save of the existing Dell agent with one of the pinned instruction versions.
        if (body != {"recommended": True, "chat_model": COMPANION_MODEL} and body != dell_subentry_body()
                and not any(body == dell_reconfigure_body(v, m) for v in dell_labels() for m in DELL_MODELS)):
            raise ForbiddenCall("subentry step must be exactly recommended + model (no control API)")
    elif path == "/core/api/services/conversation/process?return_response":
        if (not isinstance(body, dict) or set(body) != {"text", "agent_id"} or body["text"] != DELL_VERIFY_TEXT
                or not RE_CONVERSATION_ENTITY.fullmatch(str(body["agent_id"]))):
            raise ForbiddenCall("conversation check is one fixed question to one conversation entity")
    elif method == "DELETE" and body is not None:
        raise ForbiddenCall("delete takes no body")


def dashboard_storage_id_is_valid(value: object) -> bool:
    return (type(value) is str and RE_DASHBOARD_URL.fullmatch(value) is not None
            and ("-" in value or "_" in value))


def dashboard_storage_id_matches(value: object, url_path: str) -> bool:
    # Core slugifies the URL to the storage ID. Keep support for old hyphenated
    # IDs, but never substitute a derived ID for the one Core actually returned.
    return dashboard_storage_id_is_valid(value) and value in {
        url_path, re.sub(r"-+", "_", url_path).rstrip("_"),
    }


def _ws_guard(msg: dict) -> None:
    kind = msg.get("type")
    if kind not in _WS_ALLOW:
        raise ForbiddenCall(f"ws {kind}")
    if kind == "subscribe_events" and msg.get("event_type") != APPROVAL_EVENT:
        raise ForbiddenCall("ws subscribe to non-approval event")
    if kind in ("http/config", "repairs/list_issues") and set(msg) != {"type"}:
        raise ForbiddenCall("ws read takes no parameters")
    if kind == "zwave_js/get_config_parameters" and (
            set(msg) != {"type", "device_id"} or not isinstance(msg.get("device_id"), str)
            or not RE_DEVICE_ID.fullmatch(msg["device_id"])):
        raise ForbiddenCall("ws zwave config read takes exactly one device id")
    if kind == "recorder/statistics_during_period":
        _statistics_guard(msg)
    if kind in ("config/entity_registry/list", "assist_pipeline/pipeline/list") and set(msg) != {"type"}:
        raise ForbiddenCall("ws read takes no parameters")
    if kind == "config_entries/subentries/list" and (
            set(msg) != {"type", "entry_id"} or not RE_ENTRY_ID.fullmatch(str(msg.get("entry_id")))):
        raise ForbiddenCall("ws subentry list takes exactly one entry id")
    if kind == "lovelace/dashboards/list" and set(msg) != {"type"}:
        raise ForbiddenCall("ws read takes no parameters")
    # 0.3.50 D5: two narrowly scoped storage-dashboard mutations. Core's
    # collection WebSocket create/delete endpoints require admin and return a
    # string item id. Higher-level D5 code independently enforces a genuine
    # owner approval, backup, exact registry ID, no-loss and manual recovery.
    if kind == "lovelace/dashboards/create":
        url, title = msg.get("url_path"), msg.get("title")
        if (set(msg) != {"type", "title", "url_path", "mode", "require_admin", "show_in_sidebar"}
                or not isinstance(url, str) or not RE_DASHBOARD_URL.fullmatch(url) or "-" not in url
                or not isinstance(title, str) or not 1 <= len(title) <= 80
                or any(ord(c) < 32 or ord(c) == 127 for c in title)
                or msg.get("mode") != "storage"
                or msg.get("require_admin") is not True
                or msg.get("show_in_sidebar") is not False):
            raise ForbiddenCall("ws dashboard D5 create must be admin-only, hidden, storage, exact fields")
    if kind == "lovelace/dashboards/delete":
        did = msg.get("dashboard_id")
        if (set(msg) != {"type", "dashboard_id"}
                or not dashboard_storage_id_is_valid(did)):
            raise ForbiddenCall("ws dashboard D5 delete requires a verified string dashboard id")
    if kind in ("lovelace/config", "lovelace/config/save"):
        url = msg.get("url_path")
        if url is not None and not (isinstance(url, str) and RE_DASHBOARD_URL.fullmatch(url)):
            raise ForbiddenCall("ws dashboard url path")
        if kind == "lovelace/config" and (set(msg) != {"type", "url_path", "force"} or msg.get("force") is not False):
            raise ForbiddenCall("ws dashboard read shape")
        if kind == "lovelace/config/save":
            cfg = msg.get("config")
            if set(msg) != {"type", "url_path", "config"} or not isinstance(cfg, dict) or len(
                    json.dumps(cfg, ensure_ascii=False).encode("utf-8")) > MAX_DASHBOARD_SAVE_BYTES:
                raise ForbiddenCall("ws dashboard save shape")
    if kind == "search/related" and (
            set(msg) != {"type", "item_type", "item_id"} or msg.get("item_type") != "entity"
            or not RE_RELATED_ENTITY.fullmatch(str(msg.get("item_id")))):
        raise ForbiddenCall("ws related search takes exactly one entity id")
    if kind == "manifest/get" and msg != {"type": kind, "integration": INSTALL_INTEGRATION}:
        raise ForbiddenCall("ws manifest read is for the weather add-on only")
    if kind == "config_entries/get" and msg != {"type": kind, "domain": INSTALL_INTEGRATION}:
        raise ForbiddenCall("ws config entry read is for the weather add-on only")
    if kind == "assist_pipeline/pipeline/create":
        fields = {k: v for k, v in msg.items() if k != "type"}
        if (set(fields) != PIPELINE_KEYS or fields["name"] not in (COMPANION_PIPELINE, DELL_PIPELINE)
                or not RE_CONVERSATION_ENTITY.fullmatch(str(fields["conversation_engine"]))
                or fields["prefer_local_intents"] is not False
                or fields["wake_word_entity"] is not None or fields["wake_word_id"] is not None):
            raise ForbiddenCall("ws pipeline create must be the Companion or the Dell pipeline")


def _statistics_guard(msg: dict) -> None:
    """0.3.38: exactly the read the statistics lookup builds: ≤ 16 entity-shaped ids, a known period, known types,
    a UTC window within the period's bound. No units conversion, no other field. 0.3.41: a ``5minute`` window is at
    most 24 h, starts no more than 40 days ago and does not end in the future."""
    if set(msg) != {"type", "start_time", "end_time", "statistic_ids", "period", "types"}:
        raise ForbiddenCall("ws statistics fields")
    ids, types, period = msg.get("statistic_ids"), msg.get("types"), msg.get("period")
    if (not isinstance(ids, list) or not ids or len(ids) > MAX_HISTORY_IDS or len(set(map(str, ids))) != len(ids)
            or not all(isinstance(i, str) and RE_HISTORY_ENTITY.fullmatch(i) for i in ids)):
        raise ForbiddenCall("ws statistics ids")
    if period not in STATISTICS_PERIODS:
        raise ForbiddenCall("ws statistics period")
    if (not isinstance(types, list) or not types or len(set(map(str, types))) != len(types)
            or not all(isinstance(t, str) and t in STATISTICS_TYPES for t in types)):
        raise ForbiddenCall("ws statistics types")
    start, end = msg.get("start_time"), msg.get("end_time")
    if not (isinstance(start, str) and isinstance(end, str) and RE_WS_TIME.fullmatch(start) and RE_WS_TIME.fullmatch(end)):
        raise ForbiddenCall("ws statistics window")
    span = calendar.timegm(time.strptime(end, "%Y-%m-%dT%H:%M:%SZ")) - calendar.timegm(
        time.strptime(start, "%Y-%m-%dT%H:%M:%SZ"))
    if not 0 < span <= STATISTICS_PERIODS[period]:
        raise ForbiddenCall("ws statistics window")
    if period == "5minute":
        now = time.time()
        if (calendar.timegm(time.strptime(start, "%Y-%m-%dT%H:%M:%SZ")) < now - SHORT_TERM_STATISTICS_KEEP_S
                or calendar.timegm(time.strptime(end, "%Y-%m-%dT%H:%M:%SZ")) > now + STATISTICS_CLOCK_SLACK_S):
            raise ForbiddenCall("ws statistics window")


class HomeAssistant:
    def __init__(self, base: str, token: str, ws_url: str) -> None:
        self.base = base.rstrip("/")
        self.ws_url = ws_url
        self._token = token
        net.register_secret(token)

    # -- HTTP -------------------------------------------------------------
    def _call(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
        _guard(method, path)
        _body_guard(method, path, body)
        headers = {"Authorization": f"Bearer {self._token}"}
        try:
            _, data = net.request(method, self.base + path, headers, body=body, timeout=timeout)
        except net.NetError as err:
            err.service = "home_assistant"
            raise
        return data

    def _supervisor(self, method: str, path: str, body: Any = None, timeout: float = 30.0) -> Any:
        data = self._call(method, path, body, timeout)
        if not isinstance(data, dict) or data.get("result") != "ok":
            raise HAError("SUPERVISOR_RESULT", json.dumps(data)[:200] if data else "empty")
        return data.get("data") or {}

    def supervisor_info(self) -> dict:
        return self._supervisor("GET", "/info")

    def core_info(self) -> dict:
        return self._supervisor("GET", "/core/info")

    def backups(self) -> list[dict]:
        data = self._supervisor("GET", "/backups/info")
        items = data.get("backups")
        return items if isinstance(items, list) else []

    def supervisor_check(self) -> tuple[bool, str]:
        """Supervisor full-process config check. Errors only (it has no warnings channel)."""
        try:
            self._supervisor("POST", "/core/check", body={}, timeout=600)
            return True, ""
        except net.NetError as err:
            return False, str(err)
        except HAError as err:
            return False, str(err)

    def core_check(self) -> tuple[str, str | None, str | None]:
        data = self._call("POST", "/core/api/config/core/check_config", body={}, timeout=600)
        if not isinstance(data, dict) or data.get("result") not in ("valid", "invalid"):
            raise HAError("CORE_CHECK_SHAPE")
        return data["result"], data.get("errors"), data.get("warnings")

    def restart(self) -> None:
        self._supervisor("POST", "/core/restart", body={"safe_mode": False}, timeout=120)

    def core_state(self) -> str | None:
        try:
            data = self._call("GET", "/core/api/config", timeout=15)
        except net.NetError:
            return None
        return data.get("state") if isinstance(data, dict) else None

    def get_state(self, entity_id: str) -> dict | None:
        try:
            data = self._call("GET", f"/core/api/states/{entity_id}", timeout=15)
        except net.NetError as err:
            if err.status == 404:
                return None
            raise
        return data if isinstance(data, dict) else None

    def backup_partial(self, name: str) -> None:
        self._call("POST", "/core/api/services/hassio/backup_partial",
                   body={"homeassistant": True, "homeassistant_exclude_database": True, "name": name},
                   timeout=1800)

    def backup_legacy_app(self, name: str) -> None:
        """#985 backup custody: a partial backup holding ONLY the stopped legacy local Deployer App.

        Same allowlisted Core service as ``backup_partial``; no Home Assistant config, no folders.
        """
        self._call("POST", "/core/api/services/hassio/backup_partial",
                   body={"addons": ["local_house_brain_deployer"], "homeassistant": False, "name": name},
                   timeout=1800)

    def history_period(self, entity_ids, start_ts: int, end_ts: int):
        """0.3.34: Core ``GET /api/history/period`` for one owner-approved lookup. Read-only, bounded, no attributes."""
        ids = tuple(entity_ids)
        if (not ids or len(ids) > MAX_HISTORY_IDS or len(set(ids)) != len(ids)
                or not all(isinstance(e, str) and RE_HISTORY_ENTITY.fullmatch(e) for e in ids)):
            raise ForbiddenCall("history ids")
        if not (isinstance(start_ts, int) and isinstance(end_ts, int) and 0 < end_ts - start_ts <= MAX_HISTORY_WINDOW_S):
            raise ForbiddenCall("history window")
        stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
        path = (f"/core/api/history/period/{stamp(start_ts)}?filter_entity_id={','.join(ids)}"
                f"&end_time={stamp(end_ts)}&minimal_response&no_attributes")
        return self._call("GET", path, timeout=60)

    def render_template(self, template: str) -> str:
        """Core ``POST /api/template``: renders read-only; templates cannot change state."""
        _guard("POST", "/core/api/template")
        headers = {"Authorization": f"Bearer {self._token}"}
        _, data = net.request("POST", self.base + "/core/api/template", headers,
                              body={"template": template}, timeout=30, raw=True)
        return data.decode("utf-8", "replace")

    def notify(self, service: str, payload: dict) -> None:
        try:
            self._call("POST", f"/core/api/services/notify/{service}", body=payload, timeout=30)
        except net.NetError as err:
            err.what = "notify"
            raise

    def publish_status(self, state: str, attributes: dict) -> None:
        try:
            attrs = {**attributes, "instance": INSTANCE} if INSTANCE else attributes
            self._call("POST", f"/core/api/states/{STATUS_ENTITY}",
                       body={"state": state[:250], "attributes": attrs}, timeout=15)
        except (net.NetError, HAError):
            pass  # visibility only; never blocks or alters a transaction

    def set_marker(self, marker: str, request_id: str) -> None:
        """Write a per-transaction marker into the (API-only) status entity.

        States created through the REST API are not restored by Home Assistant,
        so the marker disappears whenever Core restarts. Its absence later proves
        Core restarted (and may have loaded new files) during the transaction.
        """
        self._call("POST", f"/core/api/states/{STATUS_ENTITY}",
                   body={"state": "DEPLOYING", "attributes": {"txn_marker": marker, "request_id": request_id,
                                                              "warning": INSTALL_WARNING,
                                                              **({"instance": INSTANCE} if INSTANCE else {})}},
                   timeout=15)

    def marker_present(self, marker: str) -> bool:
        try:
            state = self.get_state(STATUS_ENTITY)
        except Exception:  # noqa: BLE001 - unknown == assume Core restarted (conservative)
            return False
        if not state:
            return False
        return (state.get("attributes") or {}).get("txn_marker") == marker

    def wait_running(self, timeout: float, poll: float, should_stop=None) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if should_stop is not None and should_stop():
                return False          # 0.3.5 (P3): the caller sees the stop flag and leaves the journal as is
            if self.core_state() == "RUNNING":
                return True
            time.sleep(poll)
        return False

    # -- WebSocket --------------------------------------------------------
    def ws(self) -> CoreSocket:
        return CoreSocket(self.ws_url, self._token)

    def http_configuration(self) -> dict:
        sock = self.ws()
        try:
            return sock.command({"type": "http/config"})
        finally:
            sock.close()

    def statistics_during_period(self, entity_ids, start_ts: int, end_ts: int, period: str, types) -> dict:
        """0.3.38: Recorder ``recorder/statistics_during_period`` for one owner-approved lookup. Read-only (it answers
        from the long-term statistics already recorded); the caller projects the result."""
        stamp = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
        msg = {"type": "recorder/statistics_during_period", "start_time": stamp(start_ts), "end_time": stamp(end_ts),
               "statistic_ids": list(entity_ids), "period": period, "types": list(types)}
        _statistics_guard(msg)
        sock = self.ws()
        try:
            result = sock.command(msg)
        finally:
            sock.close()
        if not isinstance(result, dict):
            raise HAError("STATISTICS_SHAPE")
        return result

    def zwave_config_parameters(self, device_id: str) -> dict:
        """0.3.29: ``zwave_js/get_config_parameters`` for one device. Read-only: Z-Wave JS answers from the
        values it already holds (no radio traffic, no write). The caller projects the result."""
        sock = self.ws()
        try:
            result = sock.command({"type": "zwave_js/get_config_parameters", "device_id": device_id})
        finally:
            sock.close()
        if not isinstance(result, dict):
            raise HAError("ZWAVE_CONFIG_SHAPE")
        return result

    # -- 0.3.30 Companion setup (called only after the owner's approval; bodies pinned by _body_guard) ----
    def config_flow(self, flow_id: str | None, data: dict) -> dict:
        path = "/core/api/config/config_entries/flow" + (f"/{flow_id}" if flow_id else "")
        result = self._call("POST", path, body=data, timeout=60)
        if not isinstance(result, dict):
            raise HAError("CONFIG_FLOW_SHAPE")
        return result

    def subentry_flow(self, flow_id: str | None, data: dict) -> dict:
        path = "/core/api/config/config_entries/subentries/flow" + (f"/{flow_id}" if flow_id else "")
        result = self._call("POST", path, body=data, timeout=60)
        if not isinstance(result, dict):
            raise HAError("SUBENTRY_FLOW_SHAPE")
        return result

    def conversation_check(self, agent: str) -> dict:
        """0.3.65: the one fixed question to the new Dell agent (explain-only; the agent has no AI tools)."""
        result = self._call("POST", "/core/api/services/conversation/process?return_response",
                            body={"text": DELL_VERIFY_TEXT, "agent_id": agent}, timeout=90)
        if not isinstance(result, dict):
            raise HAError("CONVERSATION_SHAPE")
        return result

    def delete_entry(self, entry_id: str) -> None:
        self._call("DELETE", f"/core/api/config/config_entries/entry/{entry_id}", timeout=60)

    def ws_once(self, msg: dict, timeout: float = 30.0) -> Any:
        """One allowlisted WebSocket command on a short-lived socket."""
        sock = self.ws()
        try:
            return sock.command(msg, timeout=timeout)
        finally:
            sock.close()

    def http_repair_ids(self) -> set[str]:
        sock = self.ws()
        try:
            result = sock.command({"type": "repairs/list_issues"})
        finally:
            sock.close()
        if not isinstance(result, dict) or not isinstance(result.get("issues"), list):
            raise HAError("HTTP_REPAIR_SHAPE")
        # Only closed HTTP repair ids leave this adapter; other Repairs may contain private data.
        allowed = {"yaml_still_present_after_migration", "deprecated_yaml", "deprecated_yaml_import_error"}
        return {i["issue_id"] for i in result["issues"] if isinstance(i, dict)
                and i.get("domain") == "http" and i.get("issue_id") in allowed}


class CoreSocket:
    """Synchronous Core WebSocket session restricted to the allowlist."""

    def __init__(self, url: str, token: str) -> None:
        from websockets.sync.client import connect

        self._conn = connect(url, open_timeout=20, close_timeout=5, max_size=4 * 1024 * 1024)
        self._next = 1
        hello = self._recv(20)
        if hello.get("type") != "auth_required":
            raise HAError("WS_HANDSHAKE")
        self._conn.send(json.dumps({"type": "auth", "access_token": token}))
        if self._recv(20).get("type") != "auth_ok":
            raise HAError("WS_AUTH")

    def _recv(self, timeout: float) -> dict:
        raw = self._conn.recv(timeout=timeout)
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise HAError("WS_SHAPE")
        return data

    def send(self, msg: dict) -> int:
        _ws_guard(msg)
        msg_id = self._next
        self._next += 1
        self._conn.send(json.dumps({"id": msg_id, **msg}))
        return msg_id

    def command(self, msg: dict, timeout: float = 30.0) -> Any:
        msg_id = self.send(msg)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise HAError("WS_TIMEOUT", msg.get("type", ""))
            data = self._recv(remaining)
            if data.get("id") == msg_id and data.get("type") == "result":
                if not data.get("success"):
                    error = data.get("error")
                    if msg.get("type") == "lovelace/config" and error == {
                        "code": "config_not_found", "message": "No config found."
                    }:
                        raise HAError("WS_LOVELACE_CONFIG_EMPTY")
                    raise HAError("WS_COMMAND", str(error)[:200])
                return data.get("result")

    def next_event(self, timeout: float) -> dict | None:
        try:
            data = self._recv(timeout)
        except TimeoutError:
            return None
        if data.get("type") == "event":
            return data.get("event")
        return {}

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:  # noqa: BLE001, S110 - closing a dead socket is best-effort
            pass

