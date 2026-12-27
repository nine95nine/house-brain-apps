"""Is the Pi's clock right? (MB-FABRIC-223, MB-FABRIC-231, with the rule of MB-FABRIC-232 from the start.)

The Pi has no battery clock. After a power cut it can run for some minutes on a wrong time, then its clock is set from
the network and jumps. A learner must never read what was stamped on the wrong time, nothing may be lost, and an
ordinary stop must never look like a wrong clock. So nothing is guessed from gaps. Three facts are asked instead:

- the boot's identity, /proc/sys/kernel/random/boot_id: the same boot, or a new one;
- the seconds since that boot, which no clock change touches: within one boot the size of a step is known exactly, also
  after this App was restarted;
- the kernel's own word that the clock was set from the network (adjtimex with nothing to change, which needs no right;
  the same test as the host's "NTP synchronized", which Home Assistant shows).

The rules:
1. Until the clock of this boot is known to be set, a reading is kept in `set_aside`, not in the learners' tables, and
   nothing is learned, forecast, scored or cleaned up. When the clock is then found right without having moved, the
   readings are given back. When it had to be moved, they stay aside, for good.
2. When the clock is known to be set, a stamp later than now was made by a clock that ran ahead: it moves aside.
3. Otherwise nothing is moved. A new boot with an earlier time says only that the clock is not set yet.

Nothing waits for ever: after WAIT_S without a word from the network (no internet for a day) the clock is believed and the
readings are given back. When the kernel cannot be asked, a boot counts as set after YOUNG_S or once its clock was moved,
and rule 2 needs a step back seen within one boot. Without any answer (tests, another system) the clock is believed and nothing is moved.
The three Apps that use this file carry byte-identical copies. No network, no process, no right, no write outside the
App's own database.
"""
import time
from typing import NamedTuple

STEP_S = 120             # a smaller step moves nothing: every wait in these Apps is longer
YOUNG_S = 1800           # only when the kernel cannot be asked: this long after a boot its clock is believed
WAIT_S = 86400           # the longest wait for the network's time
JUMP_S = 2 * 86400       # a clock that moved ahead this far since the last look may be wrong ...
CALM_S = 7 * 86400       # ... so what is deleted by age waits this long (`calm`)
MAX_ERROR_US = 16_000_000                           # the kernel's own limit: from here on it calls the clock not set
BOOT_ID = '/proc/sys/kernel/random/boot_id'


class Look(NamedTuple):
    boot: str | None = None
    up: float | None = None
    is_set: bool | None = None
    wall: float | None = None


def kernel_says_set():
    """True or False from the kernel, None when it cannot be asked. Mode 0 reads only; `maxerror` is the fourth field of
    `struct timex` (bytes 24 to 32 on 64-bit Linux, the only systems these Apps are built for)."""
    try:
        import ctypes
        if ctypes.sizeof(ctypes.c_long) != 8:
            return None
        timex = ctypes.create_string_buffer(512)
        if ctypes.CDLL(None).adjtimex(timex) < 0:
            return None
        return 0 <= int.from_bytes(timex.raw[24:32], 'little', signed=True) < MAX_ERROR_US
    except Exception:       # noqa: BLE001 - no answer is an answer here
        return None


def look():
    """One look at the host. Each part that cannot be read is None; never an exception."""
    is_set = kernel_says_set()              # asked first, so the time read below is never older than the answer
    try:
        with open(BOOT_ID, encoding='ascii') as file:
            boot = file.read(64).strip() or None
    except (OSError, ValueError):
        boot = None
    try:
        up = time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        up = None
    return Look(boot, up, is_set, time.time())


def elapsed(now, last, every):
    """True once `every` seconds have passed since `last`, or when `last` is ahead of now (the clock was put back)."""
    return not 0 <= now - last < every


class PiClock:
    """`check(now)` once a cycle, before anything is stamped. Then:
    waiting       True: keep readings with `aside`, learn nothing
    give_back     the stretch whose readings were right after all, or None
    left          the stretch that readings in progress belong to, when the clock was just moved; or None
    wrong_after   everything stamped later than this goes aside, under `left`; or None
    The caller moves its rows, then calls `save()`. A stop in between repeats the same step next time."""

    def __init__(self, store, newest=None, host=None):
        self.store, self.db, self.host = store, store.db, host
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS set_aside (stretch INTEGER NOT NULL, entity TEXT NOT NULL, t REAL NOT NULL, v REAL,
                                                s TEXT, PRIMARY KEY (stretch, entity, t));
          CREATE TABLE IF NOT EXISTS clock_stretches (id INTEGER PRIMARY KEY, start REAL NOT NULL, end REAL NOT NULL,
                                                      verdict TEXT NOT NULL);
        ''')
        self.db.commit()
        self.state = store.get('clock:state')
        if self.state is None:      # kept before any row is moved: a stop half way must not forget how far ahead they lay
            self.state = {'high': newest}
            store.put('clock:state', self.state)
        self.next = self.state
        self.unseen = None                          # (stretch, now) of rows an older version left ahead of now
        self.waiting, self.behind = False, False
        self.give_back = self.left = self.wrong_after = None

    @property
    def stretch(self):
        return self.next.get('stretch')

    def _open(self, start, end, verdict):
        with self.db:
            return self.db.execute('INSERT INTO clock_stretches (start, end, verdict) VALUES (?,?,?)',
                                   (float(start), float(end), verdict)).lastrowid

    def _judge(self, stretch, verdict):
        with self.db:
            self.db.execute('UPDATE clock_stretches SET verdict=? WHERE id=?', (verdict, stretch))

    def check(self, now):
        s = self.next = dict(self.state)            # taken over by save(): a failed move is tried again
        boot, up, is_set, wall = self.host() if self.host is not None else Look()
        if wall is not None and abs(wall - now) > STEP_S:
            is_set = False                          # moved within this very cycle: `now` is still the old time
        self.give_back = self.left = self.wrong_after = None
        same = up is not None and s.get('up') is not None and boot == s.get('boot') and up >= s['up']
        step = now - up - s['offset'] if same else 0.
        moved = abs(step) > STEP_S
        if not same:
            s.update(sure=False, stretch=None)      # what the last boot could not settle stays as it is
        if is_set or up is None or up >= (YOUNG_S if is_set is None else WAIT_S) or (is_set is None and moved):
            s['sure'] = True
        since = s.get('since', now)                 # when the time now being kept began: this boot, or its last move
        s.update(boot=boot, up=up, offset=None if up is None else now - up, since=since if same and not moved else now)
        if moved:
            s['last'] = {'at': int(now), 'seconds': int(step)}
        if s['stretch'] is not None and moved:
            self.left = s['stretch']
            self._judge(self.left, 'wrong')
            s['stretch'] = None
        self.waiting, self.behind = not s['sure'], False
        if self.waiting:
            if s['stretch'] is None:
                s['stretch'] = self._open(now, now, 'waiting')
            else:
                with self.db:
                    self.db.execute('UPDATE clock_stretches SET end=? WHERE id=?', (float(now), s['stretch']))
            return
        if s['stretch'] is not None:
            self.give_back, s['stretch'] = s['stretch'], None
            self._judge(self.give_back, 'right')
        with self.db:       # an earlier boot's stretch that lies ahead of the right time was wrong; else it stays unknown
            self.db.execute("UPDATE clock_stretches SET verdict='wrong' WHERE verdict='waiting' AND end > ?",
                            (now + STEP_S,))
        high = s.get('high')
        if high is not None and high - now > STEP_S:
            if is_set or (is_set is None and step < -STEP_S):
                self.wrong_after = now
                # An older version left those rows and not when that run of time began: the rows say it, in save().
                self.left = self._open(max(now, since) if 'since' in self.state else high, high, 'wrong')
                self.unseen = None if 'since' in self.state else (self.left, now)
                high = now
            else:
                self.behind = True                  # nothing tells which of the two times was wrong: nothing is moved
        if high is not None and now - high > JUMP_S:
            s['jumped'] = now
        s['high'] = now if high is None else max(high, now)

    def save(self):
        if self.unseen is not None:
            with self.db:
                self.db.execute('UPDATE clock_stretches SET start=COALESCE((SELECT MIN(t) FROM set_aside WHERE stretch=? '
                                'AND t>?), start) WHERE id=?', (*self.unseen, self.unseen[0]))
            self.unseen = None
        self.store.put('clock:state', self.next)
        self.state = self.next

    def calm(self, now):
        """False for a week after the clock moved ahead by more than two days (a wrong clock, or a long stop)."""
        at = self.state.get('jumped')
        return at is None or elapsed(now, at, CALM_S)

    def aside(self, stretch, rows):
        """Keep rows (entity, t, v, s) apart from the real ones. Within the caller's transaction."""
        self.db.executemany('INSERT OR IGNORE INTO set_aside VALUES (?,?,?,?,?)', [(stretch, *row) for row in rows])

    def right_only(self, points):
        """The recorder's points (time, ...) without those it stamped while this App knows the clock was wrong. A real
        point inside such a stretch is left out with them; at that time this App's own readings stand."""
        spans = self.db.execute("SELECT start, end FROM clock_stretches WHERE verdict='wrong'").fetchall()
        return [p for p in points if not any(a - STEP_S <= p[0] <= b + STEP_S for a, b in spans)]

    def report(self):
        count = lambda sql: self.db.execute(sql).fetchone()[0]
        return {'status': 'waiting for the clock to be set' if self.waiting else
                'an earlier time than before, not confirmed' if self.behind else 'right',
                'wrong_stretches': count("SELECT COUNT(*) FROM clock_stretches WHERE verdict='wrong'"),
                'readings_set_aside': count('SELECT COUNT(*) FROM set_aside'), 'last_step': self.state.get('last')}
