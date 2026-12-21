#!/usr/bin/env python3
"""Estate check: can a template sensor's state text pass Home Assistant's 255-character limit?

MB-FABRIC-27. Home Assistant stores any state longer than 255 characters as ``unknown`` and logs
"State ... is longer than 255, falling back to unknown" (``homeassistant/core.py``,
``MAX_LENGTH_STATE_STATE``). Attributes have no such limit. On 2026-12-13 the pool chlorinator advice
crossed it in cold water and read ``unknown`` for a week (MB-FABRIC-21).

This tool reads every Home Assistant package whose live bytes are proven by hash in
``contracts/home_assistant_package_inventory.v1.json`` (same rule as the inventory generator: active at
its last evidence, latest SHA-256 matches repository bytes, no later unhashed byte change), finds every
template sensor whose state is free text, and works out an upper bound on how long that text can get by
walking the Jinja syntax tree:

* literal text counts exactly; an ``if``/``elif``/``else`` counts its longest branch;
* numbers, booleans, dates and comparisons count as short typed values;
* ``states('...')`` counts by what the entity can hold: a fixed set for on/off style domains, the
  longest option of an ``input_select`` defined in the estate, the bound of another free-text template
  sensor in the estate (never more than 255), and the stated assumption below for anything else;
* a guard is understood: ``x[:N]``, ``x | truncate(N, ..., leeway)`` (Jinja's default leeway is 5, so
  ``truncate(255)`` alone can still return 260 characters), and ``{% if x | length <= N %}{{ x }}``;
* a loop over an unknown list, an unknown macro or filter, or a text attribute is unbounded.

MB-FABRIC-33 (2026-12-20) adds the other entities whose state text a package writes (read at the
2026.12.2 tag; ``homeassistant/core.py`` applies the same 255 rule to every state):

* REST (``rest:`` and the legacy ``sensor: platform: rest``), command-line (``command_line:``) and MQTT
  (``mqtt:``) sensors. Home Assistant renders ``value_template`` with ``value`` = the raw body, standard
  output or payload (no length limit: unbounded here) and ``value_json`` = its JSON parse, and strips the
  result. Without a ``value_template`` the state IS the raw body or output (a REST sensor even when it has
  ``json_attributes``; a command-line sensor with ``json_attributes`` and no template has no state). One
  field of ``value_json`` printed as text rests on the ``payload_field`` assumption.
* template ``select``: the state is the rendered ``state`` only when it is one of the rendered ``options``
  (``SelectEntity.state``), so the bound is the shorter of the two; an optimistic select (no ``state``) is
  bounded by its options alone.
* MQTT ``select`` (its fixed ``options``) and MQTT ``text`` (``max``, default 255, refused above 255).
* ``text:`` under ``template:`` is not a Home Assistant platform at 2026.12.2 (the template integration's
  PLATFORMS list has no TEXT): reported with the verdict ``invalid``.

The bounds of these entities also replace the integration-sensor assumption wherever another template
reads them (for example a template sensor that prints a CWOP record now uses that REST sensor's own 200).

Assumptions (stated, not proven) live in ``contracts/ha_state_length_baseline.v1.json`` under
``assumptions``: the longest state text of an entity the estate does not define (an integration's
sensor), of a text attribute, of an unseen template variable, and of one field of an external JSON
payload. The verdict for each entity is one of ``fits`` (bound <= 255), ``over`` (bound > 255),
``unbounded`` or ``invalid``.

The repository test ``tests/test_ha_state_length_estate.py`` fails when a sensor that is not in the
contract's ``known`` list is over or unbounded, and when a ``known`` entry no longer is (so the list only
shrinks). Read-only, no network, no Home Assistant needed, $0.

Usage: ``python3 tools/ha_state_length.py [--json] [--all]``.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
import re
import sys
from typing import Any, Iterator

import jinja2
from jinja2 import nodes
import yaml

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = "contracts/home_assistant_package_inventory.v1.json"
CONTRACT = "contracts/ha_state_length_baseline.v1.json"
LIMIT = 255  # homeassistant.const.MAX_LENGTH_STATE_STATE
INF = 10**9  # "unbounded"
NUM = 24  # an unrounded float: '-0.30000000000000004' is 20, '1.2345678901234567e+16' is 22
NUM_INT = 12  # an int filter result or a count: '-12345678901'

BOOL = 5  # 'False'
DATETIME = 32  # '2026-12-20 04:21:20.123456-07:00'
JINJA_DEFAULT_LEEWAY = 5  # jinja2.defaults.DEFAULT_POLICIES['truncate.leeway']

# Domains whose state is one of a short fixed set (longest is 'unavailable', 11).
SHORT_DOMAINS = {
    "binary_sensor": 11, "switch": 11, "input_boolean": 11, "light": 11, "fan": 11, "lock": 11,
    "cover": 11, "automation": 11, "script": 11, "siren": 11, "update": 11, "remote": 11,
    "alarm_control_panel": 19, "climate": 11, "water_heater": 16, "vacuum": 11, "media_player": 11,
    "timer": 11, "sun": 11, "humidifier": 11, "valve": 11, "lawn_mower": 11, "schedule": 11,
    "weather": 15, "event": DATETIME, "button": DATETIME, "input_button": DATETIME, "scene": DATETIME,
    "input_datetime": DATETIME, "date": 11, "time": 11, "datetime": DATETIME,
    "input_number": NUM, "number": NUM, "counter": NUM, "zone": NUM, "image": DATETIME,
}


# --------------------------------------------------------------------------------------------- values
@dataclass(frozen=True)
class B:
    """Upper bound of a rendered value: length, kind, and the assumptions it rests on."""
    n: int
    kind: str = "str"  # str | num | bool | list | none | any
    assumed: frozenset = frozenset()
    elem: "B | None" = None  # for lists: bound of one element
    count: int | None = None  # for lists: number of elements, None if unknown
    total: int | None = None  # for lists: sum of the element bounds, None if unknown

    def cap(self, m: int) -> "B":
        return B(min(self.n, m), self.kind, self.assumed, self.elem, self.count, self.total)


def _add(*bs: B) -> B:
    n = 0
    for b in bs:
        n = min(INF, n + b.n)
    return B(n, "str", frozenset().union(*[b.assumed for b in bs]))


def _max(*bs: B) -> B:
    bs = [b for b in bs if b is not None]
    if not bs:
        return B(0, "none")
    kinds = {b.kind for b in bs} - ({"none"} if len({b.kind for b in bs}) > 1 else set())
    kind = kinds.pop() if len(kinds) == 1 else "any"
    assumed = frozenset().union(*[b.assumed for b in bs])
    if kind in ("list", "dict"):
        bs = [b for b in bs if b.kind != "none"]
        elems = [b.elem for b in bs if b.elem is not None]
        counts = [b.count for b in bs]
        totals = [b.total for b in bs]
        return B(max(b.n for b in bs), kind, assumed, _max(*elems) if elems else None,
                 None if any(c is None for c in counts) else max(counts),
                 None if any(t is None for t in totals) else max(totals))
    return B(max(b.n for b in bs), kind, assumed)


def num(*src: B) -> B:
    return B(NUM, "num", frozenset().union(*[b.assumed for b in src]) if src else frozenset())


def boolean(*src: B) -> B:
    return B(BOOL, "bool", frozenset().union(*[b.assumed for b in src]) if src else frozenset())


def unbounded(why: str) -> B:
    return B(INF, "any", frozenset({why}))


@dataclass(frozen=True)
class O:
    """Bound of a rendered block, split so Home Assistant's final ``strip()`` can be credited.

    Output = P + C + Q with P and Q whitespace only: ``pre`` >= len(P), ``core`` >= len(C),
    ``post`` >= len(Q). ``allws`` means the block is always whitespace only (then all of it is in ``pre``).
    After strip() the state is at most ``core`` long.
    """
    pre: int = 0
    core: int = 0
    post: int = 0
    allws: bool = True
    assumed: frozenset = frozenset()

    @property
    def n(self) -> int:
        return min(INF, self.pre + self.core + self.post)

    def as_value(self) -> B:
        return B(self.n, "str", self.assumed)


def o_text(data: str) -> O:
    body = data.strip()
    if not body:
        return O(len(data), 0, 0, True)
    lead = len(data) - len(data.lstrip())
    return O(lead, len(body), len(data) - len(data.rstrip()), False)


def o_value(b: B) -> O:
    return O(0, b.n, 0, False, b.assumed)


def o_cat(a: O, b: O) -> O:
    s = lambda *x: min(INF, sum(x))
    assumed = a.assumed | b.assumed
    if a.allws and b.allws:
        return O(s(a.pre, b.pre), 0, 0, True, assumed)
    if a.allws:
        return O(s(a.pre, b.pre), b.core, b.post, False, assumed)
    if b.allws:
        return O(a.pre, a.core, s(a.post, b.pre), False, assumed)
    return O(a.pre, s(a.core, a.post, b.pre, b.core), b.post, False, assumed)


def o_alt(*os: O) -> O:
    if not os:
        return O()
    return O(max(o.pre for o in os), max(o.core for o in os), max(o.post for o in os), all(o.allws for o in os),
             frozenset().union(*[o.assumed for o in os]))


def o_repeat(o: O, count: int | None) -> O:
    """A loop body rendered ``count`` times (None: unknown, any number)."""
    if count is None:
        if o.allws:
            return O(INF if o.pre else 0, 0, 0, True, o.assumed)
        return O(0, INF, 0, False, o.assumed | {"loop_over_unknown_list"})
    out = O()
    for _ in range(min(count, 64)):
        out = o_cat(out, o)
    if count > 64:
        return O(INF if out.pre else 0, INF if not out.allws else 0, 0, out.allws, out.assumed)
    return out


# --------------------------------------------------------------------------------------------- estate
class _Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):  # type: ignore[misc]
    """Safe loader (libyaml when PyYAML has it); Home Assistant tags (!secret, !include ...) become markers."""


def _tag(loader: yaml.SafeLoader, suffix: str, node: yaml.Node) -> str:
    return f"<{suffix}>"


_Loader.add_multi_constructor("!", _tag)


def load_yaml(path: Path | bytes) -> Any:
    raw = path if isinstance(path, bytes) else path.read_bytes()
    return yaml.load(raw.decode("utf-8"), Loader=_Loader)


def live_packages(root: Path = ROOT) -> list[tuple[str, str, bytes]]:
    """(package name, repository source, bytes) for every package whose live bytes are proven.

    Uses the inventory generator itself (``tools/build_home_assistant_package_inventory.py``), so the
    set is exactly its ``representative_source`` rows: active at the last evidence, the latest SHA-256
    or git blob identity matches repository bytes (archived carriers included), and no later unhashed
    byte change.
    """
    sys.path.insert(0, str(root / "tools"))
    import build_home_assistant_package_inventory as inventory  # noqa: E402

    repo = inventory.Repo(root)
    inv = inventory.build_inventory(repo, inventory.load_contract(repo, INVENTORY))
    out = []
    for row in inv["packages"]:
        src = row.get("representative_source")
        if src:
            out.append((row["name"], src, inv["_source_bytes"][src]))
    return out


def draft_packages(root: Path = ROOT) -> list[tuple[str, str, bytes]]:
    """Owner-review drafts the inventory lists as DRAFT_NOT_DEPLOYED: the next files to be installed."""
    inv = json.loads((root / INVENTORY).read_text(encoding="utf-8"))
    out = []
    for pkg in inv["packages"]:
        if pkg.get("lifecycle"):
            for src in pkg.get("sources", []):
                path = root / src["path"]
                if path.is_file() and path.suffix in (".yaml", ".yml"):
                    out.append((pkg["name"], src["path"], path.read_bytes()))
    return out


def slugify(text: str) -> str:
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]+", "_", text.lower())).strip("_")


PAYLOAD_KINDS = ("rest", "command_line", "mqtt")  # value_template sees value (raw text) and value_json
KINDS = ("template", *PAYLOAD_KINDS, "template_select", "mqtt_select", "mqtt_text", "template_text")
DEFAULT_NAMES = {"rest": "REST Sensor", "command_line": "Command Sensor", "mqtt": "MQTT Sensor"}


@dataclass
class Sensor:
    """One entity whose state text a package writes (the name is historical: selects and texts too)."""
    package: str
    path: str
    key: str  # unique_id, or name, or legacy object id
    entity_id: str | None
    template: str | None  # the state template; None: the state is the raw payload (no value_template)
    typed: bool  # has unit/state_class/device_class: state is not free text
    style: str  # modern | legacy | attribute
    kind: str = "template"  # one of KINDS
    options: str | None = None  # template select: the options template
    fixed: int | None = None  # a bound Home Assistant itself enforces (MQTT select options, MQTT text max)


def _blocks(pkg: Any) -> list[dict]:
    if not isinstance(pkg, dict):
        return []
    blocks = pkg.get("template") or []
    if isinstance(blocks, dict):
        blocks = [blocks]
    return [b for b in blocks if isinstance(b, dict)]


def _items(x: Any) -> list[dict]:
    """A YAML key that takes one mapping or a list of them."""
    if isinstance(x, dict):
        return [x]
    return [i for i in x if isinstance(i, dict)] if isinstance(x, list) else []


def _typed(cfg: dict) -> bool:
    return bool(cfg.get("unit_of_measurement") or cfg.get("state_class") or cfg.get("device_class"))


def _entity_id(cfg: dict, domain: str, default_name: str | None = None) -> str | None:
    if cfg.get("default_entity_id"):
        return str(cfg["default_entity_id"])
    if cfg.get("object_id"):
        return f"{domain}.{cfg['object_id']}"
    name = cfg.get("name") if isinstance(cfg.get("name"), str) else default_name
    return f"{domain}.{slugify(name)}" if name and "{" not in name else None


def sensors_in(pkg: Any, package: str, path: str) -> Iterator[Sensor]:
    """Template sensors (modern ``template:`` and legacy ``sensor: platform: template``)."""
    for b in _blocks(pkg):
        for s in b.get("sensor") or []:
            if not isinstance(s, dict) or "state" not in s:
                continue
            name = s.get("name") if isinstance(s.get("name"), str) else None
            yield Sensor(package, path, str(s.get("unique_id") or name), _entity_id(s, "sensor"), str(s["state"]),
                         _typed(s), "modern")
    for s in _items(pkg.get("sensor") if isinstance(pkg, dict) else None):
        if s.get("platform") == "template":
            for oid, v in (s.get("sensors") or {}).items():
                if isinstance(v, dict) and "value_template" in v:
                    typed = bool(v.get("unit_of_measurement") or v.get("device_class"))
                    yield Sensor(package, path, str(v.get("unique_id") or oid), f"sensor.{oid}",
                                 str(v["value_template"]), typed, "legacy")


def _payload_sensor(kind: str, cfg: dict, package: str, path: str, style: str) -> Sensor:
    tpl = cfg.get("value_template")
    if kind == "command_line" and tpl is None and cfg.get("json_attributes"):
        tpl = ""  # command_line/sensor.py: json_attributes and no value_template leave the state empty
    name = cfg.get("name") if isinstance(cfg.get("name"), str) else None
    return Sensor(package, path, str(cfg.get("unique_id") or name or DEFAULT_NAMES[kind]),
                  _entity_id(cfg, "sensor", DEFAULT_NAMES[kind]), None if tpl is None else str(tpl), _typed(cfg),
                  style, kind)


def entities_in(pkg: Any, package: str, path: str) -> Iterator[Sensor]:
    """Every entity whose state text the package writes: template sensors, then MB-FABRIC-33's kinds."""
    yield from sensors_in(pkg, package, path)
    if not isinstance(pkg, dict):
        return
    for res in _items(pkg.get("rest")):
        for s in _items(res.get("sensor")):
            yield _payload_sensor("rest", s, package, path, "modern")
    for item in _items(pkg.get("command_line")):
        for s in _items(item.get("sensor")):
            yield _payload_sensor("command_line", s, package, path, "modern")
    for s in _items(pkg.get("sensor")):
        if s.get("platform") in PAYLOAD_KINDS:
            yield _payload_sensor(s["platform"], s, package, path, "legacy")
    for group in _items(pkg.get("mqtt")):  # mqtt: {sensor: [...]} or mqtt: [{sensor: {...}}, ...]
        for s in _items(group.get("sensor")):
            yield _payload_sensor("mqtt", s, package, path, "modern")
        for s in _items(group.get("select")):
            opts = [str(o) for o in s.get("options") or []]
            yield Sensor(package, path, str(s.get("unique_id") or s.get("name")), _entity_id(s, "select"), None,
                         False, "modern", "mqtt_select", fixed=max([0] + [len(o) for o in opts]))
        for s in _items(group.get("text")):
            mx = s.get("max", LIMIT)
            yield Sensor(package, path, str(s.get("unique_id") or s.get("name")), _entity_id(s, "text"), None,
                         False, "modern", "mqtt_text", fixed=mx if isinstance(mx, int) and mx >= 0 else INF)
    for b in _blocks(pkg):
        for s in _items(b.get("select")):
            if "options" not in s:
                continue
            name = s.get("name") if isinstance(s.get("name"), str) else None
            yield Sensor(package, path, str(s.get("unique_id") or name), _entity_id(s, "select"),
                         None if s.get("state") is None else str(s["state"]), False, "modern", "template_select",
                         options=str(s["options"]))
        for s in _items(b.get("text")):
            name = s.get("name") if isinstance(s.get("name"), str) else None
            yield Sensor(package, path, str(s.get("unique_id") or name), _entity_id(s, "text"),
                         str(s.get("state", "")), False, "modern", "template_text")


@dataclass
class Estate:
    """What the estate defines: entity id -> bound of its state."""
    selects: dict[str, int] = field(default_factory=dict)
    texts: dict[str, int] = field(default_factory=dict)
    typed: set[str] = field(default_factory=set)
    free: dict[str, Sensor] = field(default_factory=dict)
    attrs: dict[tuple[str, str], Sensor] = field(default_factory=dict)

    @classmethod
    def build(cls, pkgs: list[tuple[str, Path, Any]]) -> "Estate":
        e = cls()
        for _, _, pkg in pkgs:
            if not isinstance(pkg, dict):
                continue
            for oid, cfg in (pkg.get("input_select") or {}).items():
                opts = (cfg or {}).get("options") or []
                e.selects[f"input_select.{oid}"] = max([11] + [len(str(o)) for o in opts])
            for oid, cfg in (pkg.get("input_text") or {}).items():
                e.texts[f"input_text.{oid}"] = max(11, int((cfg or {}).get("max", 100)))
        return e


# --------------------------------------------------------------------------------------------- bound
ENV = jinja2.Environment(extensions=["jinja2.ext.loopcontrols", "jinja2.ext.do"])

NUM_FILTERS = {"float", "int", "round", "abs", "length", "count", "as_timestamp", "multiply", "log",
               "sin", "cos", "tan", "sqrt", "bitwise_and", "bitwise_or", "bitwise_xor", "ord", "sum", "average",
               "median", "statistical_mode", "max", "min", "filesizeformat", "wordcount"}
BOOL_FILTERS = {"is_number", "is_defined", "bool", "has_value", "contains", "match", "search", "is_state",
                "is_state_attr", "iif_bool"}
SAME_FILTERS = {"dictsort", "items", "string", "lower", "upper", "title", "capitalize", "trim", "e", "escape", "safe",
                "striptags", "slugify", "urlencode", "regex_replace_shorter", "list", "unique", "sort",
                "reverse", "select", "reject", "selectattr", "rejectattr", "batch", "slice"}
DATE_FILTERS = {"as_datetime", "as_local", "timestamp_local", "timestamp_utc", "relative_time",
                "time_since", "time_until", "today_at", "as_timedelta", "timedelta"}
NUM_FUNCS = {"float", "int", "range", "max", "min", "distance", "as_timestamp", "len", "round", "abs",
             "state_translated_length"}
BOOL_FUNCS = {"is_state", "is_state_attr", "has_value", "is_number", "bool", "is_defined", "is_hidden_entity",
              "is_device_attr", "iif_bool"}
DATE_FUNCS = {"now", "utcnow", "as_datetime", "as_local", "today_at", "relative_time", "time_since",
              "time_until", "strptime", "timedelta", "as_timedelta"}
STRFTIME = {"A": 9, "a": 3, "B": 9, "b": 3, "c": 24, "d": 2, "f": 6, "H": 2, "I": 2, "j": 3, "m": 2, "M": 2,
            "p": 2, "S": 2, "U": 2, "w": 1, "W": 2, "x": 8, "X": 8, "y": 2, "Y": 4, "z": 5, "Z": 5, "%": 1,
            "e": 2, "-d": 2, "-m": 2, "-H": 2, "-I": 2, "-M": 2, "-S": 2, "-j": 3}


def strftime_bound(fmt: str) -> int:
    n, i = 0, 0
    while i < len(fmt):
        if fmt[i] == "%" and i + 1 < len(fmt):
            code = fmt[i + 1]
            if code == "-" and i + 2 < len(fmt):
                code, i = "-" + fmt[i + 2], i + 1
            n += STRFTIME.get(code, 9)
            i += 2
        else:
            n += 1
            i += 1
    return n


def _dump(node: nodes.Node) -> str:
    return repr(node)


def _src(e: nodes.Node) -> str:
    if isinstance(e, nodes.Name):
        return e.name
    if isinstance(e, nodes.Call) and isinstance(e.node, nodes.Name):
        a = e.args[0].value if e.args and isinstance(e.args[0], nodes.Const) else "?"
        return f"{e.node.name}({a})"
    if isinstance(e, nodes.Filter):
        return f"|{e.name}"
    if isinstance(e, nodes.Getattr):
        return f".{e.attr}"
    return ""


@dataclass
class Ctx:
    estate: Estate
    assumptions: dict[str, int]
    scope: dict[str, B] = field(default_factory=dict)
    guards: dict[str, int] = field(default_factory=dict)  # dumped expr -> max length
    macros: dict[str, nodes.Macro] = field(default_factory=dict)
    visiting: frozenset = frozenset()
    depth: int = 0

    def child(self) -> "Ctx":
        return Ctx(self.estate, self.assumptions, dict(self.scope), dict(self.guards), dict(self.macros),
                   self.visiting, self.depth)


class Estimator:
    def __init__(self, estate: Estate, assumptions: dict[str, int]):
        self.estate = estate
        self.assumptions = assumptions
        self.cache: dict[str, B] = {}
        self.trace: list | None = None
        self.external: set[str] = set()  # entities the estate does not define (assumption applied)

    def payload_field(self) -> B:
        """One field of an external JSON payload (value_json.x, value_json['x'], value_json.get('x'))."""
        return B(self.assumptions["payload_field"], "payload", frozenset({"payload_field"}))

    # -------- entity states
    def state_of(self, entity: str | None, ctx: Ctx) -> B:
        if not entity:
            return B(LIMIT, "any", frozenset({"unknown_entity_state"})).cap(self.assumptions["unknown_entity_state"])
        domain = entity.split(".", 1)[0]
        if domain in SHORT_DOMAINS:
            return B(SHORT_DOMAINS[domain], "str")
        if entity in self.estate.selects:
            return B(self.estate.selects[entity], "str")
        if entity in self.estate.texts:
            return B(min(LIMIT, self.estate.texts[entity]), "str")
        if entity in self.estate.typed:
            return B(max(NUM, DATETIME), "str")
        if entity in self.estate.free:
            if entity in ctx.visiting:
                return B(LIMIT, "str")
            b = self.sensor_bound(self.estate.free[entity], ctx.visiting | {entity})
            return B(min(LIMIT, b.n), "str", b.assumed)
        self.external.add(entity)
        return B(self.assumptions["unknown_entity_state"], "str", frozenset({"unknown_entity_state"}))

    def sensor_bound(self, s: Sensor, visiting: frozenset = frozenset()) -> B:
        # Cached once per entity. A value computed inside a reference cycle is capped at 255 for the
        # cycle member, which is only ever larger (safer) than the cycle-free value.
        key = f"{s.path}:{s.kind}:{s.key}"
        if key in self.cache:
            return self.cache[key]
        if s.kind == "template_text":
            b = B(INF, "any", frozenset({"template_text_is_not_a_platform"}))
        elif s.fixed is not None:
            b = B(s.fixed, "str")
        elif s.kind == "template_select":
            opts = self.render_bound(s.options or "", visiting, as_expr=True)
            # SelectEntity.state: the current option only when it is one of the options, else no state.
            # One option's text is at most the element bound, or the whole rendered list when unknown.
            opt = B(opts.elem.n, "str", opts.elem.assumed) if opts.kind == "list" and opts.elem else B(
                opts.n, "str", opts.assumed)
            b = opt if s.template is None else min(opt, self.render_bound(s.template, visiting), key=lambda x: x.n)
        elif s.template is None:
            b = unbounded("raw_payload_state")  # no value_template: the state is the whole body / output
        else:
            b = self.render_bound(s.template, visiting, payload=s.kind in PAYLOAD_KINDS)
        self.cache[key] = b
        return b

    def render_bound(self, template: str, visiting: frozenset = frozenset(), payload: bool = False,
                     as_expr: bool = False) -> B:
        """Bound of a stripped render. ``payload``: value / value_json are the external payload.
        ``as_expr``: a template that is one ``{{ expression }}`` returns the expression's bound (a list keeps
        its element bound), for a template rendered as a native value such as select options."""
        try:
            tree = ENV.parse(template)
        except jinja2.TemplateSyntaxError:
            return unbounded("syntax_error")
        ctx = Ctx(self.estate, self.assumptions, visiting=visiting)
        if payload:
            ctx.scope["value"] = B(INF, "str", frozenset({"raw_payload"}))
            ctx.scope["value_json"] = B(INF, "payload", frozenset({"raw_payload"}))
        if as_expr:
            outs = [n for st in tree.body if isinstance(st, nodes.Output) for n in st.nodes
                    if not (isinstance(n, nodes.TemplateData) and not n.data.strip())]
            if len(tree.body) == 1 and len(outs) == 1 and not isinstance(outs[0], nodes.TemplateData):
                return self.expr(outs[0], ctx)
        o = self.body(tree.body, ctx)
        return B(o.core, "str", o.assumed)  # Home Assistant strips the rendered state

    # -------- statements
    def body(self, stmts: list[nodes.Node], ctx: Ctx) -> O:
        total = O()
        for st in stmts:
            total = o_cat(total, self.stmt(st, ctx))
        return total

    def stmt(self, st: nodes.Node, ctx: Ctx) -> O:
        if isinstance(st, nodes.Output):
            total = O()
            for n in st.nodes:
                total = o_cat(total, self.out(n, ctx))
            return total
        if isinstance(st, nodes.If):
            return self.if_(st, ctx)
        if isinstance(st, nodes.Assign):
            if (isinstance(st.target, nodes.Name) and isinstance(st.node, nodes.Call)
                    and isinstance(st.node.node, nodes.Name) and st.node.node.name == "namespace"):
                for k in st.node.kwargs:
                    ctx.scope[f"{st.target.name}.{k.key}"] = self.expr(k.value, ctx)
            self.assign(st.target, self.expr(st.node, ctx), ctx)
            return O()
        if isinstance(st, nodes.AssignBlock):
            b = self.body(st.body, ctx.child()).as_value()
            if st.filter is not None:
                b = self.filter_chain(st.filter, b, ctx)
            self.assign(st.target, b, ctx)
            return O()
        if isinstance(st, nodes.For):
            return self.for_(st, ctx)
        if isinstance(st, nodes.Macro):
            ctx.macros[st.name] = st
            return O()
        if isinstance(st, nodes.ExprStmt):
            self.expr(st.node, ctx)
            return O()
        if isinstance(st, (nodes.Continue, nodes.Break)):
            return O()
        if isinstance(st, (nodes.Scope, nodes.With)):
            inner = ctx.child()
            if isinstance(st, nodes.With):
                for t, v in zip(st.targets, st.values):
                    self.assign(t, self.expr(v, ctx), inner)
            return self.body(st.body, inner)
        if isinstance(st, nodes.FilterBlock):
            return o_value(self.filter_chain(st.filter, self.body(st.body, ctx.child()).as_value(), ctx))
        return o_value(unbounded(f"statement_{type(st).__name__}"))

    def out(self, n: nodes.Node, ctx: Ctx) -> O:
        if isinstance(n, nodes.TemplateData):
            return o_text(n.data)
        return o_value(self.expr(n, ctx))

    def assign(self, target: nodes.Node, b: B, ctx: Ctx) -> None:
        if isinstance(target, nodes.Name):
            ctx.scope[target.name] = b
        elif isinstance(target, nodes.NSRef):
            ctx.scope[f"{target.name}.{target.attr}"] = b
        elif isinstance(target, nodes.Tuple):
            for t in target.items:
                if b.kind in ("list", "dict") and b.elem is not None:
                    self.assign(t, b.elem, ctx)  # a component of a known tuple
                else:
                    self.assign(t, B(min(b.n, self.assumptions["attribute_text"]), "any",
                                     b.assumed | {"attribute_text"}), ctx)

    def _merge(self, ctx: Ctx, branches: list[Ctx]) -> None:
        keys = set().union(*[c.scope.keys() for c in branches])
        for k in keys:
            vals = [c.scope.get(k, ctx.scope.get(k)) for c in branches]
            ctx.scope[k] = _max(*[v for v in vals if v is not None])

    def _guards_from(self, test: nodes.Node) -> tuple[dict[str, int], dict[str, int]]:
        """Guards true in the body and in the else of ``if test``: ``x | length <= N`` and friends."""
        then, other = {}, {}
        tests = [test]
        if isinstance(test, nodes.And):
            tests = [test.left, test.right]
            for t in list(tests):
                if isinstance(t, nodes.And):
                    tests += [t.left, t.right]
        for t in tests:
            arg = None
            if isinstance(t, nodes.Call) and isinstance(t.node, nodes.Name) and t.node.name == "is_number" and t.args:
                arg = t.args[0]
            elif isinstance(t, nodes.Filter) and t.name == "is_number" and t.node is not None:
                arg = t.node
            elif isinstance(t, nodes.Test) and t.name == "number" and t.node is not None:
                arg = t.node
            if arg is not None:
                then[_dump(arg)] = NUM
                continue
            if not (isinstance(t, nodes.Compare) and len(t.ops) == 1 and isinstance(t.ops[0].expr, nodes.Const)
                    and isinstance(t.ops[0].expr.value, int)):
                continue
            lhs = t.expr
            if not (isinstance(lhs, nodes.Filter) and lhs.name in ("length", "count") and lhs.node is not None):
                continue
            n, op, key = t.ops[0].expr.value, t.ops[0].op, _dump(lhs.node)
            if op == "lteq":
                then[key] = n
            elif op == "lt":
                then[key] = n - 1
            elif op == "gt" and test is t:
                other[key] = n
            elif op == "gteq" and test is t:
                other[key] = n - 1
        return then, other

    def if_(self, st: nodes.If, ctx: Ctx) -> O:
        chain = [(st.test, st.body)] + [(e.test, e.body) for e in st.elif_]
        results, branch_ctx = [], []
        carried: dict[str, int] = {}
        for test, body in chain:
            c = ctx.child()
            c.guards.update(carried)
            self.expr(test, c)
            g_then, g_else = self._guards_from(test)
            c.guards.update(g_then)
            results.append(self.body(body, c))
            branch_ctx.append(c)
            carried.update(g_else)
        c = ctx.child()
        c.guards.update(carried)
        results.append(self.body(st.else_, c) if st.else_ else O())
        branch_ctx.append(c)
        self._merge(ctx, branch_ctx)
        return o_alt(*results)

    def _iter_count(self, it: nodes.Node, ctx: Ctx) -> tuple[int | None, B]:
        if isinstance(it, (nodes.List, nodes.Tuple)):
            items = [self.expr(i, ctx) for i in it.items]
            return len(items), _max(*items) if items else B(0)
        if isinstance(it, nodes.Const) and isinstance(it.value, (list, tuple, str)):
            return len(it.value), B(max([len(str(v)) for v in it.value] + [0]))
        if (isinstance(it, nodes.Call) and isinstance(it.node, nodes.Name) and it.node.name == "range"
                and it.args and all(isinstance(a, nodes.Const) for a in it.args)):
            r = range(*[a.value for a in it.args])
            return len(r), num()
        b = self.expr(it, ctx)
        if b.kind == "list" and (b.count is not None or b.elem is not None):
            return b.count, b.elem or B(min(b.n, INF), "any", b.assumed)
        if b.kind == "payload":  # a list in an external payload: each element is one field
            return None, self.payload_field()
        # MB-FABRIC-33 review: an element prints no longer than the whole list or text it came from (it was
        # 255, which under-counted an element of an unbounded text such as value.split('\n')).
        return None, B(b.n, "any", b.assumed)

    def for_(self, st: nodes.For, ctx: Ctx) -> O:
        count, elem = self._iter_count(st.iter, ctx)
        c = ctx.child()
        self.assign(st.target, elem, c)
        before = dict(c.scope)
        once = self.body(st.body, c)
        after1 = dict(c.scope)
        # Second pass from the state after the first: a variable that grows again builds on itself
        # (``x = x ~ ...``, ``ns.l = ns.l + [...]``); one that does not was only overwritten.
        c2 = c.child()
        self.body(st.body, c2)
        result = o_repeat(once, count)
        for k, v in c2.scope.items():
            if k not in after1:
                continue
            v1 = after1[k]
            if v.n <= v1.n and (v.count or 0) <= (v1.count or 0):
                c.scope[k] = v1
                continue
            if v.kind == "num":
                c.scope[k] = num(v)
            elif count is None:
                c.scope[k] = unbounded("loop_accumulates")
            else:
                b0 = before.get(k, B(0, v1.kind))
                step = max(0, v1.n - b0.n)
                cnt = tot = None
                if v1.kind == "list" and v1.count is not None:
                    cnt = (b0.count or 0) + count * max(0, v1.count - (b0.count or 0))
                if v1.kind == "list" and v1.total is not None:
                    tot = min(INF, (b0.total or 0) + count * max(0, v1.total - (b0.total or 0)))
                c.scope[k] = B(min(INF, b0.n + step * count), v1.kind, v1.assumed, v1.elem, cnt, tot)
        if st.else_:
            result = o_alt(result, self.body(st.else_, ctx.child()))
        for k, v in c.scope.items():
            if k in ctx.scope or "." in k:
                ctx.scope[k] = _max(ctx.scope[k], v) if k in ctx.scope else v
        return result

    # -------- expressions
    def expr(self, e: nodes.Node, ctx: Ctx) -> B:
        b = self._expr(e, ctx)
        g = ctx.guards.get(_dump(e))
        if g is not None:
            b = b.cap(g)
        if self.trace is not None and b.n > 120:
            self.trace.append((getattr(e, "lineno", 0), type(e).__name__, b.n, sorted(b.assumed), _src(e)))
        return b

    def _expr(self, e: nodes.Node, ctx: Ctx) -> B:
        if isinstance(e, nodes.Const):
            v = e.value
            if isinstance(v, bool):
                return B(len(str(v)), "bool")
            if isinstance(v, (int, float)):
                return B(len(str(v)), "num")
            if v is None:
                return B(4, "none")
            return B(len(str(v)), "str")
        if isinstance(e, nodes.TemplateData):
            return B(len(e.data))
        if isinstance(e, nodes.Name):
            if e.name in ctx.scope:
                return ctx.scope[e.name]
            if e.name in ("true", "false", "True", "False"):
                return boolean()
            if e.name in ("none", "None"):
                return B(4, "none")
            return B(self.assumptions["unknown_variable"], "any", frozenset({"unknown_variable"}))
        if isinstance(e, nodes.NSRef):
            return ctx.scope.get(f"{e.name}.{e.attr}", B(LIMIT, "any"))
        if isinstance(e, nodes.Getattr):
            if isinstance(e.node, nodes.Name) and f"{e.node.name}.{e.attr}" in ctx.scope:
                return ctx.scope[f"{e.node.name}.{e.attr}"]
            base = self.expr(e.node, ctx)
            if base.kind == "payload":
                return self.payload_field()
            if isinstance(e.node, nodes.Name) and e.node.name == "states":
                return B(LIMIT, "any", frozenset({"unknown_entity_state"}))
            if base.kind == "num" or e.attr in ("hour", "minute", "second", "day", "month", "year", "weekday",
                                                 "isoweekday", "days", "seconds", "microsecond"):
                return num(base)
            if e.attr in ("state",):
                return B(LIMIT, "str", frozenset({"unknown_entity_state"})).cap(self.assumptions["unknown_entity_state"])
            return B(self.assumptions["attribute_text"], "any", base.assumed | {"attribute_text"})
        if isinstance(e, nodes.Getitem):
            base = self.expr(e.node, ctx)
            if isinstance(e.arg, nodes.Slice):
                stop = e.arg.stop
                start = e.arg.start
                if isinstance(stop, nodes.Const) and isinstance(stop.value, int) and stop.value >= 0 and (
                        start is None or (isinstance(start, nodes.Const) and isinstance(start.value, int)
                                          and start.value >= 0)):
                    s0 = start.value if start is not None else 0
                    if base.kind == "list":
                        c = max(0, stop.value - s0)
                        cnt = min(base.count, c) if base.count is not None else c
                        return B(base.n, "list", base.assumed, base.elem, cnt, base.total)
                    if base.kind in ("any", "payload", "dict"):
                        # MB-FABRIC-33 review: it may be a list, whose slice prints longer than stop - start
                        # characters (but never longer than the whole list), so only a string is cut.
                        return base
                    return B(min(base.n, max(0, stop.value - s0)), base.kind, base.assumed)
                return base
            if base.kind == "payload":
                return self.payload_field()
            if base.kind in ("list", "dict") and base.elem is not None:
                return base.elem
            if base.kind == "str":
                return B(min(base.n, 1), "str", base.assumed)
            return B(self.assumptions["attribute_text"], "any", base.assumed | {"attribute_text"})
        if isinstance(e, (nodes.List, nodes.Tuple)):
            items = [self.expr(i, ctx) for i in e.items]
            elem = _max(*items) if items else B(0)
            n = sum(i.n + 4 for i in items) + 2
            return B(min(INF, n), "list", elem.assumed, elem, len(items), min(INF, sum(i.n for i in items)))
        if isinstance(e, nodes.Dict):
            keys = [self.expr(i.key, ctx) for i in e.items]
            vals = [self.expr(i.value, ctx) for i in e.items]
            if not vals:
                return B(2, "dict", frozenset(), None, 0, 0)
            n = sum(k.n + v.n + 6 for k, v in zip(keys, vals)) + 2
            # elem covers keys too, so ``for k, v in d.items()`` stays an upper bound for k
            return B(min(INF, n), "dict", frozenset().union(*[v.assumed for v in vals]), _max(*keys, *vals), len(vals))
        if isinstance(e, nodes.Concat):
            return _add(*[self.expr(n, ctx) for n in e.nodes])
        if isinstance(e, nodes.Add):
            a, b = self.expr(e.left, ctx), self.expr(e.right, ctx)
            if a.kind == "num" and b.kind == "num":
                return num(a, b)
            if a.kind == "list" and b.kind == "list":
                cnt = (a.count + b.count) if a.count is not None and b.count is not None else None
                tot = min(INF, a.total + b.total) if a.total is not None and b.total is not None else None
                return B(min(INF, a.n + b.n), "list", a.assumed | b.assumed, _max(a.elem or B(0), b.elem or B(0)),
                         cnt, tot)
            if a.kind in ("str",) or b.kind in ("str",):
                return _add(a, b)
            return B(max(NUM, min(INF, a.n + b.n)), "any", a.assumed | b.assumed)
        if isinstance(e, (nodes.Sub, nodes.Div, nodes.FloorDiv, nodes.Pow, nodes.Neg, nodes.Pos)):
            parts = [self.expr(n, ctx) for n in e.iter_child_nodes()]
            return num(*parts)
        if isinstance(e, nodes.Mod):
            a = self.expr(e.left, ctx)
            if a.kind == "str" and isinstance(e.left, nodes.Const):
                return _add(a, self.expr(e.right, ctx))
            return num(a)
        if isinstance(e, nodes.Mul):
            a, b = self.expr(e.left, ctx), self.expr(e.right, ctx)
            if a.kind == "str" or b.kind == "str":
                return unbounded("string_repeat")
            return num(a, b)
        if isinstance(e, (nodes.Compare, nodes.Not, nodes.Test)):
            for n in e.iter_child_nodes():
                self.expr(n, ctx)
            return boolean()
        if isinstance(e, (nodes.And, nodes.Or)):
            a, b = self.expr(e.left, ctx), self.expr(e.right, ctx)
            if a.kind == "bool" and b.kind == "bool":
                return boolean(a, b)
            return _max(a, b)
        if isinstance(e, nodes.CondExpr):
            c = ctx.child()
            self.expr(e.test, c)
            g_then, g_else = self._guards_from(e.test)
            t = ctx.child()
            t.guards.update(g_then)
            o = ctx.child()
            o.guards.update(g_else)
            return _max(self.expr(e.expr1, t), self.expr(e.expr2, o) if e.expr2 is not None else B(0))
        if isinstance(e, nodes.Filter):
            base = self.expr(e.node, ctx) if e.node is not None else B(0)
            return self.filter_(e, base, ctx)
        if isinstance(e, nodes.Call):
            return self.call(e, ctx)
        if isinstance(e, nodes.Slice):
            return B(0)
        if isinstance(e, nodes.Keyword):
            return self.expr(e.value, ctx)
        if isinstance(e, nodes.Operand):
            return self.expr(e.expr, ctx)
        return unbounded(f"expression_{type(e).__name__}")

    def _const_arg(self, e: nodes.Filter | nodes.Call, i: int, kw: str, default: Any = None) -> Any:
        if len(e.args) > i and isinstance(e.args[i], nodes.Const):
            return e.args[i].value
        for k in e.kwargs:
            if k.key == kw and isinstance(k.value, nodes.Const):
                return k.value.value
        if len(e.args) > i or any(k.key == kw for k in e.kwargs):
            return ...  # given but not a constant
        return default

    def filter_chain(self, f: nodes.Filter, base: B, ctx: Ctx) -> B:
        # FilterBlock / AssignBlock filter: the innermost filter has node=None and applies to base
        if f.node is not None:
            base = self.filter_chain(f.node, base, ctx)
        return self.filter_(f, base, ctx)

    def filter_(self, e: nodes.Filter, base: B, ctx: Ctx) -> B:
        name = e.name
        args = [self.expr(a, ctx) for a in e.args] + [self.expr(k.value, ctx) for k in e.kwargs]
        if name in NUM_FILTERS:
            if name in ("max", "min") and base.kind == "list" and base.elem is not None:
                return base.elem
            if name in ("int", "length", "count", "wordcount", "ord"):
                return B(NUM_INT, "num", base.assumed)
            if name == "round":
                k = self._const_arg(e, 0, "precision", 0)
                if isinstance(k, int) and k >= 0 and self._const_arg(e, 1, "method", "common") != ...:
                    return B(min(NUM, NUM_INT + 1 + k), "num", base.assumed)
            return num(base)
        if name in BOOL_FILTERS:
            return boolean(base)
        if name in DATE_FILTERS:
            return B(DATETIME, "str", base.assumed)
        if name in SAME_FILTERS:
            return base
        if name == "truncate":
            length = self._const_arg(e, 0, "length", 255)
            leeway = self._const_arg(e, 3, "leeway", JINJA_DEFAULT_LEEWAY)
            if isinstance(length, int) and isinstance(leeway, int):
                return B(min(base.n, length + leeway), "str", base.assumed)
            return base
        if name in ("default", "d"):
            return _max(base, *args) if args else base
        if name == "replace":
            old, new = self._const_arg(e, 0, "old"), self._const_arg(e, 1, "new")
            if isinstance(old, str) and isinstance(new, str) and len(new) <= max(1, len(old)):
                return base
            if isinstance(old, str) and isinstance(new, str) and old:
                return B(min(INF, base.n * -(-len(new) // len(old))), "str", base.assumed)
            return unbounded("replace_unknown")
        if name == "regex_replace":
            new = self._const_arg(e, 1, "replace", "")
            if isinstance(new, str) and "\\" not in new and len(new) <= 1:
                return base
            return unbounded("regex_replace")
        if name == "join":
            sep = self._const_arg(e, 0, "d", "")
            if base.kind == "list" and base.count is not None and isinstance(sep, str):
                el = base.elem or B(LIMIT)
                body = base.total if base.total is not None else el.n * base.count
                return B(min(INF, body + len(sep) * max(0, base.count - 1)), "str", base.assumed)
            return unbounded("join_unknown_list")
        if name in ("first", "last", "random"):
            if base.kind == "list" and base.elem is not None:
                return base.elem
            return B(min(base.n, 1), "str", base.assumed) if base.kind == "str" else B(
                self.assumptions["attribute_text"], "any", base.assumed | {"attribute_text"})
        if name in ("timestamp_custom", "strftime"):
            fmt = self._const_arg(e, 0, "format_string", "%Y-%m-%d %H:%M:%S")
            return B(strftime_bound(fmt) if isinstance(fmt, str) else DATETIME, "str", base.assumed)
        if name == "format":
            return _add(base, *args)
        if name == "center":
            w = self._const_arg(e, 0, "width", 80)
            return B(max(base.n, w if isinstance(w, int) else INF), "str", base.assumed)
        if name in ("map",):
            return B(base.n, "list", base.assumed, None, base.count)
        if name in ("tojson", "to_json"):
            return B(base.n * 2 + 2 if base.n < INF else INF, "str", base.assumed)
        if name == "iif":
            return _max(*args) if args else boolean()
        if name in ("states", "state_translated"):
            ent = e.node.value if isinstance(e.node, nodes.Const) else None
            return self.state_of(ent if isinstance(ent, str) else None, ctx)
        return unbounded(f"filter_{name}")

    def call(self, e: nodes.Call, ctx: Ctx) -> B:
        fn = e.node
        name = fn.name if isinstance(fn, nodes.Name) else (fn.attr if isinstance(fn, nodes.Getattr) else None)
        args = [self.expr(a, ctx) for a in e.args]
        for k in e.kwargs:
            self.expr(k.value, ctx)
        if isinstance(fn, nodes.Name):
            if name in ("states", "state_translated"):
                ent = e.args[0].value if e.args and isinstance(e.args[0], nodes.Const) else None
                return self.state_of(ent if isinstance(ent, str) else None, ctx)
            if name == "state_attr":
                ent = e.args[0].value if len(e.args) > 1 and isinstance(e.args[0], nodes.Const) else None
                att = e.args[1].value if len(e.args) > 1 and isinstance(e.args[1], nodes.Const) else None
                src = self.estate.attrs.get((ent, att))
                if src is not None and src.entity_id not in ctx.visiting:
                    b = self.sensor_bound(src, ctx.visiting | {src.entity_id})
                    return B(b.n, "any", b.assumed)
                return B(self.assumptions["attribute_text"], "any", frozenset({"attribute_text"}))
            if name in NUM_FUNCS:
                return num(*args)
            if name in BOOL_FUNCS:
                return boolean(*args)
            if name in DATE_FUNCS:
                return B(DATETIME, "str")
            if name == "iif":
                return _max(*args[1:]) if len(args) > 1 else boolean()
            if name == "namespace":
                for k in e.kwargs:
                    pass
                return B(0, "any")
            if name in ("dict",):
                return B(LIMIT, "any")
            if name in ctx.macros:
                if ctx.depth > 5:
                    return unbounded("macro_recursion")
                m = ctx.macros[name]
                c = ctx.child()
                c.depth += 1
                c.scope = {k: v for k, v in c.scope.items()}
                for i, a in enumerate(m.args):
                    if i < len(args):
                        c.scope[a.name] = args[i]
                    elif i - (len(m.args) - len(m.defaults)) >= 0:
                        c.scope[a.name] = self.expr(m.defaults[i - (len(m.args) - len(m.defaults))], ctx)
                    else:
                        c.scope[a.name] = B(LIMIT, "any")
                return self.body(m.body, c).as_value()
            return unbounded(f"function_{name}")
        # method calls
        base = self.expr(fn.node, ctx) if isinstance(fn, nodes.Getattr) else B(LIMIT)
        if name in ("strftime",):
            fmt = e.args[0].value if e.args and isinstance(e.args[0], nodes.Const) else None
            return B(strftime_bound(fmt) if isinstance(fmt, str) else DATETIME, "str")
        if name in ("isoformat",):
            return B(DATETIME, "str")
        if name in ("lower", "upper", "title", "capitalize", "strip", "lstrip", "rstrip", "split", "items", "keys",
                    "values", "get") and name not in ("get",):
            if name == "split":
                return B(base.n, "list", base.assumed, B(base.n, "str", base.assumed), None)
            return base
        if name in ("total_seconds", "timestamp", "count", "find", "index", "weekday", "isoweekday"):
            return num(base)
        if name in ("startswith", "endswith", "isdigit", "isnumeric"):
            return boolean(base)
        if name in ("replace",):
            return unbounded("replace_method")
        if name in ("get",):
            if base.kind == "dict" and base.elem is not None:
                return _max(base.elem, *args[1:]) if len(args) > 1 else _max(base.elem, B(4, "none"))
            if base.kind == "payload":  # a payload field, or the default when the key is missing
                m = _max(self.payload_field(), *args[1:])
                return B(m.n, "payload", m.assumed)
            # MB-FABRIC-33 review: the default (second argument) is returned when the key is missing
            return _max(B(self.assumptions["attribute_text"], "any", base.assumed | {"attribute_text"}), *args[1:])
        if name in ("append", "update"):
            return B(0)
        return unbounded(f"method_{name}")


# --------------------------------------------------------------------------------------------- report
@dataclass
class Finding:
    package: str
    path: str
    key: str
    entity_id: str | None
    bound: int
    verdict: str
    assumed: list[str]
    kind: str = "template"

    @property
    def id(self) -> str:
        return f"{self.package}#{self.key}"



def load_contract(root: Path = ROOT) -> dict[str, Any]:
    return json.loads((root / CONTRACT).read_text(encoding="utf-8"))


def build(root: Path = ROOT, extra: list[Path] | None = None, contract: dict[str, Any] | None = None
          ) -> tuple[list[Sensor], "Estimator", int]:
    """Every entity with a written state (template sensors and the MB-FABRIC-33 kinds) in the live estate, the
    inventory drafts and ``extra``, and the estimator."""
    contract = contract or load_contract(root)
    pkgs = []
    for name, src, raw in live_packages(root) + draft_packages(root):
        try:
            pkgs.append((name, src, load_yaml(raw)))
        except yaml.YAMLError:
            pkgs.append((name, src, None))
    for p in extra or []:
        p = Path(p).resolve()
        pkgs.append((p.name, str(p.relative_to(root)) if p.is_relative_to(root) else str(p), load_yaml(p)))
    sensors, est = build_from(pkgs, contract["assumptions"])
    return sensors, est, len(pkgs)


def build_from(pkgs: list[tuple[str, str, Any]], assumptions: dict[str, int]) -> tuple[list[Sensor], "Estimator"]:
    """Entities and estimator for parsed packages ``(name, path, document)`` (the tests use it directly)."""
    estate = Estate.build(pkgs)
    sensors: list[Sensor] = []
    for name, rel, pkg in pkgs:
        for s in entities_in(pkg, name, rel):
            sensors.append(s)
            if s.entity_id and s.typed:
                estate.typed.add(s.entity_id)
    for name, rel, pkg in pkgs:  # attributes the estate defines are measured from their own templates
        for b in _blocks(pkg):
            for raw in b.get("sensor") or []:
                if not isinstance(raw, dict) or not isinstance(raw.get("attributes"), dict):
                    continue
                for s in sensors_in({"template": [{"sensor": [raw]}]}, name, rel):
                    if not s.entity_id:
                        continue
                    for att, tpl in raw["attributes"].items():
                        estate.attrs.setdefault((s.entity_id, str(att)), Sensor(
                            name, rel, f"{s.key}#{att}", s.entity_id, str(tpl), False, "attribute"))
    for s in sensors:
        if s.entity_id and not s.typed and s.kind != "template_text":
            estate.free.setdefault(s.entity_id, s)
    return sensors, Estimator(estate, assumptions)


def scan(root: Path = ROOT, extra: list[Path] | None = None, contract: dict[str, Any] | None = None,
         built: tuple | None = None) -> tuple[list[Finding], dict[str, Any]]:
    """One Finding per free-text entity (every kind) in the live estate, the drafts and ``extra``."""
    sensors, est, npkgs = built or build(root, extra, contract)
    out, stats = [], {"packages": npkgs, "template_sensors": sum(s.kind == "template" for s in sensors),
                      "entities": len(sensors), "typed": 0, "free_text": 0, "kinds": {k: 0 for k in KINDS}}
    for s in sensors:
        stats["kinds"][s.kind] += 1
        if s.typed:
            stats["typed"] += 1
            continue
        stats["free_text"] += 1
        b = est.sensor_bound(s)
        verdict = ("invalid" if s.kind == "template_text" else "unbounded" if b.n >= INF
                   else "over" if b.n > LIMIT else "fits")
        out.append(Finding(s.package, s.path, s.key, s.entity_id, min(b.n, INF), verdict, sorted(b.assumed), s.kind))
    return out, stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true", help="print every finding as JSON")
    ap.add_argument("--all", action="store_true", help="also list sensors that fit")
    ap.add_argument("files", nargs="*", type=Path, help="extra package files to check (e.g. a candidate)")
    a = ap.parse_args(argv)
    contract = load_contract()
    findings, stats = scan(ROOT, [f.resolve() for f in a.files], contract)
    known = {k["id"] for k in contract.get("known", [])}
    rows = [f for f in findings if a.all or f.verdict != "fits"]
    if a.json:
        print(json.dumps({"stats": stats, "findings": [f.__dict__ | {"known": f.id in known} for f in rows]}, indent=1))
    else:
        kinds = ", ".join(f"{k} {n}" for k, n in stats["kinds"].items() if n)
        print(f"{stats['packages']} packages, {stats['entities']} entities ({kinds}), "
              f"{stats['free_text']} free text, {sum(f.verdict != 'fits' for f in findings)} can pass {LIMIT}")
        for f in rows:
            b = "unbounded" if f.verdict in ("unbounded", "invalid") else str(f.bound)
            print(f"{f.verdict:9} {b:>9}  {'known' if f.id in known else 'NEW  '}  {f.kind:15} {f.id}  "
                  f"[{', '.join(f.assumed)}]")
    new = [f for f in findings if f.verdict != "fits" and f.id not in known]
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main())
