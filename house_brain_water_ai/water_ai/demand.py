"""Stage A watering ratio (0.2.0): each zone's Orbit-reported gallons against the week's weather.

Pure calculation, no I/O: the same stored days always give the same states, so a later review can
replay them with other values (build review 2026-12-14, section 5).

Per zone and complete local day D (Arizona time):
1. ET0_7d = mean of the daily ET0 values present in D-6..D x 7, needing at least 6 of the 7 days.
   A day's ET0 is the median of the good stations (value present, not flagged for review); fewer
   than 2 good stations and the day is missing.
2. rain_eff_7d = 0: the house has no rain gauge. Rain is used only as a veto (step 8).
3. demand_7d = max(ET0_7d - rain_eff_7d, 0.05 in).
4. The zone's 7 days must all be complete (every run reported by Orbit, the valve read all day).
5. index = gallons_7d / demand_7d.
6. Baseline = median index of the scored days D-28..D-1, needing 21; a baseline of 0 is NOT_WATERING
   when the index is 0 too, else LEARNING.
7. ratio = index / baseline. OVER above 1.40 (leaves below 1.25), UNDER below 0.60 (leaves above 0.75),
   else OK; a new state needs 2 scored days in a row; a day that is not scored resets the count.
8. A shown UNDER in a week with possible rain (a station at or above 0.10 in, or a B-hyve rain delay
   on) is RAIN_POSSIBLE instead. Rain never causes any other state.
States are words for a person, never a command: B-hyve keeps every control.
"""
from datetime import date, timedelta
import statistics

from .entities import ZONES, zone_ids
from .series import local_day, local_midnight
from .yard import blind, run_list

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
    """{zone: {day: {'gallons', 'complete', 'reason'}}} and the set of days with a B-hyve rain delay on."""
    since = local_midnight(first_day) - 86400          # a run that started the evening before is seen whole
    out, delay_days = {}, set()
    days = []
    d = first_day
    while d <= last_day:
        days.append(d)
        d = shift(d, 1)
    for zone, stem, total in ZONES:
        ids = zone_ids(stem)
        valve = series.points(ids['valve'][0], since)
        runs = run_list(valve, series.points(total, since), now)
        rain = series.points(ids['rain_delay'][0], since)
        for day in days:
            if delay_on(rain, local_midnight(day), local_midnight(shift(day, 1))):
                delay_days.add(day)
        per = {}
        for day in days:
            a, b = local_midnight(day), local_midnight(shift(day, 1))
            mine = [r for r in runs if a <= r['start'] < b]
            if blind(valve, a, b):
                per[day] = {'gallons': None, 'complete': False, 'reason': 'VALVE_NOT_READ'}
            elif any(r.get('status') != 'OK' for r in mine):
                per[day] = {'gallons': None, 'complete': False, 'reason': 'GALLONS_INCOMPLETE'}
            else:
                per[day] = {'gallons': round(sum(r['gallons'] for r in mine), 2), 'complete': True, 'reason': None}
        out[zone] = per
    return out, delay_days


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


def _rain_days(wx, delay_days):
    return {d for d, w in wx.items() if w.get('rain_max') is not None and w['rain_max'] >= RAIN_MARK_IN} | set(delay_days)


def score_zone(per_day, wx, days, rain_days):
    """Walk the days in order; returns the newest day's result and the recent history."""
    scored, history = {}, []
    current, pending, count = None, None, 0
    for day in days:
        window = [shift(day, -n) for n in range(DAYS - 1, -1, -1)]
        et0s = [wx[d]['et0'] for d in window if d in wx and wx[d]['et0'] is not None]
        row = {'day': day, 'state': 'HOLD', 'reason': None, 'index': None, 'baseline': None, 'ratio': None,
               'et0_7d': None, 'gallons_7d': None,
               'possible_rain': any(d in rain_days for d in window)}
        rains = [wx[d]['rain_max'] for d in window if d in wx and wx[d]['rain_max'] is not None]
        row['rain_max_in'] = round(max(rains), 2) if rains else None
        stations = [wx[d]['stations'] for d in window if d in wx]
        row['stations_min'] = min(stations) if stations else 0
        if len(et0s) < MIN_ET0_DAYS:
            row['reason'] = 'WEATHER_MISSING'
        else:
            row['et0_7d'] = round(statistics.fmean(et0s) * DAYS, 3)
            missing = next((per_day.get(d, {'reason': 'VALVE_NOT_READ'}) for d in window
                            if not per_day.get(d, {}).get('complete')), None)
            if missing is not None:
                row['reason'] = missing['reason']
            else:
                gallons = sum(per_day[d]['gallons'] for d in window)
                row['gallons_7d'] = round(gallons, 1)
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
    """{zone: result} for the newest day in `days`."""
    rain_days = _rain_days(wx, delay_days)
    out = {}
    for zone, per_day in zones.items():
        newest, history, n = score_zone(per_day, wx, days, rain_days)
        out[zone] = {**(newest or {'state': 'HOLD', 'reason': 'NO_DAYS', 'text': TEXT['HOLD']}),
                     'scored_days': n, 'history': [{k: r[k] for k in ('day', 'state', 'ratio', 'reason')}
                                                   for r in history]}
    return out
