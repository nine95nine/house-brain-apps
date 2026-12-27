"""Tap-to-open approval page served through Home Assistant ingress.

Tapping the push opens this page inside the Home Assistant app; the owner then
taps Approve or Reject. Rules (all must hold for a decision to count):

* the TCP peer is the Supervisor ingress proxy (172.30.32.2);
* the Supervisor-inserted ``X-Remote-User-Id`` equals the owner's user id
  (Supervisor strips any client-supplied copy of this header);
* the form carries the current single-use nonce and the request is a POST;
* the pending request has not expired or already been decided.

The page never approves on open: an accidental tap on the push is harmless.
It has no other routes and serves no files.

0.3.0: the page also shows the **Recovery Report** card (latest outages, likely cause, checklist).
Its only action, "Got it", follows the same rules (ingress peer, owner user id, single-use code,
POST to ``/recovery/ack``) and only marks the reports read.

0.7.2 (owner-approved 2026-10-08): the page lists the updates waiting for a re-ask, each with **Ask me again**
(POST ``/reask``). Same rules: ingress peer, the owner's user id, POST only, the current single-use code. Pressing
it approves nothing: it only queues that update for an immediate re-ask on the next poll, through exactly the same
path as ``ASK_UPDATE_NOW`` (every refusal applies). One queued request at a time; it lapses after one hour.
"""
from __future__ import annotations

import html
import re
import secrets
import threading
import time
import urllib.parse
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import ghpage
from .recovery import DETECTOR_SILENT, DETECTOR_UNKNOWN

INGRESS_PEER = "172.30.32.2"
MAX_BODY = 2048
RE_INGRESS_PATH = re.compile(r"/api/hassio_ingress/[A-Za-z0-9_\-]{1,200}")


@dataclass
class Pending:
    stage: str
    nonce: str
    title: str
    message: str
    owner_user_id: str
    deadline: float
    decision: str | None = None
    decided_by: str | None = None


class ApprovalBoard:
    """Thread-safe holder of the single pending approval."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._pending: Pending | None = None
        self._last: str = ""

    def open(self, pending: Pending) -> None:
        with self._lock:
            self._pending = pending

    def close(self) -> None:
        with self._lock:
            if self._pending is not None:
                self._last = f"{self._pending.stage}: {self._pending.decision or 'no answer'}"
            self._pending = None

    def snapshot(self) -> tuple[Pending | None, str]:
        with self._lock:
            return self._pending, self._last

    def decision(self, nonce: str) -> str | None:
        with self._lock:
            if self._pending is not None and self._pending.nonce == nonce:
                return self._pending.decision
            return None

    def decide(self, nonce: str, user_id: str, choice: str) -> int:
        """Return an HTTP status: 200 accepted, else the refusal reason."""
        with self._lock:
            p = self._pending
            if p is None or p.decision is not None:
                return 409
            if not nonce or nonce != p.nonce:
                return 409
            if time.monotonic() > p.deadline:
                return 410
            if user_id != p.owner_user_id:
                return 403
            if choice not in ("approve", "reject"):
                return 400
            p.decision = choice
            p.decided_by = user_id
            return 200


REASK_TTL = 3600.0                   # 0.7.2: a queued "Ask me again" lapses after one hour
MAX_WAITING = 10


class ReaskQueue:
    """0.7.2 "Ask me again": the waiting updates the page shows and at most one queued owner request.

    ``owner`` returns the owner's Home Assistant user id (None/"" while unknown: nobody may queue)."""

    def __init__(self, owner, clock=time.time) -> None:
        self._owner = owner
        self._clock = clock
        self._lock = threading.Lock()
        self._waiting: list[dict] = []
        self._queued: dict | None = None
        self.nonce = secrets.token_hex(12)

    def set_waiting(self, items: list[dict]) -> None:
        with self._lock:
            self._waiting = [dict(i) for i in items[:MAX_WAITING]]

    def snapshot(self) -> tuple[list[dict], dict | None, str]:
        with self._lock:
            queued = self._queued if self._queued and self._clock() < self._queued["expires"] else None
            return [dict(i) for i in self._waiting], (dict(queued) if queued else None), self.nonce

    def request(self, nonce: str, user_id: str, kind: str, slug: str, version: str) -> int:
        """Called from the page thread. 200 queued; 403 not the owner; 409 stale code; 429 one is already
        queued; 404 not an update that is waiting."""
        try:
            owner = self._owner() or ""
        except Exception:  # noqa: BLE001 - unknown owner: nobody may queue
            owner = ""
        if not owner or not user_id or not secrets.compare_digest(user_id, owner):
            return 403
        with self._lock:
            if not nonce or not secrets.compare_digest(nonce, self.nonce):
                return 409
            now = self._clock()
            if self._queued is not None and now < self._queued["expires"]:
                return 429
            match = next((i for i in self._waiting if i["kind"] == kind and i["version"] == version
                          and (i.get("slug") or "") == slug), None)
            if match is None:
                return 404
            self.nonce = secrets.token_hex(12)          # single use
            self._queued = {"kind": kind, "slug": slug or None, "version": version, "queued_at": now,
                            "expires": now + REASK_TTL}
            return 200

    def take(self) -> tuple[dict | None, bool]:
        """Called by the poll loop: (the queued request or None, whether one lapsed unused)."""
        with self._lock:
            item, self._queued = self._queued, None
        if item is None:
            return None, False
        if self._clock() >= item["expires"]:
            return None, True
        return item, False


def render_waiting(items: list[dict], queued: dict | None, nonce: str, action: str) -> str:
    """0.7.2: the updates waiting for a re-ask, each with "Ask me again" (owner only; approves nothing)."""
    if not items:
        return ""
    e = html.escape
    label = {"core": "Home Assistant Core", "os": "Home Assistant OS"}
    out = ['<h2>Updates waiting</h2><p class="m">Ask me again sends the approval to your phone on the next check. '
           "It approves nothing; Reject stays final.</p><ul>"]
    for i in items:
        name = label.get(i["kind"], i.get("slug") or "App")
        when = ("review posted; the phone asks at " if i["state"] == "waiting_review_lead"
                else "not answered; asks again at ") + i["next_reask_at"]
        out.append(f"<li>{e(name)} {e(i['version'])} ({e(when)})"
                   f'<form method="post" action="{e(action)}"><input type="hidden" name="nonce" value="{e(nonce)}">'
                   f'<input type="hidden" name="kind" value="{e(i["kind"])}">'
                   f'<input type="hidden" name="slug" value="{e(i.get("slug") or "")}">'
                   f'<input type="hidden" name="version" value="{e(i["version"])}">'
                   '<button class="a" name="choice" value="reask">Ask me again</button></form></li>')
    out.append("</ul>")
    if queued:
        out.append(f'<p class="m">Queued: {e(label.get(queued["kind"], queued.get("slug") or "App"))} '
                   f'{e(queued["version"])} is asked on the next check.</p>')
    return "".join(out)


STAGE_LABEL = {"UPDATE": "Update", "SYSTEM": "Home Assistant update", "OSBOOT": "OS restart", "OSBACK": "OS rollback",
               "PIFW": "Pi firmware", "FIX": "Fix", "AFTER": "After an update", "MIGRATE": "Deployer",
               "KEYS": "Broker keys", "JOB": "Request", "STAGE": "App install", "SCOUTMOVE": "Scout to the store",
               "UNRETIRE": "Retired device", "COREBACK": "Home Assistant: keep or restore",
               "BATCH": "Weekly updates"}                                                   # 0.9.78
# 0.9.77: stages whose two answers are not "install" and "never again": (approve, decline) button, then what each does
CHOICE_WORDS = {"COREBACK": (("Restore", "Keep running"),
                             ("The restore starts within seconds. Home Assistant is off until it ends. Do not unplug the Pi.",
                              "Home Assistant keeps running. Nothing is restored."))}


def render_inbox(items: list[dict], nonce: str, action: str) -> str:
    """0.9.0 "Needs your decision": every missed ask and waiting update, with the AI recommendation and Approve /
    Decline (each opens a confirm screen; nothing is decided by one tap)."""
    if not items:
        return ""
    e = html.escape
    out = ['<h2>Needs your decision</h2><p class="m">Approve or Decline here; you confirm on the next screen, then '
           "it runs at once with its usual safety steps (backup, health watch, restore). Decline is final for that "
           "version, like Reject.</p>"]
    for i in items:
        tag = "missed" if i.get("missed") else "waiting"
        head = f"{STAGE_LABEL.get(i.get('stage'), i.get('stage'))} ({tag}): {i.get('title', '')}"
        ai = ""
        if i.get("ai"):
            link = f' <a href="{e(i["ai_url"])}" target="_blank" rel="noopener">review</a>' if i.get("ai_url") else ""
            warn = ' style="color:#ff8a80"' if i.get("ai_verdict") in ("HOLD", "DECLINE") else ""
            ai = f'<p class="m"{warn}>{e(i["ai"])}{link}</p>'
        out.append(f'<div class="card"><b>{e(head)}</b><pre>{e(i.get("detail", ""))}</pre>{ai}')
        if i.get("decision"):
            out.append(f'<p><b>Decided: {e(i["decision"])}</b> — it runs on the next check (seconds).</p></div>')
            continue
        if i.get("stage") == "BATCH":               # 0.9.78: no answer is needed, and no AI can file it again
            out.append('<p class="m">Nothing to do: no answer means as planned. To change one of them, use its own '
                       "buttons in this list.</p></div>")
            continue
        if not i.get("resumable"):
            out.append('<p class="m">This one-time request cannot be resumed here; ask the AI to file it again.</p>'
                       "</div>")
            continue
        yes, no = CHOICE_WORDS.get(i.get("stage"), (("Approve", "Decline"),))[0]
        out.append(f'<form method="post" action="{e(action)}"><input type="hidden" name="nonce" value="{e(nonce)}">'
                   f'<input type="hidden" name="key" value="{e(i["key"])}">'
                   f'<button class="a" name="choice" value="approve">{yes}…</button>'
                   f'<button class="r" name="choice" value="reject">{no}…</button></form></div>')
    return "".join(out)


def render_confirm(item: dict, choice: str, code: str, action: str) -> str:
    e = html.escape
    (yes, no), (starts, stays) = CHOICE_WORDS.get(item.get("stage"), (
        ("Approve", "Decline"), ("It starts within seconds with its usual safety steps.",
                                 "This version is not offered again.")))
    verb = yes if choice == "approve" else no
    warn = ""
    if choice == "approve" and item.get("ai_verdict") in ("HOLD", "DECLINE"):
        warn = f'<p style="color:#ff8a80"><b>The AI recommends {e(item["ai_verdict"].lower())}:</b> {e(item.get("ai", ""))}</p>'
    body = (f"<h1>{verb}?</h1><p><b>{e(item.get('title', ''))}</b></p><pre>{e(item.get('detail', ''))}</pre>{warn}"
            + f'<p class="m">{starts if choice == "approve" else stays}</p>'
            + f'<form method="post" action="{e(action)}"><input type="hidden" name="code" value="{e(code)}">'
            + f'<button class="{"a" if choice == "approve" else "r"}" name="go" value="1">Yes, {verb.lower()}</button>'
            + "</form><p class=\"m\">Changed your mind? Just go back; nothing happens.</p>")
    return PAGE.format(body=body)


PAGE = """<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>House Brain Maintenance</title><style>
body{{font-family:-apple-system,system-ui,sans-serif;margin:0;padding:16px;background:#111;color:#eee}}
h1{{font-size:20px}} pre{{white-space:pre-wrap;background:#1d1d1d;padding:12px;border-radius:8px;font-size:14px}}
button{{width:100%;padding:18px;margin:8px 0;font-size:20px;border:0;border-radius:12px}}
.a{{background:#2e7d32;color:#fff}} .r{{background:#8e2424;color:#fff}} .m{{color:#aaa;font-size:14px}}
.card{{background:#1a1a1a;border-radius:12px;padding:12px;margin:12px 0}} a{{color:#8ab4f8}}
.msg{{background:#1a1a1a;border-radius:12px;padding:4px 12px;margin:12px 0;border-left:4px solid #555}}
.msg.critical{{border-left-color:#c62828}} .msg.warning{{border-left-color:#f9a825}}
</style></head><body>{body}</body></html>"""


STATUS_TEXT = {"RECOVERED": "✅ back", "PENDING": "⏳ waiting", "ATTENTION": "⚠️ needs you",
               "NOT_OBSERVED": "– not seen",
               DETECTOR_SILENT: "⚠️ a detector is not reporting (not an alarm); the smoke/CO message names it",
               DETECTOR_UNKNOWN: "– no answer yet about whether every detector reports"}   # 0.9.78 (MB-HOME-44)


def _when(ts: float) -> str:
    lt = time.localtime(ts)
    return f"{time.strftime('%a %b %d', lt)} {lt.tm_hour % 12 or 12}:{lt.tm_min:02d} {'am' if lt.tm_hour < 12 else 'pm'}"


MESH_IDS = {"MESH_ZHA": "zha", "MESH_ZWAVE": "zwave_js", "MESH_MATTER": "matter"}


def _mesh_note(inc: dict, check_id: str) -> str:
    """0.5.2: "after 84 s" or "3 still unavailable (1 before the restart)" for a mesh check."""
    r = ((inc.get("mesh") or {}).get("res") or {}).get(MESH_IDS.get(check_id, ""))
    if not r:
        return ""
    if r.get("seconds") is not None:
        return f" (after {r['seconds']} s)"
    return f" ({r.get('unavailable')} still unavailable, {r.get('baseline')} before the restart)"


def render_ledger(view: dict | None) -> str:
    """0.5.2: restart ledger (30/90-day counts by class, mean time between unplanned failures, feed text)."""
    if not view:
        return ""
    e = html.escape

    def counts(d: dict) -> str:
        return ", ".join(f"{k} {v}" for k, v in d.items()) or "none"
    mtbf = (f"{view['mtbf_unplanned_days']} days" if view.get("mtbf_unplanned_days") is not None
            else f"no unplanned failure in {view.get('observed_days')} days")
    return (f'<p class="m"><b>Restarts</b> 30 d: {e(counts(view.get("restarts_30d") or {}))}; '
            f'90 d: {e(counts(view.get("restarts_90d") or {}))}. Mean time between unplanned failures: '
            f'{e(mtbf)}.</p><details><summary>Stability ledger text (#152 / #163)</summary><pre>'
            f'{e(view.get("feed") or "")}</pre></details>')


def render_recovery(incidents: list[dict], nonce: str, action: str, labels: dict[str, str],
                    ledger: dict | None = None) -> str:
    """The Recovery Report card: latest incident in full, then one line per earlier incident."""
    if not incidents:
        return '<h2>Recovery Report</h2><p class="m">No outages recorded yet.</p>' + render_ledger(ledger)
    e = html.escape
    inc = incidents[0]
    mins = max(1, int(round((inc["end"] - inc["start"]) / 60)))
    tag = inc.get("tag")
    tag_text = (f"<br>{e(tag)}" + (f" (Deployer request {e(inc['request_id'])})" if inc.get("request_id") else "")
                if tag else "")
    out = [f"<h2>Recovery Report</h2><p><b>{e(inc['cause'])}</b> ({e(inc['confidence'])} confidence)<br>"
           f"{e(_when(inc['start']))} → {e(_when(inc['end']))} ({mins} min){tag_text}</p>"]
    if inc.get("evidence"):
        out.append("<ul>" + "".join(f"<li>{e(x)}</li>" for x in inc["evidence"]) + "</ul>")
    checks = inc.get("checks") or {}
    if checks:
        out.append("<p><b>Checklist</b></p><ul>" + "".join(
            f"<li>{e(labels.get(k, k))}: {e(STATUS_TEXT.get(v, v))}{e(_mesh_note(inc, k))}</li>"
            for k, v in checks.items()) + "</ul>")
    if inc.get("steps"):
        out.append("<p><b>What to do</b></p><ol>" + "".join(f"<li>{e(s)}</li>" for s in inc["steps"]) + "</ol>")
    if inc.get("log_lines"):
        out.append("<details><summary>Log lines from before</summary><pre>"
                   + e("\n".join(inc["log_lines"])) + "</pre></details>")
    if not all(i.get("acked") for i in incidents):
        out.append(f'<form method="post" action="{e(action)}"><input type="hidden" name="nonce" value="{e(nonce)}">'
                   '<button class="a" name="choice" value="ack">Got it</button></form>')
    if len(incidents) > 1:
        out.append('<p class="m">Earlier:</p><ul class="m">' + "".join(
            f"<li>{e(_when(i['start']))}: {e(i['cause'])} "
            f"({max(1, int(round((i['end'] - i['start']) / 60)))} min)"
            + (f" {e(i['tag'])}" if i.get("tag") else "") + "</li>" for i in incidents[1:]) + "</ul>")
    out.append(render_ledger(ledger))
    return "".join(out)


MESSAGES_SHOWN = 60
STATE_TEXT = {"open": "open", "handled": "handled by you", "resolved": "resolved", "info": "for your information",
              "gone": "no longer reported (not confirmed fixed)"}       # 0.9.76 MB-FABRIC-156: left without a fix


RE_MSG_ID = re.compile(r"[a-f0-9]{12}")
VERDICT_STYLE = {"FIX_NOW": "#81c784", "OWNER_ACTION": "#ffb74d", "WATCH": "#aaa", "IGNORE": "#aaa"}


def _gh(url) -> bool:
    return isinstance(url, str) and url.startswith("https://github.com/")


def _ai_block(review: dict | None) -> str:
    """0.9.23: the AI review of a problem: the verdict in words, its summary, its numbered steps, the full review."""
    if not review:
        return ""
    e = html.escape
    color = VERDICT_STYLE.get(review.get("verdict"), "#aaa")
    who = ("Rule" if review.get("source") == "rule" else                                   # 0.9.41
           "Free-model review (lockout mode)" if review.get("free") else "AI review")      # 0.9.29
    out = [f'<p><b>{who}:</b> <span style="color:{color}">{e(str(review.get("words", "")))}</span>'
           + (f": {e(str(review['summary']))}" if review.get("summary") else "") + "</p>"]
    steps = [s for s in review.get("steps") or [] if isinstance(s, str) and s]
    if steps:
        out.append("<p><b>The AI's steps:</b></p><ol>" + "".join(f"<li>{e(s)}</li>" for s in steps[:6]) + "</ol>")
    if _gh(review.get("url")):
        out.append(f'<p class="m"><a href="{e(review["url"])}" target="_blank" rel="noopener">Full AI review</a></p>')
    return "".join(out)


def _fix_block(row: dict | None, fix_nonce: str, fix_action: str, verdict: str) -> str:
    """0.9.23 "Fix it": the existing two-step Approve (confirm screen, then it runs through the normal fix path)."""
    if not row:
        return ""
    e = html.escape
    label = str(row.get("label") or row.get("title") or "Fix")
    if row.get("decision"):
        word = {"approve": "approved", "reject": "declined"}.get(str(row["decision"]), str(row["decision"]))
        return f'<p><b>Fix {e(word)}</b> ({e(label)}); it runs on the next check (seconds).</p>'
    rec = '<p style="color:#81c784">The AI recommends this fix.</p>' if verdict == "FIX_NOW" else ""
    return (f'{rec}<form method="post" action="{e(fix_action)}"><input type="hidden" name="nonce" value="{e(fix_nonce)}">'
            f'<input type="hidden" name="key" value="{e(str(row.get("key", "")))}">'
            f'<button class="a" name="choice" value="approve">Fix it: {e(label)}…</button></form>')


def render_messages(items: list[dict], nonce: str, action: str, base: str, show: str = "all", *,
                    review=None, fixes: dict | None = None, fix_nonce: str = "", fix_action: str = "",
                    focus: str = "") -> str:
    """0.9.18 Messages: every push this App sent, newest first, with who does what. "I've handled this" only marks
    the message; it never switches anything. 0.9.23: each problem shows its AI review (verdict, steps, link), a
    problem with a built-in fix has "Fix it" (the usual confirm step; the owner's tap is the approval), summaries
    link the problems they name, and ``?msg=<id>`` shows that message first."""
    e = html.escape
    fixes = fixes or {}
    every = list(items)
    if show == "open":
        items = [m for m in items if m.get("state") == "open"]
    if RE_MSG_ID.fullmatch(focus or ""):
        first = [m for m in every if m.get("id") == focus]
        items = first + [m for m in items if m.get("id") != focus]
    anchor = {}                                       # problem key -> its newest message (summaries link to it)
    for m in every:
        if m.get("key") and m["key"] not in anchor:
            anchor[m["key"]] = m
    links = (f'<a href="{e(base)}/?show=open">Open only</a> · <a href="{e(base)}/">All</a>')
    if not items:
        return f'<h2 id="messages">Messages</h2><p class="m">{links}</p><p class="m">No messages.</p>'
    out = [f'<h2 id="messages">Messages</h2><p class="m">{links} · newest first, kept 90 days</p>']
    for m in items[:MESSAGES_SHOWN]:
        state = str(m.get("state") or "info")
        when = _when(float(m.get("at") or 0))
        sev = str(m.get("severity") or "info")
        known = (" · known, left alone until " + time.strftime("%Y-%m-%d", time.localtime(float(m["known_until"])))
                 if isinstance(m.get("known_until"), (int, float)) else "")              # 0.9.64
        out.append(f'<div id="msg-{e(str(m.get("id", "")))}" class="msg {e(sev)}"><p><b>{e(str(m.get("title", "")))}'
                   f'</b><br><span class="m">{e(when)} · {e(STATE_TEXT.get(state, state))}{e(known)}</span></p>')
        if m.get("happened"):
            out.append(f"<p>{e(str(m['happened']))}</p>")
        for d in m.get("detail") or []:
            out.append(f'<p class="m">{e(str(d))}</p>')
        if m.get("done"):
            out.append(f"<p><b>Already done:</b> {e(str(m['done']))}</p>")
        todo = m.get("todo") or []
        if todo:
            out.append("<p><b>What you need to do:</b></p><ol>" + "".join(f"<li>{e(str(s))}</li>" for s in todo)
                       + "</ol>")
        elif m.get("key") or m.get("done"):
            out.append("<p><b>What you need to do:</b> nothing; this is for your information.</p>")
        if m.get("if_ignored"):
            out.append(f"<p><b>If you do nothing:</b> {e(str(m['if_ignored']))}</p>")
        refs = [anchor[k] for k in m.get("refs") or [] if k in anchor and anchor[k].get("id") != m.get("id")]
        if refs:                                      # 0.9.23: each problem a summary names, one tap away
            out.append("<p><b>The problems:</b></p><ul>" + "".join(
                f'<li><a href="#msg-{e(str(r.get("id", "")))}">{e(str(r.get("title", "")))}</a>'
                f' <span class="m">({e(STATE_TEXT.get(str(r.get("state")), str(r.get("state"))))})</span></li>'
                for r in refs) + "</ul>")
        if isinstance(m.get("link"), str) and m["link"].startswith("https://"):
            label = "The report on GitHub" if _gh(m["link"]) else "More"
            out.append(f'<p class="m"><a href="{e(m["link"])}" target="_blank" rel="noopener">{label}</a></p>')
        review_doc = None
        if m.get("key") and callable(review):
            try:
                review_doc = review(m["key"])
            except Exception:  # noqa: BLE001 - the message shows without its review
                review_doc = None
            out.append(_ai_block(review_doc))
        if m.get("fix_result"):
            out.append(f"<p><b>Fix result:</b> {e(str(m['fix_result']))}</p>")
        if state == "open" and m.get("key"):
            out.append(_fix_block(fixes.get(f"fix-{m['key']}"[:80]), fix_nonce, fix_action,
                                  (review_doc or {}).get("verdict", "")))
        if state in ("open", "info") and m.get("key"):
            out.append(f'<form method="post" action="{e(action)}"><input type="hidden" name="nonce" value="{e(nonce)}">'
                       f'<input type="hidden" name="id" value="{e(str(m.get("id", "")))}">'
                       '<button class="a" name="choice" value="handled">I\'ve handled this</button>'
                       + ('<button class="a" name="choice" value="known">Known, leave it (30 days)</button>'
                          if state == "open" and sev != "critical" and not known else "")     # 0.9.64
                       + '</form>')
        out.append("</div>")
    if len(items) > MESSAGES_SHOWN:
        out.append(f'<p class="m">and {len(items) - MESSAGES_SHOWN} older ones (kept, not shown).</p>')
    return "".join(out)


def render(pending: Pending | None, last: str, action: str, note: str = "", extra: str = "") -> str:
    if pending is None or pending.decision is not None:
        body = "<h1>House Brain Maintenance</h1><p>Nothing is waiting for your approval.</p>"
        if note:
            body += f"<p><b>{html.escape(note)}</b></p>"
        if last:
            body += f'<p class="m">Last: {html.escape(last)}</p>'
        return PAGE.format(body=body + extra)
    left = max(0, int(pending.deadline - time.monotonic()))
    body = (
        f"<h1>{html.escape(pending.title)}</h1>"
        f"<pre>{html.escape(pending.message)}</pre>"
        f'<p class="m">Expires in {left // 60} min {left % 60} s. No answer = Reject.</p>'
        f'<form method="post" action="{html.escape(action)}">'
        f'<input type="hidden" name="nonce" value="{html.escape(pending.nonce)}">'
        '<button class="a" name="choice" value="approve">Approve</button>'
        '<button class="r" name="choice" value="reject">Reject</button></form>'
    )
    return PAGE.format(body=body + extra)


def make_handler(board: ApprovalBoard, allowed_peer: str, recovery=None, connector=None, reask=None, inbox=None,
                 leak=None, messages=None):
    class Handler(BaseHTTPRequestHandler):
        server_version = "hbm"
        sys_version = ""

        def log_message(self, *args):  # noqa: D401 - no request logging (no secrets, no noise)
            return

        def _send(self, status: int, text: str) -> None:
            data = text.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "SAMEORIGIN")
            # R2: no page here posts to github.com any more (Connect opens the hand-off address in a new window).
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
            self.end_headers()
            self.wfile.write(data)

        def _peer_ok(self) -> bool:
            return self.client_address[0] == allowed_peer

        def _base(self) -> str:
            base = self.headers.get("X-Ingress-Path", "")
            return base if RE_INGRESS_PATH.fullmatch(base) else ""

        def _action(self) -> str:
            return f"{self._base()}/decide"

        def _waiting(self) -> str:
            if inbox is not None:                       # 0.9.0: decide here instead of "Ask me again"
                return render_inbox(inbox.items(), inbox.nonce, f"{self._base()}/inbox/confirm")
            if reask is None:
                return ""
            items, queued, nonce = reask.snapshot()
            return render_waiting(items, queued, nonce, f"{self._base()}/reask")

        def _messages(self) -> str:
            if messages is None:
                return ""
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            show = "open" if (query.get("show") or [""])[0] == "open" else "all"
            fixes = {}
            if inbox is not None and callable(getattr(messages, "fixes", None)):
                try:
                    fixes = messages.fixes()
                except Exception:  # noqa: BLE001 - the page shows without "Fix it"
                    fixes = {}
            return render_messages(messages.items(), messages.nonce, f"{self._base()}/messages/handled",
                                   self._base(), show, review=getattr(messages, "review", None), fixes=fixes,
                                   fix_nonce=inbox.nonce if inbox is not None else "",
                                   fix_action=f"{self._base()}/inbox/confirm",
                                   focus=(query.get("msg") or [""])[0])

        def _extra(self) -> str:
            waiting = self._waiting() + self._messages()
            if recovery is None:
                return waiting
            from .recovery import CHECK_LABELS
            incidents, nonce = recovery.snapshot()
            ledger = recovery.ledger_view() if hasattr(recovery, "ledger_view") else None
            return waiting + render_recovery(incidents, nonce, f"{self._base()}/recovery/ack", CHECK_LABELS, ledger)

        def _github_line(self, base: str) -> str:
            if connector is None:
                return ""
            return (f'<p class="m"><a href="{html.escape(base)}/github">GitHub connection</a>: '
                    f"{html.escape(connector.status_line())}</p>")

        def _leak_line(self) -> str:
            if leak is None:
                return ""
            return f'<p class="m"><a href="{html.escape(self._base())}/leak">Suspected leak?</a></p>'

        def _leak_page(self, status: int, note: str = "") -> None:
            self._send(status, PAGE.format(body=leak.render(f"{self._base()}/leak", note)))

        def _github_page(self, status: int, note: str = "") -> None:
            body = connector.render(self.headers.get("X-Remote-User-Id", ""), self.headers.get("X-Ingress-Path", ""),
                                    self.headers.get("X-Forwarded-Host", ""),
                                    self.headers.get("X-Forwarded-Proto", ""), note)
            self._send(status, PAGE.format(body=body))

        def _github_get(self, route: str) -> bool:
            """GET /github (Credential Autopilot). R2: GitHub returns to the hand-off address, not here."""
            if connector is None or route != "/github":
                return False
            self._github_page(200)
            return True

        def _github_post(self, route: str) -> bool:
            if connector is None or route not in ("/github/upload", "/github/forget"):
                return False
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            limit = ghpage.MAX_UPLOAD if route == "/github/upload" else MAX_BODY
            if not 0 < length <= limit:
                self._send(413, "bad request size")
                return True
            raw = self.rfile.read(length)
            user = self.headers.get("X-Remote-User-Id", "")
            if route == "/github/upload":
                status, note = connector.upload(self.headers.get("Content-Type") or "", raw, user,
                                                lookup_bearer=connector.auth.pat)
            else:
                if not (self.headers.get("Content-Type") or "").startswith("application/x-www-form-urlencoded"):
                    self._send(415, "unsupported")
                    return True
                status, note = connector.forget(urllib.parse.parse_qs(raw.decode("utf-8", "replace")), user)
            self._github_page(status, note)
            return True

        def do_GET(self):  # noqa: N802
            if not self._peer_ok():
                return self._send(403, "forbidden")
            route = urllib.parse.urlsplit(self.path).path
            if self._github_get(route):
                return None
            if route == "/reask":
                return self._send(405, "method not allowed")   # 0.7.2: Ask me again is POST only
            if route == "/leak" and leak is not None:          # 0.9.13: Suspected leak?
                return self._leak_page(200)
            if route not in ("/", ""):
                return self._send(404, "not found")
            pending, last = board.snapshot()
            self._send(200, render(pending, last, self._action(),
                                   extra=self._extra() + self._github_line(self._base()) + self._leak_line()))

        def do_POST(self):  # noqa: N802
            if not self._peer_ok():
                return self._send(403, "forbidden")
            route = urllib.parse.urlsplit(self.path).path
            if self._github_post(route):
                return None
            if route not in ("/decide", "/recovery/ack", "/reask", "/inbox/confirm", "/inbox/decide", "/leak",
                             "/messages/handled") \
                    or (route == "/recovery/ack" and recovery is None) or (route == "/reask" and reask is None) \
                    or (route.startswith("/inbox/") and inbox is None) or (route == "/leak" and leak is None) \
                    or (route == "/messages/handled" and messages is None):
                return self._send(404, "not found")
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = -1
            if not 0 < length <= MAX_BODY:
                return self._send(413, "bad request size")
            if not (self.headers.get("Content-Type") or "").startswith("application/x-www-form-urlencoded"):
                return self._send(415, "unsupported")
            form = urllib.parse.parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            nonce = (form.get("nonce") or [""])[0]
            choice = (form.get("choice") or [""])[0]
            user = self.headers.get("X-Remote-User-Id", "")
            inbox_notes = {403: "Only the owner account can decide.", 409: "This button has expired; reload the page.",
                           404: "That item does not need a decision any more; reload the page.", 400: "Unknown choice."}
            if route == "/inbox/confirm":
                status, item, code = inbox.confirm(nonce, user, (form.get("key") or [""])[0], choice)
                if status == 200:
                    return self._send(200, render_confirm(item, choice, code, f"{self._base()}/inbox/decide"))
                pending, last = board.snapshot()
                return self._send(status, render(pending, last, self._action(), inbox_notes.get(status, ""),
                                                 extra=self._extra()))
            if route == "/inbox/decide":
                status, key, chosen = inbox.decide((form.get("code") or [""])[0], user)
                pending, last = board.snapshot()
                words = CHOICE_WORDS.get(str(key).split(":", 1)[0], (
                    (), ("Approved: it starts within seconds.", "Declined: it is not offered again.")))[1]
                note = (dict(zip(("approve", "reject"), words)).get(chosen, "") if status == 200
                        else inbox_notes.get(status, ""))
                return self._send(status, render(pending, last, self._action(), note, extra=self._extra()))
            if route == "/messages/handled":           # 0.9.18: marks the message only, never switches anything
                try:
                    owner_fn = getattr(messages, "owner", None)
                    owner = owner_fn() if callable(owner_fn) else None
                except Exception:  # noqa: BLE001 - unknown owner: nobody may mark
                    owner = None
                msg_id = (form.get("id") or [""])[0]
                status = (messages.request_handled(nonce, user, owner, msg_id) if choice == "handled"
                          else messages.request_known(nonce, user, owner, msg_id) if choice == "known"   # 0.9.64
                          else 400)
                pending, last = board.snapshot()
                notes = {200: ("Known: it leaves the noon summary and the health score for 30 days (back sooner if it "
                               "turns critical)." if choice == "known" else "Marked as handled."),
                         403: "Only the owner account can do this.",
                         409: "This button has expired; reload the page.", 404: "That message is gone; reload.",
                         400: "Unknown choice."}
                return self._send(status, render(pending, last, self._action(), notes.get(status, ""),
                                                 extra=self._extra()))
            if route == "/leak":
                status = leak.request(nonce, user, choice)
                leak_notes = {200: "Started: the house keys change on the next checks, one App at a time.",
                              403: "Only the owner account can do this.",
                              409: "This button has expired; reload the page.",
                              429: "Already started; it begins on the next check.", 400: "Unknown choice."}
                return self._leak_page(status, leak_notes.get(status, ""))
            if route == "/reask":
                status = (reask.request(nonce, user, (form.get("kind") or [""])[0], (form.get("slug") or [""])[0],
                                        (form.get("version") or [""])[0]) if choice == "reask" else 400)
                pending, last = board.snapshot()
                reask_notes = {200: "Queued: your phone is asked again on the next check (approves nothing).",
                               403: "Only the owner account can do this.",
                               409: "This button has expired; reload the page.",
                               429: "One Ask me again is already queued; wait for it.",
                               404: "That update is not waiting any more; reload the page.", 400: "Unknown choice."}
                return self._send(status, render(pending, last, self._action(), reask_notes.get(status, ""),
                                                 extra=self._extra()))
            if route == "/recovery/ack":
                status = recovery.request_ack(nonce, user) if choice == "ack" else 400
                pending, last = board.snapshot()
                ack_notes = {200: "Marked as read.", 403: "Only the owner account can do this.",
                             409: "This button has expired; reload the page.", 400: "Unknown choice."}
                return self._send(status, render(pending, last, self._action(), ack_notes.get(status, ""),
                                                 extra=self._extra()))
            status = board.decide(nonce, user, choice)
            pending, last = board.snapshot()
            notes = {200: f"Recorded: {choice}. You can close this page.",
                     403: "Only the owner account can decide.", 409: "This request is no longer waiting.",
                     410: "This request expired (counted as Reject).", 400: "Unknown choice."}
            self._send(200 if status == 200 else status,
                       render(None if status == 200 else pending, last, self._action(), notes.get(status, ""),
                              extra=self._extra()))

        def do_PUT(self):  # noqa: N802
            self._send(405, "method not allowed")

        do_DELETE = do_PATCH = do_PUT

    return Handler


class IngressServer:
    def __init__(self, board: ApprovalBoard, host: str = "0.0.0.0", port: int = 8099,  # noqa: S104 - ingress
                 allowed_peer: str = INGRESS_PEER, recovery=None, connector=None, reask=None, inbox=None,
                 leak=None, messages=None) -> None:
        self.httpd = ThreadingHTTPServer((host, port), make_handler(board, allowed_peer, recovery, connector, reask,
                                                                    inbox, leak, messages))
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
