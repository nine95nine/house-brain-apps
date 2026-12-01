"""Secret-looking values in a dashboard config become ``<set>`` (DATA_RETENTION_STANDARD AI-copy rule).

Pure, stdlib only. This file is copied byte-identical into the Deployer as ``hbd/dashboard_redact.py`` (0.3.54
``dashboard_snapshot``), so the Steward export, the Steward ledger and the Deployer snapshot redact, and therefore
hash, exactly alike. ``tests/house_brain_dashboard_steward/test_dashboard_ledger.py`` fails if the copies differ.
Change both files together, never one.

Rules (0.1.3 / 0.3.54, hardened after the independent review of PR #1938, findings R2 and R4):

* **Keys.** A key is secret when, lower-cased with ``-``, ``.`` and spaces read as ``_``, it contains one of
  ``SECRET_SUBSTRINGS`` (``token``, ``password``, ``api_key`` ...), or one of its ``_``-separated words is in
  ``SECRET_WORDS`` (``auth``, ``pin``, ``code``, ``pwd`` ...). Words, not substrings, for the short names: ``author``
  and ``barcode`` stay readable. The **whole value** is replaced (a string, a number, a list or a mapping) unless it
  is empty, a boolean, or an entity id under a key that names entities (``pin_entity``, ``code_entities``): hiding
  one would make a ledger read from the redacted copy under-count references, while a password shaped like
  ``abc.def`` under ``password`` is still replaced.
* **Strings**, everywhere:
  - a query value after a secret name (``?token=``, ``&pwd=``, ``pass=``, ``pin=`` ...), the name starting a word,
    so ``hotkey=F5`` stays;
  - the password in a URL's user part (``rtsp://admin:<set>@cam``);
  - ``Bearer <token>`` and ``Basic <token>``;
  - the id in ``/api/webhook/<id>``.

The rule is deliberately broad: over-redaction is accepted, under-redaction is not. Every replacement is counted.
"""
from __future__ import annotations

import re

SET = "<set>"
SECRET_SUBSTRINGS = ("token", "password", "passwd", "secret", "credential", "bearer", "apikey", "api_key",
                     "accesskey", "access_key", "privatekey", "private_key", "authorization", "authentication",
                     "signature", "session_id", "cookie")
SECRET_WORDS = frozenset({"auth", "pin", "code", "passcode", "pwd", "pass", "key", "sig", "otp", "totp"})
_ENTITY_ID = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")
_ENTITY_KEY = re.compile(r"(?:^|_)entit(?:y|ies)(?:_ids?)?$")
_SECRET_QUERY = re.compile(
    r"(?<![A-Za-z0-9_])((?:access_token|auth_token|token|api_key|apikey|api-key|key|auth|password|passwd|pwd|pass|"
    r"passcode|pin|code|secret|signature|sig|session|sid)=)[^&#\s\"'<>]+", re.I)
_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.-]*://[^/\s:@\"'<>]+:)[^@/\s\"'<>]+(@)", re.I)
_AUTH_SCHEME = re.compile(r"\b((?:Bearer|Basic)\s+)[A-Za-z0-9._~+/=-]{6,}()", re.I)
_WEBHOOK = re.compile(r"(/api/webhook/)[A-Za-z0-9_-]+()")
_STRING_RULES = (_SECRET_QUERY, _USERINFO, _AUTH_SCHEME, _WEBHOOK)


def secret_key(key) -> bool:
    if not isinstance(key, str):
        return False
    k = _norm_key(key)
    return any(s in k for s in SECRET_SUBSTRINGS) or any(w in SECRET_WORDS for w in k.split("_"))


def _norm_key(key: str) -> str:
    return re.sub(r"[-\s.]+", "_", key.strip().lower())


def _keep(key: str, x) -> bool:
    if x is None or isinstance(x, bool) or x in ("", [], {}):
        return True
    # An entity id is kept only under a key that names entities (``pin_entity``, ``code_entities``): a password that
    # happens to look like ``abc.def`` under ``password`` is still replaced (R3 review of this build, finding N1).
    if not _ENTITY_KEY.search(_norm_key(key)):
        return False
    if isinstance(x, str):
        return bool(_ENTITY_ID.match(x))
    if isinstance(x, list):
        return all(isinstance(i, str) and _ENTITY_ID.match(i) for i in x)
    return False


def _sub(rule, text: str) -> tuple[str, int]:
    if rule is _SECRET_QUERY:
        return rule.subn(lambda mt: mt.group(1) + SET, text)
    return rule.subn(lambda mt: mt.group(1) + SET + mt.group(2), text)


def _redact(v, count: list):
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            if secret_key(k) and not _keep(k, x):
                out[k] = SET
                count[0] += 1
            else:
                out[k] = _redact(x, count)
        return out
    if isinstance(v, list):
        return [_redact(x, count) for x in v]
    if isinstance(v, str):
        for rule in _STRING_RULES:
            v, n = _sub(rule, v)
            count[0] += n
        return v
    return v


def redact(config) -> tuple[object, int]:
    """Return ``(redacted copy, number of values replaced)``. The input is never changed."""
    count = [0]
    return _redact(config, count), count[0]
