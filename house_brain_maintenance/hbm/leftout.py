"""0.9.79 (MB-FABRIC-246): the sensors Home Assistant leaves out of its history on purpose, with the list's version.

The house has three small packages (``production/candidates/recorder-exclude/``) that tell Home Assistant's recorder not to
save some sensors: fast-changing diagnostics, or doubles of a value that is saved elsewhere. Such a sensor keeps its live
value, but its history ends on the day its list was installed. The nightly history copy did not know that: for 40 days it
filed the last value before that day as a whole flat day, and then reported the sensor as missing for no known reason.

Home Assistant offers no way to ask for the list (2026.12.3: no WebSocket command, no system health entry), and this App
reads neither its folder nor, for this, GitHub. So the installed lists are copied here, each with its version, the SHA-256
of the installed file and the time from which a sensor on it is no longer saved. Two things keep the copy honest:

* ``tests/house_brain_maintenance/test_l1_left_out.py`` compares it with the YAML files and the fingerprints with the
  package inventory's live evidence;
* on the house the data overrules it (``histarchive``): a sensor on a list with a new value of its own after that time is
  saved after all, is treated like any other, and the night's result says that the list is not true for it.

An old copy therefore costs at most the warning that existed before. ``CONTROL_AUTHORITY=NONE``.
"""
from __future__ import annotations

import calendar
import time
from dataclasses import dataclass
from fnmatch import fnmatchcase


@dataclass(frozen=True)
class ExcludeList:
    label: str                                     # shown in the day's record: list and version
    package: str                                   # its file under Home Assistant's packages
    source: str                                    # the same file in the repository
    sha256: str                                    # of the installed file
    since: tuple[tuple[str, tuple[str, ...]], ...]    # (left out since, UTC) -> entity ids or patterns


_DIR = "production/candidates/recorder-exclude/"
LISTS: tuple[ExcludeList, ...] = (
    ExcludeList(
        "busy v1.4-R5", "house_brain_recorder_exclude_busy.yaml", _DIR + "house_brain_recorder_exclude_busy_v1_4_r5.yaml",
        "55bbbb462ba70229712c0ae8a30203e0bab5191767d7d2ed6610597085646e19",
        (("2026-11-14T20:48", (                    # v1.3-R4; what v1.0 to v1.2 left out was left out earlier still
            "sensor.house_brain_aquarite_telemetry_age", "sensor.house_brain_aquarite_last_comm",
            "sensor.energy_summary_line", "script.house_brain_live_relay_publish",
            "sensor.fish_room_ro_tank_pressure_monitor_ro_diagnostic_adc_a3",
            "sensor.fish_room_ro_tank_pressure_monitor_ro_diagnostic_adc_a2",
            "sensor.fish_room_ro_tank_pressure_monitor_ro_diagnostic_adc_a1",
            "sensor.fish_room_ro_tank_pressure_monitor_ro_tank_adc_voltage",
            "sensor.fish_room_ro_tank_pressure_monitor_ro_tank_transducer_voltage",
            "sensor.evap_local_dew_point_trend", "sensor.evap_local_humidity_trend",
            "sensor.evap_local_temperature_trend", "sensor.evap_indoor_temperature_trend",
            "sensor.climate_kitchen_outdoor_vapor_pressure_difference",
            "sensor.climate_nursery_holdout_humidity_difference",
            "sensor.climate_nursery_holdout_temperature_difference",
            "sensor.climate_outdoor_wet_bulb_depression_observed", "sensor.climate_house_minus_outdoor_dew_point",
            "sensor.system_monitor_memory_free",
            "sensor.*_bill_energy", "sensor.*_weekly_energy", "sensor.*_yearly_energy")),
         ("2026-12-20T17:11", (                    # v1.4-R5
             "sensor.rbr840_gateway_uptime", "sensor.rbr840_gateway_download_speed",
             "sensor.rbr840_gateway_upload_speed", "sensor.sense_unclassified_share_now")))),
    ExcludeList(
        "climate v1.0-R1", "house_brain_recorder_exclude_climate.yaml",
        _DIR + "house_brain_recorder_exclude_climate_v1_0_r1.yaml",
        "ae3a39bab307514dc4536556a35ec66a17a3d8816b4b622ad83b6a206faf372f",
        (("2026-11-08T04:04", (
            "sensor.climate_garden_ble_receipt_age", "sensor.climate_patio_ble_receipt_age",
            "sensor.climate_kitchen_absolute_humidity_15m_change", "sensor.climate_kitchen_absolute_humidity_hourly_trend",
            "sensor.climate_nursery_vpd_30m_spread", "sensor.climate_nursery_vpd_hourly_trend",
            "sensor.climate_garden_ble_minus_cloud_temperature", "sensor.climate_garden_ble_minus_cloud_humidity",
            "sensor.climate_patio_ble_minus_cloud_temperature", "sensor.climate_patio_ble_minus_cloud_humidity")),)),
    ExcludeList(
        "cooling v1.1-R2", "house_brain_recorder_exclude_cooling.yaml",
        _DIR + "house_brain_recorder_exclude_cooling_v1_1_r2.yaml",
        "4e388ca1b21caf2818bbf89bf4e260ec217d718eb9b504d01ec605802bc70934",
        (("2026-11-08T03:06", ("binary_sensor.cooling_insight_wet_start_raw",)),       # v1.0-R1
         ("2026-11-15T22:40", ("sensor.cooling_insight_fault_checks",)))),             # v1.1-R2
)


def _epoch(text: str) -> float:
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M")))


_EXACT: dict[str, tuple[str, float]] = {}
_PATTERNS: list[tuple[str, str, float]] = []
for _li in LISTS:
    for _when, _names in _li.since:
        for _n in _names:
            if "*" in _n or "?" in _n:
                _PATTERNS.append((_n, _li.label, _epoch(_when)))
            else:
                _EXACT[_n] = (_li.label, _epoch(_when))


def left_out(entity_id: str) -> tuple[str, float] | None:
    """(list and version, epoch since when it is not saved) for a sensor on an installed list, else None."""
    hit = _EXACT.get(entity_id)
    if hit is not None:
        return hit
    return next(((label, since) for pattern, label, since in _PATTERNS if fnmatchcase(entity_id, pattern)), None)
