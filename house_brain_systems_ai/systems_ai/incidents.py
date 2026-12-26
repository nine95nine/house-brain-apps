"""Problems -> incidents (S1), home-service error budgets (S2), what changed (S4).

A problem is a fingerprinted condition seen in one slow cycle. One owner per problem: anything
Maintenance already reports stays Maintenance's (it is counted here, never raised again).
Flapping problems are held back with Nagios-style hysteresis; a parent problem (Core or the
Supervisor unreachable) hides the problems it explains. Problems that open close together form one
incident with a timeline, the changes seen in the 24 hours before it, and, once closed, a draft
postmortem whose causes are marked as hypotheses. Nothing here sends a message or acts.
"""
import hashlib

FLAP_WINDOW = 21
FLAP_HIGH = .5
FLAP_LOW = .25
GROUP_S = 900
CLOSE_AFTER_S = 900
CHANGE_LOOKBACK_S = 86400
KEEP_INCIDENTS = 60
KEEP_CHANGES = 200
SLO_TARGET = .995
SLO_DAYS = 30
SEVERITY = ('INFO', 'WARNING', 'ERROR', 'CRITICAL')
NOISE_DAYS = 7
NOISE_MARGIN_S = 60
DETAIL_ITEMS = 6
DETAIL_CHARS = 64
# A child problem is hidden while its parent is open (inhibition).
PARENTS = {'CORE_API_UNREADABLE': ('HA:', 'LOG:', 'REPAIRS:', 'DB:', 'KILL:', 'MEM:', 'MAINT:'),
           'SUPERVISOR_UNREADABLE': ('APP:', 'DISK:', 'BACKUP:')}


def fingerprint(key):
    return hashlib.sha256(key.encode()).hexdigest()[:12]


def opened(problem, now):
    """The timeline row for a problem's first sight. 0.3.21: the first read's reasons (detail) are kept with it, so
    the cause is still there after the App has recovered; short strings only, at most 6."""
    row = {'at': now, 'event': 'OPENED', 'key': problem['key'], 'reason': problem['reason']}
    detail = [d[:DETAIL_CHARS] for d in problem.get('detail') or [] if isinstance(d, str)][:DETAIL_ITEMS]
    if detail:
        row['detail'] = detail
    return row


def flap_change(history):
    """Nagios percent state change, weighted 0.8 (oldest) to 1.2 (newest), over the last 21 states."""
    h = history[-FLAP_WINDOW:]
    if len(h) < 2:
        return 0.
    changes = [h[i] != h[i - 1] for i in range(1, len(h))]
    weights = [.8 + .4 * i / max(1, len(changes) - 1) for i in range(len(changes))]
    return sum(w for w, c in zip(weights, changes) if c) / sum(weights)


def accepted_info(p):
    """0.3.28 (P-L2, owner pop-up "Quiet but counted"): an owner-accepted row (runtime.ACCEPTED_HEALTH_REASONS) that
    is still INFO. Both conditions: a row that lost its acceptance, worsened, or comes from an older version without
    the key counts as usual (docs/validation/FAMILY_WORD_WATCH_DESIGN_REVIEW_2026-11-28.md F5, F6). One rule for the
    family word (health.word_problems) and the investigation pause (Investigations.update)."""
    return isinstance(p, dict) and p.get('accepted') is True and p.get('severity') == 'INFO'


class Incidents:
    def __init__(self, store):
        self.store = store
        self.state = store.get('incidents:state', {'history': {}, 'flapping': [], 'open': {}, 'incidents': [],
                                                   'changes': [], 'slo': {}})

    # -- changes (S4) ---------------------------------------------------------------------
    def change(self, now, kind, subject, before, after):
        self.state['changes'].append({'at': now, 'kind': kind, 'subject': subject, 'before': before, 'after': after})
        self.state['changes'] = self.state['changes'][-KEEP_CHANGES:]

    def related_changes(self, start):
        return [c for c in self.state['changes'] if start - CHANGE_LOOKBACK_S <= c['at'] <= start]

    def put_right(self, fix):
        """0.3.43: what was noted on a wrong clock (archive.Fix)."""
        st = self.state
        for p in st['open'].values():
            fix.row(p, 'since', 'last_seen')
        for inc in st['incidents']:
            post = inc.get('postmortem') or {}
            for row in inc['timeline'] + inc['related_changes'] + (post.get('timeline') or []) \
                    + (post.get('possible_related_changes') or []):
                fix.row(row, 'at')
            fix.row(inc, 'opened_at', 'last_open_at', 'closed_at')
        for change in st['changes']:
            fix.row(change, 'at')
        for service, s in st['slo'].items():
            s['recent'] = [[fix(at), ok] for at, ok in s['recent']]
            if fix.back:
                fix.days('slo:' + service, s['days'], lambda d: int(d) > int(fix.now // 86400))
        self.store.put('incidents:state', st)

    # -- problems (S1) ----------------------------------------------------------------------
    def update(self, problems, now):
        """problems: {key: {'severity','reason','subject','owner'}} seen this cycle."""
        st = self.state
        keys = set(problems)
        for key in set(st['history']) | keys:
            st['history'][key] = (st['history'].get(key, []) + [key in keys])[-FLAP_WINDOW:]
            if not any(st['history'][key]):
                st['history'].pop(key)
        flapping = set(st['flapping'])
        for key, h in st['history'].items():
            change = flap_change(h)
            if key not in flapping and change > FLAP_HIGH:
                flapping.add(key)
            elif key in flapping and change < FLAP_LOW:
                flapping.discard(key)
        flapping &= set(st['history'])
        st['flapping'] = sorted(flapping)
        parents = {p for p in PARENTS if p in keys}
        hidden = {k for k in keys for p in parents for prefix in PARENTS[p] if k.startswith(prefix)}
        shown = {k: v for k, v in problems.items() if k not in hidden}
        # Open / keep / close problems; a flapping problem stays open (as FLAPPING) while it flaps.
        open_ = st['open']
        for key, p in shown.items():
            if key not in open_:
                open_[key] = {**p, 'key': key, 'id': fingerprint(key), 'since': now, 'last_seen': now,
                              'incident': None}
            else:
                was = open_[key]['severity']
                open_[key].update(p, last_seen=now)
                if SEVERITY.index(p['severity']) > SEVERITY.index(was):
                    self._worsened(open_[key], now)      # 0.3.21: a blip that did not recover is an ERROR case
        for key in list(open_):
            if key in shown or key in flapping:
                continue
            if now - open_[key]['last_seen'] >= CLOSE_AFTER_S or key in hidden:
                self._close_problem(open_.pop(key), now)
        for key, p in open_.items():
            p['flapping'] = key in flapping
            if p['incident'] is None:
                p['incident'] = self._join(p, now)
        self._close_incidents(now)
        self.store.put('incidents:state', st)
        return {'open': sorted(open_.values(), key=lambda p: (-SEVERITY.index(p['severity']), p['since'])),
                'hidden_by_parent': sorted(hidden), 'flapping': st['flapping']}

    def _join(self, problem, now):
        for inc in reversed(self.state['incidents']):
            if inc['closed_at'] is None and now - inc['last_open_at'] <= GROUP_S:
                inc['problems'].append(problem['key'])
                inc['last_open_at'] = now
                inc['timeline'].append(opened(problem, now))
                inc['severity'] = max(inc['severity'], problem['severity'], key=SEVERITY.index)
                return inc['id']
        inc = {'id': fingerprint(f"{problem['key']}{now}"), 'opened_at': now, 'last_open_at': now, 'closed_at': None,
               'severity': problem['severity'], 'problems': [problem['key']],
               'timeline': [opened(problem, now)],
               'related_changes': self.related_changes(now), 'postmortem': None}
        self.state['incidents'].append(inc)
        self.state['incidents'] = self.state['incidents'][-KEEP_INCIDENTS:]
        return inc['id']

    def _worsened(self, problem, now):
        """An open problem's severity went up: its incident's severity follows and the timeline says so."""
        for inc in self.state['incidents']:
            if inc['id'] == problem.get('incident') and inc['closed_at'] is None:
                inc['timeline'].append({**opened(problem, now), 'event': 'WORSENED'})
                inc['severity'] = max(inc['severity'], problem['severity'], key=SEVERITY.index)

    def _close_problem(self, problem, now):
        for inc in self.state['incidents']:
            if inc['id'] == problem.get('incident'):
                inc['timeline'].append({'at': now, 'event': 'CLEARED', 'key': problem['key'], 'reason': problem['reason']})

    def _close_incidents(self, now):
        live = {p['incident'] for p in self.state['open'].values()}
        for inc in self.state['incidents']:
            if inc['closed_at'] is None and inc['id'] not in live:
                inc['closed_at'] = now
                inc['postmortem'] = postmortem(inc)

    # -- error budgets (S2) -----------------------------------------------------------------
    def slo(self, service, ok, now):
        """One good/bad sample per slow cycle; unknown counts as bad (unknown is never OK)."""
        s = self.state['slo'].setdefault(service, {'days': {}, 'recent': []})
        day = str(int(now // 86400))
        good, bad = s['days'].get(day, [0, 0])
        s['days'][day] = [good + (ok is True), bad + (ok is not True)]
        for d in sorted(s['days'], key=int)[:-SLO_DAYS]:
            s['days'].pop(d)
        s['recent'] = [r for r in s['recent'] if r[0] >= now - 6 * 3600] + [[now, ok is True]]

    def slo_report(self, now):
        out = {}
        budget = 1 - SLO_TARGET
        for service, s in sorted(self.state['slo'].items()):
            good = sum(v[0] for v in s['days'].values())
            bad = sum(v[1] for v in s['days'].values())
            total = good + bad
            def burn(window):
                rows = [r for r in s['recent'] if r[0] >= now - window]
                return (sum(not r[1] for r in rows) / len(rows)) / budget if rows else None
            fast, slow = burn(3600), burn(6 * 3600)
            used = (bad / total) / budget if total else None
            out[service] = {'availability': good / total if total else None, 'target': SLO_TARGET,
                            'budget_used': used, 'burn_1h': fast, 'burn_6h': slow,
                            'alert': bool(fast is not None and slow is not None and
                                          ((fast >= 14.4 and slow >= 14.4) or (slow >= 6 and fast >= 6))),
                            'days': len(s['days'])}
        return out

    def noise(self, now, slow_s):
        """0.3.21: cases closed in the last 7 days that lasted about one slow read (slow read + close delay + 60 s)
        with a single problem. A count over what is already stored: a measure of this App crying wolf."""
        limit = slow_s + CLOSE_AFTER_S + NOISE_MARGIN_S
        closed = [i for i in self.state['incidents'] if i['closed_at'] is not None
                  and now - i['closed_at'] <= NOISE_DAYS * 86400]
        single = [i for i in closed if len(i['problems']) == 1 and i['closed_at'] - i['opened_at'] <= limit]
        return {'days': NOISE_DAYS, 'closed': len(closed), 'single_read': len(single),
                'single_read_error': sum(i['severity'] in ('ERROR', 'CRITICAL') for i in single),
                'max_seconds': limit, 'kept_incidents': KEEP_INCIDENTS}

    def recent(self, limit=10):
        return list(reversed(self.state['incidents']))[:limit]


def postmortem(inc):
    """A blameless draft from the incident record; causes are hypotheses, never conclusions."""
    minutes = round((inc['closed_at'] - inc['opened_at']) / 60)
    changes = inc['related_changes'][-5:]
    return {'summary': f"{len(inc['problems'])} related problem(s), {inc['severity']}, about {minutes} min.",
            'timeline': inc['timeline'][-30:],
            'possible_related_changes': changes,
            'cause': ('HYPOTHESIS: ' + '; '.join(f"{c['kind']} {c['subject']}" for c in changes)) if changes
            else 'UNKNOWN: no change was seen in the 24 h before.',
            'actions': 'Review on the Systems AI page; any fix goes through Maintenance after your Approve.'}
