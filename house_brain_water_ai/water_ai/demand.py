"""Stage A watering ratio (0.2.0; 0.2.1 bridges short valve gaps, keeps rain delays per zone): each zone's Orbit-reported gallons against the week's weather.

Pure calculation, no I/O: the same stored days always give the same states, so a later review can
replay them with other values (build review 2026-12-14, section 5).

Per zone and complete local day D (Arizona time):
1. ET0_7d = mean of the daily ET0 values present in D-6..D x 7, needing at least 6 of the 7 days.
   A day's ET0 is the median of the good stations (value present, not flagged for review); fewer
   than 2 good stations and the day is missing.
2. rain_eff_7d = 0: the house has no rain gauge. Rain is used only as a veto (step 8).
3. demand_7d = max(ET0_7d - rain_eff_7d, 0.05 in).
4. The zone's 7 days must all be complete (every run reported by Orbit, the valve read all day). From 0.2.1 a
   short valve gap (Home Assistant or B-hyve reconnecting, at most 15 minutes, 30 in a day) does not blind the
   day when the valve read `closed` on both sides and Orbit's total stayed exactly flat from the gap until the
   next seen run or 3 hours later. Water hidden in such a gap could only be missed if Orbit reported it more
   than 3 hours late, the same limit a seen run's gallons have; if a seen run comes first, the water is counted
   with that run (possibly on the next day).
5. index = gallons_7d / demand_7d.
6. Baseline = median index of the scored days D-28..D-1, needing 21; a baseline of 0 is NOT_WATERING
   when the index is 0 too, else LEARNING.
7. ratio = index / baseline. OVER above 1.40 (leaves below 1.25), UNDER below 0.60 (leaves above 0.75),
   else OK; a new state needs 2 scored days in a row; a day that is not scored resets the count.
8. A shown UNDER in a week with possible rain (a station at or above 0.10 in, or this zone's own B-hyve rain
   delay on) is RAIN_POSSIBLE instead. Rain never causes any other state.
States are words for a person, never a command: B-hyve keeps every control.
"""
import bisect
from datetime import date, timedelta
import math
import statistics

from .entities import ZONES, zone_ids
from .series import local_day, local_midnight
from .yard import AFTER_RUN_S, MOVING, run_list

DAYS = 7
MIN_ET0_DAYS = 6
MIN_STATIONS = 2
FLOOR_IN = 0.05
BASE_DAYS = 28
MIN_BASE = 21
OVER_IN, OVER_OUT = 1.40, 1.25
UNDER_IN, UNDER_OUT = 0.60, 0.75
CONFIRM = 2
RAIN_MARK_IN = 0.10
HISTORY_KEEP = 14
BRIDGE_S = 15 * 60         # longest valve gap that can be bridged (0.2.1)
DAY_BRIDGE_S = 30 * 60     # most bridged time in one day (review F2: many short gaps are not one short gap)
READ_WORDS = ('open', 'closed') + MOVING
TEXT = {'OK': 'about usual for this week\'s weather',
        'OVER': 'more water than usual for this week\'s weather',
        'UNDER': 'less water than usual for this week\'s weather',
        'RAIN_POSSIBLE': 'less water than usual, but it may have rained this week',
        'NOT_WATERING': 'not watered in the last 4 weeks',
        'LEARNING': 'still learning this zone\'s usual watering',
        'HOLD': 'not scored today'}


def shift(day, n):
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


def daily_weather(by_day):
    """{day: {station: rec}} -> {day: summary}. Rain is a range, never averaged."""
    out = {}
    for day, stations in by_day.items():
        good = [r for r in stations.values() if not r.get('needs_review')]
        pm = sorted(r['eto_pm'] for r in good if r.get('eto_pm') is not None)
        az = sorted(r['eto_azmet'] for r in good if r.get('eto_azmet') is not None)
        rain = sorted(r['rain'] for r in good if r.get('rain') is not None)
        out[day] = {'et0': round(statistics.median(pm), 3) if len(pm) >= MIN_STATIONS else None,
                    'et0_azmet': round(statistics.median(az), 3) if len(az) >= MIN_STATIONS else None,
                    'stations': len(pm), 'spread': round(pm[-1] - pm[0], 3) if len(pm) >= MIN_STATIONS else None,
                    'rain_min': rain[0] if rain else None, 'rain_max': rain[-1] if rain else None}
    return out


def zone_days(series, first_day, last_day, now):
    """{zone: {day: {'gallons', 'complete', 'reason'}}} and {zone: set of days with that zone's rain delay on}."""
    since = local_midnight(first_day) - 86400          # a run that started the evening before is seen whole
    out, delay_days = {}, {}
    days = []
    d = first_day
    while d <= last_day:
        days.append(d)
        d = shift(d, 1)
    for zone, stem, total in ZONES:
        ids = zone_ids(stem)
        valve = series.points(ids['valve'][0], since)
        totals = series.points(total, since)
        runs = run_list(valve, totals, now)
        rain = series.points(ids['rain_delay'][0], since)
        delay_days[zone] = {day for day in days
                            if delay_on(rain, local_midnight(day), local_midnight(shift(day, 1)))}
        readable = readable_days(valve, totals, runs, days, now)
        per = {}
        for day in days:
            a, b = local_midnight(day), local_midnight(shift(day, 1))
            mine = [r for r in runs if a <= r['start'] < b]
            if not readable[day]:
                per[day] = {'gallons': None, 'complete': False, 'reason': 'VALVE_NOT_READ'}
            elif any(r.get('status') != 'OK' for r in mine):
                per[day] = {'gallons': None, 'complete': False, 'reason': 'GALLONS_INCOMPLETE'}
            else:
                per[day] = {'gallons': round(sum(r['gallons'] for r in mine), 2), 'complete': True, 'reason': None}
        out[zone] = per
    return out, delay_days


def gaps(valve_points):
    """Spans where the valve read nothing usable: [(start, end or None, word before or None, word after or None)]."""
    out, word, start, before = [], None, None, None
    for t, _, w in valve_points:
        good = w in READ_WORDS
        if start is None and not good:
            start, before = t, word
        elif start is not None and good:
            out.append((start, t, before, w))
            start = None
        if good:
            word = w
    if start is not None:
        out.append((start, None, before, None))
    return out


def bridged(span, totals, times, runs, starts, now):
    """True when a gap cannot hide water from the 7-day sum (review 2026-12-14, F1 to F5): at most 15 minutes,
    `closed` on both sides, and every number Orbit's total reports from the gap until the next seen run (or 3 hours
    after the gap, the same wait a run's own gallons get) equals the number before it. A total that drops (a
    reset after a restart) is not flat either. Water that an earlier run's own window would count for that run
    is that run's, as run_list counts it, so the check starts where that window ends."""
    start, end, before, after = span
    if end is None or end - start > BRIDGE_S or before != 'closed' or after != 'closed':
        return False
    i = bisect.bisect_left(starts, end)
    nxt = starts[i] if i < len(starts) else math.inf
    limit = min(nxt, end + AFTER_RUN_S)
    if limit > now:
        return False                                   # not settled yet: Orbit's total can rise late
    frm = start
    j = bisect.bisect_left(starts, start) - 1
    if j >= 0 and runs[j].get('end') is not None:
        frm = max(start, min(runs[j]['end'] + AFTER_RUN_S, nxt))
    if frm >= limit:
        return True                                    # the earlier run's window counts all of it
    k = bisect.bisect_right(times, frm)
    first = next((v for _, v, _ in reversed(totals[:k]) if v is not None), None)
    if first is None:
        return False
    return all(v is None or v == first for _, v, _ in totals[k:bisect.bisect_right(times, limit)])


def readable_days(valve_points, totals, runs, days, now):
    """{day: True when the valve was read all day} for each local day (0.2.1). A day needs a reading before it
    began, and every gap that touches it bridged, with at most 30 minutes bridged in the day."""
    spans = gaps(valve_points)
    times = [t for t, _, _ in totals]
    starts = [r['start'] for r in runs]
    ok = [bridged(s, totals, times, runs, starts, now) for s in spans]
    ends = [math.inf if s[1] is None else s[1] for s in spans]
    span_starts = [s[0] for s in spans]
    first_read = next((t for t, _, w in valve_points if w in READ_WORDS), None)
    out = {}
    for day in days:
        a, b = local_midnight(day), local_midnight(shift(day, 1))
        if first_read is None or first_read > a:
            out[day] = False                           # never read before the day began
            continue
        lo, hi = bisect.bisect_right(ends, a), bisect.bisect_left(span_starts, b)
        touching = range(lo, hi)
        out[day] = (all(ok[n] for n in touching)
                    and sum(min(ends[n], b) - max(span_starts[n], a) for n in touching) <= DAY_BRIDGE_S)
    return out


def delay_on(points, a, b):
    """True when a B-hyve rain delay read `on` at any time in [a, b)."""
    word = None
    for t, _, w in points:
        if t >= b:
            break
        if t <= a:
            word = w
        elif w == 'on':
            return True
    return word == 'on'


def _station_rain_days(wx):
    return {d for d, w in wx.items() if w.get('rain_max') is not None and w['rain_max'] >= RAIN_MARK_IN}


def score_zone(per_day, wx, days, rain_days, delay_days=frozenset()):
    """Walk the days in order; returns the newest day's result and the recent history."""
    scored, history = {}, []
    current, pending, count = None, None, 0
    for day in days:
        window = [shift(day, -n) for n in range(DAYS - 1, -1, -1)]
        et0s = [wx[d]['et0'] for d in window if d in wx and wx[d]['et0'] is not None]
        station_rain = any(d in rain_days for d in window)
        delay = any(d in delay_days for d in window)
        row = {'day': day, 'state': 'HOLD', 'reason': None, 'index': None, 'baseline': None, 'ratio': None,
               'et0_7d': None, 'gallons_7d': None, 'gallons_reason': None,
               'possible_rain': station_rain or delay,
               'rain_why': ('STATION_RAIN_AND_RAIN_DELAY' if station_rain and delay else 'STATION_RAIN' if station_rain
                            else 'RAIN_DELAY' if delay else None)}
        rains = [wx[d]['rain_max'] for d in window if d in wx and wx[d]['rain_max'] is not None]
        row['rain_max_in'] = round(max(rains), 2) if rains else None
        stations = [wx[d]['stations'] for d in window if d in wx]
        row['stations_min'] = min(stations) if stations else 0
        # The zone's own 7 days are shown whether or not the weather is there (0.2.1), so the page never blames
        # the gallons for missing weather.
        missing = next((per_day.get(d, {'reason': 'VALVE_NOT_READ'}) for d in window
                        if not per_day.get(d, {}).get('complete')), None)
        if missing is None:
            gallons = sum(per_day[d]['gallons'] for d in window)
            row['gallons_7d'] = round(gallons, 1)
        else:
            row['gallons_reason'] = missing['reason']
        if len(et0s) < MIN_ET0_DAYS:
            row['reason'] = 'WEATHER_MISSING'
        else:
            row['et0_7d'] = round(statistics.fmean(et0s) * DAYS, 3)
            if missing is not None:
                row['reason'] = missing['reason']
            else:
                index = gallons / max(row['et0_7d'], FLOOR_IN)
                row['index'] = round(index, 2)
                scored[day] = index
                base = [scored[d] for d in (shift(day, -n) for n in range(BASE_DAYS, 0, -1)) if d in scored]
                if len(base) < MIN_BASE:
                    row.update(state='LEARNING', reason='BASELINE_DAYS_%d_OF_%d' % (len(base), MIN_BASE))
                else:
                    median = statistics.median(base)
                    row['baseline'] = round(median, 2)
                    if median <= 0:
                        row.update(state='NOT_WATERING' if index == 0 else 'LEARNING',
                                   reason=None if index == 0 else 'WATERING_STARTED')
                    else:
                        ratio = index / median
                        row['ratio'] = round(ratio, 2)
                        raw = ('OVER' if ratio > (OVER_OUT if current == 'OVER' else OVER_IN) else
                               'UNDER' if ratio < (UNDER_OUT if current == 'UNDER' else UNDER_IN) else 'OK')
                        if raw == current:
                            pending, count = None, 0
                        elif raw == pending:
                            count += 1
                        else:
                            pending, count = raw, 1
                        if raw != current and count >= CONFIRM:
                            current, pending, count = raw, None, 0
                        row['state'] = current or 'LEARNING'
                        if current is None:
                            row['reason'] = 'FIRST_STATE_PENDING'
                        elif pending is not None:
                            row['reason'] = 'MAY_CHANGE_TO_' + pending
        if row['state'] in ('HOLD', 'LEARNING', 'NOT_WATERING') and row['reason'] != 'FIRST_STATE_PENDING':
            pending, count = None, 0
        if row['state'] == 'UNDER' and row['possible_rain']:
            row['state'] = 'RAIN_POSSIBLE'
        row['text'] = TEXT[row['state']]
        history.append(row)
    return history[-1] if history else None, history[-HISTORY_KEEP:], len(scored)


def score(zones, wx, days, delay_days):
    """{zone: result} for the newest day in `days`. `delay_days` is {zone: days with that zone's rain delay on}:
    one timer's rain delay says nothing about another zone's watering (0.2.1)."""
    rain_days = _station_rain_days(wx)
    out = {}
    for zone, per_day in zones.items():
        newest, history, n = score_zone(per_day, wx, days, rain_days, delay_days.get(zone, frozenset()))
        out[zone] = {**(newest or {'state': 'HOLD', 'reason': 'NO_DAYS', 'text': TEXT['HOLD']}),
                     'scored_days': n, 'history': [{k: r[k] for k in ('day', 'state', 'ratio', 'reason')}
                                                   for r in history]}
    return out
