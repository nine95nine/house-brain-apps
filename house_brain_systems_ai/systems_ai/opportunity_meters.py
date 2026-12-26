"""B0 zero-call T2/Sentinel observations; UNKNOWN is never demand evidence."""
from datetime import datetime, timedelta, timezone
import math
import sqlite3

from . import investigation_packet as packet

PHOENIX = timezone(timedelta(hours=-7))
DAY = 86400
WINDOW = 30
MAX_GAP = 180


def day_at(now):
    return datetime.fromtimestamp(now, PHOENIX).strftime('%Y-%m-%d')


def start_of(day):
    return datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=PHOENIX).timestamp()


class OpportunityMeters:
    def __init__(self, store, archive, sources):
        self.store, self.archive = store, archive
        self.sources = tuple(sources)
        self.state = store.get('b0:opportunity_meters', {'days': {}, 'waiting': {}, 'last_at': None})
        self.error = None

    def put_right(self, fix):
        """0.3.43: a clock put back is a gap in today, not the end of the count; days that have not begun are kept aside."""
        self.state['waiting'] = {k: fix(at) for k, at in self.state['waiting'].items()}
        self.state['last_at'] = fix(self.state['last_at'])
        if fix.back:
            fix.days('opportunity_meters', self.state['days'])
            if day_at(fix.now) in self.state['days']:
                self.state['days'][day_at(fix.now)]['gap'] = True
        self.store.put('b0:opportunity_meters', self.state)

    def observe(self, now, investigations, radar_sources, *, held, t1=None, pickup=None):
        """No availability or pickup is inferred from silence. Missing inputs stay UNKNOWN.

        A8 can later supply its measured pickup receipts; A7 can supply measured
        T1 state. Current B0 runtime supplies neither. A failure day requires a
        complete unheld observation day; missed days do not become failed feeds.
        """
        if type(now) not in (int, float) or not math.isfinite(now) or now < 0 or type(held) is not bool:
            raise ValueError('METER_INPUT_REFUSED')
        last = self.state['last_at']
        if last is not None and now < last:
            self.error = 'METER_CLOCK_REGRESSED'
            return self.report(now)
        self.error = None
        days = self.state['days']
        day = day_at(now)
        row = days.setdefault(day, {'first': now, 'last': now, 'gap': False, 'held': False,
                                    'good': [], 'would_fire': [], 'unknown': []})
        row['gap'] |= last is not None and now-last > MAX_GAP
        row['last'] = now
        row['held'] |= held
        for name in self.sources:
            stamp = (radar_sources.get(name) or {}).get('last_good_at')
            if type(stamp) in (int, float) and start_of(day) <= stamp <= now and name not in row['good']:
                row['good'].append(name)
        waiting = self.state['waiting']
        active = set()
        unknown, would_fire = set(row['unknown']), set(row['would_fire'])
        for inv in investigations.values():
            if inv.get('closed_at') is not None or inv.get('status') not in ('NEEDS_ENGINEER', 'STALLED'):
                continue
            cid = inv.get('case')
            if type(cid) is not str:
                continue
            active.add(cid)
            if not held:
                waiting.setdefault(cid, now)
            if cid not in waiting or now-waiting[cid] <= 72*3600:
                continue
            model = (t1 or {}).get(cid, 'UNKNOWN')
            picked = (pickup or {}).get(cid)
            if model not in ('OFF', 'ABSTAINED', 'ANSWERED') or type(picked) is not bool:
                if cid not in unknown:
                    row['unknown'].append(cid)
                    unknown.add(cid)
            elif not held and picked is False and model in ('OFF', 'ABSTAINED') and cid not in would_fire:
                row['would_fire'].append(cid)
                would_fire.add(cid)
        # Transient waiting cache only; the day records preserve measured counts.
        self.state['waiting'] = {k: v for k, v in waiting.items() if k in active}
        self.state['last_at'] = now
        cutoff = start_of(day)-WINDOW*DAY
        # Use the existing day archive and readback before shrinking hot state.
        # Archive failure leaves the original stored KV intact and reports a hold.
        try:
            with self.store.db:
                for old in sorted(list(days)):
                    if start_of(old) < cutoff:
                        raw = packet.wire(days[old])
                        self.archive.append('onm-opportunity-day-v1', old, old, raw, packet.digest(days[old]))
                        days.pop(old)
                payload = packet.wire(self.state)
                # Preserve Store.put's existing per-value bound inside this
                # archive transaction; oversize must roll back archive too.
                if len(payload) > 2_000_000:
                    raise ValueError('STATE_TOO_LARGE')
                self.store.db.execute('INSERT OR REPLACE INTO kv VALUES (?,?)',
                                      ('b0:opportunity_meters', payload))
        except (ValueError, OSError, sqlite3.Error):
            # Restore the durable original; never carry an uncommitted deletion
            # into the next successful write after a full/corrupt archive.
            self.state = self.store.get('b0:opportunity_meters', {'days': {}, 'waiting': {}, 'last_at': None})
            self.error = 'METER_ARCHIVE_BLOCKED'
        return self.report(now)

    def report(self, now):
        today = start_of(day_at(now))
        window = [day_at(today-i*DAY) for i in range(1, WINDOW+1)]
        observations = [self.state['days'][d] for d in window if d in self.state['days']]
        complete = [r for d in window if (r := self.state['days'].get(d)) and
                    r['first'] <= start_of(d)+MAX_GAP and r['last'] >= start_of(d)+DAY-MAX_GAP
                    and not r['gap'] and not r['held']]
        sources = {n: {'no_good_days': sum(n not in r['good'] for r in complete),
                       'observed_days': len(complete), 'unknown_days': WINDOW-len(complete)} for n in self.sources}
        current = self.state['days'].get(day_at(now), {})
        return {'status': self.error or 'OBSERVING', 'window_days': WINDOW,
                't2': {'would_fire_case_days': sum(len(r['would_fire']) for r in observations),
                       'unknown_case_days': sum(len(r['unknown']) for r in observations),
                       'today_would_fire': len(current.get('would_fire', [])),
                       'today_unknown': len(current.get('unknown', [])),
                       'availability_pickup_inputs': 'NOT_CONNECTED'},
                'sentinel': sources, 'external_calls': 0, 'authority': 'NONE'}
