"""Cooling AI cycles. Each minute: read the listed states, plan, score, keep the 5-minute row,
freeze/score forecasts, and read at most one Systems AI archive day. Each hour: relearn.

Nothing here writes to Home Assistant. A kill-switch hold stops collection, learning and scoring;
it is shown as HELD, never as a problem unless the switch itself is missing, stale or unknown.

0.3.2 (MB-FABRIC-231): until the Pi's clock is known to be set after a start, the plan is shown but the 5-minute rows
are kept apart, and nothing is learned, scored, forecast, read back or cleaned up. What a clock that ran ahead noted is
set aside and never read as real (pi_clock.py), and work goes on at once when the clock is put back. A day of 5-minute
rows the learners no longer read is kept for good before it leaves the grid (kept_days.py, MB-FABRIC-238); while that is
not possible, nothing of it is cleared and the App's database is reported as a problem.
"""
from datetime import datetime
import hashlib
import json
from pathlib import Path
import resource
import time

from . import __version__
from .entities import ALL_NUMBERS, ALL_TEXTS, ARCHIVE_KEYS, CONTEXT, MODES, actual_mode, decision, number, token
from .learn import LEARN_KEYS, Boost, Forecasts, Grid, Minutes, Overnight, archive_rows, learn
from .kept_days import MAX_BYTES
from .pi_clock import PiClock, elapsed
from .plan import ZONE, Scorecard, compare, local_day, plan, precool_value, target_of
from .regret import Ledger
from .commissioning import Commissioning
from .archive import PruneGuard, Sealed
from . import comfort
from .store import Store
from .transport import TransportError

FAST_S, LEARN_S = 60, 3600
ARCHIVE_TRY_S = 3600
ARCHIVE_FINAL_DAYS = 41          # the recorder has purged it: what Systems AI kept is all there will be
ARCHIVE_MAX_TRIES = 6
TERMINAL = frozenset({'DONE', 'FINAL', 'UNAVAILABLE', 'GAVE_UP'})
KEEP_DAYS = 120
DB_CAP_MB = 96 + MAX_BYTES // 1048576       # the 96 MB of 0.3.1, and the room for the kept days
MANIFEST = Path(__file__).resolve().parents[1] / 'SOURCE_MANIFEST.sha256'
REQUIRED = ('t_in', 'relay', 'ac', 'decision')
ARCHIVE_ENTITIES = tuple(ARCHIVE_KEYS)


def manifest_sha256():
    try:
        return hashlib.sha256(MANIFEST.read_bytes()).hexdigest()
    except OSError:
        return '0' * 64


def reading(states):
    """One row of plant keys from the listed states; a gap stays None, never zero."""
    row = {}
    for key, entity in ALL_NUMBERS.items():
        row[key] = number((states.get(entity) or {}).get('state'))
    for key, entity in ALL_TEXTS.items():
        row[key] = token((states.get(entity) or {}).get('state'))
    return row


class Runtime:
    def __init__(self, data_dir, client, gate, max_mb=DB_CAP_MB, host=None):
        self.store = Store(Path(data_dir) / 'cooling_ai.sqlite', max_mb=max_mb)
        self.client, self.gate = client, gate
        self.grid = Grid(self.store)
        self.minutes = Minutes()
        self.clock = PiClock(self.store, self.grid.newest(), host)
        # 0.3.1 (MB-FABRIC-145): scores are sealed before they leave (A5); no age-based delete after a clock jump (A8).
        self.sealed = Sealed(self.store)
        self.guard = PruneGuard(self.store)
        self.scorecard = Scorecard(self.store, self.sealed, self.guard)
        self.ledger = Ledger(self.store, self.sealed, self.guard)
        self.commissioning = None       # made on the first relearn, which knows the time
        self.comfort = None
        self.forecasts = Forecasts(self.store, self.sealed)
        self.overnight = Overnight(self.store, self.sealed)
        self.boost = Boost(self.store, self.sealed)
        self.archive = self.store.get('archive:days', {})
        self.learned = self.store.get('learned', None)
        self.sha = manifest_sha256()
        self.last = {'fast': 0., 'learn': 0.}
        self.cycle_at = self.good_at = None
        self.cycle_seconds = None
        self.cycle_error = None
        self.hold = None
        self.inputs = {}
        self.ai = self.store.get('ai:last', {'mode': None})['mode']
        self.status = {'state': 'STARTING'}
        self.recent = []
        self.row = {}
        self.target, self.target_until, self.archive_wait, self.status_note = None, 0., 0., None

    # -- loop ---------------------------------------------------------------------------------
    def step(self, now):
        if not elapsed(now, self.last['fast'], FAST_S):
            return
        self.last['fast'] = now
        started = time.monotonic()
        self.cycle_at = int(now)
        ok = False
        try:
            self.guard.observe(now)
            ok = self.fast(now)
            self.cycle_error = None
        except Exception as exc:        # noqa: BLE001 - 0.3.1 (A6): one bad minute never ends the App
            # The cycle is reported failed (health CYCLE_FAILED) with a fixed description and the next minute runs as
            # usual. A damaged store still stops the App at start (Store refuses to open), as before.
            self.cycle_error = {'at': int(now), 'kind': type(exc).__name__[:40],
                                'what': 'one cycle stopped on an unexpected error; nothing was acted on'}
        finally:
            self.cycle_seconds = time.monotonic() - started
            if ok:
                self.good_at = int(now)
            try:
                self.status = self.report(now)
            except Exception as exc:    # noqa: BLE001 - the page keeps the last report and says this cycle failed
                self.cycle_error = {'at': int(now), 'kind': type(exc).__name__[:40],
                                    'what': 'the status report could not be built this cycle; nothing was acted on'}
                self.status = {**self.status, 'cycle_error': self.cycle_error}

    def fast(self, now):
        try:
            states = self.client.states()
            self.inputs['core_api'] = True
        except (OSError, ValueError, TransportError):
            self.inputs['core_api'] = False
            self.hold = None
            return False
        self.hold = self.gate(states, now)
        if self.hold is not None:
            return True
        self.inputs['store'] = not self.grid.kept.stuck
        self.look_at_clock(now)
        row = self.row = reading(states)
        self.context = {k: token((states.get(e) or {}).get('state')) for k, e in CONTEXT.items()}
        self.inputs['plant'] = all(row.get(k) is not None for k in REQUIRED)
        models = (self.learned or {}).get('models', {})
        power = (self.learned or {}).get('power', {})
        ai, why = plan(row, models, self.ai)
        code = compare(row, ai, now)
        self.now = {'plan': ai, 'why': why, 'code': code, 'actual': actual_mode(row), 'target': target_of(row),
                    't_in': row.get('t_in'), 'phase': row.get('phase'), 'decision': row.get('decision')}
        self.ai = ai if ai in MODES else None
        self.store.put('ai:last', {'mode': self.ai})
        if self.clock.waiting:          # the time may be wrong: nothing is scored, learned or read back on it
            self.keep_apart(self.clock.stretch, self.minutes.add(row, now))
            return True
        outcome = self.scorecard.add(row, ai, code, models, power, now)
        d = decision(row.get('decision'))
        self.ledger.add(d['reason'] if d else None, code, row, outcome, now)
        done = self.minutes.add(row, now)
        if done is not None:
            self.grid.put(done[0], done[1], 'LIVE')
            self.recent = (self.recent + [done])[-400:]
        if elapsed(now, self.last['learn'], LEARN_S) or self.learned is None:     # first cycle after a start too
            self.relearn(now)
            models = self.learned.get('models', {})
        self.forecasts.score(row, now)
        self.forecasts.freeze(row, models, now)
        self.boost.add(row, now)
        self.overnight.score(self.recent, now)
        self.overnight.freeze(row, self.recent, models, now)
        self.archive_step(now)
        return True

    # -- the Pi's clock (pi_clock.py says what is wrong; this moves it) ------------------------
    def keep_apart(self, stretch, done):
        if done is not None:            # a bucket cut by a restart, or by the clock's move: joined, never dropped
            old = self.store.db.execute("SELECT s FROM set_aside WHERE stretch=? AND entity='grid' AND t=?",
                                        (stretch, done[0])).fetchone()
            row = {**(json.loads(old[0]) if old else {}), **{k: v for k, v in done[1].items() if v is not None}}
            with self.store.db:
                self.store.db.execute("DELETE FROM set_aside WHERE stretch=? AND entity='grid' AND t=?", (stretch, done[0]))
                self.clock.aside(stretch, [('grid', done[0], None, encode(row))])

    def look_at_clock(self, now):
        c = self.clock
        c.check(now)
        if c.wrong_after is not None:
            self.clock_put_back(now)
        if c.left is not None:          # the minutes in hand were read on the clock that has just been moved
            self.keep_apart(c.left, self.minutes.close())
        if c.give_back is not None:
            self.grid.give_back(c.give_back)
        c.save()

    def clock_put_back(self, now):
        """The clock had run ahead: everything noted for a time later than now is kept in `set_aside`, then leaves its book,
        and nothing waits for that time to come."""
        self.grid.put_aside(self.clock.left, now)

        def keep(name, at, doc):
            with self.store.db:
                self.clock.aside(self.clock.left, [(name, at, None, encode(doc))])
        for book in (self.scorecard, self.ledger, self.forecasts, self.overnight, self.boost, self.commissioning):
            if book is not None:
                book.clock_put_back(now, keep)
        self.recent = [r for r in self.recent if r[0] <= now]
        self.target, self.target_until, self.archive_wait = None, 0., 0.
        for rec in self.archive.values():
            if rec.get('next_try', 0) > now + ARCHIVE_TRY_S:
                rec['next_try'] = now
        self.store.put('archive:days', self.archive)

    # -- Systems AI archive: one day a minute while catching up -------------------------------
    def waiting(self, now):
        """Days not yet settled (oldest first), whether or not they are due again yet."""
        days = [local_day(now - n * 86400) for n in range(KEEP_DAYS - 1, 0, -1)]
        return [d for d in days if (self.archive.get(d) or {}).get('status') not in TERMINAL]

    def pending(self, now):
        return [d for d in self.waiting(now) if now >= (self.archive.get(d) or {}).get('next_try', 0)]

    def archive_step(self, now):
        if now < self.archive_wait:
            return          # no Systems AI with the route: asked again within the hour, not every minute
        due = self.pending(now)
        if not due:
            if not self.waiting(now):
                self.inputs['archive'] = 'IDLE'
            return
        day = due[0]
        rec = self.archive.get(day) or {'tries': 0}
        age_days = (now - datetime.strptime(day, '%Y-%m-%d').replace(tzinfo=ZONE).timestamp()) / 86400
        if self.target is None or now >= self.target_until:
            try:
                self.target, self.target_until = self.client.systems_ai(), now + ARCHIVE_TRY_S
            except (OSError, ValueError, TransportError):
                self.target = None       # finding Systems AI failed: not this day's fault, never counted against it
        if self.target is None:
            self.inputs['archive'] = False
            self.archive_wait = now + ARCHIVE_TRY_S
            self.status_note = 'NO_SYSTEMS_AI'
            return
        try:
            doc = self.client.archive_day(self.target, day)
        except TransportError as error:
            if str(error) == 'ARCHIVE_ROUTE_MISSING':
                self.inputs['archive'] = False
                self.archive_wait = now + ARCHIVE_TRY_S
                self.status_note = 'SYSTEMS_AI_BEFORE_0_1_2'
                return
            self._failed(day, rec, now, str(error))
            return
        except (OSError, ValueError):
            self._failed(day, rec, now, 'ARCHIVE_UNREADABLE')
            return
        if not isinstance(doc, dict):
            self._failed(day, rec, now, 'ARCHIVE_UNREADABLE')
            return
        self.inputs['archive'] = True
        self.status_note = None
        rec['next_try'] = now + ARCHIVE_TRY_S
        self.archive[day] = rec
        # Only the entities Cooling AI reads decide whether a day is complete.
        states = [(doc['status'].get(e) or {}).get('status') if isinstance(doc['status'].get(e), dict) else None
                  for e in ARCHIVE_ENTITIES]
        complete = all(st in ('DONE', 'EMPTY') for st in states)
        nothing = all(st in ('NOT_READ', None) for st in states)
        if nothing:
            rec['status'] = 'UNAVAILABLE' if age_days > ARCHIVE_FINAL_DAYS else 'NOT_KEPT_YET'
        elif complete or age_days > ARCHIVE_FINAL_DAYS:
            rows = dict(self.clock.right_only(archive_rows(doc).items()))
            self.grid.put_many(rows, 'ARCHIVE')
            rec.update(status='DONE' if complete else 'FINAL', buckets=len(rows))
        else:
            rec['status'] = 'PARTIAL_WAITING'
        self.store.put('archive:days', self.archive)

    def _failed(self, day, rec, now, reason):
        """A read that failed is tried again within the hour, at most ARCHIVE_MAX_TRIES times; never filled in."""
        self.inputs['archive'] = False
        self.archive[day] = rec
        rec['tries'] = rec.get('tries', 0) + 1
        rec.update(next_try=now + ARCHIVE_TRY_S, reason=reason,
                   status='GAVE_UP' if rec['tries'] >= ARCHIVE_MAX_TRIES else 'FAILED')
        self.store.put('archive:days', self.archive)

    # -- hourly ---------------------------------------------------------------------------------
    def relearn(self, now):
        self.last['learn'] = now
        done = self.grid.prune(now, self.guard, self.archive)
        self.inputs['store'] = not self.grid.kept.stuck
        if done:
            self.archive = {d: r for d, r in self.archive.items() if d not in done}
            self.store.put('archive:days', self.archive)
        rows = self.grid.rows(now - KEEP_DAYS * 86400, LEARN_KEYS, now)
        self.recent = [r for r in rows if r[0] >= now - 26 * 3600]
        learned = learn(rows, self.sha)
        by_day = {}
        for t, r in rows:
            by_day.setdefault(local_day(t), []).append(r)
        learned['precool'] = {d: precool_value(rs, learned['models'], learned['power'], learned['prices'])
                              for d, rs in sorted(by_day.items())[-14:]}
        if self.commissioning is None:
            self.commissioning = Commissioning(self.store, now)
        self.commissioning.update(rows, now)
        self.comfort = comfort.report([r for r in rows if r[0] >= now - 36 * 86400], now)
        self.episodes = learned.pop('episodes')
        self.learned = learned
        self.store.put('learned', learned)
        if self.guard.allowed():
            self.store.prune(now)

    # -- status for the page ----------------------------------------------------------------------
    def report(self, now):
        try:
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
            db = self.store.path.stat().st_size
        except OSError:
            peak, db = 0, None
        learned = self.learned or {}
        waiting = len(self.waiting(now)) if self.hold is None else None
        return {'state': 'HELD' if self.hold else 'SHADOW', 'hold_reason': self.hold, 'archive_note': self.status_note,
                'version': __version__,
                'now': getattr(self, 'now', None), 'context': getattr(self, 'context', {}),
                'models': learned.get('models'), 'ac_response': learned.get('ac_response'),
                'epsilon': learned.get('epsilon'), 'power_kw': learned.get('power'),
                'prices': learned.get('prices'), 'precool': learned.get('precool'),
                'scorecard': self.scorecard.report(now), 'regret': self.ledger.report(now),
                'commissioning': self.commissioning.report(now) if self.commissioning else None,
                'comfort': self.comfort, 'forecast_1h': self.forecasts.report(),
                'forecast_overnight': self.overnight.report(), 'humid_boost': self.boost.report(),
                'archive': {'days_waiting': waiting,
                            'days': {s: sum(r.get('status') == s for r in self.archive.values())
                                     for s in sorted({r.get('status') for r in self.archive.values()} - {None})},
                            'grid_rows': self.grid.count(), 'kept_days': self.grid.kept.state},
                'episodes': {'count': len(getattr(self, 'episodes', []) or [])},
                'score_archive': self.sealed.report(), 'prune_guard': self.guard.report(), 'clock': self.clock.report(),
                'cycle_error': self.cycle_error,
                'resources': {'peak_rss_mb': round(peak, 1), 'db_bytes': db},
                'physical_actions': False, 'control_authority': 'NONE', 'executed': False}

    def episodes_doc(self, limit=20):
        return {'schema_version': 'house_brain_cooling_ai_episodes.v1',
                'episodes': (getattr(self, 'episodes', []) or [])[-limit:], 'physical_actions': False}

    def close(self):
        last = self.minutes.close()
        if self.clock.waiting:
            self.keep_apart(self.clock.stretch, last)
        elif last is not None:
            self.grid.put(last[0], last[1], 'LIVE')
        self.store.close()


def encode(doc):
    return json.dumps(doc, allow_nan=False)
