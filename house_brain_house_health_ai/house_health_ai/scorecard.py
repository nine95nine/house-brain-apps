"""The shadow scorecard (design R1 §5). Counted, never executed: a met bar only makes a YAML retirement
eligible for its own owner pop-up; a failed bar keeps the YAML package live.

| Measure | Against | Bar |
| room baseline mean per period | Learning 1.4-R5 (the current period's `_baseline`) | EACH of the 30 cells (5 rooms x 6 periods): median difference <= 0.2 °F and 95th percentile <= 0.5 °F, over 14 full days (each with >= 18 hourly samples for every room) |
| outage class | NOA 1.0 `sensor.house_brain_network_outage_class` | same class in every natural outage (>= 3), no POWER called ISP |
| due dates | Predictive Maintenance 2.3 | 0 unexplained, over >= 14 compared days (a day with PM_MISSING is not compared) |
| UPS retention | the next natural outage's measured runtime | within ±15 % on each of the last 3 scored events (>= 3 needed) |

0.1.2 (MB-FABRIC-153 A2) tightened the room, due-date and UPS bars to the per-cell retirement card of
docs/validation/AI_FAMILY_LEFTOVERS_DESIGN_REVIEW_2026-11-15.md §7 D: a pooled median, one day of due dates or
one scored power cut could read MET on too little evidence. The pooled median is still shown, never used as the bar.
"""
import math
from statistics import median

from .entities import PERIODS, ROOMS

from .outage import scorecard as outage_scorecard
from .series import local, local_day
from .ups import PREDICTION_TOLERANCE

ROOM_BAR_F = 0.2
ROOM_P95_F = 0.5
ROOM_DAYS = 14
ROOM_DAY_SAMPLES = 18      # hourly samples a full day needs, for every room
PM_DAYS = 14
UPS_EVENTS = 3
KEEP_DAYS = 21
KEEP_EPISODES = 200


def period_of_hour(hour):
    """The Learning period slug for a local hour."""
    return next(slug for slug, _, lo, hi in PERIODS if lo <= hour < hi)


def percentile(values, q):
    """Nearest-rank percentile (q in 0..1) of a non-empty list."""
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(q * len(ordered)) - 1))]


class Scorecard:
    def __init__(self, store):
        self.store = store
        self.book = store.get('scorecard', {'rooms': {}, 'episodes': [], 'pm': {}, 'ups': {'prediction': None,
                                                                                           'scored': []},
                                            'noa_port': {'same': 0, 'different': 0, 'last_different': []}})

    def save(self):
        self.store.put('scorecard', self.book)

    # -- rooms ------------------------------------------------------------------------------------
    def rooms(self, now, views, live_baselines):
        """At most one sample per room per local hour: |ours - Learning's current-period baseline|."""
        day, hour = local_day(now), local(now).hour
        rows = self.book['rooms'].setdefault(day, {})
        for room, view in views.items():
            theirs = live_baselines.get(room)
            key = f'{room}:{hour}'
            if key in rows or view.get('baseline') is None or theirs is None:
                continue
            rows[key] = round(abs(view['baseline'] - theirs), 3)
        for old in sorted(self.book['rooms'])[:-KEEP_DAYS]:
            self.book['rooms'].pop(old)

    def _full(self, day):
        """True when every room has at least ROOM_DAY_SAMPLES hourly samples on that day."""
        rows = self.book['rooms'].get(day) or {}
        return all(sum(1 for key in rows if key.split(':', 1)[0] == room) >= ROOM_DAY_SAMPLES for room in ROOMS)

    def rooms_report(self, now):
        """The per-cell bar over the last ROOM_DAYS full, complete days (today is never complete)."""
        today = local_day(now)
        full = [d for d in sorted(self.book['rooms']) if d < today and self._full(d)][-ROOM_DAYS:]
        cells = {f'{room}:{slug}': [] for room in ROOMS for slug, *_ in PERIODS}
        for day in full:
            for key, diff in self.book['rooms'][day].items():
                room, _, hour = key.partition(':')
                cell = f'{room}:{period_of_hour(int(hour))}'
                if cell in cells:
                    cells[cell].append(diff)
        report = {}
        for cell, diffs in cells.items():
            if not diffs:
                report[cell] = {'samples': 0, 'median_f': None, 'p95_f': None, 'met': None}
                continue
            mid, p95 = round(median(diffs), 3), round(percentile(diffs, 0.95), 3)
            report[cell] = {'samples': len(diffs), 'median_f': mid, 'p95_f': p95,
                            'met': mid <= ROOM_BAR_F and p95 <= ROOM_P95_F}
        pooled = [v for d in self.book['rooms'] if d <= today for v in self.book['rooms'][d].values()]
        judged = [c for c in report.values() if c['met'] is not None]
        if len(full) < ROOM_DAYS or len(judged) < len(report):
            status = 'WAITING'
        else:
            status = 'MET' if all(c['met'] for c in judged) else 'NOT_MET'
        return {'samples': len(pooled), 'days': len(full), 'full_days_needed': ROOM_DAYS,
                'median_diff_f': round(median(pooled), 3) if pooled else None, 'status': status,
                'bar_f': ROOM_BAR_F, 'bar_p95_f': ROOM_P95_F, 'samples_per_day_needed': ROOM_DAY_SAMPLES,
                'cells_met': sum(1 for c in judged if c['met']), 'cells': report}

    # -- outage ------------------------------------------------------------------------------------
    def noa_port(self, ours, live):
        """Minute by minute: the exact NOA 1.0 port against the live NOA sensor (proves the port)."""
        if not isinstance(live, str) or live in ('unknown', 'unavailable', ''):
            return
        port = self.book['noa_port']
        if ours == live:
            port['same'] += 1
        else:
            port['different'] += 1
            port['last_different'] = (port['last_different'] + [{'ours': ours, 'live': live[:40]}])[-5:]

    def episode(self, record):
        self.book['episodes'] = (self.book['episodes'] + [record])[-KEEP_EPISODES:]

    # -- due dates ---------------------------------------------------------------------------------
    def pm(self, now, parity):
        self.book['pm'][local_day(now)] = parity
        for old in sorted(self.book['pm'])[:-KEEP_DAYS]:
            self.book['pm'].pop(old)

    def pm_report(self):
        days = list(self.book['pm'].values())
        results = [r['result'] for d in days for r in d.values()]
        unexplained = sum(r == 'UNEXPLAINED' for r in results)
        compared = sum(r != 'PM_MISSING' for r in results)
        # A compared day: every item compared (no PM_MISSING) on that day.
        compared_days = sum(1 for d in days if d and all(r.get('result') != 'PM_MISSING' for r in d.values()))
        status = 'NOT_MET' if unexplained else 'MET' if compared_days >= PM_DAYS else 'WAITING'
        return {'days': len(days), 'compared': compared, 'same': sum(r == 'SAME' for r in results),
                'named': sum(r not in ('SAME', 'UNEXPLAINED', 'PM_MISSING') for r in results),
                'unexplained': unexplained, 'compared_days': compared_days, 'compared_days_needed': PM_DAYS,
                'status': status}

    # -- UPS ---------------------------------------------------------------------------------------
    def ups(self, now, view, predicted):
        """Freeze a prediction before the next natural event; score it on the first measured event after it."""
        book = self.book['ups']
        pred = book['prediction']
        if pred is not None:
            nxt = next((e for e in view.get('events', []) if e['start'] > pred['made_at']
                        and e.get('projected_full_min') is not None and e.get('status') == 'MEASURED'), None)
            if nxt is not None:
                error = abs(nxt['projected_full_min'] - pred['full_min']) / nxt['projected_full_min']
                book['scored'] = (book['scored'] + [{'event_start': nxt['start'], 'predicted': pred['full_min'],
                                                     'measured': nxt['projected_full_min'],
                                                     'within': error <= PREDICTION_TOLERANCE}])[-50:]
                pred = None
        if pred is None and not view.get('on_battery_now'):
            pred = {'made_at': now, 'full_min': predicted}
        book['prediction'] = pred

    def ups_report(self):
        scored = self.book['ups']['scored']
        if not scored:
            return {'scored': 0, 'status': 'WAITING', 'prediction': self.book['ups']['prediction']}
        last = scored[-UPS_EVENTS:]
        status = ('NOT_MET' if not scored[-1]['within'] else 'WAITING' if len(scored) < UPS_EVENTS
                  else 'MET' if all(s['within'] for s in last) else 'NOT_MET')
        return {'scored': len(scored), 'within': sum(s['within'] for s in scored), 'last': scored[-1],
                'scored_needed': UPS_EVENTS, 'status': status, 'prediction': self.book['ups']['prediction']}

    def report(self, now):
        port = self.book['noa_port']
        return {'rooms': self.rooms_report(now), 'outage': {**outage_scorecard(self.book['episodes']),
                                                              'last': self.book['episodes'][-5:]},
                'noa_port_minutes': {'same': port['same'], 'different': port['different'],
                                     'last_different': port['last_different']},
                'due_dates': self.pm_report(), 'ups': self.ups_report()}
