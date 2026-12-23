"""Select platform for Thermozona helper entities."""
from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from . import DOMAIN, CONF_HEAT_PUMP_MODE
from .heat_pump import HeatPumpController

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Thermozona select entities."""
    domain_data = hass.data[DOMAIN]
    entry_config = domain_data[config_entry.entry_id]

    controller = domain_data["controllers"][config_entry.entry_id]

    entities: list[SelectEntity] = [
        ThermozonaZoneStrategySelect(config_entry.entry_id, controller),
    ]
    if controller.price_charging.has_planner:
        entities.append(ThermozonaPriceChargingSelect(config_entry.entry_id, controller))

    if entry_config.get(CONF_HEAT_PUMP_MODE):
        _LOGGER.debug(
            "%s: External heat pump mode entity configured; skipping internal select",
            DOMAIN,
        )
    else:
        entities.insert(
            0, ThermozonaHeatPumpModeSelect(config_entry.entry_id, controller)
        )

    if controller.hot_water is not None:
        entities.append(ThermozonaHotWaterSelect(config_entry.entry_id, controller))
    async_add_entities(entities)


class ThermozonaHeatPumpModeSelect(SelectEntity, RestoreEntity):
    """Expose the heat pump mode as a selectable entity."""

    _attr_has_entity_name = True
    _attr_name = "Heat Pump Mode"
    _attr_options = ["auto", "heat", "cool", "off"]
    _attr_icon = "mdi:hvac"
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        entry_id: str,
        controller: HeatPumpController,
    ) -> None:
        self._controller = controller
        self._attr_unique_id = f"{entry_id}_heat_pump_mode"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)},
            "name": "Thermozona",
        }
        self._attr_current_option = "auto"

    async def async_added_to_hass(self) -> None:
        """Register the select with the controller."""
        await super().async_added_to_hass()

        if (last_state := await self.async_get_last_state()) is not None:
            if last_state.state in self.options:
                self._controller.set_mode_value(last_state.state)

        self.async_write_ha_state()
        self._controller.register_mode_select(self)

    async def async_will_remove_from_hass(self) -> None:
        """Unregister the select when removed."""
        self._controller.unregister_mode_select(self)
        await super().async_will_remove_from_hass()

    async def async_select_option(self, option: str) -> None:
        """Handle user mode selection."""
        if option not in self.options:
            raise ValueError(f"Unsupported option: {option}")
        self._controller.set_mode_value(option)

    def update_current_option(self, option: str) -> None:
        """Update the select option from the controller."""
        if option not in self.options:
            return
        self._attr_current_option = option
        self.async_write_ha_state()


class ThermozonaZoneStrategySelect(SelectEntity, RestoreEntity):
    """Expose the cooling zone strategy as a selectable entity."""

    _attr_has_entity_name = True
    _attr_name = "Cooling Strategy"
    _attr_options = ["auto", "air_coil_only"]
    _attr_icon = "mdi:snowflake-cog"
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self,
        entry_id: str,
        controller: HeatPumpController,
    ) -> None:
        self._controller = controller
        self._attr_unique_id = f"{entry_id}_zone_strategy"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)},
            "name": "Thermozona",
        }
        self._attr_current_option = "auto"

    async def async_added_to_hass(self) -> None:
        """Restore and register the cooling strategy."""
        await super().async_added_to_hass()

        if (last_state := await self.async_get_last_state()) is not None:
            if last_state.state in self._attr_options:
                self._controller.set_zone_strategy_value(last_state.state)

        self.async_write_ha_state()
        self._controller.register_zone_strategy_select(self)

    async def async_will_remove_from_hass(self) -> None:
        """Unregister the cooling strategy select."""
        self._controller.unregister_zone_strategy_select(self)
        await super().async_will_remove_from_hass()

    async def async_select_option(self, option: str) -> None:
        """Handle cooling strategy selection."""
        if option not in self._attr_options:
            raise ValueError(f"Unsupported option: {option}")
        self._controller.set_zone_strategy_value(option)

    def update_current_option(self, option: str) -> None:
        """Update the entity from the controller."""
        if option not in self._attr_options:
            return
        self._attr_current_option = option
        self.async_write_ha_state()


class ThermozonaPriceChargingSelect(SelectEntity, RestoreEntity):
    """Enable automatic price charging or inspect its plan without applying it."""

    _manager_name = "price_charging"
    _id_suffix = "price_charging_mode"

    @property
    def manager(self):
        return getattr(self._controller, self._manager_name)

    _attr_has_entity_name = True
    _attr_name = "Price Charging"
    _attr_icon = "mdi:home-battery"
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry_id: str, controller: HeatPumpController) -> None:
        self._controller = controller
        self._attr_unique_id = f"{entry_id}_{self._id_suffix}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)}, "name": "Thermozona"
        }
        self._attr_options = list(self.manager.available_modes)
        self._attr_current_option = self.manager.mode
        self._unsubscribe = None

    async def async_added_to_hass(self) -> None:
        """Restore the selection before periodic planning starts."""
        await super().async_added_to_hass()
        manager = self.manager
        if (last_state := await self.async_get_last_state()) is not None:
            # Keep a choice that is unavailable now, so that it returns with Pro.
            requested = (getattr(last_state, "attributes", None) or {}).get(
                "requested_mode", last_state.state
            )
            if requested in manager.modes:
                manager.requested_mode = requested
        self._unsubscribe = manager.subscribe(self._update_state)
        self._update_state()

    async def async_will_remove_from_hass(self) -> None:
        """Remove the listener on unload."""
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        await super().async_will_remove_from_hass()

    @property
    def extra_state_attributes(self) -> dict[str, str]:
        """Expose the stored choice, which can differ from the active mode."""
        return {"requested_mode": self.manager.requested_mode}

    def _update_state(self) -> None:
        self._attr_current_option = self.manager.mode
        self.async_write_ha_state()

    async def async_select_option(self, option: str) -> None:
        """Apply a new mode without changing user comfort targets."""
        await self.manager.async_set_mode(option)


class ThermozonaHotWaterSelect(ThermozonaPriceChargingSelect):
    """Select monitoring or automatic hot-water coordination."""

    _manager_name = "hot_water"
    _id_suffix = "hot_water_mode"
    _attr_name = "Hot Water"
    _attr_icon = "mdi:water-boiler"
