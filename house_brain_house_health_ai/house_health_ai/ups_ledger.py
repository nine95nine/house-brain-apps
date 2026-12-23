"""The UPS event ledger (0.1.2, MB-FABRIC-153 A1): every natural on-battery event, kept for good.

The App keeps its raw change points for 45 days (series.KEEP_DAYS), and the UPS events are recomputed from them.
Natural power cuts are rare, so without a ledger a measured battery verdict (HEALTHY or WATCH) and the calendar's
"moved earlier" flag would silently go back to LEARNING 45 days after the cut that produced them. The ledger keeps
one compact row per finished event (start, end, minutes, status, start and end charge, load, the UPS's own runtime
estimate at the start) in its own table in the App's SQLite, append only: a row is never deleted. While an event's
raw points are still inside the 45-day window, its row is refreshed from them (a late recorder backfill can add a
reading inside it); once they are gone, the row is kept as it was. An event still ongoing is not written.

Events are matched by their start within MATCH_S, so the live copy and a recorder copy of the same cut are one
row. Pure SQLite on the App's own database; no network.
"""
import json

MATCH_S = 120
FIELDS = ('start', 'end', 'minutes', 'status', 'start_charge', 'end_charge', 'load', 'runtime_estimate_at_start')


class UpsLedger:
    def __init__(self, store):
        self.db = store.db
        self.db.executescript('''
          CREATE TABLE IF NOT EXISTS ups_events (start REAL PRIMARY KEY, row TEXT NOT NULL, kept_at REAL NOT NULL);
        ''')
        self.db.commit()

    def merge(self, events, window_start, now):
        """Write each finished event from the 45-day window into the ledger. Returns how many rows are new."""
        added = 0
        with self.db:
            for event in events:
                if event.get('status') == 'ONGOING' or event.get('end') is None:
                    continue
                row = {k: event.get(k) for k in FIELDS}
                payload = json.dumps(row, allow_nan=False, sort_keys=True, separators=(',', ':'))
                same = self.db.execute('SELECT start FROM ups_events WHERE start BETWEEN ? AND ? ORDER BY start LIMIT 1',
                                       (row['start'] - MATCH_S, row['start'] + MATCH_S)).fetchone()
                if same is None:
                    self.db.execute('INSERT INTO ups_events VALUES (?,?,?)', (row['start'], payload, now))
                    added += 1
                elif row['start'] >= window_start:
                    # Its raw points are all still kept: the freshest reading of the same cut replaces the row's text.
                    self.db.execute('UPDATE ups_events SET row=?, kept_at=? WHERE start=?', (payload, now, same[0]))
        return added

    def events(self):
        """Every kept event, oldest first."""
        return [json.loads(r[0]) for r in self.db.execute('SELECT row FROM ups_events ORDER BY start')]

    def count(self):
        return self.db.execute('SELECT COUNT(*) FROM ups_events').fetchone()[0]
