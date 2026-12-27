"""The App's own bounded history, and the recorder backfill that fills it once.

One table in the App's own SQLite (never the recorder): `pts`, the change points of the listed
series (room temperatures, house humidity and dew point, the Arbiter phase, the UPS status, runtime,
charge and load). Constant readings are not repeated: a reading holds until the next change, so a
constant is idle, not missing. A gap (`unknown`/`unavailable`) is stored as a gap and is never filled.

The backfill reads one series-day a minute, oldest day first, never today, for the listed series only;
a failed read is retried at most 3 times (15, then 30 minutes apart) and never filled in.

0.1.2 (MB-FABRIC-153):
- Silence stamps (A3). When nothing was collected for more than SILENCE_S (the App or the Pi was stopped, or the
  kill switch held collection), the first collection after it writes one gap point per listed series at the last
  collection + 60 s. A held reading therefore never covers time the App did not see; only readings Home
  Assistant's recorder actually holds can fill that span, through the nightly backfill. A span the recorder also
  missed stays a gap.
- The backfill skips a recorder point when a stored point with the same reading lies within DUPLICATE_S after
  it (A8): the live copy of the same change, seen a few seconds later, is kept once, not twice.

0.1.4 (MB-FABRIC-193): `pts` holds the last 45 whole local days for the learners. An older day is never just deleted: it
goes into a sealed, checked copy kept for good (kept_days.py) and leaves `pts` only after that copy reads back.
A backfill entry stamped more than an hour ahead of now was made while the clock was wrong and is read again.

0.1.4 (MB-FABRIC-217): readings stamped in the future by a clock that ran ahead are kept, but never used as real ones.
- Each silence is also noted as a span the App never lived through (`silences`). When the clock goes back INTO such a
  span, and the time lived since fits, the clock had jumped ahead: every point later than now moves to `clock_ahead`
  (in one step, nothing deleted), so no learner sees it now or when that time really comes. The stretch the App lived
  on the wrong clock is noted in `clock_spans`, and the backfill leaves out what the recorder stamped in it.
- When the clock goes back to a time the App has already lived through, it is the clock of NOW that is behind (or was
  ahead for longer than its error): no point can be told to be wrong, so none is moved. Once the clock is past the
  time it had reached before, the silence starts there, so putting it right is never taken for a jump ahead.
- The set-aside points of a day go into that day's kept copy (book entry `clock_ahead`) when the day is 45 days old.

0.1.5 (MB-FABRIC-232): an ordinary stop is never taken for a clock that ran ahead. `host` (host_clock.py) says which boot
this is and whether the clock is set from the network, read before `now`.
- In the same boot the clock that only goes forward tells how long was really passed, also across a restart of the App:
  a stop whose length fits is an ordinary one and is not noted in `silences`.
- Nothing is moved before the host says that its clock is set, whatever the silences suggest: until then the later time
  may be the right one. Once it says so, every point later than now was noted on a wrong clock and is moved, also when
  the silences cannot tell since when.
"""
import bisect
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from .entities import GAP, HISTORY, number, token
from .kept_days import KeptDays
from .store import encode

ZONE = ZoneInfo('America/Phoenix')
KEEP_DAYS = 45
PURGE_DAYS = 40
LOOKBACK_S = 3600
MAX_TRIES = 3
RETRY_S = 15 * 60
MAX_POINTS_PER_DAY = 5000
MAX_HISTORY_ROWS = 50000
SILENCE_S = 120          # no collection for longer than this leaves a gap at the last collection + 60 s
DUPLICATE_S = 90         # a recorder point this close before a stored point with the same reading is one change
CLOCK_AHEAD = 'clock_ahead'   # the book entry of a kept day that holds its set-aside points
CLOCK_SLACK_S = 3600     # a stamp further ahead of now than this was made by a clock that was wrong


def local(at):
    return datetime.fromtimestamp(at, ZONE)


def local_midnight(day):
    return datetime.fromisoformat(day).replace(tzinfo=ZONE).timestamp()


def local_day(at):
    return local(at).strftime('%Y-%m-%d')


def days_to_fetch(now):
    """Complete local days still in the recorder's window, oldest first (the next purge takes the oldest)."""
    today = local(now).date()
    return [(today - timedelta(days=n)).isoformat() for n in range(PURGE_DAYS - 1, 0, -1)]


def _stamp(value):
    dt = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('TIMEZONE_REQUIRED')
    return dt.timestamp()


def changes(rows, entity):
    """(time, state) pairs from a history reply for one entity; strict, sorted by time (stable). Anything
    malformed is ValueError, never a crash; a state that is not text is a gap."""
    if not isinstance(rows, list) or len(rows) > 1:
        raise ValueError('HISTORY_SHAPE')
    first = rows[0] if rows else []
    if not isinstance(first, list):
        raise ValueError('HISTORY_SHAPE')
    if len(first) > MAX_HISTORY_ROWS:
        raise ValueError('HISTORY_TOO_MANY_ROWS')   # a failed read, retried, never a silently cut day
    out = []
    for row in first:
        if not isinstance(row, dict):
            raise ValueError('HISTORY_ROW_INVALID')
        if 'entity_id' in row and row['entity_id'] != entity:
            raise ValueError('HISTORY_ENTITY_MISMATCH')
        state = row.get('state')
        out.append((_stamp(row.get('last_changed') or row.get('last_updated')), state if isinstance(state, str) else None))
    return sorted(out, key=lambda p: p[0])


def as_point(state):
    """(value, word) for a stored change point: numbers as value, words as a safe token, a gap as 'na'."""
    if state in GAP:
        return None, 'na'
    n = number(state)
    return (n, None) if n is not None else (None, token(state))


def thin(rows):
    """At most one numeric reading a minute (the last in it), as live collection keeps; words and gaps are
    never thinned."""
    out = []
    for row in rows:
        if out and row[2] is not None and out[-1][2] is not None and int(row[1] // 60) == int(out[-1][1] // 60):
            out[-1] = row
        else:
            out.append(row)
    return out


class Series:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS pts (entity TEXT NOT NULL, t REAL NOT NULL, v REAL, s TEXT,
                                          PRIMARY KEY (entity, t));
          CREATE TABLE IF NOT EXISTS silences (start REAL PRIMARY KEY, end REAL NOT NULL);
          CREATE TABLE IF NOT EXISTS clock_ahead (entity TEXT NOT NULL, t REAL NOT NULL, v REAL, s TEXT,
                                                  noted_at REAL NOT NULL, PRIMARY KEY (entity, t, noted_at));
          CREATE TABLE IF NOT EXISTS clock_spans (start REAL NOT NULL, end REAL NOT NULL, noted_at REAL NOT NULL);
        ''')
        self.db.commit()
        self.kept = KeptDays(store)
        self.days = store.get('history:days', {})
        self.last = store.get('series:last', {})
        self.put_back = False       # True for the one collection that found the clock put back

    # -- live -------------------------------------------------------------------------------
    def add_live(self, states, now):
        rows = []
        for entity in sorted(HISTORY):
            if entity not in states:
                continue
            value, word = as_point(states[entity].get('state'))
            mark = f'{value}|{word}'
            if self.last.get(entity) != mark:
                self.last[entity] = mark
                rows.append((entity, float(now), value, word))
        with self.db:
            self.db.executemany('INSERT OR REPLACE INTO pts VALUES (?,?,?,?)', rows)
        if rows:
            self.store.put('series:last', self.last)

    def _really_passed(self, last, mono, boot):
        """The seconds since the last collection by the clock that only goes forward; None in a new or unknown boot."""
        was = self.store.get('series:boot') or {}
        if not boot or was.get('boot') != boot or None in (last, mono, was.get('mono')) or mono < was['mono']:
            return None
        return mono - was['mono']

    def mark_silence(self, now, mono=None, host=(None, None)):
        """Write a gap point per listed series when the last collection is more than SILENCE_S ago (see the
        module notes), then record this collection. Returns the gap's time, or None."""
        last = self.store.get('series:collected_at')
        stamped = None
        self.put_back = False
        behind = self.store.get('series:behind')
        boot, host_set = host
        passed = self._really_passed(last, mono, boot)
        if isinstance(last, (int, float)) and now < last:
            self.put_back = (boot is None or bool(host_set)) and self._set_aside(now, last)
            if not self.put_back:
                behind = max(behind or 0, last)             # a time already lived through, up to here
                self.store.put('series:behind', behind)
        if host_set and behind is not None and behind - now > SILENCE_S:
            self.put_back = self._set_aside(now, behind, sure=True)
            behind = None                                   # the host's clock is right: that later time was the wrong one
            self.store.put('series:behind', None)
            # What was not seen begins after the newest reading left, not in the middle of real ones.
            last = max(last, self.db.execute('SELECT COALESCE(MAX(t), 0) FROM pts WHERE s IS NOT ?', ('na',)).fetchone()[0])
        elif behind is not None and now >= behind:
            last, behind = behind, None                     # past it again: only what follows it was not seen
            self.store.put('series:behind', None)
        if isinstance(last, (int, float)) and now - last > SILENCE_S:
            stamped = float(last) + 60
            with self.db:
                self.db.executemany('INSERT OR IGNORE INTO pts VALUES (?,?,?,?)',
                                    [(entity, stamped, None, 'na') for entity in sorted(HISTORY)])
                if behind is None and not (passed is not None and abs(now - last - passed) <= SILENCE_S):
                    self.db.execute('INSERT OR REPLACE INTO silences VALUES (?,?)', (float(last), float(now)))
            # The next live reading is written again, even when it equals the one before the silence.
            self.last = {entity: 'None|na' for entity in HISTORY}
            self.store.put('series:last', self.last)
            silences = self.store.get('series:silences', 0)
            self.store.put('series:silences', silences + 1)
        with self.db:                       # both or neither: the two clocks are only worth something as a pair
            self.db.executemany('INSERT OR REPLACE INTO kv VALUES (?,?)', [
                ('series:collected_at', encode(float(now))), ('series:boot', encode({'boot': boot, 'mono': mono}))])
        return stamped

    def _set_aside(self, now, last, sure=False):
        """The clock went back from `last` to `now`. When it had been ahead (see the module notes), move every point
        later than now out of the learners' table and return True. One transaction: a stop leaves all of it or none.
        `sure`: the host said that the clock is right now, so it had been ahead, also when no silence shows since when."""
        jump = self.db.execute('SELECT start, end FROM silences WHERE start <= ? AND end > ? ORDER BY end DESC LIMIT 1',
                               (now, now)).fetchone()
        if jump is None and not sure:
            return False            # a time the App already lived through: the clock is behind now, not ahead before
        start, end = jump or (now, now)
        later = self.db.execute('SELECT COALESCE(SUM(end - start), 0) FROM silences WHERE start >= ?', (end,)).fetchone()[0]
        if last - end - later > now - start + SILENCE_S and not sure:
            return False            # more time lived since that jump than has really passed: it was an ordinary stop
        for recs in self.days.values():         # days read on the wrong clock are read again
            for day in [d for d, rec in recs.items() if rec.get('at', 0) > now]:
                recs.pop(day)
        self.last = {}              # the next live reading is written again, even when it did not change
        with self.db:
            self.db.execute('INSERT INTO clock_ahead SELECT entity, t, v, s, ? FROM pts WHERE t > ?', (now, now))
            self.db.execute('DELETE FROM pts WHERE t > ?', (now,))
            self.db.execute('INSERT INTO clock_spans VALUES (?,?,?)', (end, last, now))
            self.db.execute('DELETE FROM silences WHERE start > ?', (now,))
            self.db.execute('UPDATE silences SET end=? WHERE start=?', (now, start))
            self.db.executemany('INSERT OR REPLACE INTO kv VALUES (?,?)',
                                [('series:last', encode(self.last)), ('history:days', encode(self.days)),
                                 ('series:put_back', encode(True))])       # until the runtime did its part (collect)
        return True

    def _wrong_clock(self, points):
        """The recorder's points without those it stamped while the clock was ahead. At the time those stamps name, the
        App's own live points stand; a real recorder point inside the span is left out with them."""
        spans = self.db.execute('SELECT start, end FROM clock_spans').fetchall()
        return [p for p in points if not any(a - SILENCE_S <= p[0] <= b + SILENCE_S for a, b in spans)]

    # -- backfill -----------------------------------------------------------------------------
    def _needs(self, entity, day, now):
        rec = self.days.get(entity, {}).get(day)
        if rec is not None and rec.get('at', 0) > now + CLOCK_SLACK_S:
            return True         # read while the clock was ahead: the day may not have been over
        return rec is None or (rec.get('status') == 'FAILED' and rec.get('tries', 0) < MAX_TRIES
                               and now - rec.get('at', 0) >= RETRY_S * rec.get('tries', 0))

    def pending(self, now):
        """The next (series, day) to read: oldest day first. A failed one waits before its retry."""
        for day in days_to_fetch(now):
            for entity in sorted(HISTORY):
                if self._needs(entity, day, now):
                    return entity, day
        return None

    def waiting(self, now):
        return sum(1 for d in days_to_fetch(now) for e in HISTORY if self.days.get(e, {}).get(d) is None)

    def backfill_step(self, read, now):
        """Read one series-day through `read(entity, start, end)`, which the runtime supplies and which returns
        None when the read failed (this module itself never touches the network). Returns 'IDLE' when nothing
        is pending, else the stored status. A failed read is retried at most MAX_TRIES times, never filled in."""
        nxt = self.pending(now)
        if nxt is None:
            return 'IDLE'
        entity, day = nxt
        start = local_midnight(day)
        end = start + 86400
        rec = self.days.setdefault(entity, {}).setdefault(day, {'tries': 0})
        rec['tries'] = rec.get('tries', 0) + 1
        try:
            raw = read(entity, start - LOOKBACK_S, end)
            if raw is None:
                raise ValueError('READ_FAILED')
            got = self._wrong_clock(changes(raw, entity))
        except ValueError:
            rec.update(status='FAILED', at=int(now))
            self.store.put('history:days', self.days)
            return 'FAILED'
        held = [p for p in got if p[0] <= start][-1:]
        inside = [(max(t, start), s) for t, s in held] + [p for p in got if start < p[0] < end]
        rows = thin([(entity, float(t)) + as_point(s) for t, s in inside])
        rows = self._not_duplicates(entity, rows)
        truncated = len(rows) > MAX_POINTS_PER_DAY
        if truncated:
            # The kept points end with a gap, so the last kept reading is never held past what was kept.
            rows = rows[:MAX_POINTS_PER_DAY - 1] + [(entity, rows[MAX_POINTS_PER_DAY - 1][1], None, 'na')]
        with self.db:
            # Live points win: a backfilled point never replaces one seen live.
            self.db.executemany('INSERT OR IGNORE INTO pts VALUES (?,?,?,?)', rows)
        status = 'DONE' if rows else 'EMPTY'
        rec.update(status=status, rows=len(rows), at=int(now), truncated=truncated)
        self.store.put('history:days', self.days)
        return status

    def _not_duplicates(self, entity, rows):
        """Drop a recorder point when a stored point with the same reading lies within DUPLICATE_S after it."""
        if not rows:
            return rows
        stored = self.db.execute('SELECT t, v, s FROM pts WHERE entity=? AND t >= ? AND t <= ? ORDER BY t',
                                 (entity, rows[0][1], rows[-1][1] + DUPLICATE_S)).fetchall()
        if not stored:
            return rows
        times = [t for t, _, _ in stored]
        out = []
        for row in rows:
            i, j = bisect.bisect_right(times, row[1]), bisect.bisect_right(times, row[1] + DUPLICATE_S)
            if not any((v, w) == (row[2], row[3]) for _, v, w in stored[i:j]):
                out.append(row)
        return out

    # -- reading back ---------------------------------------------------------------------------
    def points(self, entity, since):
        """Change points (t, value, word) of one series, with the point held at `since` first."""
        held = self.db.execute('SELECT t, v, s FROM pts WHERE entity=? AND t < ? ORDER BY t DESC LIMIT 1',
                               (entity, since)).fetchall()
        rows = self.db.execute('SELECT t, v, s FROM pts WHERE entity=? AND t >= ? ORDER BY t', (entity, since)).fetchall()
        return [tuple(r) for r in held + rows]

    def report(self, now):
        waiting = self.waiting(now)
        counts = {s: sum(r.get('status') == s for recs in self.days.values() for r in recs.values())
                  for s in ('DONE', 'EMPTY', 'FAILED')}
        return {'status': 'BACKFILLING' if waiting else 'KEEPING', 'entity_days_waiting': waiting, **counts,
                'points': self.db.execute('SELECT COUNT(*) FROM pts').fetchone()[0],
                'silences_marked': self.store.get('series:silences', 0),
                'clock_ahead': {
                    'times': self.db.execute('SELECT COUNT(*) FROM clock_spans').fetchone()[0],
                    'points_set_aside': self.db.execute('SELECT COUNT(*) FROM clock_ahead').fetchone()[0]},
                'kept_days': self.kept.state}

    def due(self, now):
        """[(day, start, book)] for every whole local day older than KEEP_DAYS that still has points in `pts`, set-aside
        points, or an entry in the backfill day book, oldest first. The book holds the last two."""
        cutoff = local_midnight(local_day(now - KEEP_DAYS * 86400))
        days = {local_day(t) for (t,) in self.db.execute('SELECT t FROM pts WHERE t < ?', (cutoff,))}
        days |= {day for recs in self.days.values() for day in recs if local_midnight(day) < cutoff}
        aside = {}
        for row in self.db.execute('SELECT * FROM clock_ahead WHERE t < ? ORDER BY entity, t, noted_at', (cutoff,)):
            aside.setdefault(local_day(row[1]), []).append(list(row))
        out = []
        for day in sorted(days | set(aside)):
            book = {e: recs[day] for e, recs in sorted(self.days.items()) if day in recs}
            if day in aside:
                book[CLOCK_AHEAD] = aside[day]
            out.append((day, local_midnight(day), book))
        return out

    def prune(self, now):
        """Keep the days older than KEEP_DAYS for good, and only then clear them here (kept_days.py). A day that could
        not be kept stays, points and book entries both."""
        due = self.due(now)
        done = self.kept.run(due, now)
        for recs in self.days.values():
            for day in done:
                recs.pop(day, None)
        if done:
            with self.db:
                self.db.executemany('DELETE FROM clock_ahead WHERE entity=? AND t=? AND v IS ? AND s IS ? AND noted_at=?',
                                    [row for day, _, book in due if day in done for row in book.get(CLOCK_AHEAD, ())])
                self.store.put('history:days', self.days)       # commits both
