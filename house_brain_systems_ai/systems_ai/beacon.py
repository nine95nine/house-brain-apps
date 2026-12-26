"""0.3.19 version beacon: which App runs which version, on the family line the AI connectors already read.

Brief C (front desk, 2026-11-18; Energy AI 0.1.9 release review run 6, findings C1 and H3): a release could be
confirmed by machine only for Apps with their own status sensor, and "app health failed" did not say which App.
Systems AI already reads every House Brain App's Supervisor info (installed version) and, for the /health
publishers, house_brain_app_health.v1 (running version). This module keeps one small row per App in the App's own
store and renders a bounded fragment for the digest text:

    apps: Systems 0.3.22, Energy 0.1.9 (running 0.1.8), Cooling 0.3.0 failed, +2 more

* 0.3.22: Apps whose version changed in the last 72 h (newest first, with their status word), then every App not
  OK now. (0.3.19-0.3.21 listed any version or status change within 24 h, not-OK first.)
* The fragment is fitted to the room the rest of the line leaves: whole entries only, then "+N more"; nothing when
  not even that fits. It never shortens any other part of the line (the caller passes the room).
* Versions are printed only when they match the health schema's version pattern, else "?"; names come from a fixed
  map, else the slug's own lower-case letters. Nothing else from another App reaches the exported text.
* The rows survive a restart (store key "beacon"), so Systems AI's own update is the first change it reports. On
  the first start with a beacon, Apps are seeded from the existing last:app_version: keys.

* 0.3.23 (#942 7080080195 P1; audit 7079933085 A1, A2, S2): the status word follows the problem list. A FAILED that
  Systems AI grades as a short blip (runtime.failed_is_transient, 0.3.21) prints "degraded", like its WARNING; an
  App seen started at least once and now stopped prints "stopped" whatever its boot setting (display only: no new
  problem, severity or proposal); a not-OK entry adds " since HH:MMZ" (UTC; " since MM-DD" after 24 h) when that
  costs no entry.

* 0.3.26 (#942 7087428548 Q1, owner pop-up "All: a2+b+c+fit"; record SYSTEMS_AI_0_3_26_LINE_ROOM_DESIGN_REVIEW):
  every not-OK App comes before the version news (a2); a not-OK App reads "<name> <word>" without its version
  unless its version moved within 72 h (c, R3-1); "+N more" is left off only when the entries it would count are
  all OK version entries and leaving it off keeps every not-OK App on the line (fit rule, R3-2).

* 0.3.30 (prompt W1-C, owner pop-up 2026-11-29 "Reason on the line (Recommended)"; record
  SYSTEMS_AI_APP_REASON_ON_LINE_DESIGN_REVIEW_2026-11-29): a DEGRADED or FAILED App names its own top reason in
  short words, "Pool degraded since 11-25 (pump unreadable)". The reason is the App's own /health code (already
  validated by app_health), hard reasons first, owner-accepted reasons skipped, rendered from a fixed word table or
  else as lower-case words (at most 24 characters). The fit ladder spends the line's room in this order: every
  not-OK App, its " since" time, its reason, then version news; a reason never costs a not-OK App, and when no
  reason fits the line is exactly the 0.3.26 line.

Read only: no new route, field, schema or entity. The rows are not exported as such; only the fragment text is.
"""
import math
import re
import time

from .app_health import VERSION_RE

STORE_KEY = 'beacon'
# 0.3.22 (review run 9, owner pop-ups 2026-11-21 "All of them", "N1 takes 0.3.22"): versions first, for 72 h
# (the 2026-11-18 readback missed a 24 h window during a 64 h account pause); "status changed, OK now" is no
# longer listed (it crowded out the version news live: "apps 24h: Pool 0.1.1, Cooling 0.3.0, +4 more").
VERSION_WINDOW_S = 3 * 86400
MAX_ROWS = 64
SELF = 'house_brain_systems_ai'
PREFIX = 'apps: '
NAMES = {'house_brain_energy_ai': 'Energy', 'house_brain_maintenance': 'Maintenance', 'house_brain_deployer': 'Deployer',
         'house_brain_ai_access': 'AI Access', 'house_brain_engineering_inspector': 'Inspector',
         'house_brain_engineering_observer': 'Observer', 'house_brain_maintenance_inventory_scout': 'Scout',
         'house_brain_cooling_ai': 'Cooling', 'house_brain_water_ai': 'Water',
         'house_brain_house_health_ai': 'House Health', 'house_brain_pool_ai': 'Pool', 'house_brain_tang': 'Tang',
         'house_brain_dashboard_steward': 'Steward',
         SELF: 'Systems'}
RE_NAME = re.compile(r'house_brain_[a-z0-9_]{1,48}')
RE_SLUG_NAME = re.compile(r'(?:local|[0-9a-f]{8})_(house_brain_[a-z0-9_]{1,48})')
SINCE_DAY_S = 86400
STATUS_WORDS = ('OK', 'DEGRADED', 'FAILED', 'STALE', 'INVALID', 'UNREACHABLE', 'ERROR', 'STOPPED', 'UNREADABLE')
# 0.3.30 (W1-C): the App's own reason is shown only for these words (the other words already say why: a stale,
# unreachable or invalid /health, a stopped or errored App); a fixed word table, else the code in lower-case words.
WHY_STATUSES = ('DEGRADED', 'FAILED')
REASON_CHARS = 24
RE_REASON = re.compile(r'[A-Z][A-Z0-9_]{2,63}')          # = app_health.CODE_RE
KILL_HOLD_WORD = 'held'
REASON_WORDS = {
    'POOL_PUMP_UNREADABLE': 'pump unreadable', 'RECORDER_HISTORY_UNREADABLE': 'history unreadable',
    'RO_PRESSURE_UNREADABLE': 'RO unreadable', 'YARD_TIMERS_UNREADABLE': 'yard timers unreadable',
    'CORE_API_UNREADABLE': 'HA API unreadable', 'CORE_WEBSOCKET_UNREADABLE': 'HA link unreadable',
    'POOL_TEST_INPUTS_UNREADABLE': 'tests unreadable', 'AQUARITE_GENERATION_UNREADABLE': 'salt cell unreadable',
    'POOL_SALT_UNREADABLE': 'salt unreadable', 'SENSE_POWER_UNREADABLE': 'Sense unreadable',
    'SUPERVISOR_UNREADABLE': 'Supervisor unreadable', 'SYSTEMS_AI_ARCHIVE_UNREADABLE': 'archive unreadable',
    'HOUSE_HUMIDITY_UNREADABLE': 'humidity unreadable', 'ROOM_SENSORS_UNREADABLE': 'rooms unreadable',
    'OUTAGE_INPUTS_UNREADABLE': 'outage inputs unreadable', 'DB_SIZE_UNREADABLE': 'DB size unreadable',
    'UPS_UNREADABLE': 'UPS unreadable', 'CYCLE_OVERDUE': 'cycle overdue', 'CYCLE_FAILED': 'cycle failed',
    'HEALTH_SELF_CHECK_FAILED': 'self-check failed', 'STATUS_PUBLICATION_FAILED': 'publish failed',
    'DATA_OR_STORAGE_FAILURE': 'data or storage failed', 'DATA_INPUTS_UNKNOWN': 'inputs unknown',
    'RESOURCE_HOLD': 'resource hold', 'NO_CYCLE_YET': 'no cycle yet', 'AI_DEGRADED': 'no AI model',
}


def version(value):
    return value if isinstance(value, str) and VERSION_RE.fullmatch(value) else None


def label(name):
    """Fixed short name; an App outside the map shows its own slug letters (bounded), never free text."""
    if name in NAMES:
        return NAMES[name]
    if isinstance(name, str) and RE_NAME.fullmatch(name):
        return name[len('house_brain_'):][:20]
    return 'app'


def top_reason(reasons, accepted=frozenset(), hard=frozenset()):
    """0.3.30: (code, more) = the App's first valid reason that is not owner-accepted, a hard reason first, and how
    many other valid, not-accepted reasons it has; (None, 0) when there is none."""
    codes = []
    for r in reasons if isinstance(reasons, (list, tuple)) else []:
        if isinstance(r, str) and RE_REASON.fullmatch(r) and r not in accepted and r not in codes:
            codes.append(r)
    if not codes:
        return None, 0
    codes.sort(key=lambda c: c not in hard)              # stable: hard reasons first, else the App's own order
    return codes[0], min(len(codes) - 1, 5)


def words(code, name=None):
    """0.3.30: short words for a reason code: the fixed table, a kill-switch hold as "held", else the code in
    lower-case words without a leading copy of the App's own name, cut at a word boundary to 24 characters."""
    if not isinstance(code, str) or not RE_REASON.fullmatch(code):
        return ''
    if code in REASON_WORDS:
        return REASON_WORDS[code]
    if code.startswith('KILL_SWITCH_'):
        return KILL_HOLD_WORD
    parts = code.lower().split('_')
    own = label(name).lower().split() if name else []
    if own and parts[:len(own)] == own and len(parts) > len(own):
        parts = parts[len(own):]
    out = ''
    for p in (p for p in parts if p):
        if len(out) + len(p) + (1 if out else 0) > REASON_CHARS:
            break
        out = (out + ' ' + p) if out else p
    return out or parts[0][:REASON_CHARS]


def bracket(r):
    """0.3.30: " (words)" or " (words +N)" for a not-OK row that keeps a reason; else ''."""
    w = words(r.get('reason'), r.get('name')) if r.get('status') in WHY_STATUSES else ''
    more = r.get('more')
    return f" ({w}{f' +{more}' if isinstance(more, int) and 0 < more <= 5 else ''})" if w else ''


def name_of(subject):
    """The App name inside a Supervisor slug (local_house_brain_x, 1a2b3c4d_house_brain_x), else None."""
    m = RE_SLUG_NAME.fullmatch(subject) if isinstance(subject, str) else None
    return m.group(1) if m else None


def status_of(row, always_on=(), seen_started=False, transient=False):
    """One status word per App: its own /health word when it publishes one; else from the Supervisor state, with
    the same rules as the App problems (error; stopped with Start on boot; an always-on App stopped).

    0.3.23: a FAILED the problem list grades as a blip (transient) is DEGRADED here too, and an App seen started
    before (seen_started) is STOPPED when it is stopped now, whatever its boot setting."""
    state = row.get('state')
    if state == 'UNREADABLE':
        return 'UNREADABLE'
    health = row.get('health')
    if state == 'started' and health in STATUS_WORDS:
        if health == 'DEGRADED' and row.get('health_accepted') is True:
            return 'OK'                  # 0.3.25: an owner-accepted reason (runtime.ACCEPTED_HEALTH_REASONS) is not news
        return 'DEGRADED' if health == 'FAILED' and transient is True else health
    if state == 'error':
        return 'ERROR'
    if state not in ('started', None) and (row.get('boot') == 'auto' or row.get('name') in always_on
                                           or seen_started is True):
        return 'STOPPED'
    return 'OK'


def update(store, apps, now, self_version, seed=None, always_on=(), transient=(), ever_started=(), accepted=None,
           hard=frozenset()):
    """Fold this cycle's App view into the stored rows; return the rows. apps = runtime view['apps'] (slug -> row).

    0.3.23: transient = App names whose FAILED is a blip this cycle (runtime.failed_is_transient); ever_started =
    slugs the change log shows started, used once for a row written before 0.3.23 (no seen_started yet).

    0.3.30: accepted = App name -> owner-accepted reason set, hard = reasons that are never a blip
    (runtime.ACCEPTED_HEALTH_REASONS, runtime.APP_FAIL_HARD); a DEGRADED/FAILED row keeps its top reason and the
    count of the others. They are not part of the change test: a new reason alone moves neither changed_at nor
    bad_since."""
    now = float(now) if isinstance(now, (int, float)) and math.isfinite(now) else 0.0
    old = store.get(STORE_KEY) or {}
    old = old if isinstance(old, dict) else {}
    first = not old
    seen = {}
    for slug, row in sorted((apps or {}).items()):
        name = row.get('name')
        if not isinstance(name, str) or not RE_NAME.fullmatch(name) or name in seen:
            continue
        prev = old.get(name) if isinstance(old.get(name), dict) else None
        installed = version(row.get('version'))
        if installed is None and row.get('state') == 'UNREADABLE' and prev:
            installed = prev.get('version')         # an unreadable info keeps the last known version
        running = version((row.get('running_version')))
        legacy = prev is None or 'seen_started' not in prev
        was_up = (prev or {}).get('seen_started') is True or (legacy and slug in ever_started)
        status = status_of(row, always_on, seen_started=was_up, transient=name in transient)
        seen_started = was_up or row.get('state') == 'started'
        if status == 'OK':
            bad_since = None
        elif prev is not None and prev.get('status') not in (None, 'OK'):
            bad_since = prev.get('bad_since', prev.get('changed_at'))   # still not OK: keep when it went bad
        else:
            bad_since = now
        if prev is None and first and seed:
            prev = {'version': version(seed.get(slug)), 'status': 'OK', 'changed_at': None, 'version_at': None}
        if prev is None:
            changed = None if first else now         # an App installed while Systems AI runs is a change
            version_at = changed
        else:
            moved = prev.get('version') != installed and prev.get('version') is not None
            changed = now if moved or prev.get('status') != status else prev.get('changed_at')
            version_at = now if moved else prev.get('version_at')     # rows from 0.3.19-0.3.21 have none
        reason, more = top_reason(row.get('health_reasons'), (accepted or {}).get(name, frozenset()), hard) \
            if status in WHY_STATUSES else (None, 0)
        seen[name] = {'version': installed, 'running': running, 'status': status, 'changed_at': changed,
                      'version_at': version_at, 'seen_started': seen_started, 'bad_since': bad_since,
                      'reason': reason, 'more': more}
    prev = old.get(SELF) if isinstance(old.get(SELF), dict) else None
    mine = version(self_version)
    at = now if prev is None or prev.get('version') != mine else prev.get('version_at')
    seen[SELF] = {'version': mine, 'running': mine, 'status': 'OK', 'changed_at': at, 'version_at': at,
                  'seen_started': True, 'bad_since': None, 'reason': None, 'more': 0}
    rows = dict(sorted(seen.items())[:MAX_ROWS])
    if rows != old:
        store.put(STORE_KEY, rows)
    return rows


def put_right(store, fix):
    """0.3.43: what was noted on a wrong clock (archive.Fix)."""
    rows = store.get(STORE_KEY) or {}
    for r in rows.values():
        fix.row(r, 'changed_at', 'version_at', 'bad_since')
    if rows:
        store.put(STORE_KEY, rows)


def _at(value, now):
    return min(float(value), now) if isinstance(value, (int, float)) and math.isfinite(value) else None


def fresh(r, now):
    """The version moved within the 72 h window."""
    v_at = _at(r.get('version_at'), now)
    return v_at is not None and now - v_at <= VERSION_WINDOW_S


def entries(rows, now):
    """Rows to show, best first. 0.3.26: every App not OK now (newest change first), then a version changed within
    72 h (newest first). An App whose status changed and is OK again is not listed (0.3.22)."""
    out = []
    for name, r in (rows or {}).items():
        if not isinstance(r, dict):
            continue
        if r.get('status') != 'OK':
            out.append((0, -(_at(r.get('changed_at'), now) or 0), name, r))
        elif fresh(r, now):
            out.append((1, -(_at(r.get('version_at'), now) or 0), name, r))
    return [(name, r) for _, _, name, r in sorted(out, key=lambda e: e[:3])]


def since(r, now):
    """0.3.23: " since HH:MMZ" (UTC) for a not-OK row that went bad in the last 24 h, " since MM-DD" before; else ''."""
    at = _at(r.get('bad_since'), now)
    if r.get('status') == 'OK' or at is None or at <= 0:
        return ''
    t = time.gmtime(at)
    return time.strftime(' since %H:%MZ' if now - at < SINCE_DAY_S else ' since %m-%d', t)


def text(name, r, now=None, with_version=True, reason=False):
    """0.3.26: with_version=False gives the compact not-OK form "<name> <word>" (the caller passes it only for a
    not-OK App whose version did not move within 72 h). 0.3.30: reason=True adds " (words)" after the since time."""
    v = version(r.get('version'))
    run = version(r.get('running'))
    status = r.get('status')
    word = label(name)
    if with_version or status == 'OK':
        word += f" {v or '?'}"
        if run and v and run != v:
            word += f" (running {run})"
    if status != 'OK':
        word += ' ' + (status.lower() if status in STATUS_WORDS else 'unknown')
        if now is not None:
            word += since(r, now)
        if reason:
            word += bracket(dict(r, name=name))
    return word


def _fit(shown, room, must=0):
    """(line, entries kept): whole entries, then "+N more"; ('', -1) when not even that fits.

    0.3.26 (fit rule, R3-2): the first `must` entries are the not-OK Apps. Only when all of them fit but not the
    counter after them, and every entry left out is a version entry, the counter is left off."""
    for keep in range(len(shown), -1, -1):
        parts = shown[:keep] + ([f"+{len(shown) - keep} more"] if keep < len(shown) else [])
        line = PREFIX + ', '.join(parts)
        if len(line) <= room:
            return line, keep
        if 0 < must == keep < len(shown):
            line = PREFIX + ', '.join(shown[:keep])
            if len(line) <= room:
                return line, keep
    return '', -1


def fragment(rows, now, room):
    """The fragment alone (see fitted)."""
    return fitted(rows, now, room)[0]


def fitted(rows, now, room):
    """(fragment, how many not-OK Apps it names). 0.3.43: the count lets the digest see whether another part of the
    line would cost a not-OK App its name.
    The fragment is at most `room` characters: whole entries, then "+N more"; '' when nothing fits or is due.
    0.3.23: the " since" times are added only when they cost no whole entry.
    0.3.30 (fit ladder): reasons on every not-OK App, then on the first not-OK App only, are tried first with the
    since times; a rung counts only if it keeps every not-OK App. Otherwise the 0.3.26 result stands."""
    due = entries(rows, now)
    if not due or room <= 0:
        return '', 0
    must = sum(1 for _, r in due if r.get('status') != 'OK')
    full = [fresh(r, now) for _, r in due]                   # 0.3.26 (R3-1): a just-updated broken App keeps its version
    first = next((i for i, (_, r) in enumerate(due) if bracket(r)), None)
    for rung in (('all', 'first') if must and first is not None else ()):
        shown = [text(n, r, now, f, reason=(rung == 'all' or i == first))
                 for i, ((n, r), f) in enumerate(zip(due, full))]
        line, kept = _fit(shown, room, must)
        if kept >= must and line:
            return line, must
    plain, kept = _fit([text(n, r, None, f) for (n, r), f in zip(due, full)], room, must)
    timed, kept_timed = _fit([text(n, r, now, f) for (n, r), f in zip(due, full)], room, must)
    line, kept = (timed, kept_timed) if kept_timed >= kept and kept_timed >= 0 else (plain, kept)
    return line, max(0, min(kept, must))
