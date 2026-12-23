"""Turn raw house readings into the few plain sentences worth showing."""
from datetime import date, timedelta

SMOKE, CO = 'binary_sensor.any_smoke_detected', 'binary_sensor.any_co_detected'
LOCK = 'sensor.kwikset_620_kitchen_door_assurance'
RUNNERS = {'dryer': ('binary_sensor.dryer_power', 'dryer'), 'dishwasher': ('binary_sensor.dishwasher_power', 'dishwasher')}
HOT = {'oven': 'binary_sensor.oven_power', 'stove': 'binary_sensor.stove_2_power'}
SLOW = [SMOKE, CO, LOCK, 'binary_sensor.aps_on_peak', 'binary_sensor.ups_on_battery', 'binary_sensor.rbr840_gateway_wan_status',
        'binary_sensor.freeze_protection', 'binary_sensor.house_brain_irrigation_watering_active', 'binary_sensor.tesla_left_open',
        'binary_sensor.tesla_on_peak_charging', 'binary_sensor.house_brain_hottest_room_critical',
        'binary_sensor.fish_room_ro_tank_pressure_monitor_ro_water_reference_ok',
        'sensor.pool_water_verdict', 'sensor.average_indoor_temperature', 'weather.forecast_home', 'sun.sun',
        *(v[0] for v in RUNNERS.values()), *HOT.values()]


class Appliances:
    """Finished and left-on notices. Power sensing flickers, so short gaps and blips are ignored."""

    def __init__(self):
        self.on, self.off, self.done = {}, {}, {}

    def feed(self, key, state, now):
        if state == 'on':
            self.off.pop(key, None)
            self.on.setdefault(key, now)
        elif state == 'off':
            if key in self.on:
                quiet = self.off.setdefault(key, now)
                if now - quiet >= 300:
                    if quiet - self.on[key] >= 900 and key in RUNNERS:
                        self.done[key] = quiet
                    self.on.pop(key), self.off.pop(key)
        else:                       # unknown or unavailable: say nothing rather than guess
            self.on.pop(key, None), self.off.pop(key, None)
        if key in self.on:
            self.done.pop(key, None)
        if key in self.done and now - self.done[key] > 3 * 3600:
            self.done.pop(key)


def notices(states, appliances, now, unlocked_since=None):
    """[{id, level, text}] with level 3 danger, 2 look now, 1 good to know."""
    out = []
    say = lambda key, level, text: out.append({'id': key, 'level': level, 'text': text})
    get = lambda e: (states.get(e) or {}).get('state')
    if get(SMOKE) == 'on':
        say('smoke', 3, 'Smoke alarm. Get everyone out, then call 911.')
    if get(CO) == 'on':
        say('co', 3, 'Carbon monoxide alarm. Get everyone outside into fresh air, then call 911.')
    if get('binary_sensor.house_brain_hottest_room_critical') == 'on':
        say('hot', 2, 'A room is getting too hot. Check the kids’ rooms first.')
    if unlocked_since and now - unlocked_since > 600:
        say('lock', 2, 'The kitchen door lock says unlocked. It cannot tell if the door is closed.')
    for key in HOT:
        if key in appliances.on and now - appliances.on[key] > 5400:
            say(key, 2, f'The {key} looks like it has been on for {int((now - appliances.on[key]) // 60)} minutes.')
    if get('binary_sensor.ups_on_battery') == 'on':
        say('ups', 2, 'The backup battery is running. The power may be out.')
    if get('binary_sensor.rbr840_gateway_wan_status') == 'off':
        say('net', 2, 'The internet looks down.')
    if get('binary_sensor.tesla_left_open') == 'on':
        say('tesla', 2, 'Something on the Tesla was left open.')
    if get('binary_sensor.fish_room_ro_tank_pressure_monitor_ro_water_reference_ok') == 'off':
        say('fish', 2, 'Check the fish room water tank.')
    if get('binary_sensor.freeze_protection') == 'on':
        say('freeze', 1, 'Freeze protection is on. Cover plants and check the chickens’ water.')
    for key, (_, name) in RUNNERS.items():
        if key in appliances.done:
            say(key, 1, f'The {name} is done.')
    if get('binary_sensor.aps_on_peak') == 'on':
        extra = ' The car is charging now.' if get('binary_sensor.tesla_on_peak_charging') == 'on' else ''
        say('peak', 1, 'Power costs more right now. Save the dishwasher and dryer for later.' + extra)
    if get('binary_sensor.house_brain_irrigation_watering_active') == 'on':
        say('water', 1, 'The yard is being watered.')
    return sorted(out, key=lambda n: -n['level'])


def hatch(set_on, today):
    """Chicken eggs: 21 days, stop turning on day 18."""
    try:
        start = date.fromisoformat(set_on)
    except (TypeError, ValueError):
        return None
    day = (today - start).days
    if not 0 <= day <= 28:
        return None
    due = start + timedelta(days=21)
    text = f'Day {day} of 21. '
    if day < 18:
        text += f'Stop turning the eggs in {18 - day} day{"" if day == 17 else "s"}.'
    elif day < 21:
        text += 'Stop turning the eggs and keep the lid closed.'
    elif day == 21:
        text += 'Hatch day!'
    else:
        text = f'{day - 21} day{"" if day == 22 else "s"} past the usual hatch day.'
    return {'day': day, 'due': due.isoformat(), 'text': text}
