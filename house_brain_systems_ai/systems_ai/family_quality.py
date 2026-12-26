"""Family roster and evidence-only trust ladder, step B1 (AI family design review 2026-11-23 section 7.1; owner pop-ups
2026-11-28 "Add it to Systems AI (Recommended)" and "Build as soon as they land (Recommended)"; archive place owner
pop-ups 2026-11-29 "Also copy to /share", then, told that Systems AI must never map a host folder (DO_NOT_REGRESS),
"Keep rule, rows in place (Recommended)"). Build record: docs/validation/SYSTEMS_AI_FAMILY_ROSTER_B1_BUILD_REVIEW_2026-11-29.md.

One row per watched House Brain App per local day (America/Phoenix): the Apps of runtime.FAMILY, 13 today, so about
13 rows a day. Systems AI does not grade itself (0.3.33 release review F1): its own state is the self part of the family
line. Built from data this App already reads every slow cycle (Supervisor info and, for the /health publishers,
house_brain_app_health.v1). No new read of any kind.

* Roster: newest published version, installed version, running version, health word, held, "not a learner".
* Rungs, once a day when the local day ends:
    L1 LIVE     the installed version is the newest published one (an update waiting under 1 day still counts) and
                the running version, when the App reports one, is the installed one;
    L2 HEALTHY  L1, and the status word was OK in at least 95 % of the slow-cycle samples of the last 7 days, with a
                row for each of those 7 days.
  Demotion is at once. Promotion needs the evidence on 2 daily runs in a row (hysteresis). Missing data is UNKNOWN,
  never a rung. In B1 every App stops at L2; the non-learners are marked "not a learner", not as a failure.
* The ladder GRANTS NOTHING. No option, gate, proposal, case, playbook or actuator reads it, and no approval or
  design may cite a rung as a reason to grant authority (design F6). A test pins that only runtime.py imports this
  module and that /proposals never carries it.
* Retention (owner rule 2026-11-15, never delete): the family_daily table in this App's own database has no delete,
  cap or expiry, and a finished day is never rewritten. The AI-readable copy is one day as JSON from the ingress page
  (/family/YYYY-MM-DD.json, schema house_brain_systems_ai_family_day.v1); the off-Pi copy is the owner's backups.
  Rows hold App names, versions, status words and counts only: no household, person or secret data. No host folder
  is mapped (Systems AI invariant: never `map`).

Option family_quality (default true): false stops new samples and new rows; kept rows stay and one kept day can still
be downloaded (0.3.33 release review F5).

A day whose rows cannot be written because the database is busy (sqlite3.OperationalError) is kept as pending and
retried on later slow cycles, oldest first, at most PENDING_DAYS days (0.3.33 release review F2); a malformed stored day
is dropped at once, as before.
CONTROL_AUTHORITY=NONE.
"""
import math
import re
import sqlite3
from datetime import datetime, timedelta, timezone

from . import beacon

PHOENIX = timezone(timedelta(hours=-7))
SCHEMA = 'house_brain_systems_ai_family.v1'
DAY_SCHEMA = 'house_brain_systems_ai_family_day.v1'
TODAY_KEY = 'family:today'
PENDING_KEY = 'family:pending'            # 0.3.33 (F2): finished days whose rows could not be written yet
PENDING_DAYS = 7
BEHIND_GRACE_S = 86400                    # L1: an update waiting less than a day still counts as live
HEALTHY_DAYS = 7
HEALTHY_SHARE = 0.95
RUNGS = ('UNKNOWN', 'L0', 'L1', 'L2')
RANK = {'L0': 0, 'L1': 1, 'L2': 2}
RE_DAY = re.compile(r'20[0-9]{2}-[01][0-9]-[0-3][0-9]')
# Design section 6: Apps without a model stop at L2 by design.
NOT_LEARNERS = frozenset({'house_brain_tang', 'house_brain_maintenance_inventory_scout', 'house_brain_ai_access',
                          'house_brain_deployer', 'house_brain_maintenance', 'house_brain_engineering_inspector',
                          'house_brain_engineering_observer', 'house_brain_dashboard_steward'})
MAX_APPS = 32
COLUMNS = ('day', 'app', 'samples', 'ok', 'installed', 'latest', 'running', 'behind_since', 'held', 'live',
           'healthy', 'raw', 'rung', 'at')


def local_day(now):
    return datetime.fromtimestamp(now, PHOENIX).date().isoformat()


def _finite(now):
    return float(now) if isinstance(now, (int, float)) and not isinstance(now, bool) and math.isfinite(now) else None


def _tri(value):
    return 'YES' if value is True else 'NO' if value is False else 'UNKNOWN'


def live_evidence(samples, installed, latest, running, behind_since, end):
    """True, False, or None (missing data)."""
    if not samples or installed is None or latest is None:
        return None
    if running is not None and running != installed:
        return False
    if installed == latest:
        return True
    return behind_since is not None and end - behind_since < BEHIND_GRACE_S


def healthy_evidence(days):
    """days: the last HEALTHY_DAYS rows of one App (newest last) as (samples, ok). None if a day is missing."""
    if len(days) < HEALTHY_DAYS or any(not s for s, _ in days):
        return None
    total = sum(s for s, _ in days)
    return sum(o for _, o in days) / total >= HEALTHY_SHARE


def raw_rung(live, healthy):
    if live is None:
        return 'UNKNOWN'
    if live is False:
        return 'L0'
    return 'L2' if healthy is True else 'L1'


def published_rung(raw, raw_yesterday, previous):
    """Demote at once; promote only as far as the evidence held on 2 daily runs in a row. Missing data is UNKNOWN,
    never a rung: today UNKNOWN, or no usable yesterday (first day, a gap, a new App) publishes UNKNOWN, except a
    measured L0 (built but not live), which is a fact, not a step."""
    if raw not in RANK:
        return 'UNKNOWN'
    if raw_yesterday not in RANK:
        return 'L0' if raw == 'L0' else 'UNKNOWN'
    held_two = min(RANK[raw], RANK[raw_yesterday])
    return RUNGS[1 + min(RANK[raw], max(RANK.get(previous, 0), held_two))]


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


class FamilyQuality:
    def __init__(self, store, enabled=True):
        self.store = store
        self.db = store.db
        self.path = store.path
        self.enabled = enabled is not False
        self.broken = False
        self.fault = None                 # set when a roster step failed; shown, never raised
        self.cached = None                # the last report, built on the main thread (web threads read only this)
        self.today = None
        self.pending = []
        self.lost_days = 0                # 0.3.33 (F2): days dropped since start (malformed, or over PENDING_DAYS)
        try:
            with self.db:
                # No DELETE, cap or expiry on this table, ever (never-delete rule; pinned by test).
                self.db.execute('''CREATE TABLE IF NOT EXISTS family_daily (
                    day TEXT, app TEXT, samples INTEGER, ok INTEGER, installed TEXT, latest TEXT, running TEXT,
                    behind_since REAL, held INTEGER, live TEXT, healthy TEXT, raw TEXT, rung TEXT, at REAL,
                    PRIMARY KEY(day, app))''')
            self.today = self._load_today()
            self.pending = self._load_pending()
        except Exception:  # noqa: BLE001 - a roster fault never stops the App from starting
            self.broken = True
            self.fault = 'FAMILY_START_FAILED'

    # -- every slow cycle ------------------------------------------------------------------
    def _load_today(self):
        t = self.store.get(TODAY_KEY)
        if isinstance(t, dict) and isinstance(t.get('day'), str) and RE_DAY.fullmatch(t['day']) \
                and isinstance(t.get('apps'), dict):
            return t
        return None

    def _load_pending(self):
        p = self.store.get(PENDING_KEY)
        if not isinstance(p, list):
            return []
        return [t for t in p if isinstance(t, dict) and isinstance(t.get('day'), str) and RE_DAY.fullmatch(t['day'])
                and isinstance(t.get('apps'), dict)][-PENDING_DAYS:]

    def put_right(self, fix):
        """0.3.43: days finished on a wrong clock (archive.Fix) are kept aside, and today's counts go on where they were."""
        if self.broken or not fix.back:
            return
        today = local_day(fix.now)
        early = self.db.execute('SELECT app, samples, ok, installed, latest, running, behind_since, held, at '
                                'FROM family_daily WHERE day=?', (today,)).fetchall()
        early = [r for r in early if fix.wrong(r[8])]
        fix.rows('family_daily', ('day', 'app'), 'at > ? OR at >= ? OR day > ?', (fix.now, fix.lo, today))
        waiting = self.pending + ([self.today] if self.today else [])
        late = [t for t in waiting if t['day'] > today]
        if late:
            with self.db:
                fix.aside('family:days', late)
        same = [t for t in waiting if t['day'] == today]
        self.pending = [t for t in waiting if t['day'] < today][-PENDING_DAYS:]
        self.today = same[0] if same else {'day': today, 'apps': {
            r[0]: dict(zip(('samples', 'ok', 'installed', 'latest', 'running', 'behind_since', 'held'), r[1:8])) for r in early}}
        for a in self.today['apps'].values():
            fix.row(a, 'behind_since')
            a['held'] = a.get('held') in (True, 1)
        self.store.put(PENDING_KEY, self.pending)
        self.store.put(TODAY_KEY, self.today)

    def _write_pending(self, now):
        """0.3.33 (F2): finish the waiting days, oldest first. A busy database keeps them (and every later day, so the
        order holds) for the next cycle; a malformed day is dropped at once, as before."""
        waiting, kept = list(self.pending), []
        for t in waiting:
            if kept:
                kept.append(t)                # keep the order: never finish a day before an older waiting one
                continue
            try:
                self.finish_day(t, now)
            except sqlite3.OperationalError:
                kept.append(t)
            except Exception:  # noqa: BLE001 - a malformed stored day is never retried for ever
                self.lost_days += 1
        if len(kept) > PENDING_DAYS:
            self.lost_days += len(kept) - PENDING_DAYS
            kept = kept[-PENDING_DAYS:]
        self.pending = kept
        return waiting != kept

    def observe(self, apps, beacon_rows, now, always_on=(), transient=()):
        """Count one slow-cycle sample per App. apps = runtime view['apps']; beacon_rows = view['beacon']."""
        now = _finite(now)
        if not self.enabled or self.broken or now is None:
            return
        day = local_day(now)
        changed = False
        if self.today is not None and self._day_before(self.today['day']) == day:
            return                            # 0.3.43: the clock is behind: this day is not over, and yesterday is saved
        if self.today is not None and self.today.get('day') != day:
            self.pending.append(self.today)
            self.today = None
            changed = True
        if self.pending:
            changed = self._write_pending(now) or changed
        if changed:
            self.store.put(PENDING_KEY, self.pending)
        if self.today is None:
            self.today = {'day': day, 'apps': {}}
        rows = beacon_rows if isinstance(beacon_rows, dict) else {}
        seen = set()
        for row in sorted((apps or {}).values(), key=lambda r: str(r.get('name'))):
            name = row.get('name')
            if not isinstance(name, str) or not beacon.RE_NAME.fullmatch(name) or name in seen:
                continue
            seen.add(name)
            if row.get('state') == 'UNREADABLE':
                continue                      # missing data is not a sample: it neither counts OK nor not OK
            first = name not in self.today['apps']
            if first and len(self.today['apps']) >= MAX_APPS:
                continue
            b = rows.get(name) if isinstance(rows.get(name), dict) else {}
            word = beacon.status_of(row, always_on, b.get('seen_started') is True, name in transient)
            prev = self.today['apps'].get(name) if isinstance(self.today['apps'].get(name), dict) else {}
            installed = beacon.version(row.get('version'))
            latest = beacon.version(row.get('latest'))
            behind = prev.get('behind_since')
            if installed is not None and latest is not None and installed != latest:
                if isinstance(behind, (int, float)) and prev.get('installed') == installed:
                    pass                      # still behind on the same installed version: the first time counts
                elif first:
                    behind = self._carried_behind(name, installed, now)
                else:
                    behind = now
            elif installed is not None and latest is not None:
                behind = None
            self.today['apps'][name] = {
                'samples': _int(prev.get('samples')) + 1,
                'ok': _int(prev.get('ok')) + (word == 'OK'),
                'installed': installed or prev.get('installed'),
                'latest': latest or prev.get('latest'),
                'running': beacon.version(row.get('running_version')),     # this sample only, never carried
                'behind_since': behind,
                'held': row.get('activity') == 'HELD' or prev.get('held') is True,
                'word': word}
        self.store.put(TODAY_KEY, self.today)
        if not self.pending:
            self.fault = None                 # a good cycle clears an earlier fault once nothing is waiting
        elif self.fault is None:
            self.fault = 'FAMILY_DAY_WAITING'

    def _carried_behind(self, name, installed, now):
        """Yesterday's 'behind since' only when the same installed version was still behind then; else now."""
        r = self.db.execute('SELECT behind_since, installed, latest FROM family_daily WHERE app=? '
                            'ORDER BY day DESC LIMIT 1', (name,)).fetchone()
        if r and isinstance(r[0], (int, float)) and r[1] == installed and r[2] is not None and r[2] != installed:
            return r[0]
        return now

    # -- once a day, when the local day ends -------------------------------------------------
    def finish_day(self, today, now):
        day = today.get('day') if isinstance(today, dict) else None
        if not isinstance(day, str) or not RE_DAY.fullmatch(day):
            return
        end = datetime.fromisoformat(day).replace(tzinfo=PHOENIX).timestamp() + 86400
        out = []
        apps = today.get('apps') if isinstance(today.get('apps'), dict) else {}
        for name, a in sorted(apps.items())[:MAX_APPS]:
            if not isinstance(a, dict) or not isinstance(name, str) or not beacon.RE_NAME.fullmatch(name):
                continue
            samples, ok = _int(a.get('samples')), _int(a.get('ok'))
            installed, latest = beacon.version(a.get('installed')), beacon.version(a.get('latest'))
            running = beacon.version(a.get('running'))
            behind = a.get('behind_since') if isinstance(a.get('behind_since'), (int, float)) else None
            history = self._consecutive(name, day, HEALTHY_DAYS - 1)
            live = live_evidence(samples, installed, latest, running, behind, end)
            healthy = healthy_evidence(history + [(samples, min(ok, samples))])
            raw = raw_rung(live, healthy)
            yesterday = self._row(name, self._day_before(day))
            rung = published_rung(raw, yesterday[0] if yesterday else None, yesterday[1] if yesterday else None)
            out.append((day, name, samples, min(ok, samples), installed, latest, running, behind,
                        int(a.get('held') is True), _tri(live), _tri(healthy), raw, rung, now))
        with self.db:
            # INSERT OR IGNORE: a finished day is never rewritten.
            self.db.executemany(f'INSERT OR IGNORE INTO family_daily VALUES ({",".join("?" * len(COLUMNS))})', out)

    @staticmethod
    def _day_before(day):
        return (datetime.fromisoformat(day) - timedelta(days=1)).date().isoformat()

    def _row(self, name, day):
        return self.db.execute('SELECT raw, rung FROM family_daily WHERE app=? AND day=?', (name, day)).fetchone()

    def _consecutive(self, name, day, count):
        """(samples, ok) for each of the `count` days before `day`, oldest first; a missing day reads as (0, 0)."""
        out = []
        d = day
        for _ in range(count):
            d = self._day_before(d)
            r = self.db.execute('SELECT samples, ok FROM family_daily WHERE app=? AND day=?', (name, d)).fetchone()
            out.append((_int(r[0]), _int(r[1])) if r else (0, 0))
        return list(reversed(out))

    # -- the AI-readable copy: one day from the ingress page (any thread) ---------------------
    def day_doc(self, day):
        """Own read-only connection per call, like archive.day_json: the web server runs on its own thread."""
        if not isinstance(day, str) or not RE_DAY.fullmatch(day):
            raise ValueError('FAMILY_DAY_INVALID')
        db = sqlite3.connect(f'file:{self.path}?mode=ro', uri=True, timeout=3)
        try:
            rows = db.execute(f'SELECT {",".join(COLUMNS)} FROM family_daily WHERE day=? ORDER BY app',
                              (day,)).fetchall()
        finally:
            db.close()
        if not rows:
            raise ValueError('FAMILY_DAY_UNAVAILABLE')
        return {'schema_version': DAY_SCHEMA, 'day': day, 'timezone': 'America/Phoenix', 'grants_nothing': True,
                'rows': [dict(zip(COLUMNS, r)) for r in rows]}

    # -- what the page and /digest show ------------------------------------------------------
    def report(self, now):
        """Main thread only (runtime.finish). Caches the result for digest_part, which web threads call."""
        try:
            rep = self._report(now)
        except Exception:  # noqa: BLE001 - the page and /digest keep working; the fault is shown
            rep = {'schema_version': SCHEMA, 'enabled': self.enabled, 'grants_nothing': True,
                   'fault': 'FAMILY_REPORT_FAILED'}
        self.cached = rep
        return rep

    def _report(self, now):
        if not self.enabled:
            return {'schema_version': SCHEMA, 'enabled': False, 'grants_nothing': True}
        if self.broken:
            return {'schema_version': SCHEMA, 'enabled': True, 'grants_nothing': True, 'fault': self.fault}
        latest_day = self.db.execute('SELECT MAX(day) FROM family_daily').fetchone()[0]
        rows = {r[0]: r for r in self.db.execute(
            'SELECT app, rung, live, healthy FROM family_daily WHERE day=?', (latest_day,))} if latest_day else {}
        # 0.3.33 (F4): a step is about yesterday; an older newest day (a hold, the option off) is shown as unknown.
        t = _finite(now)
        stale = bool(latest_day) and t is not None and latest_day < self._day_before(local_day(t))
        if stale:
            rows = {}
        today = (self.today or {}).get('apps') or {}
        apps = {}
        for name in sorted(set(today) | set(rows))[:MAX_APPS]:
            a = today.get(name) if isinstance(today.get(name), dict) else {}
            r = rows.get(name)
            apps[name] = {'label': beacon.label(name), 'installed': a.get('installed'), 'latest': a.get('latest'),
                          'running': a.get('running'), 'health': a.get('word'), 'held': a.get('held') is True,
                          'learner': name not in NOT_LEARNERS,
                          'rung': r[1] if r else 'UNKNOWN', 'live': r[2] if r else 'UNKNOWN',
                          'healthy': r[3] if r else 'UNKNOWN'}
        total, first = self.db.execute('SELECT COUNT(*), MIN(day) FROM family_daily').fetchone()
        return {'schema_version': SCHEMA, 'enabled': True, 'grants_nothing': True, 'day': latest_day,
                'stale': stale, 'first_day': first, 'apps': apps, 'rows': total, 'fault': self.fault,
                'waiting_days': len(self.pending), 'lost_days': self.lost_days}

    def digest_part(self, now=None):
        """The top-level `family` key of /digest (never inside `apps`: Maintenance turns those into 80 characters).
        Reads only the cached report, so it is safe on the web server's thread; no database access here."""
        rep = self.cached
        if not isinstance(rep, dict):
            return {'schema_version': SCHEMA, 'enabled': self.enabled, 'grants_nothing': True, 'day': None,
                    'apps': {}}
        if not rep.get('enabled') or 'apps' not in rep:
            return {k: rep[k] for k in ('schema_version', 'enabled', 'grants_nothing', 'fault') if k in rep}
        return {'schema_version': SCHEMA, 'enabled': True, 'grants_nothing': True, 'day': rep['day'],
                'stale': rep.get('stale') is True, 'fault': rep.get('fault'),
                'apps': {n: {'rung': a['rung'], 'live': a['live'], 'healthy': a['healthy'], 'learner': a['learner']}
                         for n, a in rep['apps'].items()}}
