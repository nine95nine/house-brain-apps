"""Durable House Link admission and single-writer receipt application."""

from contextlib import closing
from hashlib import sha256
import hmac
import math
import sqlite3
import time

from . import link
from .archive import DayRecords
from .store import encode

# Terminal records remain in the app-owned store for retry and replay detection.
# At capacity the link fails closed. It never evicts acknowledged evidence.
# Compaction keeps the identity, status and daily count in link_receipt_terminal, and the whole stored
# message in the append-only day_records archive (namespace link_receipt), in the same transaction as the
# move: data retention standard, owner decision 2026-11-15 (never delete records).
# The archive shares the App's 128 MB database with every other record, so its message bytes have their own
# budget, the same as the active table's. When it is full, compaction stops, the active table fills and
# admission refuses with 429 (RECEIPT_STORE_FULL): it stops instead of deleting, and capacity() shows it.
ARCHIVE_NAMESPACE = 'link_receipt'
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_RECORDS = 8192
MAX_BYTES = 16 * 1024 * 1024
MAX_DRAIN = 20
MAX_TERMINAL = 256_201
TERMINAL = ('APPLIED', 'REJECTED')
MAX_AGE = 24 * 3600
_LIMITS = {
    'answer': (link.ANSWERS_PER_DAY, link.MAX_PENDING),
    'finding': (link.FINDINGS_PER_DAY, link.FINDINGS_PER_DAY),
}


def _digest(route, payload):
    return sha256((route + '\0' + payload).encode('utf-8')).hexdigest()


def _integrity(identity, admitted, day):
    return sha256(encode([identity, admitted, day]).encode('ascii')).hexdigest()


def _terminal_integrity(identity, route, day, status, reason, completed):
    return sha256(encode([identity, route, day, status, reason, completed]).encode()).digest()


class Receipts:
    def __init__(self, store, require_secure=False):
        self.store = store
        self.archive = DayRecords(store)
        self.require_secure = require_secure
        self.max_pages = store.db.execute('PRAGMA max_page_count').fetchone()[0]
        self.db_uri = store.path.resolve().as_uri() + '?mode=rw'
        store.db.execute('PRAGMA synchronous=EXTRA')
        store.db.executescript("""
            CREATE TABLE IF NOT EXISTS link_receipts (
                id TEXT PRIMARY KEY, route TEXT NOT NULL, admitted REAL NOT NULL,
                day TEXT NOT NULL, doc TEXT NOT NULL, size INTEGER NOT NULL, integrity TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'PENDING',
                reason TEXT, completed REAL);
            CREATE INDEX IF NOT EXISTS link_receipts_pending ON link_receipts(status);
            CREATE INDEX IF NOT EXISTS link_receipts_day ON link_receipts(route, day);
            CREATE TABLE IF NOT EXISTS link_receipt_terminal (
                id BLOB PRIMARY KEY CHECK(length(id)=32), route TEXT NOT NULL, day TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('APPLIED','REJECTED')), reason TEXT,
                completed REAL NOT NULL, integrity BLOB NOT NULL CHECK(length(integrity)=32)
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS link_receipt_terminal_daily (
                route TEXT NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL,
                total INTEGER NOT NULL CHECK(total > 0), PRIMARY KEY(route, day, status)
            ) WITHOUT ROWID;
            CREATE TRIGGER IF NOT EXISTS link_receipt_terminal_count
            AFTER INSERT ON link_receipt_terminal BEGIN
                INSERT INTO link_receipt_terminal_daily(route, day, status, total)
                VALUES(NEW.route, NEW.day, NEW.status, 1)
                ON CONFLICT(route, day, status) DO UPDATE SET total=total+1;
            END;
        """)

    def admit(self, route, validated, day, now=None, *, secure=False, revision=None):
        """Transaction on an HTTP worker's own connection. Return only after commit."""
        day_limit, pending_limit = _LIMITS[route]
        admitted = time.time() if now is None else float(now)
        if self.require_secure and not secure:
            raise link.LinkError('TRANSPORT_UPGRADE_REQUIRED')
        if 'research_evidence' in validated and not secure:
            raise link.LinkError('TRANSPORT_UPGRADE_REQUIRED')
        payload = encode({'revision': revision, 'payload': validated} if secure else validated)
        identity = _digest(route, payload)
        with closing(sqlite3.connect(self.db_uri, uri=True, timeout=1)) as db, db:
            db.execute('PRAGMA synchronous=EXTRA')
            db.execute(f'PRAGMA max_page_count={self.max_pages}')
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT doc, status FROM link_receipts WHERE id=?', (identity,)).fetchone()
            if row is not None:
                if row[0] != payload or row[1] not in ('PENDING', 'APPLIED', 'REJECTED'):
                    raise link.LinkError('RECEIPT_INTEGRITY_FAILED')
                return {'receipt_id': identity, 'receipt_status': row[1], 'duplicate': True}
            old = db.execute(
                'SELECT route, day, status, reason, completed, integrity FROM link_receipt_terminal WHERE id=?',
                (bytes.fromhex(identity),)).fetchone()
            if old is not None:
                old_route, _, status, _, _, checksum = old
                if (old_route != route or status not in TERMINAL or not isinstance(checksum, bytes)
                        or not hmac.compare_digest(checksum, _terminal_integrity(identity, *old[:-1]))):
                    raise link.LinkError('RECEIPT_INTEGRITY_FAILED')
                return {'receipt_id': identity, 'receipt_status': status, 'duplicate': True}
            recent, pending = db.execute(
                "SELECT COUNT(CASE WHEN day=? THEN 1 END), COUNT(CASE WHEN status='PENDING' THEN 1 END) "
                "FROM link_receipts WHERE route=? AND (day=? OR status='PENDING')",
                (day, route, day)).fetchone()
            recent += db.execute('SELECT COALESCE(SUM(total), 0) FROM link_receipt_terminal_daily'
                                 ' WHERE route=? AND day=?',
                                 (route, day)).fetchone()[0]
            if recent >= day_limit:
                raise link.LinkError(route.upper() + '_DAILY_CAP')
            if pending >= pending_limit:
                raise link.LinkError(route.upper() + '_QUEUE_FULL')
            count, used = db.execute('SELECT COUNT(*), COALESCE(SUM(size), 0) FROM link_receipts').fetchone()
            if count >= MAX_RECORDS or used + len(payload) > MAX_BYTES:
                raise link.LinkError('RECEIPT_STORE_FULL')
            db.execute('INSERT INTO link_receipts(id, route, admitted, day, doc, size, integrity) VALUES (?,?,?,?,?,?,?)',
                       (identity, route, admitted, day, payload, len(payload), _integrity(identity, admitted, day)))
        return {'receipt_id': identity, 'receipt_status': 'PENDING', 'duplicate': False}

    def drain(self, now, held, investigations, findings, cases):
        """Validate stored bytes, then commit each effect and its terminal receipt together."""
        db = self.store.db
        limit = sum(pending for _, pending in _LIMITS.values()) if held else MAX_DRAIN
        rows = db.execute(
            "SELECT id, route, admitted, day, doc, integrity FROM link_receipts"
            " WHERE status='PENDING' ORDER BY rowid LIMIT ?", (limit,)).fetchall()
        for identity, route, admitted, day, encoded, integrity in rows:
            target, staged = None, None
            try:
                payload, secure, revision = _verified_payload(identity, route, encoded)
                if (not isinstance(admitted, (float, int)) or not math.isfinite(admitted)
                        or not hmac.compare_digest(integrity, _integrity(identity, admitted, day))):
                    raise ValueError('bad admission time')
            except (ValueError, TypeError, KeyError, RecursionError):
                reason = 'CORRUPT'
            else:
                if held:
                    reason = 'HELD'
                    if route == 'finding':
                        target, staged = findings, findings.stage_held()
                elif self.require_secure and not secure:
                    reason = 'TRANSPORT_UPGRADE_REQUIRED'
                elif not 0 <= now - admitted <= MAX_AGE:
                    reason = 'EXPIRED'
                elif route == 'finding':
                    reason = None
                    target, staged = findings, findings.stage_link_finding(payload, now)
                else:
                    target = investigations
                    staged = investigations.stage_link_research(payload, now, cases, revision=revision)
                    reason = None if staged is not None else ('QUESTION_STALE' if secure else 'TASK_NOT_OPEN')
            with db:
                changed = db.execute(
                    'UPDATE link_receipts SET status=?, reason=?, completed=? WHERE id=? AND status=?',
                    ('APPLIED' if reason is None else 'REJECTED', reason, now, identity, 'PENDING')).rowcount
                if changed and staged is not None:
                    self._write_state(target.STATE_KEY, staged)
            if changed and staged is not None:
                target.state = staged

    def compact_terminal(self):
        """Move one bounded terminal batch, keeping IDs and daily quota history."""
        db = self.store.db
        with db:
            db.execute('BEGIN IMMEDIATE')
            archive_size = db.execute(
                'SELECT COALESCE(SUM(total), 0) FROM link_receipt_terminal_daily').fetchone()[0]
            room = max(0, MAX_TERMINAL - archive_size)
            rows = db.execute(
                "SELECT id, route, day, status, reason, completed, admitted, doc, integrity FROM link_receipts "
                "WHERE status IN ('APPLIED', 'REJECTED') AND completed IS NOT NULL "
                "ORDER BY rowid LIMIT ?", (min(room, MAX_DRAIN),)).fetchall()
            used = self._archived_bytes(db)
            moved = 0
            for identity, route, day, status, reason, completed, admitted, doc, integrity in rows:
                terminal = (route, day, status, reason, completed)
                kept = encode({'id': identity, 'route': route, 'day': day, 'admitted': admitted, 'status': status,
                               'reason': reason, 'completed': completed, 'integrity': integrity, 'doc': doc})
                if used + len(kept) > MAX_ARCHIVE_BYTES:
                    break
                used += len(kept)
                moved += 1
                # Verified copy first (append re-reads it); a conflict aborts the whole batch.
                self.archive.append(ARCHIVE_NAMESPACE, identity, day, kept, sha256(kept.encode()).hexdigest())
                db.execute('INSERT INTO link_receipt_terminal VALUES (?,?,?,?,?,?,?)',
                           (bytes.fromhex(identity), *terminal, _terminal_integrity(identity, *terminal)))
                db.execute('DELETE FROM link_receipts WHERE id=?', (identity,))
        return moved

    @staticmethod
    def _archived_bytes(db):
        return db.execute('SELECT COALESCE(SUM(length(payload)), 0) FROM day_records WHERE namespace=?',
                          (ARCHIVE_NAMESPACE,)).fetchone()[0]

    def _write_state(self, key, value):
        # Preserve Store.put's KV size bound and defer commit to the receipt transaction.
        payload = encode(value)
        if len(payload) > 2_000_000:
            raise ValueError('STATE_TOO_LARGE')
        self.store.db.execute('INSERT OR REPLACE INTO kv VALUES (?,?)', (key, payload))

    def capacity(self):
        db = self.store.db
        return {
            'archive_rows': db.execute('SELECT COALESCE(SUM(total), 0) FROM link_receipt_terminal_daily').fetchone()[0],
            'archive_limit': MAX_TERMINAL,
            'archived_messages': db.execute('SELECT COUNT(*) FROM day_records WHERE namespace=?',
                                            (ARCHIVE_NAMESPACE,)).fetchone()[0],
            'archived_bytes': self._archived_bytes(db),
            'active_records': db.execute('SELECT COUNT(*) FROM link_receipts').fetchone()[0],
            'active_record_limit': MAX_RECORDS,
            'active_bytes': db.execute('SELECT COALESCE(SUM(size), 0) FROM link_receipts').fetchone()[0],
            'active_byte_limit': MAX_BYTES,
            'archive_byte_limit': MAX_ARCHIVE_BYTES,
            'database_pages': db.execute('PRAGMA page_count').fetchone()[0],
            'database_free_pages': db.execute('PRAGMA freelist_count').fetchone()[0],
            'database_page_limit': self.max_pages,
        }

    def report(self):
        return {
            status.lower(): count for status, count in self.store.db.execute(
                'SELECT status, SUM(total) FROM ('
                'SELECT status, COUNT(*) AS total FROM link_receipts GROUP BY status UNION ALL '
                'SELECT status, total FROM link_receipt_terminal_daily'
                ') GROUP BY status')
            if status in ('PENDING', 'APPLIED', 'REJECTED')
        }


def _verified_payload(identity, route, encoded):
    if route not in _LIMITS or not hmac.compare_digest(identity, _digest(route, encoded)):
        raise ValueError('bad receipt digest')
    doc = link.parse_answer(encoded.encode('utf-8'))
    secure = isinstance(doc, dict) and doc.keys() == {'revision', 'payload'}
    revision = None
    if secure:
        revision, doc = doc['revision'], doc['payload']
        if route == 'answer':
            if not isinstance(revision, str) or not link.RE_REVISION.fullmatch(revision):
                raise ValueError('bad receipt revision')
        elif revision is not None:
            raise ValueError('unexpected receipt revision')
    # Rebuild the wire fields stripped at admission and run the same schema again.
    if not isinstance(doc, dict) or doc.get('untrusted') is not True:
        raise ValueError('bad receipt document')
    wire = {**doc, 'permission': 'READ_RESEARCH_ONLY'}
    del wire['untrusted']
    wire['items'] = [{**item, 'untrusted': True} for item in wire['items']]
    if route == 'answer':
        wire['schema'] = link.RESULT_SCHEMA
        validated = link.validate(wire)
    else:
        wire['schema'] = link.FINDING_SCHEMA
        validated = link.validate_finding(wire)
    stored = {'revision': revision, 'payload': validated} if secure else validated
    if encode(stored) != encoded:
        raise ValueError('bad receipt shape')
    return validated, secure, revision
