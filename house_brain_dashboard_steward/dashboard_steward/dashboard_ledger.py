"""Deletion-readiness ledger v2: entity coverage plus content-unit coverage (Steward 0.1.3). Pure, no I/O.

Home Center deep dive R2 section 6 and section 9 (``docs/validation/HOME_CENTER_MAIN_DASHBOARD_DEEP_DIVE_R2_2026-11-23.md``),
built as design D-A of ``docs/validation/DASHBOARD_SNAPSHOT_KIND_2026-11-23.md`` (owner pop-up 2026-11-23 "Build D-A"),
hardened after the independent review of PR #1938 (findings R3, R4: the first rule listed unit kinds and missed many).

This module is the **only** implementation of the rules. The Steward page (``coverage.ledger``) and the offline tools
(``tools/dashboard_steward/coverage_ledger.py``, ``tools/dashboard_steward/snapshot_unpack.py``) all call it.

Entity rows (v1 keys, unchanged rules)
    ``refs``, ``dead``, ``covered``, ``retired``, ``missing``, ``missing_controls``.

Content units (new in v2): **everything is a unit except a plain entity card**
    The gate guards a deletion, so the rule is inverted: a card is a unit unless it is *plain*, that is it is not a
    ``custom:`` card, holds no template, and has no key but ``type``, ``entity`` and ``entities``, where ``entity`` is
    an entity id and ``entities`` lists entity ids or rows that are only ``{"entity": <id>}``, and it names at least one
    entity (a bare ``clock`` or ``shopping-list`` is a unit). A plain card shows
    nothing the entity rows do not already cover. Any other key (a name, a tap action, a header, a footer, a row type,
    a nested card, a filter, an area, a navigation button) makes the whole card one unit.

    Containers (``vertical-stack``, ``horizontal-stack``, ``grid``) are walked into; their own fields other than
    ``type``, ``cards``, ``columns`` and ``square`` (a title, for example) form one more unit, the *shell*. Sections are
    walked the same way (layout keys ``type``, ``cards``, ``column_span``, ``row_span``). Every badge that is a mapping
    is a unit (a bare entity-id badge is an entity reference), wherever it sits: view badges, section badges and a view
    header's or footer's badges hash alike, so a badge counts as covered when the same badge (entity, name, options)
    is anywhere on the main dashboard, the same way a card does. A view header or footer is walked: its ``card``, its
    badges, and a shell of any field other than its layout keys (``layout``, ``badges_position``, ``badges_wrap``). A dashboard or view ``strategy`` is a unit, so a
    strategy dashboard is never ready by accident. A shape that cannot be read (a card that is not a mapping,
    ``cards`` that is not a list, nesting too deep) is a ``_malformed`` unit: it reads missing, never empty.

    Not units, stated rather than hidden: a view's own title, path and icon (deleting a dashboard removes its
    navigation by definition), and where on the main dashboard a covered card or badge sits (position, like a header's
    layout keys, is presentation; the owner reviews the canary before any deletion).

    Hash: the unit redacted exactly like the export (``redact.py``), keys as strings, line endings ``\r\n`` read as
    ``\n`` and trailing spaces at line ends dropped (nothing else: list order and blank lines are visible content and
    count), then canonical JSON and ``sha256[:16]``. A verbatim transplant (Deployer 0.3.52) gives the same hash; any
    visible edit gives a different one.

``ready`` is True only when ``missing`` and ``units_missing`` are both empty. Readiness is necessary, not sufficient:
deleting a dashboard still needs the owner's pop-up and an archive copy first. Retiring an entity or a unit is an
owner decision passed in, never inferred here. No adaptive part (R2 section 5: the gate guards a destructive action).
"""
from __future__ import annotations

import hashlib
import json
import re

from . import lovelace as L
from .redact import redact

SCHEMA = "dashboard_steward_coverage_ledger.v2"
PREVIEW_CHARS = 120
MAX_DEPTH = 40
CONTAINER_TYPES = frozenset({"vertical-stack", "horizontal-stack", "grid"})
CONTAINER_LAYOUT = frozenset({"type", "cards", "columns", "square"})
SECTION_LAYOUT = frozenset({"type", "cards", "column_span", "row_span", "sections", "badges"})
PLAIN_KEYS = frozenset({"type", "entity", "entities"})
HEADER_LAYOUT = frozenset({"card", "badges", "layout", "badges_position", "badges_wrap"})
_ENTITY = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")
_PREVIEW_KEYS = ("content", "heading", "title", "name", "text", "label", "url", "image", "area", "type")


class _TooDeep(ValueError):
    pass


def _has_template(node, depth: int = 0) -> bool:
    if depth > MAX_DEPTH:
        raise _TooDeep()
    if isinstance(node, str):
        return "{{" in node or "{%" in node
    if isinstance(node, dict):
        return any(_has_template(k, depth + 1) or _has_template(v, depth + 1) for k, v in node.items())
    if isinstance(node, list):
        return any(_has_template(v, depth + 1) for v in node)
    return False


def _is_entity(v) -> bool:
    return isinstance(v, str) and bool(_ENTITY.match(v))


def is_plain(card: dict) -> bool:
    ctype = card.get("type")
    if not isinstance(ctype, str) or ctype.startswith("custom:") or set(card) - PLAIN_KEYS:
        return False
    if "entity" in card and not _is_entity(card["entity"]):
        return False
    rows = card.get("entities", [])
    if not isinstance(rows, list) or ("entity" not in card and not rows):
        return False                              # a card that names no entity shows something else (clock, list)
    for row in rows:
        if not (_is_entity(row) or (isinstance(row, dict) and set(row) == {"entity"} and _is_entity(row["entity"]))):
            return False
    return not _has_template(card)


def _malformed(where: str, value) -> dict:
    return {"type": "_malformed", "at": where, "value": value if isinstance(value, (dict, list, str)) else repr(value)}


def _shell(obj: dict, layout: frozenset, kind: str):
    extra = {k: v for k, v in obj.items() if k not in layout}
    return {"type": f"_{kind}_shell", "of": obj.get("type"), **extra} if extra else None


def _walk_card(card, where: str, out: list, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise _TooDeep()
    if not isinstance(card, dict):
        out.append(_malformed(where, card))
        return
    ctype = card.get("type") if isinstance(card.get("type"), str) else ""
    if ctype in CONTAINER_TYPES:
        if not isinstance(card.get("cards", []), list):
            out.append(card)                      # unreadable container: the whole of it is one unit
            return
        shell = _shell(card, CONTAINER_LAYOUT, "container")
        if shell:
            out.append(shell)
        for i, sub in enumerate(card.get("cards", [])):
            _walk_card(sub, f"{where}/cards/{i}", out, depth + 1)
        return
    if not is_plain(card):
        out.append(card)


def _walk_badges(badges, where: str, out: list) -> None:
    if badges is None:
        return
    if not isinstance(badges, list):
        out.append(_malformed(where, badges))
        return
    for b in badges:
        if isinstance(b, dict):
            out.append({"type": "_badge", "badge": b})
        elif not _is_entity(b):
            out.append(_malformed(where, b))


def _walk_cards(cards, where: str, out: list, depth: int) -> None:
    if cards is None:
        return
    if not isinstance(cards, list):
        out.append(_malformed(where, cards))
        return
    for i, card in enumerate(cards):
        _walk_card(card, f"{where}/{i}", out, depth + 1)


def _walk_section(sec, where: str, out: list, depth: int) -> None:
    if depth > MAX_DEPTH:
        raise _TooDeep()
    if not isinstance(sec, dict):
        out.append(_malformed(where, sec))
        return
    shell = _shell(sec, SECTION_LAYOUT, "section")
    if shell:
        out.append(shell)
    _walk_cards(sec.get("cards"), f"{where}/cards", out, depth)
    _walk_badges(sec.get("badges"), f"{where}/badges", out)
    subs = sec.get("sections")
    if subs is not None:
        if not isinstance(subs, list):
            out.append(_malformed(f"{where}/sections", subs))
        else:
            for i, sub in enumerate(subs):
                _walk_section(sub, f"{where}/sections/{i}", out, depth + 1)


def _unit_objects(config) -> list:
    out: list = []
    if config is None or config == {}:
        return out
    if not isinstance(config, dict):
        return [_malformed("/", config)]
    if "strategy" in config:
        out.append({"type": "_dashboard_strategy", "strategy": config["strategy"]})
    views = config.get("views")
    if views is None:
        return out
    if not isinstance(views, list):
        return out + [_malformed("/views", views)]
    for vi, view in enumerate(views):
        vp = f"/views/{vi}"
        if not isinstance(view, dict):
            out.append(_malformed(vp, view))
            continue
        if "strategy" in view:
            out.append({"type": "_view_strategy", "strategy": view["strategy"]})
        _walk_cards(view.get("cards"), f"{vp}/cards", out, 0)
        secs = view.get("sections")
        if secs is not None:
            if not isinstance(secs, list):
                out.append(_malformed(f"{vp}/sections", secs))
            else:
                for si, sec in enumerate(secs):
                    _walk_section(sec, f"{vp}/sections/{si}", out, 0)
        _walk_badges(view.get("badges"), f"{vp}/badges", out)
        side = view.get("sidebar")
        if isinstance(side, dict):
            for si, sec in enumerate(side.get("sections") or [] if isinstance(side.get("sections"), list) else []):
                _walk_section(sec, f"{vp}/sidebar/sections/{si}", out, 0)
        elif side is not None:
            out.append(_malformed(f"{vp}/sidebar", side))
        for k in ("header", "footer"):
            part = view.get(k)
            if part is None:
                continue
            if not isinstance(part, dict):
                out.append(_malformed(f"{vp}/{k}", part))
                continue
            if "card" in part:
                _walk_card(part["card"], f"{vp}/{k}/card", out, 0)
            _walk_badges(part.get("badges"), f"{vp}/{k}/badges", out)
            shell = _shell(part, HEADER_LAYOUT, f"view_{k}")
            if shell:
                out.append(shell)
    return out


def _normalize(node):
    if isinstance(node, str):
        return "\n".join(line.rstrip() for line in node.replace("\r\n", "\n").split("\n"))
    if isinstance(node, dict):
        return {str(k): _normalize(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_normalize(v) for v in node]
    return node


def unit_hash(card) -> str:
    red, _ = redact(card)
    canon = json.dumps(_normalize(red), sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def _preview(card) -> str:
    red, _ = redact(card)
    if not isinstance(red, dict):
        return str(red)[:PREVIEW_CHARS]
    ctype = red.get("type") if isinstance(red.get("type"), str) else "?"
    text = ""
    for k in _PREVIEW_KEYS:
        if k != "type" and isinstance(red.get(k), str) and red[k].strip():
            text = red[k]
            break
    if not text and isinstance(red.get("card"), dict):          # conditional and friends: preview what it shows
        return f"{ctype} > {_preview(red['card'])}"[:PREVIEW_CHARS]
    if not text and isinstance(red.get("at"), str):              # malformed: where it is
        text = red["at"]
    return (ctype + (": " + " ".join(text.split()) if text else ""))[:PREVIEW_CHARS]


def units(config) -> dict:
    """``{hash: {"type": ..., "preview": ...}}`` for every content unit of a dashboard (duplicates count once)."""
    try:
        objs = _unit_objects(config)
    except (_TooDeep, RecursionError):
        objs = [_malformed("/", "nesting deeper than %d levels" % MAX_DEPTH)]
    out = {}
    for obj in objs:
        try:
            h = unit_hash(obj)
        except (RecursionError, TypeError, ValueError):
            obj = _malformed("/", "unhashable unit")
            h = unit_hash(obj)
        if h not in out:
            t = obj.get("type") if isinstance(obj, dict) and isinstance(obj.get("type"), str) else "?"
            out[h] = {"type": t, "preview": _preview(obj)}
    return out


def _unit_cards(config):
    """Compatibility for callers and tests: the unit objects (cards, shells, badges, malformed markers)."""
    return list(_unit_objects(config))


def _is_unit(card) -> bool:
    """True when this one card (not a container) would be a unit."""
    return not isinstance(card, dict) or not is_plain(card)


def ledger(candidate: dict, old: dict, live: set | None = None, retired: frozenset = frozenset(),
           retired_units: frozenset = frozenset()) -> dict:
    have = set(L.walk(candidate).entity_ids())
    have_units = set(units(candidate))
    out, total_missing, total_units_missing = {}, set(), set()
    for name, cfg in old.items():
        refs = set(L.walk(cfg).entity_ids())
        dead = refs - live if live is not None else set()
        alive = refs - dead
        missing = alive - have - retired
        u = units(cfg)
        u_missing = set(u) - have_units - retired_units
        out[name] = {
            "refs": len(refs), "dead": len(dead), "covered": len(alive & have), "retired": len(alive & retired),
            "missing": sorted(missing),
            "missing_controls": sorted(e for e in missing if L.domain(e) in L.ACTUATOR_DOMAINS),
            "units": len(u), "units_covered": len(set(u) & have_units),
            "units_retired": len((set(u) - have_units) & retired_units),
            "units_missing": [{"hash": h, **u[h]} for h in sorted(u_missing)],
            "ready": not missing and not u_missing,
        }
        total_missing |= missing
        total_units_missing |= u_missing
    return {"schema": SCHEMA, "dashboards": out,
            "total_missing": len(total_missing),
            "total_missing_controls": sum(1 for e in total_missing if L.domain(e) in L.ACTUATOR_DOMAINS),
            "total_units_missing": len(total_units_missing),
            "live_list_used": live is not None}
