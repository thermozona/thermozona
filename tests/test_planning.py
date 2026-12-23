"""The free integration stays complete and safe without, or with a broken, Pro."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import voluptuous as vol

from custom_components.thermozona import CONFIG_SCHEMA, planning_loader, select, sensor
from custom_components.thermozona.heat_pump import HeatPumpController
from custom_components.thermozona.hot_water import HotWaterPriority
from custom_components.thermozona.planning import (
    PLANNING_API_VERSION,
    Planning,
    PriceCharging,
)
from custom_components.thermozona.planning_loader import async_load_planning
from custom_components.thermozona.pro.pwm import compensate_duty

HOT_WATER = {
    "mode": "auto",
    "temperature_sensor": "sensor.tank",
    "soc_sensor": "sensor.soc",
    "demand_entity": "input_boolean.dhw",
    "source_entity": "input_select.source",
    "last_off_entity": "input_datetime.off",
    "started_at_entity": "input_datetime.start",
    "start_service": "input_boolean.turn_on",
    "stop_service": "input_boolean.turn_off",
    "start_data": {"entity_id": "input_boolean.dhw"},
    "stop_data": {"entity_id": "input_boolean.dhw"},
}


def config(**options):
    """Return a validated configuration, including every schema default."""
    zone = {"circuits": ["switch.room"], "temp_sensor": "sensor.room", **options.pop("zone", {})}
    return CONFIG_SCHEMA({"thermozona": {
        "outside_temp_sensor": "sensor.outside", "zones": {"room": zone}, **options,
    }})["thermozona"]


def install_pro(monkeypatch, **component):
    """Pretend that the Pro package is installed."""
    module = SimpleNamespace(**{"PLANNING_API_VERSION": PLANNING_API_VERSION, **component})
    integration = SimpleNamespace(async_get_component=AsyncMock(return_value=module))
    monkeypatch.setattr(
        planning_loader, "async_get_integration", AsyncMock(return_value=integration)
    )


def issues(fake_hass):
    return {issue_id for _domain, issue_id in fake_hass.issues}


@pytest.mark.asyncio
async def test_ordinary_configuration_does_not_mention_pro(fake_hass):
    assert type(await async_load_planning(fake_hass, config())) is Planning
    assert not fake_hass.issues


@pytest.mark.asyncio
@pytest.mark.parametrize("options,feature", [
    ({"price_charging": {"mode": "preview"}}, "price_charging"),
    ({"zone": {"price_charging": True}}, "price_charging"),
    ({"hot_water": HOT_WATER}, "hot_water"),
    ({"zone": {"schedule_recovery": {"enabled": True}}}, "schedule_recovery"),
    ({"thermal_compensation": {"enabled": True, "supply_sensor": "sensor.water"}},
     "thermal_compensation"),
])
async def test_settings_that_do_nothing_without_pro_are_reported(fake_hass, options, feature):
    assert type(await async_load_planning(fake_hass, config(**options))) is Planning
    assert issues(fake_hass) == {"pro_not_installed"}
    issue = fake_hass.issues["thermozona", "pro_not_installed"]
    assert issue["translation_placeholders"] == {"features": feature}


@pytest.mark.asyncio
async def test_installed_pro_supplies_the_planners_and_clears_the_report(fake_hass, monkeypatch):
    settings = config(price_charging={"mode": "auto"}, pro={"license_key": "key"})
    await async_load_planning(fake_hass, settings)
    planning = Planning()
    install_pro(monkeypatch, async_create_planning=AsyncMock(return_value=planning))
    assert await async_load_planning(fake_hass, settings) is planning
    assert not fake_hass.issues


@pytest.mark.asyncio
@pytest.mark.parametrize("component,issue", [
    ({"PLANNING_API_VERSION": PLANNING_API_VERSION + 1}, "pro_incompatible"),
    ({"async_create_planning": AsyncMock(side_effect=RuntimeError("broken"))}, "pro_failed"),
])
async def test_unusable_pro_never_stops_basic_control(fake_hass, monkeypatch, component, issue):
    install_pro(monkeypatch, **component)
    assert type(await async_load_planning(fake_hass, config())) is Planning
    assert issues(fake_hass) == {issue}


@pytest.mark.parametrize("value", [3, float("nan"), -1])
def test_controller_limits_whatever_a_planner_returns(fake_hass, value):
    class Extreme(PriceCharging):
        boost = value

    planning = Planning()
    planning.create_price_charging = Extreme
    fake_hass.states.set("sensor.mode", "heat")
    controller = HeatPumpController(
        fake_hass, config(heat_pump_mode="sensor.mode"), planning
    )
    assert controller.get_price_charging_boost() == (2 if value == 3 else 0)


def test_partial_demand_is_trimmed_and_saturated_requests_are_preserved():
    assert compensate_duty(50, .75) == 43.75
    assert compensate_duty(50, 1.25) == 56.25
    for multiplier in [.75, 1, 1.25]:
        assert compensate_duty(0, multiplier) == 0
        assert compensate_duty(120, multiplier) == 100
        assert compensate_duty(-10, multiplier) == 0
        duties = [compensate_duty(duty, multiplier) for duty in range(101)]
        assert duties == sorted(duties)
    # The controller enforces the documented bounds itself.
    assert compensate_duty(50, 9) == compensate_duty(50, 1.25)
    assert compensate_duty(50, 0) == compensate_duty(50, .75)
    assert compensate_duty(50, float("nan")) == 50


@pytest.mark.asyncio
async def test_planning_entities_need_a_planner_but_boiler_priority_does_not(fake_hass):
    controller = HeatPumpController(fake_hass, config(hot_water=HOT_WATER))
    fake_hass.data["thermozona"] = {
        "entry-1": controller._entry_config, "controllers": {"entry-1": controller},
    }
    entities = []
    for platform in (select, sensor):
        await platform.async_setup_entry(
            fake_hass, SimpleNamespace(entry_id="entry-1"), entities.extend
        )
    names = {type(entity).__name__ for entity in entities}
    assert {"ThermozonaHotWaterSelect", "ThermozonaHotWaterSensor"} <= names
    assert not {"ThermozonaPriceChargingSelect", "ThermozonaPriceChargingSensor"} & names


@pytest.mark.asyncio
async def test_restored_automatic_choice_is_kept_but_not_active(fake_hass):
    controller = HeatPumpController(fake_hass, config(hot_water={**HOT_WATER, "mode": "off"}))
    entity = select.ThermozonaHotWaterSelect("entry-1", controller)
    entity.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(state="auto", attributes={})
    )
    await entity.async_added_to_hass()
    assert entity.options == ["off", "monitor"]
    assert entity._attr_current_option == controller.hot_water.mode == "monitor"
    assert entity.extra_state_attributes == {"requested_mode": "auto"}
    with pytest.raises(ValueError):
        await entity.async_select_option("auto")

    # The stored choice survives another restart, also when the state is the fallback.
    entity.async_get_last_state.return_value = SimpleNamespace(
        state="monitor", attributes={"requested_mode": "auto"}
    )
    await entity.async_added_to_hass()
    assert controller.hot_water.requested_mode == "auto"
    await entity.async_select_option("monitor")
    assert controller.hot_water.requested_mode == "monitor"


def hot_water(fake_hass, *, source="price", demand="on", mode="auto"):
    fake_hass.states.set("input_select.source", source)
    fake_hass.states.set("input_boolean.dhw", demand)
    return HotWaterPriority(fake_hass, {**HOT_WATER, "mode": mode})


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["price", "solar"])
async def test_request_left_by_an_earlier_version_is_withdrawn_once(fake_hass, source):
    manager = hot_water(fake_hass, source=source)
    assert manager.blocks_space_heating
    await manager.async_start()
    assert not manager.blocks_space_heating
    assert ("input_select", "select_option",
            {"entity_id": "input_select.source", "option": "none"}, True) in fake_hass.services.calls

    # A later request belongs to someone else.
    fake_hass.states.set("input_boolean.dhw", "on")
    calls = len(fake_hass.services.calls)
    await manager.async_refresh()
    assert len(fake_hass.services.calls) == calls
    await manager.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("options", [
    {"source": "none"}, {"source": "manual"}, {"mode": "off"}, {"demand": "off"},
])
async def test_other_hot_water_requests_are_left_alone(fake_hass, options):
    manager = hot_water(fake_hass, **options)
    await manager.async_start()
    assert not fake_hass.services.calls
    await manager.async_stop()


@pytest.mark.asyncio
async def test_withdrawal_waits_for_helpers_and_retries_a_failing_gateway(fake_hass):
    manager = hot_water(fake_hass, demand="unavailable")
    await manager.async_start()
    assert not fake_hass.services.calls

    fake_hass.states.set("input_boolean.dhw", "on")
    working = fake_hass.services.async_call
    fake_hass.services.async_call = AsyncMock(side_effect=RuntimeError("gateway down"))
    await manager.async_refresh()
    assert manager.error == "release_failed"
    assert manager.blocks_space_heating

    fake_hass.services.async_call = working
    await manager.async_refresh()
    assert manager.error is None
    assert not manager.blocks_space_heating
    await manager.async_stop()


def test_schema_accepts_a_license_key():
    assert config(pro={"license_key": "a.b.c"})["pro"] == {"license_key": "a.b.c"}
    with pytest.raises(vol.Invalid):
        config(pro="a.b.c")
