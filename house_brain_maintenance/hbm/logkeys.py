"""0.9.74 stable problem keys for Home Assistant log errors (MB-FABRIC-28).

Until 0.9.73 a log error's problem key was ``log:<logger>:<file>:<line>``, Home Assistant's own grouping of its
system log (``system_log`` keys a row by logger, source file and line, and the exception's root cause). A Core update
that only moves a line changed the key: the same 255-character state error was ``core.py:2568`` in 2026.11.3 and
``core.py:2572`` in 2026.12.2, so it looked new, lost its review, its recurrence count and its "reported this week"
mark, and was reported again.

The key is now ``log:<logger>:<file>:m<h>``: the logger, the source file without its line, and ``h``, the first
HASH_CHARS hex characters of a SHA-256 over the logger, the file and the message *template*:

* the template is the first message with its changing parts masked (URLs, quoted values, object reprs, MAC and IP
  addresses, times, ids, entity ids, lists, numbers), plus the exception's class name when there is one, so two
  different errors from one line stay two problems and the same error with other values stays one;
* a few Core log formats whose first value is free text (KNOWN_FORMATS, read from the Home Assistant 2026.12.2
  source) match by their format string, so "State <any text> for <entity> is longer than 255" is one template;
* the file is relative to Home Assistant or the config folder (as ``system_log`` gives it), or cut after
  ``site-packages/`` for a library, so a Python upgrade inside Core does not change it either.

A small memory (the ``log_keys`` doc, a cache: rebuilt by itself when lost) keeps, for each ``(logger, file:line)``,
the templates it has shown and their keys, so the key stays put when Home Assistant's row rotates its five kept messages,
and after a restart in the same Core version, whatever the message says (Home Assistant's own grouping, as before).
After a Core update a row is matched again by template, never by line alone (the line may now hold another error). A
custom integration's update does not change the Core version, so there a reused line keeps its key, as it did before. The memory also gives the exact old key of every row read, so
open problems are moved to the new key in place (``migrate_*``): first-seen time, polls, alerted mark, "reported this
week", fingerprints, reviews, recurrence episodes, Messages entries and "Known, leave it" marks travel with the
problem, and nothing is announced again.

Read-only towards Home Assistant; writes only this App's own state. ``CONTROL_AUTHORITY=NONE``. $0.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter

DOC = "log_keys"
FREE_DOC = "free_reviews"           # freelane.DOC (named here: logkeys imports no App module; a test pins both)
MESSAGES_DOC = "messages"           # messages.DOC
KEY_PREFIX = "log:"
FLOOD_PREFIX = "hk:log_flood:"
HASH_CHARS = 10
TEMPLATE_ID_CHARS = 16
MAX_KEY = 120                       # the Messages list keeps a problem key to 120 characters
LOGGER_CHARS = 55
FILE_CHARS = 48
MESSAGE_CHARS = 4000                # a message is templated from at most this many characters
MAX_MESSAGES = 5                    # Home Assistant keeps at most five distinct messages per row
MAX_ROWS = 400
MAX_TEMPLATES = 12
KEEP_DAYS = 60
SEEN_WRITE_SECONDS = 3600           # a row only seen again is written back at most hourly (fewer SD-card writes)
RE_PART_BAD = re.compile(r"[^A-Za-z0-9_./+-]")
RE_TID = re.compile(r"^[0-9a-f]{16}$")
RE_NEW_KEY = re.compile(r"^log:[A-Za-z0-9_./+-]{1,55}:[A-Za-z0-9_./+-]{1,48}:m[0-9a-f]{10}$")

# Entity domains whose ids are masked (an entity id in a message is a value, not the error). Services such as
# ``light.turn_on`` are masked the same way, which is wanted: the failing call is the error, not its target.
ENTITY_DOMAINS = (
    "ai_task", "air_quality", "alarm_control_panel", "assist_satellite", "automation", "binary_sensor", "button",
    "calendar", "camera", "climate", "conversation", "counter", "cover", "date", "datetime", "device_tracker",
    "event", "fan", "geo_location", "group", "humidifier", "image", "image_processing", "input_boolean",
    "input_button", "input_datetime", "input_number", "input_select", "input_text", "lawn_mower", "light", "lock",
    "media_player", "notify", "number", "person", "remote", "scene", "schedule", "script", "select", "sensor",
    "siren", "stt", "sun", "switch", "tag", "text", "time", "timer", "todo", "tts", "update", "vacuum", "valve",
    "wake_word", "water_heater", "weather", "zone")

# Masks, in order. Placeholders use characters a log message does not contain, so a mask never matches another.
_MASKS = (
    (re.compile(r"(?i)\b[a-z][a-z0-9+.-]{1,15}://[^\s'\"<>()]+"), "\u00abu\u00bb"),
    (re.compile(r"(?i)\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b"), "\u00abe\u00bb"),
    (re.compile(r"(?<![\w'])'(?:[^'\\\n]|\\.){0,300}'(?!\w)"), "\u00abq\u00bb"),
    (re.compile(r'(?<![\w"])"(?:[^"\\\n]|\\.){0,300}"(?!\w)'), "\u00abq\u00bb"),
    (re.compile(r"`[^`\n]{0,300}`"), "\u00abq\u00bb"),
    (re.compile(r"<[^<>\n]{1,300}>"), "\u00abo\u00bb"),
    (re.compile(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b"), "\u00abm\u00bb"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}(?::\d{1,5})?\b"), "\u00abp\u00bb"),
    (re.compile(r"(?i)(?<![\w:])(?=[0-9a-f:]*::|(?:[0-9a-f]{1,4}:){3})[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}(?![\w:])"),
     "\u00abp\u00bb"),
    (re.compile(r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:?\d{2})?)?"),
     "\u00abt\u00bb"),
    (re.compile(r"\b\d{1,2}:\d{2}(?::\d{2}(?:\.\d+)?)?\b"), "\u00abt\u00bb"),
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "\u00abi\u00bb"),
    (re.compile(r"\b(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{16,}\b"), "\u00abi\u00bb"),
    (re.compile(r"\b(?:" + "|".join(ENTITY_DOMAINS) + r")\.[a-z0-9_]+\b"), "\u00abx\u00bb"),
    (re.compile(r"\[[^\[\]\n]{0,300}\]"), "\u00abl\u00bb"),
    (re.compile(r"\{[^{}\n]{0,300}\}"), "\u00abl\u00bb"),
    (re.compile(r"(?<![\w.])[-+]?\d+(?:[.,]\d+)*(?:[eE][-+]?\d+)?"), "\u00abn\u00bb"),
)
RE_SPACE = re.compile(r"\s+")
RE_EXC_LINE = re.compile(r"^([A-Za-z_][\w.]{0,200})(?::|$)")

# Core log formats whose values include free text (Seen in the Home Assistant 2026.12.2 source). (file as
# ``system_log`` gives it, logger or None for any, format). A message that matches one is templated by its format.
KNOWN_FORMATS = (
    ("core.py", "homeassistant.core", "State %s for %s is longer than %s, falling back to %s"),
    ("helpers/update_coordinator.py", None, "Error fetching %s data: %s"),
    ("helpers/update_coordinator.py", None, "Error requesting %s data: %s"),
    ("helpers/update_coordinator.py", None, "Unexpected error fetching %s data"),
    ("runner.py", None, "Error doing job: %s (task: %s): %s"),
    ("runner.py", None, "Error doing job: %s (task: %s)"),
    ("helpers/script.py", None, "Error executing script. %s for %s at pos %s: %s"),
)


def _format_re(fmt: str) -> re.Pattern:
    parts = re.split(r"%[sdirf]", fmt)
    return re.compile("(?:.*?)".join(re.escape(p) for p in parts), re.DOTALL)


_KNOWN = tuple((suffix, logger, fmt, _format_re(fmt)) for suffix, logger, fmt in KNOWN_FORMATS)


# -- the pure parts ---------------------------------------------------------------------------------------------------
def source_file(path) -> str:
    """The file without its line. ``system_log`` gives a path relative to Home Assistant or the config folder, else the
    full path; a library path is cut after ``site-packages/`` (or the Python folder), so a new Python inside a Core
    update does not change it."""
    p = str(path or "").replace("\\", "/")
    m = re.search(r"/(?:site|dist)-packages/(.+)$", p) or re.search(r"/python\d+(?:\.\d+)?/(.+)$", p)
    return (m.group(1) if m else p).lstrip("/")


def exception_class(exception) -> str:
    """The exception's class name from its last line (``aiohttp.ClientError: x`` -> ``ClientError``), else ""."""
    lines = [ln.strip() for ln in str(exception or "").splitlines() if ln.strip()]
    m = RE_EXC_LINE.match(lines[-1]) if lines else None
    name = m.group(1).rsplit(".", 1)[-1] if m else ""
    return name[:60] if name[:1].isupper() else ""


def known_format(file: str, logger: str, message: str) -> str | None:
    for suffix, want, fmt, rx in _KNOWN:
        if file == suffix and (want is None or want == logger) and rx.fullmatch(message):
            return fmt
    return None


def template(message, exception="", file: str = "", logger: str = "") -> str:
    """The message with its changing parts masked, plus the exception's class name."""
    text = str(message or "")[:MESSAGE_CHARS]
    fmt = known_format(file, logger, text)
    if fmt is not None:
        out = "fmt:" + fmt
    else:
        out = text
        for rx, repl in _MASKS:
            out = rx.sub(repl, out)
        out = RE_SPACE.sub(" ", out).strip()
    exc = exception_class(exception)
    return f"{out}|exc={exc}" if exc else out


def template_id(message, exception="", file: str = "", logger: str = "") -> str:
    return hashlib.sha256(template(message, exception, file, logger).encode("utf-8")).hexdigest()[:TEMPLATE_ID_CHARS]


def _part(text: str, limit: int, tail: bool = False) -> str:
    clean = RE_PART_BAD.sub("_", str(text or "")) or "-"
    return clean[-limit:] if tail else clean[:limit]


def stable_key(logger: str, file: str, tid: str) -> str:
    """``log:<logger>:<file>:m<h>``; ``h`` covers the full logger and file, the visible parts are only cut."""
    h = hashlib.sha256(f"{logger}\x1f{file}\x1f{tid}".encode("utf-8")).hexdigest()[:HASH_CHARS]
    return f"{KEY_PREFIX}{_part(logger, LOGGER_CHARS)}:{_part(file, FILE_CHARS, tail=True)}:m{h}"


def flood_key(key: str) -> str:
    """The error-rate trend's problem key for a log error key."""
    return FLOOD_PREFIX + (key[len(KEY_PREFIX):] if key.startswith(KEY_PREFIX) else key)


def legacy_key(row: dict) -> str:
    """The 0.9.73 key, exactly as ``issues.from_log`` built it."""
    return f"{KEY_PREFIX}{row.get('name') or ''}:{row.get('source')}"


def legacy_flood_key(row: dict) -> str:
    """The 0.9.73 error-rate trend key, exactly as ``housekeeping.log_trend`` built it."""
    return FLOOD_PREFIX + f"{row.get('name')}:{row.get('source')}"[:200]


def row_parts(row: dict) -> tuple[str, str, list[str]]:
    """(logger, file, template ids of its messages) for one projected system-log row. ``ha.core_problems`` projects
    ``file`` and ``tids`` from the full row; an older or hand-made row (``source`` as ``file:line``, one ``message``)
    is templated from what it has."""
    logger = str(row.get("name") or "")
    if isinstance(row.get("file"), str):
        file = row["file"]
    else:
        src = row.get("source")
        raw = src[0] if isinstance(src, (list, tuple)) and src else (str(src).rsplit(":", 1)[0] if src else "")
        file = source_file(raw)
    tids = [t for t in (row.get("tids") or []) if isinstance(t, str) and RE_TID.fullmatch(t)][:MAX_MESSAGES]
    if not tids:
        msg = row.get("message")
        first = msg[0] if isinstance(msg, list) and msg else msg
        tids = [template_id(first, row.get("exception") or "", file, logger)]
    return logger, file, tids


def key_for_row(row: dict) -> str:
    """The stable key without any memory (a row's own key, or its first message's template)."""
    if isinstance(row.get("key"), str) and row["key"].startswith(KEY_PREFIX):
        return row["key"]
    logger, file, tids = row_parts(row)
    return stable_key(logger, file, tids[0])


# -- the memory -------------------------------------------------------------------------------------------------------
def load(raw) -> dict:
    """``{"rows": {old line key: {"m": {template id: stable key}, "c": Core version, "s": last seen, "lf": logger and
    file}}}``, invalid entries dropped. A line keeps a map, not one key: Home Assistant can keep two rows on one line
    (another exception root cause), and each keeps its own key."""
    doc = raw if isinstance(raw, dict) else {}
    rows = doc.get("rows") if isinstance(doc.get("rows"), dict) else {}
    out = {}
    for legacy, e in rows.items():
        if not (isinstance(legacy, str) and isinstance(e, dict) and isinstance(e.get("m"), dict)):
            continue
        m = {t: k for t, k in e["m"].items()
             if isinstance(t, str) and RE_TID.fullmatch(t) and isinstance(k, str) and RE_NEW_KEY.fullmatch(k)}
        if not m:
            continue
        out[legacy] = {"m": dict(list(m.items())[-MAX_TEMPLATES:]), "c": str(e.get("c") or "")[:40],
                       "s": float(e["s"]) if isinstance(e.get("s"), (int, float)) else 0.0,
                       "lf": str(e.get("lf") or "")[:400]}
    return {"rows": out}


class LogKeys:
    """One check's key table: ``resolve`` sets ``row["key"]`` on each system-log row and returns the old key -> new
    key aliases (log errors and their error-rate trend) for this check's migration."""

    def __init__(self, raw) -> None:
        self.doc = load(raw)
        self.changed = self.doc != (raw if isinstance(raw, dict) else {})
        self.new_legacy: list[str] = []          # old keys this memory had not seen before this check

    def _key(self, row: dict, legacy: str, shared: bool, version: str) -> tuple[str, str, list[str]]:
        logger, file, tids = row_parts(row)
        lf = f"{logger}\x1f{file}"
        memo = self.doc["rows"]
        e = memo.get(legacy)
        if e is not None:
            for t in tids:
                if t in e["m"]:
                    return e["m"][t], lf, tids       # a message this line showed before
            keys = set(e["m"].values())
            if version and e["c"] == version and not shared and len(keys) == 1:
                return keys.pop(), lf, tids          # the same line in the same Core: Home Assistant's own grouping
        best = None                              # a line that moved: the same logger and file, a known message
        for other in memo.values():
            if other["lf"] == lf and (best is None or other["s"] > best[0]):
                hit = next((other["m"][t] for t in tids if t in other["m"]), None)
                if hit is not None:
                    best = (other["s"], hit)
        return (best[1] if best is not None else stable_key(logger, file, tids[0])), lf, tids

    def resolve(self, rows: list, core_version: str | None, now: float) -> dict[str, str]:
        memo = self.doc["rows"]
        dicts = [r for r in rows if isinstance(r, dict)]
        legacy_of = [legacy_key(r) for r in dicts]
        per_legacy = Counter(legacy_of)
        version = str(core_version or "")[:40]
        known_before = set(memo)
        aliases: dict[str, str] = {}
        weight: dict[str, int] = {}
        for row, legacy in zip(dicts, legacy_of):
            key, lf, tids = self._key(row, legacy, per_legacy[legacy] > 1, version)
            e = memo.get(legacy)
            m = dict(e["m"]) if e is not None else {}
            for t in tids:
                m.pop(t, None)
                m[t] = key                       # newest last; the oldest drop out first
            fresh = {"m": dict(list(m.items())[-MAX_TEMPLATES:]),
                     "c": version or (e["c"] if e is not None else ""), "s": float(now), "lf": lf}
            if e is None or any(fresh[f] != e[f] for f in ("c", "lf")) or set(fresh["m"].items()) != set(e["m"].items()) \
                    or now - e["s"] >= SEEN_WRITE_SECONDS:
                memo[legacy] = fresh
                self.changed = True
            row["key"] = key
            # two rows on one old key (0.9.73 kept them as one problem): its stored state goes to the busier one
            count = row.get("count") if isinstance(row.get("count"), int) else 1
            if legacy not in aliases or count > weight[legacy]:
                aliases[legacy], weight[legacy] = key, count
                aliases[legacy_flood_key(row)] = flood_key(key)
        self.new_legacy = sorted({lg for lg in legacy_of if lg not in known_before})
        self._prune(now)
        return aliases

    def _prune(self, now: float) -> None:
        memo = self.doc["rows"]
        gone = [k for k, e in memo.items() if now - e["s"] > KEEP_DAYS * 86400]
        if len(memo) - len(gone) > MAX_ROWS:
            keep = sorted((k for k in memo if k not in gone), key=lambda k: memo[k]["s"])
            gone += keep[:len(keep) - MAX_ROWS]
        for k in gone:
            del memo[k]
        if gone:
            self.changed = True


# -- moving stored state to the new keys ------------------------------------------------------------------------------
def rekey(table, aliases: dict[str, str], merge=None) -> int:
    """Move ``old`` -> ``new`` in one table keyed by problem key; when both exist, ``merge(old, new)`` decides (the
    value already at ``new`` stays when there is no merge). Returns how many old keys were moved."""
    if not isinstance(table, dict):
        return 0
    n = 0
    for old, new in aliases.items():
        if old == new or old not in table:
            continue
        value = table.pop(old)
        table[new] = (merge(value, table[new]) if merge else table[new]) if new in table else value
        n += 1
    return n


def merge_open(a: dict, b: dict) -> dict:
    """Two open records of one problem: the earlier one is kept, alerted if either was, the higher poll count."""
    a, b = (a if isinstance(a, dict) else {}), (b if isinstance(b, dict) else {})
    def first(r):
        return float(r["first"]) if isinstance(r.get("first"), (int, float)) else float("inf")
    base, other = (a, b) if first(a) <= first(b) else (b, a)
    out = dict(base)
    out["alerted"] = bool(a.get("alerted") or b.get("alerted"))
    out["polls"] = max(int(a.get("polls") or 0), int(b.get("polls") or 0))
    if not out.get("after_update") and other.get("after_update"):
        out["after_update"] = other["after_update"]
    return out


def _latest(a, b):
    try:
        return max(float(a), float(b))
    except (TypeError, ValueError):
        return b


WATCH_SECTIONS = ("declined", "asked", "fps", "missed_rings", "cycle_hold", "details_posted")


def migrate_watch_state(st: dict, aliases: dict[str, str]) -> int:
    """The problem watch's own doc: open records (merged), "reported this week" (latest), the per-key marks, and the
    morning summary's waiting items. Returns how many open records moved."""
    moved = rekey(st.get("open"), aliases, merge_open)
    rekey(st.get("log_reported"), aliases, _latest)
    for section in WATCH_SECTIONS:
        rekey(st.get(section), aliases)
    for item in st.get("summary") or []:
        if isinstance(item, dict) and item.get("key") in aliases:
            item["key"] = aliases[item["key"]]
    return moved


def migrate_recur(doc: dict, aliases: dict[str, str], max_episodes: int = 20) -> int:
    """Recurrence episodes: both keys' start times, joined."""
    eps = doc.get("episodes") if isinstance(doc, dict) else None
    return rekey(eps, aliases, lambda a, b: sorted({float(t) for t in list(a or []) + list(b or [])
                                                    if isinstance(t, (int, float))})[-max_episodes:])


def _better_review(a: dict, b: dict) -> dict:
    """The cloud reviewer's or the owner's word beats a free-model or rule line; then the newest."""
    def rank(r):
        r = r if isinstance(r, dict) else {}
        return (0 if r.get("free") else 1, float(r.get("at") or 0))
    return a if rank(a) > rank(b) else b


def migrate_reviews(doc: dict, aliases: dict[str, str]) -> int:
    return rekey(doc.get("reviews") if isinstance(doc, dict) else None, aliases, _better_review)


def migrate_queue(doc: dict, aliases: dict[str, str]) -> int:
    """The review watch's "first listed in a queue post" times: the earlier one."""
    return rekey(doc.get("queued") if isinstance(doc, dict) else None, aliases,
                 lambda a, b: min(float(a or 0), float(b or 0)) if isinstance(a, (int, float)) and isinstance(b, (int, float)) else b)


FREE_SECTIONS = ("drafts", "skip", "posted_rules", "needs_you")


def migrate_free(doc: dict, aliases: dict[str, str]) -> int:
    return sum(rekey(doc.get(s), aliases) for s in FREE_SECTIONS) if isinstance(doc, dict) else 0


def migrate_messages(doc: dict, aliases: dict[str, str]) -> int:
    """Kept messages (their problem key) and "Known, leave it" marks (the later end)."""
    if not isinstance(doc, dict):
        return 0
    short = {old[:MAX_KEY]: new for old, new in aliases.items()}     # the Messages list keeps 120 characters
    n = 0
    for m in doc.get("items") or []:
        if isinstance(m, dict) and m.get("key") in short:
            m["key"] = short[m["key"]]
            n += 1
    return n + rekey(doc.get("known"), short, _latest)
