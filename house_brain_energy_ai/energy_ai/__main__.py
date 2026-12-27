"""Exact app entrypoint; SIGTERM stops without an equipment action."""
import argparse
import json
import os
from pathlib import Path
from queue import Queue, Empty
import signal
from threading import Event, Thread
import time
import resource
from .runtime import Runtime
from .transport import HAClient
from .web import Ingress
from .installation import read_private, validate
from .interlock import safety_interlock
from .health import Tracker, features
from .answers import answer


# 0.1.3, owner pop-up 2026-10-24 "Status sensor counts as advice": writing this App's own status entity is
# ADVISORY, so READ_ONLY publishes it and FULL_STOP or an unreadable switch still blocks it. The interlock's
# MUTATION class (blocked at READ_ONLY) is unchanged for anything else.
STATUS_PUBLICATION_CLASS="ADVISORY"
READ_MAX_S=60          # one states read; the socket timeout is 10 s per step


def cycle(runtime, client, config, now):
    """One live cycle. Kill-switch interlock (#56): analytics and the App's own status entity are ADVISORY."""
    try:
        states=client.states()
    except Exception:
        states=None
    # 0.1.14 (MB-FABRIC-216): judge the readings at the moment they arrived. With the time from before the request,
    # a reading Home Assistant wrote while it was answering looked "from the future" and counted as missing.
    read_at=getattr(client,"read_at",None)
    if states is not None and isinstance(read_at,float) and 0<=read_at-now<=READ_MAX_S:
        now=read_at
    advisory=safety_interlock(states,"ADVISORY",now)
    publication=safety_interlock(states,STATUS_PUBLICATION_CLASS,now)
    if states is None:
        runtime.failure(now,"DATA_OR_STORAGE_FAILURE")
    elif advisory!="ALLOW":
        runtime.hold(now,advisory)
    else:
        try:
            if not runtime.paused:
                runtime.backfill_one(now)
            runtime.tick(states,now)
        except Exception:
            runtime.failure(now,"DATA_OR_STORAGE_FAILURE")
    runtime.status={**runtime.status,"safety_interlock":{"advisory":advisory,"publication":publication}}
    try:
        if config.get("publish_status",False) and publication=="ALLOW":
            client.publish(runtime.status)
    except Exception as exc:
        # 0.1.4: say why (a reason code, never the response body), so a failed write is visible on the page.
        code=getattr(exc,"code",None)
        reason=f"HTTP_{code}" if isinstance(code,int) else type(exc).__name__
        runtime.status={**runtime.status,"publication":"FAILED","publication_reason":reason[:64]}
    return runtime.status


def handle(runtime,route,payload,result):
    """One page command, run on the main loop. A template decision names its own refusal (0.1.6), so the page can
    show it on that template's line; every other refusal stays the generic one."""
    try:
        if route=="/pause":
            runtime.pause(payload["paused"])
            runtime.status={**runtime.status,"state":"PAUSED" if runtime.paused else "RESUMING"}
            result["paused"]=runtime.paused
        elif route=="/template":
            if set(payload)!={"template","approved"}:
                raise ValueError("TEMPLATE_DECISION_ONLY")
            result.update(runtime.approve_template(payload["template"],payload["approved"]))
        elif route=="/ev":
            result.update(runtime.set_ev_job(payload))
        elif route=="/model/rollback":
            if set(payload)!={"role"}:
                raise ValueError("ROLLBACK_ROLE_ONLY")
            result.update(runtime.rollback_model(payload["role"]))
        else:
            result.update(runtime.identities.review(at=time.time(),**payload))
    except (ValueError,TypeError,KeyError) as error:
        known=route=="/template" and isinstance(error,ValueError) and str(error).startswith("TEMPLATE_")
        if route=="/ev" and isinstance(error,ValueError) and str(error).startswith("EV_JOB_"):
            known=True       # 0.1.8: the EV form names its own refusal the same way
        result["error"]=str(error) if known else "REVIEW_OR_BINDING_INVALID"
    return result


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--options",default="/data/options.json")
    parser.add_argument("--data",default="/data")
    parser.add_argument("--replay",help="offline state snapshot JSON; no network and one cycle")
    args=parser.parse_args()
    config=json.loads(Path(args.options).read_text())
    # Development containment, not a measured production headroom claim.
    resource.setrlimit(resource.RLIMIT_AS,(256*1024*1024,256*1024*1024))
    if config.get('setup_only') is True:
        if args.replay:
            raise SystemExit('SETUP_REPLAY_REFUSED')
        from .provisioning import serve
        raise SystemExit(serve(args.data,Path(__file__).resolve().parent.parent))
    try:
        household=validate(read_private(Path(args.data)/"household.json"))
        if config.get("bindings") and config["bindings"]!=household["options"]["bindings"]:
            raise ValueError("OPTIONS_BUNDLE_BINDING_CONFLICT")
        config={**household["options"],**config,"bindings":household["options"]["bindings"]}
    except (OSError, ValueError, TypeError, KeyError):
        raise SystemExit("SETUP_REQUIRED: valid private household.json bundle and matching options required")
    try:
        client=None if args.replay else HAClient(os.environ.get("SUPERVISOR_TOKEN"))
    except ValueError:
        raise SystemExit("HA_API_TOKEN_REQUIRED: Supervisor did not provide the Home Assistant API token")
    runtime=Runtime(config,args.data,household["register"],household["tariff"],client,
                    billing_policy=household["policy"],identity_register=household["parsed_register"],
                    adapters=household['adapters'],retained_bill=household.get('bill_packet'),
                    statements=household.get('statement_summary'))
    if args.replay:
        try:
            packet=json.loads(Path(args.replay).read_text())
            print(json.dumps(runtime.tick(packet["states"],packet["at"]),allow_nan=False))
        finally:
            runtime.close()
        return
    stop=Event()
    for sig in (signal.SIGTERM,signal.SIGINT):
        signal.signal(sig,lambda *_:stop.set())
    commands=Queue(maxsize=16)
    tracker=Tracker()
    ingress=Ingress(lambda:runtime.status,commands,health=lambda:tracker.build(time.time()),
                    answer=lambda query:answer(tracker,query,time.time()),
                    features=lambda:features(tracker.status,time.time()))
    thread=Thread(target=ingress.run,daemon=True)
    thread.start()
    next_tick=0.
    try:
        while not stop.is_set():
            try:
                route,payload,done,result=commands.get_nowait()
                handle(runtime,route,payload,result)
                done.set()
            except Empty:
                pass
            if time.monotonic()>=next_tick:
                now=time.time()
                tracker.record(cycle(runtime,client,config,now),now)
                next_tick=time.monotonic()+60
            stop.wait(.25)
    finally:
        ingress.stop()
        runtime.close()


if __name__=="__main__":
    main()
