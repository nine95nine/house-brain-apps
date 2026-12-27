"""Exact App entrypoint. SIGTERM stops cleanly; there is no action of any kind to undo."""
import argparse
import json
import os
from pathlib import Path
import resource
import signal
from threading import Event, Thread
import time

from .archive import day_csv, day_json
from .health import build, digest, proposals
from . import host_clock
from .interlock import safety_interlock
from .investigations import stall_threshold
from . import radar  # noqa: F401 - 0.2.1: the World Change Radar runs only inside Runtime.step, behind gate()
from . import specialists  # noqa: F401 - 0.3.13 (A4): specialist questions run only inside Runtime.finish, never while held
from . import family_quality  # noqa: F401 - 0.3.33 (B1): the family roster runs only inside Runtime.step, behind gate()
from .runtime import Runtime
from . import __version__
from .transport import Client, PublicClient
from .web import Server
from . import link, link_tls
from . import onm_link
from .readings import parse_ids as readings_parse_ids
from .interlock import ENTITY as KILL_ENTITY


def gate(states, now):
    """Kill-switch interlock (#56): every Systems AI cycle is ADVISORY work. Returns None to run, or the
    safety_interlock blocking reason to hold (FULL_STOP, or a missing/stale/unknown switch)."""
    decision = safety_interlock(states, 'ADVISORY', now)
    return None if decision == 'ALLOW' else decision


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--options', default='/data/options.json')
    parser.add_argument('--data', default='/data')
    args = parser.parse_args()
    options = json.loads(Path(args.options).read_text())
    if options.get('mode', 'SHADOW') != 'SHADOW':
        raise SystemExit('MODE_NOT_SUPPORTED: Systems AI runs in SHADOW only')
    # Development containment, not a measured production headroom claim.
    resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024))
    try:
        client = Client(os.environ.get('SUPERVISOR_TOKEN'))
    except ValueError:
        raise SystemExit('HA_API_TOKEN_REQUIRED: Supervisor did not provide the API token')
    runtime = Runtime(args.data, client, gate, PublicClient(__version__))
    # 0.3.4 (W26-C6): reviews without progress before an investigation reads STALLED; 2..10, anything else is 3.
    runtime.investigations.stall_reviews = stall_threshold(options.get('stall_reviews'))
    # B1: family_quality (default true); false stops new roster samples, rows and copies (existing rows stay).
    runtime.family.enabled = options.get('family_quality', True) is not False
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    server = Server(lambda: {**runtime.status, 'safety_interlock': runtime.hold or 'ALLOW'}, lambda: build(runtime, time.time()),
                    lambda: digest(runtime, time.time()), lambda: proposals(runtime, time.time()),
                    lambda day: day_csv(runtime.store.path, day),
                    archive_json=lambda day: day_json(runtime.store.path, day),
                    family_json=lambda day: runtime.family.day_doc(day))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    # 0.3.5 House link: only when the owner set both link_key and link_peer (design MACBOOK_HOUSE_LINK_R1).
    linked = link.configured(options)
    link_server = None
    research_enabled = True
    tls = None
    # 0.3.15 (A6.1): the O&M investigator's two signed routes, only when the owner also set onm_key.
    onm_key = onm_link.configured(options, linked)
    if onm_key:
        runtime.onm.enable(onm_key)
    if linked:
        try:
            tls = link_tls.configure(Path(args.data) / 'link-tls', required=runtime.store.get('link:tls_required', False))
            if tls is not None:
                runtime.store.put('link:tls_required', True)
        except (OSError, ValueError):
            runtime.link_transport = 'CREDENTIALS_INVALID'
            research_enabled = False
            tls = None
    if linked and research_enabled:
        runtime.link_transport = 'MUTUAL_TLS' if tls is not None else 'LEGACY'
        runtime.enable_link_receipts(require_secure=tls is not None)
        runtime.link_enabled = True               # 0.3.43: readings and the registry read only while the link is on
    if linked and (research_enabled or onm_key):
        link_server = link.LinkServer(
            linked[0], linked[1],
            state=lambda: link.state_view(runtime.status, runtime.states, KILL_ENTITY),
            questions=lambda: link.questions_view(runtime.status, runtime.cases.state['cases'], secure=tls is not None),
            health=lambda: build(runtime, time.time()), held=lambda: runtime.link_held(time.time()),
            inbox=runtime.inbox, day=lambda: time.strftime('%Y-%m-%d', time.gmtime()),
            readings=lambda ids: runtime.readings.view(time.time(), ids), parse_ids=readings_parse_ids,
            findings=runtime.finding_inbox, finding_day=link.phoenix_day,      # 0.3.14 (A3b) POST /link/v1/findings
            onm_key=onm_key, onm=runtime.desk.submit if onm_key else None, receipts=runtime.receipts, tls=tls,
            research_enabled=research_enabled, watch=runtime.link_watch)
        Thread(target=link_server.run, daemon=True).start()
    boot = host_clock.boot()
    try:
        while not stop.is_set():
            runtime.host = (boot, host_clock.is_set())       # 0.3.44: asked before the time is read, never after
            runtime.step(time.time(), time.monotonic())
            stop.wait(1)
    finally:
        server.stop()
        if link_server is not None:
            link_server.stop()
        runtime.close()


if __name__ == '__main__':
    main()
