"""Rows older than the learners read, kept for good (MB-FABRIC-238; the data retention rule).

Until now the hourly clean-up deleted every row past an age. From here on a whole local day leaves its working table only
through this module. The pattern is Water AI 0.2.4's and House Health AI 0.1.4's; this copy takes its tables by name, so
Pool AI and Cooling AI carry it byte for byte:

1. the day's rows and its `book` (what the App noted about reading that day) are packed into one record (gzip of compact
   JSON) with its SHA-256 and written to `kept_days`, read back and compared inside the same transaction, then committed;
2. the committed record is opened again through a separate read-only connection, the way any later reader opens it;
3. only rows that came out of that opened copy are deleted from their table, by exact value.

A stop anywhere in between leaves a row in its table, in the copy, or in both, never in neither; the next run finishes
the day. The table is append only (triggers refuse a change or a delete). Rows that turn up for a day already kept go
into a further part of that day; a row a good part already holds is not kept twice. Readings set aside by pi_clock.py are
not here: they stay in their own table, never cleared.

One day an hour, so a long backlog never makes a long minute. When the budget is reached, a write fails, or a copy does
not read back, nothing of that day is deleted: `state` says why and the runtime reports the App's database as a problem.
One kept record is opened and checked at every run, in turn, so a copy that went bad on the disk is named, not found
years later. Pure SQLite on the App's own database; no network.
"""
import gzip
import hashlib
import json
import sqlite3
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA = 'house_brain_kept_day.v1'
ZONE = ZoneInfo('America/Phoenix')   # no summer time: every local day is 86,400 s and starts on a whole UTC hour
MAX_BYTES = 80 * 1024 * 1024         # each App's database limit was raised by exactly this much
NEAR_FULL = 0.9
DAYS_PER_RUN = 1
TRIES_PER_RUN = 3                    # days that fail are tried after the others, and never more than this many in a run
MAX_PARTS = 16                       # a day that keeps failing its opening cannot fill the table with copies


def local_day(at):
    return datetime.fromtimestamp(at, ZONE).strftime('%Y-%m-%d')


def local_midnight(day):
    return datetime.fromisoformat(day).replace(tzinfo=ZONE).timestamp()


def pack(app, day, part, rows, book):
    """One local day as compressed bytes. `rows` is {table: {'columns': [...], 'rows': [...]}}; every value stays exact:
    numbers to the last digit, text to the last character."""
    tables = {name: {'columns': list(t['columns']), 'values': [list(c) for c in zip(*t['rows'])]}
              for name, t in rows.items()}
    doc = {'schema_version': SCHEMA, 'app': app, 'day': day, 'part': part, 'timezone': ZONE.key, 'tables': tables, 'book': book}
    return gzip.compress(json.dumps(doc, allow_nan=False, sort_keys=True, separators=(',', ':')).encode(), mtime=0)


def unpack(app, day, part, payload, sha256):
    """(rows as (table, value, ...), book) of one kept record; ValueError when it is not exactly what was sealed under
    this App, day and part."""
    if not isinstance(payload, bytes) or hashlib.sha256(payload).hexdigest() != sha256:
        raise ValueError('checksum does not match')
    try:
        doc = json.loads(gzip.decompress(payload))
        if (doc['schema_version'], doc['app'], doc['day'], doc['part']) != (SCHEMA, app, day, part) \
                or not isinstance(doc['book'], dict):
            raise ValueError('not the record of this day')
        rows = [(name, *row) for name, table in sorted(doc['tables'].items()) for row in zip(*table['values'], strict=True)]
    except (ValueError, OSError, EOFError, KeyError, TypeError, AttributeError) as error:
        raise ValueError('record does not open') from error
    return rows, doc['book']


def read_day(path, app, day):
    """The kept copy of one local day, on its own read-only connection: every row once as (table, value, ...), the books
    of its parts, and the parts that no longer open. A day that was never kept has no parts."""
    db = sqlite3.connect(f'{Path(path).absolute().as_uri()}?mode=ro', uri=True, timeout=3)
    try:
        records = db.execute('SELECT part, payload, sha256 FROM kept_days WHERE day=? ORDER BY part', (day,)).fetchall()
    finally:
        db.close()
    rows, books, bad = {}, [], []
    for part, payload, sha256 in records:
        try:
            got, book = unpack(app, day, part, payload, sha256)
        except ValueError:
            bad.append(part)
            continue
        rows.update(dict.fromkeys(got))
        books.append(book)
    return {'day': day, 'parts': len(records), 'bad_parts': bad, 'books': books, 'rows': list(rows)}


class KeptDays:
    def __init__(self, store, app, tables, max_bytes=MAX_BYTES):
        """`tables` is {name: columns} of the App's own working tables; each has its time in seconds in column `t`."""
        self.store, self.db, self.app, self.tables, self.max_bytes = store, store.db, app, tables, max_bytes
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
        self.troubled = {}      # day -> why it could not be kept at its last try
        self.state = {'status': 'OK', 'error': None, 'max_bytes': max_bytes, 'days_waiting': 0,
                      'bad_records': store.get('kept_days:bad', []), **self._totals()}

    @property
    def stuck(self):
        """True while an old day cannot be kept, so it is not being cleared."""
        return self.state['status'] != 'OK'

    def used(self):
        return self.db.execute('SELECT COALESCE(SUM(length(payload)), 0) FROM kept_days').fetchone()[0]

    # -- one day ----------------------------------------------------------------------------------
    def _rows(self, start, end):
        return [(name, *row) for name, columns in sorted(self.tables.items()) for row in self.db.execute(
            f'SELECT {", ".join(columns)} FROM {name} WHERE t >= ? AND t < ? ORDER BY {", ".join(columns)}', (start, end))]

    def _seal(self, day, rows, book, now):
        """Write one record, read it back and compare it, in one transaction. False when the budget is reached."""
        part = self.db.execute('SELECT COALESCE(MAX(part), 0) + 1 FROM kept_days WHERE day=?', (day,)).fetchone()[0]
        if part > MAX_PARTS:
            raise ValueError('too many copies of one day')
        payload = pack(self.app, day, part, {name: {'columns': columns, 'rows': [r[1:] for r in rows if r[0] == name]}
                                             for name, columns in self.tables.items()}, book)
        if self.used() + len(payload) > self.max_bytes:
            return False
        with self.db:
            self.db.execute('INSERT INTO kept_days VALUES (?,?,?,?,?,?)',
                            (day, part, len(rows), float(now), payload, hashlib.sha256(payload).hexdigest()))
            back = self.db.execute('SELECT payload, sha256 FROM kept_days WHERE day=? AND part=?', (day, part)).fetchone()
            if unpack(self.app, day, part, *back) != (rows, book):
                raise ValueError('copy does not read back')
        return True

    def _clear(self, start, end, rows):
        """Delete exactly these rows; all of the day's rows must be gone after it, or none is deleted."""
        with self.db:
            for name, columns in self.tables.items():
                self.db.executemany(f'DELETE FROM {name} WHERE ' + ' AND '.join(f'{c} IS ?' for c in columns),
                                    [r[1:] for r in rows if r[0] == name])
            if self._rows(start, end):
                raise ValueError('a row is not in the kept copy')

    def keep_day(self, day, book, now):
        """Keep one whole local day, then clear it from its tables. False when there is no room to keep it."""
        start = local_midnight(day)
        rows = self._rows(start, start + 86400)
        kept = read_day(self.store.path, self.app, day)
        held = set(kept['rows'])
        new = [r for r in rows if r not in held]
        if new or (book and book not in kept['books']):
            if not self._seal(day, new, book, now):
                return False
            kept = read_day(self.store.path, self.app, day)
        held = set(kept['rows'])
        if any(r not in held for r in rows) or (book and book not in kept['books']):
            raise ValueError('copy does not read back')
        if rows:
            self._clear(start, start + 86400, rows)
        return True

    # -- the hourly run -----------------------------------------------------------------------------
    def due(self, before, books):
        """The whole local days that ended by the time `before` and still have rows here or a book, oldest first."""
        edge = local_midnight(local_day(before))
        hours = {hour for name in self.tables for (hour,) in self.db.execute(
            f'SELECT DISTINCT CAST(t / 3600 AS INTEGER) FROM {name} WHERE t < ?', (edge,))}
        return sorted({local_day(hour * 3600) for hour in hours} | {day for day in books if local_midnight(day) < edge})

    def run(self, before, books, now):
        """Keep the oldest day that is due. `books` is {day: what the App noted about it}. Returns the days that are now
        kept and cleared; the caller then drops their books."""
        done, tries, full, fault, waiting = [], 0, False, None, self.state['days_waiting']
        try:
            due = self.due(before, books)
            waiting = len(due)
            self.troubled = {day: why for day, why in self.troubled.items() if day in due}
            for day in sorted(due, key=lambda d: (d in self.troubled, d)):
                if len(done) >= DAYS_PER_RUN or tries >= TRIES_PER_RUN:
                    break
                tries += 1
                try:
                    if not self.keep_day(day, books.get(day) or {}, now):
                        full = True
                        break
                    done.append(day)
                    self.troubled.pop(day, None)
                except (ValueError, TypeError) as problem:      # this day stays where it is; the others go on
                    self.troubled[day] = str(problem)
            self.state = {**self.state, 'bad_records': self._check_one(now), **self._totals()}
        except (sqlite3.Error, OSError) as problem:
            fault = type(problem).__name__
        for day, why in sorted(self.troubled.items())[:1]:
            fault = fault or f'{day}: {why}'
        self.state = {**self.state, 'status': 'FULL' if full else 'FAILED' if fault else 'OK', 'error': fault, 'at': int(now),
                      'kept_last_run': len(done), 'days_waiting': waiting - len(done), 'max_bytes': self.max_bytes}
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
                unpack(self.app, day, part, payload, sha256)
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
                'days_of_room': max(0, int((self.max_bytes - used) / recent)) if recent else None}
