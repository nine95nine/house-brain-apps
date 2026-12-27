"""Systems AI cycles: read, learn, group, explain, propose. It never acts.

Fast cycle (60 s): Home Assistant states (kill switch, memory sensors, sibling status sensors).
Slow cycle (300 s): Supervisor info for the House Brain Apps, their /health blocks, the system log
and Repairs. Hourly: database size. Daily: statistic ids, forecast freeze and scoring, pruning. Every fast cycle
the archive keeper reads one entity-day of cooling history (archive.py), so at most one read a minute.
0.2.1: at the two daily slots the World Change Radar makes at most one outside read per cycle
(radar.py), 10 a day at most, none while held. Proposals are counted in a shadow scorecard and offered read-only to Maintenance; only
Maintenance, after the owner's Approve, can carry one out.
0.3.13 (A4): for a live investigation whose problem keys match the fixed routing table, Systems AI asks that specialist
App one read-only question (GET /answer on its /health host and port), at most one an hour per investigation and 24 a
day per specialist, never while held, only to a started App (specialists.py). The answer is evidence, never an action.
0.3.14 (A3b): findings from the House link's /link/v1/findings go to their own store (findings.py) and the page only;
they never reach cases, investigations, hypotheses, suggestions, O&M, Maintenance or the Deployer.
0.3.43 (MB-FABRIC-25, 150, 184, 218): a parked research sender and a filling link archive or App database raise a
problem (link_health); findings, cases and investigations are archived before they leave their list; the family line
says whether Cooling AI runs and whether the House link is on.
"""
import math
import re
import resource
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from . import __version__
from . import app_health
from . import beacon
from .family_quality import FamilyQuality
from .archive import Archive, Clock, elapsed, prune_readings
from .cases import Cases
from .findings import Findings
from .incidents import Incidents, accepted_info
from .investigations import Investigations
from .baseline_ledger import Baselines
from .opportunity_meters import OpportunityMeters
from .learn import trend, days_until, freeze, score, hourly
from . import learn
from .logs import LogLearner
from . import playbooks
from . import link
from .link_receipts import Receipts
from . import onm_link
from . import readings as readings_mod
from . import specialists
from .radar import Radar, SOURCES as RADAR_SOURCES
from .store import Store
from .transport import TransportError, ESPHOME_SLUGS

PHOENIX = timezone(timedelta(hours=-7))
SELF = 'house_brain_systems_ai'
RE_SELF = re.compile(r'([0-9a-f]{8})_house_brain_systems_ai')
# The House Brain Apps this overseer looks for (store prefix and local copies).
FAMILY = ('house_brain_energy_ai', 'house_brain_maintenance', 'house_brain_deployer', 'house_brain_ai_access',
          'house_brain_engineering_inspector', 'house_brain_engineering_observer',
          'house_brain_maintenance_inventory_scout', 'house_brain_cooling_ai', 'house_brain_water_ai',
          'house_brain_house_health_ai', 'house_brain_pool_ai', 'house_brain_tang', 'house_brain_dashboard_steward')
# Apps that serve house_brain_app_health.v1 at GET /health on their ingress port. 0.1.2: Cooling AI
# (design R1, owner pop-up 2026-10-25 "Approve design") serves it from its first release. 0.1.4: Water AI (owner
# pop-up 2026-10-31 "Yes, build 0.1.4"), which has served it since 0.1.0. 0.3.10: House Health AI and Pool AI (both
# installed 2026-11-08, serving it since 0.1.0; owner "All right, what's next? Let's continue").
HEALTH_PUBLISHERS = frozenset({'house_brain_energy_ai', 'house_brain_cooling_ai', 'house_brain_water_ai',
                               'house_brain_house_health_ai', 'house_brain_pool_ai', 'house_brain_tang',
                               'house_brain_dashboard_steward'})
# 0.3.25 (Home Center deep dive R2 finding B2, owner pop-up 2026-11-23 "Both, in parallel"): the Dashboard Steward
# (installed 2026-11-22) was not watched at all. Without a local model its block is DEGRADED with exactly AI_DEGRADED by
# its own contract (owner: no model yet), so that one reason set reads as INFO for that one App; any other reason, or
# that reason together with another, keeps the normal WARNING/ERROR. A fixed table: changing it is a reviewed release.
ACCEPTED_HEALTH_REASONS = {'house_brain_dashboard_steward': frozenset({'AI_DEGRADED'})}
ACCEPTED_UNUSED_S = 7 * 86400     # 0.3.28 (P-FW-UNUSED): an acceptance not seen this long is listed for review
# 0.3.11: the Tang key server (installed 2026-11-08, boot on) has no ingress; its /health is on internal port 8099,
# reachable only from the Supervisor network. Apps with ingress keep using their ingress port.
FIXED_HEALTH_PORTS = {'house_brain_tang': 8099}
APP_HEALTH_REASONS = {'DEGRADED': 'APP_HEALTH_DEGRADED', 'FAILED': 'APP_HEALTH_FAILED', 'STALE': 'APP_HEALTH_STALE',
                      'INVALID': 'APP_HEALTH_INVALID', 'UNREACHABLE': 'APP_HEALTH_UNREACHABLE'}
FAST_S, SLOW_S, HOURLY_S, DAY_S, INSTALLED_REFRESH_S = 60, 300, 3600, 86400, 3600
# 0.3.21 (alert noise, design review 2026-11-18 + owner pop-up 2026-11-21): a sibling that says FAILED but finished a
# good cycle no more than this many of its own cycles ago had a blip, not an outage; it reads as a WARNING. A fixed
# number on purpose (owner: "Version line only"): changing it is a reviewed release. 1 is the behaviour before 0.3.21.
APP_FAIL_GRACE_CYCLES = 3
APP_FAIL_GRACE_MAX_INTERVAL_S = 300          # a slow publisher never gets more than 3 x 300 s
# These reasons mean the App's loop or its own health block is broken; they are never a blip.
APP_FAIL_HARD = frozenset({'CYCLE_OVERDUE', 'HEALTH_SELF_CHECK_FAILED'})
ONM_READING_MAX_S = 3 * FAST_S      # 0.3.16: an older kill-switch reading holds the O&M routes (180 s, as the house rule)
PROPOSE_AFTER_S = 900
FORECASTS = ('db_mib', 'disk_free_gb', 'mem_free', 'mem_swap_pct')
# 0.2.3 (owner pop-up 2026-11-01 "Systems AI 0.2.3 alarm"): AI Access publishes the kill switch. When it stops, the
# switch goes stale and every House Brain AI holds, including this App's own reads, so nobody saw it (live 2026-11-01).
# Only while held by a missing/invalid/stale switch (never FULL_STOP or a published state), one read-only Supervisor
# info read of AI Access every 5 minutes says whether it is stopped, and suggests starting it (the owner's tap).
RESCUE_HOLDS = frozenset({'KILL_SWITCH_SENSOR_MISSING', 'KILL_SWITCH_SENSOR_INVALID', 'KILL_SWITCH_SENSOR_STALE_OR_FUTURE'})
AI_ACCESS = 'house_brain_ai_access'
PROPOSAL_TTL_S = 3600
MEMORY = {'free': 'sensor.system_monitor_memory_free', 'used_pct': 'sensor.system_monitor_memory_usage',
          'swap_pct': 'sensor.system_monitor_swap_usage',
          'pressure_full_pct': 'sensor.system_monitor_memory_pressure_full_300s_average',
          'last_boot': 'sensor.system_monitor_last_boot',
          # 0.2.2: read when the owner enables them (disabled in Home Assistant by default); missing is None, never 0.
          'cpu_pct': 'sensor.system_monitor_processor_use', 'load_15': 'sensor.system_monitor_load_15_min'}
SIBLING_STATUS = {'maintenance': 'sensor.house_brain_maintenance_status',
                  'deployer': 'sensor.house_brain_deployer_status',
                  'ai_activity': 'sensor.house_brain_ai_activity',
                  'ai_connectors': 'sensor.house_brain_ai_connectors'}
ARBITER_PHASE = 'input_select.cooling_arbiter_v2_phase'
LOW_FREE_MIB, HIGH_SWAP_PCT, HIGH_PRESSURE_PCT = 400, 80, 5
LOW_DISK_GB, DISK_FLOOR_GB = 5, 2
# S10: one shared list of readings no AI may trust. 0.3.43: each line names the repository record it rests on, and a
# test opens that record. The pool's Ondilo probe was replaced on 2026-11-01 (entity ids ending in _2) and is the
# house's water temperature source since 2026-12-14, so it is not on this list.
UNTRUSTED = [
    {'what': 'The old Ondilo entities without _2 (sensor.tonto_ln_pool_temperature, _ph and the rest)',
     'why': 'the retired probe, kept for the spa; never pool water', 'source': 'docs/DO_NOT_REGRESS.md'},
    {'what': 'Jandy water temperature (sensor.pool_temp, sensor.spa_temp) while the pump is off',
     'why': 'the sensor sits in the pipe, so it then reads left-over water', 'source': 'docs/systems/POOL_SPA_JANDY.md'},
    {'what': 'AquaRite CELL-5 production seed', 'why': 'quarantined; never a chemistry input',
     'source': 'docs/DO_NOT_REGRESS.md'},
    {'what': 'Evap local dew point when sources disagree', 'why': 'the disagreement guard decides, not one source',
     'source': 'docs/DO_NOT_REGRESS.md'},
    {'what': 'B-hyve Orbit volume when null', 'why': 'a null volume is a gap, never derived gallons',
     'source': 'docs/DO_NOT_REGRESS.md'},
]
# 0.3.43 (MB-FABRIC-25): share of a limit, in percent: (raise a WARNING at, clear it below). ERROR from FULL_PCT, or
# when the store refused a message in the last day. The App database has its own pair: its limit is shared.
NEAR_FULL = {'link archive': (80, 75), 'App database': (85, 80)}
FULL_PCT = 95
WAITING = {'S5_busiest_entities': 'WAITING_FOR_MAINTENANCE_RELAY (Maintenance already ranks them daily)',
           'S6_offline_evaluators': 'LATER_RELEASE',
           'S9_outside_liveness': 'NOT_VISIBLE_FROM_THE_PI (the outside check runs off the Pi)',
           'S13_tap_ledger': 'WAITING_FOR_MAINTENANCE_RELAY (approval history lives in Maintenance)'}


def number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if n == n and abs(n) < 1e15 else None


def mib(text):
    """Core's estimated_db_size text ("123.45 MiB", "7.7 GiB") in MiB; anything else None."""
    m = re.fullmatch(r'\s*([0-9]+(?:\.[0-9]+)?)\s*(KiB|MiB|GiB|TiB)\s*', str(text or ''))
    if not m:
        return None
    return float(m.group(1)) * {'KiB': 1 / 1024, 'MiB': 1, 'GiB': 1024, 'TiB': 1024 * 1024}[m.group(2)]


def failed_age(observed, core_down_at=None):
    """0.3.21: seconds since a FAILED sibling was last known good, from its own block; None when that is unknown.

    The clock starts at the App's last good cycle, or at the last moment Systems AI itself could not read Home
    Assistant when that is later: time Home Assistant was down is not the App's failure. Anything implausible
    (no doc, a time after the block's own time, a wrong type) is None, which the caller grades as an ERROR."""
    doc = observed.get('doc')
    if not isinstance(doc, dict):
        return None
    at, good = doc.get('at'), (doc.get('cycle') or {}).get('last_good_at')
    starts = [v for v in (good, core_down_at) if type(v) in (int, float) and math.isfinite(v)]
    if type(at) not in (int, float) or not starts:
        return None
    age = at - max(starts)
    return age if age >= 0 else None


def failed_is_transient(observed, core_down_at=None):
    """0.3.21: True only for FAILED with a known, fresh last-good time and no hard reason. Fails toward ERROR."""
    if observed.get('status') != 'FAILED' or APP_FAIL_HARD & set(observed.get('reasons') or []):
        return False
    age = failed_age(observed, core_down_at)
    interval = ((observed.get('doc') or {}).get('cycle') or {}).get('interval_s')
    if age is None or type(interval) is not int or interval <= 0:
        return False
    return age <= APP_FAIL_GRACE_CYCLES * min(interval, APP_FAIL_GRACE_MAX_INTERVAL_S)


def app_problems(name, slug, info, observed, core_down_at=None):
    """Problems for one sibling App from its Supervisor info and its health block."""
    out = {}
    state, boot = info.get('state'), info.get('boot')
    if state == 'error':
        # 0.3.42 (MB-FABRIC-134): an App the owner starts by hand (and that need not always run) is a WARNING, still
        # named with its start proposal. Start on boot on or unknown, and always-on Apps, stay ERROR.
        by_hand = boot == 'manual' and name not in playbooks.ALWAYS_ON
        out[f'APP:{slug}:ERROR'] = {'severity': 'WARNING' if by_hand else 'ERROR', 'reason': 'APP_STATE_ERROR',
                                    'subject': slug,
                                    'owner': 'systems_ai', 'proposal': ('start_app', slug)}
    elif state != 'started' and boot == 'auto':
        out[f'APP:{slug}:STOPPED'] = {'severity': 'ERROR', 'reason': 'APP_STOPPED_WITH_START_ON_BOOT',
                                      'subject': slug, 'owner': 'systems_ai', 'proposal': ('start_app', slug)}
    elif state not in ('started', None) and name in playbooks.ALWAYS_ON:
        # 0.3.3 (playbook PB-START-ON-BOOT-OFF, live 2026-11-01): a read-only App that must always run, stopped with
        # Start on boot off, raised nothing, so it stayed down unseen after a restart.
        out[f'APP:{slug}:STOPPED_BOOT_OFF'] = {'severity': 'WARNING', 'reason': 'APP_STOPPED_START_ON_BOOT_OFF',
                                               'subject': slug, 'owner': 'systems_ai',
                                               'proposal': ('start_app', slug)}
    if state == 'started' and observed is not None and observed['status'] != 'OK':
        status = observed['status']
        # 0.3.21: a FAILED block whose last good cycle is fresh is graded as the App's DEGRADED (a WARNING); the
        # App's own reasons stay in detail, and the next read makes it an ERROR by itself if it has not recovered.
        soft = status == 'DEGRADED' or failed_is_transient(observed, core_down_at)
        reasons = set(observed.get('reasons') or [])
        accepted = status == 'DEGRADED' and bool(reasons) and reasons <= ACCEPTED_HEALTH_REASONS.get(name, frozenset())
        out[f'APP:{slug}:HEALTH'] = {
            'severity': 'INFO' if accepted else 'WARNING' if soft else 'ERROR', 'accepted': accepted,
            'reason': APP_HEALTH_REASONS['DEGRADED' if soft else status], 'subject': slug, 'owner': 'systems_ai',
            'detail': observed['reasons'][:6],
            'proposal': ('restart_app', slug) if status in ('STALE', 'UNREACHABLE') or (
                status == 'FAILED' and 'CYCLE_OVERDUE' in observed['reasons']) else None}
    return out


def memory_problems(values):
    out = {}
    if values['free'] is None or values['swap_pct'] is None:
        out['MEM:SENSOR_MISSING'] = {'severity': 'INFO', 'reason': 'MEMORY_SENSOR_MISSING', 'subject': 'host',
                                     'owner': 'systems_ai'}
    if values['free'] is not None and values['free'] < LOW_FREE_MIB:
        out['MEM:LOW_FREE'] = {'severity': 'WARNING', 'reason': 'MEMORY_FREE_LOW', 'subject': 'host',
                               'owner': 'systems_ai'}
    if values['swap_pct'] is not None and values['swap_pct'] > HIGH_SWAP_PCT:
        out['MEM:SWAP_HIGH'] = {'severity': 'WARNING', 'reason': 'SWAP_USAGE_HIGH', 'subject': 'host',
                                'owner': 'systems_ai'}
    if values['pressure_full_pct'] is not None and values['pressure_full_pct'] > HIGH_PRESSURE_PCT:
        out['MEM:PRESSURE'] = {'severity': 'WARNING', 'reason': 'MEMORY_PRESSURE_FULL', 'subject': 'host',
                               'owner': 'systems_ai'}
    return out


def good_time_to_ask(states, now):
    """S12: advice only. A phone ask is best while the Arbiter is IDLE and outside quiet hours."""
    row = states.get(ARBITER_PHASE) if isinstance(states, dict) else None
    phase = row.get('state') if isinstance(row, dict) else None
    hour = datetime.fromtimestamp(now, PHOENIX).hour
    if phase in (None, 'unknown', 'unavailable'):
        return {'status': 'UNKNOWN', 'why': 'Cooling Arbiter phase is not readable'}
    if not 7 <= hour < 22:
        return {'status': 'WAIT', 'why': 'quiet hours (22:00-07:00)', 'arbiter_phase': phase}
    if phase != 'IDLE':
        return {'status': 'WAIT', 'why': 'the Cooling Arbiter is running (' + phase + ')', 'arbiter_phase': phase}
    return {'status': 'GOOD_TIME', 'why': 'Arbiter idle and outside quiet hours', 'arbiter_phase': phase}


class Runtime:
    def __init__(self, data_dir, client, gate, public=None):
        # gate(states, now) -> None (run) or a hold reason; the kill-switch interlock lives in __main__.py.
        self.gate = gate
        self.store = Store(f'{data_dir}/systems.sqlite')
        self.client = client
        self.incidents = Incidents(self.store)
        self.cases = Cases(self.store)
        self.investigations = Investigations(self.store)        # 0.3.0 (agentic design step A1)
        self.asker = specialists.Asker(self.store)               # 0.3.13 (A4): specialist questions
        self.targets = {}                                        # 0.3.13: specialist App -> state, host, port
        self.receipts = None
        self.link_transport = 'DISABLED'
        self.inbox = link.Inbox()                                # 0.3.5 House link: research answers in
        self.finding_inbox = link.FindingInbox()                 # 0.3.14 House link: findings in (their own cap)
        self.link_enabled = False                                # 0.3.43: set by __main__ when research may use it
        self.link_kept = self.store.get('link:watch', {})        # 0.3.43: what link_health() last saved
        self.link_watch = link.Watch(self.link_kept.get('watch'))
        self.findings = Findings(self.store)                     # 0.3.14: newest 50 for 30 days, page only
        self.readings = readings_mod.Readings()                   # 0.3.6 House link: privacy-filtered readings
        self.onm = onm_link.OnmLink(self.store)                   # 0.3.15 (A6.1): the O&M investigator's signed routes
        self.desk = onm_link.Desk()                               # 0.3.15: HTTP threads hand requests to this thread
        self.registry_rows = None
        # 0.2.1: the World Change Radar; without a public client it reads nothing ("not checked yet").
        self.public = public
        self.radar = Radar(self.store, public)
        self.radar_last = None
        self.esphome = self.store.get('esphome')
        self.logs = LogLearner(self.store)
        self.archive = Archive(self.store, client)
        self.baselines = Baselines(self.store, __version__)
        self.opportunity_meters = OpportunityMeters(self.store, self.baselines.archive, RADAR_SOURCES)
        self.archive_last = None
        self.clock = Clock(self.store)                            # 0.3.43: a clock that was wrong and is put right
        self.host = (None, None)                                  # 0.3.44: (boot, clock is set), host_clock.py
        self.host_said = None
        self.archive.clock = self.clock
        # 0.3.x B1 (AI family design 2026-11-23 section 7.1): roster and evidence-only ladder; grants nothing.
        self.family = FamilyQuality(self.store)
        self.prefix = None
        self.installed = self.store.get('installed', {})
        self.last = {'fast': 0., 'slow': 0., 'hourly': 0., 'daily': 0., 'installed': 0.}
        self.status = {'state': 'STARTING', 'physical_actions': False, 'version': __version__}
        self.view = {}
        self.proposals = []
        self.cycle_at = None
        self.good_at = None
        self.cycle_seconds = None
        self.hold = None
        self.inputs = {}
        self.states = None
        self.problems_fast = {}
        self.core_down_at = None      # 0.3.21: last time this App could not read Home Assistant (memory only)

    # -- the clock (0.3.43, archive review R1) -------------------------------------------------
    def clock_parts(self):
        """Everything that keeps a time."""
        return {'runtime': self, 'incidents': self.incidents, 'cases': self.cases, 'findings': self.findings,
                'investigations': self.investigations, 'asker': self.asker, 'radar': self.radar, 'logs': self.logs,
                'archive': self.archive, 'link': self.link_watch, 'meters': self.opportunity_meters,
                'family': self.family}

    def look_at_clock(self, now, mono=None):
        """Every step, before anything else. A wrong clock never stops the work; what was noted on it is put right.
        0.3.44: `host` is what the host says of its clock, read before `now` (__main__.py). When it cannot be asked, the
        Supervisor's word of the last cycle counts, at this look and not at that one: the clock can be set between the
        start of a cycle and that answer, and that cycle's `now` would still be the old time."""
        (boot, host_set), said, self.host_said = self.host, self.host_said, None
        self.apply_clock(self.clock.check(now, mono, boot, said if host_set is None else host_set), now)

    def apply_clock(self, fix, now):
        if fix is None:
            return
        self.clock.apply(fix, self.clock_parts())
        if fix.back:
            self.incidents.change(now, 'CLOCK', 'pi_clock', f"{-self.clock.last['seconds']} s ahead", 'put right')
        try:
            self.link_kept = {**self.link_kept, 'watch': self.link_watch.state()}
            self.store.put('link:watch', self.link_kept)
            self.clock.save()
        except sqlite3.Error:
            pass                                  # a busy database: saved with the next cycle

    def put_right(self, fix):
        """This class's own times and the metric rows (archive.Fix)."""
        self.last = {k: fix(v) for k, v in self.last.items()}
        self.cycle_at, self.good_at, self.core_down_at = fix(self.cycle_at), fix(self.good_at), fix(self.core_down_at)
        self.readings.built_at = fix(self.readings.built_at)
        seen = self.store.get('accepted:last_seen')
        if seen:
            self.store.put('accepted:last_seen', {k: fix(v) for k, v in seen.items()})
        if self.store.get('accepted:since') is not None:
            self.store.put('accepted:since', fix(self.store.get('accepted:since')))
        beacon.put_right(self.store, fix)
        if not fix.back:
            return                                # readings of a slow clock stand at a past time; nothing is moved
        fix.rows('samples', ('entity', 'source_at'), 'source_at > ? OR source_at >= ?', (fix.now, fix.lo))
        fix.rows('hourly', ('entity', 'at'), 'at > ? OR at >= ?', (fix.now - 3600, fix.lo))
        for name in FORECASTS:
            learn.put_right(self.store, name, fix)
        book = self.store.get('proposal_scorecard', {})
        fix.days('proposal_scorecard', book)
        self.store.put('proposal_scorecard', book)

    # -- helpers -----------------------------------------------------------------------------
    def _metric(self, name, value, now):
        if value is None:
            return
        self.store.ingest([{'entity': 'metric:' + name, 'source_at': now, 'observed_at': now, 'value': float(value),
                            'quality': 'GOOD', 'family': 'systems', 'classification': 'MEASURED'}])
        # Sample spacing differs per metric (60 s, 300 s, hourly); a gap longer than that stays missing.
        gap = 7300 if name == 'db_mib' else 700 if name == 'disk_free_gb' else 180
        rows = self.store.series('metric:' + name, now - 3 * 3600)
        self.store.rollup('metric:' + name, hourly(rows, gap), now)

    def _hourly(self, name, now):
        return self.store.rollup('metric:' + name, [], now)

    def _change(self, key, value, now, kind):
        old = self.store.get('last:' + key)
        if old is not None and old != value:
            self.incidents.change(now, kind, key, old, value)
        if old != value:
            self.store.put('last:' + key, value)

    # -- fast cycle --------------------------------------------------------------------------
    def fast(self, now):
        try:
            states = self.client.states()
            self.inputs['core_api'] = True
        except (OSError, ValueError, TransportError):
            states = None
            self.inputs['core_api'] = False
            self.core_down_at = now
        self.states = states
        self.hold = self.gate(states, now)
        problems = {}
        if states is None:
            problems['CORE_API_UNREADABLE'] = {'severity': 'ERROR', 'reason': 'CORE_API_UNREADABLE',
                                               'subject': 'home_assistant', 'owner': 'systems_ai'}
            self._change('core_api', 'DOWN', now, 'CORE_API')
        else:
            self._change('core_api', 'UP', now, 'CORE_API')
        if self.hold is not None:
            if self.hold != 'KILL_SWITCH_FULL_STOP' and states is not None:
                problems['KILL:' + self.hold] = {'severity': 'WARNING', 'reason': self.hold, 'subject': 'kill_switch',
                                                 'owner': 'ai_access'}
            self.problems_fast = problems
            return
        values = {}
        for key, entity in MEMORY.items():
            row = states.get(entity)
            values[key] = number(row.get('state')) if isinstance(row, dict) and key != 'last_boot' else None
        boot = (states.get(MEMORY['last_boot']) or {}).get('state')
        if boot not in (None, 'unknown', 'unavailable'):
            self._change('host_boot', boot, now, 'HOST_BOOT')
        for name in ('free', 'swap_pct', 'pressure_full_pct'):
            self._metric('mem_' + name, values[name], now)
        for name in ('cpu_pct', 'load_15'):
            self._metric('host_' + name, values[name], now)
        problems.update(memory_problems(values))
        for name, entity in SIBLING_STATUS.items():
            row = states.get(entity)
            if isinstance(row, dict) and name in ('deployer', 'maintenance'):
                self._change(name + '_status', str(row.get('state'))[:64], now,
                             'DEPLOY' if name == 'deployer' else 'MAINTENANCE')
        maint = states.get(SIBLING_STATUS['maintenance'])
        open_count = ((maint or {}).get('attributes') or {}).get('open_problems') if isinstance(maint, dict) else None
        if not isinstance(open_count, int):
            watcher = ((maint or {}).get('attributes') or {}).get('watcher') if isinstance(maint, dict) else None
            open_count = watcher.get('open_problems') if isinstance(watcher, dict) else None
        if isinstance(open_count, int) and open_count > 0:
            # One owner per problem: Maintenance's findings are counted, never raised a second time.
            problems['MAINT:OPEN_PROBLEMS'] = {'severity': 'INFO', 'reason': 'MAINTENANCE_HAS_OPEN_PROBLEMS',
                                               'subject': str(open_count), 'owner': 'maintenance'}
        self.view['memory'] = values
        self.view['maintenance_open_problems'] = open_count
        activity = states.get(SIBLING_STATUS['ai_activity'])
        attrs = (activity or {}).get('attributes') or {} if isinstance(activity, dict) else {}
        self.view['free_limits'] = {'ai_requests_7d': attrs.get('total_requests'),
                                    'ai_activity': (activity or {}).get('state') if isinstance(activity, dict) else None,
                                    'not_yet_published': ['Workers AI Neurons', 'KV writes', 'NWS calls',
                                                          'GitHub Actions minutes']}
        self.view['good_time_to_ask'] = good_time_to_ask(states, now)
        self.problems_fast = problems

    # -- slow cycle --------------------------------------------------------------------------
    def discover(self, now):
        if self.prefix is None:
            me = self.client.info('/addons/self/info')
            m = RE_SELF.fullmatch(str(me.get('slug')))
            self.prefix = m.group(1) if m else 'local'
        if elapsed(now, self.last['installed'], INSTALLED_REFRESH_S) or not self.installed:
            found = {}
            for name in FAMILY:
                for prefix in ({self.prefix, 'local'}):
                    slug = f'{prefix}_{name}'
                    try:
                        self.client.info(f'/addons/{slug}/info')
                        found[slug] = name
                    except (OSError, ValueError, TransportError):
                        continue
            self.installed = found
            self.store.put('installed', found)
            # 0.2.2: the ESPHome Device Builder, for the radar's version match only. First slug that answers.
            self.esphome = None
            probe = {}          # 0.3.0: what each try answered, so "not found" always says why (live 2026-11-01)
            for slug in ESPHOME_SLUGS:
                try:
                    info = self.client.info(f'/addons/{slug}/info')
                except (OSError, ValueError, TransportError) as error:
                    code = getattr(error, 'code', None)
                    probe[slug] = (f'HTTP {code}' if isinstance(code, int) else str(error)[:60] or type(error).__name__)
                    continue
                if not isinstance(info.get('version'), str):
                    # 0.3.1: the Supervisor answers for a store add-on that is not installed (no installed version);
                    # that is "not installed here", so try the next ID (live 2026-11-02: stable answered, beta runs).
                    probe[slug] = 'NOT_INSTALLED'
                    continue
                probe[slug] = 'FOUND'
                self.esphome = {'slug': slug, 'version': info.get('version'), 'state': info.get('state')}
                break
            self.view['esphome_probe'] = probe
            if self.esphome is None or not isinstance(self.esphome.get('version'), str):
                self.radar.forget('esphome')
            self.store.put('esphome', self.esphome)
            self.last['installed'] = now

    def slow(self, now):
        problems = {}
        apps = {}
        targets = {}
        seed = None
        transient = set()
        try:
            self.discover(now)
            sup = self.client.info('/info')
            host = self.client.info('/host/info')
            resolution = self.client.info('/resolution/info')
            self.inputs['supervisor_api'] = True
            self.host_said = True if host.get('dt_synchronized') is True else None      # 0.3.43: set from the network
        except (OSError, ValueError, TransportError):
            self.inputs['supervisor_api'] = False
            problems['SUPERVISOR_UNREADABLE'] = {'severity': 'ERROR', 'reason': 'SUPERVISOR_UNREADABLE',
                                                 'subject': 'supervisor', 'owner': 'systems_ai'}
            sup = host = resolution = None
        if sup is not None:
            esphome = (self.esphome or {}).get('version')
            self.radar.observe_versions({**sup, 'esphome': esphome}, now)
            for key in ('homeassistant', 'supervisor', 'hassos'):
                if isinstance(sup.get(key), str):
                    self._change('version:' + key, sup[key], now, 'UPDATE')
            free, total = number(host.get('disk_free')), number(host.get('disk_total'))
            self._metric('disk_free_gb', free, now)
            self.view['disk'] = {'free_gb': free, 'total_gb': total}
            if free is not None and (free < LOW_DISK_GB or (total and free / total < .1)):
                problems['DISK:LOW'] = {'severity': 'WARNING', 'reason': 'DISK_FREE_LOW', 'subject': 'host',
                                        'owner': 'maintenance'}
            for reason in (resolution.get('unhealthy') or [])[:10]:
                problems[f'SUP:UNHEALTHY:{reason}'] = {'severity': 'ERROR', 'reason': 'SUPERVISOR_UNHEALTHY',
                                                       'subject': str(reason)[:48], 'owner': 'systems_ai'}
            for issue in (resolution.get('issues') or [])[:20]:
                kind = str((issue or {}).get('type') if isinstance(issue, dict) else issue)[:48]
                problems[f'SUP:ISSUE:{kind}'] = {'severity': 'WARNING', 'reason': 'SUPERVISOR_ISSUE',
                                                 'subject': kind, 'owner': 'systems_ai'}
            # 0.3.19 (version beacon): on the first start with a beacon, the last versions already stored seed it,
            # read before this cycle's _change overwrites them.
            seed = None if self.store.get(beacon.STORE_KEY) else {
                slug: self.store.get('last:app_version:' + slug) for slug in self.installed}
            for slug, name in sorted(self.installed.items()):
                try:
                    info = self.client.info(f'/addons/{slug}/info')
                except (OSError, ValueError, TransportError):
                    apps[slug] = {'name': name, 'state': 'UNREADABLE'}
                    continue
                observed = None
                port = info.get('ingress_port') or FIXED_HEALTH_PORTS.get(name)
                if name in specialists.NAMES:
                    # 0.3.13 (A4): a specialist is asked on the same host and port as its /health.
                    targets[name] = {'state': info.get('state'), 'hostname': info.get('hostname'), 'port': port}
                if name in HEALTH_PUBLISHERS and info.get('state') == 'started':
                    try:
                        raw = self.client.health(info.get('hostname'), port)
                    except TransportError:
                        raw = None
                    observed = app_health.observe(raw, now, expected_app=name)
                self._change('app_version:' + slug, info.get('version'), now, 'UPDATE')
                self._change('app_state:' + slug, info.get('state'), now, 'APP_STATE')
                problems.update(app_problems(name, slug, info, observed, self.core_down_at))
                if info.get('state') == 'started' and observed is not None \
                        and failed_is_transient(observed, self.core_down_at):
                    transient.add(name)          # 0.3.23: the beacon grades this blip like the problem list does
                apps[slug] = {'name': name, 'state': info.get('state'), 'boot': info.get('boot'),
                              'boot_config': info.get('boot_config'),
                              'version': info.get('version'), 'update_available': info.get('update_available'),
                              'latest': info.get('version_latest'),   # B1 roster: newest published version
                              'health': observed['status'] if observed else None,
                              'health_accepted': (problems.get(f'APP:{slug}:HEALTH') or {}).get('accepted') is True,
                              'health_reasons': observed['reasons'][:6] if observed else [],
                              'activity': (observed.get('doc') or {}).get('activity') if observed else None,
                              'running_version': (observed.get('doc') or {}).get('version') if observed else None}
                countable = info.get('state') == 'started' or info.get('boot') == 'auto'
                if countable:
                    self.incidents.slo('app:' + name, info.get('state') == 'started'
                                       and (observed is None or observed['status'] == 'OK'), now)
        self.view['apps'] = apps
        if self.inputs.get('supervisor_api') and sup is not None:
            # 0.3.23: an App the change log shows started counts as seen started for a row from before 0.3.23.
            ever = {str(c.get('subject'))[len('app_state:'):] for c in self.incidents.state.get('changes') or []
                    if isinstance(c, dict) and c.get('kind') == 'APP_STATE'
                    and 'started' in (c.get('before'), c.get('after'))}
            self.view['beacon'] = beacon.update(self.store, apps, now, __version__, seed=seed,
                                                transient=transient, ever_started=ever,
                                                always_on=playbooks.ALWAYS_ON,
                                                accepted=ACCEPTED_HEALTH_REASONS, hard=APP_FAIL_HARD)   # 0.3.30
            # B1: one sample per App for the family roster, from this same cycle's view (no new read).
            try:      # a roster fault never stops the monitoring around it (Maintenance outage lesson, plan section 2)
                self.family.observe(apps, self.view['beacon'], now, always_on=playbooks.ALWAYS_ON, transient=transient)
            except Exception:  # noqa: BLE001
                self.family.fault = 'FAMILY_OBSERVE_FAILED'
        self.targets = targets
        try:
            self.logs.observe(self.client.ws({'type': 'system_log/list'}), now)
            issues = self.client.ws({'type': 'repairs/list_issues'})
            issues = issues.get('issues') if isinstance(issues, dict) else issues
            self.inputs['websocket'] = True
            active = [i for i in (issues or []) if isinstance(i, dict) and not i.get('ignored') and not i.get('dismissed_version')]
            self.view['repairs'] = {'active': len(active), 'by_severity': {
                s: sum(i.get('severity') == s for i in active) for s in ('warning', 'error', 'critical')}}
            for i in active[:30]:
                if i.get('severity') in ('error', 'critical'):
                    key = f"REPAIRS:{str(i.get('domain'))[:32]}:{str(i.get('issue_id'))[:48]}"
                    problems[key] = {'severity': 'CRITICAL' if i['severity'] == 'critical' else 'ERROR',
                                     'reason': 'REPAIR_ISSUE', 'subject': str(i.get('domain'))[:32], 'owner': 'systems_ai'}
        except (OSError, ValueError, TransportError):
            self.inputs['websocket'] = False
            problems['HA:WEBSOCKET_UNREADABLE'] = {'severity': 'WARNING', 'reason': 'CORE_WEBSOCKET_UNREADABLE',
                                                   'subject': 'home_assistant', 'owner': 'systems_ai'}
        report = self.logs.report(now)
        self.view['logs'] = report
        for u in report['unusual_integrations'][:10]:
            problems[f"LOG:{u['integration']}"] = {'severity': 'WARNING', 'reason': 'ERROR_RATE_UNUSUAL',
                                                    'subject': u['integration'], 'owner': 'systems_ai'}
        for service in ('core_api', 'supervisor_api', 'websocket'):
            self.incidents.slo(service, self.inputs.get(service), now)
        self.incidents.slo('kill_switch', self.hold in (None, 'KILL_SWITCH_FULL_STOP'), now)
        return problems

    def hourly(self, now):
        # 0.3.6 House link readings: the entity registry the privacy builder needs, read-only, once an hour.
        # 0.3.43: only while the link is on; nothing else uses it.
        try:
            rows = self.client.ws({'type': 'config/entity_registry/list'}) if self.link_enabled else None
            self.registry_rows = rows if isinstance(rows, list) else None
        except (OSError, ValueError, TransportError):
            self.registry_rows = None
        try:
            size = mib(self.client.ws({'type': 'system_health/info'}).get('estimated_db_size'))
        except (OSError, ValueError, TransportError, AttributeError):
            size = None
        self.inputs['db_size'] = size is not None
        self._metric('db_mib', size, now)
        self.view['db_mib'] = size
        problems = {}
        if size is None:
            problems['DB:SIZE_UNREADABLE'] = {'severity': 'INFO', 'reason': 'DB_SIZE_UNREADABLE', 'subject': 'recorder',
                                              'owner': 'systems_ai'}
        free = (self.view.get('disk') or {}).get('free_gb')
        if size is not None and free is not None and free * 1024 < size:
            # Repair or repack needs free space at least the size of the database.
            problems['DB:DISK_HEADROOM'] = {'severity': 'WARNING', 'reason': 'DB_LARGER_THAN_FREE_DISK',
                                            'subject': 'recorder', 'owner': 'systems_ai'}
        self.problems_hourly = problems

    def daily(self, now):
        try:
            ids = self.client.ws({'type': 'recorder/list_statistic_ids'})
            current = sorted({str(i.get('statistic_id')) for i in ids if isinstance(i, dict)})[:20000]
            before = self.store.get('lts:ids')
            gone = sorted(set(before or []) - set(current))
            self.store.put('lts:ids', current)
            self.view['long_term_statistics'] = {'ids': len(current), 'disappeared_since_yesterday': gone[:50]}
            self.problems_daily = {'LTS:DISAPPEARED': {'severity': 'WARNING', 'reason': 'LONG_TERM_STATISTICS_DISAPPEARED',
                                                       'subject': str(len(gone)), 'owner': 'systems_ai'}} if before and gone else {}
        except (OSError, ValueError, TransportError, AttributeError):
            self.view['long_term_statistics'] = {'status': 'UNREADABLE'}
            self.problems_daily = {}
        for name in FORECASTS:
            freeze(self.store, name, self._hourly(name, now), now)
        prune_readings(self.store, now)
        self.archive.prune(now)
        # 0.3.35: old cooling days that cannot be packed stay hot; the owner is told (never-delete rule).
        self.problems_daily = {**self.problems_daily, **self.archive.problems()}

    # -- one loop step -----------------------------------------------------------------------
    def enable_link_receipts(self, require_secure=False):
        self.receipts = Receipts(self.store, require_secure=require_secure)

    def known_apps(self):
        """0.3.43 (A2): this cycle's App view; an App that could not be read keeps the last version seen for it, marked
        unreadable, so a gap never looks like "no such App" and never brings back research for an older version."""
        apps = dict(self.view.get('apps') or {})
        for slug, name in self.installed.items():
            row = apps.get(slug)
            if not isinstance(row, dict) or row.get('state') == 'UNREADABLE':
                apps[slug] = {'name': name, 'state': 'UNREADABLE', 'version': self.store.get('last:app_version:' + slug)}
        return apps

    def link_health(self, now):
        """0.3.43 (MB-FABRIC-25): (what the page and the family line show, problems). Local counts only, no read."""
        seen = self.link_watch.view(now)
        db = self.store.db
        page = lambda name: db.execute('PRAGMA ' + name).fetchone()[0]
        shares = {'App database': 100 * (page('page_count') - page('freelist_count')) / max(1, page('max_page_count'))}
        if self.receipts is not None:
            c = self.receipts.capacity()
            shares['link archive'] = 100 * max(
                c['archived_bytes'] / c['archive_byte_limit'], c['active_bytes'] / c['active_byte_limit'],
                c['active_records'] / c['active_record_limit'], c['archive_rows'] / c['archive_limit'])
        was = self.link_kept.get('near') if isinstance(self.link_kept.get('near'), list) else []
        near = sorted(k for k, pct in shares.items() if pct >= NEAR_FULL[k][0] or (k in was and pct >= NEAR_FULL[k][1]))
        kept = {'watch': self.link_watch.state(), 'near': near}
        if kept != self.link_kept:
            self.store.put('link:watch', kept)
            self.link_kept = kept
        me = f"{self.prefix or 'local'}_{SELF}"
        problems = {}
        if not self.link_enabled:
            seen['parked'] = []                  # switched off on purpose is not a fault; it is remembered for when it is on
        if seen['parked']:
            problems['LINK:research_parked'] = {'severity': 'WARNING', 'reason': 'APP_HEALTH_DEGRADED', 'subject': me,
                                                'owner': 'systems_ai'}
        refused = seen['store_full'] and self.receipts is not None
        for name in sorted(set(near) | ({'link archive'} if refused else set())):
            full = name == 'link archive' and refused
            problems['STORE:' + name.lower().replace(' ', '_')] = {
                'severity': 'ERROR' if full or shares[name] >= FULL_PCT else 'WARNING',
                'reason': 'APP_DATABASE_UNWRITABLE' if full else 'APP_HEALTH_DEGRADED', 'subject': me,
                'owner': 'systems_ai'}
        view = {**seen, 'on': self.link_enabled, 'transport': self.link_transport,
                'percent_full': {k: int(v) for k, v in sorted(shares.items())}, 'near_full': near, 'refusing': refused}
        return view, problems

    def link_held(self, now):
        last_read = self.last['fast']
        return self.hold is not None or not last_read or not 0 <= now - last_read <= ONM_READING_MAX_S

    def serve_onm(self, now):
        """0.3.15 (A6.1): answer the O&M investigator's waiting signed requests, on this thread only. Held means the
        kill switch holds Systems AI, or no kill-switch reading has been taken yet since start, or (0.3.16) the last
        reading is older than three fast cycles or lies in the future (a stuck cycle, a stepped clock): unknown
        always holds."""
        # last['fast'] is 0 until the first reading, which is far older than the limit: held.
        self.onm.research_apps = self.known_apps()
        self.onm.research_observed_at = self.last.get('slow')
        held = self.link_held(now)
        return self.desk.serve(lambda method, path, header, body: self.onm.handle(
            method, path, header, body, now=now, held=held, cases=self.cases, investigations=self.investigations))

    def step(self, now, mono=None):
        """One look per second. `mono` is the clock that only goes forward; without it only the gaps are evidence."""
        start = time.monotonic()
        failed = False
        self.look_at_clock(now, mono)
        self.serve_onm(now)
        try:
            if elapsed(now, self.last['fast'], FAST_S):
                self.fast(now)
                self.last['fast'] = now
                self.clock.again(now, self.clock_parts())
                if self.hold in RESCUE_HOLDS:
                    if elapsed(now, self.last.get('rescue', 0.), SLOW_S):
                        self.problems_rescue = self.rescue(now)
                        self.last['rescue'] = now
                else:
                    self.problems_rescue = {}
                    self.view.pop('ai_access', None)
                if self.hold is None:
                    self.archive_last = self.archive.step(now)
                    # 0.2.1: at most one outside read per cycle, only at the two daily slots; none while held.
                    self.radar_last = self.radar.step(now) or self.radar_last
                if self.hold is None and elapsed(now, self.last['slow'], SLOW_S):
                    self.problems_slow = self.slow(now)
                    self.last['slow'] = now
                if self.hold is None and elapsed(now, self.last['hourly'], HOURLY_S):
                    self.hourly(now)
                    self.last['hourly'] = now
                if self.hold is None and self.link_enabled:
                    self.readings.update(self.states, self.registry_rows, now)     # 0.3.6: at most every 5 min
                if self.hold is None and elapsed(now, self.last['daily'], DAY_S):
                    self.daily(now)
                    self.last['daily'] = now
                # 0.1.3: never keep the Core socket idle for 5 minutes between cycles; the next cycle opens a
                # fresh one (one handshake per slow cycle at most).
                self.client.close()
                self.finish(now)
                self.clock.save()
                self.serve_onm(now)
            else:
                return self.status
        except Exception:  # noqa: BLE001 - any failure is reported, never acted on
            failed = True
            self.status = {**self.status, 'state': 'DEGRADED', 'at': now, 'cycle_failed': True}
        self.cycle_at = int(now)
        if not failed:
            self.good_at = int(now)
        self.cycle_seconds = time.monotonic() - start
        return self.status

    def rescue(self, now):
        """0.2.3: is AI Access (the kill-switch publisher) stopped? One read-only Supervisor info read, held only."""
        slugs = [slug for slug, name in sorted(self.installed.items()) if name == AI_ACCESS]
        try:
            if not slugs:
                if self.prefix is None:
                    m = RE_SELF.fullmatch(str(self.client.info('/addons/self/info').get('slug')))
                    self.prefix = m.group(1) if m else 'local'
                slugs = [f'{self.prefix}_{AI_ACCESS}', f'local_{AI_ACCESS}']
            info, slug = None, slugs[0]
            for slug in slugs:
                try:
                    info = self.client.info(f'/addons/{slug}/info')
                    break
                except (OSError, ValueError, TransportError):
                    continue
        except (OSError, ValueError, TransportError):
            info = None
        state = info.get('state') if isinstance(info, dict) else None
        self.view['ai_access'] = {'slug': slug, 'state': state or 'UNREADABLE', 'checked_at': now}
        row = (self.view.get('apps') or {}).get(slug)
        if isinstance(row, dict):                 # never leave the pre-hold "running" line standing
            row.update(state=state or 'UNREADABLE', health=None, activity=None, read_at=now)
        if state == 'started':
            return {}
        if state is None:
            return {'KILL:AI_ACCESS_UNREADABLE': {'severity': 'WARNING', 'reason': 'AI_ACCESS_UNREADABLE_ALL_AI_HELD',
                                                  'subject': slug, 'owner': 'systems_ai'}}
        return {'KILL:AI_ACCESS_STOPPED': {'severity': 'CRITICAL', 'reason': 'AI_ACCESS_STOPPED_ALL_AI_HELD',
                                           'subject': slug, 'owner': 'systems_ai', 'proposal': ('start_app', slug)}}

    def _accepted_seen(self, open_problems, now):
        """0.3.28 (P-FW-UNUSED): when each App's owner-accepted reason was last seen, and when this version first ran."""
        seen = self.store.get('accepted:last_seen', {})
        for p in open_problems:
            # Seen means observed in this cycle; a row kept open only until it closes does not count.
            name = beacon.name_of(p.get('subject')) if accepted_info(p) and p.get('last_seen') == now else None
            if name in ACCEPTED_HEALTH_REASONS:
                seen[name] = now
        self.store.put('accepted:last_seen', seen)
        if self.store.get('accepted:since') is None:
            self.store.put('accepted:since', now)

    def accepted_unused(self, now):
        """0.3.28 (P-FW-UNUSED): ACCEPTED_HEALTH_REASONS entries not seen for 7 days, counted from their last sighting
        or from this version's first cycle. Report only: nothing reads it to act; the table changes only by a
        reviewed release (docs/DO_NOT_REGRESS.md)."""
        since = self.store.get('accepted:since')
        if not isinstance(since, (int, float)):
            return []
        seen = self.store.get('accepted:last_seen', {})
        return sorted(name for name in ACCEPTED_HEALTH_REASONS
                      if now - max(since, seen.get(name) or since) > ACCEPTED_UNUSED_S)

    def finish(self, now):
        held = self.hold is not None
        link_view, link_problems = self.link_health(now)
        problems = {} if held else {**getattr(self, 'problems_slow', {}), **getattr(self, 'problems_hourly', {}),
                                    **getattr(self, 'problems_daily', {}), **self.radar.problems(now),
                                    **link_problems, **self.findings.history.problems(),
                                    **self.cases.history.problems(), **self.investigations.history.problems(),
                                    **self.clock.problems()}
        problems.update(self.problems_fast)
        rescue = getattr(self, 'problems_rescue', {}) if self.hold in RESCUE_HOLDS else {}
        problems.update(rescue)
        result = self.incidents.update({k: {kk: vv for kk, vv in v.items() if kk != 'proposal'}
                                        for k, v in problems.items()}, now)
        # While held, the only suggestion is starting AI Access (0.2.3), and only after it stayed stopped 15 minutes.
        self.proposals = self._proposals(rescue, result, now) if held else self._proposals(problems, result, now)
        self._score_proposals(now)
        cases = self.cases.update(self.incidents.state['incidents'], self.proposals, now, held)
        sig = playbooks.signals(hold=self.hold, ai_access_state=(self.view.get('ai_access') or {}).get('state'),
                                apps=self.view.get('apps'), states=None if held else self.states,
                                problems=problems.keys())
        matched = playbooks.match(sig)
        self.investigations.research_apps = self.known_apps()
        self.investigations.research_observed_at = self.last.get('slow')
        if self.receipts is not None:
            self.receipts.drain(now, self.link_held(now), self.investigations, self.findings, self.cases.state['cases'])
            self.receipts.compact_terminal()
        research = self.inbox.take()          # 0.3.5: applied on this thread only; dropped while held
        if research and not held:
            self.investigations.add_research(research, now)
        found = self.finding_inbox.take()     # 0.3.14 (A3b): to the findings store only, never to investigations
        if found and held:
            self.findings.drop_held(found)
        elif found:
            self.findings.add(found, now)
        self.findings.prune(now)
        if not held:
            # 0.3.13 (A4): read-only specialist questions for live routed investigations; none while held.
            self.asker.step(self.investigations, self.cases.state['cases'], self.targets, self.client, now, held)
        # 0.3.28 (P-FW-CASE): a case of owner-accepted INFO rows only is not investigated (the case stays open).
        accepted_keys = frozenset(p['key'] for p in result['open'] if accepted_info(p))
        investigations = self.investigations.update(self.cases.state['cases'], self.incidents.state['incidents'], now,
                                                    held, matched, open_keys=frozenset(p['key'] for p in result['open']),
                                                    accepted_keys=accepted_keys)
        # B0: local prospective baseline only. A stale/missing initial read is
        # held exactly as it is for the existing signed O&M routes. No new calls.
        baseline_held = held or not 0 <= now-self.last['fast'] <= ONM_READING_MAX_S
        baseline = self.baselines.update(self.investigations.state['items'], self.cases.state['cases'], now,
                                          decision='HELD' if baseline_held else 'ALLOW')
        radar_view = self.radar.report(now)
        meters = self.opportunity_meters.observe(now, self.investigations.state['items'], radar_view['sources'],
                                                held=baseline_held)
        if not held:
            self._accepted_seen(result['open'], now)
        forecasts = {}
        for name, threshold, rising in (('db_mib', None, True), ('disk_free_gb', DISK_FLOOR_GB, False),
                                        ('mem_free', LOW_FREE_MIB, False), ('mem_swap_pct', HIGH_SWAP_PCT, True)):
            rows = self._hourly(name, now)
            f = {'in_30_days': trend(rows, now, 30 * 86400), 'scorecard': score(self.store, name, rows, now)}
            if threshold is not None:
                f['crossing'] = days_until(rows, now, threshold, rising)
            forecasts[name] = f
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
        self.status = {
            **({'link_receipts': self.receipts.report(), 'link_receipt_capacity': self.receipts.capacity()}
               if self.receipts is not None else {}),
            'state': 'HELD' if held else 'SHADOW', 'version': __version__, 'mode': 'SHADOW', 'at': now,
            'app_versions_at': self.last.get('slow'),
            'physical_actions': False, 'control_authority': 'NONE', 'hold_reason': self.hold,
            'open_problems': result['open'], 'hidden_by_parent': result['hidden_by_parent'],
            'flapping': result['flapping'], 'incidents': self.incidents.recent(), 'cases': cases, 'investigations': investigations,
            'specialist_questions': {**self.asker.report(now), 'held': held},
            'onm_link': self.onm.report(), 'link_transport': self.link_transport,
            'link': link_view,                                   # 0.3.43 (MB-FABRIC-25, A9): counts and shares only
            'onm_learning': {'baseline': baseline, 'opportunities': meters},
            'playbooks': {**matched, 'library': playbooks.library(), 'authority': playbooks.AUTHORITY},
            'world_changes': {**radar_view, 'last_read': self.radar_last},
            'findings': self.findings.report(now),               # 0.3.14: the page's "What the house read" only
            'error_budgets': self.incidents.slo_report(now), 'forecasts': forecasts,
            'alert_noise': {**self.incidents.noise(now, SLOW_S),   # 0.3.21: how often a case was one read long
                            'accepted_unused': self.accepted_unused(now)},  # 0.3.28 (P-FW-UNUSED): report only
            'clock': self.clock.report(),                        # 0.3.43: when the clock was last put right
            'changes': self.incidents.state['changes'][-30:], 'proposals': self.proposals,
            'proposal_scorecard': self.store.get('proposal_scorecard', {}),
            'archive': {**self.archive.report(now), 'last_read': self.archive_last},
            'family': self.family.report(now),                    # B1 roster; grants nothing
            'view': self.view, 'untrusted_readings': UNTRUSTED, 'not_yet': WAITING, 'inputs': dict(self.inputs),
            'resources': {'peak_rss_mb': round(peak, 1), 'db_bytes': self.store.path.stat().st_size,
                          'paid_api_calls': 0, 'external_calls': self.public.calls if self.public is not None else 0,
                          'requests_total': self.client.calls}}

    def _proposals(self, problems, result, now):
        out = []
        for p in result['open']:
            spec = (problems.get(p['key']) or {}).get('proposal')
            if not spec or p.get('flapping') or now - p['since'] < PROPOSE_AFTER_S:
                continue
            kind, target = spec
            out.append({'id': p['id'] + ':' + kind, 'kind': kind, 'target': target, 'reason': p['reason'],
                        'problem': p['key'], 'opened_at': p['since'], 'expires_at': now + PROPOSAL_TTL_S,
                        'executed': False})
        return out[:10]

    def _score_proposals(self, now):
        """Shadow scorecard: distinct proposals per local day, counted once, never executed."""
        book = self.store.get('proposal_scorecard', {})
        day = datetime.fromtimestamp(now, PHOENIX).date().isoformat()
        row = book.setdefault(day, {'proposals': [], 'executed': 0})
        for p in self.proposals:
            if p['id'] not in row['proposals'] and len(row['proposals']) < 100:
                row['proposals'].append(p['id'])
        for old in sorted(book)[:-35]:
            book.pop(old)
        self.store.put('proposal_scorecard', book)

    def close(self):
        self.client.close()
        self.store.close()
