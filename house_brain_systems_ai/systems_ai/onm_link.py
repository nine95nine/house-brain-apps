"""O&M link (Systems AI 0.3.15; step A6.1 of docs/house-brain/ONM_A6_INVESTIGATOR_DESIGN_R1_2026-11-14.md, owner
pop-ups 2026-11-14 "Approve as written" and 2026-11-15 "This O&M chat").

Two signed routes on the House link port, for the O&M investigator on the MacBook. They are off until the owner sets
``onm_key`` (and the House link itself is on):

- ``GET /link/v1/cases``: live cases plus cases cleared in the last 8 days (7 days until prevention is proven, plus
  one day so O&M can see it proven). At most 50 cases and 256 KB. While Systems AI is held: no cases, ``held: true``.
- ``POST /link/v1/repair``: one ``house_brain_onm_repair_record.v1`` for one case, at most 64 KB and 96 stored a
  Phoenix day (0.3.16: the same day as the findings cap on this link; it was the UTC day in 0.3.15).
  It is stored in ``case['repair']`` and nowhere else. Refused while held.

Every request and every answer carries an HMAC-SHA256 signature over the exact body, a timestamp and a strictly
increasing sequence number (``onm_signed_link.py``, a byte-identical copy of the O&M library's ``signed_link.py``).
The key is never sent, logged or stored here; only a keyed fingerprint is kept, so a new key starts a new sequence.

On the wire the signed header travels as compact JSON in the ``X-HB-Signed`` HTTP header, and the body is the exact
bytes that were signed. A request that fails any signature check gets 403 with no body and changes nothing.

A repair record never changes a case's status, its four checks, or its revision. The revision (``rev``) moves on only
when Systems AI itself changes the case or its investigation, and a record written against an older revision is
refused (compare-and-set). Everything here runs on the runtime thread (``Desk`` hands requests over), so the case
store has one writer. Nothing here can call Home Assistant or act: control authority stays NONE.

0.3.43 (MB-FABRIC-150 A2): research whose App version cannot be read just now is labelled, not hidden
(``research_view``), so a kill-switch hold or a short Supervisor gap moves no revision. The report counts a revision
that moved away and came straight back (``revision_churn``): that number should stay 0.
"""
from bisect import bisect_right
from collections import deque
import hashlib
import hmac
import json
import threading
import time

from . import onm_repair_record as repair_record
from . import onm_signed_link as signed_link
from . import research_evidence

CASES_PATH, REPAIR_PATH = '/link/v1/cases', '/link/v1/repair'
ROUTES = {CASES_PATH: 'GET', REPAIR_PATH: 'POST'}
SIGNED_HEADER = 'X-HB-Signed'
MAX_HEADER_CHARS = 2048
CASES_SCHEMA = 'house_brain_systems_ai_cases.v1'
RESULT_SCHEMA = 'house_brain_onm_repair_result.v1'
REPAIRS_PER_DAY = 96
PHOENIX_OFFSET_S = 7 * 3600          # Arizona keeps UTC-7 all year; the same value as link.PHOENIX_OFFSET_S
MAX_CASES = 50
MAX_CASES_BYTES = 256 * 1024
MAX_REPAIR_BYTES = repair_record.MAX_BYTES
# Cases cleared this long ago are still served: prevention is proven 7 days after a case clears (cases.PREVENTION_S),
# and O&M must be able to read that before the case leaves the list.
CLOSED_WINDOW_S = 8 * 86400
# The case store holds at most 2,000,000 bytes (store.put). Repair records may never fill it: past this size a
# record is refused, so Systems AI's own case updates always fit.
STATE_BUDGET_BYTES = 1_000_000
LIVE = ('OPEN', 'ACTION_SUGGESTED', 'WATCHING')
KEY_MIN = signed_link.MIN_KEY
KEY_MAX = 512
KEY_ID_TAG = b'HB-ONM-LINK-key-id-v1'
WAIT_S = 25
QUEUE_DEPTH = 4
REFUSALS_KEPT = 10
CHURN_WINDOW_S = 3600                # a digest seen again within this long, with another one in between, is churn
CHURN_KEPT = 8                       # digests remembered per case
UNCONFIRMED = ' [not confirmed for the App version that runs now]'
CASE_FIELDS = ('id', 'opened_at', 'closed_at', 'status', 'severity', 'problems', 'reasons', 'checks', 'reopened_as',
               'reopens', 'suggested', 'summary', 'incident_rolled_off', 'cleared_while_held', 'repair')
INVESTIGATION_FIELDS = ('id', 'case', 'status', 'tier', 'opened_at', 'closed_at', 'expires_at', 'outcome', 'question',
                        'permission', 'execution_authority', 'answer')
BUSY = (503, None, b'')
FORBIDDEN = (403, None, b'')
REFUSAL_HTTP = {'SYSTEMS_AI_HELD': 409, 'REPAIR_REV_CONFLICT': 409, 'REPAIR_DAILY_LIMIT': 429, 'UNKNOWN_CASE': 404,
                'REPAIR_STORE_FULL': 507}


def configured(options, linked):
    """The O&M key as bytes, or None (the two routes stay off). It needs the House link on, a key of 32 to 512
    printable characters, and a key that is not the House link key (the research account must never hold it)."""
    key = options.get('onm_key') if isinstance(options, dict) else None
    if not linked or not isinstance(key, str):
        return None
    key = key.strip()
    if not KEY_MIN <= len(key) <= KEY_MAX or not key.isascii() or not key.isprintable():
        return None
    if hmac.compare_digest(key.encode(), str(linked[0]).encode()):
        return None
    return key.encode()


def _encode(doc):
    return json.dumps(doc, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def _reject_constant(_):
    raise ValueError('constant')


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError('duplicate key')
        out[key] = value
    return out


def parse(raw):
    """Strict JSON: UTF-8, no NaN or Infinity, no key given twice at any depth. Raises ValueError."""
    return json.loads(raw.decode('utf-8'), parse_constant=_reject_constant, object_pairs_hook=_unique)


def precheck(key, header_text, body, method, path, now_ms):
    """HTTP-thread filter: the parsed header when the signature, body digest and clock are right, else None. It
    keeps unsigned traffic off the runtime thread. The sequence number is checked later, by the one writer."""
    if not isinstance(header_text, str) or not 0 < len(header_text) <= MAX_HEADER_CHARS:
        return None
    try:
        header = parse(header_text.encode('ascii'))
        signed_link.verify(key, header, body, role='onm', method=method, path=path, now_ms=now_ms, last_seq=0)
    except (ValueError, RecursionError):
        return None
    return header


def _unlabelled(answer):
    """The answer without this module's own label, so a stored labelled answer is never labelled twice or for ever."""
    rows = answer.get('hypotheses')
    if not isinstance(rows, list) or not any(isinstance(h, dict) and str(h.get('text')).endswith(UNCONFIRMED) for h in rows):
        return answer
    return {**answer, 'hypotheses': [{**h, 'text': h['text'].removesuffix(UNCONFIRMED)}
                                     if isinstance(h, dict) and isinstance(h.get('text'), str) else h for h in rows]}


def research_view(answer, summary, scope, now, apps=None):
    """0.3.43 (A2): ``research_evidence.filter_answer``, except that "the App version cannot be read just now" keeps
    the research and says so. ``apps`` holds the last version seen per App (runtime.known_apps): when that already
    differs from the version the research is for, the research stays removed, exactly as before the gap."""
    if not isinstance(summary, dict) or summary.get('schema') != research_evidence.SUMMARY:
        return answer
    answer = _unlabelled(answer)
    bound = summary.get('scope')
    # Everything about the research still holds except that the running version cannot be read.
    gap = scope is None and isinstance(bound, dict) and research_evidence.assess(summary, bound, now) == 'CURRENT'
    if not gap:
        return research_evidence.filter_answer(answer, summary, scope, now)
    row = (apps or {}).get(bound.get('component'))
    seen = row.get('version') if isinstance(row, dict) else None
    if isinstance(seen, str) and seen != bound.get('version'):
        return research_evidence.filter_answer(answer, summary, {**bound, 'version': seen}, now)
    out = {**answer, 'research_evidence': {**summary, 'assessment': research_evidence.assess(summary, None, now)}}
    out['hypotheses'] = [{**h, 'text': h['text'] + UNCONFIRMED}
                         if isinstance(h, dict) and h.get('kind') == 'RESEARCH' and isinstance(h.get('text'), str)
                         and str(h.get('fact', '')).startswith('research_evidence:') else h
                         for h in answer.get('hypotheses') or []]
    return out


def _stable(case, investigation):
    """What a revision covers: the case as Systems AI measures it and what its investigation concluded. The repair
    record, the hourly review ledger and reading ages are left out, so a revision moves only on a real change."""
    inv = investigation if isinstance(investigation, dict) else {}
    answer = inv.get('answer') if isinstance(inv.get('answer'), dict) else {}
    return {'case': {k: case.get(k) for k in CASE_FIELDS if k != 'repair'},
            'investigation': None if not inv else {
                'status': inv.get('status'), 'outcome': inv.get('outcome'), 'closed_at': inv.get('closed_at'),
                'playbooks': answer.get('playbooks'), 'recommended': answer.get('recommended'),
                'abstained': answer.get('abstained'),
                'hypotheses': [[h.get('kind'), h.get('fact', h.get('text'))]
                               for h in answer.get('hypotheses') or [] if isinstance(h, dict)]}}


class Desk:
    """Hands a signed request from an HTTP thread to the runtime thread and waits for its answer.

    A request that is not picked up within ``wait_s`` is withdrawn and answered 503: it was never applied. One that
    is already being served is always waited for, so the answer and what was stored cannot disagree."""

    def __init__(self, wait_s=WAIT_S, depth=QUEUE_DEPTH):
        self.wait_s, self.depth = wait_s, depth
        self.lock = threading.Lock()
        self.queue = deque()

    def submit(self, *request):
        job = {'request': request, 'done': threading.Event(), 'state': 'QUEUED', 'result': BUSY}
        with self.lock:
            if len(self.queue) >= self.depth:
                return BUSY
            self.queue.append(job)
        if not job['done'].wait(self.wait_s):
            with self.lock:
                if job['state'] == 'QUEUED':
                    job['state'] = 'WITHDRAWN'
                    self.queue.remove(job)
                    return BUSY
            job['done'].wait()
        return job['result']

    def serve(self, handle):
        """Runtime thread: answer everything waiting. Returns how many were served."""
        served = 0
        while True:
            with self.lock:
                if not self.queue:
                    return served
                job = self.queue.popleft()
                job['state'] = 'RUNNING'
            try:
                job['result'] = handle(*job['request'])
            except Exception:  # noqa: BLE001 - a failure is a 503 with no body, never a half answer
                job['result'] = BUSY
            job['done'].set()
            served += 1


class OnmLink:
    """The Systems AI side of the signed link. Runtime thread only."""

    def __init__(self, store):
        self.store = store
        self.key = None
        self.state = store.get('onm:link', {'key_id': None, 'seq_in': 0, 'seq_out': 0, 'day': None, 'stored': 0})
        self.revs = store.get('onm:revs', {})
        self.last = {'cases_at': None, 'repair_at': None, 'refusals': []}

    # ------------------------------------------------------------ set-up
    def enable(self, key):
        """Turn the routes on with this key. A different key than last time starts a new inbound sequence."""
        key_id = hmac.new(key, KEY_ID_TAG, hashlib.sha256).hexdigest()[:16]
        if self.state.get('key_id') != key_id:
            self.state.update(key_id=key_id, seq_in=0)
            self.store.put('onm:link', self.state)
        self.key = key

    # ------------------------------------------------------------ revisions
    def track(self, cases, items, now=None):
        """Give every case its revision: 1 when first seen, plus one each time Systems AI changes it."""
        changed = False
        for cid, case in cases.items():
            digest = hashlib.sha256(_encode(_stable(case, items.get('inv-' + cid)))).hexdigest()[:32]
            row = self.revs.get(cid)
            if row is None:
                self.revs[cid] = {'rev': 1, 'digest': digest}
                changed = True
            elif row['digest'] != digest:
                self._churn(cid, row, digest, items.get('inv-' + cid), now)
                row.update(rev=row['rev'] + 1, digest=digest)
                changed = True
        for cid in [c for c in self.revs if c not in cases]:
            self.revs.pop(cid)
            changed = True
        if changed:
            self.store.put('onm:revs', self.revs)

    def _churn(self, cid, row, digest, item, now):
        """0.3.43: count a revision that goes back to a digest left within the last hour (A, B, A)."""
        if now is None:
            return
        left = [[d, at] for d, at in row.get('left') or [] if 0 <= now - at <= CHURN_WINDOW_S]
        if any(d == digest for d, _ in left):
            book = self.state.get('churn') or {'total': 0}
            day = time.strftime('%Y-%m-%d', time.gmtime(now - PHOENIX_OFFSET_S))
            trace = ((item or {}).get('answer') or {}).get('research_evidence') or {}
            self.state['churn'] = {'total': book['total'] + 1, 'day': day,
                                   'today': (book.get('today', 0) if book.get('day') == day else 0) + 1,
                                   'last': {'at': int(now), 'case': cid, 'research': trace.get('assessment')}}
        row['left'] = (left + [[row['digest'], now]])[-CHURN_KEPT:]

    def view(self, case, items):
        row = {k: case.get(k) for k in CASE_FIELDS}
        inv = items.get('inv-' + case['id'])
        row['investigation'] = {k: inv.get(k) for k in INVESTIGATION_FIELDS} if isinstance(inv, dict) else None
        row['rev'] = self.revs[case['id']]['rev']
        return row

    # ------------------------------------------------------------ signed answers
    def _answer(self, header, doc, now, code=200):
        body = _encode(doc)
        self.state['seq_out'] = max(self.state['seq_out'] + 1, int(now * 1000))
        self.store.put('onm:link', self.state)             # both sequence numbers are saved before the answer leaves
        signed = signed_link.sign(self.key, role='systems_ai', method=header['method'], path=header['path'],
                                  ticket=header['ticket'], seq=self.state['seq_out'], ts_ms=int(now * 1000), body=body)
        return code, signed, body

    def _refuse(self, header, reason, now):
        self.last['refusals'] = (self.last['refusals'] + [{'at': int(now), 'reason': reason}])[-REFUSALS_KEPT:]
        return self._answer(header, {'schema': RESULT_SCHEMA, 'stored': False, 'reason': reason}, now,
                            REFUSAL_HTTP.get(reason, 422))

    # ------------------------------------------------------------ the two routes
    def handle(self, method, path, header, body, *, now, held, cases, investigations):
        """One request, already read from the wire. Returns (HTTP code, signed header or None, body bytes)."""
        if self.key is None or ROUTES.get(path) != method or (path == CASES_PATH and body):
            return FORBIDDEN
        try:
            self.state['seq_in'] = signed_link.verify(self.key, header, body, role='onm', method=method, path=path,
                                                      now_ms=int(now * 1000), last_seq=self.state['seq_in'])
        except signed_link.LinkHold as hold:
            self.last['refusals'] = (self.last['refusals']
                                     + [{'at': int(now), 'reason': str(hold)}])[-REFUSALS_KEPT:]
            return FORBIDDEN
        day = time.strftime('%Y-%m-%d', time.gmtime(now - PHOENIX_OFFSET_S))    # 0.3.16: the Phoenix day
        if self.state['day'] != day:
            self.state.update(day=day, stored=0)
        items = {}
        for iid, item in investigations.state['items'].items():
            trace = (item.get('research') or {}).get('research_evidence')
            if trace is None or not isinstance(item.get('answer'), dict):
                items[iid] = item
                continue
            case = cases.state['cases'].get(item.get('case')) or {}
            target = research_evidence.observed_scope(case.get('problems'),
                       getattr(self, 'research_apps', {}), getattr(self, 'research_observed_at', None), now)
            items[iid] = {**item, 'answer': research_view(item['answer'], trace, target, now,
                                                          getattr(self, 'research_apps', {}))}
        self.track(cases.state['cases'], items, now)
        if path == CASES_PATH:
            from types import SimpleNamespace
            return self._cases(header, now, held, cases, SimpleNamespace(state={'items': items}))
        return self._repair(header, body, now, held, cases)

    def _cases(self, header, now, held, cases, investigations):
        self.last['cases_at'] = int(now)
        if held:
            return self._answer(header, {'schema': CASES_SCHEMA, 'held': True, 'cases': []}, now)
        items = investigations.state['items']
        chosen = [c for c in cases.state['cases'].values()
                  if c['status'] in LIVE or c['closed_at'] is None or now - c['closed_at'] <= CLOSED_WINDOW_S]
        chosen.sort(key=lambda c: (c['status'] not in LIVE and c['closed_at'] is not None, -c['opened_at'], c['id']))
        # A fitting cohort keeps its exact old priority view. Otherwise reserve
        # part of the existing packet for eventual visibility, not completeness.
        rows = [self.view(c, items) for c in chosen] if len(chosen) <= MAX_CASES else []
        views = {r['id']: r for r in rows}
        doc = {'schema': CASES_SCHEMA, 'held': False, 'cases': rows, 'more': 0}
        if len(chosen) > MAX_CASES or len(_encode(doc)) > MAX_CASES_BYTES:
            doc = self._case_window(chosen, items, views)
            if doc is None:
                return BUSY                                 # even the empty envelope cannot fit
        else:
            self.state['case_rows_unservable_last_read'] = 0
        return self._answer(header, doc, now)

    def _case_window(self, chosen, items, views):
        """One bounded priority/fair packet; never a cross-round complete snapshot.

        The identity ring includes ALL eligible cases, including the priority
        head: byte pressure must not starve a lower-ranked priority case either.
        Cursor/packing progress is saved by the existing signed-answer write.
        """
        total = len(chosen)
        doc = {'schema': CASES_SCHEMA, 'held': False, 'cases': [], 'more': total}
        if len(_encode(doc)) > MAX_CASES_BYTES:
            return None
        ordered = sorted(chosen, key=lambda c: c['id'])
        after = self.state.get('case_feed_after')
        if type(after) is not str or not repair_record.CASE_ID.fullmatch(after):
            after = ''                                      # corrupt progress is unknown, never complete
        start = bisect_right([c['id'] for c in ordered], after)
        fair = (ordered[start:] + ordered[:start])[:MAX_CASES - MAX_CASES // 2]
        fair_ids = {c['id'] for c in fair}
        priority = [c for c in chosen if c['id'] not in fair_ids][:MAX_CASES - len(fair)]
        # An urgent row inside the fair window must still be considered at the
        # priority head, not hidden behind a byte-blocked fair prefix. The union
        # still has at most MAX_CASES identities; packing deduplicates delivery.
        priority_ids = {c['id'] for c in priority + chosen[:MAX_CASES // 2]}
        priority = [c for c in chosen if c['id'] in priority_ids]
        groups, positions, blocked = (priority, fair), [0, 0], [False, False]
        fair_first = self.state.get('case_feed_fair_first') is True
        turn = 1 if fair_first else 0
        next_after, unservable, emitted = None, set(), set()
        while True:
            available = [i for i in (0, 1) if not blocked[i] and positions[i] < len(groups[i])]
            if not available:
                break
            if turn not in available:
                turn = available[0]
            group = turn
            case = groups[group][positions[group]]
            positions[group] += 1
            turn = 1 - group
            cid = case['id']
            if cid in emitted:
                if group == 1:
                    next_after = cid                         # already delivered by the priority group
                continue
            if cid not in views:
                views[cid] = self.view(case, items)
            row = views[cid]
            alone = {**doc, 'cases': [row], 'more': total - 1}
            if len(_encode(alone)) > MAX_CASES_BYTES:
                unservable.add(cid)                         # explicit omission; cannot block representable peers
                if group == 1:
                    next_after = cid
                continue
            proposed = {**doc, 'cases': doc['cases'] + [row], 'more': doc['more'] - 1}
            if len(_encode(proposed)) > MAX_CASES_BYTES:
                # Do not skip a representable fair row just because this packet
                # is full. It gets first use on the next fair-first read.
                blocked[group] = True
                continue
            doc = proposed
            emitted.add(cid)
            if group == 1:
                next_after = cid
        rank = {c['id']: i for i, c in enumerate(chosen)}
        doc['cases'].sort(key=lambda c: rank[c['id']])         # preserve priority order among emitted rows
        if next_after is not None:
            self.state['case_feed_after'] = next_after
        self.state['case_feed_fair_first'] = not fair_first
        self.state['case_rows_unservable_last_read'] = len(unservable)
        return doc

    def _repair(self, header, body, now, held, cases):
        if held:
            return self._refuse(header, 'SYSTEMS_AI_HELD', now)
        if self.state['stored'] >= REPAIRS_PER_DAY:
            return self._refuse(header, 'REPAIR_DAILY_LIMIT', now)
        if len(body) > MAX_REPAIR_BYTES:
            return self._refuse(header, 'REPAIR_TOO_LARGE', now)
        try:
            record = parse(body)
            repair_record.validate(record)
        except repair_record.RepairHold as hold:
            return self._refuse(header, str(hold), now)
        except (ValueError, RecursionError):
            return self._refuse(header, 'REPAIR_CONTRACT', now)
        case = cases.state['cases'].get(record['case'])
        if case is None:
            return self._refuse(header, 'UNKNOWN_CASE', now)
        if record['ticket'] != header['ticket'] or record['seq'] != header['seq']:
            return self._refuse(header, 'REPAIR_BINDING_MISMATCH', now)    # the record is bound to its signed envelope
        rev = self.revs[case['id']]['rev']
        if record['rev'] != rev:
            return self._refuse(header, 'REPAIR_REV_CONFLICT', now)        # compare-and-set: never overwrite newer
        for name in repair_record.SYSTEMS_AI_MEASURES:
            if record['obligations'][name]['status'] != case['checks'].get(name, 'UNVERIFIED'):
                return self._refuse(header, 'REPAIR_OBLIGATION_OWNER', now)
        before = case.get('repair')
        case['repair'] = record                                            # only the repair slot; rev unchanged
        try:
            if len(_encode(cases.state)) > STATE_BUDGET_BYTES:
                raise ValueError
            self.store.put('cases:state', cases.state)                     # stored before the answer says so
        except ValueError:
            case['repair'] = before
            return self._refuse(header, 'REPAIR_STORE_FULL', now)
        except Exception:
            case['repair'] = before
            raise
        self.state['stored'] += 1
        self.last['repair_at'] = int(now)
        return self._answer(header, {'schema': RESULT_SCHEMA, 'stored': True, 'case': case['id'], 'rev': rev}, now)

    # ------------------------------------------------------------ what the page shows
    def report(self):
        unservable = self.state.get('case_rows_unservable_last_read')
        if type(unservable) is not int or not 0 <= unservable <= MAX_CASES:
            unservable = None
        churn = self.state.get('churn') or {'total': 0}
        return {'revision_churn': churn['total'], 'revision_churn_last_day': [churn.get('day'), churn.get('today', 0)],
                'revision_churn_last': churn.get('last'),
                'enabled': self.key is not None, 'cases_read_at': self.last['cases_at'],
                'repair_stored_at': self.last['repair_at'], 'stored_today': self.state['stored'],
                'stored_per_day_max': REPAIRS_PER_DAY, 'refusals': list(self.last['refusals']),
                'case_rows_unservable_last_read': unservable,
                'control_authority': 'NONE'}
