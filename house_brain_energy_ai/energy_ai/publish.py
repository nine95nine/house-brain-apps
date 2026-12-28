"""The one Home Assistant status entity (0.1.3): what the page says, in short flat lines an AI can read.

Owner pop-ups 2026-10-24 "Take it over here" and "Status sensor counts as advice": the House Brain
read policy exports only single-value attributes (a list or object drops the whole entity), at most 24
of them and 255 characters each, so every attribute here is one short string, number or boolean.
Values come from the same diagnostics the page shows; entity ids, device names and private settings
never appear (counts and roles only). Nothing here is a recommendation or a control.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

PHOENIX = ZoneInfo('America/Phoenix')
from decimal import Decimal, ROUND_HALF_UP

ENTITY = 'sensor.house_brain_energy_ai_status'
MAX_CHARS = 255
HEARTBEAT_S = 900          # re-publish unchanged content every 15 minutes, so readers can tell it is alive
ATTRIBUTES = ('version', 'mode', 'physical_actions', 'summary', 'data_status', 'plan', 'always_on',
              'this_month', 'bank_runway', 'credit_headroom', 'stay_put', 'heat_and_use', 'panels',
              'outage_planning', 'solar_used_at_home', 'forecast_trust', 'energy_counters', 'scorecard',
              'credit_plan', 'advice', 'updated')    # 0.1.5: + credit_plan, advice (21 + 3 defaults = the 24 cap)


def money(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 'n/a'
    return '$' + str(int(Decimal(str(value)).quantize(Decimal(1), rounding=ROUND_HALF_UP)))


def _num(value):
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _cut(text):
    text = ' '.join(str(text).split())
    return text if len(text) <= MAX_CHARS else text[:MAX_CHARS - 1] + '…'


def _causes(flip):
    """0.1.14 (MB-FABRIC-216): the three house totals first, with each reading's age, then the devices as one count.
    Nine names in a row were cut off at 255 characters, and the solar line was the part that went missing."""
    causes = [str(c) for c in flip.get('causes') or []]
    devices = [c for c in causes if c.startswith('detection:')]
    ages = flip.get('ages') if isinstance(flip.get('ages'), dict) else {}
    parts = []
    for cause in sorted(c for c in causes if c not in devices):
        age = ages.get(cause.split(' ')[0])
        if isinstance(age, (int, float)) and not isinstance(age, bool):
            cause += f' ({_num(age)} s old)' if age >= 0 else f' (dated {_num(-age)} s after the check)'
        parts.append(cause)
    if devices:
        parts.append(f"{len(devices)} Sense device{'s' if len(devices) > 1 else ''} {devices[0].split(' ')[-1]}")
    return ', '.join(parts) or 'cause not recorded'


def _data_health(status):
    quality = status.get('data_quality') or {}
    issues = {k: v for k, v in quality.items() if k != 'status'} if isinstance(quality, dict) else {}
    idle = sorted(s.get('role', '?') for s in status.get('samples') or [] if s.get('quality') == 'IDLE')
    head = 'GOOD' if not issues else 'DEGRADED: ' + ', '.join(f'{k} {v}' for k, v in sorted(issues.items()))
    # 0.1.11 (A6): name the last finished DEGRADED spell first (it is short and would otherwise be cut off).
    done = [f for f in status.get('status_flips') or [] if isinstance(f, dict) and f.get('end') is not None]
    if done:
        last = done[-1]
        head += (f"; last flip {_clock(last['start'])} for {max(1, round((last['end'] - last['start']) / 60))} min: "
                 + _causes(last))
    return head + (('; idle: ' + ', '.join(idle)) if idle else '')


def _bills(view):
    """0.1.11 (A2): the statement month a statement-based line rests on."""
    through = (view or {}).get('statements_through')
    return f' (bills through {through})' if through else ''


def _stale(view):
    return (f"withheld: newest bill {view.get('statements_through')} is {view.get('months_old')} billing months old; "
            f"needs {view.get('refresh')}")


def _clock(at):
    return datetime.fromtimestamp(at, PHOENIX).strftime('%a %H:%M')


def _plan(status):
    plan = status.get('plan_status') or {}
    reasons = plan.get('reasons') or []
    moves = plan.get('moves') or []
    if plan.get('status') == 'SHADOW_PROPOSAL' and moves:
        # 0.1.5: learned templates; a suggestion only, never a command.
        parts = [f"{m['template']} {_clock(m['usual_start'])} -> {_clock(m['proposed_start'])}" if m.get('moved')
                 else f"{m['template']} keep {_clock(m['usual_start'])}" for m in moves]
        benefit = (plan.get('result') or {}).get('modeled_benefit') or 0
        return 'SHADOW suggestion: ' + '; '.join(parts) + (f' (saves about {money(benefit)} modeled)' if benefit else '')
    return (plan.get('status') or 'UNAVAILABLE') + ((': ' + ', '.join(map(str, reasons))) if reasons else '')


def _credit_plan(i):
    c = i.get('credit_plan') or {}
    if c.get('status') == 'TRUE_UP_CLOSED':
        return (f"true-up {c['true_up_month']} closed on {c['closed_on']}: that credit is settled, nothing left to use "
                'before it')
    if c.get('status') == 'STATEMENTS_STALE':
        return _stale(c)
    if c.get('status') != 'ESTIMATED':
        return 'not available: ' + str(c.get('reason') or c.get('status') or 'no projection yet')
    return (f"true-up {c['true_up_month']} in {c['days_left']} days: about {_num(c['surplus_on_peak_kwh'])} kWh "
            f"on-peak credit would sell cheaply (worth up to {money(c['value_if_used_dollars'])} if used); about "
            f"{_num(c['kwh_per_weekday'])} kWh per weekday fits 12:00-19:00; today: {c['today']}{_bills(c)}")


def _advice(i, diag):
    parts = []
    h = i.get('cooling_hint') or {}
    if h.get('status') == 'ESTIMATED':
        parts.append(f"cooling is cheaper {h['cheaper_to_cool']}"
                     + (f" until {h['on_peak_covered_until']}" if h.get('on_peak_covered_until') else '') + _bills(h))
    elif h.get('status') == 'STATEMENTS_STALE':
        parts.append(f"cooling hint withheld (bills through {h.get('statements_through')})")
    n = i.get('night_extra') or {}
    if n.get('status') == 'ESTIMATED' and n.get('extra_w'):
        parts.append(f"night load {_num(n['extra_w'])} W above Sense always-on (about "
                     f"{money(n['dollars_per_month_1_to_5am'])}/month for 1-5 am alone)")
    t = diag.get('load_templates') or {}
    waiting = len(set(t.get('proposed') or {}) - set(t.get('approved') or []))
    parts.append(f"load templates: {len(t.get('approved') or [])} approved, {waiting} to review on the page"
                 + (f", {len(t['needs_review'])} changed" if t.get('needs_review') else ''))
    return '; '.join(parts)


def _explained(day):
    """0.1.15: yesterday's share of the house that was explained; percentages only, no device names."""
    if not isinstance(day, dict):
        return ''
    return (f"; {day['day']}: {day['measured_percent']}% measured, {day['estimated_percent']}% estimated, "
            f"{day['sense_guess_percent']}% Sense's guess, {day['unexplained_percent']}% not explained")


def lines(status):
    """Attribute name -> short value; mirrors the page's 'In plain words' section."""
    diag = status.get('diagnostics') or {}
    i = diag.get('insights') or {}
    a = i.get('always_on') or {}
    p = i.get('bill_projection') or {}
    r = i.get('bank_runway') or {}
    h = i.get('credit_headroom') or {}
    w = i.get('weather_load') or {}
    c = i.get('cleaning_value') or {}
    o = i.get('outage_budget') or {}
    u = i.get('self_use') or {}
    f = i.get('forecast_calibration') or {}
    k = i.get('counter_health') or {}
    s = (diag.get('rate_plan') or {}).get('stay_put') or {}
    card = status.get('scorecard') or {}
    first = r.get('first_billed_month') or {}
    months = u.get('months') or {}
    last_month = sorted(months)[-1] if months else None
    findings = k.get('findings') or {}
    return {
        'summary': ((i.get('weekly_summary') or {}).get('text') or 'Not enough data yet for a summary.'),
        'data_status': _data_health(status),   # not 'data_health': the read policy drops attribute names with a restricted word
        'plan': _plan(status),
        'always_on': (f"{_num(a.get('latest_overnight_w'))} W, about {money(a.get('yearly_cost_dollars_at_latest'))}/yr"
                      + (f" ({'+' if a['week_over_week_change_w'] >= 0 else ''}{_num(a['week_over_week_change_w'])} W vs 7 days ago)"
                         if isinstance(a.get('week_over_week_change_w'), (int, float)) else '')
                      + _explained((diag.get('power_now') or {}).get('yesterday'))
                      if a.get('status') == 'ESTIMATED' else 'waiting for overnight data'),
        'this_month': (f"about {money(p.get('projected_dollars'))} base charges (range "
                       f"{money((p.get('band_dollars') or {}).get('low'))}-{money((p.get('band_dollars') or {}).get('high'))}); "
                       'adjustors, taxes and fees not included'
                       + (f"; banked credit from bills through {(i.get('statement_age') or {}).get('statements_through')}"
                          + (' (old)' if (i.get('statement_age') or {}).get('stale') else '')
                          if (i.get('statement_age') or {}).get('statements_through') else '')
                       if p.get('status') == 'PROJECTED' else 'waiting for a week of this month\'s hourly data'),
        'bank_runway': ('; '.join(f"{b.replace('_', '-')} " + (f"first billed {first[b]}" if first.get(b) else 'covers 12 months')
                                  for b in ('on_peak', 'off_peak'))
                        + f"; true-up payout {money(r.get('true_up_payout_dollars'))}" + _bills(r)
                        if r.get('status') == 'PROJECTED' else _stale(r) if r.get('status') == 'STATEMENTS_STALE'
                        else 'waiting for retained statements'),
        'credit_headroom': (f"{_num(h.get('shiftable_on_peak_kwh'))} kWh on-peak credit paid out at the {h.get('true_up_month')} "
                            f"true-up; using it on-peak ({h.get('on_peak_window')}) instead is worth up to "
                            f"{money(h.get('value_if_shifted_dollars'))}; information only" + _bills(h)
                            if h.get('status') == 'ESTIMATED' else
                            f"true-up {h.get('true_up_month')} closed on {h.get('closed_on')}; its credit is settled"
                            if h.get('status') == 'TRUE_UP_CLOSED' else _stale(h) if h.get('status') == 'STATEMENTS_STALE'
                            else 'not available: ' + str(h.get('reason') or h.get('status') or 'no projection yet')),
        'stay_put': (f"banking on the current plan worth at least {money(s.get('last_12_statements_value_dollars'))} "
                     'over the last 12 statements; leaving it is permanent' + _bills(i.get('statement_age'))
                     if s.get('status') == 'COMPUTED' else 'waiting for retained statements'),
        'heat_and_use': (f"{_num(w.get('kwh_per_cooling_degree_hour'))} kWh per cooling degree-hour above 75 F; "
                         f"error {_num(w.get('weather_mae_kwh'))} vs {_num(w.get('flat_mae_kwh'))} kWh/day flat"
                         + (' (better)' if w.get('weather_model_better') else ' (not better yet)')
                         if w.get('status') == 'SCORED' else 'waiting for about 3 weeks of outdoor temperature with load'),
        'panels': (f"{_num(c.get('output_vs_best_week_percent'))}% vs best week, worth "
                   f"{money((c.get('monthly_value_dollars') or {}).get('low'))}-{money((c.get('monthly_value_dollars') or {}).get('high'))}/month"
                   + ('; credit left at the true-up valued at the payout rate'
                      if 'true-up payout' in (c.get('valued_at') or {}).values() else '')
                   + '; hint, not measured: can also be shading or weather'
                   if c.get('status') == 'ESTIMATED' else 'waiting for 21 paired days'),
        'outage_planning': (f"about {_num((o.get('hours_per_10_kwh') or {}).get('conservative'))} to "
                            f"{_num((o.get('hours_per_10_kwh') or {}).get('typical'))} hours per 10 kWh overnight"
                            if o.get('status') == 'ESTIMATED' else 'waiting for overnight data'),
        'solar_used_at_home': (f"{_num(months[last_month].get('self_use_percent'))}% in {last_month}"
                               if last_month else 'waiting for solar and export data'),
        'forecast_trust': (f"load {(f.get('load') or {}).get('status') or 'collecting'}, "
                           f"solar {(f.get('solar') or {}).get('status') or 'collecting'}"),
        'energy_counters': (f"{len(findings)} counter(s) flagged: " + ', '.join(sorted(set(map(str, findings.values()))))
                            if findings else 'no stuck counters seen'),
        'scorecard': f"{card.get('distinct_proposals') or 0} shadow proposals, none carried out, no savings claimed",
        'credit_plan': _credit_plan(i),
        'advice': _advice(i, diag),
    }


def sensor_payload(status, now):
    """(state, attributes) for ENTITY: every attribute one bounded scalar."""
    attrs = {'version': str(status.get('version') or 'unknown'), 'mode': str(status.get('mode') or 'unknown'),
             'physical_actions': False}
    attrs.update({key: _cut(value) for key, value in lines(status).items()})
    attrs['updated'] = datetime.fromtimestamp(int(now) // 60 * 60, timezone.utc).strftime('%Y-%m-%dT%H:%MZ')
    return _cut(status.get('state') or 'UNKNOWN')[:64], attrs


def due(previous, payload, now):
    """Publish when anything but 'updated' changed, or every HEARTBEAT_S as a liveness signal."""
    if previous is None:
        return True
    (old_state, old_attrs), old_at = previous
    state, attrs = payload
    unchanged = state == old_state and {k: v for k, v in attrs.items() if k != 'updated'} == \
        {k: v for k, v in old_attrs.items() if k != 'updated'}
    return not unchanged or now - old_at >= HEARTBEAT_S
