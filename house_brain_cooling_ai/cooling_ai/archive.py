"""Archive before delete (0.3.1, MB-FABRIC-145 A5) and the clock-jump prune guard (A8).

The owner's standing rule (2026-11-15, docs/governance/DATA_RETENTION_STANDARD.md): AI test runs and scores are never
deleted; they are archived first. Cooling AI's own scores (scorecard days, regret-ledger days, frozen 1-hour and
overnight forecasts, Humid Boost runs) use live-only inputs (Pause, panic, human override, evap mode, thermostat), so
they cannot be rebuilt from any archive. Before one leaves its working copy it is written here as a sealed record:
append-only, checksummed, in the same App-owned database (so the App's backup carries it), and read back. The
working copy is trimmed only after that read-back matched. When the archive budget is full or a write fails, nothing is
trimmed and the page says so. The pattern is Systems AI 0.3.35's ``day_records`` (namespace per kind, triggers that
refuse UPDATE and DELETE). The 5-minute learning grid is not here: from 0.3.2 its old days go to kept_days.py.
"""
import hashlib
import json
import sqlite3

from .pi_clock import elapsed

BUDGET_BYTES = 24 * 1024 * 1024     # every sealed record together; at the budget nothing more is trimmed
NAMESPACES = ('cooling-scorecard-day-v1', 'cooling-regret-day-v1', 'cooling-forecast-1h-v1',
              'cooling-forecast-overnight-v1', 'cooling-boost-run-v1')
JUMP_S = 2 * 86400                  # a cycle more than this after the last one: the clock may have jumped
RELEASE_S = 7 * 86400               # a held prune is allowed again after this long of steady cycles
GUARD_KEY = 'prune:guard'


class Mismatch(Exception):
    """A sealed record whose checksum or read-back does not match; nothing is trimmed."""


def _text(payload):
    return json.dumps(payload, allow_nan=False, sort_keys=True, separators=(',', ':'))


class Sealed:
    """Append-only records; the caller trims its working copy only when ``seal`` returned True."""

    def __init__(self, store):
        self.store = store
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
        self.db.commit()
        self.used = self.db.execute('SELECT COALESCE(SUM(length(payload)), 0) FROM day_records').fetchone()[0]
        self.status, self.error, self.sealed = 'IDLE', None, 0

    def read(self, namespace, identity):
        row = self.db.execute('SELECT payload, sha256 FROM day_records WHERE namespace=? AND identity=?',
                              (namespace, identity)).fetchone()
        if row is None:
            return None
        if hashlib.sha256(row[0].encode()).hexdigest() != row[1]:
            raise Mismatch('checksum')
        return json.loads(row[0])

    def seal(self, namespace, key, day, payload):
        """Write one record and read it back. True only when the archived copy equals ``payload``; the identity
        carries the content digest, so the same content twice is one record and different content never clashes."""
        if namespace not in NAMESPACES:
            raise KeyError(namespace)
        text = _text(payload)
        digest = hashlib.sha256(text.encode()).hexdigest()
        identity = f'{key}:{digest[:16]}'
        try:
            if self.read(namespace, identity) == json.loads(text):
                return True
            if self.used + len(text) > BUDGET_BYTES:
                self.status, self.error = 'FULL', None
                return False
            with self.db:
                self.db.execute('INSERT INTO day_records VALUES (?,?,?,?,?)', (namespace, identity, day, text, digest))
            if self.read(namespace, identity) != json.loads(text):
                raise Mismatch('read-back')
        except (Mismatch, ValueError, OSError, sqlite3.Error) as exc:
            self.status = 'FAILED'
            self.error = ('sealed copy did not match its ' + str(exc)) if isinstance(exc, Mismatch) else \
                'archive write failed (' + type(exc).__name__ + ')'
            return False
        self.used += len(text)
        self.sealed += 1
        self.status, self.error = 'OK', None
        return True

    def report(self):
        counts = dict(self.db.execute('SELECT namespace, COUNT(*) FROM day_records GROUP BY namespace').fetchall())
        return {'status': self.status, 'error': self.error, 'bytes': self.used, 'budget_bytes': BUDGET_BYTES,
                'records': {n: counts.get(n, 0) for n in NAMESPACES}, 'sealed_since_start': self.sealed,
                'note': 'Scores leave the working copy only after a sealed, read-back copy exists; when full or '
                        'failing nothing is trimmed.'}


def trim_list(sealed, namespace, items, keep, day_of, key_of):
    """Keep the newest ``keep`` items; each older one is sealed first and dropped only if that worked."""
    if len(items) <= keep:
        return items
    old, kept = items[:-keep], items[-keep:]
    stay = [item for item in old if not sealed.seal(namespace, key_of(item), day_of(item), item)]
    return stay + kept


class PruneGuard:
    """A8: an age-based delete is refused after a cycle that came more than JUMP_S after the previous one (a clock
    jump, or a long stop), until RELEASE_S of steady cycles have passed, or the clock is back near the old time.
    The last cycle time is kept in the store, so a restart does not hide a jump."""

    def __init__(self, store):
        self.store = store
        self.state = store.get(GUARD_KEY, {'last_at': None, 'hold': None})
        self.saved_at = 0

    def observe(self, now):
        last, hold = self.state.get('last_at'), self.state.get('hold')
        changed = False
        if isinstance(last, (int, float)) and now - last > JUMP_S and hold is None:
            hold = {'since': now, 'from': last}
            changed = True
        elif hold is not None and (now - hold['since'] >= RELEASE_S or now < hold['from'] + JUMP_S):
            hold, changed = None, True
        self.state = {'last_at': now, 'hold': hold}
        if changed or elapsed(now, self.saved_at, 3600):
            self.store.put(GUARD_KEY, self.state)
            self.saved_at = now

    def allowed(self):
        return self.state.get('hold') is None

    def report(self):
        hold = self.state.get('hold')
        return {'prune_allowed': hold is None, 'held_since': hold['since'] if hold else None,
                'note': None if hold is None else 'The clock moved forward more than 2 days since the last cycle '
                                                  '(a clock jump or a long stop): no age-based delete for 7 days.'}
