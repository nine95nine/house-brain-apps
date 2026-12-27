"""0.9.77 Per-App memory history (owner request 2026-12-23, MB-HOST-07, #2520 gate 2).

The problem watch already reads every started App's Supervisor stats every 15 minutes for the App outlier warning and
kept only the last reading. This module keeps those same readings:

* **A rolling 9-day series** in its own small file (``app_memory``), in MiB and in percent, written only when a new
  reading was taken. No extra Supervisor call and no new route: the MiB figure is one more field of the same answer.
* **One small table a day** on the tracking issue, for each finished UTC day (the history archive that the Pi memory
  report compares it with works in UTC days). A plain table for people, then the hour-by-hour averages as JSON for
  ``tools/pi_app_memory_baseline.py --app-tables``.

Not measured, and said so in every table: Home Assistant Core and the Supervisor (not on this App's allow-list), this
App itself and the Inventory Scout (the problem watch leaves both out).

An App's slug is posted in two parts (``repo``, ``app``): the outgoing scrub replaces a long identifier that holds a
digit with ``[long-id]``, which would have turned two House Brain Apps into one.
"""
from __future__ import annotations

import json
import math
import re
import time

from . import issues as I

DOC = "app_memory"
SCHEMA = "hbm_app_memory_day.v1"
HEADING = "### House Brain Maintenance: App memory by day"
KEEP_SECONDS = 9 * 86400
MAX_READS = 1000                   # 9 days of 15-minute readings are 864
MAX_APPS = 80
MIB = 1024 * 1024
RE_REPO = re.compile(r"(local|core|[0-9a-f]{8})_(.+)")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0


def day_of(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.gmtime(t))


def load(doc) -> dict:
    """The stored series, or an empty one when the file is missing or not in the expected shape."""
    empty = {"reads": [], "apps": {}, "posted": ""}
    if not isinstance(doc, dict):
        return empty
    reads, apps = doc.get("reads"), doc.get("apps")
    if not isinstance(reads, list) or not isinstance(apps, dict) or not all(_num(t) for t in reads):
        return {**empty, "posted": doc["posted"] if isinstance(doc.get("posted"), str) else ""}
    good = {s: a for s, a in apps.items() if isinstance(a, dict)
            and all(isinstance(a.get(k), list) and len(a[k]) == len(reads) for k in ("mib", "pct"))}
    return {"reads": reads, "apps": good, "posted": doc["posted"] if isinstance(doc.get("posted"), str) else ""}


def note(doc: dict, stats: dict[str, dict], names: dict[str, str], now: float) -> bool:
    """Add one reading of every App in ``stats`` (slug -> ``app_stats``). An App without a figure this time gets a gap.
    Readings older than 9 days, or later than ``now`` (the clock was set back), are dropped. False: nothing to add."""
    rows = {s: (v.get("memory_mib"), v.get("memory_percent")) for s, v in stats.items() if _num(v.get("memory_mib"))}
    if not rows:
        return False
    reads, apps = doc["reads"], doc["apps"]
    keep = [i for i, t in enumerate(reads) if now - KEEP_SECONDS < t < now][-(MAX_READS - 1):]
    doc["reads"] = [reads[i] for i in keep] + [int(now)]
    for slug in list(apps):
        a = apps[slug]
        mib, pct = rows.pop(slug, (None, None))
        a["mib"] = [a["mib"][i] for i in keep] + [round(mib, 1) if mib is not None else None]
        a["pct"] = [a["pct"][i] for i in keep] + [round(pct, 2) if _num(pct) else None]
        a["name"] = names.get(slug, a.get("name") or slug)
        if not any(_num(v) for v in a["mib"]):
            del apps[slug]                              # removed or stopped for the whole 9 days
    for slug, (mib, pct) in sorted(rows.items(), key=lambda r: (-r[1][0], r[0])):
        if len(apps) >= MAX_APPS:
            break
        apps[slug] = {"name": names.get(slug, slug), "mib": [None] * len(keep) + [round(mib, 1)],
                      "pct": [None] * len(keep) + [round(pct, 2) if _num(pct) else None]}
    return True


def due_day(doc: dict, now: float) -> str | None:
    """The oldest finished UTC day that has readings and was not posted yet (one a check, so a gap catches up)."""
    today = day_of(now)
    # "Posted" lies ahead only after the clock was wrong and set back: then yesterday is the next day to post.
    posted = doc["posted"] if doc["posted"] < today else day_of(now - 2 * 86400)
    days = {day_of(t) for t in doc["reads"]}
    return min((d for d in days if posted < d < today), default=None)


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    k = (len(ordered) - 1) * 0.95
    lo, hi = math.floor(k), math.ceil(k)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo)


def _clean(name) -> str:
    """An App's name comes from its own author: one line, no table, code or HTML marks, then the outgoing scrub."""
    text = re.sub(r"[^\w .,()&+/'-]+", " ", str(name))
    return I.scrub(re.sub(r"\s+", " ", text).strip(), 60) or "App"


def day_rows(doc: dict, day: str) -> list[dict]:
    """One row per App that has at least one reading that day, biggest average first."""
    idx = [(i, int(t % 86400 // 3600)) for i, t in enumerate(doc["reads"]) if day_of(t) == day]
    rows = []
    for slug, a in doc["apps"].items():
        got = [(h, a["mib"][i]) for i, h in idx if _num(a["mib"][i])]
        if not got:
            continue
        vals = [v for _, v in got]
        pct = [a["pct"][i] for i, _ in idx if _num(a["pct"][i])]
        hours = []
        for h in range(24):
            part = [v for hh, v in got if hh == h]
            hours.append(round(sum(part) / len(part), 1) if part else None)
        m = RE_REPO.fullmatch(slug)
        rows.append({"repo": m.group(1) if m else "", "app": m.group(2) if m else slug, "name": _clean(a.get("name") or slug),
                     "reads": len(vals), "mib_mean": round(sum(vals) / len(vals), 1), "mib_p95": round(_p95(vals), 1),
                     "mib_max": max(vals), "pct_mean": round(sum(pct) / len(pct), 2) if pct else None,
                     "hours": hours})
    rows.sort(key=lambda r: (-r["mib_mean"], r["app"], r["repo"]))
    return rows


def table_text(doc: dict, day: str, version: str) -> str:
    rows = day_rows(doc, day)
    reads = sum(1 for t in doc["reads"] if day_of(t) == day)
    lines = [f"{HEADING}, {day}", "",
             f"{len(rows)} Apps, {reads} readings, one UTC day (5 PM to 5 PM in Arizona). Swap is not included. Not "
             "measured: Home Assistant itself, the Supervisor, this App and the Inventory Scout.", "",
             "| App | Average MiB | Busy MiB (95 %) | Highest MiB | Average % of its limit | Readings |",
             "|---|---|---|---|---|---|"]
    for r in rows:
        pct = f"{r['pct_mean']:.1f}" if r["pct_mean"] is not None else "-"
        lines.append(f"| {r['name']} | {r['mib_mean']:.0f} | {r['mib_p95']:.0f} | {r['mib_max']:.0f} | {pct} "
                     f"| {r['reads']} |")
    if len(doc["apps"]) >= MAX_APPS:
        lines += ["", f"Only {MAX_APPS} Apps are followed; any others are missing from this table."]
    lines += ["", f"- **App:** `{version}`", "",
              "<details><summary>Average MiB hour by hour (for the Pi memory report)</summary>", "", "```json",
              '{"schema":"' + SCHEMA + '","day":"' + day + f'","reads":{reads},"apps":[',
              ",\n".join(json.dumps(r, separators=(",", ":"), ensure_ascii=True) for r in rows), "]}", "```", "",
              "</details>", "",
              "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._"]
    return "\n".join(lines)
