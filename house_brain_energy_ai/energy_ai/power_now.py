"""What is using power right now (0.1.12): every line says how it is known, and the unexplained part stays visible.

Kinds of line, never mixed:
- REPORTED: the appliance's own power reading, or (0.1.15) a measured load named in the private settings;
- ESTIMATE (0.1.15): a figure from labels or a sum, named in the private settings; it is not a meter and does not
  notice a device that is off, so it is counted last and dropped when it does not fit under the house reading;
- SENSE_GUESS: a device the whole-home monitor thinks it recognises (a guess, not a meter);
- on/off only: a switch that is on, with no watts, because none are measured.

Sense's own buckets "Always On" and "Other" are never lines: they are what it could not name, and "Always On" is a
slow look-back figure that can exceed the house's real draw. Unexplained = whole house minus the lines above.
Display only: it names nothing, stores nothing and has no equipment authority.
"""
import math
import re
from .contracts import timestamp
from .insights import _local, _rate

SENSE_ATTRIBUTION = 'Data provided by Sense.com'    # set by Home Assistant's Sense integration on every entity
SENSE_WHOLE_HOME = re.compile(r'sensor\.sense_(\d+|energy_monitor)_')
SENSE_BUCKETS = frozenset({'always on', 'other', 'solar', 'energy', 'production'})
REFRIGERATOR = re.compile(r'sensor\.([a-z0-9_]+_)?refrigerator_power')
SECOND_METER = re.compile(r'sensor\.envoy_\d+_current_power_consumption')
SWITCHES = {'switch.pool_pump': 'Pool pump', 'switch.spa_pump': 'Spa pump', 'switch.pool_heater': 'Pool heater',
            'switch.spa_heater': 'Spa heater', 'light.pool_light': 'Pool light', 'light.spa_light': 'Spa light'}
FREEZE = 'binary_sensor.freeze_protection'         # the pool panel's own; it runs the pump on cold nights
SHOW_FROM_W = 1.0
REPORTED_MAX_AGE_S = 3600
STEP_W = 150.0              # below this the house moves on its own from minute to minute
STEP_GAP_S = 180            # two readings further apart than this are not one step
MATCH_S = 180               # a device name may arrive a few readings after the step
MATCH_SHARE = 0.5           # the named change must explain at least half of the step
OVERLAP_TOLERANCE_W = 100.0
KEEP_STEPS = 30
KEEP_STEPS_S = 12 * 3600
ENTITY = re.compile(r'(sensor|binary_sensor|switch|input_number|number)\.[a-z0-9_]{1,128}')
KNOWN_KINDS = frozenset({'MEASURED_WATTS', 'MEASURED_PERCENT', 'ESTIMATE_WATTS'})
KNOWN_FIELDS = frozenset({'label', 'entity', 'kind', 'evidence_ref'})
KNOWN_OPTIONAL = frozenset({'full_scale_w', 'max_age_s', 'note'})
MAX_KNOWN = 16
KNOWN_MAX_AGE_S = 900
UNREACHABLE = frozenset({'unavailable', 'unknown'})
STOPPED_WITHIN_S = 86400    # a reading that stopped within a day is news; older, it is only a note
RULINGS = {'CONFIRMED': 'CONFIRMED', 'CONFIRMED_SHARED': 'SHARED', 'REJECTED': 'NAME_REJECTED'}


def validate_known_loads(rows):
    """Private settings for extra lines. Refused whole on any doubt; nothing here is a household default.

    Refusals use the adapter codes the App already declares (ADAPTER_LIST_LIMIT, ADAPTER_ROW, ADAPTER_TEXT)."""
    if not isinstance(rows, list) or len(rows) > MAX_KNOWN:
        raise ValueError('ADAPTER_LIST_LIMIT')
    seen = set()
    for row in rows:
        if not isinstance(row, dict) or not KNOWN_FIELDS <= set(row) <= KNOWN_FIELDS | KNOWN_OPTIONAL:
            raise ValueError('ADAPTER_ROW')
        if not isinstance(row['entity'], str) or not ENTITY.fullmatch(row['entity']) or row['entity'] in seen:
            raise ValueError('ADAPTER_ROW')
        seen.add(row['entity'])
        if row['kind'] not in KNOWN_KINDS:
            raise ValueError('ADAPTER_ROW')
        for key, limit in (('label', 60), ('evidence_ref', 256), ('note', 120)):
            if key in row and (not isinstance(row[key], str) or not 1 <= len(row[key].strip()) <= limit
                               or len(row[key]) > limit or not row[key].isprintable()):
                raise ValueError('ADAPTER_TEXT')
        scale = row.get('full_scale_w')
        if (row['kind'] == 'MEASURED_PERCENT') != ('full_scale_w' in row):
            raise ValueError('ADAPTER_ROW')
        if scale is not None and (type(scale) not in (int, float) or not 1 <= scale <= 20000):
            raise ValueError('ADAPTER_ROW')
        if 'max_age_s' in row and (type(row['max_age_s']) is not int or not 60 <= row['max_age_s'] <= 86400
                                   or row['kind'] == 'ESTIMATE_WATTS'):
            raise ValueError('ADAPTER_ROW')
    return rows


def _percent(state):
    if (state.get('attributes') or {}).get('unit_of_measurement') != '%':
        return None
    try:
        value = float(state.get('state'))
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 <= value <= 100 else None


def known_lines(states, known, now):
    """(lines, silent labels) for the private known loads. A reading that cannot be trusted is no line, never a zero."""
    lines, silent = [], []
    for row in known or []:
        state = states.get(row['entity']) or {}
        if row['kind'] == 'MEASURED_PERCENT':
            share = _percent(state)
            watts = None if share is None else share / 100 * row['full_scale_w']
        else:
            watts = _watts(state)
        if row['kind'] != 'ESTIMATE_WATTS':
            age = _age(state, now)
            if age is None or not 0 <= age <= row.get('max_age_s', KNOWN_MAX_AGE_S):
                watts = None
        if watts is None:
            silent.append(row['label'])
            continue
        if watts >= SHOW_FROM_W:
            lines.append({'name': row['label'], 'watts': round(watts),
                          'how': 'ESTIMATE' if row['kind'] == 'ESTIMATE_WATTS' else 'REPORTED', 'counted': True,
                          **({'coarse': True} if row['kind'] == 'MEASURED_PERCENT' else {}),
                          **({'note': row['note']} if 'note' in row else {})})
    return lines, silent


def rulings(register):
    """{lower-case row label: ruling} from the reviewed register; a label used twice is left out (not reviewed)."""
    devices = (register or {}).get('devices') or []
    rows = devices.values() if isinstance(devices, dict) else devices
    out, twice = {}, set()
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('r1_row_label'), str):
            continue
        label = row['r1_row_label'].strip().lower()
        if label in out:
            twice.add(label)
        out[label] = RULINGS.get(row.get('r1_disposition'), 'UNPROVEN')
    return {label: ruling for label, ruling in out.items() if label not in twice}


def _watts(state):
    attributes = state.get('attributes') or {}
    scale = {'W': 1.0, 'kW': 1000.0}.get(attributes.get('unit_of_measurement'))
    if scale is None:
        return None
    try:
        value = float(state.get('state')) * scale
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 <= value <= 200000 else None


def _name(state):
    name = str((state.get('attributes') or {}).get('friendly_name') or state.get('entity_id', '')[7:].replace('_', ' '))
    return re.sub(r'\s+power$', '', name.strip(), flags=re.IGNORECASE)[:60]


def _age(state, now):
    try:
        return now - timestamp(state.get('last_reported') or state['last_updated'])
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


def sense_devices(states, load_entity):
    """{entity: (name, watts)} for the devices Sense names, without its totals and its two unnamed buckets."""
    out = {}
    for entity, state in states.items():
        attributes = (state or {}).get('attributes') or {}
        if (attributes.get('attribution') != SENSE_ATTRIBUTION or attributes.get('device_class') != 'power'
                or not entity.startswith('sensor.') or entity == load_entity or SENSE_WHOLE_HOME.match(entity)):
            continue
        name, watts = _name(state), _watts(state)
        if name.lower() not in SENSE_BUCKETS and watts is not None:
            out[entity] = (name, watts)
    return out


def view(states, values, tariff, now, usual=None, known=None, register=None, charging=None):
    """One screen's worth of facts from the states already held this cycle. No reading becomes a zero."""
    load = next((v for v in values if v['role'] == 'load'), None)
    on = [name for entity, name in SWITCHES.items() if (states.get(entity) or {}).get('state') == 'on']
    # 0.1.15: a pool switch that does not answer is named, never read as "off"; car charging is an on/off fact, no watts.
    unreachable = [name for entity, name in SWITCHES.items() if (states.get(entity) or {}).get('state') in UNREACHABLE]
    if charging and (states.get(charging) or {}).get('state') == 'on':
        on.append('Car charging')
    if load is None or load['quality'] != 'GOOD':
        return {'status': 'NO_FRESH_HOUSE_READING', 'quality': load['quality'] if load else 'NOT_BOUND',
                'on_without_watts': on, 'pool_unreachable': unreachable, 'physical_actions': False}
    house = load['value']
    lines, silent, absent = [], [], []
    for entity, state in sorted(states.items()):
        if not REFRIGERATOR.fullmatch(entity):
            continue
        watts, age = _watts(state or {}), _age(state or {}, now)
        if watts is None or age is None or not 0 <= age <= REPORTED_MAX_AGE_S:
            # 0.1.15: "stopped" only while it is news; a reading that has been gone a day is a note, not a warning.
            recent = watts is not None and age is not None and 0 <= age <= STOPPED_WITHIN_S
            (silent if recent else absent).append(_name(state or {'entity_id': entity}))
        else:
            lines.append({'name': _name(state), 'watts': round(watts), 'how': 'REPORTED', 'counted': True})
    fridge = any(line['how'] == 'REPORTED' for line in lines)
    extra, quiet = known_lines(states, known, now)
    lines += extra
    reviewed = rulings(register)
    sense_always_on = None
    for entity, state in states.items():
        attributes = (state or {}).get('attributes') or {}
        if attributes.get('attribution') == SENSE_ATTRIBUTION and _name(state).lower() == 'always on':
            sense_always_on = _watts(state)
    for name, watts in sense_devices(states, load['entity']).values():
        if watts >= SHOW_FROM_W:
            # The same fridge may be on both lists; counting it once can only make "unexplained" larger, never smaller.
            twin = fridge and 'fridge' in name.lower()
            lines.append({'name': name, 'watts': round(watts), 'how': 'SENSE_GUESS', 'counted': not twin,
                          **({'review': reviewed.get(name.lower(), 'NOT_REVIEWED')} if register else {})})
    lines.sort(key=lambda line: (-line['watts'], line['name']))
    measured = sum(line['watts'] for line in lines if line['how'] == 'REPORTED')     # always counted
    guessed = sum(line['watts'] for line in lines if line['counted'] and line['how'] == 'SENSE_GUESS')
    estimated = sum(line['watts'] for line in lines if line['how'] == 'ESTIMATE')
    # Estimates are counted last: a label figure may never push the house below zero or hide a meter disagreement.
    estimates_fit = estimated <= house - measured - guessed
    if not estimates_fit:
        for line in lines:
            if line['how'] == 'ESTIMATE':
                line['counted'] = False
        estimated_counted = 0
    else:
        estimated_counted = estimated
    explained = measured + guessed + estimated_counted
    solar = next((v['value'] for v in values if v['role'] == 'solar' and v['quality'] == 'GOOD'), None)
    second = next((_watts(state) for entity, state in sorted(states.items())
                   if SECOND_METER.fullmatch(entity) and _age(state, now) is not None
                   and 0 <= _age(state, now) <= 900), None)
    over = explained > house + OVERLAP_TOLERANCE_W
    # 0.1.13: the house's own quiet overnight level, so "not explained" can be read as always-on or as new.
    usual_w = usual.get('latest_overnight_w') if (usual or {}).get('status') == 'ESTIMATED' else None
    week = (usual or {}).get('week_over_week_change_w') if usual_w is not None else None
    return {'status': 'READINGS_DISAGREE' if over else 'LIVE', 'house_w': round(house),
            'reading_age_s': max(0, round(now - load['source_at'])), 'solar_w': None if solar is None else round(solar),
            'dollars_per_hour': round(house / 1000 * _rate(tariff, now), 3),
            'dollars_basis': 'base energy price now, before solar and taxes',
            'lines': lines, 'measured_w': measured, 'estimated_w': estimated_counted, 'sense_guess_w': guessed,
            'estimates_fit': estimates_fit, 'unexplained_w': None if over else max(0, round(house - explained)),
            'unexplained_percent': None if over or house <= 0 else max(0, round(100 * (house - explained) / house)),
            'usual_overnight_w': None if usual_w is None else round(usual_w),
            'above_usual_w': None if usual_w is None else round(house - usual_w),
            'usual_week_change_w': round(week) if isinstance(week, (int, float)) else None,
            'freeze_protection': 'Pool pump' in on and (states.get(FREEZE) or {}).get('state') == 'on',
            'sense_always_on_w': None if sense_always_on is None else round(sense_always_on),
            'pool_unreachable': unreachable,
            'on_without_watts': on, 'not_reporting': silent + quiet, 'no_power_reading': absent,
            'second_meter_w': None if second is None else round(second), 'physical_actions': False}


def started_with(on, changes):
    """{name: watts} for switches that are on now: the house's jump when each one last switched on.

    A jump, not a meter: a pump that changes speed may use less now, and another load may have been part of it."""
    out = {}
    for step in changes:                                  # newest first
        name = step['with']
        if step['how'] == 'SWITCH' and name in on and name not in out:
            out[name] = step['watts'] if step['watts'] > 0 else None
    return {name: watts for name, watts in out.items() if watts}


class Steps:
    """What just changed: jumps in the whole-house reading and the device or switch that moved with each one.

    Memory only (the last 12 hours, at most 30); a restart starts it empty. The house history is kept elsewhere."""
    def __init__(self):
        self.prior = None
        self.steps = []

    def observe(self, states, values, now):
        load = next((v for v in values if v['role'] == 'load' and v['quality'] == 'GOOD'), None)
        self.steps = [s for s in self.steps if s['at'] >= now - KEEP_STEPS_S][-KEEP_STEPS:]
        if load is None:
            self.prior = None
            return self.recent()
        devices = sense_devices(states, load['entity'])
        switches = {name: (states.get(entity) or {}).get('state') for entity, name in SWITCHES.items()}
        moved = []
        if self.prior and 0 < now - self.prior['at'] <= STEP_GAP_S:
            before = self.prior
            for entity, (name, watts) in devices.items():
                if entity in before['devices']:
                    moved.append((name, watts - before['devices'][entity][1], 'SENSE_GUESS'))
            for name, state in switches.items():
                if {state, before['switches'].get(name)} == {'on', 'off'}:
                    moved.append((name, 1 if state == 'on' else -1, 'SWITCH'))
            change = load['value'] - before['house']
            if abs(change) >= STEP_W:
                last = self.steps[-1] if self.steps else None
                if last and last['last_at'] == before['at'] and (last['watts'] > 0) == (change > 0):
                    last['watts'] += round(change)       # one appliance ramping over several readings is one step
                    last['last_at'] = now
                else:
                    self.steps.append({'at': now, 'last_at': now, 'watts': round(change), 'with': None, 'how': None})
            for step in self.steps:
                if step['with'] is None and now - step['at'] <= MATCH_S:
                    self._match(step, moved)
        self.prior = {'at': now, 'house': load['value'], 'devices': devices, 'switches': switches}
        return self.recent()

    @staticmethod
    def _match(step, moved):
        up = step['watts'] > 0
        same = [m for m in moved if m[1] and (m[1] > 0) == up]
        switch = [m for m in same if m[2] == 'SWITCH']
        guess = max((m for m in same if m[2] == 'SENSE_GUESS'), key=lambda m: abs(m[1]), default=None)
        if len(switch) == 1:
            step['with'], step['how'] = switch[0][0], 'SWITCH'
        elif guess and abs(guess[1]) >= MATCH_SHARE * abs(step['watts']):
            step['with'], step['how'] = guess[0], 'SENSE_GUESS'

    def recent(self):
        return [{k: s[k] for k in ('at', 'watts', 'with', 'how')} for s in reversed(self.steps)]


class Days:
    """0.1.15: how much of the house was explained, one small record per local day.

    Sums live in memory and are written at most once an hour; records are kept, never deleted. Only LIVE readings
    count, so a day's figure is the mean over the minutes the screen could trust."""
    KEY = 'power_now_days'
    WRITE_EVERY_S = 3600
    FIELDS = ('house_w', 'measured_w', 'estimated_w', 'sense_guess_w', 'unexplained_w')
    MIN_SAMPLES = 60

    def __init__(self, store):
        self.store = store
        self.days = store.get(self.KEY, {})
        self.last_write = 0

    @staticmethod
    def day_of(at):
        return _local(at).strftime('%Y-%m-%d')

    def observe(self, screen, now):
        if screen.get('status') == 'LIVE':
            row = self.days.setdefault(self.day_of(now), {'samples': 0, **{k: 0.0 for k in self.FIELDS}})
            row['samples'] += 1
            for key in self.FIELDS:
                row[key] = round(row[key] + screen[key], 1)
            if now - self.last_write >= self.WRITE_EVERY_S:
                self.store.put(self.KEY, self.days)
                self.last_write = now
        return self.summary(now)

    def summary(self, now):
        """The newest complete day before today with enough samples, as shares of the house."""
        today = self.day_of(now)
        for day in sorted(self.days, reverse=True):
            row = self.days[day]
            if day < today and row['samples'] >= self.MIN_SAMPLES and row['house_w'] > 0:
                share = lambda key: round(100 * row[key] / row['house_w'])
                return {'day': day, 'samples': row['samples'], 'house_w': round(row['house_w'] / row['samples']),
                        'measured_percent': share('measured_w'), 'estimated_percent': share('estimated_w'),
                        'sense_guess_percent': share('sense_guess_w'), 'unexplained_percent': share('unexplained_w')}
        return None
