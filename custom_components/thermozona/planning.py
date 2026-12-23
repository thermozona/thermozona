"""Interface between the heating controller and optional planning features.

The defaults in this module plan nothing, so room control, interlocks and boiler
priority work on their own. Thermozona Pro replaces them with real planners.
Whatever a planner returns, the controller applies its own limits.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TYPE_CHECKING

from homeassistant.core import HomeAssistant

if TYPE_CHECKING:
    from .heat_pump import HeatPumpController
    from .hot_water import HotWaterPriority
    from .thermostat import ThermozonaThermostat

# Raise this when a change here breaks an already released Thermozona Pro.
PLANNING_API_VERSION = 1


@dataclass(frozen=True)
class ThermalCompensation:
    """A bounded heating-demand multiplier; one keeps ordinary control."""

    factor: float = 1.0
    supply_c: float | None = None
    outside_c: float | None = None
    reason: str = "disabled"
    solar_w_m2: float | None = None
    solar_equivalent_c: float = 0.0


@dataclass(frozen=True)
class RecoveryPlan:
    """An estimate of when normal comfort must resume, never a forced heat command."""

    active: bool = False
    start: datetime | None = None
    ready_at: datetime | None = None
    minutes: float = 0
    capped: bool = False


class PlanningManager:
    """Hold a selectable mode and tell entities and thermostats about changes."""

    modes: tuple[str, ...] = ("off",)
    available_modes: tuple[str, ...] = ("off",)
    fallback_mode = "off"

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict[str, Any],
        notify: Callable[[], None],
        mode: str,
    ) -> None:
        self._hass = hass
        self._config = config
        self._notify_control = notify
        self._listeners: set[Callable[[], None]] = set()
        self.requested_mode = mode
        self.error: str | None = None

    @property
    def mode(self) -> str:
        """Return the requested mode, or the fallback while it is unavailable."""
        if self.requested_mode in self.available_modes:
            return self.requested_mode
        return self.fallback_mode

    @mode.setter
    def mode(self, value: str) -> None:
        self.requested_mode = value

    @property
    def state(self) -> str:
        """Return the state shown by the status sensor."""
        return self.mode

    @property
    def attributes(self) -> dict[str, Any]:
        """Return the diagnostics shown by the status sensor."""
        return {"mode": self.mode, "error": self.error}

    def subscribe(self, listener: Callable[[], None]) -> Callable[[], None]:
        """Subscribe an entity to updates until its removal."""
        self._listeners.add(listener)
        return lambda: self._listeners.discard(listener)

    def _notify(self) -> None:
        for listener in list(self._listeners):
            listener()
        self._notify_control()

    async def async_start(self) -> None:
        """Start after the entity platforms have loaded."""

    async def async_stop(self) -> None:
        """Stop and withdraw anything that was requested."""

    async def async_refresh(self, *_: Any) -> None:
        """Re-evaluate the current state and publish it."""
        self._notify()

    async def async_set_mode(self, mode: str) -> None:
        """Apply a user selection."""
        if mode not in self.available_modes:
            raise ValueError(f"Invalid mode: {mode}")
        self.requested_mode = mode
        self.error = None
        await self.async_refresh()


class PriceCharging(PlanningManager):
    """House charging without a planner: never any extra heat."""

    # Whether to offer the price charging select and sensor.
    has_planner = False

    def __init__(
        self, hass: HomeAssistant, config: dict[str, Any], notify: Callable[[], None]
    ) -> None:
        super().__init__(hass, config, notify, config.get("mode", "off"))
        self.excluded_windows: Callable[[], list[tuple[datetime, datetime]]] = list

    @property
    def slots(self) -> list[Any]:
        """Return known electricity prices."""
        return []

    @property
    def boost(self) -> float:
        """Return the temporary extra room temperature in degrees Celsius."""
        return 0.0


class ScheduleRecovery:
    """Schedule recovery without a planner: comfort resumes when an absence ends."""

    @property
    def plan(self) -> RecoveryPlan:
        """Return when comfort should resume ahead of the schedule."""
        return RecoveryPlan()

    @property
    def attributes(self) -> dict[str, Any]:
        """Return diagnostics for the climate entity."""
        return {"recovery_enabled": False, "recovery_active": False}

    async def async_refresh(self) -> None:
        """Refresh inputs before a control evaluation."""

    def schedule_learning(self) -> None:
        """Start background learning when it is due."""

    async def async_stop(self) -> None:
        """Cancel background work."""


class Planning:
    """Create the planners used by one controller."""

    def create_price_charging(
        self, hass: HomeAssistant, config: dict[str, Any], notify: Callable[[], None]
    ) -> PriceCharging:
        """Create the house-charging planner."""
        return PriceCharging(hass, config, notify)

    def create_hot_water(
        self, hass: HomeAssistant, config: dict[str, Any], notify: Callable[[], None]
    ) -> HotWaterPriority:
        """Create the hot-water manager; it must keep boiler priority working."""
        from .hot_water import HotWaterPriority

        return HotWaterPriority(hass, config, notify)

    def create_recovery(
        self, zone: ThermozonaThermostat, config: dict[str, Any]
    ) -> ScheduleRecovery:
        """Create the recovery planner for a zone with a setback schedule."""
        return ScheduleRecovery()

    def thermal_compensation(
        self,
        controller: HeatPumpController,
        *,
        room_c: float | None,
        target_c: float,
        now: datetime,
        reference: Any = None,
        solar_weight: float = 0.0,
    ) -> ThermalCompensation:
        """Return the demand correction for current water, weather and sun."""
        return ThermalCompensation()
