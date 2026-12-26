"""Version-bound, untrusted research metadata. Mirrored byte-exact in Systems AI.

Mutual TLS authenticates the upstream peer, not the publisher or the claim.
Existing HMAC case responses authenticate downstream references. Nothing here
permits execution, declares a fix verified, fetches a URL or loads a credential.
"""
import copy
import hashlib
import ipaddress
import json
import re
import urllib.parse

PROTOCOL = 'house_brain_research_evidence.v1'
SUMMARY = 'house_brain_research_evidence_summary.v1'
AUTHORITY = 'NO_EXECUTION_AUTHORITY'
TTL = 30 * 86400
SCOPE_AGE = 900
MAX_SOURCES = 8
MAX_WIRE = 64 * 1024
HASH = re.compile(r'[a-f0-9]{64}\Z')
SLUG = re.compile(r'[a-z0-9][a-z0-9_-]{0,127}\Z')
VERSION = re.compile(r'[0-9][A-Za-z0-9_.+-]{0,63}\Z')
TOKEN = re.compile(r'[A-Za-z0-9:_.-]{0,64}\Z')
SOURCE_FIELDS = {'source', 'status', 'code', 'requested_url', 'final_url', 'content_sha256', 'fetched_at'}
SECRET = re.compile(r'gh[pousr]_|github_pat_|sk-[A-Za-z0-9]|xox[baprs]-|AKIA[A-Z0-9]{12}|password=|bearer|api[_-]?key=|secret=', re.I)


def wire(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=True, sort_keys=True, separators=(',', ':')).encode('ascii')


def digest(value):
    return hashlib.sha256(wire(value)).hexdigest()


def number(value):
    return type(value) in (int, float) and 0 <= value <= 253402300799


def need(condition):
    if not condition:
        raise ValueError('research evidence invalid')


def scope(value):
    if value is None:
        return None
    need(type(value) is dict and set(value) == {'component', 'version'})
    need(type(value['component']) is str and bool(SLUG.fullmatch(value['component'])))
    need(type(value['version']) is str and bool(VERSION.fullmatch(value['version'])))
    return dict(value)


def observed_scope(problems, apps, observed_at, now):
    """Exactly one observed slug; never a display-name, guessed version or freshened timestamp."""
    if (not number(now) or not number(observed_at) or not 0 <= now - observed_at <= SCOPE_AGE
            or type(apps) is not dict or type(problems) is not list):
        return None
    targets = {p.split(':', 2)[1] for p in problems if type(p) is str and p.startswith('APP:') and p.count(':') >= 2}
    if len(targets) != 1:
        return None
    slug = next(iter(targets))
    row = apps.get(slug)
    if not isinstance(row, dict) or row.get('state') == 'UNREADABLE':
        return None
    version, running = row.get('version'), row.get('running_version')
    if running is not None and running != version:
        return None
    try:
        return scope({'component': slug, 'version': version})
    except ValueError:
        return None


def request_scope(question, secure, now):
    """Only a configured authenticated link can supply context, not a JSON 'secure' claim."""
    if not secure or question.get('evidence_protocol') != PROTOCOL:
        return None
    context = question.get('product_context')
    if context is None:
        return None
    if type(context) is not dict or set(context) != {'component', 'version', 'observed_at'}:
        return None
    try:
        scope({k: context[k] for k in ('component', 'version')})
    except ValueError:
        return None
    return observed_scope(question.get('problems'),
                          {context['component']: {'version': context['version']}}, context['observed_at'], now)


def public_url(value):
    if value is None:
        return None
    need(type(value) is str and 0 < len(value) <= 2048 and value.isascii())
    need(not SECRET.search(value))
    need(not any(ord(c) < 33 or c in '\\"<>' for c in value))
    parsed = urllib.parse.urlsplit(value)
    need(parsed.scheme == 'https' and parsed.hostname and parsed.username is None and parsed.password is None)
    need(parsed.port in (None, 443) and '.' in parsed.hostname)
    host = parsed.hostname.rstrip('.').lower()
    need(not host.endswith(('.local', '.localhost', '.localdomain', '.internal', '.home', '.lan',
                            '.test', '.invalid', '.example', '.onion')))
    need(bool(re.fullmatch(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}', host)))
    try:
        ipaddress.ip_address(parsed.hostname)
    except ValueError:
        return value
    raise ValueError('research evidence invalid')


def validate(value):
    need(type(value) is dict and set(value) == {'schema', 'scope', 'made_at', 'expires_at', 'sources', 'flags',
                                              'untrusted', 'authority'})
    need(value['schema'] == PROTOCOL and value['untrusted'] is True and value['authority'] == AUTHORITY)
    scope(value['scope'])
    need(number(value['made_at']) and number(value['expires_at'])
         and value['made_at'] < value['expires_at'] <= value['made_at'] + TTL)
    need(type(value['flags']) is list and len(value['flags']) <= 1
         and all(x == 'INSTRUCTION_LIKE_TEXT' for x in value['flags']))
    need(type(value['sources']) is list and len(value['sources']) <= MAX_SOURCES)
    seen = set()
    for row in value['sources']:
        need(type(row) is dict and set(row) == SOURCE_FIELDS)
        need(type(row['source']) is str and 0 < len(row['source']) <= 40 and TOKEN.fullmatch(row['source']))
        need(row['status'] in ('OK', 'FAILED', 'SKIPPED'))
        need(row['code'] is None or type(row['code']) is str and TOKEN.fullmatch(row['code']))
        public_url(row['requested_url']); public_url(row['final_url'])
        need(row['content_sha256'] is None or type(row['content_sha256']) is str and HASH.fullmatch(row['content_sha256']))
        need(row['fetched_at'] is None or number(row['fetched_at']) and row['fetched_at'] <= value['made_at'])
        key = row['source'], row['requested_url']
        need(key not in seen); seen.add(key)
    need(not SECRET.search(wire(value).decode('ascii')))
    return copy.deepcopy(value)


def build(result, target, now, expires_at, flags=()):
    rows = []
    for row in (result.get('checked') or []) + (result.get('not_checked') or []):
        clean = {k: row.get(k) for k in SOURCE_FIELDS}
        for key in ('requested_url', 'final_url'):
            try:
                clean[key] = public_url(clean[key])
            except ValueError:
                clean[key] = None     # local metasearch address stays local; missing locator is explicit
        rows.append(clean)
    return validate({'schema': PROTOCOL, 'scope': target, 'made_at': now, 'expires_at': min(now + TTL, expires_at),
                     'sources': rows, 'flags': list(flags), 'untrusted': True, 'authority': AUTHORITY})


def compact(value):
    full = validate(value)
    semantic = {'scope': full['scope'], 'flags': full['flags'],
                'sources': sorted([{k: r[k] for k in SOURCE_FIELDS if k != 'fetched_at'} for r in full['sources']],
                                  key=lambda r: (r['source'], r['requested_url'] or '', r['status']))}
    sources = []
    for row in full['sources'][:3]:
        url = row['final_url']
        sources.append({'source': row['source'], 'status': row['status'], 'content_sha256': row['content_sha256'],
                        'final_url': url if url is not None and len(url) <= 500 else None,
                        'final_url_sha256': hashlib.sha256(url.encode()).hexdigest() if url else None})
    return {'schema': SUMMARY, 'digest': digest(semantic), 'record_sha256': digest(full), 'scope': full['scope'],
            'made_at': full['made_at'], 'expires_at': full['expires_at'], 'source_count': len(full['sources']),
            'sources': sources, 'omitted_sources': len(full['sources']) - len(sources), 'flags': full['flags'],
            'untrusted': True, 'authority': AUTHORITY}


def assess(summary, current_scope, now):
    if (not isinstance(summary, dict) or summary.get('schema') != SUMMARY or summary.get('untrusted') is not True
            or summary.get('authority') != AUTHORITY or not number(now)
            or not number(summary.get('made_at')) or not number(summary.get('expires_at'))):
        return 'UNVERIFIED_SCOPE'
    if now < summary['made_at']:
        return 'FUTURE'
    if now >= summary['expires_at']:
        return 'EXPIRED'
    if summary.get('flags'):
        return 'REVIEW_REQUIRED'
    if summary.get('scope') is None:
        return 'UNVERIFIED_SCOPE'
    if current_scope is None:
        return 'CONTEXT_UNAVAILABLE'
    if summary['scope'] != current_scope:
        return 'VERSION_CHANGED'
    return 'CURRENT'


def filter_answer(answer, summary, current_scope, now):
    """Render without mutating retained evidence; also used at signed O&M read time."""
    if not isinstance(summary, dict) or summary.get('schema') != SUMMARY:
        return answer
    state = assess(summary, current_scope, now)
    out = {**answer, 'research_evidence': {**summary, 'assessment': state}}
    if state not in ('CURRENT', 'UNVERIFIED_SCOPE'):
        out['hypotheses'] = [h for h in answer.get('hypotheses') or []
                             if not (h.get('kind') == 'RESEARCH' and str(h.get('fact', '')).startswith('research_evidence:'))]
        explaining = [h for h in out['hypotheses'] if h.get('explains', True)]
        out['abstained'] = not explaining
        out['confidence'] = explaining[0]['kind'] if explaining else 'NEEDS_ENGINEER'
    return out
