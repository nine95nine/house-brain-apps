"""Findings (Systems AI 0.3.14; design docs/house-brain/A3B_CURIOSITY_MODEL_WATCH_DESIGN_R1_2026-11-15.md §4, owner pop-up
2026-11-15 "Approve and merge").

What the house read this week: the weekly curiosity routine and the AI model watch on the MacBook send findings over
POST /link/v1/findings (link.validate_finding). They are untrusted, not checked, reading material for the owner.

- Shown from Systems AI's own store (the kv table of systems.sqlite; one transaction per write): the newest 50, for
  30 days. 0.3.43: older ones, and one replaced by a newer finding with the same id (the same role and week), are
  copied into the append-only history, read back, and only then leave the list. When they cannot be copied nothing
  leaves the list and the owner is told; a new finding is then refused (and counted) before the list outgrows the store.
- Applied on the runtime thread only. A finding that was queued when the kill switch held Systems AI is dropped and
  counted, never kept.
- A finding never opens or changes a case, never feeds an investigation, a hypothesis, a playbook match or a
  suggestion, and never reaches O&M, Maintenance or the Deployer: this module is read only by the page's /status.
  Nothing here reads, requests or acts.
"""
from . import link
from .archive import History

KEY = 'findings:state'
KEEP = 50
KEEP_DAYS = 30
NOTE = ('Untrusted, not checked: public pages the house read this week, for you to read. A finding never opens a '
        'case, never becomes a hypothesis or a suggestion, and never triggers a download, an install or any action.')


def source_line(items):
    """The 0.3.8 counting: one page is one source, one site alone is never corroboration."""
    sources, sites, dupes = link.independence(items)
    note = ', one site only, not corroborated' if sites == 1 else ''
    dup = f', {dupes} repeat(s) counted once' if dupes else ''
    return f'{sources} source(s) on {sites} site(s){note}{dup}'


class Findings:
    STATE_KEY = KEY

    def __init__(self, store):
        self.store = store
        self.history = History(store, 'findings')
        # 'dropped' counts what versions before 0.3.43 really dropped; since then rows are 'archived'.
        self.state = store.get(KEY) or {'items': {}, 'dropped': 0, 'replaced': 0, 'dropped_held': 0}

    def _save(self):
        self.store.put(KEY, self.state)

    def add(self, found, now):
        """Validated findings (link.validate_finding) into the store; the same id replaces the earlier one."""
        self.state = self._stage(found, now)
        self._save()
        self.prune(now)

    def stage_link_finding(self, finding, now):
        return self._stage([finding], now)

    def stage_held(self):
        return {**self.state, 'dropped_held': self.state['dropped_held'] + 1}

    def _stage(self, found, now):
        state = {**self.state, 'items': dict(self.state['items'])}
        items = state['items']
        for f in found:
            if not self.history.room(state):
                state['refused_full'] = state.get('refused_full', 0) + 1
                continue
            old = items.get(f['id'])
            if old is not None:
                state['replaced'] += 1
                if {**old, 'at': None} != {**f, 'at': None}:
                    state['superseded'] = state.get('superseded', []) + [old]      # archived by the next prune()
            items[f['id']] = {**f, 'at': now}
        return state

    def drop_held(self, found):
        """Queued while the kill switch held Systems AI: counted, never kept."""
        self.state['dropped_held'] += len(found)
        self._save()

    def put_right(self, fix):
        """0.3.43: what was noted on a wrong clock (archive.Fix)."""
        for f in list(self.state['items'].values()) + self.state.get('superseded', []):
            fix.row(f, 'at')
        self._save()

    def prune(self, now):
        """Archive first, then shorten the list: older than 30 days, beyond the newest 50, and replaced findings."""
        items = dict(self.state['items'])
        gone = list(self.state.get('superseded', []))
        old = [k for k, f in items.items() if now - f['at'] > KEEP_DAYS * 86400]
        gone += [items.pop(k) for k in old]
        extra = sorted(items, key=lambda k: (items[k]['at'], k))[:max(0, len(items) - KEEP)]
        gone += [items.pop(k) for k in extra]
        if not gone:
            return
        state = {**self.state, 'items': items, 'superseded': [], 'archived': self.state.get('archived', 0) + len(gone)}
        if self.history.seal(KEY, state, [(f['id'], f['at'], f) for f in gone], now):
            self.state = state

    def report(self, now):
        rows = sorted(self.state['items'].values(), key=lambda f: (-f['at'], f['id']))
        out = [{'id': f['id'], 'role': f['role'], 'kind': f['kind'], 'question': f['question'], 'status': f['status'],
                'items': f['items'], 'not_checked': f['not_checked'], 'at': f['at'],
                'sources': source_line(f['items'])} for f in rows]
        return {'items': out, 'kept': len(out), 'keep': KEEP, 'keep_days': KEEP_DAYS,
                'dropped': self.state['dropped'], 'replaced': self.state['replaced'],
                'archive': self.history.report(), 'archived': self.state.get('archived', 0), 'refused_full': self.state.get('refused_full', 0),
                'dropped_held': self.state['dropped_held'], 'per_day_cap': link.FINDINGS_PER_DAY,
                'untrusted': True, 'checked': False, 'authority': 'NO_EXECUTION_AUTHORITY', 'note': NOTE}
