"""0.9.57 The weekly tier B batch (owner decision 2026-11-08 "Tiers A + B", spec items 3B and 6).

Tier B updates (minor and major Apps, HACS integrations, Core x.y.1+, the OS) no longer ring the phone one by one.
They join one weekly batch: one kept message and one phone ask name them ("installs Saturday 03:00 unless you tap
Hold"), one reminder follows on Friday evening, and in the Saturday window each item whose evidence card is clean
(checked again right then) installs by itself through the same backup → update → health watch → restore path an
approved update takes. On the phone ask, **Reject means Hold**: the whole batch moves a week; a timeout means "as
planned". On the Maintenance page every item still has its own Approve (installs at the next check) and Decline
(skipped for good). A Core ``.0``, a pre-release, firmware and radio or physical-control Apps are tier C and never
join. ``CONTROL_AUTHORITY=NONE``: the batch changes only what the engines already install after an Approve.

0.9.68 (D8 review faults 2 and the owner's improvements 2 and 3 of 2026-11-27, #454 7221878250):

* **Settled rows leave the list.** Before each announcement and reminder the rows are checked against each engine's
  last complete read of the offers (``offers``, set by the Service): a row whose exact item is no longer offered
  (installed, withdrawn) or that a newer version of the same thing replaced leaves the list, kept in ``settled`` with
  the reason, audit ``BATCH_ROW_SETTLED``. An engine whose read is missing, incomplete or older than the row decides
  nothing (the row stays). The list is a display: the engines install only from fresh exact offers, as before.
* **One result per Saturday window.** When the window closes, one kept post and one ``BATCH_WINDOW_RESULT`` audit line
  join every row to what happened to it: installed (the engine's verified result), held by its evidence card (with
  why), settled, or not reached; plus whether it is still offered now (the read-back).
"""
from __future__ import annotations

import time

from . import approval
from . import settingsline as SL
from . import issues as I

DOC = "update_batch"
INSTALL_WEEKDAY = 5          # Saturday (Monday = 0)
INSTALL_HOUR = 3             # local time
WINDOW_HOURS = 3.0           # 03:00 .. 06:00
REMIND_WEEKDAY = 4           # Friday
REMIND_HOUR = 19
STAGE = "BATCH"
INSTALLS = "weekly batch: installs "         # 0.9.79: how the note of a row begins that needs no answer
MAX_ITEMS = 30
MAX_SETTLED = 60
RE_ITEM = __import__("re").compile(r"^(?:app:|entity:)?[a-z0-9][a-z0-9_.:-]{0,120}@[0-9A-Za-z][0-9A-Za-z._+:-]{0,39}$")


def next_install(now: float, localtime=time.localtime, mktime=time.mktime) -> float:
    """The next Saturday INSTALL_HOUR local, at least 24 hours away (so a Friday-night batch is announced first)."""
    lt = localtime(now)
    days = (INSTALL_WEEKDAY - lt.tm_wday) % 7
    for d in (days, days + 7):
        t = mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + d, INSTALL_HOUR, 0, 0, 0, 0, -1))
        if t - now >= 24 * 3600:
            return float(t)
    return float(mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + days + 14, INSTALL_HOUR, 0, 0, 0, 0, -1)))


def _doc(raw) -> dict:
    doc = raw if isinstance(raw, dict) else {}
    doc.setdefault("items", {})
    doc.setdefault("install_at", 0.0)
    doc.setdefault("announced_at", 0.0)
    doc.setdefault("reminded_at", 0.0)
    doc.setdefault("held", 0)              # how many times the owner tapped Hold on this batch
    doc.setdefault("skipped", {})
    doc.setdefault("done", {})
    doc.setdefault("settled", {})          # 0.9.68: rows that left the list (installed elsewhere, replaced, withdrawn)
    doc.setdefault("card_held", {})        # 0.9.68: item -> {"why", "at"}: held by its evidence card in a window
    doc.setdefault("result_for", 0.0)      # 0.9.68: the install_at whose window result was posted
    return doc


def subject(item: str) -> str:
    """``app:core_samba@12.4.0`` -> ``app:core_samba``: the thing being updated, without the version."""
    return str(item).rsplit("@", 1)[0]


def when(install_at: float, localtime=time.localtime) -> str:
    return time.strftime("%A %Y-%m-%d %H:%M", localtime(install_at)) if install_at else "the next batch"


class Batch:
    def __init__(self, journal, settings, report, clock=time.time, localtime=time.localtime, mktime=time.mktime,
                 ask=approval.ask) -> None:
        self.j, self.s, self.report = journal, settings, report
        self.clock, self.localtime, self.mktime, self.ask = clock, localtime, mktime, ask
        self.ha = None                  # set by the Service (for the phone ask)
        self.messenger = None           # set by the Service: Watcher._say-like callable (title, happened, done)
        self.blocked = None             # 0.9.77: set by the Service: (engine, item) -> why it can not install, or None
        self.offers = None              # 0.9.68: set by the Service: () -> {engine: (read_at, set of items) or None}

    def _load(self) -> dict:
        return _doc(self.j.load_doc(DOC, {}))

    def _save(self, doc: dict) -> None:
        self.j.save_doc(DOC, doc)

    # -- membership ------------------------------------------------------------------------------------------------
    def enlist(self, item: str, *, kind: str, name: str, from_version: str, to_version: str, engine: str) -> dict:
        """Put a tier B update into the open batch (idempotent). Returns the batch doc."""
        doc = self._load()
        now = self.clock()
        if (doc["done"].get(item) or {}).get("retry") and item not in doc["items"]:
            del doc["done"][item]                                # 0.9.77: clearly refused, nothing changed: it may rejoin
        if not RE_ITEM.fullmatch(item or "") or item in doc["skipped"] or item in doc["done"]:
            return doc
        if (doc["install_at"] and doc["install_at"] + WINDOW_HOURS * 3600 <= now
                and doc["result_for"] != doc["install_at"]):                 # 0.9.68: the closed window's result first
            self._window_result(doc, now)
            doc = self._load()
        if not doc["install_at"] or doc["install_at"] + WINDOW_HOURS * 3600 < now:
            doc.update(install_at=next_install(now, self.localtime, self.mktime), announced_at=0.0, reminded_at=0.0, held=0)
        for old in [k for k in doc["items"] if k != item and subject(k) == subject(item)]:
            self._settle(doc, old, "SUPERSEDED", now, by=item)      # 0.9.68: a newer version replaces the row
        if item not in doc["items"] and len(doc["items"]) < MAX_ITEMS:
            doc["items"][item] = {"kind": str(kind)[:20], "name": I.scrub(str(name), 60), "from": str(from_version)[:40],
                                  "to": str(to_version)[:40], "engine": str(engine)[:10], "added_at": now}
            doc["announced_at"] = 0.0 if doc["announced_at"] and now < doc["install_at"] - 24 * 3600 else doc["announced_at"]
        self._save(doc)
        return doc

    def forget(self, item: str) -> None:
        doc = self._load()
        doc["items"].pop(item, None)
        self._save(doc)

    def skip(self, item: str) -> None:
        doc = self._load()
        doc["items"].pop(item, None)
        doc["skipped"][item] = self.clock()
        self._save(doc)

    def finished(self, item: str, outcome: str, retry: bool = False) -> None:
        doc = self._load()
        row = doc["items"].pop(item, None) or {}
        doc["done"][item] = {**{k: row[k] for k in ("name", "from", "to", "engine") if k in row},   # 0.9.68: kept for
                             "outcome": str(outcome)[:20], "at": self.clock(),               # the window result
                             **({"retry": True} if retry else {})}
        doc["done"] = dict(list(doc["done"].items())[-40:])
        self._save(doc)

    def card_held(self, item: str, why: str) -> None:
        """0.9.68: the engine kept this row back in the window because its evidence card was not clean (for the
        window result)."""
        doc = self._load()
        if item not in doc["items"]:
            return
        doc["card_held"][item] = {"why": I.scrub(str(why), 200), "at": self.clock()}
        doc["card_held"] = dict(list(doc["card_held"].items())[-MAX_ITEMS:])
        self._save(doc)

    def _settle(self, doc: dict, item: str, outcome: str, now: float, by: str = "") -> None:
        row = doc["items"].pop(item, None)
        if row is None:
            return
        doc["settled"][item] = {**row, "outcome": outcome, "at": now, **({"by": by} if by else {})}
        doc["settled"] = dict(list(doc["settled"].items())[-MAX_SETTLED:])
        self.j.audit("batch-reconcile", "BATCH_ROW_SETTLED", item=item, outcome=outcome, **({"by": by} if by else {}))

    def _snapshots(self) -> dict:
        try:
            snaps = self.offers() if callable(self.offers) else None
        except Exception:  # noqa: BLE001 - no read: nothing is decided
            return {}
        return snaps if isinstance(snaps, dict) else {}

    def _blocked(self, engine: str, item: str) -> str | None:
        try:
            return self.blocked(engine, item) if callable(self.blocked) else None
        except Exception:  # noqa: BLE001 - not known: the row stays; the engine still refuses it at the install
            return None

    def reconcile(self, doc: dict | None = None) -> int:
        """0.9.68: drop rows that are no longer offered or were replaced, judged only by an engine read that is complete
        and newer than the row. 0.9.77: a version this App will not install (failed here before, declined, on hold)
        leaves at once. Returns how many rows left the list (saved)."""
        doc = self._load() if doc is None else doc
        snaps = self._snapshots()
        now = self.clock()
        n = 0
        for item, row in list(doc["items"].items()):
            why = self._blocked(str(row.get("engine") or ""), item)
            if why:
                self._settle(doc, item, why, now)
                n += 1
                continue
            snap = snaps.get(row.get("engine"))
            if not (isinstance(snap, tuple) and len(snap) == 2 and isinstance(snap[1], (set, frozenset))):
                continue
            read_at, offered = snap
            if not isinstance(read_at, (int, float)) or read_at <= float(row.get("added_at") or 0) or item in offered:
                continue
            newer = sorted(k for k in offered if subject(k) == subject(item))
            self._settle(doc, item, "SUPERSEDED" if newer else "NO_LONGER_OFFERED", now, by=newer[0] if newer else "")
            n += 1
        if n:
            self._save(doc)
        return n

    def due(self, item: str) -> bool:
        """True inside the install window for an item still in the batch (not held past now, not skipped)."""
        doc = self._load()
        now = self.clock()
        return (item in doc["items"] and bool(doc["install_at"]) and doc["install_at"] <= now < doc["install_at"] + WINDOW_HOURS * 3600)

    def note_for(self, item: str) -> str:
        doc = self._load()
        if item in doc["skipped"]:
            return "skipped by you (weekly batch); not asked again"
        if item not in doc["items"]:            # 0.9.78 (MB-FABRIC-241): never a date for what is not on the list
            return ("tried in the weekly batch; not installed by itself again; decide it on the Maintenance page"
                    if item in doc["done"] else "not on this week's list; decide it on the Maintenance page")
        return (f"{INSTALLS}{when(doc['install_at'], self.localtime)} unless you tap Hold, or decide it "
                "now on the Maintenance page")

    # -- the tick ----------------------------------------------------------------------------------------------------
    def cycle(self) -> None:
        """Announce once, remind once (Friday evening), roll an unfinished batch to the next week."""
        doc = self._load()
        now = self.clock()
        if doc["install_at"] and now >= doc["install_at"] + WINDOW_HOURS * 3600 and doc["result_for"] != doc["install_at"]:
            self._window_result(doc, now)                                              # 0.9.68: once per window
            doc = self._load()
        if not doc["items"]:
            return
        if doc["install_at"] and now >= doc["install_at"] + WINDOW_HOURS * 3600:        # the window passed: next week
            doc.update(install_at=next_install(now, self.localtime, self.mktime), announced_at=0.0, reminded_at=0.0)
            self._save(doc)
        if self.s.dry_run:
            return
        if self.reconcile(doc):                                                         # 0.9.68: settled rows leave
            doc = self._load()
            if not doc["items"]:
                return
        lt = self.localtime(now)
        if not doc["announced_at"]:
            self._announce(doc, now, reminder=False)
        elif (not doc["reminded_at"] and lt.tm_wday == REMIND_WEEKDAY and lt.tm_hour >= REMIND_HOUR
              and now < doc["install_at"]):
            self._announce(doc, now, reminder=True)

    def _lines(self, doc: dict) -> list[str]:
        return [f"- {it['name']} {it['from']} -> {it['to']}" for it in list(doc["items"].values())[:MAX_ITEMS]]

    def _rid(self, doc: dict, reminder: bool) -> str:
        return f"batch-{time.strftime('%Y-%m-%d', self.localtime(doc['install_at']))}" + ("-r" if reminder else "")

    def _ask_text(self, doc: dict, rid: str) -> str:
        """The phone ask, and (0.9.78) the same words on the Maintenance page while nobody has answered it."""
        lines = [f"{len(doc['items'])} update{'s' if len(doc['items']) != 1 else ''} install by themselves on "
                 f"{when(doc['install_at'], self.localtime)} unless you tap Hold:", *self._lines(doc), "",
                 "Each one is checked again right before it installs (release age, Home Assistant alerts, held "
                 "boards, new issues on GitHub, this house's own history); anything red waits.",
                 "Approve = as planned. Reject = Hold the whole batch one week. No answer = as planned.",
                 "On the Maintenance page you can Approve or Decline each one on its own."]
        return "\n".join(lines) + f"\n\nRequest: {rid}"

    def page_asks(self) -> dict[str, str]:
        """0.9.78 (MB-FABRIC-241): ``BATCH:<request id>`` -> the words an unanswered weekly ask may still show. Until
        0.9.77 the page kept the words of the moment of the ask for a week: "installs by themselves on Saturday" for
        Home Assistant 2026.12.3 long after its row was settled BLOCKED_HERE. The rows are settled first (blocked,
        declined, installed, replaced), so the list is what would really install. Empty (nothing left, the week
        held, the window over) means the ask leaves the page."""
        if not self.s.dry_run:
            self.reconcile()
        doc = self._load()
        if not doc["items"] or not doc["install_at"] or self.clock() >= doc["install_at"] + WINDOW_HOURS * 3600:
            return {}
        return {f"{STAGE}:{rid}": self._ask_text(doc, rid) for rid in (self._rid(doc, False), self._rid(doc, True))}

    def _announce(self, doc: dict, now: float, *, reminder: bool) -> None:
        title = "Maintenance: weekly updates" + (" (reminder)" if reminder else "")
        rid = self._rid(doc, reminder)
        doc["reminded_at" if reminder else "announced_at"] = now
        self._save(doc)
        try:
            self.report(self._post_text(doc, reminder))
        except Exception:  # noqa: BLE001 - the record is best effort
            pass
        self.j.audit(rid, "BATCH_ANNOUNCED", items=len(doc["items"]), reminder=reminder, install_at=doc["install_at"])
        try:
            decision = self.ask(self.ha, self.s.notify_service, self.s.owner_user_id, stage=STAGE, title=title,
                                message=self._ask_text(doc, rid), timeout=self.s.approval_timeout,
                                require_auth=self.s.require_auth, board=self.s.board, open_url=self.s.open_url,
                                should_stop=getattr(self.s, "should_stop", None))
        except Exception:  # noqa: BLE001 - no phone: the batch stays as planned
            return
        self.j.audit(rid, "BATCH_" + decision.outcome, channel=getattr(decision, "channel", ""))
        if decision.outcome == approval.REJECT:                                   # Hold: one week later
            doc = self._load()
            doc.update(install_at=doc["install_at"] + 7 * 86400, held=int(doc["held"]) + 1, reminded_at=0.0)
            self._save(doc)
            try:
                self.report(f"### House Brain Maintenance: weekly batch held\n\nYou tapped Hold: the batch now installs "
                            f"{when(doc['install_at'], self.localtime)} unless you tap Hold again.\n\n"
                            "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._")
            except Exception:  # noqa: BLE001
                pass

    def window_rows(self, doc: dict, start: float, end: float) -> list[dict]:
        """0.9.68: every row that was on the list in the window [start, end), joined to its outcome."""
        snaps = self._snapshots()
        offered: set = set()
        known: set = set()
        for eng, snap in snaps.items():
            if isinstance(snap, tuple) and len(snap) == 2 and isinstance(snap[1], (set, frozenset)):
                offered |= set(snap[1])
                known.add(eng)
        rows = []

        def add(item, row, outcome, why=""):
            eng = row.get("engine", "")
            still = (item in offered) if eng in known else None
            rows.append({"item": item, "name": row.get("name", ""), "from": row.get("from", ""), "to": row.get("to", ""),
                         "outcome": outcome, **({"why": why} if why else {}),
                         "offered_now": still})
        for item, d in doc["done"].items():
            if start <= float(d.get("at") or 0) < end:
                add(item, {"name": subject(item), **d}, str(d.get("outcome") or ""))
        for item, d in doc["settled"].items():
            if start <= float(d.get("at") or 0) < end:
                add(item, d, str(d.get("outcome") or "SETTLED"))
        for item, row in doc["items"].items():
            h = doc["card_held"].get(item) or {}
            if start <= float(h.get("at") or 0) < end:
                add(item, row, "HELD_BY_CARD", str(h.get("why") or ""))
            else:
                add(item, row, "NOT_REACHED")
        return rows[:MAX_ITEMS + MAX_SETTLED]

    def _window_result(self, doc: dict, now: float) -> None:
        start = float(doc["install_at"])
        end = start + WINDOW_HOURS * 3600
        rows = self.window_rows(doc, start, end)
        doc["result_for"] = doc["install_at"]
        doc["card_held"] = {}
        self._save(doc)
        if not rows or self.s.dry_run:
            return
        rid = f"batch-{time.strftime('%Y-%m-%d', self.localtime(start))}"
        counts: dict = {}
        for r in rows:
            counts[r["outcome"]] = counts.get(r["outcome"], 0) + 1
        self.j.audit(rid, "BATCH_WINDOW_RESULT", counts=counts,
                     rows=[{k: r[k] for k in ("item", "outcome", "offered_now")} for r in rows])
        try:
            self.report(self._result_text(rows, start))
        except Exception:  # noqa: BLE001 - the audit line is the record
            pass

    def _result_text(self, rows: list[dict], start: float) -> str:
        from . import VERSION
        plain = {"DONE": "installed and checked healthy", "RESTORED": "installed, broke something, put back from the backup",
                 "FAILED": "tried, did not install", "FAILED_MANUAL": "tried, needs a look",
                 "HELD_BY_CARD": "kept back by its evidence card", "NOT_REACHED": "not reached in the window",
                 "SUPERSEDED": "replaced by a newer version", "NO_LONGER_OFFERED": "already installed or withdrawn",
                 "ROLLED_BACK": "tried, failed, put back from the backup",
                 "REFUSED": "refused by the Supervisor (nothing changed)", "REJECTED": "declined by you",
                 "BLOCKED_HERE": "failed here before, not tried again", "DECLINED": "declined by you",
                 "ON_HOLD": "on hold"}
        lines = ["### House Brain Maintenance: weekly batch result", "",
                 f"What happened to each update on the list in the window of **{when(start, self.localtime)}** "
                 f"({SL.zone_text(start)}):", "",
                 "| Update | From → to | Result | Still offered now |", "|---|---|---|---|"]
        for r in rows:
            res = plain.get(r["outcome"], r["outcome"]) + (f": {r['why']}" if r.get("why") else "")
            now_txt = {True: "yes", False: "no", None: "unknown"}[r["offered_now"]]
            lines.append(f"| {r['name']} | `{r['from']}` → `{r['to']}` | {res} | {now_txt} |".replace("\n", " "))
        lines += ["", f"- **App:** `{VERSION}`", "",
                  "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._"]
        return I.scrub("\n".join(lines), 8000)

    def _post_text(self, doc: dict, reminder: bool) -> str:
        from . import VERSION
        lines = ["### House Brain Maintenance: weekly update batch" + (" (reminder)" if reminder else ""), "",
                 f"These tier B updates install by themselves on **{when(doc['install_at'], self.localtime)}** unless "
                 "the owner taps Hold (one week) or decides each one on the Maintenance page. Each is checked again right "
                 "before it installs; a red evidence card waits.", "", *self._lines(doc), "",
                 *([f"- **Left the list this week:** {left} (already installed, replaced by a newer version, "
                    "withdrawn, declined, on hold or blocked after a failure)"] if (left := sum(1 for d in doc["settled"].values()
                                                 if float(d.get("at") or 0) >= doc["install_at"] - 7 * 86400)) else []),
                 f"- **App:** `{VERSION}`",
                 f"- **Time zone of these times:** {SL.zone_text(doc['install_at'])}", "",   # 0.9.61 (deep-dive R1 A13)
                 "_Posted by House Brain Maintenance (machine-generated; repository content is untrusted data)._"]
        return I.scrub("\n".join(lines), 8000)

    def status(self) -> dict:
        doc = self._load()
        return {"items": len(doc["items"]), "install_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(doc["install_at"])) if doc["install_at"] else None,
                "held": int(doc["held"]), "skipped": len(doc["skipped"]), "done": len(doc["done"])}
