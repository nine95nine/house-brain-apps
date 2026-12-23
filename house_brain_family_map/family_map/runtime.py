"""Polls the few readings this screen needs. People's movements stay in memory, three hours at most."""
from collections import deque
from datetime import datetime
import threading
import time

from . import VERSION
from .notices import HOT, LOCK, RUNNERS, SLOW, Appliances, hatch, notices

KEEP = 3 * 3600


def stamp(row, now):
    try:
        t = datetime.fromisoformat(row['last_changed'].replace('Z', '+00:00')).timestamp()
        return min(t, now)
    except (KeyError, ValueError, TypeError, AttributeError):
        return now


class Runtime:
    def __init__(self, client, store, clock=time.time):
        self.client, self.store, self.clock = client, store, clock
        self.lock = threading.RLock()
        self.states, self.events, self.rooms = {}, deque(maxlen=2000), {}
        self.appliances, self.dismissed = Appliances(), {}
        self.good, self.unlocked, self.next_slow = 0, None, 0

    def _read(self, entity):
        try:
            row = self.client.state(entity)
            return row if isinstance(row, dict) and isinstance(row.get('state'), str) else None
        except Exception:
            return None

    def poll(self):
        now = self.clock()
        house, family = self.store.house, self.store.family
        fast = {r['sensor']: k for k, r in house['rooms'].items() if r.get('sensor')} if house else {}
        got = {e: self._read(e) for e in fast}
        slow = now >= self.next_slow
        if slow:
            trackers = [p['tracker'] for p in (family or {}).get('people', []) if p.get('tracker')]
            got.update({e: self._read(e) for e in SLOW + trackers})
            self.next_slow = now + 30
        with self.lock:
            if any(got.values()):
                self.good = now
            self.states.update(got)
            for entity, room in fast.items():
                row = got[entity]
                state = row['state'] if row and row['state'] in ('on', 'off') else None
                was = self.rooms.get(room)
                if state and (was is None or was != state):
                    self.events.append([stamp(row, now), room, state == 'on'])
                self.rooms[room] = state or was if row else was
                if row and not state:
                    self.rooms[room] = None
            while self.events and self.events[0][0] < now - KEEP and len(self.events) > len(fast):
                self.events.popleft()
            if slow:
                for key, entity in [*((k, v[0]) for k, v in RUNNERS.items()), *HOT.items()]:
                    self.appliances.feed(key, (got.get(entity) or {}).get('state'), now)
                lock = got.get(LOCK)
                open_ = bool(lock and lock['state'].upper().startswith('UNLOCKED'))
                self.unlocked = (self.unlocked or now) if open_ else None

    def now(self):
        t = self.clock()
        with self.lock:
            live = t - self.good < 45
            family = self.store.family or {}
            away = {}
            for p in family.get('people', []):
                s = (self.states.get(p.get('tracker')) or {}).get('state') if p.get('tracker') else None
                away[p['id']] = None if s in (None, 'unknown', 'unavailable') else s != 'home'
            items = notices(self.states, self.appliances, t, self.unlocked) if live else []
            active = {n['id'] for n in items}
            self.dismissed = {k: v for k, v in self.dismissed.items() if k in active}
            weather = self.states.get('weather.forecast_home') or {}
            value = lambda e: (self.states.get(e) or {}).get('state')
            eggs = hatch(family.get('eggs'), datetime.fromtimestamp(t).date())
            return {'t': t, 'version': VERSION, 'live': live, 'age': round(t - self.good) if self.good else None,
                    'events': [e for e in sorted(self.events) if e[0] >= t - KEEP or e[1]], 'rooms': dict(self.rooms),
                    'away': away, 'notices': [n for n in items if n['level'] == 3 or n['id'] not in self.dismissed],
                    'inside': value('sensor.average_indoor_temperature'), 'outside': (weather.get('attributes') or {}).get('temperature'),
                    'sky': weather.get('state'), 'pool': value('sensor.pool_water_verdict'),
                    'night': value('sun.sun') == 'below_horizon', 'eggs': eggs, 'score': dict(self.store.score)}

    def dismiss(self, key):
        with self.lock:
            self.dismissed[str(key)[:30]] = True
            if key in RUNNERS:
                self.appliances.done.pop(key, None)

    def run(self, stop):
        while not stop.is_set():
            try:
                self.poll()
            except Exception as error:      # one bad round never stops the screen
                print('family_map: poll failed:', type(error).__name__, flush=True)
            stop.wait(4)
