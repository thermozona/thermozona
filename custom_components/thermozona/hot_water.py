"""Give hot water priority over room heating on a shared heat pump."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
import logging
import math
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_time_interval,
)

from . import CONF_HOT_WATER_HEATING_ACTIVE_SENSOR
from .planning import PlanningManager

_LOGGER = logging.getLogger(__name__)

# Sources that Thermozona itself writes when it requests additional charging.
OWN_SOURCES = {"price", "solar"}


class HotWaterPriority(PlanningManager):
    """Pause room demand during hot-water heating, without requesting any itself."""

    modes = ("off", "monitor", "auto")
    available_modes = ("off", "monitor")
    fallback_mode = "monitor"
    # Whether additional charging is planned, for dashboards.
    has_planner = False

    def __init__(
        self,
        hass: HomeAssistant,
        config: dict[str, Any],
        notify: Callable[[], None] = lambda: None,
    ) -> None:
        super().__init__(hass, config, notify, config.get("mode", "monitor"))
        self._owned = False
        self._leftover_checked = False
        self._release_error: str | None = None
        self._remove_state_listener: Callable[[], None] | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._lock = asyncio.Lock()
        self._stopped = False

    def _activity_entities(self) -> list[str]:
        """Include native verification feedback in boiler-priority interlocks."""
        entities = list(self._config.get("active_sensors", []))
        if entity := self._config.get(CONF_HOT_WATER_HEATING_ACTIVE_SENSOR):
            entities.append(entity)
        return list(dict.fromkeys(entities))

    def _watched_entities(self) -> list[str]:
        """Return the entities whose changes need an immediate evaluation."""
        return [
            self._config["demand_entity"],
            self._config["temperature_sensor"],
            *self._activity_entities(),
        ]

    @property
    def blocks_space_heating(self) -> bool:
        """Keep the shared heat pump available to requested or native water heating."""
        if self._owned:
            return True
        inactive = {"off", "0", "0.0"}
        for entity_id, idle_states in (
            (self._config["demand_entity"], {"off"}),
            *((entity_id, inactive) for entity_id in self._activity_entities()),
        ):
            state = self._hass.states.get(entity_id)
            if state is None or state.state in {"unknown", "unavailable"}:
                # With coordination off, a missing signal must not stop heating.
                if self.mode != "off":
                    return True
            elif state.state not in idle_states:
                return True
        return False

    def reserved_windows(self) -> list[tuple[datetime, datetime]]:
        """Return planned periods in which the boiler needs the heat pump."""
        return []

    def _state(self, key: str):
        return self._hass.states.get(self._config[key])

    def _number(self, key: str) -> float | None:
        state = self._state(key)
        try:
            value = float(state.state)
            return value if math.isfinite(value) else None
        except (AttributeError, ValueError, TypeError):
            return None

    @property
    def attributes(self) -> dict[str, Any]:
        """Return tank readings and the state of boiler priority."""
        return {
            "mode": self.mode,
            "planning_available": self.has_planner,
            "temperature": self._number("temperature_sensor"),
            "soc": self._number("soc_sensor"),
            "space_heating_blocked": self.blocks_space_heating,
            "error": self.error,
        }

    async def _gateway(self, start: bool) -> None:
        prefix = "start" if start else "stop"
        domain, service = self._config[f"{prefix}_service"].split(".", 1)
        response = await asyncio.wait_for(self._hass.services.async_call(
            domain, service, self._config[f"{prefix}_data"],
            blocking=True, **({"return_response": True} if domain == "rest_command" else {}),
        ), timeout=20)
        if isinstance(response, dict) and not 200 <= int(response.get("status", 200)) < 300:
            raise RuntimeError("Hot-water gateway rejected request")

    async def _async_stop_request(self) -> None:
        """End additional charging through the protected gateway."""
        await self._gateway(False)
        await self._hass.services.async_call(
            "input_select", "select_option",
            {"entity_id": self._config["source_entity"], "option": "none"},
            blocking=True,
        )

    async def _async_release_leftover(self) -> None:
        """Withdraw a request from before a restart that nothing supervises now.

        The request helper survives a restart. Without a planner to end it, it
        would keep heating the tank and keep room heating paused.
        """
        if self._leftover_checked or self.mode == "off":
            return
        source = self._state("source_entity")
        demand = self._state("demand_entity")
        if any(
            state is None or state.state in {"unknown", "unavailable"}
            for state in (source, demand)
        ):
            return
        if source.state in OWN_SOURCES and demand.state == "on":
            try:
                await self._async_stop_request()
            except Exception as err:
                self.error = self._release_error = "release_failed"
                _LOGGER.error(
                    "Could not withdraw an earlier hot-water request (%s)",
                    type(err).__name__,
                )
                return
            _LOGGER.info("Withdrew a hot-water request left from before the restart")
        self.error = self._release_error = None
        self._leftover_checked = True

    async def async_start(self) -> None:
        """React immediately to native heat-pump and request state changes."""
        self._stopped = False
        if self._remove_state_listener is None:
            self._remove_state_listener = async_track_state_change_event(
                self._hass,
                list(dict.fromkeys(self._watched_entities())),
                self._async_demand_changed,
            )
        if self._unsubscribe is None:
            self._unsubscribe = async_track_time_interval(
                self._hass, self.async_refresh, timedelta(minutes=1)
            )
        await self.async_refresh()

    async def _async_demand_changed(self, *_: Any) -> None:
        self._notify()
        await self.async_refresh()

    async def async_stop(self) -> None:
        """Remove listeners on unload."""
        self._stopped = True
        if self._remove_state_listener is not None:
            self._remove_state_listener()
            self._remove_state_listener = None
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        self._notify()

    async def async_refresh(self, *_: Any) -> None:
        """Publish current readings after withdrawing any leftover request."""
        async with self._lock:
            if self._stopped:
                return
            await self._async_release_leftover()
            self._notify()
