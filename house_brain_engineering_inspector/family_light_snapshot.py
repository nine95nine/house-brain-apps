"""Build an Inspector-compatible snapshot for a private family-light scope."""

from datetime import datetime, timezone
from typing import Awaitable, Callable

from family_light_readback import FAN_LIGHTS

SNAPSHOT_SCHEMA = "house_brain_entity_snapshot.v1"
LIGHT_STATES = ("on", "off", "unknown", "unavailable")


def _target_rows(states: object) -> list[dict]:
    if not isinstance(states, list):
        raise ValueError("STATES_NOT_LIST")
    selected = [row for row in states if isinstance(row, dict) and row.get("entity_id") in FAN_LIGHTS]
    if len({row["entity_id"] for row in selected}) != len(selected):
        raise ValueError("DUPLICATE_FAMILY_LIGHT_ID")
    return selected


async def collect_family_light_snapshot(
    rest_get: Callable[[str], object],
    ws_command: Callable[[str], Awaitable[object]],
    *,
    canonical_collect: Callable[..., Awaitable[tuple[list, dict, int]]],
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    **build_options,
) -> dict:
    """Adapt the Inspector's existing collection without extra REST or WS routes."""
    observed_at = clock()
    if observed_at.utcoffset() is None:
        raise ValueError("OBSERVATION_CLOCK_REQUIRED")

    def checked_read(path: str) -> list[dict]:
        if path != "/states":
            raise ValueError("FAMILY_SOURCE_PATH_DENIED")
        # Check duplicates before the shared collector would discard the second row.
        return _target_rows(rest_get(path))

    async def checked_registry(command: str) -> object:
        if command != "config/entity_registry/list":
            raise ValueError("FAMILY_SOURCE_COMMAND_DENIED")
        return await ws_command(command)

    states, registry, _ = await canonical_collect(checked_read, checked_registry)
    return build_family_light_snapshot(states, registry, observed_at=observed_at.isoformat(), **build_options)


def build_family_light_snapshot(
    states: list[dict],
    registry: dict[str, dict],
    *,
    observed_at: str,
    base_policy: dict,
    canonical_build: Callable[..., dict],
    mode: str = "dry_run",
    family_export_approved: bool = False,
) -> dict:
    """Use the existing privacy builder without adding fan lights to its shared policy."""
    if mode not in ("dry_run", "export"):
        raise ValueError("INVALID_FAMILY_SNAPSHOT_MODE")
    if mode == "export" and family_export_approved is not True:
        raise ValueError("FAMILY_EXPORT_APPROVAL_REQUIRED")
    # Leave registry, deny rules and global export preconditions intact. The full registry
    # lets the canonical builder detect a light that shares a device with a blocked entity.
    scoped_policy = {
        **base_policy,
        "extension_entities": list(FAN_LIGHTS),
        "default_attributes": [],
        "attribute_allowlist": {},
        # 0.2.38: these name attributes of the allowlist cleared above; left in, the builder refuses the policy
        # (since read policy 1.18.0, found by the pilot tests of MB-FABRIC-147 A5).
        "code_list_attributes": {},
        "short_word_attributes": {},
        "app_line_attributes": {},                       # 0.2.39: names the family sensor, not a light
        "history_list": [],
        "bounds": {**base_policy["bounds"], "max_entities": len(FAN_LIGHTS)},
    }
    scoped_states = [row for row in _target_rows(states) if row.get("state") in LIGHT_STATES]
    snapshot = canonical_build(scoped_states, registry, now=observed_at, mode=mode, policy=scoped_policy)
    if mode == "dry_run":
        return snapshot

    if (snapshot.get("schema") != SNAPSHOT_SCHEMA
            or snapshot.get("control_authority") != "NONE"
            or snapshot.get("generated_at") != observed_at):
        raise ValueError("INVALID_FAMILY_SNAPSHOT")
    # Retain only exact IDs, closed states and the snapshot's observation time.
    entities = [
        {"entity_id": row["entity_id"], "state": row["state"], "attributes": {}}
        for row in snapshot["entities"]
        if row["entity_id"] in FAN_LIGHTS and row["state"] in LIGHT_STATES
        and row.get("state_truncated", False) is False
    ]
    return {
        "schema": SNAPSHOT_SCHEMA,
        "generated_at": observed_at,
        "entity_count": len(entities),
        "entities": entities,
        "excluded_counts": {},
        "history_list": [],
        "history": {},
        "control_authority": "NONE",
    }
