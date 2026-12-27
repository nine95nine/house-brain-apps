"""Systems AI's own house_brain_app_health.v1 block, and the family digest Maintenance relays.

The digest is the one family status line for Companion (owner pop-up 2026-10-20 "Maintenance
relays it"): Maintenance reads GET /digest on the internal network and writes the sensor. Systems
AI itself writes nothing to Home Assistant.
"""
import math
import re

from . import __version__
from . import beacon
from .app_health import SCHEMA_VERSION, OVERDUE_CYCLES, MIN_STALE_S, validate
from .incidents import accepted_info
from .runtime import RESCUE_HOLDS, AI_ACCESS, ACCEPTED_HEALTH_REASONS, APP_FAIL_HARD

APP = 'house_brain_systems_ai'
INTERVAL_S = 60
ADDRESS_CAP_MB = 256
DIGEST_SCHEMA = 'house_brain_systems_ai_digest.v1'
RE_CAUSE_CODE = re.compile(r'^[A-Z][A-Z0-9_]{1,63}$')
PROPOSALS_SCHEMA = 'house_brain_systems_ai_proposals.v1'
DIGEST_CHARS = 255
LINE_CHARS = 80
# Only these Maintenance page fix kinds, only for a House Brain App slug.
PROPOSAL_KINDS = frozenset({'start_app', 'restart_app'})
RE_TARGET = re.compile(r'(?:local|[0-9a-f]{8})_house_brain_[a-z0-9_]{1,48}')
# 0.3.43 (MB-FABRIC-184, owner 2026-12-24 "Systems AI shows that Cooling AI is running"): the one App whose life sign is
# always said on the family line, because it starts by hand and no problem is raised when it stops.
LIFE_SIGN = {'house_brain_cooling_ai': 'Cooling AI'}
LIFE_SIGN_MAX_S = 900                # three slow cycles; an older view is "unknown", never "running"
INPUT_REASONS = {'core_api': 'CORE_API_UNREADABLE', 'supervisor_api': 'SUPERVISOR_UNREADABLE',
                 'websocket': 'CORE_WEBSOCKET_UNREADABLE', 'db_size': 'DB_SIZE_UNREADABLE'}
SHORT = {'house_brain_energy_ai': 'Energy AI', 'house_brain_maintenance': 'Maintenance',
         'house_brain_deployer': 'Deployer', 'house_brain_ai_access': 'AI Access',
         'house_brain_engineering_inspector': 'Inspector', 'house_brain_engineering_observer': 'Observer',
         'house_brain_maintenance_inventory_scout': 'Scout', 'house_brain_cooling_ai': 'Cooling AI',
         'house_brain_water_ai': 'Water AI', 'house_brain_house_health_ai': 'House Health AI',
         'house_brain_pool_ai': 'Pool AI', 'house_brain_tang': 'Tang',
         'house_brain_dashboard_steward': 'Dashboard Steward'}


def _seen(when, at):
    """A cycle's time as reported now. After the clock was put back it can lie ahead of `at` until the next look at the
    clock; that is "just now", never an invalid block (House Health AI 0.1.4's rule)."""
    return None if when is None else min(when, at)


def build(runtime, now):
    at = int(now) if isinstance(now, (int, float)) and math.isfinite(now) and now >= 1 else 1
    inputs = {k: v for k, v in runtime.inputs.items() if k in INPUT_REASONS}
    reasons, activity = [], 'RUNNING'
    if runtime.cycle_at is None:
        activity = 'STARTING'
        reasons.append('NO_CYCLE_YET')
    elif runtime.hold is not None:
        activity = 'HELD'
        if runtime.hold != 'KILL_SWITCH_FULL_STOP':
            reasons.append(runtime.hold)
    failed = runtime.cycle_at is not None and runtime.good_at != runtime.cycle_at
    if failed:
        reasons.append('CYCLE_FAILED')
    if activity == 'RUNNING':
        for name, ok in sorted(inputs.items()):
            if ok is not True:
                reasons.append(INPUT_REASONS[name])
    overdue = runtime.cycle_at is not None and at - runtime.cycle_at > max(MIN_STALE_S, OVERDUE_CYCLES * INTERVAL_S)
    if overdue:
        reasons.append('CYCLE_OVERDUE')
    good = sum(v is True for v in inputs.values()) if activity == 'RUNNING' else 0
    bad = sum(v is not True for v in inputs.values()) if activity == 'RUNNING' else 0
    data = {'status': 'UNKNOWN' if not good + bad else 'GOOD' if good and not bad else 'DEGRADED',
            'inputs': good + bad, 'good': good, 'idle': 0, 'bad': bad}
    resources = runtime.status.get('resources') or {}
    peak = resources.get('peak_rss_mb')
    db = resources.get('db_bytes')
    doc = {'schema_version': SCHEMA_VERSION, 'app': APP, 'version': __version__, 'at': at,
           'health': 'FAILED' if failed or overdue else 'DEGRADED' if reasons else 'OK',
           'activity': activity, 'reasons': reasons[:16],
           'cycle': {'interval_s': INTERVAL_S, 'last_at': _seen(runtime.cycle_at, at), 'last_good_at': _seen(runtime.good_at, at),
                     'last_seconds': round(runtime.cycle_seconds, 3) if isinstance(runtime.cycle_seconds, float)
                     and 0 <= runtime.cycle_seconds <= 3600 else None},
           'data': data,
           'resources': {'peak_rss_mb': peak if isinstance(peak, (int, float)) and 0 <= peak <= 65536 else 0,
                         'db_bytes': db if type(db) is int and db >= 0 else None, 'address_cap_mb': ADDRESS_CAP_MB},
           'physical_actions': False, 'control_authority': 'NONE'}
    if validate(doc):
        doc.update(health='FAILED', reasons=['HEALTH_SELF_CHECK_FAILED'],
                   cycle={'interval_s': INTERVAL_S, 'last_at': None, 'last_good_at': None, 'last_seconds': None},
                   data={'status': 'UNKNOWN', 'inputs': 0, 'good': 0, 'idle': 0, 'bad': 0},
                   resources={'peak_rss_mb': 0, 'db_bytes': None, 'address_cap_mb': ADDRESS_CAP_MB})
    return doc


def at_of(now):
    return float(now) if isinstance(now, (int, float)) and math.isfinite(now) else 0.0


def _fit(text, limit):
    return text if len(text) <= limit else text[:limit - 1] + '…'


def life_sign(name, view, seen_at, now):
    """"running" only when the Supervisor says started AND the App's own fresh /health answered; anything that was not
    read, or was read too long ago, is "unknown". A block the App calls FAILED reads "failed", never "running"."""
    if not isinstance(seen_at, (int, float)) or not 0 <= now - seen_at <= LIFE_SIGN_MAX_S:
        return 'unknown'
    rows = [a for a in (view.get('apps') or {}).values() if isinstance(a, dict) and a.get('name') == name]
    if len(rows) != 1:
        return 'unknown'
    if rows[0].get('state') != 'started':        # the Supervisor's own "unknown" and any new word stay unknown
        return {'stopped': 'not running', 'error': 'in error', 'startup': 'starting'}.get(rows[0].get('state'), 'unknown')
    return {'OK': 'running', 'DEGRADED': 'running', 'FAILED': 'failed'}.get(rows[0].get('health'), 'not answering')


def link_words(link):
    """The House link in a few words: off, or how it is protected and today's answers (Arizona day)."""
    if not isinstance(link, dict):
        return ''
    if link.get('transport') == 'CREDENTIALS_INVALID':
        return 'link certificate problem'
    if link.get('on') is not True:
        return 'link off'
    n = link.get('answers_today')
    kind = 'mTLS' if link.get('transport') == 'MUTUAL_TLS' else 'plain'
    return f"link {kind}, {n} answer{'' if n == 1 else 's'} today"


def link_warnings(link):
    """0.3.43 (MB-FABRIC-25): fixed words, right after the open count; never left out for room."""
    if not isinstance(link, dict):
        return []
    out = []
    if link.get('parked'):
        out.append('research parked: ' + ' and '.join(link['parked']) + ' refused')
    percent = link.get('percent_full') or {}
    for name in sorted(set(link.get('near_full') or []) | ({'link archive'} if link.get('refusing') else set())):
        out.append(f"{name} {min(100, percent.get(name, 0))}% full"
                   + (', refusing' if name == 'link archive' and link.get('refusing') else ''))
    return out


def digest(runtime, now):
    """One family status line (<= 255 characters) plus one line per App; counts and states only."""
    me = build(runtime, now)
    status = runtime.status
    view = status.get('view') or {}
    if me['health'] != 'OK' and me['activity'] != 'HELD':
        state = 'UNKNOWN' if me['activity'] == 'STARTING' else me['health']
    elif me['activity'] == 'HELD':
        state = 'HELD'
    else:
        open_ = word_problems(status)
        state = 'PROBLEMS' if any(p['severity'] in ('ERROR', 'CRITICAL') for p in open_) else \
            'WATCH' if open_ else 'OK'
    parts = []
    # 0.3.28 (P-L2, lane L10): the count and its top come from the same list as the word; Maintenance's own count
    # stays in its own part below. Owner-accepted INFO rows leave the word but are counted on the line (F2).
    open_ = word_problems(status)
    accepted = accepted_problems(status)
    access = view.get('ai_access') or {}
    if state == 'HELD' and access.get('state') not in (None, 'started'):
        word = 'stopped' if access['state'] != 'UNREADABLE' else 'not readable or not installed'
        parts.append(f"AI Access is {word}, so every House Brain AI is held; start it in Settings, Add-ons")
    if state in ('OK', 'WATCH', 'PROBLEMS'):
        top = ''
        if open_:
            top = open_[0]['reason'].lower().replace('_', ' ')
            # 0.3.19 (Brief C, run 6 C1): an App problem names its App here, in the first part, which is never cut.
            app = beacon.name_of(open_[0].get('subject')) if str(open_[0].get('reason')).startswith('APP_') else None
            if app:
                top += ': ' + beacon.label(app)
        parts.append(f"{len(open_)} open" + (f" (top: {top})" if open_ else ''))
        parts += link_warnings(status.get('link'))
        if accepted:
            parts.append(f"{len(accepted)} accepted")
        # 0.3.4 (W26-C6): a stalled investigation asks for a re-plan or your answer on the line Maintenance relays.
        # 0.3.26 (option b): 37 characters shorter, so the App list has room ("stalled" = no new evidence).
        stalled = ((status.get('investigations') or {}).get('counts') or {}).get('STALLED')
        if isinstance(stalled, int) and stalled > 0:
            parts.append(f"{stalled} stalled: re-plan or answer")
        db = view.get('db_mib')
        if isinstance(db, (int, float)):
            parts.append(f"database {db / 1024:.1f} GB")
        disk = (view.get('disk') or {}).get('free_gb')
        if isinstance(disk, (int, float)):
            parts.append(f"disk {disk:.0f} GB free")
        mem = (view.get('memory') or {}).get('free')
        if isinstance(mem, (int, float)):
            parts.append(f"memory {mem:.0f} MB free")
        m = view.get('maintenance_open_problems')
        if isinstance(m, int):
            parts.append(f"Maintenance {m} open")
    head = f"House Brain systems {state}: " + ('; '.join(parts) if parts else 'no current reading')
    if state in ('OK', 'WATCH', 'PROBLEMS'):
        # 0.3.43: the life sign and the link part are left out only when keeping them would cost a not-OK App its
        # name on this line (0.3.26 rule) or would not fit; the link part goes first.
        signs = [f"{label} {life_sign(name, view, status.get('app_versions_at'), at_of(now))}"
                 for name, label in LIFE_SIGN.items()] if 'apps' in view else []
        words = [w for w in [link_words(status.get('link'))] if w]
        fitted = [_with_apps(head, extra, view.get('beacon'), at_of(now)) for extra in (signs + words, signs, [])]
        best = fitted[-1][1]
        head = next(line for line, named in fitted if line is not None and named >= best)
    text = _fit(head + '.', DIGEST_CHARS)
    # 0.3.44 (MB-FABRIC-234): these lines now also tell the read-only connector which Apps run, so a view that was read
    # too long ago (held, or no Supervisor) says "unknown" like the life sign, never the last word it had.
    # AI Access is read again while this App is held (runtime.rescue): that row carries its own time.
    apps = {}
    for slug, a in sorted((view.get('apps') or {}).items()):
        name = SHORT.get(a.get('name'), a.get('name'))
        seen_at = a.get('read_at', status.get('app_versions_at'))
        if not isinstance(seen_at, (int, float)) or not 0 <= at_of(now) - seen_at <= LIFE_SIGN_MAX_S:
            apps[a.get('name')] = _fit(f"{name}: unknown (not read lately)", LINE_CHARS)
            continue
        word = a.get('health') or ('running' if a.get('state') == 'started' else a.get('state') or 'unknown')
        # 0.3.30 (W1-C): a DEGRADED/FAILED App adds its own top reason in short words, as on the family line.
        why = ''
        if a.get('health') in beacon.WHY_STATUSES and a.get('health_accepted') is not True:
            code, more = beacon.top_reason(a.get('health_reasons'),
                                           ACCEPTED_HEALTH_REASONS.get(a.get('name'), frozenset()), APP_FAIL_HARD)
            why = beacon.bracket({'status': a['health'], 'reason': code, 'more': more, 'name': a.get('name')})
        apps[a.get('name')] = _fit(f"{name}: {str(word).lower()}" + (f" ({a['activity'].lower()})" if a.get('activity')
                                   and a.get('activity') != 'RUNNING' else '') + why, LINE_CHARS)
    return {'schema_version': DIGEST_SCHEMA, 'at': me['at'], 'state': state, 'text': text, 'apps': apps,
            'cause': cause_of(state, me, status, runtime.hold), 'physical_actions': False,
            # B1: top level, never inside `apps` (Maintenance relays those as 80-character strings).
            'family': runtime.family.digest_part(now) if getattr(runtime, 'family', None) else None}


def _with_apps(head, extra, rows, now):
    """(line without its full stop, not-OK Apps named on it); (None, -1) when the extra parts do not fit."""
    line = '; '.join([head] + extra)
    if extra and len(line) + len('.') > DIGEST_CHARS:
        return None, -1
    # 0.3.19 (version beacon): fitted to the room the line leaves; never shortens another part.
    room = DIGEST_CHARS - len(line) - len('; ') - len('.')
    frag, named = beacon.fitted(rows, now, room)
    return line + ('; ' + frag if frag else ''), named


def word_problems(status):
    """The open problems that set the family word: every one except those Maintenance owns (it reports them).
    0.3.27 (lane review L3): the word and the cause both read this one list, so they cannot drift apart.
    0.3.28 (P-L2): an owner-accepted INFO row does not hold the word either; the line counts it as "K accepted"."""
    return [p for p in status.get('open_problems') or [] if p.get('owner') != 'maintenance' and not accepted_info(p)]


def accepted_problems(status):
    """0.3.28 (P-L2): the owner-accepted INFO rows word_problems() leaves out; shown as a count, never hidden."""
    return [p for p in status.get('open_problems') or [] if p.get('owner') != 'maintenance' and accepted_info(p)]


def cause_of(state, me, status, hold):
    """0.3.27 (family cause code, Q5-B): one closed cause beside the word, never text. OK with an OK word; Systems
    AI's own first health reason for DEGRADED/FAILED; the AI Access problem, else the hold reason, for HELD; the top
    of word_problems() for WATCH/PROBLEMS, with its App for APP_* codes; else UNKNOWN. Maintenance keeps it only if
    it is on contracts/house_brain_family_cause_codes.v1.json (docs/validation/FAMILY_CAUSE_CODE_BUILD_R3_2026-11-23.md)."""
    if state == 'OK':
        return 'OK'
    if state in ('DEGRADED', 'FAILED'):
        reasons = [r for r in me.get('reasons') or [] if isinstance(r, str) and RE_CAUSE_CODE.fullmatch(r)]
        return reasons[0] if reasons else 'UNKNOWN'
    open_ = word_problems(status)
    if state == 'HELD':
        access = [p['reason'] for p in open_ if str(p.get('reason')).startswith('AI_ACCESS_')]
        code = access[0] if access else hold
        return code if isinstance(code, str) and RE_CAUSE_CODE.fullmatch(code) else 'UNKNOWN'
    if state not in ('WATCH', 'PROBLEMS') or not open_:
        return 'UNKNOWN'
    code = open_[0].get('reason')
    if not isinstance(code, str) or not RE_CAUSE_CODE.fullmatch(code):
        return 'UNKNOWN'
    if code.startswith('APP_'):
        name = beacon.name_of(open_[0].get('subject'))
        if name:
            return f"{code}:{name[len('house_brain_'):] if name in beacon.NAMES else 'other'}"
    return code


def proposals(runtime, now):
    """What Maintenance may show under "Needs your decision"; never executed by Systems AI."""
    me = build(runtime, now)
    rows = [] if me['activity'] != 'RUNNING' or me['health'] == 'FAILED' else [
        {k: p[k] for k in ('id', 'kind', 'target', 'reason', 'problem', 'opened_at', 'expires_at')}
        for p in runtime.proposals if p['expires_at'] > now and p['kind'] in PROPOSAL_KINDS
        and isinstance(p['target'], str) and RE_TARGET.fullmatch(p['target'])]
    # 0.2.3: held by a missing/stale switch, the one suggestion is starting AI Access (it publishes the switch).
    if me['activity'] == 'HELD' and runtime.hold in RESCUE_HOLDS:
        rows = [{k: p[k] for k in ('id', 'kind', 'target', 'reason', 'problem', 'opened_at', 'expires_at')}
                for p in runtime.proposals if p['expires_at'] > now and p['kind'] == 'start_app'
                and p['problem'] == 'KILL:AI_ACCESS_STOPPED' and isinstance(p['target'], str)
                and RE_TARGET.fullmatch(p['target']) and p['target'].endswith('_' + AI_ACCESS)]
    return {'schema_version': PROPOSALS_SCHEMA, 'at': me['at'], 'source_health': me['health'],
            'proposals': rows, 'executed_by_systems_ai': False}
