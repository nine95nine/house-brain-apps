"""House Brain Engineering Inspector 0.2.36: read-only Jandy pool panel diagnostics (MB-HOME-22 F9).

Owner request (2026-12-15, task "Get the Jandy spa temperature into Home Assistant"): "You need to figure out how to
pull the diagnostics yourself. That's a read function." Then the owner pressed "Build it" (action jandy_reader_build).

Why: Home Assistant's iAquaLink integration never fills ``sensor.spa_temp``, and on Sun 2026-12-13 ``switch.spa_pump``
stayed off through the whole spa hour while the AquaRite showed spa mode. Home Assistant's own diagnostics download for
the iAquaLink entry is the one place that shows the raw value the Jandy cloud reports for every panel item
(``spa_temp``, ``spa_pump``, ``pool_temp`` ...). This module reads it so nobody has to save the file by hand.

What it reads (export mode only, through the Inspector's existing ``ha_rest_get`` and token; GET only, no new
privilege, ``hassio_api`` stays false, nothing is written anywhere in Home Assistant):

* ``GET /config/config_entries/entry?domain=iaqualink``: to learn the iAquaLink entry id (and whether it is loaded).
  Only ``entry_id``, ``domain`` and ``state`` are looked at; the title and everything else are never kept or logged.
  Read at most hourly, or again after a failed diagnostics read.
* ``GET /diagnostics/config_entry/<entry id>``: the same file as Settings > Devices & services > iAquaLink > ... >
  Download diagnostics. Every 15 minutes, and every 5-minute cycle while the spa is in use
  (``input_boolean.spa_session_active`` or ``binary_sensor.aquarite_spa_mode`` on; 0.2.38 dropped
  ``binary_sensor.spa_running``, a leftover August sensor).

What leaves the App (the ``pool_panel`` member of the entity snapshot), and nothing else:

* per system: whether it is online and its device type (``iaqua``);
* per panel item: its key (``spa_temp``), the library class (``IaquaSensor``), the raw state (``82``, ``0``, ``1``, ``3``),
  and for aux items the panel label, type, subtype and aux number;
* the newest capture (memory only) and the newest capture taken while the spa was in use (0.2.38: ``spa_capture_store``
  also keeps that one in the App's own private folder, so it survives a restart).

0.2.38 (MB-FABRIC-147 A2): item names, states and labels also pass the entity builder's own name aliases and content
detector (the ``screen`` the sender passes in). A hit is blanked (an item name: the item is dropped) and counted.

Never: serial numbers, the entry title or account, ids, firmware, timestamps from the cloud, icons, Home Assistant
system information, custom components, issues, or any value that does not match its narrow pattern (those become null
and are counted). Everything here is pure (no socket, no clock): ``entity_sender`` passes in the reads, the time, the
text screen and the store.
A pool panel problem never stops the entity snapshot.
"""
from __future__ import annotations

import re
from typing import Any, Callable, Final

POOL_PANEL_SCHEMA: Final = "house_brain_pool_panel.v1"
DOMAIN: Final = "iaqualink"
ENTRY_LIST_PATH: Final = "/config/config_entries/entry?domain=iaqualink"
ENTRY_ID_RE: Final = re.compile(r"\A(?:[0-9A-Z]{26}|[0-9a-f]{32})\Z")   # ULID, or the older uuid4 hex
DIAGNOSTICS_PATH_RE: Final = re.compile(r"\A/diagnostics/config_entry/(?:[0-9A-Z]{26}|[0-9a-f]{32})\Z")
SPA_SESSION_IDS: Final = ("input_boolean.spa_session_active", "binary_sensor.aquarite_spa_mode")
READ_INTERVAL_S: Final = 900
ENTRY_REFRESH_S: Final = 3600
CLOCK_SKEW_S: Final = 300   # the perimeter refuses the whole member when a capture is further ahead than this
MAX_SYSTEMS: Final = 2
MAX_DEVICES: Final = 64
MAX_ENTRIES: Final = 16
DEVICE_KEYS: Final = ("name", "class", "state", "label", "type", "subtype", "aux")
CAPTURE_KEYS: Final = ("observed_at", "spa_session_active", "systems", "devices_dropped", "values_dropped")
SYSTEM_KEYS: Final = ("online", "device_type", "devices")
REASONS: Final = frozenset({
    "OK", "POOL_PANEL_ENTRY_NOT_FOUND", "POOL_PANEL_ENTRY_NOT_LOADED", "POOL_PANEL_ENTRY_LIST_INVALID",
    "POOL_PANEL_DIAGNOSTICS_INVALID", "POOL_PANEL_DIAGNOSTICS_NOT_FOUND", "POOL_PANEL_NOT_PERMITTED",
    "POOL_PANEL_READ_FAILED", "POOL_PANEL_TIMEOUT", "POOL_PANEL_PATH_NOT_ALLOWLISTED", "POOL_PANEL_INTERNAL_ERROR",
})

_NAME_RE: Final = re.compile(r"\A[a-z][a-z0-9_]{0,47}\Z")
_CLASS_RE: Final = re.compile(r"\A[A-Z][A-Za-z0-9]{0,47}\Z")
_STATE_RE: Final = re.compile(r"\A[A-Za-z0-9 ._:%+-]{0,24}\Z")
_LABEL_RE: Final = re.compile(r"\A[A-Za-z0-9 ._/&()+#-]{1,32}\Z")
_NUM_RE: Final = re.compile(r"\A[0-9]{1,3}\Z")
_AUX_RE: Final = re.compile(r"\A[0-9A-Za-z]{1,4}\Z")
_DEVICE_TYPE_RE: Final = re.compile(r"\A[a-z0-9_]{1,16}\Z")
_SPLIT_RE: Final = re.compile(r"[^A-Za-z0-9]+")
_HEX_RE: Final = re.compile(r"\A[0-9A-Fa-f]+\Z")
_STAMP_RE: Final = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z\Z")
MAX_DROPPED: Final = 100000
_FIELD_RE: Final = {"state": _STATE_RE, "label": _LABEL_RE, "type": _NUM_RE, "subtype": _NUM_RE, "aux": _AUX_RE}


class PoolPanelError(RuntimeError):
    """Constant reason codes only."""


def address_like(text: str) -> bool:
    """diagnostics_probe's rule: a run of 3+ short hex tokens, a 6+ hex token, or a 4+ hex token with a digit."""
    run = 0
    for token in (t for t in _SPLIT_RE.split(text) if t):
        hexy = _HEX_RE.fullmatch(token) is not None
        if hexy and (len(token) >= 6 or (len(token) >= 4 and any(c.isdigit() for c in token))):
            return True
        run = run + 1 if hexy and len(token) <= 4 else 0
        if run >= 3:
            return True
    return False


def diagnostics_path(entry_id: str) -> str:
    path = f"/diagnostics/config_entry/{entry_id}"
    if type(entry_id) is not str or not DIAGNOSTICS_PATH_RE.fullmatch(path):
        raise PoolPanelError("POOL_PANEL_PATH_NOT_ALLOWLISTED")
    return path


def pick_entry(raw: Any) -> str:
    """The id of the one loaded iAquaLink entry. Nothing else of the answer is kept."""
    if type(raw) is not list or len(raw) > MAX_ENTRIES:
        raise PoolPanelError("POOL_PANEL_ENTRY_LIST_INVALID")
    entries = [e for e in raw if type(e) is dict and e.get("domain") == DOMAIN
               and type(e.get("entry_id")) is str and ENTRY_ID_RE.fullmatch(e["entry_id"])]
    if not entries:
        raise PoolPanelError("POOL_PANEL_ENTRY_NOT_FOUND")
    loaded = sorted(e["entry_id"] for e in entries if e.get("state") == "loaded")
    if not loaded:
        raise PoolPanelError("POOL_PANEL_ENTRY_NOT_LOADED")
    return loaded[0]


def _value(key: str, value: Any) -> tuple[str | None, bool]:
    """(kept value or None, dropped?) for one device field."""
    if value is None:
        return None, False
    if type(value) is int:
        value = str(value)
    if type(value) is not str:
        return None, True
    if not _FIELD_RE[key].fullmatch(value) or (key in ("state", "label") and address_like(value)):
        return None, True
    return value, False


def _device(name: Any, raw: Any) -> tuple[dict[str, Any] | None, int]:
    if type(name) is not str or not _NAME_RE.fullmatch(name) or type(raw) is not dict:
        return None, 0
    cls, data = raw.get("class"), raw.get("data")
    if type(data) is not dict:
        return None, 0
    row: dict[str, Any] = {"name": name, "class": cls if type(cls) is str and _CLASS_RE.fullmatch(cls) else None}
    dropped = int(cls is not None and row["class"] is None)
    for key in DEVICE_KEYS[2:]:
        row[key], lost = _value(key, data.get(key))
        dropped += lost
    return row, dropped


def capture(raw: Any, *, observed_at: str, spa_session_active: bool) -> dict[str, Any]:
    """Home Assistant's diagnostics answer -> one closed-shape capture. Only ``data.systems`` is ever looked at."""
    data = raw.get("data") if type(raw) is dict else None
    systems_raw = data.get("systems") if type(data) is dict else None
    if type(systems_raw) is not list or not systems_raw:
        raise PoolPanelError("POOL_PANEL_DIAGNOSTICS_INVALID")
    systems, devices_dropped, values_dropped = [], 0, 0
    for system in systems_raw[:MAX_SYSTEMS]:
        if type(system) is not dict or type(system.get("devices")) is not dict:
            raise PoolPanelError("POOL_PANEL_DIAGNOSTICS_INVALID")
        online = system.get("online")
        sdata = system.get("data") if type(system.get("data")) is dict else {}
        dtype = sdata.get("device_type")
        rows = []
        for name in sorted(k for k in system["devices"] if type(k) is str):
            row, lost = _device(name, system["devices"][name])
            if row is None or len(rows) >= MAX_DEVICES:
                devices_dropped += 1
                continue
            values_dropped += lost
            rows.append(row)
        devices_dropped += sum(1 for k in system["devices"] if type(k) is not str)
        systems.append({"online": online if online is None or type(online) is bool else None,
                        "device_type": dtype if type(dtype) is str and _DEVICE_TYPE_RE.fullmatch(dtype) else None,
                        "devices": rows})
    devices_dropped += sum(len(s.get("devices") or {}) for s in systems_raw[MAX_SYSTEMS:] if type(s) is dict)
    return {"observed_at": observed_at, "spa_session_active": bool(spa_session_active), "systems": systems,
            "devices_dropped": devices_dropped, "values_dropped": values_dropped}


def screen_capture(cap: dict[str, Any], screen: Callable[[str], str | None] | None) -> dict[str, Any]:
    """0.2.38 (A2): the same capture with every free-text field passed through ``screen`` (the entity builder's name
    aliases and content detector: the text to share, or None on a hit). The closed shape and its patterns still hold."""
    if screen is None:
        return cap
    systems, devices_dropped, values_dropped = [], cap["devices_dropped"], cap["values_dropped"]
    for system in cap["systems"]:
        rows: list[dict[str, Any]] = []
        for row in system["devices"]:
            name = screen(row["name"])
            name = name.replace(" ", "_") if type(name) is str else None
            if name is None or not _NAME_RE.fullmatch(name) or any(name == r["name"] for r in rows):
                devices_dropped += 1
                continue
            row = {**row, "name": name}
            for key in ("state", "label"):
                if type(row[key]) is str and row[key]:
                    row[key], lost = _value(key, screen(row[key]))
                    values_dropped += int(lost or row[key] is None)
            rows.append(row)
        systems.append({**system, "devices": rows})
    return {**cap, "systems": systems, "devices_dropped": devices_dropped, "values_dropped": values_dropped}


def _text_ok(value: Any, pattern: Any) -> bool:
    return value is None or (type(value) is str and pattern.fullmatch(value) is not None)


def _row_ok(row: Any) -> bool:
    return (type(row) is dict and set(row) == set(DEVICE_KEYS) and type(row["name"]) is str
            and _NAME_RE.fullmatch(row["name"]) is not None and _text_ok(row["class"], _CLASS_RE)
            and all(_text_ok(row[k], _FIELD_RE[k]) for k in DEVICE_KEYS[2:])
            and not any(type(row[k]) is str and address_like(row[k]) for k in ("state", "label")))


def capture_ok(cap: Any) -> bool:
    """0.2.38 (A1): is this exactly the closed shape ``capture`` makes? The perimeter's rule, applied before a kept file
    is used again, so a damaged or foreign file can never reach the snapshot."""
    if (type(cap) is not dict or set(cap) != set(CAPTURE_KEYS) or type(cap["observed_at"]) is not str
            or not _STAMP_RE.fullmatch(cap["observed_at"]) or type(cap["spa_session_active"]) is not bool
            or not all(type(cap[k]) is int and 0 <= cap[k] <= MAX_DROPPED for k in ("devices_dropped", "values_dropped"))
            or type(cap["systems"]) is not list or not 1 <= len(cap["systems"]) <= MAX_SYSTEMS):
        return False
    for system in cap["systems"]:
        if (type(system) is not dict or set(system) != set(SYSTEM_KEYS)
                or not (system["online"] is None or type(system["online"]) is bool)
                or not _text_ok(system["device_type"], _DEVICE_TYPE_RE) or type(system["devices"]) is not list
                or len(system["devices"]) > MAX_DEVICES or not all(_row_ok(r) for r in system["devices"])
                or len({r["name"] for r in system["devices"]}) != len(system["devices"])):
            return False
    return True


def spa_in_use(states: list[dict[str, Any]]) -> bool:
    wanted = set(SPA_SESSION_IDS)
    return any(type(r) is dict and r.get("entity_id") in wanted and r.get("state") == "on" for r in states)


def _reason(exc: BaseException) -> str:
    code = str(exc) if isinstance(exc, (PoolPanelError, RuntimeError)) else ""
    if code in REASONS:
        return code
    if code == "HA_REST_AUTH_FAILED":
        return "POOL_PANEL_NOT_PERMITTED"
    if code == "HA_REST_NOT_FOUND":
        return "POOL_PANEL_DIAGNOSTICS_NOT_FOUND"
    if code == "HA_REST_TIMEOUT" or isinstance(exc, TimeoutError):
        return "POOL_PANEL_TIMEOUT"
    if code == "INVALID_JSON":
        return "POOL_PANEL_DIAGNOSTICS_INVALID"
    if code.startswith("HA_"):
        return "POOL_PANEL_READ_FAILED"
    return "POOL_PANEL_INTERNAL_ERROR"


class PoolPanelCollector:
    """Keeps the entry id and the newest capture in memory; ``store`` (0.2.38) also keeps the newest spa-session capture
    across restarts. ``screen`` is the entity builder's text rule. Both are optional, as in the pure tests."""

    def __init__(self, read_interval_s: int = READ_INTERVAL_S, entry_refresh_s: int = ENTRY_REFRESH_S, *,
                 store: Any = None, screen: Callable[[str], str | None] | None = None) -> None:
        self.read_interval_s, self.entry_refresh_s = read_interval_s, entry_refresh_s
        self.store, self.screen = store, screen
        self.kept: str | None = None      # what happened to the kept spa capture this cycle, a plain word for the log
        self._spa_ts = 0.0
        self._entry: str | None = None
        self._entry_ts: float | None = None
        self._read_ts: float | None = None
        self._latest: dict[str, Any] | None = None
        self._spa: dict[str, Any] | None = None
        self._status, self._reason = "ERROR", "POOL_PANEL_ENTRY_NOT_FOUND"
        self.reads = 0

    def _due(self, now_ts: float, spa: bool) -> bool:
        return spa or self._read_ts is None or now_ts < self._read_ts or now_ts - self._read_ts >= self.read_interval_s

    def collect(self, rest_get: Callable[[str], Any], states: list[dict[str, Any]], *, now_ts: float,
                observed_at: str) -> dict[str, Any] | None:
        """One cycle. Returns the ``pool_panel`` member, or None before the first read attempt."""
        spa = spa_in_use(states)
        self.kept = None
        if self._spa is None and self.store is not None:
            try:
                found = self.store.load(now_ts)
                if found is not None:
                    self._spa, self._spa_ts = screen_capture(found[0], self.screen), found[1]
                    self.kept = "loaded"
            except Exception:  # noqa: BLE001 - a kept file never stops the live reading
                self.kept = "failed"
        if self._due(now_ts, spa):
            self._read_ts = now_ts
            try:
                if (self._entry is None or self._entry_ts is None or now_ts < self._entry_ts
                        or now_ts - self._entry_ts >= self.entry_refresh_s):
                    self._entry_ts = now_ts
                    self._entry = None
                    self._entry = pick_entry(rest_get(ENTRY_LIST_PATH))
                self.reads += 1
                cap = capture(rest_get(diagnostics_path(self._entry)), observed_at=observed_at,
                              spa_session_active=spa)
                cap = screen_capture(cap, self.screen)
                self._latest = cap
                if spa:
                    self._spa, self._spa_ts = cap, now_ts
                    if self.store is not None:
                        self.kept = self.store.save(cap, now_ts)
                self._status, self._reason = "OK", "OK"
            except Exception as exc:  # noqa: BLE001 - constant reason code; the entity snapshot is unaffected
                self._status, self._reason = "ERROR", _reason(exc)
                self._entry_ts = None   # look the entry up again next time
        if self._read_ts is None:
            return None
        return {"schema": POOL_PANEL_SCHEMA, "status": self._status, "reason": self._reason,
                "latest": self._latest,
                "last_spa_session": self._spa if self._spa_ts <= now_ts + CLOCK_SKEW_S else None}


def log_fields(member: dict[str, Any] | None, sent: bool, kept: str | None = None) -> dict[str, Any]:
    """Two or three bounded fields for the cycle log line: never a name or a value."""
    if not member:
        return {}
    return {"pool_panel_sent": sent, "pool_panel_reason": member.get("reason"),
            **({"spa_capture": kept} if kept else {})}
