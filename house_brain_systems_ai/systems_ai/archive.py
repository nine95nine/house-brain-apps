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
import re
import sqlite3
import hashlib
from datetime import datetime, timedelta, timezone

PHOENIX = timezone(timedelta(hours=-7))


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


def cold_encode(doc):
    """One day as one sealed text: gzip of compact, sorted JSON, base64, prefixed with its format."""
    raw = json.dumps(doc, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
    return 'gz64:' + base64.b64encode(gzip.compress(raw, mtime=0)).decode('ascii')


def cold_decode(text):
    if not isinstance(text, str) or not text.startswith('gz64:'):
        raise ValueError('ARCHIVE_READBACK_MISMATCH')
    try:
        doc = json.loads(gzip.decompress(base64.b64decode(text[5:], validate=True)))
    except (ValueError, OSError, EOFError) as exc:
        raise ValueError('ARCHIVE_READBACK_MISMATCH') from exc
    if not isinstance(doc, dict) or doc.get('schema_version') != COLD_SCHEMA or not isinstance(doc.get('rows'), list) \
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
            points = changes(self.client.history(entity, start - LOOKBACK_S, end), entity)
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
                   partial=not points or points[0][0] > start)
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
        packed, state, error = 0, 'IDLE', None
        for day in sorted(due):
            if packed >= COLD_DAYS_PER_PRUNE:
                break
            start = local_midnight(day)
            rows = [list(r) for r in self.db.execute(
                'SELECT entity, at, value, text, kind FROM archive WHERE at >= ? AND at < ? ORDER BY entity, at, kind',
                (start, start + 86400))]
            book = {e: recs[day] for e, recs in sorted(self.days.items()) if day in recs}
            try:
                sealed = self.records.read(COLD_NAMESPACE, day)
            except ValueError as exc:
                state, error = 'FAILED', str(exc)[:120]
                break
            if sealed is not None and not rows:
                self._forget(day)  # packed and cleared before a stop; only the bookkeeping was left
                continue
            if not rows and not book:
                continue
            text = cold_encode({'schema_version': COLD_SCHEMA, 'day': day, 'timezone': 'America/Phoenix',
                                'bucket_s': BUCKET_S, 'rows': rows, 'book': book})
            if used + len(text) > COLD_MAX_BYTES:
                state = 'FULL'
                break
            try:
                with self.db:
                    self.records.append(COLD_NAMESPACE, day, day, text, hashlib.sha256(text.encode()).hexdigest())
                    back = cold_decode(self.records.read(COLD_NAMESPACE, day)[0])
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
        days = self.db.execute('SELECT COUNT(*) FROM day_records WHERE namespace=?', (COLD_NAMESPACE,)).fetchone()[0]
        self.cold = {'status': state, 'packed_last_run': packed, 'days': days, 'bytes': used,
                     'max_bytes': COLD_MAX_BYTES, 'error': error, 'at': int(now)}
        self.store.put('archive:cold', self.cold)
        self.store.put('archive:days', self.days)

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
        sealed = None
        if not rows:
            try:
                sealed = db.execute('SELECT payload, sha256 FROM day_records WHERE namespace=? AND identity=?',
                                    (COLD_NAMESPACE, day)).fetchone()
            except sqlite3.OperationalError:  # a database from before 0.3.32 has no day_records table
                sealed = None
    finally:
        db.close()
    if sealed is not None:
        if hashlib.sha256(sealed[0].encode()).hexdigest() != sealed[1]:
            raise ValueError('ARCHIVE_DIGEST_MISMATCH')
        doc = cold_decode(sealed[0])
        if doc.get('day') != day:
            raise ValueError('ARCHIVE_READBACK_MISMATCH')
        return doc['rows'], doc['book']
    days = json.loads(book[0]) if book else {}
    return rows, {entity: recs[day] for entity, recs in days.items() if isinstance(recs, dict) and day in recs}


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
