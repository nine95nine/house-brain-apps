"""Project the existing House Brain entity read plane onto two family lights."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable, Literal

FAN_LIGHTS = ("light.living_room_fan_1", "light.living_room_fan_2")
MAX_SNAPSHOT_AGE = timedelta(minutes=2)
LightState = Literal["on", "off"] | None


class ReadbackRejected(ValueError):
    """The read plane did not provide a valid recent family light snapshot."""


@dataclass(frozen=True)
class FanLightReadback:
    observed_at: datetime
    fan_1: LightState
    fan_2: LightState


def _observed_time(value: object, now: datetime) -> datetime:
    if not isinstance(value, str) or len(value) > 40:
        raise ReadbackRejected("INVALID_OBSERVATION_TIME")
    try:
        observed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ReadbackRejected("INVALID_OBSERVATION_TIME") from exc
    if observed.utcoffset() is None:
        raise ReadbackRejected("INVALID_OBSERVATION_TIME")
    age = now - observed
    if not timedelta(0) <= age < MAX_SNAPSHOT_AGE:
        raise ReadbackRejected("OBSERVATION_NOT_CURRENT")
    return observed.astimezone(timezone.utc)


def project_fan_lights(payload: object, *, now: datetime) -> FanLightReadback:
    """Validate an authenticated get_entity_states result and drop arbitrary attributes."""
    if now.utcoffset() is None:
        raise ValueError("A timezone-aware clock is required")
    if (not isinstance(payload, dict) or payload.get("control_authority") != "none"
            or payload.get("raw_options_exposed") is not False
            or payload.get("free_text_exposed") is not False):
        raise ReadbackRejected("READ_ONLY_CONTRACT_REQUIRED")
    if payload.get("stale") is not False:
        raise ReadbackRejected("SOURCE_NOT_CURRENT")

    observed = _observed_time(payload.get("observed_at"), now)
    rows, missing = payload.get("entities"), payload.get("not_available")
    if (not isinstance(rows, list) or not isinstance(missing, list)
            or len(rows) + len(missing) != len(FAN_LIGHTS)):
        raise ReadbackRejected("INVALID_LIGHT_COVERAGE")

    states: dict[str, LightState] = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ReadbackRejected("INVALID_LIGHT_RESULT")
        entity = row.get("entity_id")
        if entity not in FAN_LIGHTS or entity in states:
            raise ReadbackRejected("INVALID_LIGHT_COVERAGE")
        state = row.get("state")
        states[entity] = state if row.get("state_truncated") is False and state in ("on", "off") else None

    for entity in missing:
        if entity not in FAN_LIGHTS or entity in states:
            raise ReadbackRejected("INVALID_LIGHT_COVERAGE")
        states[entity] = None

    return FanLightReadback(observed, states[FAN_LIGHTS[0]], states[FAN_LIGHTS[1]])


def read_fan_lights(
    call_read_tool: Callable[[str, dict], object], *, clock: Callable[[], datetime]
) -> FanLightReadback:
    """Use one fixed read through the caller's approved provider transport."""
    payload = call_read_tool("get_entity_states", {"entity_ids": list(FAN_LIGHTS)})
    # Measure freshness after the fetch so a slow response cannot revive old data.
    return project_fan_lights(payload, now=clock())


def format_fan_light_readback(result: FanLightReadback, *, now: datetime) -> str:
    """Render the known states without exposing attributes or using a model."""
    if not timedelta(0) <= now - result.observed_at < MAX_SNAPSHOT_AGE:
        raise ReadbackRejected("OBSERVATION_NOT_CURRENT")
    shown_at = result.observed_at.strftime("%H:%M:%S UTC")
    one = result.fan_1 if result.fan_1 in ("on", "off") else "unavailable"
    two = result.fan_2 if result.fan_2 in ("on", "off") else "unavailable"
    return f"At {shown_at}, Home Assistant reported fan light one {one} and fan light two {two}."
