"""RO minutes and change points older than 120 days, kept for good (0.2.4, MB-FABRIC-223; the data retention rule).

Until 0.2.3 the hourly prune deleted every `psi` and `pts` row older than series.KEEP_DAYS. Now a whole local day leaves
these tables only through this module, which is House Health AI 0.1.4's (MB-FABRIC-193) with the RO minutes added:

1. the day's rows and its book (the backfill entries) are packed into one record (gzip of compact JSON) with its
   SHA-256 and written to the `kept_days` table, read back and compared inside the same transaction, then committed;
2. the committed record is opened again through a separate read-only connection, the way any later reader opens it;
3. only the rows that came out of that kept copy are deleted from `psi` and `pts`, by exact value.

A stop anywhere in between leaves the rows in the tables, in the copy, or in both, never in neither; the next run
finishes the day. The table is append only (triggers refuse a change or a delete). Rows that turn up for a day already
kept (the clock was wrong for a while, or a copy went bad) go into a further part of that day; a row a good part already
holds is not kept twice. Readings set aside by pi_clock.py are not here: they stay in their own table, never cleared.

When the budget (MAX_BYTES) is reached, a write fails, or a copy does not read back, nothing is deleted: the rows stay,
`state` says why, and the runtime reports the App's database as a problem. One kept record is opened and checked at every
run, in turn, so a copy that went bad on the disk is named instead of found years later.
Pure SQLite on the App's own database; no network.
"""
import gzip
import hashlib
import json
import sqlite3
from pathlib import Path

from .entities import RO_PRESSURE

SCHEMA = 'house_brain_water_ai_kept_day.v1'
MAX_BYTES = 80 * 1024 * 1024     # about twelve years at a busy test day's rate (sizing: the 0.2.4 record)
NEAR_FULL = 0.9
DAYS_PER_RUN = 3                 # each run is one minute's work; a long backlog is worked off over some hours
MAX_PARTS = 16                   # a day that keeps failing its read-back cannot fill the table with copies


# The RO minutes stand in the copy beside the change points, under the pressure sensor's own id.
DAY_ROWS = ('SELECT entity, t, v, s FROM pts WHERE t >= :a AND t < :b '
            'UNION ALL SELECT :ro, t, v, NULL FROM psi WHERE t >= :a AND t < :b ORDER BY 1, 2')


def pack(day, part, rows, book):
    """One local day as compressed bytes: per series its times, values and words, exact to the last digit."""
    points = {}
    for entity, t, v, s in rows:
        columns = points.setdefault(entity, [[], [], []])
        for column, value in zip(columns, (t, v, s)):
            column.append(value)
    doc = {'schema_version': SCHEMA, 'day': day, 'part': part, 'timezone': 'America/Phoenix', 'points': points,
           'book': book}
    return gzip.compress(json.dumps(doc, allow_nan=False, sort_keys=True, separators=(',', ':')).encode(), mtime=0)


def unpack(day, part, payload, sha256):
    """(rows, book) of one kept record; ValueError when it is not exactly what was sealed under this day and part."""
    if not isinstance(payload, bytes) or hashlib.sha256(payload).hexdigest() != sha256:
        raise ValueError('checksum does not match')
    try:
        doc = json.loads(gzip.decompress(payload))
        if (doc['schema_version'], doc['day'], doc['part']) != (SCHEMA, day, part) or not isinstance(doc['book'], dict):
            raise ValueError('not the record of this day')
        rows = [(entity, t, v, s) for entity, columns in sorted(doc['points'].items())
                for t, v, s in zip(*columns, strict=True)]
    except (ValueError, OSError, EOFError, KeyError, TypeError, AttributeError) as error:
        raise ValueError('record does not open') from error
    return rows, doc['book']


def read_day(path, day):
    """The kept copy of one local day, on its own read-only connection: every row once, the books of its parts, and
    the parts that no longer open. A day that was never kept has no parts."""
    db = sqlite3.connect(f'{Path(path).absolute().as_uri()}?mode=ro', uri=True, timeout=3)
    try:
        records = db.execute('SELECT part, payload, sha256 FROM kept_days WHERE day=? ORDER BY part', (day,)).fetchall()
    finally:
        db.close()
    rows, books, bad = set(), [], []
    for part, payload, sha256 in records:
        try:
            got, book = unpack(day, part, payload, sha256)
        except ValueError:
            bad.append(part)
            continue
        rows.update(got)
        books.append(book)
    return {'day': day, 'parts': len(records), 'bad_parts': bad, 'books': books,
            'rows': sorted(rows, key=lambda r: (r[0], r[1], str(r[2:])))}


class KeptDays:
    def __init__(self, store, max_bytes=MAX_BYTES):
        self.store, self.db, self.max_bytes = store, store.db, max_bytes
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS kept_days (
            day TEXT NOT NULL, part INTEGER NOT NULL, points INTEGER NOT NULL, sealed_at REAL NOT NULL,
            payload BLOB NOT NULL, sha256 TEXT NOT NULL, PRIMARY KEY(day, part));
          CREATE TRIGGER IF NOT EXISTS kept_days_no_update BEFORE UPDATE ON kept_days
            BEGIN SELECT RAISE(ABORT, 'a kept day is never changed'); END;
          CREATE TRIGGER IF NOT EXISTS kept_days_no_delete BEFORE DELETE ON kept_days
            BEGIN SELECT RAISE(ABORT, 'a kept day is never deleted'); END;
        ''')
        self.db.commit()
        self.state = {'status': 'OK', 'error': None, 'max_bytes': max_bytes}

    @property
    def stuck(self):
        """True while old days cannot be kept, so nothing is being pruned."""
        return self.state['status'] != 'OK'

    def used(self):
        return self.db.execute('SELECT COALESCE(SUM(length(payload)), 0) FROM kept_days').fetchone()[0]

    # -- one day ----------------------------------------------------------------------------------
    def _seal(self, day, rows, book, now):
        """Write one record, read it back and compare it, in one transaction. False when the budget is reached."""
        part = self.db.execute('SELECT COALESCE(MAX(part), 0) + 1 FROM kept_days WHERE day=?', (day,)).fetchone()[0]
        if part > MAX_PARTS:
            raise ValueError('too many copies of one day')
        payload = pack(day, part, rows, book)
        if self.used() + len(payload) > self.max_bytes:
            return False
        with self.db:
            self.db.execute('INSERT INTO kept_days VALUES (?,?,?,?,?,?)',
                            (day, part, len(rows), float(now), payload, hashlib.sha256(payload).hexdigest()))
            back = self.db.execute('SELECT payload, sha256 FROM kept_days WHERE day=? AND part=?', (day, part)).fetchone()
            if unpack(day, part, *back) != (sorted(rows), book):
                raise ValueError('copy does not read back')
        return True

    def _clear(self, start, end, rows):
        """Delete exactly these rows; all of the day's rows must be gone after it, or none is deleted."""
        with self.db:
            self.db.executemany('DELETE FROM pts WHERE entity=? AND t=? AND v IS ? AND s IS ?',
                                [r for r in rows if r[0] != RO_PRESSURE])
            self.db.executemany('DELETE FROM psi WHERE t=? AND v IS ?', [(t, v) for e, t, v, _ in rows if e == RO_PRESSURE])
            if self._rows(start, end):
                raise ValueError('a row is not in the kept copy')

    def _rows(self, start, end):
        return [tuple(r) for r in self.db.execute(DAY_ROWS, {'a': start, 'b': end, 'ro': RO_PRESSURE})]

    def keep_day(self, day, start, book, now):
        """Keep one whole local day, then clear it from the tables. True when nothing of it is left to keep."""
        end = start + 86400
        rows = self._rows(start, end)
        kept = read_day(self.store.path, day)
        held = set(kept['rows'])
        new = [r for r in rows if r not in held]
        if new or (book and book not in kept['books']):
            if not self._seal(day, new, book, now):
                return False
            kept = read_day(self.store.path, day)
            held = set(kept['rows'])
        if any(r not in held for r in rows):
            raise ValueError('copy does not read back')
        if book and book not in kept['books']:
            raise ValueError('book does not read back')
        if rows:
            self._clear(start, end, rows)
        return True

    # -- the hourly run -----------------------------------------------------------------------------
    def run(self, due, now):
        """Keep the days of `due` [(day, start, book)], oldest first, at most DAYS_PER_RUN. Returns the days done."""
        done, status, error = [], 'OK', None
        try:
            for day, start, book in due:
                if len(done) >= DAYS_PER_RUN:
                    break
                try:
                    if not self.keep_day(day, start, book, now):
                        status = 'FULL'
                        break
                    done.append(day)
                except ValueError as problem:    # this day stays where it is; the others go on
                    status, error = 'FAILED', f'{day}: {problem}'
            bad = self._check_one(now)
            self.state = {**self._totals(), 'bad_records': bad}
        except (sqlite3.Error, OSError) as problem:
            status, error = 'FAILED', type(problem).__name__
        self.state = {**self.state, 'status': status, 'error': error, 'at': int(now), 'kept_last_run': len(done),
                      'days_waiting': len(due) - len(done), 'max_bytes': self.max_bytes}
        return done

    def _check_one(self, now):
        """Open one kept record, a different one each hour; returns every record known to be bad ('day/part')."""
        known = set(self.store.get('kept_days:bad', []))
        found = set(known)
        count = self.db.execute('SELECT COUNT(*) FROM kept_days').fetchone()[0]
        if count:
            day, part, payload, sha256 = self.db.execute(
                'SELECT day, part, payload, sha256 FROM kept_days ORDER BY day, part LIMIT 1 OFFSET ?',
                (int(now // 3600) % count,)).fetchone()
            try:
                unpack(day, part, payload, sha256)
                found.discard(f'{day}/{part}')
            except ValueError:
                found.add(f'{day}/{part}')
        if found != known:
            self.store.put('kept_days:bad', sorted(found))
        return sorted(found)

    def _totals(self):
        days, records, points, first, last = self.db.execute(
            'SELECT COUNT(DISTINCT day), COUNT(*), COALESCE(SUM(points), 0), MIN(day), MAX(day) FROM kept_days').fetchone()
        used = self.used()
        recent = self.db.execute('SELECT AVG(n) FROM (SELECT SUM(length(payload)) AS n FROM kept_days GROUP BY day '
                                 'ORDER BY day DESC LIMIT 30)').fetchone()[0]
        return {'days': days, 'records': records, 'points': points, 'first_day': first, 'last_day': last, 'bytes': used,
                'near_full': used >= NEAR_FULL * self.max_bytes, 'bytes_per_day': round(recent) if recent else None,
                'days_of_room': int((self.max_bytes - used) / recent) if recent else None}
