"""Archive keeper (0.1.0; 0.1.1 adds the Arbiter's decision labels): the cooling season's full-detail
history, kept before the recorder purges it.

Owner pop-up 2026-10-24 "Yes, add to Systems AI 0.1" (AI family plan F1, rolling archive; the season
archive proposal docs/architecture/COOLING_SEASON_DATA_ARCHIVE_PROPOSAL_R1.md, windows A and B). It reads
Home Assistant's own recorder history, read-only, one entity-day per call and at most one call a minute,
for exactly the entities below: plant and physical data only (temperatures, humidity, dew points, relays,
the Arbiter phase, eligibility). Oldest days first, because the 40-day purge removes them first.

Numeric entities are kept as 5-minute time-weighted means. The recorder writes a state only when it
changes, so a reading holds until the next recorded change: a constant reading (0 W all night) is idle,
not missing. Only `unknown` and `unavailable` are gaps, and nothing is invented across them. Relays, phases and codes are kept as exact change edges. Everything
stays in this App's own database for 120 days (about 10 MB for a cooling season, about 25 MB at most),
which the owner's backups copy off the Pi; one day downloads as CSV from the ingress page. From 0.3.35 an
older day is packed into one sealed record and checked before its rows are cleared, so it is kept, not deleted. No attribute,
person, location or camera data is read or kept.
"""
import base64
import gzip
import json
import math
import re
import sqlite3
import hashlib
from datetime import datetime, timedelta, timezone

PHOENIX = timezone(timedelta(hours=-7))


# 0.3.43 (archive review R1): a clock that was wrong. The Pi has no battery clock: after a power cut it starts with an
# old time and jumps ahead once it is online, and a clock that ran ahead is put back.
CLOCK_NAMESPACE = 'clock-ahead-v1'    # what was noted with a time that had not come yet: kept here, never read as real
CLOCK_GAP_S = 180                     # three fast cycles without a look at the clock: a time this App did not live
CLOCK_JUMP_S = 120                    # a smaller step moves nothing; every wait here is longer
CLOCK_YOUNG_S = 86400                 # a jump ahead is taken as "now it is right" only this soon after a start
CLOCK_KEPT = 200                      # gaps remembered
CLOCK_SPANS = 20                      # wrong stretches remembered (the recorder keeps their points for 40 days)
CLOCK_CHUNK = 5000                    # table rows per copy


def elapsed(now, last, every):
    """True once `every` seconds have passed since `last`, or when `last` is ahead of now (the clock was put back)."""
    return not 0 <= now - last < every


class Fix:
    """One correction of what was noted on a wrong clock. ``fix(at)`` is the right time for a noted time: moved by the
    known size of the step, else "now"; never later than now. A time that is not wrong comes back unchanged."""

    def __init__(self, store, now, lo=math.inf, hi=math.inf, shift=None, back=True):
        self.store, self.now, self.lo, self.hi, self.shift, self.back = store, now, lo, hi, shift, back
        self.done = {}                            # rows already corrected: one row can stand in two lists

    def wrong(self, at):
        return type(at) in (int, float) and (self.lo <= at <= self.hi or (self.back and at > self.now))

    def __call__(self, at):
        if not self.wrong(at):
            return at
        out = self.now if self.shift is None else min(at + self.shift, self.now)
        return int(out) if type(at) is int else out

    def due(self, at, span):
        """A deadline set `span` seconds after a noted time."""
        return self(at - span) + span if type(at) in (int, float) else at

    def row(self, row, *keys):
        """Correct these keys of one row, once."""
        if isinstance(row, dict) and id(row) not in self.done:
            self.done[id(row)] = row
            row.update({k: self(row[k]) for k in keys if k in row})

    def late(self, day):
        """True for a local day (ISO text) that has not begun."""
        return day > _day_of(self.now)

    def aside(self, name, doc):
        """Keep `doc` for good, apart from the real data. Raises when it cannot be kept, so the caller then clears nothing."""
        text = _pack({'name': name, 'noted_at': self.now, 'kept': doc})
        sha = hashlib.sha256(text.encode()).hexdigest()
        DayRecords(self.store).append(CLOCK_NAMESPACE, f'{name}:{int(self.now)}:{sha[:16]}', _day_of(self.now), text, sha)

    def days(self, name, book, late=None):
        """Take the days that have not begun out of a {day: row} book; they are kept aside."""
        gone = {d: book[d] for d in book if (late or self.late)(d)}
        if gone:
            with self.store.db:
                self.aside(name, gone)
            for d in gone:
                book.pop(d)

    def rows(self, table, keys, where, args):
        """Move table rows aside: copied, read back, then cleared, each chunk in one transaction."""
        db, moved = self.store.db, 0
        while True:
            cursor = db.execute(f'SELECT * FROM {table} WHERE {where} ORDER BY {", ".join(keys)} LIMIT {CLOCK_CHUNK}', args)
            names = [c[0] for c in cursor.description]
            rows = [list(r) for r in cursor]
            if not rows:
                return moved
            with db:
                self.aside('table:' + table, {'columns': names, 'rows': rows})
                db.executemany(f'DELETE FROM {table} WHERE ' + ' AND '.join(k + '=?' for k in keys),
                               [[r[names.index(k)] for k in keys] for r in rows])
            moved += len(rows)


class Clock:
    """Tells a clock that was put right from an ordinary stop, and has every part of the App put right what it noted.

    The wall clock says when; a second clock that can only go forward (``mono``) says how long. Within one run the two
    together give the exact size of a step. After a restart only the gaps are left as evidence: a clock that goes back
    INTO a time this App did not live, when no more was lived since than has really passed, had jumped ahead there.
    A step back into a time already lived is left alone: then the clock may be behind now, and nothing noted can be
    told to be wrong, until the host says that its clock is set from the network (``trusted``). Work goes on either
    way (``elapsed``).

    0.3.44 (MB-FABRIC-232): with the boot's identity (``boot``, host_clock.py) a restart in the same boot is only a
    longer look away: both clocks went on, so the step is exact and an ordinary stop is never kept as a gap. A new
    boot, or one that cannot be told, starts afresh. And nothing noted is set aside, whatever the gaps suggest, before
    the host says that its clock is set: until then the later time may be the right one."""

    def __init__(self, store):
        self.store = store
        kept = store.get('clock:state') or {}
        self.gaps = [list(g) for g in kept.get('gaps') or []]
        self.spans = [list(g) for g in kept.get('spans') or []]
        self.count, self.last = kept.get('count', 0), kept.get('last')
        self.high = kept.get('high')              # the latest time lived, while the clock is behind it
        self.left = kept.get('left') or []        # parts that could not be put right yet; tried again every cycle
        self.seen = kept.get('seen')
        if self.seen is None:                     # a store from before 0.3.43: its newest reading
            self.seen = store.db.execute('SELECT MAX(observed_at) FROM samples').fetchone()[0]
        self.run_from = self.run_mono = self.mono = None
        self.boot, self.host_set = None, None
        self.kept = [kept.get(k) for k in ('boot', 'mono', 'run_from', 'run_mono')]

    def save(self):
        self.gaps, self.spans = self.gaps[-CLOCK_KEPT:], self.spans[-CLOCK_SPANS:]
        self.store.put('clock:state', {'seen': self.seen, 'high': self.high, 'gaps': self.gaps, 'spans': self.spans,
                                        'left': self.left, 'count': self.count,
                                       'last': self.last, 'boot': self.boot, 'mono': self.mono,
                                       'run_from': self.run_from, 'run_mono': self.run_mono})

    def _begin(self, boot, mono):
        """The first look of this process: in the same boot the run before it goes on, else this is a new one."""
        was, self.kept, self.boot = self.kept, None, boot
        if boot and was[0] == boot and None not in (mono, *was[:3]) and mono >= was[1]:
            _, self.mono, self.run_from, self.run_mono = was

    def check(self, now, mono=None, boot=None, host_set=None):
        """One look at the clock. Returns a Fix when what was noted has to be put right, else None. ``boot`` and
        ``host_set`` are the host's own words (host_clock.py), both read BEFORE `now`; without them only the two clocks
        and the gaps count."""
        if self.kept is not None:
            self._begin(boot, mono)
        self.host_set = host_set
        fix = self._look(now, mono)
        if host_set:
            self.run_mono = None                  # set once in this boot: from here on, no jump ahead is "now it is right"
            fix = fix or self.trusted(now)
        return fix

    def _look(self, now, mono):
        seen, was, fix = self.seen, self.mono, None
        step = now - seen - (mono - was) if None not in (mono, was, seen) else None      # known within one run only
        if self.run_from is None:
            self.run_from, self.run_mono = now, mono
        self.mono, self.seen = mono, now
        if seen is None:
            return None
        if seen - now > CLOCK_JUMP_S:
            fix = self._put_back(now, seen, step)
            if fix is None:
                self.high = max(self.high or 0, seen)
            return fix
        base, lived = seen, 0                     # lived: the latest time already lived, when the clock was behind it
        if self.high is not None:
            if now < self.high:
                return None
            base = lived = self.high
            self.high = None
        if step is None:
            if now - base > CLOCK_GAP_S:
                self.gaps.append([base, now])
        elif step > CLOCK_JUMP_S:
            if self.run_mono is not None and mono - self.run_mono <= CLOCK_YOUNG_S:
                # Started with an old time, online now: what this run noted moves along, so no wait looks long over.
                fix = Fix(self.store, now, self.run_from, now - step, step, back=False)
                self.gaps.append([max(self.run_from, lived), self.run_from + step])
                self.run_from += step
                self._note(now, step)
            else:
                self.gaps.append([max(now - step, lived), now])
        return fix

    def _put_back(self, now, seen, step):
        if self.boot is not None and not self.host_set:
            return None                           # the clock of now is not known to be right: `trusted` decides later
        for start, end in reversed(self.gaps):
            later = sum(b - a for a, b in self.gaps if a >= end)
            lived = seen - end - later
            if start <= now and lived <= now - start + CLOCK_GAP_S and (
                    now < end or (step is not None and end >= self.run_from - 1
                                  and abs(step + end - start) <= CLOCK_JUMP_S)):     # exactly that jump undone
                lo, kept = end, [g for g in self.gaps if g[1] <= start]
                if now - lived - start > CLOCK_GAP_S:
                    kept.append([start, now - lived])          # the part of that gap that was a real stop
                break
        else:
            if step is None or self.run_from <= now:
                return None
            lo, kept = self.run_from, [g for g in self.gaps if g[1] <= now]     # this run began at a time not come yet
        self.gaps, self.high = kept, None
        self.spans.append([lo, seen])
        if self.run_from >= min(lo, now):
            self.run_from = min(now, self.run_from + (step or 0))
        self._note(now, now - seen if step is None else step)
        return Fix(self.store, now, lo if step is not None else math.inf, math.inf, step)

    def trusted(self, now):
        """The host says that its clock is set from the network, so the later time this App once lived was the wrong one."""
        if self.high is None or self.high - now <= CLOCK_JUMP_S:
            return None
        self.spans.append([now, self.high])       # how much of the time before that was wrong stays unknown
        self.gaps = [g for g in self.gaps if g[1] <= now]
        self._note(now, now - self.high)
        self.high, self.run_from = None, min(now, self.run_from)
        return Fix(self.store, now)

    def _note(self, now, step):
        self.count += 1
        self.last = {'at': int(now), 'seconds': int(step)}

    def apply(self, fix, parts):
        """parts: {name: object with put_right(fix)}. A part that fails is named and tried again; the others go on."""
        left = [] if fix.back else list(self.left)     # 0.3.44: a jump ahead does nothing for a part that still waits
        for name, part in parts.items():
            try:
                part.put_right(fix)
            except Exception:  # noqa: BLE001 - one part never keeps the others, or the App's work, waiting
                left.append(name)
        self.left = list(dict.fromkeys(left))

    def again(self, now, parts):
        if self.left and self.high is None:       # 0.3.44: never by a clock that is behind now; real times would look late
            self.apply(Fix(self.store, now), {n: p for n, p in parts.items() if n in self.left})

    def problems(self):
        return {'STORE:clock_repair': {'severity': 'WARNING', 'reason': 'APP_DATABASE_UNWRITABLE', 'subject': 'clock_repair',
                                       'owner': 'systems_ai'}} if self.left else {}

    def report(self):
        host = {} if self.boot is None else {'boot_known': bool(self.boot), 'host_clock_set': self.host_set}
        return {'times_put_right': self.count, 'last': self.last, 'behind': self.high is not None, 'waiting': self.left, **host}


def aside_rows(path):
    """Everything kept aside, oldest first, read back through its checksum (own read-only connection)."""
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=3)
    try:
        found = db.execute('SELECT payload, sha256 FROM day_records WHERE namespace=?', (CLOCK_NAMESPACE,)).fetchall()
    finally:
        db.close()
    if any(hashlib.sha256(p.encode()).hexdigest() != sha for p, sha in found):
        raise ValueError('ARCHIVE_DIGEST_MISMATCH')
    return sorted((_unpack(p) for p, _ in found), key=lambda d: d['noted_at'])


def prune_readings(store, now):
    """Minute readings older than 7 days and hourly values older than 365 days leave (MB-FABRIC-12 tracks their
    archive). 0.3.43: never the newest 7 or 365 days' worth of a series, so a clock far ahead cannot empty it."""
    db = store.db
    with db:
        for table, at, seen, days, newest in (('samples', 'source_at', 'observed_at', 7, 7 * 1440),
                                              ('hourly', 'at', 'at', 365, 365 * 24)):
            for (entity,) in db.execute(f'SELECT DISTINCT entity FROM {table}').fetchall():
                edge = db.execute(f'SELECT {at} FROM {table} WHERE entity=? ORDER BY {at} DESC LIMIT 1 OFFSET ?',
                                  (entity, newest - 1)).fetchone()
                if edge:
                    db.execute(f'DELETE FROM {table} WHERE entity=? AND {at}<? AND {seen}<?',
                               (entity, edge[0], now - days * 86400))


class DayRecords:
    """Append-only namespaced records in the same App-owned database and backup.

    Caller owns the transaction. No TTL or independent commit: a hot-ledger
    eviction is atomic with its verified archive copy. Cooling rows are untouched.
    """
    def __init__(self, store):
        self.db = store.db
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS day_records (
            namespace TEXT NOT NULL, identity TEXT NOT NULL, day TEXT NOT NULL,
            payload TEXT NOT NULL, sha256 TEXT NOT NULL,
            PRIMARY KEY(namespace,identity)) WITHOUT ROWID;
          CREATE TRIGGER IF NOT EXISTS day_records_no_update BEFORE UPDATE ON day_records
            BEGIN SELECT RAISE(ABORT,'ARCHIVE_IMMUTABLE'); END;
          CREATE TRIGGER IF NOT EXISTS day_records_no_delete BEFORE DELETE ON day_records
            BEGIN SELECT RAISE(ABORT,'ARCHIVE_IMMUTABLE'); END;''')

    def read(self, namespace, identity):
        row = self.db.execute('SELECT payload,sha256 FROM day_records WHERE namespace=? AND identity=?',
                              (namespace, identity)).fetchone()
        if row is None:
            return None
        if hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
            raise ValueError('ARCHIVE_DIGEST_MISMATCH')
        return row[0], row[1]

    def append(self, namespace, identity, day, payload, sha256):
        if hashlib.sha256(payload.encode()).hexdigest() != sha256:
            raise ValueError('ARCHIVE_DIGEST_MISMATCH')
        self.db.execute('INSERT OR IGNORE INTO day_records VALUES (?,?,?,?,?)',
                        (namespace, identity, day, payload, sha256))
        if self.read(namespace, identity) != (payload, sha256):
            raise ValueError('ARCHIVE_IDENTITY_CONFLICT')
# The 18 entities of the archive proposal's History list (core for #112, #116 or #45), plus 13 in 0.1.1.
ENTITIES = (
    'sensor.evap_local_dew_point_consensus', 'sensor.evap_local_outdoor_temperature',
    'sensor.evap_local_outdoor_humidity', 'sensor.evap_local_wet_bulb_temperature',
    'sensor.evap_robust_indoor_temperature', 'sensor.error_ecobee_thermostat_temperature',
    'sensor.error_ecobee_thermostat_humidity', 'sensor.cooling_arbiter_v2_indoor_dew_point',
    'sensor.cooling_arbiter_v2_indoor_house_humidity', 'switch.backyard_zen_16_multirelay_1',
    'switch.backyard_zen_16_multirelay_2', 'switch.backyard_zen_16_multirelay_3',
    'sensor.evap_actual_relay_mode', 'input_select.cooling_arbiter_v2_phase',
    'sensor.evap_v24_eligibility_code', 'sensor.air_conditioning_power',
    'sensor.attic_thermometer', 'sensor.attic_thermometer_2',
    # 0.1.1 (owner pop-up 2026-10-25 "Yes, 0.1.1 now"): the Arbiter's decision labels and the A/C's real
    # call, which Cooling AI learns against (archive proposal "core": decision and reason). Plant data only.
    'sensor.cooling_arbiter_v2_decision', 'input_text.cooling_arbiter_v2_last_reason',
    'input_select.cooling_arbiter_v2_owner', 'input_select.cooling_arbiter_v2_kind',
    'sensor.cooling_arbiter_v2_shadow_selection', 'binary_sensor.ac_compressor_cooling',
    'binary_sensor.cooling_arbiter_v2_wet_evap_eligible', 'binary_sensor.cooling_arbiter_v2_vent_start_ok',
    'binary_sensor.cooling_arbiter_v2_vent_comfort_stop', 'binary_sensor.cooling_arbiter_v2_evap_permitted',
    'sensor.evap_local_estimated_supply_temperature', 'sensor.cooling_arbiter_v2_vent_floor',
    'sensor.aps_energy_price_now')
# Relays, the relay mode, the Arbiter phase, owner, kind, decision, reason, shadow selection, the eligibility
# code and every on/off flag are states, not quantities: kept as exact change edges, never averaged (a mean of
# two codes is not a code).
EDGE_ENTITIES = frozenset(e for e in ENTITIES if e.startswith(('switch.', 'input_select.', 'input_text.',
                                                               'binary_sensor.'))) | {
    'sensor.evap_actual_relay_mode', 'sensor.evap_v24_eligibility_code', 'sensor.cooling_arbiter_v2_decision',
    'sensor.cooling_arbiter_v2_shadow_selection'}
# Restricted domains of contracts/house_brain_privacy_data_classes.v1.json: never read, whatever the list says.
REFUSED_DOMAINS = ('person', 'device_tracker', 'zone', 'geo_location', 'camera', 'image', 'lock',
                   'alarm_control_panel')
RE_ENTITY = re.compile(r'(sensor|switch|input_select|input_text|binary_sensor)\.[a-z0-9_]{1,80}')
# A state word: letters, digits, spaces and . _ : + - | only (no comma, quote or newline: the CSV stays plain).
# 0.1.1: `|` and up to 128 characters, for the Arbiter decision `ACTION|PHASE|OWNER|KIND|REASON|FLAG`.
RE_TEXT = re.compile(r'[A-Za-z0-9_.:+| -]{1,128}')
PURGE_DAYS = 40
BUCKET_S = 300
LOOKBACK_S = 3600  # read from an hour before midnight, so the day opens with the state then held
MAX_EDGES_PER_DAY = 2000
MAX_TRIES = 3
KEEP_DAYS = 120
# 0.3.35 (owner "Yes to both" 2026-12-13, MB-FABRIC-12): a day older than KEEP_DAYS is packed into one sealed,
# checksummed record (`day_records`, this namespace) and read back before its hot rows are cleared. About 32 KB
# a day, so the budget below holds about two years; when it is full, or a copy fails, nothing is cleared and the
# owner is warned (never-delete rule, docs/governance/DATA_RETENTION_STANDARD.md).
COLD_NAMESPACE = 'cooling-archive-day-v1'
COLD_SCHEMA = 'house_brain_systems_ai_archive_cold_day.v1'
COLD_MAX_BYTES = 24 * 1024 * 1024
COLD_DAYS_PER_PRUNE = 7
UNAVAILABLE = ('unknown', 'unavailable', '', None)
# 0.3.43 (MB-FABRIC-150 A5): findings, cases and investigations that leave their working list. One budget for all
# three; the App's database is 128 MB and already holds the cooling days (24 MB) and the link messages (16 MB).
HISTORY_NAMESPACES = {'findings': 'findings-history-v1', 'cases': 'cases-history-v1',
                      'investigations': 'investigations-history-v1'}
HISTORY_SCHEMA = 'house_brain_systems_ai_history_row.v1'
HISTORY_MAX_BYTES = 12 * 1024 * 1024
HISTORY_STATE_ROOM = 1_200_000     # while rows cannot be archived, no new row is taken past this size (kv limit 2 MB)


class HistoryFull(Exception):
    """The history budget is used up: nothing is written and nothing is cleared."""


class History:
    """Archive-first retention for one working list kept as JSON in the kv table (never-delete rule).

    ``seal`` copies the rows that leave the list into append-only ``day_records``, reads each copy back, and writes
    the shorter list, all in one transaction. On any error, or when the budget is used up, nothing changes: the rows
    stay in the working list and ``problems`` tells the owner. The same row sealed twice is one record (its identity
    carries its digest); the same id with other content is a second record."""

    def __init__(self, store, name):
        # A store without a database (a stand-in) has no archive: nothing is then ever cleared.
        self.store, self.db, self.name = store, getattr(store, 'db', None), name
        self.namespace = HISTORY_NAMESPACES[name]
        self.records = DayRecords(store) if self.db is not None else None
        self.status, self.error = 'IDLE', None
        self.counted = None                       # (rows, bytes) of this list; counted once, then kept up to date

    def used(self):
        """Bytes of all three lists together: they share one budget."""
        return self.db.execute('SELECT COALESCE(SUM(length(payload)), 0) FROM day_records WHERE namespace IN (?,?,?)',
                               tuple(HISTORY_NAMESPACES.values())).fetchone()[0]

    def seal(self, key, state, rows, now):
        """rows: [(id, unix time, document)]; state: the list without them. True when it was written."""
        if self.db is None:
            self.status, self.error = 'FAILED', 'no database'
            return False
        try:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                used = self.used()
                for identity, at, doc in rows:
                    text = _pack({'schema_version': HISTORY_SCHEMA, 'list': self.name, 'id': identity, 'row': doc})
                    sha = hashlib.sha256(text.encode()).hexdigest()
                    record = f'{identity}:{sha[:16]}'
                    if self.records.read(self.namespace, record) is None:
                        used += len(text)
                        if used > HISTORY_MAX_BYTES:
                            raise HistoryFull
                    self.records.append(self.namespace, record, _day_of(at if at is not None else now), text, sha)
                    if _unpack(self.records.read(self.namespace, record)[0]).get('row') != json.loads(json.dumps(doc)):
                        raise ValueError('ARCHIVE_READBACK_MISMATCH')
                payload = json.dumps(state, allow_nan=False, sort_keys=True, separators=(',', ':'))
                if len(payload) > 2_000_000:                                  # Store.put's own limit
                    raise ValueError('STATE_TOO_LARGE')
                self.db.execute('INSERT OR REPLACE INTO kv VALUES (?,?)', (key, payload))
        except HistoryFull:
            self.status, self.error = 'FULL', None
            return False
        except (ValueError, TypeError, OSError, OverflowError, sqlite3.Error) as exc:
            self.status, self.error = 'FAILED', str(exc)[:120]
            return False
        self.status, self.error, self.counted = 'OK', None, None
        return True

    def blocked(self):
        return self.status in ('FULL', 'FAILED')

    def room(self, state):
        """False only while rows cannot be archived and the working list is already large: then no new row is taken,
        so the list can never outgrow the store and stop the App's cycle."""
        return not self.blocked() or len(json.dumps(state, separators=(',', ':'))) <= HISTORY_STATE_ROOM

    def report(self):
        if self.counted is None and self.db is not None:
            self.counted = self.db.execute('SELECT COUNT(*), COALESCE(SUM(length(payload)), 0) FROM day_records '
                                           'WHERE namespace=?', (self.namespace,)).fetchone()
        rows, size = self.counted or (0, 0)
        return {'status': self.status, 'rows': rows, 'bytes': size,
                'max_bytes_shared': HISTORY_MAX_BYTES, 'error': self.error}

    def problems(self):
        if not self.blocked():
            return {}
        word = self.name + '_history_' + self.status.lower()
        return {'ARCHIVE:' + word: {'severity': 'WARNING', 'reason': 'APP_DATABASE_UNWRITABLE', 'subject': word,
                                    'owner': 'systems_ai'}}


def history_rows(path, name):
    """Every sealed row of one list, oldest first, read back through its checksum (own read-only connection)."""
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=3)
    try:
        found = db.execute('SELECT day, payload, sha256 FROM day_records WHERE namespace=? ORDER BY day, identity',
                           (HISTORY_NAMESPACES[name],)).fetchall()
    finally:
        db.close()
    out = []
    for day, payload, sha in found:
        if hashlib.sha256(payload.encode()).hexdigest() != sha:
            raise ValueError('ARCHIVE_DIGEST_MISMATCH')
        out.append({'day': day, **_unpack(payload)})
    return out


def _day_of(at):
    return datetime.fromtimestamp(at, PHOENIX).date().isoformat()


def _pack(doc):
    raw = json.dumps(doc, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return 'gz64:' + base64.b64encode(gzip.compress(raw, mtime=0)).decode('ascii')


def _unpack(text):
    if not isinstance(text, str) or not text.startswith('gz64:'):
        raise ValueError('ARCHIVE_READBACK_MISMATCH')
    try:
        doc = json.loads(gzip.decompress(base64.b64decode(text[5:], validate=True)))
    except (ValueError, OSError, EOFError) as exc:
        raise ValueError('ARCHIVE_READBACK_MISMATCH') from exc
    if not isinstance(doc, dict):
        raise ValueError('ARCHIVE_READBACK_MISMATCH')
    return doc


def cold_encode(doc):
    """One day as one sealed text: gzip of compact, sorted JSON, base64, prefixed with its format."""
    return _pack(doc)


def cold_decode(text):
    doc = _unpack(text)
    if doc.get('schema_version') != COLD_SCHEMA or not isinstance(doc.get('rows'), list) \
            or not isinstance(doc.get('book'), dict):
        raise ValueError('ARCHIVE_READBACK_MISMATCH')
    return doc


def allowed(entity):
    return entity in ENTITIES and RE_ENTITY.fullmatch(entity) is not None \
        and entity.split('.', 1)[0] not in REFUSED_DOMAINS


def local_midnight(day):
    """Unix time of 00:00 America/Phoenix for an ISO day."""
    return datetime.fromisoformat(day).replace(tzinfo=PHOENIX).timestamp()


def days_to_fetch(now):
    """Complete local days still inside the purge window, oldest first (the next purge takes the oldest)."""
    today = datetime.fromtimestamp(now, PHOENIX).date()
    return [(today - timedelta(days=n)).isoformat() for n in range(PURGE_DAYS - 1, 0, -1)]


def _stamp(value):
    dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('TIMEZONE_REQUIRED')
    return dt.timestamp()


def _number(state):
    try:
        n = float(state)
    except (TypeError, ValueError):
        return None
    return n if n == n and abs(n) < 1e7 else None


def changes(rows, entity):
    """(time, state) pairs from a history reply for one entity; strict, sorted."""
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('HISTORY_SHAPE')
    out = []
    for row in (rows[0] if rows else [])[:20000]:
        if not isinstance(row, dict):
            raise ValueError('HISTORY_ROW_INVALID')
        if 'entity_id' in row and row['entity_id'] != entity:
            raise ValueError('HISTORY_ENTITY_MISMATCH')
        out.append((_stamp(row.get('last_changed') or row.get('last_updated')), row.get('state')))
    return sorted(out)


def buckets(points, start, end):
    """5-minute time-weighted means of a piecewise-constant numeric series; unknown/unavailable stay empty,
    and a bucket needs at least half its time covered."""
    totals = {}
    series = [(t, _number(s)) for t, s in points]
    for i, (t, value) in enumerate(series):
        if value is None:
            continue
        stop = min(series[i + 1][0] if i + 1 < len(series) else end, end)
        cursor = max(t, start)
        while cursor < stop:
            slot = start + (int(cursor - start) // BUCKET_S) * BUCKET_S
            upto = min(stop, slot + BUCKET_S)
            total, seconds = totals.get(slot, (0., 0.))
            totals[slot] = (total + value * (upto - cursor), seconds + upto - cursor)
            cursor = upto
    return [(slot, round(total / seconds, 3)) for slot, (total, seconds) in sorted(totals.items())
            if seconds >= BUCKET_S / 2]


def edges(points, start, end):
    """Exact change edges inside the day, opened by the state held at midnight; text bounded to a safe
    token, anything else 'other'."""
    before = [p for p in points if p[0] < start]
    inside = [p for p in points if start <= p[0] < end]
    out, last = [], object()
    for t, state in before[-1:] + inside:
        text = 'na' if state in UNAVAILABLE else state if isinstance(state, str) and RE_TEXT.fullmatch(state) else 'other'
        if text != last:
            out.append((max(t, start), text))
            last = text
    return out[:MAX_EDGES_PER_DAY]


class Archive:
    def __init__(self, store, client):
        self.store, self.client = store, client
        self.db = store.db
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS archive (
            entity TEXT NOT NULL, at REAL NOT NULL, value REAL, text TEXT, kind TEXT NOT NULL,
            PRIMARY KEY(entity, at, kind)) WITHOUT ROWID;''')
        self.db.commit()
        self.days = store.get('archive:days', {})
        self.records = DayRecords(store)
        self.cold = store.get('archive:cold', None)
        self.clock = None                         # 0.3.43: set by the runtime; its spans name the wrong-clock stretches

    def put_right(self, fix):
        """0.3.43: a day read before it was really over is read again; what was read of it is kept aside."""
        for day in sorted({d for recs in self.days.values() for d in recs}):
            recs = [r[day] for r in self.days.values() if day in r]
            if fix.back and local_midnight(day) + 86400 > min([fix(r['at']) for r in recs if 'at' in r] + [fix.now]):
                fix.rows('archive', ('entity', 'at', 'kind'), 'at >= ? AND at < ?',
                         (local_midnight(day), local_midnight(day) + 86400))
                self._forget(day)
        for rec in [r for recs in self.days.values() for r in recs.values()] + [self.cold]:
            fix.row(rec, 'at')
        self.store.put('archive:days', self.days)
        self.store.put('archive:cold', self.cold)

    def _wrong_clock(self, points, start, end):
        """(points, True when some are left out): the recorder's points of a stretch this App lived on a wrong clock
        carry times that belong to another moment. The stretch reads as "not known", never as the reading before it."""
        hit = [(a, b) for a, b in (self.clock.spans if self.clock else []) if a < end and b > start]
        for a, b in hit:
            points = sorted([p for p in points if not a <= p[0] <= b] + [(a, 'unavailable')])
        return points, bool(hit)

    def pending(self, now):
        """Next (entity, day) to read, oldest day first; failed days are retried at most MAX_TRIES times."""
        for day in days_to_fetch(now):
            for entity in ENTITIES:
                rec = self.days.get(entity, {}).get(day)
                if rec is None or (rec.get('status') == 'FAILED' and rec.get('tries', 0) < MAX_TRIES):
                    return entity, day
        return None

    def step(self, now):
        """Read one entity-day. Returns 'IDLE' when nothing is pending, else the stored status."""
        nxt = self.pending(now)
        if nxt is None:
            return 'IDLE'
        entity, day = nxt
        if not allowed(entity):
            raise ValueError('ARCHIVE_ENTITY_REFUSED')
        start = local_midnight(day)
        end = start + 86400
        rec = self.days.setdefault(entity, {}).setdefault(day, {'tries': 0})
        rec['tries'] = rec.get('tries', 0) + 1
        try:
            points, cut = self._wrong_clock(changes(self.client.history(entity, start - LOOKBACK_S, end), entity), start, end)
        except Exception:  # noqa: BLE001 - one failed read: retried later, never filled in
            rec.update(status='FAILED')
            self.store.put('archive:days', self.days)
            return 'FAILED'
        numeric = entity not in EDGE_ENTITIES
        rows = ([(entity, t, v, None, '5min') for t, v in buckets(points, start, end)] if numeric
                else [(entity, t, None, s, 'edge') for t, s in edges(points, start, end)])
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO archive VALUES (?,?,?,?,?)', rows)
        # A day the purge has already cut into has no state at midnight: kept, but marked partial.
        rec.update(status='DONE' if rows else 'EMPTY', rows=len(rows), kind='5min' if numeric else 'edge', at=int(now),
                   partial=cut or not points or points[0][0] > start)
        self.store.put('archive:days', self.days)
        return rec['status']

    def prune(self, now):
        """Pack whole local days older than KEEP_DAYS into sealed records, then clear their hot rows.

        Copy, read back and clear are one transaction: on any error, or when the cold budget is full, the day's
        rows stay hot and the cold status says why (never a delete without a verified copy)."""
        cutoff = local_midnight(datetime.fromtimestamp(now - KEEP_DAYS * 86400, PHOENIX).date().isoformat())
        due = {d for recs in self.days.values() for d in recs if RE_DAY.fullmatch(d) and local_midnight(d) < cutoff}
        first = self.db.execute('SELECT MIN(at) FROM archive').fetchone()[0]
        if first is not None and first < cutoff:
            day = datetime.fromtimestamp(first, PHOENIX).date()
            while local_midnight(day.isoformat()) < cutoff:
                due.add(day.isoformat())
                day += timedelta(days=1)
        used = self.db.execute('SELECT COALESCE(SUM(length(payload)), 0) FROM day_records WHERE namespace=?',
                               (COLD_NAMESPACE,)).fetchone()[0]
        packed, state, error, unreadable = 0, 'IDLE', None, None
        for day in sorted(due):
            if packed >= COLD_DAYS_PER_PRUNE:
                break
            start = local_midnight(day)
            rows = [list(r) for r in self.db.execute(
                'SELECT entity, at, value, text, kind FROM archive WHERE at >= ? AND at < ? ORDER BY entity, at, kind',
                (start, start + 86400))]
            book = {e: recs[day] for e, recs in sorted(self.days.items()) if day in recs}
            try:
                sealed = self._sealed(day)
            except ValueError as exc:
                unreadable = str(exc)[:120]      # this day's rows stay; later days are still packed (MB-FABRIC-218)
                continue
            if sealed and not rows:
                self._forget(day)  # packed and cleared before a stop; only the bookkeeping was left
                continue
            if not rows and not book:
                continue
            # 0.3.43 (MB-FABRIC-218): rows put back for a day that is already sealed (a clock that ran ahead, a repaired
            # database) become a second sealed record beside the first. Before, they stopped every later day.
            identity = day if not sealed else f'{day}#{len(sealed) + 1:03d}'
            kept = {tuple(r) for doc in sealed for r in doc['rows']}
            fresh = not sealed or any(tuple(r) not in kept for r in rows)   # the very same rows need no second copy
            text = cold_encode({'schema_version': COLD_SCHEMA, 'day': day, 'timezone': 'America/Phoenix',
                                'bucket_s': BUCKET_S, 'rows': rows, 'book': book})
            if not fresh:
                text = ''
            if used + len(text) > COLD_MAX_BYTES:
                state = 'FULL'
                break
            try:
                with self.db:
                    if fresh:
                        self.records.append(COLD_NAMESPACE, identity, day, text, hashlib.sha256(text.encode()).hexdigest())
                        back = cold_decode(self.records.read(COLD_NAMESPACE, identity)[0])
                        if back.get('day') != day or back.get('rows') != rows or back.get('book') != book:
                            raise ValueError('ARCHIVE_READBACK_MISMATCH')
                    self.db.execute('DELETE FROM archive WHERE at >= ? AND at < ?', (start, start + 86400))
            except (ValueError, OSError, sqlite3.Error) as exc:
                state, error = 'FAILED', str(exc)[:120]
                break
            used += len(text)
            packed += 1
            state = 'OK'
            self._forget(day)
        if unreadable is not None and state in ('IDLE', 'OK'):
            state, error = 'FAILED', unreadable
        days = self.db.execute('SELECT COUNT(DISTINCT day) FROM day_records WHERE namespace=?',
                               (COLD_NAMESPACE,)).fetchone()[0]
        self.cold = {'status': state, 'packed_last_run': packed, 'days': days, 'bytes': used,
                     'max_bytes': COLD_MAX_BYTES, 'error': error, 'at': int(now)}
        self.store.put('archive:cold', self.cold)
        self.store.put('archive:days', self.days)

    def _sealed(self, day):
        """Every sealed record of one day, checked, oldest first ([] when none)."""
        found = self.db.execute(SEALED_DAY, (COLD_NAMESPACE, day, day + '#', day + '$')).fetchall()
        return [_checked(payload, sha, day) for payload, sha in found]

    def _forget(self, day):
        """The per-day bookkeeping goes with the hot rows (it is inside the sealed copy), so it stays bounded."""
        for recs in self.days.values():
            recs.pop(day, None)

    def problems(self):
        """A WARNING while old days cannot be packed: their rows stay hot, so nothing is lost, but the owner is told."""
        status = (self.cold or {}).get('status')
        if status not in ('FULL', 'FAILED'):
            return {}
        return {'ARCHIVE:COLD_' + status: {'severity': 'WARNING', 'reason': 'APP_DATABASE_UNWRITABLE',
                                           'subject': 'cooling_archive_cold_' + status.lower(), 'owner': 'systems_ai'}}

    def report(self, now):
        window = days_to_fetch(now)
        per = {}
        for entity in ENTITIES:
            recs = self.days.get(entity, {})
            per[entity] = {'done': sum(r.get('status') == 'DONE' for r in recs.values()),
                           'empty': sum(r.get('status') == 'EMPTY' for r in recs.values()),
                           'failed': sum(r.get('status') == 'FAILED' for r in recs.values()),
                           'partial': sum(bool(r.get('partial')) for r in recs.values()),
                           'earliest': min((d for d, r in recs.items() if r.get('status') == 'DONE'), default=None)}
        waiting = sum(1 for d in window for e in ENTITIES if self.days.get(e, {}).get(d) is None)
        total = self.db.execute('SELECT COUNT(*) FROM archive').fetchone()[0]
        return {'status': 'BACKFILLING' if waiting else 'KEEPING', 'entity_days_waiting': waiting,
                'rows': total, 'earliest_day': min((p['earliest'] for p in per.values() if p['earliest']), default=None),
                'entities': per, 'purge_days': PURGE_DAYS, 'one_read_per_minute': True,
                'keep_days_hot': KEEP_DAYS, 'cold': self.cold or {'status': 'IDLE'}}


RE_DAY = re.compile(r'20[0-9]{2}-[01][0-9]-[0-3][0-9]')
# One day's sealed records: the day itself, then any later additions ("<day>#002", ...). '$' follows '#' in ASCII, so
# this is a range on the primary key and never a scan of every sealed day.
SEALED_DAY = ('SELECT payload, sha256 FROM day_records WHERE namespace=? AND (identity=? OR (identity>? AND identity<?)) '
              'ORDER BY identity')


def _checked(payload, sha, day):
    if hashlib.sha256(payload.encode()).hexdigest() != sha:
        raise ValueError('ARCHIVE_DIGEST_MISMATCH')
    doc = cold_decode(payload)
    if doc.get('day') != day:
        raise ValueError('ARCHIVE_READBACK_MISMATCH')
    return doc


def _read_day(path, day):
    """(rows, per-entity bookkeeping) for one local day: the hot rows, or from 0.3.35 the sealed copy once the
    day is older than KEEP_DAYS. Its own read-only connection, because the web thread may not share the loop's.
    0.3.36: every SELECT below runs inside one read transaction, so a daily prune that packs this day between two of
    them cannot leave rows whose bookkeeping already moved to the sealed copy (the day read as NOT_READ)."""
    start = local_midnight(day)
    db = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=3)
    try:
        db.execute('BEGIN')
        rows = [[entity, at, value, text, kind] for entity, at, value, text, kind in db.execute(
            'SELECT entity, at, value, text, kind FROM archive WHERE at >= ? AND at < ? ORDER BY entity, at, kind',
            (start, start + 86400))]
        book = db.execute("SELECT value FROM kv WHERE key='archive:days'").fetchone()
        try:
            sealed = list(db.execute(SEALED_DAY, (COLD_NAMESPACE, day, day + '#', day + '$')))
        except sqlite3.OperationalError:  # a database from before 0.3.32 has no day_records table
            sealed = []
    finally:
        db.close()
    days = json.loads(book[0]) if book else {}
    hot = {entity: recs[day] for entity, recs in days.items() if isinstance(recs, dict) and day in recs}
    if not sealed:
        return rows, hot
    # 0.3.43 (MB-FABRIC-218): the day is everything kept for it: the sealed copy, later additions, and rows not packed
    # yet. Before, one row put back for a sealed day hid the whole sealed day. On the same moment the newest wins.
    merged, status = {}, {}
    for doc in [_checked(payload, sha, day) for payload, sha in sealed] + [{'rows': rows, 'book': hot}]:
        merged.update({(r[0], r[1], r[4]): r for r in doc['rows']})
        status.update(doc['book'])
    return [merged[k] for k in sorted(merged)], status


def day_csv(path, day):
    """One local day, every entity: entity_id,time_utc,value,kind (the owner's download on the ingress
    page)."""
    if not isinstance(day, str) or not RE_DAY.fullmatch(day):
        raise ValueError('ARCHIVE_DAY_INVALID')
    rows, _ = _read_day(path, day)
    lines = ['entity_id,time_utc,value,kind']
    for entity, at, value, text, kind in rows:
        stamp = datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        lines.append(f'{entity},{stamp},{value if value is not None else text},{kind}')
    return '\n'.join(lines) + '\n'


ARCHIVE_DAY_SCHEMA = 'house_brain_systems_ai_archive_day.v1'


def day_json(path, day):
    """0.1.2 (owner pop-up 2026-10-25 "Read Systems AI's archive"): one local day for Cooling AI, read-only, on the
    internal network only. Rows are [entity, at, value, text, kind]; `status` says, per entity, whether that day was
    read (DONE, EMPTY, FAILED or not yet) and whether the purge had cut into it, so a reader never mistakes a gap for
    a value. From 0.3.35 a day older than KEEP_DAYS is answered from its sealed copy, in the same shape."""
    if not isinstance(day, str) or RE_DAY.fullmatch(day) is None:
        raise ValueError('ARCHIVE_DAY_INVALID')
    rows, book = _read_day(path, day)
    status = {}
    for entity in ENTITIES:
        rec = book.get(entity) or {}
        status[entity] = {'status': rec.get('status') or 'NOT_READ', 'partial': bool(rec.get('partial'))}
    return {'schema_version': ARCHIVE_DAY_SCHEMA, 'day': day, 'timezone': 'America/Phoenix', 'bucket_s': BUCKET_S,
            'rows': rows, 'status': status, 'physical_actions': False}
