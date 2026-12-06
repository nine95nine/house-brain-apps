"""B0 closed public projection. Private case identifiers never enter this wire format.

Same wire shape as the separately qualified O&M offline checker (#2120).
No transport/export permission, model call, labels or lower-tier answers here.
Privacy patterns below are borrowed from research/sanitize.py; reviewed enums
and public-name projection are stricter than regex redaction alone.
"""
from datetime import datetime, timezone
import hashlib
import json
import math
import re
import secrets

PRODUCTS = ('Home Assistant', 'House Brain AI Access', 'House Brain Inspector',
            'House Brain Deployer', 'House Brain Systems AI', 'House Brain Maintenance')
PLAYBOOKS = ('PB-AI-ACCESS-STOPPED', 'PB-START-ON-BOOT-OFF', 'PB-DEPLOYER-STARTUP-REFUSED',
             'PB-DEPLOYER-DAILY-LIMIT', 'PB-INTEGRATION-RELOGIN')
SYMPTOMS = ('component_stopped', 'startup_held', 'daily_limit', 'login_needed', 'unknown')
VALUES = {'component_state': ('started', 'stopped', 'unknown'),
          'boot_mode': ('auto', 'manual', 'unknown'),
          'hold_kind': ('normal', 'owner_stop', 'missing', 'stale', 'unknown'),
          'status': ('ok', 'held', 'degraded', 'unknown'), 'age': ('recent', 'stale', 'unknown')}
VERSION = re.compile(r'[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:-[a-z0-9]{1,12})?\Z')
# Same prohibited classes as the research sanitizer. No private value is ever
# "cleaned" and then exported. Public identifiers/timestamps are separately typed.
PRIVATE = tuple(re.compile(p, re.I) for p in (
    r'\b\d{1,3}(?:\.\d{1,3}){3}\b|\b[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,7}\b',
    r'\b[0-9a-f]{2}(?:[:-][0-9a-f]{2}){5}\b', r'[^\s@]+@[^\s@]+\.[a-z]{2,}',
    r'(?:\+?\d[\s().-]?){10,}',
    r'\b\d{1,6}\s+\w+(?:\s+\w+)?\s+(?:st|street|ave|avenue|rd|road|dr|drive|ln|lane|blvd|ct|court|way|pl|place|cir)\b',
    r'\b[\w-]+\.(?:local|lan|home|internal|localdomain|arpa)\b|\blocalhost\b|\b[\w-]+\.ts\.net\b',
    r'\b(?:sensor|binary_sensor|switch|light|climate|input_\w+|automation|script|number|select|button|lock|cover|fan|person|device_tracker|zone)\.[a-z0-9_]+\b',
    r'\b[0-9a-f]{16,}\b|\b[A-Za-z0-9+/_-]{32,}\b',
    r'\b(?:password|passwd|token|secret|api[ _-]?key|bearer|cookie|session[ _-]?id|private[ _-]?key|ssh-rsa|pin code)\b'))


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False, ensure_ascii=True)


def digest(value):
    return hashlib.sha256(wire(value).encode()).hexdigest()


def need(ok):
    if not ok:
        raise ValueError('PACKET_REFUSED')


def public_text(value):
    need(type(value) is str and not any(p.search(value) for p in PRIVATE))


def validate(packet):
    """Dedicated per-field sanitizer; rejects extra fields instead of dropping them."""
    need(type(packet) is dict and set(packet) == {'packet_id', 'as_of', 'products', 'symptom', 'evidence', 'candidates'})
    need(len(wire(packet).encode()) <= 9000)
    need(type(packet['packet_id']) is str and re.fullmatch(r'pkt-[a-z0-9]{16}', packet['packet_id']))
    # Timestamp is generated here, never copied from a private source string.
    need(type(packet['as_of']) is str and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z', packet['as_of']))
    datetime.strptime(packet['as_of'], '%Y-%m-%dT%H:%M:%SZ')
    need(type(packet['products']) is list and len(packet['products']) <= 6)
    seen = set()
    for p in packet['products']:
        need(type(p) is dict and set(p) == {'name', 'version'})
        need(type(p['name']) is str and p['name'] in PRODUCTS and p['name'] not in seen)
        need(type(p['version']) is str and VERSION.fullmatch(p['version']))
        public_text(p['name']); public_text(p['version']); seen.add(p['name'])
    need(type(packet['symptom']) is str and packet['symptom'] in SYMPTOMS)
    need(type(packet['evidence']) is list and len(packet['evidence']) <= 20)
    for i, e in enumerate(packet['evidence']):
        need(type(e) is dict and set(e) == {'id', 'type', 'value'} and e['id'] == 'e'+str(i+1))
        need(type(e['type']) is str and type(e['value']) is str)
        need(bool(VERSION.fullmatch(e['value'])) if e['type'] == 'version'
             else e['type'] in VALUES and e['value'] in VALUES[e['type']])
        public_text(e['value'])
    c = packet['candidates']
    need(type(c) is dict and set(c) == {'playbooks', 'similar_cases', 'research'})
    need(type(c['playbooks']) is list and len(c['playbooks']) <= 5)
    need(all(type(p) is str and p in PLAYBOOKS for p in c['playbooks']))
    need(len(set(c['playbooks'])) == len(c['playbooks']))
    for key, prefix in (('similar_cases', 'c'), ('research', 'r')):
        need(type(c[key]) is list and len(c[key]) <= 10)
        need(c[key] == [prefix+str(i+1) for i in range(len(c[key]))])
    return packet


def build(case, answer, now, *, decision, versions):
    """Project already-held evidence. No private text is copied into public fields.

    Return (public packet, Pi-only alias map). Caller keeps the map private and
    freezes before any later label. An unknown interlock is never permission.
    """
    need(decision == 'ALLOW' and type(now) in (int, float) and math.isfinite(now) and now >= 0)
    need(type(case) is dict and type(answer) is dict and type(versions) is dict)
    # Candidate context is NOT a covert copy of T0's chosen/ranked answer.
    # Every packet gets the same sorted public library. Symptoms come from the
    # case's observed problem class, never from a lower-tier conclusion.
    keys = case.get('problems') or []
    need(type(keys) is list and all(type(k) is str for k in keys))
    stopped = any(k.startswith('APP:') and k.endswith((':STOPPED', ':STOPPED_BOOT_OFF')) for k in keys)
    login = any(k.startswith('REPAIRS:') and ':config_entry_reauth' in k for k in keys)
    symptom = 'component_stopped' if stopped else 'login_needed' if login else 'unknown'
    private = {'evidence': {}, 'similar_cases': {}, 'research': {}}
    # Generic classification only; never parse a device name out of a problem key.
    ev = [{'id': 'e1', 'type': 'status', 'value': 'degraded'}]
    private['evidence']['e1'] = 'case:'+str(case['id'])
    if stopped:
        # Case keys retain historical problems; they are not current readings.
        ev.append({'id': 'e2', 'type': 'component_state', 'value': 'unknown'})
        private['evidence']['e2'] = 'problem-class:current-state-not-measured'
    if any(k.startswith('APP:') and k.endswith(':STOPPED_BOOT_OFF') for k in keys):
        # The legacy producer uses BOOT_OFF for absent boot settings too.
        ev.append({'id': 'e3', 'type': 'boot_mode', 'value': 'unknown'})
        private['evidence']['e3'] = 'problem-class:boot-mode-not-measured'
    similar = answer.get('similar') or []
    need(type(similar) is list)
    for item in similar[:10]:
        need(type(item) is dict and type(item.get('case')) is str)
    for i, cid in enumerate(sorted(set(item['case'] for item in similar[:10]))):
        private['similar_cases']['c'+str(i+1)] = cid
    packet = {'packet_id': 'pkt-'+''.join(secrets.choice('ghijklmnopqrstuvwxyz') for _ in range(16)),
              'as_of': datetime.fromtimestamp(now, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
              'products': [{'name': n, 'version': v} for n, v in sorted(versions.items())
                           if n in PRODUCTS and type(v) is str and VERSION.fullmatch(v)],
              'symptom': symptom, 'evidence': ev,
              'candidates': {'playbooks': sorted(PLAYBOOKS), 'similar_cases': list(private['similar_cases']), 'research': []}}
    return validate(packet), private


def baseline(packet, answer=None):
    """Only a public playbook match can make this T0 answer rank; otherwise abstain."""
    validate(packet)
    pbs = list(dict.fromkeys(p for p in (answer or {}).get('playbooks', [])
                            if type(p) is str and p in packet['candidates']['playbooks']))[:5]
    return {'packet_id': packet['packet_id'], 'decision': 'RANK' if pbs else 'NEEDS_ENGINEER',
            'playbooks': pbs, 'similar_cases': [], 'research': [],
            'evidence': [e['id'] for e in packet['evidence']], 'explanation': ''}
