"""AZMET station weather (Stage A, 0.2.0; 0.2.1 marks new days for an immediate score): reference water loss (ET0) and rain from four public
University of Arizona AZMET stations around Phoenix. Data: AZMET, the Arizona Meteorological Network.

Water AI's only call outside Home Assistant. It is fixed and small:
- one host (`api.azmet.arizona.edu`), https, GET only, no key, no redirect, no proxy;
- the path is built only from the fixed station list and a checked date; no coordinate, no house
  detail and nothing from Home Assistant is ever sent; a generic User-Agent with no personal data;
- replies capped at 1 MB; 20-second timeout;
- after 01:00 Arizona time, one call per station for the last 7 days (AZMET publishes about 00:08
  and fills in or revises late days); one call a minute at most; a failed station waits 30 minutes,
  at most 6 tries a night; a one-time catch-up of 35 earlier days; a hard cap of 40 calls a day.

A reply in a shape this module does not know is refused whole (AZMET_SHAPE_UNKNOWN): nothing is
stored and the zones read HOLD. A changed value is logged with its old value in an append-only table;
nothing here is ever deleted.
"""
from datetime import date, datetime, timedelta
import http.client
import json
import re
import ssl
import urllib.error
import urllib.request

from .pi_clock import elapsed
from .series import ZONE

HOST = 'api.azmet.arizona.edu'
STATIONS = (('az15', 'Phoenix Encanto'), ('az12', 'Phoenix Greenway'), ('az27', 'Desert Ridge'), ('az26', 'Buckeye'))
STATION_IDS = tuple(s for s, _ in STATIONS)
USER_AGENT = 'house-brain-water-ai (Home Assistant app; daily ET0 read)'
MAX_BYTES = 1_000_000
TIMEOUT_S = 20
OPEN_HOUR = 1                  # read after 01:00 Arizona time (AZMET publishes about 00:08)
RETRY_S = 30 * 60
TRIES_PER_NIGHT = 6
CALLS_PER_DAY = 40
CATCH_UP_DAYS = 35             # earlier days read once, so the 28-day baseline can start soon
WINDOW_DAYS = 7
MISSING = (-9999, -999, -99999)
FIELDS = {'eto_pm': ('eto_pen_mon_in', 0., 1.), 'eto_azmet': ('eto_azmet_in', 0., 1.),
          'rain': ('precip_total_in', 0., 10.)}
DAY_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


class AzmetError(Exception):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise AzmetError('REDIRECT_REFUSED')


class AzmetClient:
    """GET only, one host. `daily(station, first_day)` returns the parsed reply (JSON) or raises AzmetError."""

    def __init__(self, opener=None):
        self.opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), NoRedirect(), urllib.request.HTTPSHandler(context=ssl.create_default_context()))
        self.calls = 0

    @staticmethod
    def url(station, first_day):
        if station not in STATION_IDS or not isinstance(first_day, str) or not DAY_RE.match(first_day):
            raise AzmetError('REQUEST_REFUSED')
        date.fromisoformat(first_day)
        return f'https://{HOST}/v1/observations/daily/{station}/{first_day}T00:00/P{WINDOW_DAYS - 1}D'

    def daily(self, station, first_day):
        url = self.url(station, first_day)
        self.calls += 1
        request = urllib.request.Request(url, headers={'User-Agent': USER_AGENT, 'Accept': 'application/json'},
                                         method='GET')
        try:
            with self.opener.open(request, timeout=TIMEOUT_S) as r:
                raw = r.read(MAX_BYTES + 1)
        except urllib.error.HTTPError as e:
            raise AzmetError(f'HTTP_{e.code}')
        except (OSError, http.client.HTTPException, ValueError) as e:
            tls = isinstance(e, ssl.SSLError) or isinstance(getattr(e, 'reason', None), ssl.SSLError)
            raise AzmetError('TLS_FAILED' if tls else 'UNREACHABLE')   # a certificate problem is named apart
        if len(raw) > MAX_BYTES:
            raise AzmetError('RESPONSE_TOO_LARGE')
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            raise AzmetError('AZMET_SHAPE_UNKNOWN')


def _value(raw, low, high):
    """A number in range, else None (missing). Numeric text is accepted; anything else is a shape error."""
    if raw is None or isinstance(raw, bool):
        return None if raw is None else _shape()
    if isinstance(raw, str):
        text = raw.strip()
        if text in ('', 'NA', 'NaN', 'null'):
            return None
        try:
            raw = float(text)
        except ValueError:
            return _shape()
    if not isinstance(raw, (int, float)) or raw != raw:
        return _shape()
    if any(abs(raw - m) < 1e-9 for m in MISSING):
        return None
    return float(raw) if low <= raw <= high else None


def _shape():
    raise AzmetError('AZMET_SHAPE_UNKNOWN')


def _day(row):
    for key in ('date_datetime', 'datetime', 'date'):
        text = row.get(key)
        if isinstance(text, str) and DAY_RE.match(text[:10]):
            date.fromisoformat(text[:10])
            return text[:10]
    year, doy = row.get('date_year'), row.get('date_doy')
    try:
        year, doy = int(year), int(doy)
    except (TypeError, ValueError):
        _shape()
    if not (2000 <= year <= 2100 and 1 <= doy <= 366):
        _shape()
    return (date(year, 1, 1) + timedelta(days=doy - 1)).isoformat()


def parse(reply, station):
    """Rows of one station's daily reply -> {day: {eto_pm, eto_azmet, rain, needs_review, version}}.
    Any unknown shape is AzmetError('AZMET_SHAPE_UNKNOWN') for the whole reply."""
    rows = reply.get('data') if isinstance(reply, dict) else reply
    if not isinstance(rows, list) or len(rows) > 400:
        _shape()
    out = {}
    try:
        for row in rows:
            if not isinstance(row, dict):
                _shape()
            sid = row.get('meta_station_id')
            if sid is not None and str(sid).lower() != station:
                _shape()
            if not any(f in row for f, _, _ in FIELDS.values()):
                _shape()
            day = _day(row)
            rec = {k: _value(row.get(f), lo, hi) for k, (f, lo, hi) in FIELDS.items()}
            review = row.get('meta_needs_review', 0)
            try:
                review = int(float(review)) if review is not None else 0
            except (TypeError, ValueError):
                _shape()
            rec['needs_review'] = 1 if review else 0
            version = row.get('meta_version')
            rec['version'] = str(version)[:16] if isinstance(version, (int, float, str)) else None
            out[day] = rec
    except ValueError:
        _shape()
    return out


def local_today(now):
    return datetime.fromtimestamp(now, ZONE).date()


class Weather:
    """Fetches, stores and reports AZMET days. `step(now)` makes at most one call."""

    def __init__(self, store, client):
        self.store, self.client = store, client
        store.db.executescript('''
          CREATE TABLE IF NOT EXISTS azmet_days (
            station TEXT NOT NULL, day TEXT NOT NULL, eto_pm REAL, eto_azmet REAL, rain REAL,
            needs_review INTEGER NOT NULL, version TEXT, fetched_at REAL NOT NULL,
            PRIMARY KEY(station, day));
          CREATE TABLE IF NOT EXISTS azmet_revisions (
            station TEXT NOT NULL, day TEXT NOT NULL, field TEXT NOT NULL, old TEXT, new TEXT, at REAL NOT NULL);
        ''')
        store.db.commit()
        self.state = store.get('azmet_state') or {}
        self.last = None
        self.changed = False                           # a call stored new or revised days since the last score

    def _save(self):
        self.store.put('azmet_state', self.state)

    def _calls_today(self, today):
        if self.state.get('calls_day') != today:
            self.state.update(calls_day=today, calls=0, tries={}, tried_at={}, done={})
        return self.state['calls']

    def next_call(self, now):
        """(station, first_day, kind) for the one call this minute, or None."""
        today = local_today(now)
        key = today.isoformat()
        if self._calls_today(key) >= CALLS_PER_DAY:
            return None
        hour = datetime.fromtimestamp(now, ZONE).hour
        first_recent = (today - timedelta(days=WINDOW_DAYS)).isoformat()
        if hour >= OPEN_HOUR:
            for station in STATION_IDS:
                if self.state['done'].get(station):
                    continue
                if self.state['tries'].get(station, 0) >= TRIES_PER_NIGHT:
                    continue
                if not elapsed(now, self.state['tried_at'].get(station, 0), RETRY_S):
                    continue
                return station, first_recent, 'recent'
        target = today - timedelta(days=WINDOW_DAYS + CATCH_UP_DAYS)
        reach = self.state.setdefault('reach', {})
        for station in STATION_IDS:
            if not self.state['done'].get(station):
                continue                       # catch-up only after that station's recent read
            earliest = date.fromisoformat(reach.get(station, first_recent))
            if earliest <= target:
                continue
            if not elapsed(now, self.state['tried_at'].get('catch:' + station, 0), RETRY_S):
                continue
            return station, (earliest - timedelta(days=WINDOW_DAYS)).isoformat(), 'catch_up'
        return None

    def step(self, now):
        """Make at most one call; returns the call's outcome code or None when nothing was due."""
        minute = int(now // 60)
        if self.state.get('minute') == minute:
            return None                                # one call a minute at most
        due = self.next_call(now)
        if due is None:
            return None
        self.state['minute'] = minute
        station, first, kind = due
        self.state['calls'] += 1
        tag = station if kind == 'recent' else 'catch:' + station
        self.state['tried_at'][tag] = now
        if kind == 'recent':
            self.state['tries'][station] = self.state['tries'].get(station, 0) + 1
        try:
            days = parse(self.client.daily(station, first), station)
            self.keep(station, days, now)
            outcome = 'OK'
            yesterday = (local_today(now) - timedelta(days=1)).isoformat()
            if kind == 'recent' and yesterday not in days:
                outcome = 'NOT_PUBLISHED_YET'          # kept what came; tried again in 30 minutes
            elif kind == 'recent':
                self.state['done'][station] = True
            reach = self.state.setdefault('reach', {})
            reach[station] = min(reach.get(station, first), first)
            if kind == 'catch_up':
                self.state['tried_at'].pop(tag, None)  # only a failed catch-up call waits 30 minutes
            self.state.setdefault('errors', {}).pop(station, None)
            if outcome != 'OK':
                self.state['errors'][station] = outcome
            self.state['shape'] = 'OK'
            self.state.setdefault('ok_at', {})[station] = now
        except AzmetError as e:
            outcome = str(e)
            self.state.setdefault('errors', {})[station] = outcome
            if outcome == 'AZMET_SHAPE_UNKNOWN':
                self.state['shape'] = 'UNKNOWN'
        self.last = {'station': station, 'kind': kind, 'outcome': outcome, 'at': int(now)}
        self._save()
        return outcome

    def keep(self, station, days, now):
        db = self.store.db
        with db:
            for day, rec in sorted(days.items()):
                old = db.execute('SELECT eto_pm, eto_azmet, rain, needs_review, version FROM azmet_days '
                                 'WHERE station=? AND day=?', (station, day)).fetchone()
                new = (rec['eto_pm'], rec['eto_azmet'], rec['rain'], rec['needs_review'], rec['version'])
                if old is not None:
                    names = ('eto_pm', 'eto_azmet', 'rain', 'needs_review', 'version')
                    for name, a, b in zip(names, old, new):
                        if a != b:
                            db.execute('INSERT INTO azmet_revisions VALUES (?,?,?,?,?,?)',
                                       (station, day, name, None if a is None else str(a),
                                        None if b is None else str(b), now))
                    if tuple(old) == new:
                        continue
                db.execute('INSERT OR REPLACE INTO azmet_days VALUES (?,?,?,?,?,?,?,?)',
                           (station, day, *new, now))
                self.changed = True                    # the runtime scores again right away (0.2.1)

    def days(self, since_day):
        """{day: {station: rec}} for days >= since_day."""
        out = {}
        for station, day, pm, az, rain, review, version in self.store.db.execute(
                'SELECT station, day, eto_pm, eto_azmet, rain, needs_review, version FROM azmet_days '
                'WHERE day>=? ORDER BY day', (since_day,)):
            out.setdefault(day, {})[station] = {'eto_pm': pm, 'eto_azmet': az, 'rain': rain,
                                                'needs_review': review, 'version': version}
        return out

    def report(self, now):
        today = local_today(now).isoformat()
        self._calls_today(today)
        newest = dict(self.store.db.execute('SELECT station, MAX(day) FROM azmet_days GROUP BY station').fetchall())
        revisions = self.store.db.execute('SELECT COUNT(*) FROM azmet_revisions').fetchone()[0]
        return {'source': 'AZMET (University of Arizona)', 'field': 'eto_pen_mon_in',
                'stations': [{'id': s, 'name': n, 'newest_day': newest.get(s),
                              'last_error': (self.state.get('errors') or {}).get(s)} for s, n in STATIONS],
                'shape': self.state.get('shape', 'NOT_READ_YET'), 'calls_today': self.state.get('calls', 0),
                'call_cap': CALLS_PER_DAY, 'revisions_logged': revisions, 'last_call': self.last}
