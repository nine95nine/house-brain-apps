"""House link (Systems AI 0.3.5; design docs/house-brain/MACBOOK_HOUSE_LINK_R1_2026-11-08.md, owner pop-ups 2026-11-07
"it needs to be integrated", "read and write", 2026-11-08 approval).

One port on the home network for the MacBook research service, off until the owner sets both options:
- ``link_peer``: the MacBook's address. Any other address gets 403 with no body.
- ``link_key``: a long random key, sent as ``Authorization: Bearer <key>`` and compared in constant time.

Routes:
- ``GET /link/v1/state``: the kill switch as Systems AI reads it, Systems AI's own hold, the House Brain App
  states and versions, and open case counts.
- ``GET /link/v1/questions``: open investigations (id, question, problem keys, READ_RESEARCH_ONLY, expiry).
- ``POST /link/v1/answers``: one ``house_brain_research_result.v1`` per request. It is validated strictly (0.3.7: no
  duplicate keys and no unknown fields at any level) and queued;
  the runtime applies it on its own thread as untrusted evidence. It is never a proposal and never an action.
- ``GET /link/v1/health``: Systems AI's own house_brain_app_health.v1 block.
- ``GET /link/v1/readings[?ids=a,b]`` (0.3.6): the privacy-filtered entity snapshot (readings.py), ids only without a query,
  at most 50 entities with one.
- ``POST /link/v1/findings`` (0.3.14, A3b design R1 §4, owner pop-up 2026-11-15 "Approve and merge"): one
  ``house_brain_research_finding.v1`` per request, from the weekly curiosity routine (``cq-<role>-<yyyy>w<ww>``) or the AI
  model watch (``mw-<yyyy>w<ww>``). Validated as strictly as an answer, at most 20 a Phoenix day (separate from the 120
  answers), and kept by findings.py only as reading material for the owner. A finding never reaches a case, an
  investigation, a hypothesis, a suggestion, O&M, Maintenance or the Deployer.

- ``GET /link/v1/cases`` and ``POST /link/v1/repair`` (0.3.15, A6.1): the O&M investigator's two signed routes
  (onm_link.py). Off until the owner also sets ``onm_key``. They are checked by signature, not by ``link_key``.

0.3.43 (MB-FABRIC-25): ``Watch`` remembers the refusals a sender cannot fix by resending and today's answers, for the
family line and the page. (MB-FABRIC-150 A3): a negotiated answer is refused for the shape of a real credential, no
longer for a word such as "bearer" in a title; an evidence block that only trips the word screen is left out and the
plain answer is kept.

While Systems AI is held, questions are empty and answers and findings are refused (409). Nothing here can call a Home Assistant
service, write a state or start, stop or change anything. Control authority stays NONE.
"""
from collections import deque
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import io
import ipaddress
import json
import re
import sqlite3
import threading
import time
import urllib.parse

from . import link_tls, onm_link, research_evidence
from .store import encode

PORT = 8791
MAX_BODY = 64 * 1024
MAX_PENDING = 50
MAX_WORKERS = 8
REQUEST_TIMEOUT = 5
MAX_WIRE_BYTES = MAX_BODY + 16 * 1024
ANSWERS_PER_DAY = 120
MAX_ITEMS = 20
MAX_QUESTIONS = 15
KEY_MIN = 32
RESULT_SCHEMA = 'house_brain_research_result.v1'
RESULT_STATUS = ('ANSWERED', 'NOTHING_FOUND', 'NOT_CHECKED', 'QUESTION_REFUSED')
SOURCE_STATUS = ('OK', 'FAILED', 'SKIPPED')
RE_TASK = re.compile(r'inv-[A-Za-z0-9:_.\-]{1,96}')
RE_CODE = re.compile(r'[A-Za-z0-9:_.\-]{0,64}')
TEXT = {'title': 300, 'source': 40, 'date': 40}
URL_MAX = 500
# 0.3.7 (idea register X1, from Harness R4 wire admission): an answer may carry only these keys, each once.
RESULT_KEYS = frozenset({'schema', 'task', 'role', 'question', 'status', 'items', 'not_checked', 'permission',
                         'authority', 'research_evidence'})
RESULT_REQUIRED = frozenset({'schema', 'task', 'status', 'items', 'permission', 'authority'})
ITEM_KEYS = frozenset({'title', 'url', 'source', 'date', 'untrusted'})
SOURCE_KEYS = frozenset({'source', 'status', 'code'})
# 0.3.14 (A3b design R1 §4): the findings route. Exactly these keys, each once, at every level.
FINDING_SCHEMA = 'house_brain_research_finding.v1'
FINDING_KEYS = frozenset({'schema', 'id', 'role', 'kind', 'question', 'status', 'items', 'not_checked', 'permission',
                          'authority'})
FINDING_ROLES = ('energy', 'cooling', 'water', 'pool', 'house_health', 'systems', 'ai')
KIND_BY_PREFIX = {'cq': 'CURIOSITY', 'mw': 'MODEL_WATCH'}          # id prefix -> kind; they must agree
RESEARCH_STATUS = ('FOUND', 'NOTHING_FOUND', 'NOT_CHECKED', 'QUESTION_REFUSED')
FINDING_MAX_ITEMS = 10
FINDINGS_PER_DAY = 20                                                # a Phoenix day; separate from ANSWERS_PER_DAY
RE_FINDING_ID = re.compile(r'(?:cq-(?P<role>[a-z_]{2,12})|mw)-20[0-9]{2}w(?:0[1-9]|[1-4][0-9]|5[0-3])')
SECURE_MESSAGE_AGE = 4 * 3600
SECURE_CLOCK_SKEW = 30
RE_REVISION = re.compile(r'[0-9a-f]{64}')
PHOENIX_OFFSET_S = 7 * 3600                                          # Arizona keeps UTC-7 all year
# 0.3.43 (A3): the shape of a real token, key or password value, never the bare word.
CREDENTIAL = re.compile(
    r'(?<![A-Za-z0-9])(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|xox[baprs]-[A-Za-z0-9-]{10,}'
    r'|sk-(?=[A-Za-z0-9_-]*[0-9])[A-Za-z0-9_-]{20,}|AKIA[A-Z0-9]{12,}'
    r'|eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}'
    r'|bearer(?:\s|\+|%20|:)+(?=[^\s"]*[0-9])[A-Za-z0-9._~+/=-]{16,})'
    r'|(?:password|passwd|secret|token|api[_-]?key)=[^\s"&]{6,}', re.I)
PARKED_AFTER_S = 900                 # room for the sender's one resend for age and one 5-minute cycle
STORE_FULL_S = 86400                 # a "store full" refusal is shown for a day


def canonical_url(url):
    """0.3.8 (idea register X2): one page, one source. Lower-case host without 'www.', no fragment, no utm_*
    tracking parameters, no trailing slash. Used only to count sources; the stored URL is unchanged."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or '').lower().rstrip('.')
    host = host[4:] if host.startswith('www.') else host
    query = urllib.parse.urlencode([(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
                                    if not k.lower().startswith('utm_')])
    return host, f"{host}{parts.path.rstrip('/') or '/'}" + (f'?{query}' if query else '')


def independence(items):
    """(distinct sources, distinct sites, duplicates collapsed) for validated items. A site is the host: two pages
    on one site corroborate each other less than two sites, and a repeated page is one source, never two."""
    pages, sites = set(), set()
    for it in items:
        host, page = canonical_url(it['url'])
        pages.add(page)
        sites.add(host)
    return len(pages), len(sites), len(items) - len(pages)


class LinkError(ValueError):
    """A fixed reason code; never echoes the request."""


def configured(options):
    """(key, peer) when both options are usable, else None (the link stays off)."""
    key = options.get('link_key') if isinstance(options, dict) else None
    peer = options.get('link_peer') if isinstance(options, dict) else None
    if not isinstance(key, str) or len(key) < KEY_MIN or not isinstance(peer, str):
        return None
    try:
        address = ipaddress.ip_address(peer.strip())
    except ValueError:
        return None
    if address.is_loopback or address.is_unspecified or address.is_multicast:
        return None
    return key, str(address)


def _text(value, limit, field):
    if not isinstance(value, str) or len(value) > limit or any(ord(c) < 32 or 0xd800 <= ord(c) <= 0xdfff for c in value):
        raise LinkError('ANSWER_FIELD_INVALID:' + field)
    return value


def _url(value):
    if not isinstance(value, str) or len(value) > URL_MAX or not value.startswith('https://') or any(
            c in value for c in ' \t\r\n"<>'):
        raise LinkError('ANSWER_URL_INVALID')
    try:
        parts = urllib.parse.urlsplit(value)
        if not parts.hostname or parts.username is not None or any(0xd800 <= ord(c) <= 0xdfff for c in value):
            raise ValueError
    except ValueError:
        raise LinkError('ANSWER_URL_INVALID') from None
    return value


def validate(doc):
    """A research result reduced to what Systems AI keeps: status, at most 10 items, the sources not checked."""
    if not isinstance(doc, dict) or doc.get('schema') != RESULT_SCHEMA:
        raise LinkError('ANSWER_SCHEMA_INVALID')
    if not RESULT_REQUIRED <= doc.keys() <= RESULT_KEYS:
        raise LinkError('ANSWER_FIELDS_INVALID')
    for field in ('role', 'question'):                      # carried by the client, never kept here
        if doc.get(field) is not None:
            _text(doc[field], TEXT['title'], field)
    if doc.get('permission') != 'READ_RESEARCH_ONLY' or doc.get('authority') != 'NO_EXECUTION_AUTHORITY':
        raise LinkError('ANSWER_AUTHORITY_INVALID')
    task = doc.get('task')
    if not isinstance(task, str) or not RE_TASK.fullmatch(task):
        raise LinkError('ANSWER_TASK_INVALID')
    if doc.get('status') not in RESULT_STATUS:
        raise LinkError('ANSWER_STATUS_INVALID')
    items = doc.get('items')
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise LinkError('ANSWER_ITEMS_INVALID')
    kept = []
    for it in items:
        if not isinstance(it, dict) or it.get('untrusted') is not True:
            raise LinkError('ANSWER_ITEM_NOT_UNTRUSTED')
        if not it.keys() <= ITEM_KEYS:
            raise LinkError('ANSWER_FIELDS_INVALID')
        kept.append({'title': _text(it.get('title', ''), TEXT['title'], 'title'), 'url': _url(it.get('url')),
                     'source': _text(it.get('source', ''), TEXT['source'], 'source'),
                     'date': _text(it.get('date') or '', TEXT['date'], 'date')})
    not_checked = []
    rows = doc.get('not_checked')
    if rows is None:
        rows = []
    if not isinstance(rows, list) or len(rows) > MAX_ITEMS:
        raise LinkError('ANSWER_SOURCES_INVALID')
    for row in rows:
        if not isinstance(row, dict) or row.get('status') not in SOURCE_STATUS or not row.keys() <= SOURCE_KEYS:
            raise LinkError('ANSWER_SOURCES_INVALID')
        code = row.get('code') or ''
        if not isinstance(code, str) or not RE_CODE.fullmatch(code):
            raise LinkError('ANSWER_SOURCES_INVALID')
        not_checked.append({'source': _text(row.get('source', ''), TEXT['source'], 'source'),
                            'status': row['status'], 'code': code})
    unique, seen = [], set()
    for it in kept:                                      # 0.3.8: a repeated page never crowds out another source
        page = canonical_url(it['url'])[1]
        if page not in seen:
            seen.add(page)
            unique.append(it)
    result = {'task': task, 'status': doc['status'], 'items': unique[:10], 'not_checked': not_checked,
              'untrusted': True, 'authority': 'NO_EXECUTION_AUTHORITY'}
    if 'research_evidence' in doc:
        try:
            if CREDENTIAL.search(research_evidence.wire(doc).decode('ascii')):
                raise ValueError
            evidence = _evidence(doc['research_evidence'])
        except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
            raise LinkError('ANSWER_FIELDS_INVALID') from None
        if evidence is not None:
            result['research_evidence'] = evidence
    return result


def _evidence(block):
    """The validated evidence block, or None when only the mirrored word screen refuses it (0.3.43): then the plain
    answer is kept without it. A block that is wrong in any other way raises, and the whole answer is refused."""
    screen, text = research_evidence.SECRET, research_evidence.wire(block).decode('ascii')
    if screen.search(text) is None:
        return research_evidence.validate(block)
    research_evidence.validate(json.loads(screen.sub('x', text)))
    return None


def _finding_text(value, limit, field):
    try:
        return _text(value, limit, field)
    except LinkError:
        raise LinkError('FINDING_FIELD_INVALID:' + field) from None


def _finding_url(value):
    try:
        return _url(value)
    except LinkError:
        raise LinkError('FINDING_URL_INVALID') from None


def validate_finding(doc):
    """0.3.14: one curiosity or model-watch finding, reduced to what the page shows. Untrusted reading material only:
    it carries no task, so it can never be matched to an investigation."""
    if not isinstance(doc, dict) or doc.get('schema') != FINDING_SCHEMA:
        raise LinkError('FINDING_SCHEMA_INVALID')
    if doc.keys() != FINDING_KEYS:
        raise LinkError('FINDING_FIELDS_INVALID')
    if (doc.get('permission'), doc.get('authority')) != ('READ_RESEARCH_ONLY', 'NO_EXECUTION_AUTHORITY'):
        raise LinkError('FINDING_AUTHORITY_INVALID')
    fid = doc.get('id')
    match = RE_FINDING_ID.fullmatch(fid) if isinstance(fid, str) else None
    if match is None:
        raise LinkError('FINDING_ID_INVALID')                      # an inv- id belongs on /answers, never here
    if doc.get('role') not in FINDING_ROLES:
        raise LinkError('FINDING_ROLE_INVALID')
    if match.group('role') not in (None, doc.get('role')):
        raise LinkError('FINDING_ROLE_INVALID')                    # cq-<role>-... names its own role
    if doc.get('kind') != KIND_BY_PREFIX.get(fid[:2]):
        raise LinkError('FINDING_KIND_INVALID')
    if doc.get('status') not in RESEARCH_STATUS:
        raise LinkError('FINDING_STATUS_INVALID')
    question = _finding_text(doc.get('question'), TEXT['title'], 'question')
    items = doc.get('items')
    if not isinstance(items, list) or len(items) > FINDING_MAX_ITEMS:
        raise LinkError('FINDING_ITEMS_INVALID')
    kept = []
    for it in items:
        if not isinstance(it, dict) or not it.keys() <= ITEM_KEYS:
            raise LinkError('FINDING_FIELDS_INVALID')
        if it.get('untrusted') is not True:
            raise LinkError('FINDING_ITEM_NOT_UNTRUSTED')
        kept.append({'title': _finding_text(it.get('title', ''), TEXT['title'], 'title'),
                     'url': _finding_url(it.get('url')),
                     'source': _finding_text(it.get('source', ''), TEXT['source'], 'source'),
                     'date': _finding_text(it.get('date') or '', TEXT['date'], 'date')})
    rows = doc.get('not_checked')
    if not isinstance(rows, list) or len(rows) > MAX_ITEMS:
        raise LinkError('FINDING_SOURCES_INVALID')
    not_checked = []
    for row in rows:
        if not isinstance(row, dict) or not row.keys() <= SOURCE_KEYS or row.get('status') not in SOURCE_STATUS:
            raise LinkError('FINDING_SOURCES_INVALID')
        code = row.get('code') or ''
        if not isinstance(code, str) or not RE_CODE.fullmatch(code):
            raise LinkError('FINDING_SOURCES_INVALID')
        not_checked.append({'source': _finding_text(row.get('source', ''), TEXT['source'], 'source'),
                            'status': row['status'], 'code': code})
    return {'id': fid, 'role': doc['role'], 'kind': doc['kind'], 'question': question, 'status': doc['status'],
            'items': kept, 'not_checked': not_checked, 'untrusted': True, 'authority': 'NO_EXECUTION_AUTHORITY'}


def phoenix_day(now=None):
    """The Phoenix calendar day (UTC-7, no daylight saving) the findings cap counts in."""
    at = time.time() if now is None else now
    return time.strftime('%Y-%m-%d', time.gmtime(at - PHOENIX_OFFSET_S))


def _no_constant(_):
    raise LinkError('ANSWER_NOT_JSON')


def _unique_keys(pairs):
    """object_pairs_hook: a key given twice is refused (the last one would otherwise win silently)."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise LinkError('ANSWER_DUPLICATE_KEY')
        out[key] = value
    return out


def parse_answer(raw):
    """Bytes of one POST body to a dict: strict JSON, no NaN/Infinity, no duplicate keys at any depth."""
    return json.loads(raw.decode('utf-8'), parse_constant=_no_constant, object_pairs_hook=_unique_keys)


class Inbox:
    """Answers waiting for the runtime thread. Bounded; the daily cap counts accepted answers."""

    def __init__(self):
        self.lock = threading.Lock()
        self.pending = deque(maxlen=MAX_PENDING)
        self.day = None
        self.count = 0

    def put(self, answer, day):
        with self.lock:
            if self.day != day:
                self.day, self.count = day, 0
            if self.count >= ANSWERS_PER_DAY:
                raise LinkError('ANSWER_DAILY_CAP')
            if len(self.pending) >= MAX_PENDING:
                raise LinkError('ANSWER_QUEUE_FULL')
            self.count += 1
            self.pending.append(answer)

    def take(self):
        with self.lock:
            out = list(self.pending)
            self.pending.clear()
            return out


class Watch:
    """0.3.43 (MB-FABRIC-25): what the Pi can see of a research sender that has stopped. HTTP threads note, the runtime
    thread reads and keeps ``state`` in the store, so a restart does not forget a parked answer.

    The MacBook parks an answer or a finding when the secure link refuses it with 422 for anything but its age; it then
    sends nothing more of that kind. So: the first such refusal per route since the last accepted message. Not seen
    here: an answer the MacBook parks before it sends it."""

    def __init__(self, state=None):
        self.lock = threading.Lock()
        state = state if isinstance(state, dict) else {}
        parked = state.get('parked') if isinstance(state.get('parked'), dict) else {}
        self.parked = {r: float(at) for r, at in parked.items() if r in ('answer', 'finding') and _finite(at)}
        self.full_at = state.get('full_at') if _finite(state.get('full_at')) else None
        self.day = state.get('day') if isinstance(state.get('day'), str) else None
        self.answers = state.get('answers') if type(state.get('answers')) is int else 0
        self.plain = state.get('plain') if type(state.get('plain')) is int else 0

    def state(self):
        with self.lock:
            return {'parked': dict(self.parked), 'full_at': self.full_at, 'day': self.day, 'answers': self.answers,
                    'plain': self.plain}

    def accepted(self, route, now, duplicate=False, without_evidence=False):
        with self.lock:
            self.parked.pop(route, None)
            self.plain += bool(without_evidence)
            if route == 'answer' and not duplicate:
                day = phoenix_day(now)
                self.day, self.answers = day, (self.answers if self.day == day else 0) + 1

    def refused(self, route, code, status, secure, now):
        with self.lock:
            if code == 'RECEIPT_STORE_FULL':
                self.full_at = now
            if secure and status == 422 and code != 'MESSAGE_TIME_INVALID':
                self.parked[route] = min(now, self.parked.get(route, now))      # the first one; never a later time

    def put_right(self, fix):
        """0.3.43: what was noted on a wrong clock (archive.Fix)."""
        with self.lock:
            self.parked = {r: fix(at) for r, at in self.parked.items()}
            self.full_at = fix(self.full_at)
            if fix.back and self.day is not None and fix.late(self.day):
                self.day = phoenix_day(fix.now)

    def view(self, now):
        """Routes parked for 15 minutes, whether the store refused a message in the last day, answers taken today."""
        with self.lock:
            # Noted under a clock that ran ahead: count from now, or a parked sender would stay unseen for that long.
            self.parked = {r: min(at, now) for r, at in self.parked.items()}
            return {'parked': sorted(r for r, at in self.parked.items() if now - at >= PARKED_AFTER_S),
                    'store_full': self.full_at is not None and 0 <= now - self.full_at <= STORE_FULL_S,
                    'answers_today': self.answers if self.day == phoenix_day(now) else 0,
                    'answers_kept_without_evidence': self.plain}


def _finite(value):
    return type(value) in (int, float) and value == value and abs(value) < 1e15


def parse_finding(raw):
    """0.3.14: the same strict parser as an answer (no NaN/Infinity, no key twice at any depth), finding codes."""
    try:
        return parse_answer(raw)
    except LinkError as error:
        if str(error) == 'ANSWER_DUPLICATE_KEY':
            raise LinkError('FINDING_DUPLICATE_KEY') from None
        raise LinkError('FINDING_NOT_JSON') from None


class FindingInbox:
    """0.3.14: findings waiting for the runtime thread. Its own count: 20 a Phoenix day, never the answers' 120.
    Over the cap nothing is queued."""

    def __init__(self):
        self.lock = threading.Lock()
        self.queue = []
        self.day = None
        self.accepted = 0

    def put(self, finding, day):
        with self.lock:
            if self.day != day:
                self.day, self.accepted = day, 0
            if self.accepted >= FINDINGS_PER_DAY:
                raise LinkError('FINDING_DAILY_CAP')
            if len(self.queue) >= FINDINGS_PER_DAY:
                raise LinkError('FINDING_QUEUE_FULL')
            self.accepted += 1
            self.queue.append(finding)

    def take(self):
        with self.lock:
            out, self.queue = self.queue, []
            return out


def state_view(status, states, kill_entity):
    """What the MacBook needs to decide whether it may work. App states only, no household readings."""
    row = (states or {}).get(kill_entity) if isinstance(states, dict) else None
    view = status.get('view') or {}
    apps = {}
    for slug, a in sorted((view.get('apps') or {}).items()):
        apps[str(a.get('name'))[:64]] = {'state': a.get('state'), 'version': a.get('version'),
                                         'health': a.get('health')}
    counts = ((status.get('cases') or {}).get('counts') or {})
    return {'schema': 'house_brain_link_state.v1', 'at': status.get('at'), 'systems_ai': status.get('version'),
            'hold': status.get('hold_reason'),
            'kill_switch': {'state': row.get('state'), 'last_updated': row.get('last_updated')}
            if isinstance(row, dict) else None,
            'apps': apps, 'open_cases': {k: v for k, v in counts.items() if k in ('OPEN', 'ACTION_SUGGESTED')},
            'control_authority': 'NONE'}


def question_revision(item, case, product_scope=None):
    fields = [item['id'], item.get('opened_at'), item.get('expires_at'), item.get('question'),
              list(case.get('problems') or [])[:10]]
    if product_scope is not None:
        fields.append(research_evidence.scope(product_scope))
    return sha256(encode(fields).encode('ascii')).hexdigest()


def secure_message(doc, route, now):
    if not isinstance(doc, dict) or doc.keys() != {'issued_at', 'revision', 'payload'}:
        raise LinkError('MESSAGE_ENVELOPE_INVALID')
    issued, revision = doc['issued_at'], doc['revision']
    if type(issued) is not int or not -SECURE_CLOCK_SKEW <= now - issued <= SECURE_MESSAGE_AGE:
        raise LinkError('MESSAGE_TIME_INVALID')
    if route == 'answer':
        if not isinstance(revision, str) or not RE_REVISION.fullmatch(revision):
            raise LinkError('QUESTION_REVISION_REQUIRED')
    elif revision is not None:
        raise LinkError('MESSAGE_ENVELOPE_INVALID')
    return doc['payload'], revision


def questions_view(status, cases, secure=False):
    if status.get('hold_reason') is not None:
        return {'schema': 'house_brain_link_questions.v1', 'held': True, 'questions': []}
    out = []
    for item in (status.get('investigations') or {}).get('items') or []:
        if item.get('closed_at') is not None or item.get('status') in ('CLOSED', 'EXPIRED'):
            continue
        case = (cases or {}).get(item.get('case')) or {}
        out.append({'id': item['id'], 'question': item.get('question'), 'problems': list(case.get('problems') or [])[:10],
                    'permission': 'READ_RESEARCH_ONLY', 'expires_at': item.get('expires_at')})
        if secure:
            target = research_evidence.observed_scope(list(case.get('problems') or [])[:10],
                       (status.get('view') or {}).get('apps'), status.get('app_versions_at'), status.get('at'))
            out[-1]['revision'] = question_revision(item, case, target)
            out[-1]['evidence_protocol'] = research_evidence.PROTOCOL
            if target is not None:
                out[-1]['product_context'] = {**target, 'observed_at': status['app_versions_at']}
    return {'schema': 'house_brain_link_questions.v1', 'held': False, 'questions': out[:MAX_QUESTIONS]}


class _RequestReader(io.RawIOBase):
    """Absolute deadline and byte budget across the request line, headers and body."""

    def __init__(self, raw, connection):
        super().__init__()
        self.raw = raw
        self.connection = connection
        self.deadline = time.monotonic() + REQUEST_TIMEOUT
        self.remaining = MAX_WIRE_BYTES

    def readable(self):
        return True

    def readinto(self, buffer):
        timeout = self.deadline - time.monotonic()
        if timeout <= 0 or self.remaining <= 0:
            raise TimeoutError
        self.connection.settimeout(timeout)
        count = self.raw.readinto(memoryview(buffer)[:self.remaining])
        self.remaining -= count
        return count

    def close(self):
        try:
            self.raw.close()
        finally:
            super().close()


class _BoundedServer(ThreadingHTTPServer):
    request_queue_size = MAX_WORKERS

    def __init__(self, *args, tls=None, peer=None, legacy_onm=False):
        self.tls, self.peer, self.legacy_onm = tls, peer, legacy_onm
        self.slots = threading.BoundedSemaphore(MAX_WORKERS)
        super().__init__(*args)

    def process_request(self, request, address):
        if (self.tls is not None and address[0] != self.peer) or not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            if self.tls is not None:
                original = request
                try:
                    request = link_tls.route_socket(original, self.tls, REQUEST_TIMEOUT, self.legacy_onm)
                except OSError:
                    self.shutdown_request(original)
                    return
                if request is None:
                    self.shutdown_request(original)
                    return
            super().process_request_thread(request, address)
        finally:
            self.slots.release()


class LinkServer:
    """state(), questions(), health() return dicts; held() says whether Systems AI is held; inbox takes answers."""

    def __init__(self, key, peer, state, questions, health, held, inbox, day, port=PORT, host='0.0.0.0',
                 readings=None, parse_ids=None, findings=None, finding_day=phoenix_day, onm_key=None, onm=None, receipts=None, tls=None, *, research_enabled=True,
                 watch=None):
        if tls is not None and receipts is None:
            raise ValueError('TLS_REQUIRES_DURABLE_RECEIPTS')
        token = ('Bearer ' + key).encode()
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def setup(self):
                super().setup()
                self.rfile = io.BufferedReader(_RequestReader(self.rfile.detach(), self.connection))

            def parse_request(self):
                if not super().parse_request():
                    return False
                self.close_connection = True
                lengths = self.headers.get_all('Content-Length') or []
                auth = self.headers.get_all('Authorization') or []
                signatures = self.headers.get_all(onm_link.SIGNED_HEADER) or []
                if (self.headers.defects or self.headers.get_all('Transfer-Encoding')
                        or len(auth) > 1 or len(signatures) > 1 or len(lengths) > 1
                        or (lengths and not re.fullmatch(r'[0-9]{1,10}', lengths[0]))
                        or any('\n' in value or '\r' in value for _, value in self.headers.raw_items())):
                    self.respond(400)
                    return False
                self.body_length = int(lengths[0]) if lengths else None
                return True

            def read_body(self, size):
                data = self.rfile.read(size)
                if len(data) != size:
                    raise EOFError
                return data

            def log_message(self, *args):
                pass

            def respond(self, code, data=None):
                raw = b'' if data is None else json.dumps(data, allow_nan=False).encode()
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Connection', 'close')
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                if raw:
                    self.wfile.write(raw)

            def allowed(self):
                if not research_enabled:
                    return False
                if self.client_address[0] != peer or (tls is not None and not link_tls.is_tls(self.connection)):
                    return False
                given = (self.headers.get('Authorization') or '').encode()
                return hmac.compare_digest(given, token)

            def signed(self, method):
                """0.3.15 (A6.1): the two O&M routes. True when this request was answered here. Only from the
                peer address, only with ``onm_key`` set, and only with a valid signature over the exact body."""
                if owner.onm is None or onm_key is None or self.client_address[0] != peer \
                        or self.path not in onm_link.ROUTES:
                    return False
                if onm_link.ROUTES[self.path] != method:
                    self.respond(405, {'error': 'METHOD_NOT_ALLOWED'})
                    return True
                length = self.body_length or 0
                if length > onm_link.MAX_REPAIR_BYTES or (method == 'GET' and length):
                    self.respond(413)
                    return True
                try:
                    body = self.read_body(length)
                except (TimeoutError, EOFError):
                    self.respond(400)
                    return True
                header = onm_link.precheck(onm_key, self.headers.get(onm_link.SIGNED_HEADER), body, method,
                                           self.path, int(time.time() * 1000))
                if header is None:
                    self.respond(403)
                    return True
                code, signed, raw = owner.onm(method, self.path, header, body)
                self.send_response(code)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Connection', 'close')
                if signed is not None:
                    self.send_header(onm_link.SIGNED_HEADER, json.dumps(signed, sort_keys=True, separators=(',', ':')))
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                if raw:
                    self.wfile.write(raw)
                return True

            def do_GET(self):
                if self.signed('GET'):
                    return
                if not self.allowed():
                    return self.respond(403)
                if self.body_length:
                    return self.respond(400)
                if self.path == '/link/v1/state':
                    return self.respond(200, owner.state())
                if self.path == '/link/v1/questions':
                    return self.respond(200, owner.questions())
                if self.path == '/link/v1/health':
                    return self.respond(200, owner.health())
                if self.path.split('?', 1)[0] == '/link/v1/readings' and owner.readings is not None:
                    ids, bad = owner.parse_ids(self.path.split('?', 1)[1] if '?' in self.path else '')
                    if bad:
                        return self.respond(400, {'error': bad})
                    return self.respond(200, owner.readings(ids))
                return self.respond(404, {'error': 'NOT_FOUND'})

            def do_POST(self):
                if self.signed('POST'):
                    return
                if not self.allowed():
                    return self.respond(403)
                if self.path == '/link/v1/findings' and owner.findings is not None:
                    return self.post_research('finding', parse_finding, validate_finding, owner.findings,
                                              owner.finding_day)
                if self.path == '/link/v1/answers':
                    return self.post_research('answer', parse_answer, validate, inbox, day)
                return self.respond(404, {'error': 'NOT_FOUND'})

            def post_research(self, route, parse, validate_payload, queue, today):
                prefix = route.upper()
                if owner.held():
                    return self.respond(409, {'error': 'HELD'})
                if self.body_length is None or self.body_length > MAX_BODY:
                    return self.respond(413, {'error': prefix + '_TOO_LARGE'})
                if self.headers.get_all('Content-Encoding'):
                    return self.respond(415)
                try:
                    doc = parse(self.read_body(self.body_length))
                    revision = None
                    if tls is not None:
                        doc, revision = secure_message(doc, route, time.time())
                    payload = validate_payload(doc)
                    if owner.held():
                        return self.respond(409, {'error': 'HELD'})
                    receipt = None
                    if receipts is not None:
                        receipt = receipts.admit(route, payload, today(), secure=tls is not None, revision=revision)
                    if receipt is None:
                        queue.put(payload, today())
                except LinkError as error:
                    code = str(error)
                    status = 429 if code.endswith(('_CAP', '_FULL')) else 422
                    owner.watch.refused(route, code, status, tls is not None, time.time())
                    return self.respond(status, {'error': code})
                except sqlite3.Error:
                    return self.respond(503, {'error': 'RECEIPT_STORE_UNAVAILABLE'})
                except (EOFError, TimeoutError):
                    return self.respond(400)
                except (ValueError, RecursionError):
                    owner.watch.refused(route, prefix + '_NOT_JSON', 422, tls is not None, time.time())
                    return self.respond(422, {'error': prefix + '_NOT_JSON'})
                owner.watch.accepted(route, time.time(), duplicate=bool(receipt and receipt.get('duplicate')),
                                     without_evidence='research_evidence' in doc and 'research_evidence' not in payload)
                data = {'accepted': True, 'authority': 'NO_EXECUTION_AUTHORITY'}
                if route == 'finding':
                    data['kind'] = payload['kind']
                if receipt is not None:
                    data.update(receipt)
                return self.respond(202, data)

            def refuse(self):
                return self.respond(405, {'error': 'METHOD_NOT_ALLOWED'})

            do_PUT = do_PATCH = do_DELETE = refuse

        self.state, self.questions, self.health, self.held = state, questions, health, held
        self.readings, self.parse_ids = readings, parse_ids         # 0.3.6 GET /link/v1/readings
        self.findings, self.finding_day = findings, finding_day     # 0.3.14 POST /link/v1/findings (off when None)
        self.watch = Watch() if watch is None else watch            # 0.3.43 refusals and today's answers
        self.onm = onm                                              # 0.3.15 the O&M desk (onm_link.Desk.submit)
        self.server = _BoundedServer((host, port), Handler, tls=tls, peer=peer,
                                     legacy_onm=onm_key is not None and onm is not None)
        self.server.daemon_threads = True
        self.server.timeout = 2

    def run(self):
        self.server.serve_forever(poll_interval=.5)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
