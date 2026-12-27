"""What is using power right now (0.1.12): every line says how it is known, and the unexplained part stays visible.

Three kinds of line, never mixed:
- REPORTED: the appliance's own power reading;
- SENSE_GUESS: a device the whole-home monitor thinks it recognises (a guess, not a meter);
- on/off only: a switch that is on, with no watts, because none are measured.

Sense's own buckets "Always On" and "Other" are never lines: they are what it could not name, and "Always On" is a
slow look-back figure that can exceed the house's real draw. Unexplained = whole house minus the lines above.
Display only: it names nothing, stores nothing and has no equipment authority.
"""
import math
import re
from .contracts import timestamp
from .insights import _rate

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


def view(states, values, tariff, now, usual=None):
    """One screen's worth of facts from the states already held this cycle. No reading becomes a zero."""
    load = next((v for v in values if v['role'] == 'load'), None)
    on = [name for entity, name in SWITCHES.items() if (states.get(entity) or {}).get('state') == 'on']
    if load is None or load['quality'] != 'GOOD':
        return {'status': 'NO_FRESH_HOUSE_READING', 'quality': load['quality'] if load else 'NOT_BOUND',
                'on_without_watts': on, 'physical_actions': False}
    house = load['value']
    lines, silent = [], []
    for entity, state in sorted(states.items()):
        if not REFRIGERATOR.fullmatch(entity):
            continue
        watts, age = _watts(state or {}), _age(state or {}, now)
        if watts is None or age is None or not 0 <= age <= REPORTED_MAX_AGE_S:
            silent.append(_name(state or {'entity_id': entity}))
        else:
            lines.append({'name': _name(state), 'watts': round(watts), 'how': 'REPORTED', 'counted': True})
    fridge = any(line['how'] == 'REPORTED' for line in lines)
    for name, watts in sense_devices(states, load['entity']).values():
        if watts >= SHOW_FROM_W:
            # The same fridge may be on both lists; counting it once can only make "unexplained" larger, never smaller.
            twin = fridge and 'fridge' in name.lower()
            lines.append({'name': name, 'watts': round(watts), 'how': 'SENSE_GUESS', 'counted': not twin})
    lines.sort(key=lambda line: (-line['watts'], line['name']))
    known = sum(line['watts'] for line in lines if line['counted'])
    solar = next((v['value'] for v in values if v['role'] == 'solar' and v['quality'] == 'GOOD'), None)
    second = next((_watts(state) for entity, state in sorted(states.items())
                   if SECOND_METER.fullmatch(entity) and _age(state, now) is not None
                   and 0 <= _age(state, now) <= 900), None)
    over = known > house + OVERLAP_TOLERANCE_W
    # 0.1.13: the house's own quiet overnight level, so "not explained" can be read as always-on or as new.
    usual_w = usual.get('latest_overnight_w') if (usual or {}).get('status') == 'ESTIMATED' else None
    return {'status': 'READINGS_DISAGREE' if over else 'LIVE', 'house_w': round(house),
            'reading_age_s': max(0, round(now - load['source_at'])), 'solar_w': None if solar is None else round(solar),
            'dollars_per_hour': round(house / 1000 * _rate(tariff, now), 3),
            'dollars_basis': 'base energy price now, before solar and taxes',
            'lines': lines, 'unexplained_w': None if over else max(0, round(house - known)),
            'unexplained_percent': None if over or house <= 0 else max(0, round(100 * (house - known) / house)),
            'usual_overnight_w': None if usual_w is None else round(usual_w),
            'above_usual_w': None if usual_w is None else round(house - usual_w),
            'freeze_protection': 'Pool pump' in on and (states.get(FREEZE) or {}).get('state') == 'on',
            'on_without_watts': on, 'not_reporting': silent,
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
