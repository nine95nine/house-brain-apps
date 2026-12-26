"""Home Assistant Inspector entry point for a single attended fan-light export."""

import asyncio
import json
from pathlib import Path

import entity_sender
import inspector
from family_light_pilot import publish_family_light_pilot

OPTIONS = Path("/data/options.json")


def _receipt(status, http_status=None):
    print(json.dumps({
        "schema": "house_brain_family_light_pilot_receipt.v1",
        "status": status,
        "http_status": http_status,
        "device_control": False,
    }))


def main() -> int:
    if not OPTIONS.exists():
        return inspector.main()

    try:
        data = json.loads(OPTIONS.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        data = None
    if type(data) is not dict:
        # 0.2.38 (MB-FABRIC-147 A4): settings nobody can read say nothing about the light report. The Inspector reads the
        # same file, refuses to run and names the real problem (ENTITY_SENDER_OPTIONS_UNREADABLE or _INVALID).
        return inspector.main()

    try:
        selected = data.get("family_light_pilot", False)
        if selected is False:
            return inspector.main()
        if selected is not True:
            raise ValueError
        # A running shared exporter needs its own service window. This start is one-shot.
        if data.get("entity_snapshot_mode", "off") != "off":
            _receipt("SHARED_EXPORT_MODE_ACTIVE")
            return 1
        origin = data["family_light_pilot_origin"]
        key = data["family_light_pilot_write_key"]
        if not key or key == data.get("entity_write_key"):
            raise ValueError

        builder = entity_sender.load_builder()
        result = asyncio.run(publish_family_light_pilot(
            inspector.ha_rest_get,
            inspector.ha_ws_command,
            origin=origin,
            write_key=key,
            canonical_collect=entity_sender.collect,
            canonical_build=builder.build,
            canonical_post=entity_sender.post_snapshot,
            base_policy=builder.load_policy(),
            approved=True,
        ))
    except Exception:
        _receipt("PILOT_REFUSED_OR_FAILED")
        return 1

    _receipt(result["outcome"].upper(), result["http_status"])
    return 0 if result["outcome"] == "stored" else 1


if __name__ == "__main__":
    raise SystemExit(main())
