"""Helper utilities for the Thermozona integration."""
from __future__ import annotations

import math
from typing import Any

from . import CONF_CIRCUITS
from . import DEFAULT_AIR_COIL_HEATING_MAX_WATER


def resolve_circuits(zone_config: dict[str, Any]) -> list[str]:
    """Return the configured circuits, falling back to legacy groups."""
    circuits = zone_config.get(CONF_CIRCUITS)
    if circuits is None:
        circuits = zone_config.get("groups")
    return circuits or []


def air_coil_heating_suppressed(
    requested_water_c: float | None,
    measured_water_c: float | None,
    was_suppressed: bool,
    *,
    max_water_c: float = DEFAULT_AIR_COIL_HEATING_MAX_WATER,
) -> bool:
    """Limit coil heating water, with a two-degree reopening hysteresis."""
    if any(value is None or not math.isfinite(value) for value in (
        requested_water_c, measured_water_c, max_water_c,
    )):
        return True
    if was_suppressed:
        return (
            requested_water_c > max_water_c - 2.0
            or measured_water_c > max_water_c - 2.0
        )
    return requested_water_c >= max_water_c or measured_water_c >= max_water_c
