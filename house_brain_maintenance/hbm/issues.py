"""Problem detection: turn projected Home Assistant facts into findings with plain-English fixes.

Pure functions (no I/O, clock passed in). Owner decisions 2026-09-30 (Maintenance chat):
* watch Repairs + Supervisor health, crashed Apps + failing integrations, the error log, disk
  space + backups;
* serious problems notify at once, the rest in one morning summary; each problem once, plus a
  note when it clears;
* suggest fixes; a short list of safe fixes may run after the owner taps Approve (Face ID):
  restart/start one App, reload one integration, apply one of Supervisor's own safe suggestions;
* details go to the tracking issue with secrets, IP and e-mail addresses stripped.

0.5.0 (owner decision 2026-10-04, "all of the above"): a backup copy off the Pi, devices with low
batteries or offline for days, and the disk filling too fast (the usual cause is the history database,
whose size Home Assistant does not report).

A finding never changes anything by itself; ``Action`` only names the fix the owner may approve.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

import time

from . import devicekeys as DK, logkeys as LK, net, reauth as RA

CRITICAL = "critical"
WARNING = "warning"

REPAIRS_LINK = "https://my.home-assistant.io/redirect/repairs/"
APPS_LINK = "https://my.home-assistant.io/redirect/supervisor/"
INTEGRATIONS_LINK = "https://my.home-assistant.io/redirect/integrations/"
BACKUPS_LINK = "https://my.home-assistant.io/redirect/backup_list/"
LOGS_LINK = "https://my.home-assistant.io/redirect/logs/"
SYSTEM_LINK = "https://my.home-assistant.io/redirect/system_health/"

# Supervisor suggestions safe to apply after an owner tap. Never reboot, remove, wipe, clear
# backups, disk adoption/renaming, boot changes or updates (updates have their own job).
SAFE_SUGGESTIONS = frozenset({"execute_repair", "execute_reload", "execute_restart"})
SUGGESTION_LABELS = {
    "execute_repair": "let Home Assistant run its own repair",
    "execute_reload": "reload it",
    "execute_restart": "restart it",
}
ENTRY_PROBLEM_STATES = {"setup_error": CRITICAL, "migration_error": CRITICAL, "failed_unload": WARNING,
                        "setup_retry": WARNING}
RETRY_CRITICAL_SECONDS = 30 * 60

# House-specific known fixes (owner knowledge). Matched on integration domain + reason text.
# They replace the generic advice and the reload offer (a reload does not help these cases).
KNOWN_ENTRY_FIXES = {
    # Owner 2026-10-01: iAquaLink goes offline when the Wi-Fi extender by the pool equipment drops;
    # unplugging it for 10 seconds brings it back. A reload did not help (live NOT_FIXED 2026-09-30).
    ("iaqualink", "offline"): ("iAquaLink lost its connection",
                               ("Unplug the Wi-Fi extender by the pool equipment for 10 seconds, then plug it back in.",
                                "iAquaLink usually reconnects within a few minutes; Home Assistant retries by itself.")),
}
# Known fixes that may be offered as a one-tap power cycle of the configured switch (owner design
# approval 2026-10-02): only after the problem has lasted this long, only for these keys.
POWER_CYCLE_FIXES = {("iaqualink", "offline"): "power-cycle the pool Wi-Fi extender (IAquaLink WiFi plug)"}
POWER_CYCLE_AFTER_SECONDS = 10 * 60
# UPnP/IGD "Device not discovered" (live 2026-10-02, Orbi RBR840): Home Assistant waits for the
# router's network announcement (SSDP) and gives up after 10 s; a reload repeats the same wait, so it
# cannot help unless the router is heard again. What Home Assistant hears decides the real cause.
UPNP_NOT_DISCOVERED = "device not discovered:"
IGD_ST = "urn:schemas-upnp-org:device:InternetGatewayDevice:"
ROUTER_UPNP_STEPS = (
    "In Safari open orbilogin.com (router admin login) -> ADVANCED -> Advanced Setup -> UPnP: tick"
    " 'Turn UPnP On' and Apply.",
    "If it was already on: restart the Orbi router (internet off for about 3 minutes). Home Assistant"
    " reconnects by itself within 10 minutes; nothing to do in Home Assistant.",
    "Still not heard after that: the router's announcements are not reaching the Pi (for example through"
    " the Orbi satellite). Plug the Pi's switch into the Orbi router, or check Settings -> System -> Network"
    " uses the Pi's wired adapter.",
)
# Known for this house (live 2026-10-03..05, owner 2026-10-06): the dropouts recur and clear by themselves,
# so UPnP is on; the router's announcements are lost on the way to the Pi. The owner set the Orbi
# advertisement period to 2 minutes and declined any cabling change, so "turn UPnP on" is not advice here.
HOUSE_UPNP_DROPOUT_STEPS = (
    "Known for this house: UPnP is on in the Orbi, but its announcements sometimes don't reach the Pi;"
    " Home Assistant reconnects by itself (the router re-announces every 2 minutes since 2026-10-06).",
    "Only if it lasts more than 30 minutes: restart the Orbi router (orbilogin.com -> ADVANCED -> Reboot;"
    " internet off for about 3 minutes).",
)
UPNP_DIAGNOSES = {
    # code: (title, steps, keep the reload offer)
    "UPNP_HEARD_NOW": ("UPnP router is announcing again", (
        "Home Assistant hears the router again; its own retry reconnects it within minutes.",
        "Or tap Approve to reload the integration now."), True),
    "UPNP_ROUTER_NEW_IDENTITY": ("UPnP router came back with a new identity", (
        "Settings -> Devices & services: under 'Discovered', add the UPnP/IGD router (RBR840).",
        "Then open the old UPnP/IGD entry -> three dots -> Delete. Only the router's own traffic sensors"
        " change; nothing else in the house uses them.",
        "Usually after a router firmware update or factory reset."), False),
    "UPNP_ROUTER_SILENT": ("UPnP router dropped out (it comes back by itself)", HOUSE_UPNP_DROPOUT_STEPS, False),
    "UPNP_NOTHING_HEARD": ("Home Assistant hears no network announcements at all", (
        "This is on the Home Assistant side, not the router: Settings -> System -> Network -> Network adapter:"
        " turn on 'Auto configure' (or select the Pi's wired adapter) and Save.",
        "Then check the Pi's network cable and the switch it is plugged into."), False),
    "UPNP_UNCHECKED": ("UPnP router not heard on the network", ROUTER_UPNP_STEPS, False),
}
UNSURE_DIAGNOSES = frozenset({"UPNP_UNCHECKED"})
FULL_BACKUP_MAX_DAYS = 7
# 0.5.1 (owner decision 2026-10-05 "All of the above"): re-login needed, liveness ping failing,
# Apps stopped for a month, backup size jump.
REAUTH_STEPS = ("Settings -> Devices & services: open it and follow 'Reconfigure' / 'Re-authenticate' to log in"
                " again.",
                "Usually after a password change, an expired login or a new account security setting.")
LIVENESS_FAIL_SECONDS = 30 * 60
STOPPED_APP_DAYS = 30
BACKUP_SIZE_HISTORY = 5         # previous full backups compared against
BACKUP_SIZE_RECENT_DAYS = 8         # 0.5.3: an old anomaly of a kind no longer made is not repeated
DRIVE_APP_LOCATION = "Google Drive Backup App"
BACKUP_SMALLER = 0.5            # newest below half the usual size
BACKUP_BIGGER = 2.0             # ... or above double the usual size
BACKUP_BIGGER_MIN_GB = 1.0      # and at least this much bigger
OFFSITE_MAX_DAYS = 7
# Home Assistant backup agents that keep the copy on the Pi itself; every other agent (Home Assistant
# Cloud, Google Drive, OneDrive, a network share mounted as hassio.<name>, ...) stores it elsewhere.
LOCAL_AGENTS = frozenset({"hassio.local", "backup.local"})
AGENT_LABELS = {"cloud": "Home Assistant Cloud", "google_drive": "Google Drive", "onedrive": "OneDrive",
                "backblaze": "Backblaze", "synology_dsm": "Synology", "webdav": "WebDAV", "kitchen_sink": "test"}
DEVICES_LINK = "https://my.home-assistant.io/redirect/devices/"
BATTERY_LOW_PCT = 15            # reported at or below this ...
BATTERY_CLEAR_PCT = 25          # ... and cleared only above this (no flapping around one value)
OFFLINE_DAYS = 3
MAX_DEVICE_FINDINGS = 20        # per kind; the rest are counted
# 0.9.38 (owner pop-up 2026-10-31 "Quiet retired B-hyve noise"): a device offline this long is folded into one finding
# with a fixed title, so it is listed and reviewed once instead of again after every Home Assistant restart.
LONG_OFFLINE_DAYS = 14
LONG_OFFLINE_KEY = "offline:long"
MAX_LONG_OFFLINE_NAMES = 40
EXCLUDED_PLATFORMS = frozenset({"mobile_app"})   # phones and tablets charge and roam by design
OFFLINE_GROUP_MIN = 3           # 0.9.39: this many offline devices of one integration are one problem (its hub)
DISK_TREND_MIN_DAYS = 4         # samples must span this long before a forecast is made
DISK_TREND_WINDOW_DAYS = 14
DISK_TREND_WARN_DAYS = 30       # warn when the disk would be full within this many days
DISK_TREND_CRITICAL_DAYS = 7
DISK_TREND_MIN_RATE_GB = 0.05   # GB per day; slower drift is noise
DISK_CRITICAL_GB = 2.0          # below this Home Assistant can stop recording and updating
DISK_WARNING = (5.0, 0.10)      # GB free, fraction free

SUPERVISOR_ISSUES = {
    "free_space": ("Disk almost full", CRITICAL,
                   ["Delete old backups you no longer need.", "Remove Apps you don't use."], BACKUPS_LINK),
    "docker_ratelimit": ("Download limit reached (Docker Hub)", WARNING,
                         ["Nothing to do: updates work again in a few hours."], None),
    "corrupt_docker": ("App storage is damaged", CRITICAL, ["Home Assistant can repair this itself."], SYSTEM_LINK),
    "corrupt_repository": ("An App store is damaged", WARNING, ["Home Assistant can repair this itself."], APPS_LINK),
    "missing_image": ("An App's files are missing", CRITICAL, ["Home Assistant can repair this itself."], APPS_LINK),
    "dns_server_failed": ("Name lookup (DNS) is failing", CRITICAL,
                          ["Check that the router is up and the internet works.", "Restarting the router often fixes it."],
                          None),
    "dns_server_ipv6_error": ("Name lookup (DNS) over IPv6 is failing", WARNING,
                              ["Usually harmless; if it stays, turn IPv6 off in Settings -> System -> Network."], None),
    "ipv4_connection_problem": ("No internet connection", CRITICAL,
                                ["Check the router and the network cable."], None),
    "pwned": ("A password in your setup is known from a data breach", CRITICAL,
              ["Change that password where it is used and in secrets.yaml. It is never shown here."], REPAIRS_LINK),
    "reboot_required": ("The system needs a reboot", WARNING,
                        ["When convenient: Settings -> System -> power icon (top right) -> Reboot system."], None),
    "update_failed": ("An update failed", CRITICAL, ["Open Repairs for details."], REPAIRS_LINK),
    "update_rollback": ("An update was rolled back", WARNING, ["Open Repairs for details."], REPAIRS_LINK),
}


@dataclass(frozen=True)
class Action:
    kind: str       # restart_app | start_app | apply_suggestion | reload_entry
    ref: str
    label: str      # plain English, e.g. "restart Zigbee2MQTT"


@dataclass(frozen=True)
class Finding:
    key: str
    source: str     # supervisor | repairs | app | integration | log | disk | backup | offsite | devices
    severity: str
    title: str
    detail: tuple[str, ...] = ()
    steps: tuple[str, ...] = ()
    link: str | None = None
    action: Action | None = None
    announce_clear: bool = True
    facts: dict = field(default_factory=dict, compare=False, hash=False)
    # 0.9.18 (owner 2026-10-18: "with the solution that the AI took, or with the solution that I need to take"):
    # every message says what was already done, what the owner needs to do (or nothing) and what happens if not.
    done: str = ""                       # what this App (or the system) already did; "" = default_done()
    todo: tuple[str, ...] | None = None  # the owner's steps; None = ``steps``
    if_ignored: str = ""                 # the consequence of doing nothing ("" = not stated)
    info_only: bool = False              # nothing for the owner to do


NOTHING_DONE = "Nothing yet: I only noticed it."
NOTHING_TO_DO = "Nothing: this is for your information."


def done_text(f: Finding) -> str:
    """0.9.18: what was already done. Never claims an action that was not taken."""
    if f.done:
        return f.done
    if f.action is not None:
        return f"Nothing yet. I can {f.action.label} for you: I ask you first."
    return NOTHING_DONE


def owner_steps(f: Finding) -> tuple[str, ...]:
    """0.9.18: what the owner needs to do; () = nothing."""
    if f.info_only:
        return ()
    return tuple(f.todo if f.todo is not None else f.steps)


def push_text(f: Finding, limit: int = 300) -> str:
    """0.9.18: the phone text: what I did, what you do (first step), what happens if you do nothing."""
    steps = owner_steps(f)
    lines = [f"Done: {done_text(f)}", f"You: {steps[0] if steps else NOTHING_TO_DO}"]
    if f.if_ignored:
        lines.append(f"If you do nothing: {f.if_ignored}")
    return "\n".join(lines)[:limit]


# Log errors that only say "the internet/DNS was unreachable" (live summary 2026-10-02: Sense, NWS, ecobee and
# the relay all failed in the same blip). The summary merges them into one line (owner decision 2026-10-02).
NETWORK_ERROR_MARKERS = ("timeout while contacting dns", "cannot connect to host", "possible connectivity outage",
                         "temporary failure in name resolution", "name or service not known",
                         "network is unreachable", "max retries exceeded",
                         # 0.9.41 (spec R1 F3): the shapes aiohttp and the cloud coordinators log in a blip
                         "timeouterror", "timed out", "server disconnected", "clientconnectorerror")
RE_NET_STATUS = re.compile(r"\bstatus\b[^0-9]{0,12}\b50[234]\b|\b50[234]\b[^0-9]{0,3}(?:bad gateway|service unavailable|"
                           r"gateway time-?out)\b")
# 0.9.41: these alone say little ("Error fetching x data"); they count only when 2 or more integrations match within
# the blip window (then it was the internet, not the integration).
WEAK_NETWORK_MARKERS = ("error fetching", "error requesting")
BLIP_WINDOW_SECONDS = 30 * 60
BLIP_PREFIX = "net:blip:"


def network_marker(text: str, strict: bool = True) -> bool:
    """0.9.41: does this text say "the network failed"? ``strict`` ignores the weak markers."""
    low = str(text or "").lower()
    if any(m in low for m in NETWORK_ERROR_MARKERS) or RE_NET_STATUS.search(low):
        return True
    return not strict and any(m in low for m in WEAK_NETWORK_MARKERS)


def integration_of(logger: str) -> str:
    """0.9.41: the integration a logger name belongs to (``homeassistant.components.<x>`` / ``custom_components.<x>``)."""
    parts = str(logger or "").split(".")
    if len(parts) > 2 and parts[:2] == ["homeassistant", "components"]:
        return parts[2]
    if len(parts) > 1 and parts[0] == "custom_components":
        return parts[1]
    return str(logger or "")


def blip_groups(findings: list, first_seen: dict[str, float], now: float) -> dict[str, str]:
    """0.9.41 (spec R1 F3): log problems from different loggers that say "network" and were first seen within
    BLIP_WINDOW_SECONDS of each other are one internet blip. Returns child key -> parent key
    (``net:blip:<YYYY-MM-DDTHH>`` of the cluster's first error, UTC). A single integration (whatever its loggers) never makes a blip, and a
    weak marker ("error fetching") joins one only next to another integration's error."""
    rows = []
    for f in findings:
        if not f.key.startswith("log:"):
            continue
        text = " ".join([f.title, *[str(d) for d in f.detail or ()]])
        if network_marker(text, strict=False):
            rows.append((float(first_seen.get(f.key, now)), integration_of((f.facts or {}).get("logger") or f.key), f.key))
    rows.sort()
    out: dict[str, str] = {}
    cluster: list[tuple[float, str, str]] = []

    def close() -> None:
        if len({integration for _, integration, _ in cluster}) >= 2:       # two integrations, not two loggers
            parent = BLIP_PREFIX + time.strftime("%Y-%m-%dT%H", time.gmtime(cluster[0][0]))
            for _, _, key in cluster:
                out[key] = parent
    for row in rows:
        if cluster and row[0] - cluster[-1][0] > BLIP_WINDOW_SECONDS:
            close()
            cluster = []
        cluster.append(row)
    if cluster:
        close()
    return out


def blip_finding(parent: str, children: list, first_seen: dict[str, float], now: float):
    """The one problem that stands for a blip's children (which are never alerted, queued or counted themselves)."""
    names = unique([f.title[len("Error from "):].split(" (seen", 1)[0] if f.title.startswith("Error from ") else f.title
                    for f in children])
    at = min(float(first_seen.get(f.key, now)) for f in children) if children else now
    return Finding(parent, "log", WARNING,
                   f"Internet blip at {time.strftime('%H:%M', time.gmtime(at))}Z: {len(children)} integrations errored "
                   "together"[:160],
                   detail=("Affected: " + ", ".join(names)[:300],),
                   steps=("Nothing to do if it was short; these recover by themselves.",
                          "If it keeps happening, restart the router and check the internet connection."),
                   link=LOGS_LINK, announce_clear=False,
                   facts={"merged": len(children), "loggers": [str((f.facts or {}).get("logger") or "")[:60]
                                                               for f in children][:20]})


# 0.9.41 (spec R1 F7): a backup, App or Supervisor finding that only says "Supervisor was busy" is held for
# BUSY_HOLD_SECONDS and alerted only if it is still there after one re-read (live: a backup that failed because
# another job was running, gone ten minutes later).
BUSY_MARKERS = ("another job is running", "system is not running", "supervisorjoberror", "is busy")
BUSY_HOLD_SECONDS = 10 * 60
BUSY_KEY_PREFIXES = ("backup:", "app:", "sup:", "maint:step_failed:")   # the last: a poll step the Supervisor refused


def supervisor_busy(f) -> bool:
    if not f.key.startswith(BUSY_KEY_PREFIXES):
        return False
    text = " ".join([f.title, *[str(d) for d in f.detail or ()]]).lower()
    return any(m in text for m in BUSY_MARKERS)


def group_network(items: list[dict]) -> list[dict]:
    """Merge summary items whose details only show an internet/DNS failure into one item."""
    net_items, rest = [], []
    for it in items:
        text = " ".join(str(d) for d in it.get("detail") or ()).lower()
        is_log = str(it.get("key", "")).startswith("log:")
        (net_items if is_log and network_marker(text, strict=False) else rest).append(it)
    if len(net_items) < 2:
        return items
    names = []
    for it in net_items:
        title = str(it.get("title", ""))
        name = title[len("Error from "):].split(" (seen", 1)[0] if title.startswith("Error from ") else title
        if name not in names:
            names.append(name)
    merged = {"key": "net:blip", "title": f"Internet or DNS dropped briefly ({len(net_items)} errors)",
              "severity": WARNING, "detail": ["Affected: " + ", ".join(names)[:300]],
              "steps": ["Nothing to do if it was short; these recover by themselves.",
                        "If it keeps happening, restart the router and check the internet connection."],
              "link": None, "facts": {"merged": len(net_items)}, "fix": None}
    return [merged] + rest


def unique(values: list[str]) -> list[str]:
    out: list[str] = []
    for v in values:
        if v not in out:
            out.append(v)
    return out


def humanize(ident: str) -> str:
    text = re.sub(r"[_\-.]+", " ", ident or "").strip()
    return (text[:1].upper() + text[1:])[:80] if text else "Unknown"


_SCRUB = (
    (re.compile(r"(?i)\b(bearer|token|password|passwd|pwd|secret|api[_-]?key|access[_-]?key|auth)"
                r"(\s*[=:]\s*|\s+)[^\s,;'\"]+"), r"\1\2[redacted]"),
    (re.compile(r"(?i)\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b"), "[email]"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "[ip]"),
    (re.compile(r"(?i)\b(?:[0-9a-f]{1,4}:){3,7}[0-9a-f]{1,4}\b"), "[ip]"),
    (re.compile(r"(?i)\b(?:[0-9a-f]{2}[:-]){5}[0-9a-f]{2}\b"), "[mac]"),
    (re.compile(r"(https?://[^\s?#]+)\?[^\s]*"), r"\1?[query]"),
    (re.compile(r"\b(?=[A-Za-z_\-]*\d)[A-Za-z0-9_\-]{32,}\b"), lambda m: _long_id(m)),   # ids/keys contain digits
)
# 0.9.23 (live 2026-10-19: the large-database details showed "sensor.[long-id]" three times, so the reviewer could
# not name them): a Home Assistant entity id is a name, not a secret; its lower-case object id stays readable, with
# any run of 6 or more digits (a device serial number) shown as "[n]" (still usable in a recorder glob: "*").
RE_ENTITY_DOMAIN_END = re.compile(r"\b(?:sensor|binary_sensor|switch|light|script|automation|input_boolean|input_number"
                                  r"|input_select|input_text|input_datetime|number|select|button|climate|update"
                                  r"|device_tracker|person|cover|fan|lock|media_player|camera|weather|counter|timer"
                                  r"|event|text|valve|water_heater)\.$")


def _long_id(m: re.Match) -> str:
    if re.fullmatch(r"[a-z0-9_]+", m.group(0)) and RE_ENTITY_DOMAIN_END.search(m.string[max(0, m.start() - 20):m.start()]):
        return re.sub(r"\d{6,}", "[n]", m.group(0))
    return "[long-id]"


def scrub(text: str, limit: int = 600) -> str:
    """Remove secrets, addresses and long identifiers before text leaves Home Assistant."""
    out = net.redact(str(text))
    for pattern, repl in _SCRUB:
        out = pattern.sub(repl, out)
    return out[:limit]


def scrub_message(text: str, limit: int = 600) -> str:
    """0.9.18: the same scrub for a kept message, minus the keyword rule: this App's own words ("GitHub token expires
    in 29 days") stay readable. Secret shapes (``net.redact``), addresses and long identifiers are still removed."""
    out = RE_TOKEN_SHAPES.sub("[redacted]", net.redact(str(text)))
    for pattern, repl in _SCRUB[1:]:
        out = pattern.sub(repl, out)
    return out[:limit]


# 0.9.18: token shapes removed from a kept message whatever surrounds them (GitHub tokens, JWTs, bearer values).
RE_TOKEN_SHAPES = re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|"
                             r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,})")


# -- detectors --------------------------------------------------------------------------
def from_resolution(res: dict, app_names: dict[str, str]) -> list[Finding]:
    out: list[Finding] = []
    suggestions = list(res.get("suggestions") or [])
    used: set[str] = set()
    for reason in res.get("unhealthy") or []:
        out.append(Finding(f"sup:unhealthy:{reason}", "supervisor", CRITICAL,
                           f"Home Assistant reports it is unhealthy ({humanize(reason)})",
                           steps=("Read the explanation at the link; most causes need one setting changed.",),
                           link=f"https://www.home-assistant.io/more-info/unhealthy/{reason}"))
    for reason in res.get("unsupported") or []:
        out.append(Finding(f"sup:unsupported:{reason}", "supervisor", WARNING,
                           f"Home Assistant marks this setup as unsupported ({humanize(reason)})",
                           steps=("Nothing is broken; read the link to see what it means and whether to change it.",),
                           link=f"https://www.home-assistant.io/more-info/unsupported/{reason}"))
    for issue in res.get("issues") or []:
        kind, ctx, ref = issue["type"], issue["context"], issue["reference"]
        title, severity, steps, link = SUPERVISOR_ISSUES.get(
            kind, (humanize(kind), WARNING, ["Open Repairs for details."], REPAIRS_LINK))
        where = app_names.get(ref, ref) if ctx == "addon" else ctx
        if where and where not in ("system", "core"):
            title = f"{title}: {where}"
        action = None
        for sug in suggestions:
            if sug["uuid"] in used or sug["context"] != ctx or sug["reference"] != ref:
                continue
            if sug["type"] in SAFE_SUGGESTIONS and not (sug["type"] == "execute_restart" and ctx != "addon"):
                action = Action("apply_suggestion", sug["uuid"], SUGGESTION_LABELS[sug["type"]])
                used.add(sug["uuid"])
                break
        out.append(Finding(f"sup:issue:{kind}:{ctx}:{ref}", "supervisor", severity, title,
                           steps=tuple(steps), link=link, action=action,
                           facts={"type": kind, "context": ctx, "reference": ref}))
    for sug in suggestions:
        if sug["uuid"] in used or sug["type"] not in SAFE_SUGGESTIONS:
            continue
        if sug["type"] == "execute_restart" and sug["context"] != "addon":
            continue
        where = app_names.get(sug["reference"], sug["reference"]) or sug["context"]
        out.append(Finding(f"sup:suggestion:{sug['type']}:{sug['context']}:{sug['reference']}", "supervisor",
                           WARNING, f"Home Assistant suggests a fix for {where}",
                           action=Action("apply_suggestion", sug["uuid"], SUGGESTION_LABELS[sug["type"]]),
                           facts={"type": sug["type"], "context": sug["context"]}))
    return out


def relabel_items(issues: list[dict]) -> list[dict]:
    """0.9.6: ``units_changed`` sensor issues that a label-only fix can safely clear: the sensor reports a unit of
    a known unit class now, and the stored history carries a different, unconvertible label (Home Assistant only
    raises this issue when it cannot convert). Each: statistic_id, from (old label), to (current unit), unit_class."""
    out = []
    for row in issues:
        st = row.get("stats") or {}
        if (row.get("domain") == "sensor" and row.get("translation_key") == "units_changed"
                and not row.get("ignored") and st.get("statistic_id", "").startswith("sensor.")
                and st.get("state_unit") and st.get("state_unit_class")
                and st.get("metadata_unit") != st.get("state_unit")):
            out.append({"statistic_id": st["statistic_id"], "from": st.get("metadata_unit"),
                        "to": st["state_unit"], "unit_class": st["state_unit_class"]})
    return sorted(out, key=lambda i: i["statistic_id"])[:50]


def _label(unit) -> str:
    return f"'{unit}'" if unit else "no unit"


def from_repairs(issues: list[dict], key_of=None) -> list[Finding]:
    """``key_of(kind, ident, domain)`` (0.9.47, ``devicekeys.Keys.key_of``): a Repairs issue id the scrub would hide
    is keyed ``repair:<domain>:<h>`` instead of by the id itself; without it, or for a short id, as before."""
    out = []
    relabel = relabel_items(issues)
    if relabel:                                     # 0.9.6: one problem, one Approve, for all of them
        froms = sorted({_label(i["from"]) for i in relabel})
        tos = sorted({_label(i["to"]) for i in relabel})
        names = ", ".join(i["statistic_id"][7:] for i in relabel[:6]) + (" and more" if len(relabel) > 6 else "")
        out.append(Finding(
            "repair:sensor:units_changed", "repairs", WARNING,
            f"{len(relabel)} sensor{'s' if len(relabel) > 1 else ''}: the history's unit label is wrong ({names})",
            detail=tuple(f"{i['statistic_id']}: stored as {_label(i['from'])}, reads {_label(i['to'])}"
                         for i in relabel[:10]),
            steps=(f"Fix: relabel their stored history from {' / '.join(froms)} to {' / '.join(tos)}, without "
                   "changing any number (Home Assistant's own 'Update the unit … without converting').",
                   "Never 'Delete all old statistic data': that would erase the history."),
            link="https://my.home-assistant.io/redirect/developer_statistics",
            action=Action("relabel_stats", "units_changed",
                          f"relabel the history of {len(relabel)} sensor{'s' if len(relabel) > 1 else ''} to "
                          f"{' / '.join(tos)} (numbers unchanged)"),
            facts={"items": relabel}))
    done = {f"units_changed_{i['statistic_id']}" for i in relabel}
    for row in issues:
        if row.get("ignored") or row.get("dismissed_version"):
            continue
        if row.get("domain") == "sensor" and row.get("issue_id") in done:
            continue
        severity = CRITICAL if row.get("severity") in ("critical", "error") else WARNING
        domain = humanize(row.get("domain", ""))
        title = f"{domain}: {humanize(row.get('translation_key') or row.get('issue_id', ''))}"
        steps = ["Open Settings -> Repairs and tap this item."]
        if row.get("is_fixable"):
            steps.append("It has a built-in fix: follow the steps Home Assistant shows.")
        if row.get("breaks_in_ha_version"):
            steps.append(f"Fix it before updating Home Assistant to {row['breaks_in_ha_version']}.")
        key = f"repair:{row.get('domain')}:{row.get('issue_id')}"
        if key_of is not None and DK.mangled(str(row.get("issue_id") or "")):
            key = key_of("repair", str(row.get("issue_id")), str(row.get("domain") or "")[:64])
        facts = {"domain": row.get("domain"), "issue": row.get("issue_id"), "severity": row.get("severity")}
        if row.get("translation_key") == RA.REAUTH_TRANSLATION_KEY:          # 0.9.49: Home Assistant's own re-login card
            facts |= {"reauth_repair": True, "entry_id": RA.entry_id_in(str(row.get("issue_id") or ""))}
        out.append(Finding(key, "repairs", severity, title,
                           steps=tuple(steps), link=row.get("learn_more_url") or REPAIRS_LINK, facts=facts))
    return out


def from_apps(rows: list[tuple[str, str, str, str]], key_of=None) -> list[Finding]:
    """rows: (slug, name, state, boot) for Apps worth checking. ``key_of`` (0.9.47): a store slug the scrub would
    hide is keyed ``app:<h>``; the slug itself stays in ``facts`` and in the fix action."""
    out = []
    for slug, name, state, boot in rows:
        key = key_of("app", slug, "") if key_of is not None and DK.mangled(slug) else f"app:{slug}"
        if state == "error" and boot != "auto":
            out.append(Finding(key, "app", WARNING, f"App stopped with an error: {name}",
                               steps=("It is set to start only by hand, so I never restart it.",
                                      "If you expected it to be running, open its Log tab first."),
                               link=APPS_LINK, facts={"slug": slug, "state": state, "boot": boot}))
        elif state == "error":
            out.append(Finding(key, "app", CRITICAL, f"App crashed: {name}",
                               steps=("Open the App's Log tab to see why.", "A restart often fixes it."),
                               link=APPS_LINK, action=Action("restart_app", slug, f"restart {name}"),
                               facts={"slug": slug, "state": state}))
        elif state == "stopped" and boot == "auto":
            out.append(Finding(key, "app", CRITICAL, f"App stopped but should be running: {name}",
                               steps=("If you stopped it on purpose, tap Reject; it won't ask again until it"
                                      " runs and stops again.",),
                               link=APPS_LINK, action=Action("start_app", slug, f"start {name}"),
                               facts={"slug": slug, "state": state}))
    return out


def held_app(f: Finding, name: str, reason: str) -> Finding:
    """0.9.47 (live 2026-11-01 22:39Z: the Deployer 0.3.43 refused to start by its own startup check and the
    self-healing restart could not help): an App whose own status entity reports a deliberate hold is a problem for
    the owner at once, with the hold's reason; it carries no fix, so nothing restarts it, by itself or by a tap."""
    import dataclasses
    reason = re.sub(r"[^A-Za-z0-9_:.-]", "", str(reason))[:80] or "HELD"      # 0.9.48: a code chain, case kept
    return dataclasses.replace(
        f, severity=CRITICAL, title=f"App refuses to run on purpose: {name} ({reason})", action=None,
        steps=("Its own startup check refused to run, so a restart cannot help; this App never restarts it.",
               "Open the App's Log tab for the reason; fix its configuration or roll back to the previous version."),
        facts={**(f.facts or {}), "hold": reason})


def from_skipped_apps(skipped: dict) -> list[Finding]:
    """0.9.15: installed Apps this App could not read (a slug it does not accept): they are not watched or updated."""
    n = sum(v for v in (skipped or {}).values() if isinstance(v, int) and v > 0)
    if not n:
        return []
    return [Finding("apps:unreadable", "app", WARNING,
                    f"{n} installed App(s) could not be read, so they are not watched or updated",
                    done="Every other App is still checked and updated as usual.",
                    if_ignored="That App is not watched or updated by Maintenance.",
                    steps=("Nothing is broken by this; every other App is checked as usual.",
                           "An assistant can see the reason in the status sensor (apps_skipped) and fix the check."),
                    link=APPS_LINK, facts={"skipped": {k: v for k, v in sorted(skipped.items())
                                                       if k in ("row", "slug") and isinstance(v, int)}})]


def needs_network_check(entries: list[dict]) -> bool:
    """True when an integration waits for a network announcement (worth one read of what HA hears)."""
    return any(_upnp_not_discovered(e) and not e.get("disabled") for e in entries)


def _upnp_not_discovered(e: dict) -> bool:
    return e.get("domain") == "upnp" and e.get("state") == "setup_retry" and \
        UPNP_NOT_DISCOVERED in (e.get("reason") or "").lower()


def diagnose_upnp(reason: str, heard: list[dict] | None) -> str:
    """Why Home Assistant can't find the UPnP router, from what it hears on the network right now.

    ``heard`` is ``None`` when it could not be read. Home Assistant itself re-matches a router whose
    identity changed (same MAC or address, same IGD version) and updates the entry, so an IGD heard
    under another identity or IGD version is one it could not match: it waits under "Discovered".
    """
    if heard is None:
        return "UPNP_UNCHECKED"
    usn = reason.split(":", 1)[1].strip() if ":" in reason else ""
    udn, _, st = usn.partition("::")
    igd = [r for r in heard if (r.get("st") or "").startswith(IGD_ST)]
    if any(r.get("udn") == udn and r.get("st") == st for r in igd):
        return "UPNP_HEARD_NOW"
    if igd:
        return "UPNP_ROUTER_NEW_IDENTITY"
    if any(r.get("udn") or r.get("st") for r in heard):
        return "UPNP_ROUTER_SILENT"
    return "UPNP_NOTHING_HEARD"


def network_summary(heard: list[dict] | None) -> dict:
    """Counts only (no names, no identities) for the tracking-issue report."""
    if heard is None:
        return {"network_check": "unreadable"}
    igd = [r for r in heard if (r.get("st") or "").startswith(IGD_ST)]
    return {"devices_heard": len({r.get("udn") for r in heard if r.get("udn")}),
            "igd_heard": len({r.get("udn") for r in igd if r.get("udn")}),
            "igd_versions": sorted({r["st"].rsplit(":", 1)[-1] for r in igd})}


def from_entries(entries: list[dict], first_seen: dict[str, float], now: float,
                 power_cycle_entity: str = "", heard: list[dict] | None = None,
                 reauth: frozenset[str] = frozenset()) -> list[Finding]:
    """``reauth``: entry ids with a pending "log in again" flow (0.5.1); a reload cannot fix those."""
    out = []
    seen_reauth = set()
    for e in entries:
        state = e.get("state")
        if e.get("disabled") or state not in ENTRY_PROBLEM_STATES:
            continue
        key = f"entry:{e['entry_id']}"
        severity = ENTRY_PROBLEM_STATES[state]
        if state == "setup_retry" and now - first_seen.get(key, now) >= RETRY_CRITICAL_SECONDS:
            severity = CRITICAL
        name = f"{humanize(e.get('domain', ''))} ({e.get('title') or 'no name'})"
        what = {"setup_error": "failed to start", "migration_error": "failed to upgrade its settings",
                "failed_unload": "failed to stop cleanly", "setup_retry": "can't connect and keeps retrying"}[state]
        steps = ["Check the device or service is on and reachable."]
        action = None
        if state in ("setup_error", "setup_retry"):
            action = Action("reload_entry", e["entry_id"], f"reload {name}")
        if state == "migration_error":
            steps = ["This usually needs the integration removed and added again; I'll look at the details."]
        detail = (f"Reason: {e['reason']}",) if e.get("reason") else ()
        title = f"Integration {what}: {name}"
        for (domain, needle), (known_title, known_steps) in KNOWN_ENTRY_FIXES.items():
            if e.get("domain") == domain and needle in (e.get("reason") or "").lower():
                title, steps, action = f"{known_title} ({name})", list(known_steps), None
                label = POWER_CYCLE_FIXES.get((domain, needle))
                if label and power_cycle_entity and \
                        now - first_seen.get(key, now) >= POWER_CYCLE_AFTER_SECONDS:
                    action = Action("power_cycle", power_cycle_entity, label)
        facts = {"domain": e.get("domain"), "state": state}
        if _upnp_not_discovered(e):
            diagnosis = diagnose_upnp(e.get("reason") or "", heard)
            known_title, known_steps, keep_reload = UPNP_DIAGNOSES[diagnosis]
            title, steps = f"{known_title} ({name})", list(known_steps)
            action = action if keep_reload else None
            facts |= {"diagnosis": diagnosis} | network_summary(heard)
        if e["entry_id"] in reauth or (state in ("setup_error", "setup_retry") and RA.is_auth_text(e.get("reason") or "")):
            # 0.9.49: a pending re-authentication flow, or a setup error that says the login failed (no flow yet):
            # the owner's to do; a reload cannot fix a login, so no fix is offered and the self-healing stays out
            seen_reauth.add(e["entry_id"])
            title, steps, action = f"Needs you to log in again: {name}", list(RA.steps_for(e.get("domain") or "")), None
            facts |= {"reauth": True}
            severity = CRITICAL if reauth_critical(e.get("domain") or "") else WARNING
        out.append(Finding(key, "integration", severity, title, detail=detail,
                           steps=tuple(steps), link=INTEGRATIONS_LINK, action=action, facts=facts))
    by_id = {e["entry_id"]: e for e in entries}
    for entry_id in sorted(reauth - seen_reauth):
        e = by_id.get(entry_id)
        if e is None or e.get("disabled"):
            continue
        name = f"{humanize(e.get('domain', ''))} ({e.get('title') or 'no name'})"
        out.append(Finding(f"reauth:{entry_id}", "integration",
                           CRITICAL if reauth_critical(e.get("domain") or "") else WARNING,
                           f"Needs you to log in again: {name}",
                           steps=RA.steps_for(e.get("domain") or ""), link=INTEGRATIONS_LINK,      # 0.9.49: per integration
                           facts={"domain": e.get("domain"), "reauth": True}))
    return out


def reauth_critical(domain: str) -> bool:
    """0.9.49: a re-login for an integration that controls equipment is pushed even in quiet hours (CRITICAL);
    any other waits for the morning like every warning."""
    from . import autofix as AF
    return AF.physical("", {"domain": domain})


def from_log(rows: list[dict]) -> list[Finding]:
    """One problem per log error. 0.9.74 (MB-FABRIC-28): keyed by logger, file and message template
    (``hbm/logkeys.py``), not by line; rows that share a key (the same error logged from two lines) are one problem
    whose count is their sum and whose facts name every source line."""
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if isinstance(row, dict):
            groups.setdefault(LK.key_for_row(row), []).append(row)
    out = []
    for key, same in groups.items():
        row = same[0]
        name = row.get("name") or ""
        parts = name.split(".")
        who = parts[2] if len(parts) > 2 and parts[:2] == ["homeassistant", "components"] else \
            (parts[1] if len(parts) > 1 and parts[0] == "custom_components" else name)
        detail = [row.get("message", "")]
        if row.get("exception"):
            detail.append(row["exception"])
        counts = [r.get("count") if isinstance(r.get("count"), int) and not isinstance(r.get("count"), bool) else 1
                  for r in same]
        count = sum(counts)
        sources = [str(r.get("source")) for r in same]
        facts = {"logger": name, "source": row.get("source"), "count": count}
        if len(same) > 1:
            facts["sources"] = sources[:10]
        if RA.is_auth_text(" ".join(str(d) for d in detail)):
            facts["auth"] = True                                                  # 0.9.49: joins its entry's re-login
        out.append(Finding(key, "log", WARNING,
                           f"Error from {humanize(who)} (seen {count}x)",
                           detail=tuple(detail),
                           steps=("If it keeps happening, I'll review the details and suggest a fix.",),
                           link=LOGS_LINK, announce_clear=False, facts=facts))
    return out


def from_disk(disk: tuple[float, float] | None) -> list[Finding]:
    if not disk:
        return []
    total, free = disk
    frac = free / total
    for severity, low in ((CRITICAL, free < DISK_CRITICAL_GB),
                          (WARNING, free < DISK_WARNING[0] or frac < DISK_WARNING[1])):
        if low:
            return [Finding(f"disk:{severity}", "disk", severity,
                            f"Low disk space: {free:.1f} GB free of {total:.0f} GB",
                            steps=("Delete old backups you no longer need (Settings -> System -> Backups).",
                                   "Remove Apps you don't use.",
                                   "Keep less history: lower the recorder's purge_keep_days."),
                            link=BACKUPS_LINK, facts={"free_gb": round(free, 1), "total_gb": round(total)})]
    return []


def _parse(date: str) -> datetime | None:
    try:
        dt = datetime.fromisoformat(date.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def from_backups(backups: list[tuple], now: float) -> list[Finding]:
    full = [row[1] for row in backups if row[0] == "full"]
    dates = [dt for dt in (_parse(d) for d in full) if dt]
    newest = max(dates).timestamp() if dates else None
    if newest is not None and now - newest < FULL_BACKUP_MAX_DAYS * 86400:
        return []
    age = f"{int((now - newest) // 86400)} days ago" if newest else "never"
    return [Finding("backup:full", "backup", WARNING, f"No recent full backup (last one: {age})",
                    steps=("Settings -> System -> Backups -> Backup now (full backup).",
                           "Better: turn on automatic backups there, ideally with a copy off the Pi."),
                    link=BACKUPS_LINK, facts={"last_full": age})]


# -- 0.6.6 (Credential Autopilot R2): backups must be password-protected ---------------------------
DRIVE_BACKUP_SETTINGS = ("Settings -> Apps -> Home Assistant Google Drive Backup -> Open web UI -> Settings (gear): "
                         "turn on the backup password (keep it in your password manager), then Save.",
                         "Home Assistant's own automatic backups are always encrypted; this is about the copies the "
                         "Google Drive Backup App makes.")


def from_backup_protection(rows: list[tuple]) -> list[Finding]:
    """``rows``: (date, protected or None, full, made by this App) from ``HomeAssistant.backup_list``.

    The newest full backup not made by this App's own pre-update step decides: unprotected = a warning, because
    the GitHub App keys (and every other App's data) inside it are readable by anyone who gets the file.
    """
    candidates = [(dt, r[1]) for r in rows if len(r) >= 4 and r[2] and not r[3]
                  for dt in [_parse(str(r[0]))] if dt is not None]
    if not candidates:
        return []
    _, protected = max(candidates, key=lambda c: c[0])
    if protected is not False:
        return []
    return [Finding("backup:unprotected", "backup", WARNING, "Backups are not password-protected",
                    steps=("Anyone who gets a backup file can read what is inside, including the GitHub App keys.",
                           *DRIVE_BACKUP_SETTINGS),
                    link=APPS_LINK)]


# -- 0.5.0: backup copy off the Pi --------------------------------------------------------------
def agent_label(agent_id: str) -> str:
    domain, _, rest = agent_id.partition(".")
    if domain == "hassio":
        return f"network share {rest}"[:60]
    return AGENT_LABELS.get(domain, domain.replace("_", " "))[:60]


def from_offsite(backups: list[dict], now: float, drive: dict | None = None) -> list[Finding]:
    """``backups``: projected rows ``{"date", "agents": [agent ids], "ha": bool}`` from Home Assistant.
    ``drive`` (0.5.3): the Google Drive Backup App's ``{"state", "last_uploaded", "in_drive"}``, or None
    when it is not installed. Its copies in Google Drive count as off the Pi.

    Silent when there is no backup at all (the full-backup finding already says so).
    """
    newest = None
    seen: set[str] = set()
    for row in backups:
        remote = [a for a in row.get("agents") or () if a not in LOCAL_AGENTS]
        seen.update(remote)
        dt = _parse(str(row.get("date") or ""))
        if remote and row.get("ha", True) and dt and (newest is None or dt.timestamp() > newest):
            newest = dt.timestamp()
    drive_newest = None
    if drive is not None:
        seen.add(DRIVE_APP_LOCATION)
        dt = _parse(str(drive.get("last_uploaded") or ""))
        if dt and (drive.get("in_drive") or 0) > 0:
            drive_newest = dt.timestamp()
            if newest is None or drive_newest > newest:
                newest = drive_newest
    if not backups and drive_newest is None:
        return []
    age = f"{int((now - newest) // 86400)} days ago" if newest else "never"
    locations = sorted(DRIVE_APP_LOCATION if a == DRIVE_APP_LOCATION else agent_label(a) for a in seen)[:5]
    if drive is not None and drive.get("state") == "error":
        return [Finding("backup:offsite", "offsite", WARNING, "The Google Drive Backup App reports a problem",
                        steps=("Settings -> Apps -> Home Assistant Google Drive Backup -> Open web UI: read"
                               " its message there.",
                               "Most often Google needs you to sign in again: follow the link on that page.",
                               "Until it is fixed, new backups stay only on the Pi."),
                        link=BACKUPS_LINK, facts={"last_offsite": age, "app_state": "error",
                                                  "locations": locations})]
    if newest is not None and now - newest < OFFSITE_MAX_DAYS * 86400:
        return []
    title = (f"Backups are only on the Pi (last copy elsewhere: {age})" if newest
             else "Backups are only stored on the Pi")
    steps = (("The Google Drive Backup App has not put a new backup in Google Drive lately: Settings -> Apps"
              " -> Home Assistant Google Drive Backup -> Open web UI and check its status.",)
             if drive is not None else ()) + (
             "Settings -> System -> Backups -> Backup locations (or Settings): add Home Assistant"
             " Cloud, Google Drive, OneDrive or a network share (NAS).",
             "Then under Automatic backups -> Locations, tick that location too.",
             "A copy off the Pi survives a dead SD card or SSD; one on the Pi does not.")
    return [Finding("backup:offsite", "offsite", WARNING, title, steps=steps, link=BACKUPS_LINK,
                    facts={"last_offsite": age, "locations": locations})]


# -- 0.5.0: low batteries and devices offline for days --------------------------------------------
def device_findings(snapshot: dict, now: float, open_keys: frozenset[str] = frozenset(),
                    key_of=None,
                    memory: dict | None = None) -> list[Finding]:
    """``snapshot`` from ``HomeAssistant.device_health()``: projected states, entity and device registry.

    A device is offline when every one of its enabled entities has been ``unavailable`` for
    ``OFFLINE_DAYS``. Phones/tablets (mobile_app), disabled devices and entities without a device are
    skipped. ``open_keys`` keeps an already-reported low battery open until it is above BATTERY_CLEAR_PCT.

    0.9.38: ``memory`` (``{device_id: offline since}``, kept by the caller across checks and App restarts) is updated in
    place. A Home Assistant restart resets every entity's ``last_changed``, which made a retired device clear and come
    back as new three days after each restart; the earliest offline time seen is kept instead. A device that reports
    anything but ``unavailable`` leaves the memory. Devices offline LONG_OFFLINE_DAYS or more are folded into one
    LONG_OFFLINE_KEY finding with a fixed title.

    0.9.41: ``key_of(kind, device_id, domain)`` names each device problem (``devicekeys.Keys.key_of`` in the App:
    ``offline:<domain>:<h>``); without it the raw device id is used as before.
    """
    if key_of is None:
        def key_of(kind: str, dev: str, domain: str) -> str:     # noqa: E306 - the pre-0.9.41 shape
            return f"{kind}:{dev}"
    registry = snapshot.get("registry") or {}
    devices = snapshot.get("devices") or {}
    lowest: dict[str, float | None] = {}
    per_device: dict[str, list[tuple[str, float | None]]] = {}
    platform_of: dict[str, str] = {}
    for row in snapshot.get("states") or []:
        reg = registry.get(row.get("entity_id"))
        if not reg or reg.get("disabled") or reg.get("platform") in EXCLUDED_PLATFORMS:
            continue
        dev = reg.get("device_id")
        if not dev or dev not in devices or devices[dev].get("disabled"):
            continue
        platform_of.setdefault(dev, str(reg.get("platform") or ""))
        state = row.get("state")
        changed = _parse(str(row.get("last_changed") or ""))
        per_device.setdefault(dev, []).append((state, changed.timestamp() if changed else None))
        if row.get("device_class") != "battery":
            continue
        eid = str(row.get("entity_id"))
        key = key_of("battery", dev, DK.domain_of(devices.get(dev), platform_of.get(dev)))
        limit = BATTERY_CLEAR_PCT if key in open_keys else BATTERY_LOW_PCT
        if eid.startswith("sensor.") and row.get("unit") == "%":
            try:
                pct = float(state)
            except (TypeError, ValueError):
                continue
            if 0 <= pct <= limit and (dev not in lowest or lowest[dev] is None or pct < lowest[dev]):
                lowest[dev] = pct
        elif eid.startswith("binary_sensor.") and state == "on" and dev not in lowest:
            lowest[dev] = None
    out: list[Finding] = []
    for dev, pct in sorted(lowest.items(), key=lambda kv: (kv[1] if kv[1] is not None else -1, kv[0])):
        name = devices[dev].get("name") or "a device"
        out.append(Finding(key_of("battery", dev, DK.domain_of(devices.get(dev), platform_of.get(dev))), "devices", WARNING,
                           f"Low battery: {name}" + (f" ({pct:.0f}%)" if pct is not None else ""),
                           steps=("Replace or recharge its battery.",
                                  "If it is no longer used: Settings -> Devices -> the device -> Delete."),
                           link=DEVICES_LINK, facts={"battery_pct": pct}))
    offline, long_offline = [], []
    remembered = memory if memory is not None else {}
    for dev in [d for d in remembered if d not in per_device]:     # deleted, disabled or no longer read
        del remembered[dev]
    for dev, rows in per_device.items():
        if not (rows and all(state == "unavailable" for state, _ in rows)):
            remembered.pop(dev, None)                              # back online: forget it
            continue
        times = [t for _, t in rows if t is not None]
        seen = max(times) if times else None
        kept = remembered.get(dev)
        since = min(float(kept), seen) if isinstance(kept, (int, float)) and seen is not None else seen
        if since is None and isinstance(kept, (int, float)):
            since = float(kept)
        if since is None:
            continue
        remembered[dev] = since
        if now - since >= LONG_OFFLINE_DAYS * 86400:
            long_offline.append((since, dev))
        elif now - since >= OFFLINE_DAYS * 86400:
            offline.append((since, dev))
    # 0.9.39: several devices of one integration offline together point at their hub, bridge or cloud link, not at
    # each device (live 2026-10-29: 20 irrigation timers listed one by one). One problem names the integration.
    by_platform: dict[str, list[tuple[float, str]]] = {}
    for since, dev in sorted(offline):
        by_platform.setdefault(platform_of.get(dev, ""), []).append((since, dev))
    grouped: set[str] = set()
    for platform, rows in sorted(by_platform.items()):
        if not platform or len(rows) < OFFLINE_GROUP_MIN:
            continue
        names = [str(devices[d].get("name") or "a device")[:40] for _, d in rows]
        days = int((now - max(s for s, _ in rows)) // 86400)
        shown = ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")
        out.append(Finding(f"offline:group:{platform}", "devices", WARNING,
                           f"{len(rows)} {platform} devices offline for {days}+ days: {shown}"[:160],
                           steps=("Several devices of one integration went quiet together: check their hub, bridge "
                                  "or cloud account first (power, Wi-Fi, login).",
                                  f"Settings -> Devices & services -> {platform}: Reload it, or restart the hub.",
                                  "Removed for good? Settings -> Devices -> each device -> Delete."),
                           link=DEVICES_LINK, facts={"platform": platform, "count": len(rows),
                                                     "devices": names[:20], "offline_days": days}))
        grouped.update(d for _, d in rows)
    for since, dev in sorted(offline):
        if dev in grouped:
            continue
        name = devices[dev].get("name") or "a device"
        days = int((now - since) // 86400)
        out.append(Finding(key_of("offline", dev, DK.domain_of(devices.get(dev), platform_of.get(dev))), "devices",
                           WARNING, f"Offline for {days} days: {name}",
                           steps=("Check it has power (battery or plug) and is within range of its hub or Wi-Fi.",
                                  "Restart it, or re-pair it from its integration.",
                                  "Removed for good? Settings -> Devices -> the device -> Delete."),
                           link=DEVICES_LINK, facts={"offline_days": days}))
    batteries = [f for f in out if f.key.startswith("battery:")][:MAX_DEVICE_FINDINGS]
    offlines = [f for f in out if f.key.startswith("offline:")][:MAX_DEVICE_FINDINGS]
    if long_offline:
        names = sorted(str(devices[dev].get("name") or "a device") for _, dev in long_offline)
        offlines.append(Finding(LONG_OFFLINE_KEY, "devices", WARNING, "Devices offline for 2+ weeks",
                                steps=("If they are retired on purpose, nothing to do: they are listed here once.",
                                       "To silence them for good: Settings -> Devices -> the device -> Disable.",
                                       "If one should be working, check its power or batteries and its hub."),
                                link=DEVICES_LINK,
                                facts={"devices": len(names), "names": names[:MAX_LONG_OFFLINE_NAMES],
                                       "longest_days": int((now - min(t for t, _ in long_offline)) // 86400)}))
    return batteries + offlines


# -- 0.5.0: disk filling too fast -----------------------------------------------------------------
def from_disk_trend(samples: list[list[float]], now: float) -> list[Finding]:
    """``samples``: ``[timestamp, free GB]`` pairs. Forecast from the oldest sample in the window."""
    recent = sorted((t, f) for t, f in samples if now - t <= DISK_TREND_WINDOW_DAYS * 86400 and t <= now)
    if len(recent) < 2:
        return []
    (t0, f0), (t1, f1) = recent[0], recent[-1]
    span_days = (t1 - t0) / 86400
    if span_days < DISK_TREND_MIN_DAYS:
        return []
    rate = (f0 - f1) / span_days
    if rate < DISK_TREND_MIN_RATE_GB:
        return []
    days_left = max(0.0, (f1 - DISK_CRITICAL_GB) / rate)
    if days_left >= DISK_TREND_WARN_DAYS:
        return []
    severity = CRITICAL if days_left < DISK_TREND_CRITICAL_DAYS else WARNING
    return [Finding("disk:trend", "disk", severity,
                    f"Disk filling up: about {int(days_left)} days left ({rate * 7:.1f} GB a week)",
                    steps=("Usually the history database: keep less history (recorder purge_keep_days) or exclude"
                           " chatty sensors from the recorder.",
                           "Delete old backups you no longer need (Settings -> System -> Backups).",
                           "Settings -> System -> Repairs -> three dots -> System information shows the disk use."),
                    link=SYSTEM_LINK,
                    facts={"free_gb": round(f1, 1), "gb_per_week": round(rate * 7, 2),
                           "days_left": int(days_left)})]


# -- 0.5.1: backup size jump ---------------------------------------------------------------------
def from_backup_size(backups: list[tuple], now: float | None = None) -> list[Finding]:
    """``backups``: ``(type, ISO date, size GB or None[, content kind])``. Within each content kind (0.5.3:
    like with like), the newest full backup against the median of the previous ``BACKUP_SIZE_HISTORY`` of
    that kind (at least 3 needed). With ``now``, a kind whose newest backup is older than
    ``BACKUP_SIZE_RECENT_DAYS`` is not judged again. The kind with the most recent backup is judged first."""
    groups: dict[str, list[tuple[float, float]]] = {}
    for row in backups:
        if row[0] != "full" or len(row) < 3 or not isinstance(row[2], (int, float)) or row[2] <= 0:
            continue
        dt = _parse(row[1])
        if dt:
            kind = row[3] if len(row) > 3 and isinstance(row[3], str) else "full"
            groups.setdefault(kind, []).append((dt.timestamp(), row[2]))
    for full in sorted((sorted(g) for g in groups.values()), key=lambda g: g[-1][0], reverse=True):
        if len(full) < 4 or (now is not None and now - full[-1][0] > BACKUP_SIZE_RECENT_DAYS * 86400):
            continue
        found = _backup_size_finding(full)
        if found:
            return found
    return []


def _backup_size_finding(full: list[tuple[float, float]]) -> list[Finding]:
    newest = full[-1][1]
    previous = sorted(size for _, size in full[-1 - BACKUP_SIZE_HISTORY:-1])
    usual = previous[len(previous) // 2]
    facts = {"newest_gb": round(newest, 2), "usual_gb": round(usual, 2)}
    if newest < usual * BACKUP_SMALLER:
        return [Finding("backup:size", "backup", WARNING,
                        f"Latest full backup is much smaller than usual ({newest:.1f} GB, usually {usual:.1f} GB)",
                        steps=("Settings -> System -> Backups: open the latest backup and check that Home Assistant,"
                               " the history database and your Apps are included.",
                               "If automatic backups changed what they include, set it back there."),
                        link=BACKUPS_LINK, facts=facts)]
    if newest > usual * BACKUP_BIGGER and newest - usual >= BACKUP_BIGGER_MIN_GB:
        return [Finding("backup:size", "backup", WARNING,
                        f"Latest full backup is much bigger than usual ({newest:.1f} GB, usually {usual:.1f} GB)",
                        steps=("Usually the history database or an App's data grew fast; see the disk advice.",
                               "Settings -> System -> Backups: open it to see which part grew."),
                        link=BACKUPS_LINK, facts=facts)]
    return []


# -- 0.5.1: liveness ping failing --------------------------------------------------------------
def from_liveness(doc: dict, now: float) -> list[Finding]:
    """``doc``: the Recovery Report's ping state ``{"fail_since", "status", "detail"}`` (only when configured)."""
    since = doc.get("fail_since")
    if not isinstance(since, (int, float)) or now - since < LIVENESS_FAIL_SECONDS:
        return []
    status = doc.get("status")
    blocked = status == 403
    hours = (now - since) / 3600
    when = f"{hours:.0f} hours" if hours >= 2 else f"{int((now - since) // 60)} minutes"
    steps = (("Cloudflare is refusing the ping (403). Update this App if an update is offered; if it stays,"
              " check the liveness Worker in the Cloudflare dashboard.",) if blocked else
             ("Check the liveness Worker in the Cloudflare dashboard (Workers & Pages) is deployed.",
              "If the internet is down, this clears by itself when it is back."))
    return [Finding("liveness:ping", "liveness", WARNING,
                    f"Outside 'home reachable' ping failing for {when}" + (f" (HTTP {status})" if status else ""),
                    steps=steps, facts={"status": status, "detail": str(doc.get("detail") or "")[:120]})]


# -- 0.9.22: a poll step that keeps failing ----------------------------------------------------------------------------
STEP_TITLES = {"updates": "Maintenance cannot check for updates",
               # 0.9.54: the nightly history archive (retried the next night)
               "history_archive": "The nightly history archive could not run",
               # 0.9.60: the nightly upload to the private data repository (retried the next night)
               "history_upload": "The nightly history upload could not run"}
STEP_IF_IGNORED = {"history_archive": "Days older than 40 days are deleted by Home Assistant before they are archived.",
                   "history_upload": "The archive stays on the Pi; the AIs that read the data repository do not see "
                                     "the newest days until it is fixed (check the data repository and its token)."}


def from_step_errors(errors: dict[str, str]) -> list[Finding]:
    """0.9.22 (live 2026-10-19: every poll stopped at "ForbiddenCall: GET /addons/<hyphen slug>/info", so the problem
    watch never ran and nothing reached the owner): a failing poll step is a problem the owner sees, by the error's
    type only in the title; the problem watch itself keeps running."""
    out = []
    for step, message in sorted((errors or {}).items()):
        if step not in STEP_TITLES:
            continue
        kind = str(message).split(":", 1)[0][:40] or "error"
        out.append(Finding(f"maint:step_failed:{step}", "maintenance", WARNING, f"{STEP_TITLES[step]} ({kind})",
                           detail=(scrub(str(message), 300),),
                           steps=("Update this App when an update is offered: this is a fault in this App.",
                                  "Problem checks, messages and reports keep working meanwhile."),
                           done="Nothing: I keep checking problems and try the update check again on every poll.",
                           if_ignored=STEP_IF_IGNORED.get(step, "Updates of Apps, Core and OS are not reviewed or offered until it is fixed."),
                           facts={"step": step, "error_type": kind}))
    return out


# -- 0.9.73 (MB-EXT-18 F1): sensors missing from the nightly history copy --------------------------------------------
HISTORY_DROP_KEY = "history:entity_drop"
HISTORY_PARTIAL_KEY = "history:partial-day"   # 0.9.78


def from_partial_days(days: list[dict]) -> list[Finding]:
    """0.9.78 (MB-FABRIC-133): the newest archive night wrote a day whose history begins hours late, because Home
    Assistant's history database was new that day (``histarchive.partial_day``). One warning for the night, whatever
    the number of missing sensors; it leaves by itself after the next night without one."""
    rows = [d for d in (days or []) if isinstance(d, dict) and isinstance(d.get("partial"), dict)][:10]
    if not rows:
        return []
    newest = str(rows[-1].get("day") or "")[:10]
    when = f"for {newest}" if len(rows) == 1 else f"for {len(rows)} days (newest {newest})"
    detail = []
    for d in rows[-4:]:
        p = d["partial"]
        hours, sensors, before = p.get("hours"), int(p.get("sensors") or 0), p.get("days_before") or []
        text = f"{d.get('day')}: Home Assistant's history database began during this day (UTC)"
        if p.get("holes"):                         # 0.9.79 (MB-FABRIC-257): hours in which the whole house recorded nothing
            gap = f"nothing was recorded {' and '.join(str(h) for h in p['holes'])} (UTC)"
            text = f"{text}; {gap}" if hours is not None else \
                f"{d.get('day')}: {gap}: Home Assistant was off, or its history database was put back from an older copy"
        if hours is not None:
            text += f"; the copy covers its last {hours} hours of 24"
        if sensors:
            text += f"; {sensors} sensors from the day before have no value"
        if before:
            text += f"; no copy at all for {len(before)} day{'' if len(before) == 1 else 's'} before it (first: {before[0]})"
        detail.append(scrub(text, 400))
    return [Finding(HISTORY_PARTIAL_KEY, "history", WARNING,
                    f"Nightly history copy {when} is not a whole day: "
                    + ("hours are missing in it" if any(d["partial"].get("holes") for d in rows)
                       else "the history database was new that day"),
                    detail=tuple(detail),
                    steps=("Keep the Home Assistant backup from before that day: the missing hours may still be in it. "
                           "Do not delete it until they are filled in.",),
                    announce_clear=False, info_only=True,
                    done="The day is marked as partial in its record and nothing was guessed for the missing hours.",
                    if_ignored="Those hours stay missing from the long-term history once the old backups are gone.",
                    facts={"days": [str(d.get("day"))[:10] for d in rows]})]


def from_history_drops(drops: list[dict]) -> list[Finding]:
    """0.9.73 F1 (history gap review A4): the newest archive night left sensors out that it could not explain
    (``histarchive.recent_drops``). One warning: no phone message of its own, it is in the problem list, the Messages
    list and the next morning summary like any warning, and the AI problem review reads the names. It leaves by itself
    after the next night with no such gap (``announce_clear=False``: the missing values are not restored, so it is never
    called fixed). A night when Home Assistant's current values could not be read has its own title (a different
    cause: nothing could be carried that night)."""
    rows = [d for d in (drops or []) if isinstance(d, dict) and int(d.get("unexplained") or 0) > 0][:10]
    if not rows:
        return []
    total = sum(int(d["unexplained"]) for d in rows)
    newest = str(rows[-1].get("day") or "")[:10]
    unread = [d for d in rows if not d.get("core_states_read", True)]
    when = f"for {newest}" if len(rows) == 1 else f"for {len(rows)} days (newest {newest})"
    what = f"{total} sensor{'' if total == 1 else 's'} missing"
    if unread and len(unread) == len(rows):
        title = f"Nightly history copy {when}: {what}; Home Assistant's current values could not be read that night"
    else:
        title = f"Nightly history copy {when}: {what} for a reason it could not explain"
    detail = []
    for d in rows[-4:]:
        names = ", ".join(str(n) for n in (d.get("names") or [])[:5])
        detail.append(scrub(f"{d.get('day')}: {int(d['unexplained'])} of {int(d.get('previous_entities') or 0)} "
                            f"sensors in the day before's copy have no history and could not be carried"
                            + (f" (first: {names})" if names else "")
                            + ("" if d.get("core_states_read", True) else "; current values not readable"), 400))
    return [Finding(HISTORY_DROP_KEY, "history", WARNING, title, detail=tuple(detail),
                    steps=("Nothing to do: each day's record (.meta.json, gone_since_previous_day) names them, and "
                           "the AI problem review looks at the names.",),
                    announce_clear=False, info_only=True,
                    done="Nothing: the day is kept as it is (a saved day is never rewritten) and the missing sensors "
                         "are named in its record.",
                    if_ignored="Those sensors' values stay missing from the long-term history for that day; every "
                               "other sensor is kept. It leaves the list by itself after the next night with no gap.",
                    facts={"days": [str(d.get("day"))[:10] for d in rows], "unexplained": total,
                           "core_states_unread_days": [str(d.get("day"))[:10] for d in unread]})]


# -- 0.5.1: Apps stopped for a month -----------------------------------------------------------
def from_stopped_apps(stopped_since: dict[str, float], names: dict[str, str], now: float) -> list[Finding]:
    out = []
    for slug, since in sorted(stopped_since.items()):
        days = int((now - since) // 86400)
        if days >= STOPPED_APP_DAYS:
            name = names.get(slug) or slug
            out.append(Finding(f"stopped:{slug}", "app", WARNING, f"App stopped for {days} days: {name}",
                               steps=("Still needed? If not: Settings -> Apps -> the App -> Uninstall frees its disk"
                                      " space. Nothing is removed by this App.",
                                      "Kept stopped on purpose (like a commissioning bridge)? Ignore this; it is"
                                      " said only once."),
                               link=APPS_LINK, announce_clear=False, facts={"stopped_days": days},
                               done="Nothing: I never start, stop or remove an App by myself.",
                               if_ignored="Nothing changes; it keeps using its disk space."))
    return out



# -- 0.6.3: Credential Autopilot — GitHub sign-in health and the expiry ladder ------------------------
CREDENTIAL_STEPS = (30, 14, 7, 1)        # one push per step (owner decision 2026-10-06), never more
CONNECTION_PAGE = {"maintenance": "Maintenance", "deployer": "Deployer"}
PAT_SETTINGS_LINK = "https://github.com/settings/personal-access-tokens"
RE_CRED_ERROR = re.compile(r"GITHUB_APP_[A-Z_]{2,40}")


def credential_step(days: int) -> int | None:
    """The ladder step for ``days`` left (30, 14, 7 or 1; 0 = expired), or None when not yet due."""
    if days < 1:
        return 0
    due = [s for s in CREDENTIAL_STEPS if days <= s]
    return min(due) if due else None


def from_credentials(app: str, summary: dict | None) -> list[Finding]:
    """``summary``: ``ghauth.Auth.summary()`` of one App (own, or projected from the Deployer's status)."""
    if not isinstance(summary, dict) or app not in CONNECTION_PAGE:
        return []
    name = CONNECTION_PAGE[app]
    page = f"{name} page -> GitHub connection"
    source = "credential" if app == "maintenance" else "credential_deployer"
    out: list[Finding] = []
    app_ok = summary.get("app_connected") and not summary.get("app_error") and summary.get("using") == "github_app"
    error = summary.get("app_error")
    if summary.get("app_connected") and isinstance(error, str) and RE_CRED_ERROR.fullmatch(error):
        fallback = summary.get("using") == "pat"
        text = REASON_TEXT_FALLBACK.get(error, "The GitHub App cannot sign in.")
        transient = error in ("GITHUB_APP_MINT_FAILED", "GITHUB_APP_CLOCK_NOT_SET")   # internet or NTP: no alarm
        out.append(Finding(f"cred:{app}:app:{error}", source, WARNING if fallback or transient else CRITICAL,
                           f"{name}: GitHub App sign-in failing ({error})"
                           + (" - the old token is standing in" if fallback else ""),
                           steps=(text, f"Open the {page} for the exact fix."), facts={"code": error},
                           done=("The old token is standing in, so nothing has stopped." if fallback else
                                 "Nothing: I keep trying to sign in on every check."),
                           info_only=transient,
                           if_ignored=("This clears by itself." if transient else
                                       f"{name} cannot read or write GitHub requests until it is fixed.")))
    if not summary.get("app_connected") and not summary.get("pat_set"):
        out.append(Finding(f"cred:{app}:none", source, CRITICAL, f"{name}: not connected to GitHub",
                           steps=(f"Open the {page} and tap Connect to GitHub.",),
                           done="Nothing: only you can connect it.",
                           if_ignored=f"{name} cannot read or write GitHub requests."))
    days = summary.get("pat_days_left")
    if summary.get("pat_set") and not app_ok and isinstance(days, int) and not isinstance(days, bool):
        step = credential_step(days)
        if step is not None:
            when = summary.get("pat_expires") or "soon"
            title = (f"{name}: GitHub token EXPIRED ({when})" if step == 0 else
                     f"{name}: GitHub token expires in {days} day{'s' if days != 1 else ''} ({when})")
            out.append(Finding(f"cred:{app}:pat:{step}", source, CRITICAL if step <= 7 else WARNING, title,
                               steps=(f"Best (never renew again): open the {page} and tap Connect to GitHub.",
                                      f"Or make a new token at {PAT_SETTINGS_LINK} (this repository only; Contents: "
                                      "Read-only; Issues: Read and write) and paste it into the App's Configuration "
                                      "-> github_token. Never screenshot that page."),
                               link=PAT_SETTINGS_LINK, announce_clear=False,
                               facts={"days_left": days, "expires": when},
                               done="Nothing: only you can renew or replace it.",
                               if_ignored=(f"{name} cannot read or write GitHub requests." if step == 0 else
                                           f"On {when} {name} stops reading and writing GitHub requests.")))
    return out


REASON_TEXT_FALLBACK = {
    "GITHUB_APP_NOT_INSTALLED": "The GitHub App is not installed on the repository yet.",
    "GITHUB_APP_CLOCK_NOT_SET": "The clock is not set yet; this clears by itself after network time.",
    "GITHUB_APP_CLOCK_SKEW": "GitHub says this device's clock is wrong.",
    "GITHUB_APP_KEY_REJECTED": "GitHub refused the App key (deleted on GitHub, or the App was).",
    "GITHUB_APP_NO_ACCESS": "The GitHub App may not use the repository any more.",
    "GITHUB_APP_PERMISSIONS_MISMATCH": "The GitHub App lacks a permission this App needs.",
    "GITHUB_APP_MINT_BUDGET": "Too many GitHub sign-ins today; stopped to stay safe until midnight UTC.",
    "GITHUB_APP_MINT_FAILED": "GitHub could not issue a sign-in pass (GitHub or the internet may be down).",
    "GITHUB_APP_BAD_KEY": "The stored GitHub App key cannot be read.",
}


# -- 0.9.11: AI connector sign-ins (owner pop-ups 2026-10-13 "Build it", "You, as 0.9.11"). AI Access 0.1.5-dev
# publishes sensor.house_brain_ai_connectors from the perimeter's own record (0.4.4; Work Board row 54): per provider
# a state, days left and the end day. A grant ends after 90 days unused. This App turns it into the phone heads-up.
CONNECTOR_NAMES = {"claude": "Claude", "chatgpt": "ChatGPT", "grok": "Grok"}
# Fixed here, never taken from the entity: Claude's page is the owner-given link; the others are the providers' home
# pages (the same values AI Access publishes).
CONNECTOR_LINKS = {"claude": "https://claude.ai/customize/connectors", "chatgpt": "https://chatgpt.com/",
                   "grok": "https://grok.com/"}
CONNECTOR_STATES = ("SIGN_IN_FAILED", "EXPIRING_SOON", "OK", "NO_CONNECTOR", "UNKNOWN")
CONNECTOR_STEPS = (14, 7, 1)              # heads-up 14, 7 and 1 day ahead (owner: "within 14 days"), then ended


def connector_step(days_left: int) -> int | None:
    """14, 7 or 1 ahead; 0 = ended; None = not due yet."""
    if days_left < 1:
        return 0
    due = [s for s in CONNECTOR_STEPS if days_left <= s]
    return min(due) if due else None


def from_connectors(providers: dict | None) -> list[Finding]:
    """``providers``: the projected attributes of sensor.house_brain_ai_connectors (``ha.project_attrs``)."""
    out: list[Finding] = []
    for name, row in sorted((providers or {}).items()):
        if name not in CONNECTOR_NAMES or not isinstance(row, dict):
            continue
        label, link, state = CONNECTOR_NAMES[name], CONNECTOR_LINKS[name], row.get("state")
        if state == "SIGN_IN_FAILED":
            out.append(Finding(f"connector:{name}:failed", "credential_connector", CRITICAL,
                               f"{label} connector: its House Brain sign-in was refused, so {label} cannot read "
                               "the house",
                               steps=(f"Open {link} and reconnect House Brain (read-only); sign in when asked.",),
                               link=link, facts={"connector": name},
                               done="Nothing: only you can sign in again.",
                               if_ignored=f"{label} cannot read the house until you reconnect."))
            continue
        days = row.get("days_left")
        if state != "EXPIRING_SOON" or not isinstance(days, int):
            continue
        step = connector_step(days)
        if step is None:
            continue
        if step == 0:
            title = f"{label} connector: its House Brain sign-in has ended (unused for 90 days)"
            steps = (f"Open {link} and reconnect House Brain (read-only).",)
        else:
            title = f"{label} connector: its House Brain sign-in ends in {days} day{'s' if days != 1 else ''}"
            steps = (f"Ask {label} one question that reads the house: every use keeps the sign-in another 90 days.",
                     f"If {label} asks you to reconnect, open {link} and sign in again.")
        out.append(Finding(f"connector:{name}:{step}", "credential_connector", CRITICAL if step <= 7 else WARNING,
                           title, steps=steps, link=link, announce_clear=False,
                           facts={"connector": name, "days_left": days, "expires_on": row.get("expires_on")},
                           done="Nothing: only you can keep the sign-in alive.",
                           if_ignored=(f"{label} cannot read the house until you reconnect." if step == 0 else
                                       f"In {days} day{'s' if days != 1 else ''} {label} can no longer read the "
                                       "house until you reconnect.")))
    return out


# -- 0.9.17: weekly AI activity (owner pop-up 2026-10-18 "Build all 4 parts (Recommended)", Work Board #942 row 72).
# AI Access 0.1.6-dev publishes sensor.house_brain_ai_activity from the perimeter's own 7-day counts (0.4.5): per AI
# the request counts and flags. A flag becomes one problem (push once, morning summary); counts go in the Sunday line.
ACTIVITY_FLAG_TEXT = {
    "MANY_REFUSED": ("{label}: many House Brain requests were refused this week",
                     "The kill switch, the owner stop or a limit refused them. If you did not stop AI access, look "
                     "at the AI kill switch tile in Home Assistant."),
    "RATE_LIMITED": ("{label}: hit the per-minute House Brain read limit this week",
                     "Something asked the house very often. If it was not you, set the AI kill switch tile in Home "
                     "Assistant to FULL_STOP."),
    "NEW_AI": ("{label}: read House Brain for the first time this week",
               "If you did not connect {label}, set the AI kill switch tile in Home Assistant to FULL_STOP and "
               "disconnect House Brain in {label}'s connector settings."),
}
# No link: the AI owner page's address names the Cloudflare account, which a store copy must never contain. The kill
# switch tile (input_select.house_brain_ai_kill_switch, AI Access ha_bridge) stops AI reads from Home Assistant.
AI_KILL_SWITCH_TILE = "input_select.house_brain_ai_kill_switch"


# 0.9.18: what the system already did for each flag, and what doing nothing means.
ACTIVITY_DONE = {
    "MANY_REFUSED": "The refused requests were blocked. {label} still has read-only access; nothing was widened.",
    "RATE_LIMITED": "The extra requests were slowed down by the per-minute limit. {label} still has read-only "
                    "access; nothing was widened.",
    "NEW_AI": "Nothing was blocked: {label} has read-only access, as every connected AI does.",
}
ACTIVITY_IF_IGNORED = "{label} keeps read-only access; this clears by itself when a week looks normal again."
ACTIVITY_COUNT_WORDS = (("requests", "requests"), ("refused", "refused"), ("rate_limited", "rate-limited"))


def activity_counts(row: dict | None) -> str:
    """0.9.18: "755 requests, 120 refused" for one AI from the projected counts ("" when unknown)."""
    if not isinstance(row, dict):
        return ""
    parts = [f"{row[k]} {w}" for k, w in ACTIVITY_COUNT_WORDS
             if isinstance(row.get(k), int) and not isinstance(row.get(k), bool) and (row[k] or k == "requests")]
    return ", ".join(parts)


def from_activity(flags: list | None, providers: dict | None = None) -> list[Finding]:
    """``flags``: the projected flags of sensor.house_brain_ai_activity (``ha.project_activity``); 0.9.18:
    ``providers`` (the projected per-AI counts) puts this week's counts into the message."""
    out: list[Finding] = []
    for f in sorted(flags or [], key=lambda f: (f.get("provider", ""), f.get("flag", ""))):
        name, flag = f.get("provider"), f.get("flag")
        if name not in CONNECTOR_NAMES or flag not in ACTIVITY_FLAG_TEXT:
            continue
        label = CONNECTOR_NAMES[name]
        title, step = ACTIVITY_FLAG_TEXT[flag]
        counts = activity_counts((providers or {}).get(name) if isinstance(providers, dict) else None)
        out.append(Finding(f"ai_activity:{name}:{flag.lower()}", "ai_activity", WARNING, title.format(label=label),
                           detail=(f"This week ({label}): {counts}.",) if counts else (),
                           steps=(step.format(label=label),), announce_clear=False,
                           facts={"provider": name, "flag": flag},
                           done=ACTIVITY_DONE[flag].format(label=label),
                           todo=(f"If this is unexpected: set the AI kill switch tile in Home Assistant to FULL_STOP.",),
                           if_ignored=ACTIVITY_IF_IGNORED.format(label=label)))
    return out


def activity_line(projected: dict | None) -> str | None:
    """The Sunday line: per AI with requests, its reads; refused and limited counts when not zero. None if unknown."""
    if not isinstance(projected, dict):
        return None
    parts = []
    for name in ("claude", "chatgpt", "grok"):
        p = (projected.get("providers") or {}).get(name)
        if not p or not p.get("requests"):
            continue
        extra = [f"{p[k]} {w}" for k, w in (("refused", "refused"), ("rate_limited", "rate-limited")) if p.get(k)]
        parts.append(f"{CONNECTOR_NAMES[name]} {p['requests']} requests" + (f" ({', '.join(extra)})" if extra else ""))
    return "AI this week: " + ("; ".join(parts) if parts else "no AI requests")


# -- 0.9.55: the AI heartbeat (owner pop-up 2026-11-08 "Build both, take 0.9.53"; Work Board #942 claims 6717065821,
# 6717139620). AI Access 0.1.11-dev writes the heartbeat's health on the kill-switch tile sensor. Without an accepted
# heartbeat for 300 s the Cloudflare edge refuses every AI connector and the Companion, while the tile still reads
# READ_ONLY. After HEARTBEAT_STALL_SECONDS this is a problem, with an S3 restart of AI Access (the safe list; at most
# twice a day, then the owner) unless Cloudflare refused the key, which a restart cannot fix.
HEARTBEAT_STALL_SECONDS = 600
HEARTBEAT_TILE_FRESH_SECONDS = 180      # the tile is written every 30 s; older means AI Access itself is not running
HEARTBEAT_KEY_CODES = ("HEARTBEAT_REFUSED_401", "HEARTBEAT_REFUSED_403")
HEARTBEAT_SOURCE = "ai_heartbeat"


def _utc(stamp: str | None) -> float | None:
    try:
        return datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp() if stamp else None
    except ValueError:
        return None


def from_heartbeat(tile: dict | None, now: float, ai_access_slug: str | None) -> list[Finding] | None:
    """``tile``: ``ha.entity_state`` of the AI kill-switch tile (projected by ``ha.project_heartbeat``). [] = fine or
    nothing to judge (no heartbeat configured, an older AI Access, AI stopped on purpose); None = cannot judge now (the
    tile is missing or stale: AI Access itself is down, which the App watch reports), so keep what is open."""
    if not tile:
        return None
    attrs = tile.get("attrs") or {}
    code, age, written = attrs.get("edge_heartbeat"), attrs.get("edge_heartbeat_age_s"), _utc(attrs.get("updated_at"))
    if code is None or code == "HEARTBEAT_OFF" or tile.get("state") == "FULL_STOP":
        return []
    if written is None or age is None or now - written > HEARTBEAT_TILE_FRESH_SECONDS:
        return None
    stalled = age + max(0.0, now - written)
    if stalled < HEARTBEAT_STALL_SECONDS:
        return []
    minutes = int(stalled // 60)
    key_refused = code in HEARTBEAT_KEY_CODES
    last = attrs.get("edge_heartbeat_ok_at")
    detail = (f"Last accepted heartbeat: {last} (UTC)." if last else "No heartbeat was accepted since AI Access started.",
              f"Newest result: {code}.")
    if key_refused:
        steps = ("Cloudflare refused the heartbeat's key. Open the AI Access App -> Configuration and check that "
                 "perimeter_heartbeat_key matches the key set on the AI perimeter Worker; restarting cannot fix this.",)
    else:
        steps = ("If the internet is down, this clears by itself when it is back.",
                 "Otherwise restart the AI Access App (I try that first by myself, at most twice a day).")
    return [Finding(f"{HEARTBEAT_SOURCE}:stall", HEARTBEAT_SOURCE, CRITICAL,
                    f"All AI access is cut off: no heartbeat reached Cloudflare for {minutes} minutes",
                    detail=detail, steps=steps, link=APPS_LINK,
                    action=None if key_refused or not ai_access_slug else
                    Action("restart_app", ai_access_slug, "restart AI Access"),
                    facts={"code": code, "stalled_s": int(stalled)},
                    done=("Nothing: a restart cannot fix a refused key." if key_refused else ""),
                    if_ignored=("Claude, ChatGPT, Grok and the House Brain Companion cannot read the house until a "
                                "heartbeat gets through. Nothing in the house is controlled by them, so nothing else "
                                "stops."))]


# -- 0.6.3: the relay's GitHub dispatch key (weekly self-test on the relay Worker, read once a day) ---------------
RELAY_SECRETS_STEPS = ("Cloudflare dashboard -> Workers & Pages -> house-brain-live-read-relay -> Settings -> Variables "
                       "and Secrets -> GITHUB_DISPATCH_TOKEN: replace it with a new fine-grained token (this repository "
                       "only; Actions: Read and write), then Deploy. Never paste it anywhere else.",
                       "Make the token at " + "https://github.com/settings/personal-access-tokens" + " (choose No expiration "
                       "or a long one; this App warns 30/14/7/1 days ahead).")
RE_RELAY_DATE = re.compile(r"20[0-9]{2}-[01][0-9]-[0-3][0-9]")


def project_relay_credential(raw) -> dict | None:
    """The relay's public view, typed field by field: {state, days_left?, checked_on?}. None = unusable."""
    if not isinstance(raw, dict) or raw.get("state") not in ("ok", "expiring", "failing", "unknown", "stale"):
        return None
    out: dict = {"state": raw["state"]}
    days = raw.get("days_left")
    if isinstance(days, int) and not isinstance(days, bool) and -9999 < days < 99999:
        out["days_left"] = days
    checked = raw.get("checked_on")
    if isinstance(checked, str) and RE_RELAY_DATE.fullmatch(checked):
        out["checked_on"] = checked
    return out


def from_relay_credential(view: dict | None) -> list[Finding]:
    if not view:
        return []
    state = view["state"]
    if state == "failing":
        return [Finding("cred:relay:failing", "credential_relay", WARNING,
                        "Relay: its GitHub dispatch key is failing (a Jandy outage alert could not reach GitHub)",
                        steps=RELAY_SECRETS_STEPS, facts={"checked_on": view.get("checked_on")})]
    if state == "stale":
        return [Finding("cred:relay:stale", "credential_relay", WARNING,
                        "Relay: its weekly GitHub dispatch key self-test has not run for over a week",
                        steps=("Check the relay Worker is deployed and its cron runs (Cloudflare dashboard -> Workers "
                               "& Pages -> house-brain-live-read-relay -> Logs).",),
                        facts={"checked_on": view.get("checked_on")})]
    days = view.get("days_left")
    if state == "expiring" and isinstance(days, int):
        step = credential_step(days)
        if step is not None:
            title = ("Relay: its GitHub dispatch key EXPIRED" if step == 0 else
                     f"Relay: its GitHub dispatch key expires in {days} day{'s' if days != 1 else ''}")
            return [Finding(f"cred:relay:pat:{step}", "credential_relay", CRITICAL if step <= 7 else WARNING, title,
                            steps=RELAY_SECRETS_STEPS, announce_clear=False, facts={"days_left": days})]
    return []
