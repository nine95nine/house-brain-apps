"""One attended upload using the Inspector's existing bounded HTTPS sender."""

import json
import re
from typing import Callable
from urllib.parse import urlsplit

from family_light_snapshot import collect_family_light_snapshot

PILOT_PATH = "/v1/family-light-snapshot"
MAX_BYTES = 2048


def _checked_target(origin: str, key: str) -> str:
    try:
        endpoint = urlsplit(origin)
        if (not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", origin)
                or endpoint.scheme != "https" or not endpoint.hostname
                or (endpoint.port is not None and not 1 <= endpoint.port <= 65535)):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("FAMILY_PILOT_ORIGIN_INVALID") from None
    if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,128}", key):
        raise ValueError("FAMILY_PILOT_WRITE_KEY_INVALID")
    return origin + PILOT_PATH


async def publish_family_light_pilot(
    rest_get,
    ws_command,
    *,
    origin: str,
    write_key: str,
    canonical_collect: Callable,
    canonical_build: Callable,
    canonical_post: Callable,
    base_policy: dict,
    approved: bool = False,
) -> dict:
    """Collect once and send once. The only receipt fields are outcome and HTTP status."""
    if approved is not True:
        raise ValueError("FAMILY_PILOT_APPROVAL_REQUIRED")
    target = _checked_target(origin, write_key)
    snapshot = await collect_family_light_snapshot(
        rest_get,
        ws_command,
        canonical_collect=canonical_collect,
        canonical_build=canonical_build,
        base_policy=base_policy,
        mode="export",
        family_export_approved=True,
    )
    body = json.dumps(snapshot, separators=(",", ":")).encode()
    if len(body) > MAX_BYTES:
        raise ValueError("FAMILY_PILOT_PAYLOAD_TOO_LARGE")
    status = canonical_post(target, write_key, body)
    return {"outcome": "stored" if status == 204 else "unconfirmed", "http_status": status}
