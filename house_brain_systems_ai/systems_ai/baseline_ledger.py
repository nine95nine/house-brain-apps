"""B0 prospective T0 answers; private, additive, no model/export/label endpoint.

The existing case lifecycle does NOT independently identify a correct playbook.
These frozen baselines remain UNSCORED until a separately qualified outcome lane.
No case or repair state is changed by this ledger.
"""
from datetime import datetime, timezone
import json
import sqlite3

from .archive import DayRecords
from . import investigation_packet as packet

KEEP = 400
NAMESPACE = 'onm-baseline-v1'
ACTIVE = ('WORKING', 'ANSWERED', 'NEEDS_ENGINEER', 'STALLED')


class Baselines:
    def __init__(self, store, version):
        self.store, self.db, self.version = store, store.db, version
        self.archive = DayRecords(store)
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS onm_baselines (
            identity TEXT PRIMARY KEY, at REAL NOT NULL, payload TEXT NOT NULL, sha256 TEXT NOT NULL);
          CREATE TRIGGER IF NOT EXISTS onm_baselines_no_update BEFORE UPDATE ON onm_baselines
            BEGIN SELECT RAISE(ABORT,'FROZEN_ANSWER_IMMUTABLE'); END;
          CREATE TRIGGER IF NOT EXISTS onm_baselines_archive_first BEFORE DELETE ON onm_baselines
            WHEN NOT EXISTS (SELECT 1 FROM day_records WHERE namespace='onm-baseline-v1'
                             AND identity=OLD.identity AND payload=OLD.payload AND sha256=OLD.sha256)
            BEGIN SELECT RAISE(ABORT,'FROZEN_ANSWER_NOT_ARCHIVED'); END;''')
        self.last_error = None

    def read(self, identity):
        row = self.db.execute('SELECT payload,sha256 FROM onm_baselines WHERE identity=?', (identity,)).fetchone()
        if row is None:
            row = self.archive.read(NAMESPACE, identity)
        if row is None:
            return None
        value = json.loads(row[0])
        if packet.digest(value) != row[1]:
            raise ValueError('FROZEN_ANSWER_DIGEST_MISMATCH')
        return value

    def freeze(self, identity, value, *, decision):
        if decision != 'ALLOW':
            raise ValueError('FROZEN_ANSWER_HELD')
        payload, digest = packet.wire(value), packet.digest(value)
        old = self.read(identity)
        if old is not None:
            if packet.wire(old) != payload:
                raise ValueError('FROZEN_ANSWER_CONFLICT')
            return False
        # A failure anywhere rolls back both archive and eviction. The old row
        # remains and the new answer is not admitted. No delete-to-make-room.
        with self.db:
            self.db.execute('INSERT INTO onm_baselines VALUES (?,?,?,?)',
                            (identity, value['frozen_at'], payload, digest))
            excess = max(0, self.db.execute('SELECT count(*) FROM onm_baselines').fetchone()[0] - KEEP)
            rows = self.db.execute('SELECT identity,at,payload,sha256 FROM onm_baselines ORDER BY at,identity LIMIT ?',
                                   (excess,)).fetchall()
            for key, at, raw, sha in rows:
                if packet.digest(json.loads(raw)) != sha:
                    raise ValueError('FROZEN_ANSWER_DIGEST_MISMATCH')
                day = datetime.fromtimestamp(at, timezone.utc).strftime('%Y-%m-%d')
                self.archive.append(NAMESPACE, key, day, raw, sha)
                self.db.execute('DELETE FROM onm_baselines WHERE identity=?', (key,))
        return True

    def update(self, investigations, cases, now, *, decision):
        """One immutable prospective T0 answer per live case, including after restart."""
        self.last_error = None
        if decision != 'ALLOW':
            return self.report(held=True)
        admitted = 0
        for inv in investigations.values():
            if inv.get('status') not in ACTIVE or inv.get('closed_at') is not None or not inv.get('answer'):
                continue
            try:
                cid = inv.get('case')
                if type(cid) is not str or not cid:
                    raise ValueError('FROZEN_ANSWER_HELD')
                case = cases.get(cid)
                if not case or case.get('status') not in ('OPEN', 'ACTION_SUGGESTED'):
                    continue
                if type(case.get('id')) is not str or case['id'] != cid:
                    raise ValueError('FROZEN_ANSWER_HELD')
                key = 'T0:'+cid
                if self.read(key) is not None:
                    continue
                public, private = packet.build(case, inv['answer'], now, decision=decision,
                                               versions={'House Brain Systems AI': self.version})
                value = {'tier': 'T0', 'source_version': self.version, 'profile': NAMESPACE,
                         'case': case['id'], 'case_opened_at': case['opened_at'],
                         'frozen_at': now, 'packet': public, 'private_map': private,
                         'packet_sha256': packet.digest(public), 'answer': packet.baseline(public, inv['answer']),
                         'score': 'UNSCORED'}
                if self.freeze(key, value, decision=decision):
                    admitted += 1
                if admitted >= 100:
                    break
            except (ValueError, TypeError, KeyError, sqlite3.Error, OSError):
                # Fixed text only; a DB/packet exception can contain private data.
                self.last_error = 'BASELINE_RECORD_REFUSED'
                break
        return self.report()

    def report(self, held=False):
        hot = self.db.execute('SELECT count(*) FROM onm_baselines').fetchone()[0]
        archived = self.db.execute('SELECT count(*) FROM day_records WHERE namespace=?', (NAMESPACE,)).fetchone()[0]
        return {'status': self.last_error or 'COLLECTING_BASELINE', 'held': held,
                'hot': hot, 'archived': archived, 'frozen': hot+archived, 'unscored': hot+archived,
                'real_model_trials': 0, 'scoring': 'INDEPENDENT_OUTCOME_REQUIRED',
                'authority': 'NONE', 'external_calls': 0}
