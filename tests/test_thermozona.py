from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import voluptuous as vol

from homeassistant.components.climate import HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE

from custom_components import thermozona
from custom_components.thermozona import heat_pump as heat_pump_module
from custom_components.thermozona import price_charging as price_module
from custom_components.thermozona.price_charging import (
    ChargeWindow, PriceChargingManager, PriceSlot, average_price,
    choose_charge_window, parse_prices,
)
from custom_components.thermozona.helpers import (
    air_coil_heating_suppressed,
    resolve_circuits,
)
from custom_components.thermozona.heat_pump import HeatPumpController
from custom_components.thermozona.pro import flow_supervisor as flow_supervisor_module
from custom_components.thermozona.pro.number import ThermozonaFlowCurveOffsetNumber
from custom_components.thermozona.sensor import ThermozonaFlowTemperatureSensor
from custom_components.thermozona.select import (
    ThermozonaHeatPumpModeSelect,
    ThermozonaZoneStrategySelect,
)
from custom_components.thermozona.thermostat import ThermozonaThermostat


class DummyNumber:
    def __init__(self):
        self.values: list[float] = []

    def set_calculated_value(self, value: float) -> None:
        self.values.append(value)


class DummySensor:
    def __init__(self):
        self.states: list[str] = []

    def update_state(self, state: str) -> None:
        self.states.append(state)


class DummySelect:
    def __init__(self):
        self.entity_id = "select.mode"
        self.options: list[str] = []

    def update_current_option(self, option: str) -> None:
        self.options.append(option)


class DummyThermostat:
    def __init__(self):
        self.calls = 0

    def async_schedule_control(self) -> None:
        self.calls += 1

    async def async_update_mode_listener(self) -> None:
        return None


class RecordingThermostat(ThermozonaThermostat):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.write_calls = 0

    def async_write_ha_state(self) -> None:
        self.write_calls += 1


def _config(**overrides):
    base = {
        "outside_temp_sensor": "sensor.outside",
        "flow_temp_sensor": "input_number.flow",
        "zones": {
            "living_room": {
                "circuits": ["switch.zone_1"],
                "temp_sensor": "sensor.living",
            }
        },
    }

    if "flow" in overrides:
        base["flow"] = overrides.pop("flow")

    base.update(overrides)
    return base


def _create_thermostat(fake_hass, controller, control_mode=None, **zone_options):
    return ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "living_room",
        ["switch.zone_1"],
        "sensor.living",
        controller,
        hysteresis=0.2,
        control_mode=control_mode,
        pwm_cycle_time=None,
        pwm_min_on_time=None,
        pwm_min_off_time=None,
        pwm_kp=None,
        pwm_ki=None,
        pwm_actuator_delay=None,
        **zone_options,
    )


def test_resolve_circuits_supports_new_and_legacy_keys():
    assert resolve_circuits({"circuits": ["switch.a"]}) == ["switch.a"]
    assert resolve_circuits({"groups": ["switch.b"]}) == ["switch.b"]
    assert resolve_circuits({}) == []


def test_schema_accepts_shared_pwm_and_configurable_demand_hold():
    defaults = thermozona.CONFIG_SCHEMA({"thermozona": _config()})["thermozona"]
    assert defaults["pwm_staggering"] is True
    assert defaults["demand_off_delay_minutes"] == 5
    configured = thermozona.CONFIG_SCHEMA({
        "thermozona": _config(pwm_staggering=False, demand_off_delay_minutes=1)
    })["thermozona"]
    assert configured["pwm_staggering"] is False
    assert configured["demand_off_delay_minutes"] == 1


@pytest.mark.parametrize("delay", [-1, 31, "nan", "inf"])
def test_schema_rejects_invalid_demand_hold(delay):
    with pytest.raises(vol.Invalid):
        thermozona.CONFIG_SCHEMA({
            "thermozona": _config(demand_off_delay_minutes=delay)
        })


def test_schema_accepts_zone_and_cooling_options():
    config = _config(
        flow={
            "cooling_dewpoint_sensor": "sensor.dewpoint",
            "cooling_floor_dewpoint_margin": 2.0,
            "cooling_dehumidification_min_flow": 5.0,
            "cooling_air_coil_only_offset": 5.0,
        }
    )
    config["zones"]["living_room"].update(
        zone_type="wall",
        heating_min_flow_c=32.0,
        floor_material="wood",
        cooling_dewpoint_margin=3.0,
        cooling_dewpoint_protection=False,
        air_coil_requested_water_sensor="sensor.requested_water",
        air_coil_measured_water_sensor="sensor.measured_water",
    )

    validated = thermozona.CONFIG_SCHEMA({"thermozona": config})["thermozona"]

    assert validated["zones"]["living_room"]["heating_min_flow_c"] == 32.0
    assert validated["zones"]["living_room"]["cooling_dewpoint_protection"] is False
    assert validated["auto_heat_lockout_above_c"] == 18.0
    assert validated["auto_cool_lockout_below_c"] == 20.0
    assert validated["auto_min_changeover_minutes"] == 30
    assert (
        validated["zones"]["living_room"]["air_coil_requested_water_sensor"]
        == "sensor.requested_water"
    )
    assert (
        validated["zones"]["living_room"]["air_coil_measured_water_sensor"]
        == "sensor.measured_water"
    )


def test_default_air_coil_sensors_preserve_existing_configuration():
    validated = thermozona.CONFIG_SCHEMA({"thermozona": _config()})["thermozona"]
    zone = validated["zones"]["living_room"]

    assert zone["air_coil_requested_water_sensor"] == "sensor.thermozona_flow_temperature"
    assert zone["air_coil_measured_water_sensor"] == "sensor.heatpump_heating_out"
    assert zone["air_coil_heating_max_water_c"] == 27.0


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("zone_type", "radiator"),
        ("heating_min_flow_c", 36),
        ("heating_min_flow_c", 14),
        ("cooling_dewpoint_margin", -1),
    ],
)
def test_schema_rejects_invalid_zone_options(key, value):
    config = _config()
    config["zones"]["living_room"][key] = value

    with pytest.raises(vol.Invalid):
        thermozona.CONFIG_SCHEMA({"thermozona": config})


def test_auto_mode_and_flow_temperature_calculation_uses_zone_status(fake_hass):
    controller = HeatPumpController(
        fake_hass, _config(auto_min_changeover_minutes=0)
    )
    fake_hass.states.set("sensor.outside", "5")
    controller.update_zone_status("living", target=21, current=19, active=True)
    assert controller.determine_auto_mode() == HVACMode.HEAT

    flow = controller.determine_flow_temperature(HVACMode.HEAT, outside_temp=5)
    assert flow > 24

    fake_hass.states.set("sensor.outside", "30")
    controller.update_zone_status("living", target=21, current=23, active=True)
    assert controller.determine_auto_mode() == HVACMode.COOL
    cool_flow = controller.determine_flow_temperature(HVACMode.COOL, outside_temp=30)
    assert 15 <= cool_flow <= 25


@pytest.mark.parametrize(
    ("outside", "current", "expected"),
    [
        (18, 19, HVACMode.HEAT),
        (19, 19, HVACMode.OFF),
        (19, 23, HVACMode.OFF),
        (20, 23, HVACMode.COOL),
        (10, 21, HVACMode.HEAT),
        (19, 21, HVACMode.OFF),
        (10, 23, HVACMode.HEAT),
        ("unknown", 19, HVACMode.OFF),
        ("unavailable", 19, HVACMode.OFF),
        ("nan", 19, HVACMode.OFF),
        ("inf", 19, HVACMode.OFF),
    ],
)
def test_auto_mode_respects_outdoor_lockouts(
    fake_hass, outside, current, expected
):
    controller = HeatPumpController(fake_hass, _config())
    fake_hass.states.set("sensor.outside", str(outside))
    controller.update_zone_status("living", target=21, current=current)

    assert controller.determine_auto_mode() == expected


def test_auto_mode_uses_zone_weights(fake_hass):
    controller = HeatPumpController(
        fake_hass,
        _config(
            auto_heat_lockout_above_c=30,
            auto_cool_lockout_below_c=0,
            auto_min_changeover_minutes=0,
        ),
    )
    fake_hass.states.set("sensor.outside", "15")
    controller.update_zone_status("cold", target=21, current=19, zone_flow_weight=2)
    controller.update_zone_status("warm", target=21, current=23, zone_flow_weight=0.2)

    assert controller.determine_auto_mode() == HVACMode.HEAT

    controller.update_zone_status("warm", target=21, current=23, zone_flow_weight=3)

    assert controller.determine_auto_mode() == HVACMode.COOL


@pytest.mark.parametrize(
    ("outside", "expected"), [(2, HVACMode.HEAT), (25, HVACMode.COOL)]
)
def test_auto_mode_ignores_demand_in_a_locked_direction(fake_hass, outside, expected):
    controller = HeatPumpController(fake_hass, _config())
    fake_hass.states.set("sensor.outside", str(outside))
    controller.update_zone_status("cold", target=20, current=19)
    controller.update_zone_status("warm", target=20, current=21)

    for warm, cold in ((21.5, 19), (21, 19), (21, 18)):
        controller.update_zone_status("warm", target=20, current=warm)
        controller.update_zone_status("cold", target=20, current=cold)
        assert controller.determine_auto_mode() == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("outside", "readings"),
    [
        (5, (("20.7", "on"), ("20.9", "on"), ("21.1", "on"), ("21.3", "off"))),
        (30, (("21.3", "on"), ("21.1", "on"), ("20.9", "on"), ("20.7", "off"))),
    ],
)
async def test_auto_mode_completes_bang_bang_hysteresis(fake_hass, outside, readings):
    controller = HeatPumpController(fake_hass, _config())
    fake_hass.states.set("sensor.outside", str(outside))
    fake_hass.states.set("switch.zone_1", "off")
    thermostat = _create_thermostat(fake_hass, controller)
    thermostat._attr_target_temperature = 21

    for temperature, circuit in readings:
        fake_hass.states.set("sensor.living", temperature)
        await thermostat._control_heating()
        assert fake_hass.states.get("switch.zone_1").state == circuit


@pytest.mark.asyncio
async def test_auto_mode_keeps_pwm_integral_near_target(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    fake_hass.states.set("sensor.outside", "5")
    fake_hass.states.set("switch.zone_1", "off")
    fake_hass.states.set("sensor.living", "20.9")
    thermostat = _create_thermostat(fake_hass, controller, control_mode="pwm")
    thermostat._attr_target_temperature = 21
    thermostat._pwm_integral = 10
    thermostat._pwm_integral_mode = HVACMode.HEAT

    await thermostat._control_heating()

    assert thermostat._pwm_integral >= 10
    assert thermostat._pwm_duty_cycle > 0


@pytest.mark.asyncio
async def test_shutdown_closes_circuits_when_hot_water_release_fails(fake_hass):
    from custom_components.thermozona.hot_water import HotWaterManager

    controller = HeatPumpController(fake_hass, _config())
    controller.hot_water = HotWaterManager(
        fake_hass, {"mode": "auto", "demand_entity": "input_boolean.dhw"}
    )
    fake_hass.states.set("switch.zone_1", "on")
    controller.hot_water._owned = True
    timer_removed = []
    controller.hot_water._unsubscribe = lambda: timer_removed.append(True)

    async def fail(_start):
        raise RuntimeError("gateway down")

    controller.hot_water._gateway = fail
    await controller.async_shutdown()

    assert fake_hass.states.get("switch.zone_1").state == "off"
    assert timer_removed == [True]


@pytest.mark.parametrize("mode", ["off", "monitor", "auto"])
@pytest.mark.parametrize("missing", ["demand", "activity"])
@pytest.mark.parametrize("state", [None, "unknown", "unavailable"])
def test_missing_hot_water_signal_only_blocks_when_coordination_is_enabled(
    fake_hass, mode, missing, state
):
    from custom_components.thermozona.hot_water import HotWaterManager

    entities = {"demand": "input_boolean.dhw", "activity": "binary_sensor.dhw"}
    manager = HotWaterManager(fake_hass, {
        "mode": mode,
        "demand_entity": entities["demand"],
        "active_sensors": [entities["activity"]],
    })
    for name, entity_id in entities.items():
        if name != missing:
            fake_hass.states.set(entity_id, "off")
        elif state is not None:
            fake_hass.states.set(entity_id, state)

    assert manager.blocks_space_heating is (mode != "off")

    fake_hass.states.set(entities[missing], "on")
    assert manager.blocks_space_heating


def test_auto_mode_waits_idle_until_changeover_expires(fake_hass, monkeypatch):
    now = datetime(2026, 10, 18, 12, tzinfo=timezone.utc)
    clock = SimpleNamespace(now=now)
    monkeypatch.setattr(
        heat_pump_module, "datetime", SimpleNamespace(now=lambda _tz: clock.now)
    )
    controller = HeatPumpController(
        fake_hass,
        _config(auto_heat_lockout_above_c=30, auto_cool_lockout_below_c=0),
    )
    fake_hass.states.set("sensor.outside", "20")
    controller._last_auto_mode_change = now - timedelta(minutes=10)
    controller.update_zone_status("living", target=21, current=23)

    assert controller.determine_auto_mode() == HVACMode.OFF

    clock.now = now + timedelta(minutes=20)

    assert controller.determine_auto_mode() == HVACMode.COOL


@pytest.mark.asyncio
async def test_flow_temperature_sensor_exposes_breakdown_attributes(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    sensor = ThermozonaFlowTemperatureSensor("entry-1", controller)
    controller.register_flow_temperature_sensor(sensor)

    fake_hass.states.set("sensor.outside", "10")
    controller.update_zone_status("living", target=21.0, current=20.0, active=True)

    await controller._async_set_flow_temperature()

    attrs = sensor.extra_state_attributes
    assert attrs["effective_mode"] == "heat"
    assert "target_ref_c" in attrs
    assert "weather_term_c" in attrs
    assert attrs["flow_temp_c"] == pytest.approx(sensor._attr_native_value, abs=0.01)


def test_supervised_heating_flow_is_available(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    controller.update_zone_status(
        "living",
        target=21,
        current=19,
        active=True,
        duty_cycle=100,
        zone_response="slow",
        zone_flow_weight=1.0,
    )

    flow = controller.determine_flow_temperature(HVACMode.HEAT, outside_temp=10)

    assert flow > 0


def test_flow_supervisor_prioritizes_slow_zones(fake_hass):
    flow_config = {
        "kp": 1.0,
        "use_integral": False,
        "fast_boost_gain": 0.0,
        "slew_up_c_per_5m": 20.0,
        "slew_down_c_per_5m": 20.0,
    }
    controller = HeatPumpController(fake_hass, _config(flow=flow_config))

    controller.update_zone_status(
        "slow_zone",
        target=21,
        current=20,
        active=True,
        duty_cycle=40,
        zone_response="slow",
        zone_flow_weight=1.0,
    )
    controller.update_zone_status(
        "fast_zone",
        target=23,
        current=20,
        active=True,
        duty_cycle=100,
        zone_response="fast",
        zone_flow_weight=0.2,
    )

    flow = controller.determine_flow_temperature(
        HVACMode.HEAT,
        outside_temp=15,
    )

    assert flow < 26.0
    assert flow >= 23.0


@pytest.mark.asyncio
async def test_flow_write_deadband_suppresses_small_changes(fake_hass):
    controller = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "write_deadband_c": 0.5,
                "write_min_interval_minutes": 60,
            },
        ),
    )
    number = DummyNumber()
    controller.register_flow_temperature_number(number)

    fake_hass.states.set("sensor.outside", "12")
    controller.update_zone_status("living", target=21.0, current=20.0, active=True)

    await controller._async_set_flow_temperature()

    controller.update_zone_status("living", target=21.2, current=20.2, active=True)
    await controller._async_set_flow_temperature()

    assert len(number.values) == 1


@pytest.mark.asyncio
async def test_flow_write_interval_forces_periodic_write(fake_hass):
    controller = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "write_deadband_c": 0.5,
                "write_min_interval_minutes": 10,
            },
        ),
    )
    number = DummyNumber()
    controller.register_flow_temperature_number(number)

    fake_hass.states.set("sensor.outside", "12")
    controller.update_zone_status("living", target=21.0, current=20.0, active=True)
    await controller._async_set_flow_temperature()

    controller._last_flow_write_time = datetime.now(timezone.utc) - timedelta(minutes=11)
    controller.update_zone_status("living", target=21.2, current=20.2, active=True)
    await controller._async_set_flow_temperature()

    assert len(number.values) == 2


def test_pro_preheat_boost_increases_flow_when_forecast_is_colder(fake_hass):
    preheat_off = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "kp": 0.0,
                "use_integral": False,
                "fast_boost_gain": 0.0,
                "preheat_enabled": False,
                "slew_up_c_per_5m": 20.0,
                "slew_down_c_per_5m": 20.0,
            },
        ),
    )
    preheat_on = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "kp": 0.0,
                "use_integral": False,
                "fast_boost_gain": 0.0,
                "preheat_enabled": True,
                "preheat_forecast_sensor": "sensor.outside_forecast",
                "preheat_gain": 0.35,
                "preheat_cap_c": 1.2,
                "preheat_min_slow_di": 0.0,
                "slew_up_c_per_5m": 20.0,
                "slew_down_c_per_5m": 20.0,
            },
        ),
    )

    fake_hass.states.set("sensor.outside", "8")
    fake_hass.states.set("sensor.outside_forecast", "2")

    for controller in (preheat_off, preheat_on):
        controller.update_zone_status(
            "living",
            target=21,
            current=20,
            active=True,
            duty_cycle=20,
            zone_response="slow",
            zone_flow_weight=1.0,
        )

    flow_without_preheat = preheat_off.determine_flow_temperature(
        HVACMode.HEAT,
        outside_temp=8,
    )
    flow_with_preheat = preheat_on.determine_flow_temperature(
        HVACMode.HEAT,
        outside_temp=8,
    )

    assert flow_with_preheat > flow_without_preheat


def test_pro_preheat_solar_forecast_softens_preheat_boost(fake_hass):
    no_solar = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "kp": 0.0,
                "use_integral": False,
                "fast_boost_gain": 0.0,
                "preheat_enabled": True,
                "preheat_forecast_sensor": "sensor.outside_forecast",
                "preheat_gain": 0.35,
                "preheat_cap_c": 1.2,
                "preheat_min_slow_di": 0.0,
                "slew_up_c_per_5m": 20.0,
                "slew_down_c_per_5m": 20.0,
            },
        ),
    )
    with_solar = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "kp": 0.0,
                "use_integral": False,
                "fast_boost_gain": 0.0,
                "preheat_enabled": True,
                "preheat_forecast_sensor": "sensor.outside_forecast",
                "preheat_solar_sensor": "sensor.solar_forecast",
                "preheat_gain": 0.35,
                "preheat_solar_gain_per_w_m2": 0.002,
                "preheat_cap_c": 1.2,
                "preheat_min_slow_di": 0.0,
                "slew_up_c_per_5m": 20.0,
                "slew_down_c_per_5m": 20.0,
            },
        ),
    )

    fake_hass.states.set("sensor.outside", "8")
    fake_hass.states.set("sensor.outside_forecast", "2")
    fake_hass.states.set("sensor.solar_forecast", "500")

    for controller in (no_solar, with_solar):
        controller.update_zone_status(
            "living",
            target=21,
            current=20,
            active=True,
            duty_cycle=20,
            zone_response="slow",
            zone_flow_weight=1.0,
        )

    flow_without_solar = no_solar.determine_flow_temperature(
        HVACMode.HEAT,
        outside_temp=8,
    )
    flow_with_solar = with_solar.determine_flow_temperature(
        HVACMode.HEAT,
        outside_temp=8,
    )

    assert flow_with_solar < flow_without_solar


def test_pro_preheat_solar_weight_is_applied_per_zone(fake_hass):
    controller = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "kp": 0.0,
                "use_integral": False,
                "fast_boost_gain": 0.0,
                "preheat_enabled": True,
                "preheat_forecast_sensor": "sensor.outside_forecast",
                "preheat_solar_sensor": "sensor.solar_forecast",
                "preheat_gain": 0.35,
                "preheat_solar_gain_per_w_m2": 0.002,
                "preheat_cap_c": 1.2,
                "preheat_min_slow_di": 0.0,
                "slew_up_c_per_5m": 20.0,
                "slew_down_c_per_5m": 20.0,
            },
        ),
    )

    fake_hass.states.set("sensor.outside", "8")
    fake_hass.states.set("sensor.outside_forecast", "2")
    fake_hass.states.set("sensor.solar_forecast", "500")

    controller.update_zone_status(
        "kitchen",
        target=21,
        current=20,
        active=True,
        duty_cycle=20,
        zone_response="slow",
        zone_flow_weight=1.0,
        zone_solar_weight=2.0,
    )
    controller.update_zone_status(
        "bathroom",
        target=21,
        current=20,
        active=True,
        duty_cycle=20,
        zone_response="slow",
        zone_flow_weight=1.0,
        zone_solar_weight=0.0,
    )

    mixed_flow = controller.determine_flow_temperature(HVACMode.HEAT, outside_temp=8)

    controller.update_zone_status(
        "kitchen",
        target=21,
        current=20,
        active=True,
        duty_cycle=20,
        zone_response="slow",
        zone_flow_weight=1.0,
        zone_solar_weight=0.0,
    )
    controller.update_zone_status(
        "bathroom",
        target=21,
        current=20,
        active=True,
        duty_cycle=20,
        zone_response="slow",
        zone_flow_weight=1.0,
        zone_solar_weight=0.0,
    )

    no_solar_zone_weight_flow = controller.determine_flow_temperature(
        HVACMode.HEAT, outside_temp=8
    )

    assert mixed_flow < no_solar_zone_weight_flow


def test_pro_slew_rate_is_asymmetric(fake_hass):
    controller = HeatPumpController(
        fake_hass,
        _config(
            flow={
                "kp": 2.0,
                "use_integral": False,
                "fast_boost_gain": 0.0,
                "slew_up_c_per_5m": 0.3,
                "slew_down_c_per_5m": 0.2,
            },
        ),
    )
    controller.update_zone_status(
        "living",
        target=21,
        current=20.5,
        active=True,
        duty_cycle=30,
        zone_response="slow",
        zone_flow_weight=1.0,
    )
    first = controller.determine_flow_temperature(HVACMode.HEAT, outside_temp=10)

    controller._flow_supervisor._last_eval_time = (
        datetime.now(timezone.utc) - timedelta(minutes=5)
    )
    controller._flow_supervisor._last_flow = first
    controller.update_zone_status(
        "living",
        target=23,
        current=19,
        active=True,
        duty_cycle=100,
        zone_response="slow",
        zone_flow_weight=1.0,
    )
    increased = controller.determine_flow_temperature(HVACMode.HEAT, outside_temp=10)

    controller._flow_supervisor._last_eval_time = (
        datetime.now(timezone.utc) - timedelta(minutes=5)
    )
    controller._flow_supervisor._last_flow = increased
    controller.update_zone_status(
        "living",
        target=21,
        current=21,
        active=True,
        duty_cycle=0,
        zone_response="slow",
        zone_flow_weight=1.0,
    )
    decreased = controller.determine_flow_temperature(HVACMode.HEAT, outside_temp=10)

    assert round(increased - first, 3) <= 0.305
    assert round(increased - first, 3) >= 0.0
    assert round(increased - decreased, 3) <= 0.205
    assert round(increased - decreased, 3) >= 0.0


def test_active_zone_heating_minimum_ramps_up_and_down(fake_hass, monkeypatch):
    clock = SimpleNamespace(now=datetime(2026, 10, 18, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(
        flow_supervisor_module, "datetime", SimpleNamespace(now=lambda _tz: clock.now)
    )
    controller = HeatPumpController(fake_hass, _config())
    controller.update_zone_status("floor", target=21, current=20, active=True)
    controller.update_zone_status(
        "wall", target=21, current=20, active=True, heating_min_flow_c=32
    )
    first, factors = controller.determine_flow_temperature_with_factors(HVACMode.HEAT, 15)
    assert first == 32.0
    assert factors["active_min_flow_zones"] == ["wall"]

    controller.update_zone_status("wall", target=21, current=21, active=False)
    clock.now += timedelta(minutes=5)
    lowered, factors = controller.determine_flow_temperature_with_factors(HVACMode.HEAT, 15)
    assert lowered == 30.0
    assert factors["active_min_flow_zones"] == []

    controller.update_zone_status(
        "wall", target=21, current=20, active=True, heating_min_flow_c=32
    )
    clock.now += timedelta(minutes=5)
    raised = controller.determine_flow_temperature(HVACMode.HEAT, 15)
    assert raised == 31.5


def test_floor_flow_minimum_releases_at_comfort_and_does_not_affect_cooling(fake_hass, monkeypatch):
    clock = SimpleNamespace(now=datetime(2026, 11, 11, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(flow_supervisor_module, "datetime", SimpleNamespace(now=lambda _tz: clock.now))
    controller = HeatPumpController(fake_hass, _config())
    controller.update_zone_status("office", target=20.5, current=19.8, active=True,
                                  zone_type="floor", heating_min_flow_c=27.5)
    flow, factors = controller.determine_flow_temperature_with_factors(HVACMode.HEAT, 10)
    assert flow == 27.5
    assert factors["active_min_flow_zones"] == ["office"]
    cooling = controller.determine_flow_temperature(HVACMode.COOL, 25)
    controller.update_zone_status("office", target=20.5, current=19.8, active=True,
                                  zone_type="floor", heating_min_flow_c=None)
    assert controller.determine_flow_temperature(HVACMode.COOL, 25) == cooling
    controller.update_zone_status("office", target=20.5, current=20.5, active=True,
                                  zone_type="floor", heating_min_flow_c=27.5)
    clock.now += timedelta(minutes=5)
    _flow, factors = controller.determine_flow_temperature_with_factors(HVACMode.HEAT, 10)
    assert factors["active_min_flow_zones"] == []


@pytest.mark.asyncio
async def test_entry_setup_shares_controller_across_platforms(fake_hass, monkeypatch):
    from custom_components.thermozona import climate, number, select, sensor

    monkeypatch.setattr(thermozona, "_async_load_yaml_config", AsyncMock(return_value=_config()))
    entry = SimpleNamespace(entry_id="entry-1", data={})

    assert await thermozona.async_setup_entry(fake_hass, entry)
    controller = fake_hass.data["thermozona"]["controllers"][entry.entry_id]
    assert controller.get_operation_mode() == "off"
    entities = []
    for platform in [climate, number, select, sensor]:
        await platform.async_setup_entry(fake_hass, entry, entities.extend)

    assert entities
    assert all(entity._controller is controller for entity in entities)
    assert any(isinstance(entity, ThermozonaZoneStrategySelect) for entity in entities)
    assert await thermozona.async_unload_entry(fake_hass, entry)
    assert entry.entry_id not in fake_hass.data["thermozona"]
    assert "controllers" not in fake_hass.data["thermozona"]


def test_get_operation_mode_maps_external_states(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))

    fake_hass.states.set("sensor.mode", "heating")
    assert controller.get_operation_mode() == "heat"

    fake_hass.states.set("sensor.mode", "cooling")
    assert controller.get_operation_mode() == "cool"

    fake_hass.states.set("sensor.mode", "idle")
    assert controller.get_operation_mode() == "off"


@pytest.mark.parametrize("state", [None, "unknown", "unavailable", "invalid"])
def test_unavailable_external_mode_keeps_controller_off(fake_hass, state):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    if state is not None:
        fake_hass.states.set("sensor.mode", state)

    assert controller.get_operation_mode() == "off"


@pytest.mark.parametrize("first_platform", ["number", "select"])
def test_startup_waits_for_mode_and_flow_platforms(fake_hass, first_platform):
    controller = HeatPumpController(fake_hass, _config())
    number = DummyNumber()
    select = DummySelect()
    registrations = {
        "number": lambda: controller.register_flow_temperature_number(number),
        "select": lambda: controller.register_mode_select(select),
    }
    controller.begin_platform_setup()
    assert controller.get_operation_mode() == "off"

    registrations.pop(first_platform)()
    assert controller.get_operation_mode() == "off"

    next(iter(registrations.values()))()
    assert controller.get_operation_mode() == "auto"


@pytest.mark.asyncio
async def test_async_set_flow_temperature_updates_number_entity(fake_hass):
    controller = HeatPumpController(fake_hass, _config(flow_temp_sensor=None))
    number = DummyNumber()
    controller.register_flow_temperature_number(number)

    fake_hass.states.set("sensor.outside", "10")
    controller.update_zone_status("living", target=21, current=19, active=True)

    mode = await controller._async_set_flow_temperature()

    assert mode == HVACMode.HEAT
    assert number.values


@pytest.mark.asyncio
async def test_async_update_heat_pump_state_updates_status_sensor(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    sensor = DummySensor()
    controller.register_pump_sensor(sensor)

    fake_hass.states.set("switch.zone_1", "on")
    fake_hass.states.set("sensor.outside", "10")
    controller.update_zone_status("living", target=21, current=19, active=True)

    await controller.async_update_heat_pump_state()

    assert sensor.states[-1] in {"heat", "cool"}


@pytest.mark.asyncio
async def test_set_mode_value_normalizes_invalid_option_and_notifies_thermostats(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    select = DummySelect()
    thermostat = DummyThermostat()

    controller.register_thermostat(thermostat)
    controller.register_mode_select(select)
    controller.set_mode_value("INVALID")

    assert controller.get_operation_mode() == "auto"
    assert select.options[-1] == "auto"
    assert thermostat.calls == 0


@pytest.mark.asyncio
async def test_thermostat_controls_circuits_and_updates_hvac_action(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "living-room",
        ["switch.zone_1"],
        "sensor.living",
        controller,
        hysteresis=0.2,
        control_mode=None,
        pwm_cycle_time=None,
        pwm_min_on_time=None,
        pwm_min_off_time=None,
        pwm_kp=None,
        pwm_ki=None,
        pwm_actuator_delay=None,
    )

    fake_hass.states.set("sensor.outside", "9")
    fake_hass.states.set("sensor.living", "19")
    fake_hass.states.set("switch.zone_1", "off")

    await thermostat.async_set_temperature(**{ATTR_TEMPERATURE: 21})

    assert thermostat.hvac_mode == HVACMode.AUTO
    assert thermostat._attr_hvac_action == HVACAction.HEATING
    assert fake_hass.states.get("switch.zone_1").state == "on"


@pytest.mark.asyncio
async def test_thermostat_turn_off_closes_circuits(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "bedroom",
        ["switch.zone_2"],
        "sensor.bed",
        controller,
        hysteresis=None,
        control_mode=None,
        pwm_cycle_time=None,
        pwm_min_on_time=None,
        pwm_min_off_time=None,
        pwm_kp=None,
        pwm_ki=None,
        pwm_actuator_delay=None,
    )

    fake_hass.states.set("switch.zone_2", "on")
    fake_hass.states.set("sensor.bed", "20")

    await thermostat.async_turn_off()

    assert thermostat.hvac_mode == HVACMode.OFF
    assert fake_hass.states.get("switch.zone_2").state == "off"


@pytest.mark.asyncio
@pytest.mark.parametrize("temperature", [None, "unknown", "unavailable", "nan", "inf"])
async def test_invalid_room_temperature_closes_circuits_and_clears_demand(
    fake_hass, temperature
):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_thermostat(fake_hass, controller)
    sensor = ThermozonaFlowTemperatureSensor("entry-1", controller)
    controller.register_flow_temperature_sensor(sensor)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status("living_room", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    assert sensor.extra_state_attributes["command_active"] is True
    cached_flow = sensor._attr_native_value
    if temperature is not None:
        fake_hass.states.set("sensor.living", temperature)

    await thermostat._control_heating()

    assert fake_hass.states.get("switch.zone_1").state == "off"
    assert controller._pump_state == "idle"
    assert "living_room" not in controller._zone_status
    assert sensor.extra_state_attributes["command_active"] is False
    assert sensor.extra_state_attributes["active_zones"] == []
    assert sensor._attr_native_value == cached_flow


@pytest.mark.asyncio
async def test_shutdown_cancels_control_before_closing_circuits(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_thermostat(fake_hass, controller)
    controller.register_thermostat(thermostat)
    started = asyncio.Event()
    resume = asyncio.Event()

    async def pending_control():
        started.set()
        await resume.wait()
        await thermostat._set_circuits_state(True)

    thermostat._control_heating = pending_control
    thermostat.async_schedule_control()
    await started.wait()
    task = thermostat._control_task
    removers = [Mock(), Mock(), Mock()]
    (
        thermostat._remove_update_handler,
        thermostat._remove_mode_listener,
        thermostat._remove_temp_sensor_listener,
    ) = removers
    fake_hass.states.set("switch.zone_1", "on")

    await controller.async_shutdown()
    thermostat.async_schedule_control()

    assert task.cancelled()
    assert thermostat._control_task is None
    assert fake_hass.states.get("switch.zone_1").state == "off"
    assert controller._pump_state == "idle"
    assert controller._zone_status == {}
    for remove in removers:
        remove.assert_called_once()


@pytest.mark.asyncio
async def test_demand_off_delay_expires_without_another_zone_update(fake_hass, monkeypatch):
    clock = SimpleNamespace(now=datetime(2026, 10, 18, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(
        heat_pump_module, "datetime", SimpleNamespace(now=lambda _tz: clock.now)
    )
    wake = asyncio.Event()
    scheduled = asyncio.Event()
    delays = []

    async def controlled_sleep(seconds):
        delays.append(seconds)
        scheduled.set()
        await wake.wait()

    monkeypatch.setattr(
        heat_pump_module,
        "asyncio",
        SimpleNamespace(sleep=controlled_sleep, CancelledError=asyncio.CancelledError),
    )
    controller = HeatPumpController(fake_hass, _config())
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status("living", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    fake_hass.states.set("switch.zone_1", "off")

    await controller.async_update_heat_pump_state()
    task = controller._demand_off_task
    await scheduled.wait()
    assert controller._pump_state == "heat"
    assert delays == [300.0]

    clock.now += timedelta(minutes=5)
    wake.set()
    await task

    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None
    assert controller._last_flow_factors["command_active"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_zero_demand_hold_stops_only_after_the_last_circuit_closes(fake_hass, mode):
    config = _config(demand_off_delay_minutes=0, heat_pump_mode="sensor.mode")
    config["zones"]["other"] = {"circuits": ["switch.other"]}
    controller = HeatPumpController(fake_hass, config)
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "on")
    fake_hass.states.set("switch.other", "on")
    controller.update_zone_status("living", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    assert controller._pump_state == mode

    fake_hass.states.set("switch.zone_1", "off")
    await controller.async_update_heat_pump_state()
    assert controller._pump_state == mode

    fake_hass.states.set("switch.other", "off")
    await controller.async_update_heat_pump_state()
    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None
    assert controller._last_flow_factors["command_active"] is False


@pytest.mark.asyncio
async def test_demand_hold_starts_at_closure_and_cancels_on_new_demand(fake_hass, monkeypatch):
    clock = SimpleNamespace(now=datetime(2026, 11, 7, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(
        heat_pump_module, "datetime", SimpleNamespace(now=lambda _tz: clock.now)
    )
    controller = HeatPumpController(fake_hass, _config(demand_off_delay_minutes=1))
    controller.set_mode_value("heat")
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status("living", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    clock.now += timedelta(minutes=2)
    fake_hass.states.set("switch.zone_1", "off")
    await controller.async_update_heat_pump_state()
    task = controller._demand_off_task
    assert task is not None
    assert controller._pump_state == "heat"
    assert controller._all_circuits_off_since == clock.now

    clock.now += timedelta(seconds=30)
    await controller.async_update_heat_pump_state()
    assert controller._demand_off_task is task
    assert controller._pump_state == "heat"
    fake_hass.states.set("switch.zone_1", "on")
    await controller.async_update_heat_pump_state()
    await asyncio.sleep(0)
    assert task.cancelled()
    assert controller._demand_off_task is None
    assert controller._all_circuits_off_since is None
    assert controller._pump_state == "heat"

    fake_hass.states.set("switch.zone_1", "off")
    await controller.async_update_heat_pump_state()
    task = controller._demand_off_task
    clock.now += timedelta(minutes=1)
    await controller.async_update_heat_pump_state()
    await asyncio.sleep(0)
    assert task.cancelled()
    assert controller._pump_state == "idle"
    assert controller._all_circuits_off_since is None


@pytest.mark.asyncio
async def test_demand_hold_does_not_delay_explicit_shutdown(fake_hass):
    controller = HeatPumpController(fake_hass, _config(demand_off_delay_minutes=1))
    controller.set_mode_value("heat")
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status("living", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    fake_hass.states.set("switch.zone_1", "off")
    await controller.async_update_heat_pump_state(force_idle=True)
    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool"])
@pytest.mark.parametrize("inactive_reason", ["manual_off", "missing_temperature"])
async def test_inactive_zone_updates_preserve_another_zones_demand_hold(
    fake_hass, monkeypatch, mode, inactive_reason
):
    clock = SimpleNamespace(now=datetime(2026, 11, 13, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(
        heat_pump_module, "datetime", SimpleNamespace(now=lambda _tz: clock.now)
    )
    config = _config(demand_off_delay_minutes=4, heat_pump_mode="sensor.mode")
    config["zones"]["other"] = {"circuits": ["switch.other"]}
    controller = HeatPumpController(fake_hass, config)
    inactive = _create_thermostat(fake_hass, controller)
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "off")
    fake_hass.states.set("switch.other", "on")
    if inactive_reason == "manual_off":
        fake_hass.states.set("sensor.living", "21")
        inactive._manual_mode = HVACMode.OFF
    controller.update_zone_status("other", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    await inactive._control_heating()

    fake_hass.states.set("switch.other", "off")
    await controller.async_update_heat_pump_state()
    task = controller._demand_off_task
    assert task is not None
    for _ in range(3):
        clock.now += timedelta(minutes=1)
        await inactive._control_heating()
        assert controller._pump_state == mode
        assert controller._demand_off_task is task

    fake_hass.states.set("switch.other", "on")
    await controller.async_update_heat_pump_state()
    await asyncio.sleep(0)
    assert task.cancelled()
    assert controller._pump_state == mode

    fake_hass.states.set("switch.other", "off")
    await controller.async_update_heat_pump_state()
    clock.now += timedelta(minutes=4)
    await inactive._control_heating()
    await asyncio.sleep(0)
    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_turning_zone_off_during_pwm_gap_cancels_its_demand_hold(fake_hass, mode):
    controller = HeatPumpController(
        fake_hass, _config(demand_off_delay_minutes=4, heat_pump_mode="sensor.mode")
    )
    thermostat = _create_thermostat(fake_hass, controller)
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.living", "19" if mode == "heat" else "24")
    fake_hass.states.set("switch.zone_1", "off")
    await thermostat._control_heating()
    assert fake_hass.states.get("switch.zone_1").state == "on"
    await thermostat._set_circuits_state(False)
    assert controller._pump_state == mode

    await thermostat.async_turn_off()

    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None


@pytest.mark.asyncio
async def test_disabled_zone_closes_a_reopened_circuit_without_demand_hold(fake_hass):
    controller = HeatPumpController(fake_hass, _config(demand_off_delay_minutes=4))
    thermostat = _create_thermostat(fake_hass, controller)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.living", "19")
    fake_hass.states.set("switch.zone_1", "off")
    await thermostat.async_turn_off()
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status("living_room", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()

    await thermostat._control_heating()

    assert fake_hass.states.get("switch.zone_1").state == "off"
    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool"])
@pytest.mark.parametrize("staggered", [True, False])
@pytest.mark.parametrize("on_minutes,reopens", [(8, False), (27, False), (27, True)])
async def test_grouped_pwm_bridges_short_gaps_but_releases_long_gaps(
    fake_hass, monkeypatch, mode, staggered, on_minutes, reopens
):
    clock = SimpleNamespace(now=datetime(2026, 11, 13, 12, 27, tzinfo=timezone.utc))
    monkeypatch.setattr(
        heat_pump_module, "datetime", SimpleNamespace(now=lambda _tz: clock.now)
    )
    controller = HeatPumpController(fake_hass, _config(
        demand_off_delay_minutes=4, pwm_staggering=staggered,
        heat_pump_mode="sensor.mode",
    ))
    zone = _create_thermostat(fake_hass, controller, control_mode="pwm")
    zone.async_schedule_control = Mock()
    controller.register_thermostat(zone)
    zone._pwm_cycle_time_minutes = 30
    zone._pwm_cycle_start = clock.now - timedelta(minutes=on_minutes)
    zone._pwm_on_time = timedelta(minutes=on_minutes)
    zone._pwm_duty_cycle = on_minutes / 30 * 100
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.living", "19" if mode == "heat" else "24")
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status(
        "living_room", target=21, current=19 if mode == "heat" else 24, active=True
    )
    await controller.async_update_heat_pump_state()
    fake_hass.states.set("switch.zone_1", "off")
    await controller.async_update_heat_pump_state()

    if staggered or on_minutes == 27:
        assert controller._pump_state == mode
        assert controller._demand_off_task is not None
        if reopens:
            task = controller._demand_off_task
            clock.now += timedelta(minutes=3)
            zone._pwm_cycle_start = clock.now
            await controller.async_update_heat_pump_state()
            assert controller._pump_state == mode
            fake_hass.states.set("switch.zone_1", "on")
            await controller.async_update_heat_pump_state()
            await asyncio.sleep(0)
            assert task.cancelled()
            assert controller._demand_off_task is None
            assert controller._pump_state == mode
            await controller.async_shutdown()
            return
        clock.now += timedelta(minutes=4)
        await controller.async_update_heat_pump_state()
        await asyncio.sleep(0)
    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool"])
@pytest.mark.parametrize("reason", ["manual_off", "comfort_limit", "no_pulse"])
async def test_grouped_pwm_does_not_hold_for_a_suppressed_future_pulse(
    fake_hass, monkeypatch, mode, reason
):
    now = datetime(2026, 11, 13, 12, 27, tzinfo=timezone.utc)
    monkeypatch.setattr(heat_pump_module, "datetime", SimpleNamespace(now=lambda _tz: now))
    controller = HeatPumpController(fake_hass, _config(
        demand_off_delay_minutes=4, pwm_staggering=False, heat_pump_mode="sensor.mode",
    ))
    zone = _create_thermostat(fake_hass, controller, control_mode="pwm")
    controller.register_thermostat(zone)
    zone._pwm_cycle_time_minutes = 30
    zone._pwm_cycle_start = now - timedelta(minutes=27)
    zone._pwm_on_time = timedelta(minutes=27)
    if reason == "manual_off":
        zone._manual_mode = HVACMode.OFF
    elif reason == "comfort_limit":
        zone._pwm_comfort_limited = True
    else:
        zone._pwm_on_time = timedelta()
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status("living_room", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    fake_hass.states.set("switch.zone_1", "off")

    await controller.async_update_heat_pump_state()

    assert controller._pump_state == "idle"
    assert controller._demand_off_task is None


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["heat", "cool"])
async def test_grouping_without_pwm_preserves_the_regular_demand_hold(fake_hass, mode):
    controller = HeatPumpController(fake_hass, _config(
        demand_off_delay_minutes=4, pwm_staggering=False, heat_pump_mode="sensor.mode",
    ))
    zone = _create_thermostat(fake_hass, controller)
    controller.register_thermostat(zone)
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("switch.zone_1", "on")
    controller.update_zone_status("living_room", target=21, current=19, active=True)
    await controller.async_update_heat_pump_state()
    fake_hass.states.set("switch.zone_1", "off")

    await controller.async_update_heat_pump_state()

    assert controller._pump_state == mode
    assert controller._demand_off_task is not None
    await controller.async_shutdown()


def test_name_helpers_cover_slugify_and_prettify():
    assert ThermozonaThermostat._prettify("living_room-main") == "Living room main"
    assert ThermozonaThermostat._slugify("Living Room Main!") == "living_room_main"


def _create_pwm_thermostat(fake_hass, controller):
    return ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "pwm-zone",
        ["switch.zone_pwm"],
        "sensor.zone_pwm",
        controller,
        hysteresis=0.2,
        control_mode="pwm",
        pwm_cycle_time=15,
        pwm_min_on_time=3,
        pwm_min_off_time=3,
        pwm_kp=30.0,
        pwm_ki=2.0,
        pwm_actuator_delay=None,
    )


def test_pwm_pi_output_is_clamped(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)

    thermostat._attr_target_temperature = 21
    duty = thermostat._calculate_pwm_duty(current_temp=10, effective_mode=HVACMode.HEAT, now=datetime.now(timezone.utc))

    assert duty == 100


@pytest.mark.parametrize("mode,warm,cold", [
    (HVACMode.HEAT, 20.1, 19.7), (HVACMode.COOL, 19.9, 20.3),
])
def test_pwm_does_not_build_negative_demand_while_satisfied(fake_hass, mode, warm, cold):
    controller = HeatPumpController(fake_hass, _config())
    zone = _create_pwm_thermostat(fake_hass, controller)
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    zone._last_control_time = now - timedelta(hours=1)
    assert zone._calculate_pwm_duty(warm, mode, now) == 0
    assert zone._pwm_integral == 0
    assert zone._calculate_pwm_duty(cold, mode, now + timedelta(minutes=30)) > 0


@pytest.mark.parametrize("mode,cold,warm", [
    (HVACMode.HEAT, 19, 20.1), (HVACMode.COOL, 21, 19.9),
])
def test_pwm_freezes_saturated_integral_but_allows_unwinding(fake_hass, mode, cold, warm):
    controller = HeatPumpController(fake_hass, _config())
    zone = _create_pwm_thermostat(fake_hass, controller)
    now = datetime(2026, 11, 11, 12, tzinfo=timezone.utc)
    zone._pwm_integral = 40
    zone._pwm_integral_mode = mode
    zone._last_control_time = now - timedelta(minutes=30)
    assert zone._calculate_pwm_duty(cold, mode, now) == 100
    assert zone._pwm_integral == 40
    assert zone._calculate_pwm_duty(warm, mode, now + timedelta(minutes=30)) < 100
    assert zone._pwm_integral < 40


@pytest.mark.parametrize("mode,current", [(HVACMode.HEAT, 18.6), (HVACMode.COOL, 20.4)])
@pytest.mark.parametrize("step_minutes", [1, 30, 120])
def test_pwm_integral_reaches_upper_boundary_without_stalling(mode, current, step_minutes):
    """A persistent deficit must reach full demand even with long PWM steps."""
    from custom_components.thermozona.pro.pwm import calculate_pwm_duty

    now = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
    integral = 63.5013
    for _ in range(120 // step_minutes):
        previous = now
        now += timedelta(minutes=step_minutes)
        duty, integral, last_update = calculate_pwm_duty(
            target_temperature=19.5, current_temp=current, effective_mode=mode,
            now=now, last_control_time=previous, pwm_integral=integral,
            pwm_kp=20, pwm_ki=1, thermal_factor=.75,
        )
        assert 0 <= duty <= 100
        assert integral <= 82 + 1e-9
        assert last_update == now

    assert duty == pytest.approx(100)
    assert integral == pytest.approx(82)
    duty, held_integral, _ = calculate_pwm_duty(
        target_temperature=19.5, current_temp=current, effective_mode=mode,
        now=now + timedelta(minutes=120), last_control_time=now,
        pwm_integral=integral, pwm_kp=20, pwm_ki=1, thermal_factor=.75,
    )
    assert duty == pytest.approx(100)
    assert held_integral == pytest.approx(integral)


@pytest.mark.parametrize("mode,current", [(HVACMode.HEAT, 19.6), (HVACMode.COOL, 19.4)])
@pytest.mark.parametrize("step_minutes", [1, 30, 120])
def test_pwm_integral_reaches_lower_boundary_without_stalling(mode, current, step_minutes):
    """A satisfied room must be able to shed its remaining positive demand."""
    from custom_components.thermozona.pro.pwm import calculate_pwm_duty

    now = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
    integral = 10
    for _ in range(120 // step_minutes):
        previous = now
        now += timedelta(minutes=step_minutes)
        duty, integral, _ = calculate_pwm_duty(
            target_temperature=19.5, current_temp=current, effective_mode=mode,
            now=now, last_control_time=previous, pwm_integral=integral,
            pwm_kp=20, pwm_ki=1,
        )
        assert 0 <= duty <= 100

    assert duty == pytest.approx(0)
    assert integral == pytest.approx(2)
    duty, held_integral, _ = calculate_pwm_duty(
        target_temperature=19.5, current_temp=current, effective_mode=mode,
        now=now + timedelta(minutes=120), last_control_time=now,
        pwm_integral=integral, pwm_kp=20, pwm_ki=1,
    )
    assert duty == pytest.approx(0)
    assert held_integral == pytest.approx(integral)


@pytest.mark.parametrize("mode,current", [(HVACMode.HEAT, 18.6), (HVACMode.COOL, 20.4)])
def test_pwm_saturation_boundary_produces_full_cycle_and_can_unwind(fake_hass, mode, current):
    """Restored demand crosses into a full pulse, then unwinds as the room recovers."""
    controller = HeatPumpController(fake_hass, _config())
    zone = _create_pwm_thermostat(fake_hass, controller)
    zone._attr_target_temperature = 19.5
    zone._pwm_cycle_time_minutes = 30
    zone._pwm_kp = 20
    zone._pwm_ki = 1
    zone._pwm_integral = 63.5013
    zone._pwm_integral_mode = mode
    now = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)
    zone._last_control_time = now - timedelta(minutes=30)
    zone._start_new_pwm_cycle(
        current_temp=current, effective_mode=mode, now=now,
        cycle_start=now, was_active=False,
    )
    assert zone._pwm_duty_cycle == pytest.approx(100)
    assert zone._pwm_on_time == timedelta(minutes=30)
    recovered = 19.6 if mode == HVACMode.HEAT else 19.4
    zone._start_new_pwm_cycle(
        current_temp=recovered, effective_mode=mode, now=now + timedelta(minutes=30),
        cycle_start=now + timedelta(minutes=30), was_active=True,
    )
    assert zone._pwm_integral < 82
    assert zone._pwm_duty_cycle < 100
    assert zone._pwm_on_time <= timedelta(minutes=27)


def _pwm_comfort_fixture(fake_hass, monkeypatch, mode):
    """Create a live PWM pulse with saved integral for comfort protection tests."""
    from custom_components.thermozona import thermostat as module

    clock = SimpleNamespace(now=datetime(2026, 11, 11, 12, tzinfo=timezone.utc))
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _tz: clock.now))
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", mode.value)
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.zone_pwm", "19.5" if mode == HVACMode.HEAT else "20.5")
    fake_hass.states.set("switch.zone_pwm", "off")
    zone = _create_pwm_thermostat(fake_hass, controller)
    zone._pwm_integral = 40
    zone._pwm_integral_mode = mode
    return controller, zone, clock


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,overshoot,cold", [
    (HVACMode.HEAT, "20.5", "19.5"), (HVACMode.COOL, "19.5", "20.5"),
])
async def test_pwm_comfort_limit_stops_pulse_and_waits_for_next_cycle(fake_hass, monkeypatch, mode, overshoot, cold):
    controller, zone, clock = _pwm_comfort_fixture(fake_hass, monkeypatch, mode)
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "on"
    clock.now += timedelta(minutes=1)
    fake_hass.states.set("sensor.zone_pwm", overshoot)
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "off"
    assert zone.extra_state_attributes["pwm_comfort_limited"]
    assert zone._pwm_integral == 0
    assert zone._pwm_duty_cycle == 0
    clock.now += timedelta(minutes=1)
    fake_hass.states.set("sensor.zone_pwm", cold)
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "off"
    clock.now = clock.now.replace(minute=15)
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "on"
    assert not zone.extra_state_attributes["pwm_comfort_limited"]
    assert zone._pwm_integral == pytest.approx(.5)
    await controller.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,overshoot,cold", [
    (HVACMode.HEAT, "20.5", "19"), (HVACMode.COOL, "19.5", "21"),
])
async def test_pwm_comfort_limit_respects_minimum_off_across_boundary(fake_hass, monkeypatch, mode, overshoot, cold):
    controller, zone, clock = _pwm_comfort_fixture(fake_hass, monkeypatch, mode)
    await zone._control_heating()
    clock.now = clock.now.replace(minute=14, second=50)
    fake_hass.states.set("sensor.zone_pwm", overshoot)
    await zone._control_heating()
    fake_hass.states.set("sensor.zone_pwm", cold)
    clock.now += timedelta(seconds=10)
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "off"
    clock.now += timedelta(minutes=2, seconds=50)
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "on"
    await controller.async_shutdown()


@pytest.mark.asyncio
async def test_pwm_comfort_release_skips_pulse_shorter_than_minimum(fake_hass, monkeypatch):
    controller, zone, clock = _pwm_comfort_fixture(fake_hass, monkeypatch, HVACMode.HEAT)
    zone._pwm_min_off_time_minutes = 10
    await zone._control_heating()
    clock.now = clock.now.replace(minute=14, second=50)
    fake_hass.states.set("sensor.zone_pwm", "20.5")
    await zone._control_heating()
    clock.now += timedelta(minutes=10)
    fake_hass.states.set("sensor.zone_pwm", "18.5")
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "off"
    assert zone._pwm_on_time == timedelta()
    clock.now = clock.now.replace(minute=30, second=0)
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_pwm").state == "on"
    await controller.async_shutdown()


@pytest.mark.asyncio
async def test_pwm_large_target_change_releases_old_comfort_hold(fake_hass, monkeypatch):
    controller, zone, clock = _pwm_comfort_fixture(fake_hass, monkeypatch, HVACMode.HEAT)
    clock.now += timedelta(minutes=1)
    fake_hass.states.set("sensor.zone_pwm", "20.5")
    await zone._control_heating()
    assert zone._pwm_comfort_limited
    clock.now += timedelta(minutes=3)
    await zone.async_set_temperature(**{ATTR_TEMPERATURE: 23})
    assert not zone._pwm_comfort_limited
    assert fake_hass.states.get("switch.zone_pwm").state == "on"
    await controller.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,current", [(HVACMode.HEAT, 19), (HVACMode.COOL, 21)])
async def test_pwm_actual_off_interval_survives_late_cycle_callback(
    fake_hass, monkeypatch, mode, current
):
    controller, zone, clock = _pwm_comfort_fixture(fake_hass, monkeypatch, mode)
    zone._pwm_cycle_time_minutes = 30
    zone._pwm_cycle_start = clock.now
    zone._pwm_on_time = timedelta(minutes=27)
    zone._pwm_duty_cycle = 90
    fake_hass.states.set("switch.zone_pwm", "on")
    clock.now += timedelta(minutes=27, seconds=40)
    await zone._control_heating_pwm(current, mode)
    assert fake_hass.states.get("switch.zone_pwm").state == "off"
    clock.now += timedelta(minutes=2, seconds=20)
    await zone._control_heating_pwm(current, mode)
    assert fake_hass.states.get("switch.zone_pwm").state == "off"
    assert zone.next_pwm_demand_start(clock.now) == clock.now + timedelta(seconds=40)
    clock.now += timedelta(seconds=40)
    await zone._control_heating_pwm(current, mode)
    assert fake_hass.states.get("switch.zone_pwm").state == "on"
    await controller.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,current", [(HVACMode.HEAT, 19), (HVACMode.COOL, 21)])
async def test_pwm_uses_relay_off_readback_after_restart(fake_hass, monkeypatch, mode, current):
    controller, zone, clock = _pwm_comfort_fixture(fake_hass, monkeypatch, mode)
    zone._pwm_cycle_start = clock.now
    zone._pwm_on_time = timedelta(minutes=10)
    zone._pwm_duty_cycle = 50
    fake_hass.states.set("switch.zone_pwm", "off")
    fake_hass.states.get("switch.zone_pwm").last_changed = clock.now - timedelta(minutes=2)
    await zone._control_heating_pwm(current, mode)
    assert fake_hass.states.get("switch.zone_pwm").state == "off"
    clock.now += timedelta(minutes=1)
    await zone._control_heating_pwm(current, mode)
    assert fake_hass.states.get("switch.zone_pwm").state == "on"
    await controller.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,current", [(HVACMode.HEAT, 19), (HVACMode.COOL, 21)])
@pytest.mark.parametrize("already_on", [False, True])
async def test_pwm_late_evaluation_does_not_create_fragment_pulse(
    fake_hass, monkeypatch, mode, current, already_on
):
    controller, zone, clock = _pwm_comfort_fixture(fake_hass, monkeypatch, mode)
    zone._pwm_cycle_start = clock.now
    zone._pwm_on_time = timedelta(minutes=10)
    zone._pwm_duty_cycle = 50
    fake_hass.states.set("switch.zone_pwm", "on" if already_on else "off")
    clock.now += timedelta(minutes=8, seconds=30)
    await zone._control_heating_pwm(current, mode)
    assert fake_hass.states.get("switch.zone_pwm").state == ("on" if already_on else "off")
    if not already_on:
        assert zone.next_pwm_demand_start(clock.now) == zone._pwm_cycle_start + timedelta(minutes=15)
    await controller.async_shutdown()


def _thermal_test_controller(fake_hass, now):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode",
        thermal_compensation={"enabled": True, "supply_sensor": "sensor.water"}))
    for entity, value in [("sensor.mode", "heat"), ("sensor.outside", "10"),
                          ("sensor.water", "26"), ("sensor.living", "19.5")]:
        fake_hass.states.set(entity, value)
        fake_hass.states.get(entity).last_reported = now
    return controller


def test_pwm_uses_measured_water_and_outside_but_retains_full_output(fake_hass):
    now = datetime.now(timezone.utc)
    controller = _thermal_test_controller(fake_hass, now)
    zone = _create_pwm_thermostat(fake_hass, controller)
    warmer = zone._calculate_pwm_duty(19.5, HVACMode.HEAT, now)
    assert zone._pwm_thermal.reason == "active"
    assert zone.extra_state_attributes["pwm_measured_supply_c"] == 26
    zone._reset_pwm_state(True)
    fake_hass.states.set("sensor.outside", "0")
    fake_hass.states.get("sensor.outside").last_reported = now
    colder = zone._calculate_pwm_duty(19.5, HVACMode.HEAT, now)
    assert colder > warmer
    zone._pwm_integral = 50
    assert zone._calculate_pwm_duty(19.5, HVACMode.HEAT, now) == 100


def test_pwm_cooling_does_not_use_heating_compensation(fake_hass):
    now = datetime.now(timezone.utc)
    controller = _thermal_test_controller(fake_hass, now)
    zone = _create_pwm_thermostat(fake_hass, controller)
    duty = zone._calculate_pwm_duty(20.5, HVACMode.COOL, now)
    assert duty == 16
    assert zone._pwm_thermal.factor == 1
    assert zone._pwm_thermal.reason == "not_space_heating"


@pytest.mark.asyncio
async def test_pwm_water_changes_do_not_restart_the_aligned_cycle(fake_hass, monkeypatch):
    from custom_components.thermozona import thermostat as module
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _tz: now))
    controller = _thermal_test_controller(fake_hass, now)
    zone = _create_pwm_thermostat(fake_hass, controller)
    fake_hass.states.set("sensor.zone_pwm", "19.5")
    fake_hass.states.set("switch.zone_pwm", "off")
    await zone._control_heating()
    before = (zone._pwm_cycle_start, zone._pwm_on_time, zone._pwm_integral)
    fake_hass.states.set("sensor.water", "30")
    fake_hass.states.get("sensor.water").last_reported = now
    await zone._control_heating()
    assert (zone._pwm_cycle_start, zone._pwm_on_time, zone._pwm_integral) == before
    await controller.async_shutdown()


def test_solar_forecast_trims_only_near_comfort_and_respects_zone_exposure(fake_hass):
    now = datetime.now(timezone.utc)
    controller = _thermal_test_controller(fake_hass, now)
    controller._entry_config["thermal_compensation"]["solar_forecast_sensor"] = "sensor.solar"
    fake_hass.states.set("sensor.solar", "500")
    fake_hass.states.get("sensor.solar").last_reported = now
    fake_hass.states.get("sensor.solar").attributes = {"unit_of_measurement": "W/m2"}
    zone = _create_pwm_thermostat(fake_hass, controller)
    shaded = _create_pwm_thermostat(fake_hass, controller)
    shaded._zone_solar_weight = 0
    assert zone._calculate_pwm_duty(19.8, HVACMode.HEAT, now) < shaded._calculate_pwm_duty(19.8, HVACMode.HEAT, now)
    assert zone._pwm_thermal.solar_w_m2 == 500
    zone._reset_pwm_state(True)
    shaded._reset_pwm_state(True)
    assert zone._calculate_pwm_duty(19, HVACMode.HEAT, now) == shaded._calculate_pwm_duty(19, HVACMode.HEAT, now)
    assert zone._pwm_thermal.solar_w_m2 is None


def test_recovery_compares_current_conditions_with_observed_reference(fake_hass):
    from custom_components.thermozona.room_recovery import HeatingRate
    from custom_components.thermozona.thermal_conditions import ThermalReference
    now = datetime.now(timezone.utc)
    controller = _thermal_test_controller(fake_hass, now)
    zone = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work",
        schedule_recovery={"enabled": True})
    zone._recovery.profile = HeatingRate(.4, 4, 2, ThermalReference(25, 10, 20))
    assert zone._recovery_compensation().factor < 1
    zone._recovery.profile = HeatingRate(.4, 4, 2)
    assert zone._recovery_compensation().reason == "unreferenced_history"
    zone._manual_mode = HVACMode.OFF
    assert zone._recovery_compensation().factor == 1


@pytest.mark.asyncio
async def test_thermal_compensation_does_not_override_boiler_priority(fake_hass):
    from custom_components.thermozona.hot_water import HotWaterManager
    now = datetime.now(timezone.utc)
    controller = _thermal_test_controller(fake_hass, now)
    controller.hot_water = HotWaterManager(fake_hass, {"demand_entity": "input_boolean.dhw"})
    fake_hass.states.set("input_boolean.dhw", "on")
    fake_hass.states.set("switch.zone_1", "on")
    zone = _create_thermostat(fake_hass, controller, control_mode="pwm")
    assert controller.thermal_compensation(room_c=19, target_c=20, now=now).reason == "boiler_priority"
    await zone._control_heating()
    assert fake_hass.states.get("switch.zone_1").state == "off"
    assert zone._pwm_thermal.factor == 1
    await controller.async_shutdown()


@pytest.mark.asyncio
async def test_startup_hold_preserves_restored_integral_until_platforms_are_ready(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.living", "19.5")
    fake_hass.states.set("switch.zone_1", "off")
    controller.begin_platform_setup()
    zone = _create_thermostat(fake_hass, controller, control_mode="pwm")
    zone.async_get_last_state = AsyncMock(return_value=SimpleNamespace(state="auto",
        attributes={"temperature": 20, "pwm_integral": 40, "pwm_integral_mode": "heat"}))
    await zone.async_added_to_hass()
    await zone._control_heating()
    assert zone._pwm_integral == 40
    assert fake_hass.states.get("switch.zone_1").state == "off"
    controller._flow_output_ready = True
    await zone._control_heating()
    assert zone._pwm_duty_cycle > 80
    assert zone._pwm_integral >= 40
    await controller.async_shutdown()
    await zone.async_will_remove_from_hass()


@pytest.mark.asyncio
async def test_startup_waits_for_first_room_reading_without_losing_integral(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("switch.zone_1", "off")
    zone = _create_thermostat(fake_hass, controller, control_mode="pwm")
    zone._pwm_integral = 40
    zone._pwm_integral_mode = HVACMode.HEAT
    await zone._control_heating()
    assert zone._pwm_integral == 40
    assert fake_hass.states.get("switch.zone_1").state == "off"
    fake_hass.states.set("sensor.living", "19.5")
    await zone._control_heating()
    assert zone._pwm_integral >= 40
    fake_hass.states.set("sensor.living", "unavailable")
    await zone._control_heating()
    assert zone._pwm_integral == 0
    await controller.async_shutdown()


@pytest.mark.asyncio
async def test_boiler_pause_freezes_integral_and_excludes_pause_time(fake_hass):
    from custom_components.thermozona.hot_water import HotWaterManager
    now = datetime.now(timezone.utc)
    controller = _thermal_test_controller(fake_hass, now)
    controller.hot_water = HotWaterManager(fake_hass, {"demand_entity": "input_boolean.dhw"})
    fake_hass.states.set("input_boolean.dhw", "on")
    fake_hass.states.set("switch.zone_1", "on")
    zone = _create_thermostat(fake_hass, controller, control_mode="pwm")
    zone._pwm_integral = 20
    zone._pwm_integral_mode = HVACMode.HEAT
    zone._last_control_time = now-timedelta(hours=2)
    await zone._control_heating()
    assert zone._pwm_integral == 20
    assert zone._last_control_time is None
    fake_hass.states.set("input_boolean.dhw", "off")
    await zone._control_heating()
    assert zone._pwm_integral == pytest.approx(20.5)
    await controller.async_shutdown()


def test_integral_is_reset_on_real_heating_cooling_direction_change(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    zone = _create_pwm_thermostat(fake_hass, controller)
    zone._pwm_integral = 50
    zone._pwm_integral_mode = HVACMode.HEAT
    duty = zone._calculate_pwm_duty(20.5, HVACMode.COOL, datetime.now(timezone.utc))
    assert duty == 16
    assert zone._pwm_integral_mode == HVACMode.COOL


def test_pwm_cycle_applies_minimum_times(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)

    thermostat._pwm_duty_cycle = 10
    thermostat._attr_target_temperature = 20

    now = datetime.now(timezone.utc)
    cycle_start = thermostat._get_aligned_pwm_cycle_start(now)
    thermostat._start_new_pwm_cycle(
        current_temp=19.7,
        effective_mode=HVACMode.HEAT,
        now=now,
        cycle_start=cycle_start,
        was_active=False,
    )

    assert thermostat._pwm_on_time.total_seconds() / 60 >= 3
    assert thermostat._pwm_cycle_start == cycle_start


@pytest.mark.parametrize("cycle,duty", [(15, 70), (15, 80), (15, 90), (30, 85), (30, 90), (30, 95)])
@pytest.mark.parametrize("was_active", [False, True])
def test_pwm_actuator_delay_preserves_partial_cycle_minimum_off(cycle, duty, was_active):
    from custom_components.thermozona.pro.pwm import calculate_on_time_minutes

    on_time = calculate_on_time_minutes(duty_cycle=duty, cycle_time_minutes=cycle,
        min_on_time_minutes=3, min_off_time_minutes=3,
        actuator_delay_minutes=3, was_active=was_active)
    assert on_time >= 3
    assert cycle - on_time >= 3


@pytest.mark.parametrize("cycle", [15, 30])
@pytest.mark.parametrize("duty", [96, 100])
def test_pwm_near_full_demand_can_keep_circuit_open(cycle, duty):
    from custom_components.thermozona.pro.pwm import calculate_on_time_minutes

    assert calculate_on_time_minutes(duty_cycle=duty, cycle_time_minutes=cycle,
        min_on_time_minutes=3, min_off_time_minutes=3,
        actuator_delay_minutes=3, was_active=False) == cycle


def test_pwm_cycle_is_aligned_to_schedule(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)

    now = datetime(2024, 1, 1, 12, 7, 42, tzinfo=timezone.utc)
    aligned = thermostat._get_aligned_pwm_cycle_start(now)

    assert aligned == datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


def test_pwm_cycle_alignment_handles_non_utc_timezones(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)

    cet = timezone(timedelta(hours=1))
    now = datetime(2024, 1, 1, 13, 7, 42, tzinfo=cet)
    aligned = thermostat._get_aligned_pwm_cycle_start(now)

    assert aligned == datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_pwm_mode_switches_circuit_within_cycle(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)

    fake_hass.states.set("sensor.outside", "9")
    fake_hass.states.set("sensor.zone_pwm", "19")
    fake_hass.states.set("switch.zone_pwm", "off")

    await thermostat.async_set_temperature(**{ATTR_TEMPERATURE: 21})

    assert thermostat._attr_hvac_action in {HVACAction.HEATING, HVACAction.IDLE}
    assert thermostat.extra_state_attributes["control_mode"] == "pwm"


@pytest.mark.asyncio
async def test_control_writes_state_when_temperature_is_unavailable(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = RecordingThermostat(
        fake_hass,
        "entry-1",
        "living-room",
        ["switch.zone_1"],
        "sensor.living",
        controller,
        hysteresis=0.2,
        control_mode=None,
        pwm_cycle_time=None,
        pwm_min_on_time=None,
        pwm_min_off_time=None,
        pwm_kp=None,
        pwm_ki=None,
        pwm_actuator_delay=None,
    )

    await thermostat._control_heating()

    assert thermostat.write_calls == 1


@pytest.mark.asyncio
async def test_temp_sensor_listener_schedules_control(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "living-room",
        ["switch.zone_1"],
        "sensor.living",
        controller,
        hysteresis=0.2,
        control_mode=None,
        pwm_cycle_time=None,
        pwm_min_on_time=None,
        pwm_min_off_time=None,
        pwm_kp=None,
        pwm_ki=None,
        pwm_actuator_delay=None,
    )
    calls = 0

    def _record_schedule_control() -> None:
        nonlocal calls
        calls += 1

    thermostat.async_schedule_control = _record_schedule_control

    await thermostat._handle_temp_sensor_change(None)

    assert calls == 1


def test_flow_curve_offset_override_and_reset(fake_hass):
    controller = HeatPumpController(fake_hass, _config(flow_curve_offset=1.5))

    assert controller.get_flow_curve_offset() == 1.5

    controller.set_flow_curve_offset(3.0)
    assert controller.get_flow_curve_offset() == 3.0

    controller.reset_flow_curve_offset()
    assert controller.get_flow_curve_offset() == 1.5


def test_flow_curve_offset_is_applied_in_heating_and_cooling(fake_hass):
    controller = HeatPumpController(fake_hass, _config(flow_curve_offset=2.0))
    controller.update_zone_status("living", target=21, current=19, active=True)

    heating = controller.determine_flow_temperature(HVACMode.HEAT, outside_temp=15)
    assert heating == 27.0

    controller.update_zone_status("living", target=21, current=23, active=True)
    cooling = controller.determine_flow_temperature(HVACMode.COOL, outside_temp=24)
    assert cooling == 16.5


@pytest.mark.parametrize(
    ("material", "margin", "expected"),
    [(None, None, 20.0), ("wood", None, 21.0), ("wood", 2.0, 20.0)],
)
def test_floor_cooling_flow_respects_dewpoint_margin(fake_hass, material, margin, expected):
    controller = HeatPumpController(
        fake_hass, _config(flow={"cooling_dewpoint_sensor": "sensor.dewpoint"})
    )
    fake_hass.states.set("sensor.dewpoint", "18")
    controller.update_zone_status(
        "living", target=21, current=24, active=True,
        floor_material=material, cooling_dewpoint_margin=margin,
    )

    flow, factors = controller.determine_flow_temperature_with_factors(HVACMode.COOL, 24)

    assert flow == expected
    assert factors["cooling_floor_constraint_c"] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("dewpoint", "protection", "expected"),
    [("16", True, "on"), ("unavailable", True, "off"), ("24", True, "off"),
     ("unavailable", False, "on")],
)
async def test_floor_cooling_closes_when_dewpoint_is_unsafe(
    fake_hass, dewpoint, protection, expected
):
    controller = HeatPumpController(
        fake_hass,
        _config(
            heat_pump_mode="sensor.mode",
            flow={"cooling_dewpoint_sensor": "sensor.dewpoint"},
        ),
    )
    thermostat = _create_thermostat(
        fake_hass, controller, cooling_dewpoint_protection=protection
    )
    fake_hass.states.set("sensor.mode", "cool")
    fake_hass.states.set("sensor.outside", "30")
    fake_hass.states.set("sensor.living", "24")
    fake_hass.states.set("sensor.dewpoint", dewpoint)
    fake_hass.states.set("switch.zone_1", "off")

    await thermostat.async_set_temperature(**{ATTR_TEMPERATURE: 21})

    assert fake_hass.states.get("switch.zone_1").state == expected
    assert thermostat._attr_hvac_action == (
        HVACAction.COOLING if expected == "on" else HVACAction.IDLE
    )


def test_colder_air_coil_demand_suppresses_floor_cooling(fake_hass):
    controller = HeatPumpController(
        fake_hass, _config(flow={"cooling_dewpoint_sensor": "sensor.dewpoint"})
    )
    fake_hass.states.set("sensor.outside", "30")
    fake_hass.states.set("sensor.dewpoint", "18")
    controller.update_zone_status(
        "air", target=21, current=24, active=True, zone_type="air_coil"
    )

    assert controller.should_suppress_floor_cooling(
        zone_type="floor", target=21, current=24,
        floor_material=None, cooling_dewpoint_margin=None,
    )
    assert not controller.should_suppress_floor_cooling(
        zone_type="air_coil", target=21, current=24,
        floor_material=None, cooling_dewpoint_margin=None,
    )


def test_air_coil_only_cooling_can_request_dehumidification_flow(fake_hass):
    controller = HeatPumpController(
        fake_hass,
        _config(flow={"cooling_air_coil_only_offset": 15.0,
                      "cooling_dehumidification_min_flow": 5.0}),
    )
    controller.update_zone_status(
        "air", target=21, current=24, active=True, zone_type="air_coil"
    )

    flow, factors = controller.determine_flow_temperature_with_factors(HVACMode.COOL, 30)

    assert flow == 5.0
    assert factors["cooling_air_coil_only_mode"] is True
    assert factors["cooling_active_air_coil_zones"] == ["air"]


@pytest.mark.asyncio
async def test_missing_dewpoint_blocks_command_until_floor_is_closed(fake_hass):
    controller = HeatPumpController(
        fake_hass,
        _config(heat_pump_mode="sensor.mode",
                flow={"cooling_dewpoint_sensor": "sensor.dewpoint"}),
    )
    fake_hass.states.set("sensor.mode", "cool")
    fake_hass.states.set("sensor.outside", "30")
    controller.update_zone_status("floor", target=21, current=24, active=True)

    assert await controller._async_set_flow_temperature() is None
    assert controller._last_flow_factors["command_active"] is False
    assert not fake_hass.services.calls


@pytest.mark.parametrize(
    ("requested", "measured", "previous", "expected"),
    [(27, 24, False, True), (24, 27, False, True), (26, 26, False, False),
     (26, 24, True, True), (25, 25, True, False), (None, 24, False, True),
     (24, None, False, True)],
)
def test_air_coil_water_interlock_hysteresis(requested, measured, previous, expected):
    assert air_coil_heating_suppressed(requested, measured, previous) is expected


@pytest.mark.parametrize(
    ("requested", "measured", "previous", "expected"),
    [(32, 32, True, False), (35, 37.5, False, False),
     (40, 32, False, True), (32, 40, False, True),
     (32, 39, True, True), (38, 38, True, False),
     (32, 50, False, True), (None, 32, False, True),
     (32, float("nan"), False, True)],
)
def test_air_coil_configured_water_limit(requested, measured, previous, expected):
    assert air_coil_heating_suppressed(
        requested, measured, previous, max_water_c=40
    ) is expected


@pytest.mark.parametrize("limit", [19, 61, float("nan"), float("inf")])
def test_air_coil_water_limit_rejects_invalid_configuration(limit):
    config = _config()
    config["zones"]["living_room"]["air_coil_heating_max_water_c"] = limit
    with pytest.raises(vol.Invalid):
        thermozona.CONFIG_SCHEMA({"thermozona": config})


@pytest.mark.asyncio
async def test_air_coil_warm_water_configuration_restores_heating(fake_hass):
    from custom_components.thermozona import climate
    from custom_components.thermozona.hot_water import HotWaterManager

    config = _config(heat_pump_mode="sensor.mode")
    config["zones"]["living_room"].update(
        zone_type="air_coil", air_coil_heating_max_water_c=40,
    )
    config = thermozona.CONFIG_SCHEMA({"thermozona": config})["thermozona"]
    controller = HeatPumpController(fake_hass, config)
    controller.hot_water = HotWaterManager(
        fake_hass, {
            "active_sensors": ["binary_sensor.dhw"],
            "demand_entity": "input_boolean.dhw",
        }
    )
    fake_hass.data["thermozona"] = {
        "entry-1": config, "controllers": {"entry-1": controller},
    }
    entities = []
    await climate.async_setup_entry(
        fake_hass, SimpleNamespace(entry_id="entry-1"), entities.extend
    )
    thermostat = entities[0]
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.outside", "-2")
    fake_hass.states.set("sensor.living", "19.5")
    fake_hass.states.set("sensor.thermozona_flow_temperature", "32")
    fake_hass.states.set("sensor.heatpump_heating_out", "32")
    fake_hass.states.set("switch.zone_1", "off")
    fake_hass.states.set("binary_sensor.dhw", "off")
    fake_hass.states.set("input_boolean.dhw", "off")
    await thermostat.async_set_temperature(**{ATTR_TEMPERATURE: 24.5})
    assert fake_hass.states.get("switch.zone_1").state == "on"
    assert thermostat.extra_state_attributes["air_coil_heating_max_water_c"] == 40

    # Native hot-water priority and residual hot water still close the coil.
    fake_hass.states.set("binary_sensor.dhw", "on")
    await thermostat._control_heating()
    assert fake_hass.states.get("switch.zone_1").state == "off"
    fake_hass.states.set("binary_sensor.dhw", "off")
    for water, expected in [(50, "off"), (39, "off"), (38, "on")]:
        fake_hass.states.set("sensor.heatpump_heating_out", str(water))
        await thermostat._control_heating()
        assert fake_hass.states.get("switch.zone_1").state == expected

    await thermostat.async_set_hvac_mode(HVACMode.OFF)
    assert fake_hass.states.get("switch.zone_1").state == "off"
    fake_hass.states.set("sensor.mode", "cool")
    fake_hass.states.set("sensor.living", "26")
    fake_hass.states.set("sensor.heatpump_heating_out", "45")
    await thermostat.async_set_hvac_mode(HVACMode.AUTO)
    assert fake_hass.states.get("switch.zone_1").state == "on"
    assert thermostat._attr_hvac_action == HVACAction.COOLING


@pytest.mark.asyncio
async def test_air_coil_heating_reopens_only_after_water_cools(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    thermostat = _create_thermostat(fake_hass, controller, zone_type="air_coil")
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.living", "19")
    fake_hass.states.set("switch.zone_1", "off")
    fake_hass.states.set("sensor.thermozona_flow_temperature", "24")

    for water, expected in [(27, "off"), (26, "off"), (25, "on")]:
        fake_hass.states.set("sensor.heatpump_heating_out", str(water))
        await thermostat.async_set_temperature(**{ATTR_TEMPERATURE: 21})
        assert fake_hass.states.get("switch.zone_1").state == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("mode", "room_temperature", "water_temperature", "expected"),
    [
        ("heat", "19", "24", "on"),
        ("heat", "19", "27", "off"),
        ("heat", "19", "unavailable", "off"),
        ("cool", "24", "27", "on"),
    ],
)
async def test_air_coil_platform_uses_configured_water_sensors(
    fake_hass, mode, room_temperature, water_temperature, expected
):
    from custom_components.thermozona import climate

    config = _config(heat_pump_mode="sensor.mode")
    config["zones"]["living_room"].update(
        zone_type="air_coil",
        air_coil_requested_water_sensor="sensor.custom_requested",
        air_coil_measured_water_sensor="sensor.custom_measured",
    )
    config = thermozona.CONFIG_SCHEMA({"thermozona": config})["thermozona"]
    controller = HeatPumpController(fake_hass, config)
    fake_hass.data["thermozona"] = {
        "entry-1": config,
        "controllers": {"entry-1": controller},
    }
    entities = []
    await climate.async_setup_entry(
        fake_hass, SimpleNamespace(entry_id="entry-1"), entities.extend
    )
    thermostat = entities[0]
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.outside", "10" if mode == "heat" else "30")
    fake_hass.states.set("sensor.living", room_temperature)
    fake_hass.states.set("switch.zone_1", "off")
    fake_hass.states.set("sensor.thermozona_flow_temperature", "100")
    fake_hass.states.set("sensor.heatpump_heating_out", "100")
    fake_hass.states.set("sensor.custom_requested", "24")
    fake_hass.states.set("sensor.custom_measured", water_temperature)

    await thermostat.async_set_temperature(**{ATTR_TEMPERATURE: 21})

    assert fake_hass.states.get("switch.zone_1").state == expected
    expected_action = (
        HVACAction.HEATING if mode == "heat" else HVACAction.COOLING
    )
    if expected == "off":
        expected_action = HVACAction.IDLE
    assert thermostat._attr_hvac_action == expected_action
    await controller.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("restored", [2.5, None, 11.0, -11.0, float("nan")])
async def test_flow_curve_offset_restores_only_valid_values(fake_hass, restored):
    controller = HeatPumpController(fake_hass, _config(flow_curve_offset=1.5))
    number = ThermozonaFlowCurveOffsetNumber("entry-1", controller)
    number.async_get_last_number_data = AsyncMock(
        return_value=SimpleNamespace(native_value=restored)
    )

    await number.async_added_to_hass()

    assert number.native_value == (2.5 if restored == 2.5 else 1.5)
    assert controller.get_flow_curve_offset() == number.native_value


def test_refresh_entry_config_resets_ui_override(fake_hass):
    controller = HeatPumpController(fake_hass, _config(flow_curve_offset=2.0))
    controller.set_flow_curve_offset(5.0)

    controller.refresh_entry_config(_config(flow_curve_offset=0.0))

    assert controller.get_flow_curve_offset() == 0.0


def test_runtime_flow_curve_override_is_available(fake_hass):
    controller = HeatPumpController(fake_hass, _config(flow_curve_offset=2.0))

    controller.set_flow_curve_offset(5.0)

    assert controller.get_flow_curve_offset() == 5.0


def test_controller_keeps_auto_mode(fake_hass):
    controller = HeatPumpController(fake_hass, _config())

    controller.set_mode_value("auto")

    assert controller.get_operation_mode() == "auto"


def test_pwm_control_mode_is_available(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "pwm-zone",
        ["switch.zone_pwm"],
        "sensor.zone_pwm",
        controller,
        hysteresis=0.2,
        control_mode="pwm",
        pwm_cycle_time=15,
        pwm_min_on_time=3,
        pwm_min_off_time=3,
        pwm_kp=30.0,
        pwm_ki=2.0,
        pwm_actuator_delay=3,
    )

    assert thermostat.control_mode == "pwm"


def test_mode_select_options_are_stable(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    select = ThermozonaHeatPumpModeSelect(
        "entry-1",
        controller,
    )

    assert select._attr_options == ["auto", "heat", "cool", "off"]


@pytest.mark.asyncio
async def test_mode_select_restores_before_releasing_startup_guard(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    controller.begin_platform_setup()
    number = DummyNumber()
    controller.register_flow_temperature_number(number)
    select = ThermozonaHeatPumpModeSelect("entry-1", controller)
    select.entity_id = "select.mode"
    select.async_get_last_state = AsyncMock(return_value=SimpleNamespace(state="cool"))

    await select.async_added_to_hass()

    assert select._attr_current_option == "cool"
    assert controller.get_operation_mode() == "cool"


@pytest.mark.asyncio
async def test_cooling_strategy_restores_and_blocks_floor_zones(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    controller._async_refresh_after_strategy_change = AsyncMock()
    tasks = []

    def create_task(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    fake_hass.async_create_task = create_task
    select = ThermozonaZoneStrategySelect("entry-1", controller)
    select.async_get_last_state = AsyncMock(
        return_value=SimpleNamespace(state="air_coil_only")
    )

    await select.async_added_to_hass()
    await asyncio.gather(*tasks)

    assert select._attr_current_option == "air_coil_only"
    assert controller.should_suppress_floor_cooling(
        zone_type="floor", target=21, current=24,
        floor_material=None, cooling_dewpoint_margin=None,
    )
    with pytest.raises(ValueError):
        await select.async_select_option("invalid")
    await select.async_select_option("auto")
    await asyncio.gather(*tasks)
    assert not controller.is_air_coil_only_override_enabled()


@pytest.mark.asyncio
async def test_pwm_zones_get_different_stagger_offsets(fake_hass):
    controller = HeatPumpController(fake_hass, _config())

    zone_a = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "zone-a",
        ["switch.zone_a"],
        "sensor.zone_a",
        controller,
        hysteresis=0.2,
        control_mode="pwm",
        pwm_cycle_time=15,
        pwm_min_on_time=3,
        pwm_min_off_time=3,
        pwm_kp=30.0,
        pwm_ki=2.0,
        pwm_actuator_delay=3,
    )
    zone_b = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "zone-b",
        ["switch.zone_b"],
        "sensor.zone_b",
        controller,
        hysteresis=0.2,
        control_mode="pwm",
        pwm_cycle_time=15,
        pwm_min_on_time=3,
        pwm_min_off_time=3,
        pwm_kp=30.0,
        pwm_ki=2.0,
        pwm_actuator_delay=3,
    )
    zone_c = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "zone-c",
        ["switch.zone_c"],
        "sensor.zone_c",
        controller,
        hysteresis=0.2,
        control_mode="pwm",
        pwm_cycle_time=15,
        pwm_min_on_time=3,
        pwm_min_off_time=3,
        pwm_kp=30.0,
        pwm_ki=2.0,
        pwm_actuator_delay=3,
    )

    controller.register_thermostat(zone_a)
    controller.register_thermostat(zone_b)
    controller.register_thermostat(zone_c)

    assert controller.get_pwm_zone_info(zone_a) == (0, 3)
    assert controller.get_pwm_zone_info(zone_b) == (1, 3)
    assert controller.get_pwm_zone_info(zone_c) == (2, 3)


@pytest.mark.asyncio
async def test_pwm_stagger_offset_produces_different_cycle_starts(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    zone_a = _create_pwm_thermostat(fake_hass, controller)
    zone_b = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "pwm-zone-b",
        ["switch.zone_pwm_b"],
        "sensor.zone_pwm_b",
        controller,
        hysteresis=0.2,
        control_mode="pwm",
        pwm_cycle_time=15,
        pwm_min_on_time=3,
        pwm_min_off_time=3,
        pwm_kp=30.0,
        pwm_ki=2.0,
        pwm_actuator_delay=3,
    )

    controller.register_thermostat(zone_a)
    controller.register_thermostat(zone_b)
    zone_a._pwm_zone_index, zone_a._pwm_zone_count = controller.get_pwm_zone_info(zone_a)
    zone_b._pwm_zone_index, zone_b._pwm_zone_count = controller.get_pwm_zone_info(zone_b)

    now = datetime(2024, 1, 1, 12, 7, 42, tzinfo=timezone.utc)
    start_a = zone_a._get_aligned_pwm_cycle_start(now)
    start_b = zone_b._get_aligned_pwm_cycle_start(now)

    assert start_a != start_b


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", [HVACMode.HEAT, HVACMode.COOL])
async def test_shared_pwm_aligns_zones_without_changing_duty(fake_hass, mode):
    controller = HeatPumpController(fake_hass, _config(pwm_staggering=False))
    zone_a = _create_pwm_thermostat(fake_hass, controller)
    zone_b = _create_pwm_thermostat(fake_hass, controller)
    controller.register_thermostat(zone_a)
    controller.register_thermostat(zone_b)
    now = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
    start_a = zone_a._get_aligned_pwm_cycle_start(now)
    start_b = zone_b._get_aligned_pwm_cycle_start(now)
    assert start_a == start_b == now
    zone_a._calculate_pwm_duty = Mock(return_value=20)
    zone_b._calculate_pwm_duty = Mock(return_value=60)
    for zone in [zone_a, zone_b]:
        zone._start_new_pwm_cycle(20, mode, now, now, False)
    assert zone_a._pwm_on_time == timedelta(minutes=6)
    assert zone_b._pwm_on_time == timedelta(minutes=12)
    assert zone_a._attr_target_temperature == 20
    assert zone_b._attr_target_temperature == 20

    controller.refresh_entry_config(_config(pwm_staggering=True))
    assert zone_a._get_aligned_pwm_cycle_start(now) != zone_b._get_aligned_pwm_cycle_start(now)


@pytest.mark.asyncio
async def test_pwm_stagger_covers_full_cycle(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    zones = []
    for idx in range(4):
        zone = ThermozonaThermostat(
            fake_hass,
            "entry-1",
            f"zone-{idx}",
            [f"switch.zone_{idx}"],
            f"sensor.zone_{idx}",
            controller,
            hysteresis=0.2,
            control_mode="pwm",
            pwm_cycle_time=16,
            pwm_min_on_time=3,
            pwm_min_off_time=3,
            pwm_kp=30.0,
            pwm_ki=2.0,
            pwm_actuator_delay=3,
        )
        zones.append(zone)
        controller.register_thermostat(zone)

    offsets = []
    for zone in zones:
        zone._pwm_zone_index, zone._pwm_zone_count = controller.get_pwm_zone_info(zone)
        offsets.append(int(zone._pwm_zone_index * 16 * 60 / zone._pwm_zone_count))

    offsets.sort()
    expected_spacing = 16 * 60 / len(zones)
    spacings = [offsets[i + 1] - offsets[i] for i in range(len(offsets) - 1)]

    assert all(abs(spacing - expected_spacing) <= 1 for spacing in spacings)


@pytest.mark.asyncio
async def test_bang_bang_zones_do_not_get_pwm_index(fake_hass):
    controller = HeatPumpController(fake_hass, _config())

    pwm_zone = _create_pwm_thermostat(fake_hass, controller)
    bang_zone = ThermozonaThermostat(
        fake_hass,
        "entry-1",
        "bang-zone",
        ["switch.zone_bang"],
        "sensor.zone_bang",
        controller,
        hysteresis=0.2,
        control_mode="bang_bang",
        pwm_cycle_time=15,
        pwm_min_on_time=3,
        pwm_min_off_time=3,
        pwm_kp=30.0,
        pwm_ki=2.0,
        pwm_actuator_delay=3,
    )

    controller.register_thermostat(pwm_zone)
    controller.register_thermostat(bang_zone)

    assert controller.get_pwm_zone_info(pwm_zone) == (0, 1)
    assert controller.get_pwm_zone_info(bang_zone) == (0, 0)


def test_pwm_actuator_delay_extends_on_time(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)
    thermostat._pwm_actuator_delay_minutes = 3
    thermostat._calculate_pwm_duty = lambda *args, **kwargs: 20.0

    now = datetime.now(timezone.utc)
    cycle_start = thermostat._get_aligned_pwm_cycle_start(now)
    thermostat._start_new_pwm_cycle(19.0, HVACMode.HEAT, now, cycle_start, False)

    assert thermostat._pwm_on_time == timedelta(minutes=6)


def test_pwm_actuator_delay_zero_duty_stays_zero(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)
    thermostat._pwm_actuator_delay_minutes = 3
    thermostat._calculate_pwm_duty = lambda *args, **kwargs: 0.0

    now = datetime.now(timezone.utc)
    cycle_start = thermostat._get_aligned_pwm_cycle_start(now)
    thermostat._start_new_pwm_cycle(25.0, HVACMode.HEAT, now, cycle_start, False)

    assert thermostat._pwm_on_time == timedelta()


def test_pwm_actuator_delay_clamped_to_preserve_minimum_off(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)
    thermostat._pwm_actuator_delay_minutes = 3
    thermostat._calculate_pwm_duty = lambda *args, **kwargs: 95.0

    now = datetime.now(timezone.utc)
    cycle_start = thermostat._get_aligned_pwm_cycle_start(now)
    thermostat._start_new_pwm_cycle(19.0, HVACMode.HEAT, now, cycle_start, False)

    assert thermostat._pwm_on_time == timedelta(
        minutes=thermostat._pwm_cycle_time_minutes - thermostat._pwm_min_off_time_minutes
    )


def test_pwm_actuator_delay_default_value(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_pwm_thermostat(fake_hass, controller)

    assert thermostat._pwm_actuator_delay_minutes == 3


# Price-aware house charging.

def _price_response(start, hourly_prices, quarters=False):
    rows = []
    for index, price in enumerate(hourly_prices):
        for quarter in range(4 if quarters else 1):
            rows.append({
                "start_time": (start + timedelta(hours=index, minutes=quarter * 15)).isoformat(),
                "price": price,
            })
    return {"prices": {"home": rows}}


@pytest.mark.parametrize("quarters", [False, True])
def test_price_plan_selects_contiguous_cheap_block_before_peak(quarters):
    now = datetime(2026, 11, 7, tzinfo=timezone.utc)
    slots = parse_prices(_price_response(now, [0.4, 0.4, 0.1, 0.1, 0.1] + [0.4] * 30, quarters))
    window = choose_charge_window(slots, now)
    assert window.start == now + timedelta(hours=2)
    assert window.end == now + timedelta(hours=5)
    assert window.price == pytest.approx(0.1)
    assert window.following_price == pytest.approx(0.4)


def test_price_plan_requires_spread_and_complete_future_prices():
    now = datetime(2026, 11, 7, tzinfo=timezone.utc)
    flat = parse_prices(_price_response(now, [0.3] * 24))
    assert choose_charge_window(flat, now) is None
    incomplete = parse_prices(_price_response(now, [0.1, 0.1, 0.1, 0.4]))
    assert choose_charge_window(incomplete, now) is None


def test_price_plan_accepts_negative_prices_and_duration_weights():
    now = datetime(2026, 11, 7, tzinfo=timezone.utc)
    slots = parse_prices(_price_response(now, [-0.1] * 3 + [0.3] * 12))
    assert choose_charge_window(slots, now).price == pytest.approx(-0.1)
    weighted = [PriceSlot(now, now + timedelta(minutes=15), 0.1),
                PriceSlot(now + timedelta(minutes=15), now + timedelta(hours=1), 0.3)]
    assert average_price(weighted, now, now + timedelta(hours=1)) == pytest.approx(0.25)
    assert average_price(weighted, now, now + timedelta(hours=2)) is None


@pytest.mark.parametrize("bad", ["nan", "inf", "missing", "duplicate", "naive", "multiple_homes"])
def test_price_parser_rejects_unsafe_or_ambiguous_data(bad):
    now = datetime(2026, 11, 7, tzinfo=timezone.utc)
    data = _price_response(now, [0.1] * 12, quarters=True)
    rows = data["prices"]["home"]
    if bad in {"nan", "inf"}:
        rows[0]["price"] = bad
    elif bad == "missing":
        rows.pop(3)
    elif bad == "duplicate":
        rows.append(rows[0])
    elif bad == "naive":
        rows[0]["start_time"] = "2026-11-07T00:00:00"
    else:
        data["prices"]["other"] = rows
    with pytest.raises(ValueError):
        parse_prices(data)


def test_price_parser_handles_clock_change_using_utc_intervals():
    data = {"prices": {"home": [
        {"start_time": "2026-10-25T02:00:00+02:00", "price": 0.1},
        {"start_time": "2026-10-25T02:00:00+01:00", "price": 0.2},
        {"start_time": "2026-10-25T03:00:00+01:00", "price": 0.3},
    ]}}
    slots = parse_prices(data)
    assert all(slot.end - slot.start == timedelta(hours=1) for slot in slots)
    assert slots[0].end == slots[1].start


@pytest.mark.asyncio
async def test_price_manager_preview_auto_expiry_and_failed_fetch(fake_hass, monkeypatch):
    clock = SimpleNamespace(now=datetime(2026, 11, 7, tzinfo=timezone.utc))
    monkeypatch.setattr(price_module, "datetime", SimpleNamespace(
        now=lambda _tz: clock.now, fromisoformat=datetime.fromisoformat
    ))
    response = _price_response(clock.now, [0.1] * 3 + [0.4] * 30, quarters=True)
    fake_hass.services.async_call = AsyncMock(return_value=response)
    manager = PriceChargingManager(fake_hass, {"mode": "preview"}, Mock())
    await manager.async_start()
    assert manager.state == "preview"
    assert manager.attributes["planned_state"] == "charging"
    assert manager.boost == 0
    await manager.async_set_mode("auto")
    assert manager.boost == 0.5
    original = manager.window
    clock.now += timedelta(minutes=30)
    await manager.async_refresh()
    assert manager.window == original
    clock.now += timedelta(hours=3)
    assert manager.boost == 0
    assert manager.state == "coasting"
    fake_hass.services.async_call.side_effect = RuntimeError("provider offline")
    await manager.async_refresh()
    assert manager.state == "unavailable"
    assert manager.boost == 0
    await manager.async_stop()
    assert manager.state == "off"


@pytest.mark.asyncio
async def test_price_manager_does_not_apply_response_after_disabled(fake_hass):
    now = datetime.now(timezone.utc)
    started, resume = asyncio.Event(), asyncio.Event()
    async def fetch(*args, **kwargs):
        started.set()
        await resume.wait()
        return _price_response(now, [0.1] * 3 + [0.4] * 12)
    fake_hass.services.async_call = fetch
    manager = PriceChargingManager(fake_hass, {"mode": "auto"}, Mock())
    task = asyncio.create_task(manager.async_refresh())
    await started.wait()
    stop = asyncio.create_task(manager.async_set_mode("off"))
    await asyncio.sleep(0)
    resume.set()
    await asyncio.gather(task, stop)
    assert manager.boost == 0
    assert manager.window is None


@pytest.mark.parametrize("mode,zone_type,opt_in,expected", [
    ("heat", "floor", True, 0.5),
    ("heat", "floor", False, 0),
    ("heat", "air_coil", True, 0),
    ("cool", "floor", True, 0),
    ("off", "floor", True, 0),
])
def test_price_headroom_only_applies_to_opted_in_heating_floors(fake_hass, mode, zone_type, opt_in, expected):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", mode)
    now = datetime.now(timezone.utc)
    manager = controller.price_charging
    manager.mode = "auto"
    manager._slots = [PriceSlot(now - timedelta(hours=1), now + timedelta(hours=4), 0.1)]
    manager.window = ChargeWindow(now - timedelta(minutes=1), now + timedelta(hours=3), 0.1, 0.4)
    thermostat = _create_thermostat(fake_hass, controller, price_charging=opt_in, zone_type=zone_type)
    assert thermostat.price_charging_boost == expected
    assert thermostat._attr_target_temperature == 20
    assert thermostat.effective_target_temperature == 20 + expected


@pytest.mark.asyncio
async def test_price_charging_opens_floor_then_coasts_without_changing_comfort(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.living", "20.1")
    fake_hass.states.set("switch.zone_1", "off")
    thermostat = _create_thermostat(fake_hass, controller, price_charging=True)
    now = datetime.now(timezone.utc)
    manager = controller.price_charging
    manager.mode = "auto"
    manager._slots = [PriceSlot(now - timedelta(hours=1), now + timedelta(hours=4), 0.1)]
    manager.window = ChargeWindow(now - timedelta(minutes=1), now + timedelta(hours=3), 0.1, 0.4)
    await thermostat._control_heating()
    assert fake_hass.states.get("switch.zone_1").state == "on"
    assert thermostat._attr_target_temperature == 20
    assert controller._zone_status["living_room"]["target"] == 20.5
    fake_hass.states.set("sensor.living", "20.5")
    await thermostat._control_heating()
    assert fake_hass.states.get("switch.zone_1").state == "off"
    manager.mode = "off"
    await thermostat._control_heating()
    assert thermostat.effective_target_temperature == 20
    assert thermostat._attr_target_temperature == 20
    await thermostat.async_turn_off()
    manager.mode = "auto"
    assert thermostat.price_charging_boost == 0
    await controller.async_shutdown()


@pytest.mark.parametrize("field,value", [("boost_c", "nan"), ("charge_hours", 0), ("mode", "force")])
def test_price_schema_rejects_invalid_configuration(field, value):
    with pytest.raises(vol.Invalid):
        thermozona.CONFIG_SCHEMA({"thermozona": _config(price_charging={field: value})})


@pytest.mark.asyncio
async def test_price_pwm_recalculates_demand_when_charge_ends(fake_hass, monkeypatch):
    from custom_components.thermozona import thermostat as thermostat_module
    now = datetime(2026, 11, 7, 12, tzinfo=timezone.utc)
    monkeypatch.setattr(thermostat_module, "datetime", SimpleNamespace(now=lambda _tz: now))
    monkeypatch.setattr(price_module, "datetime", SimpleNamespace(now=lambda _tz: now))
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.living", "20.1")
    fake_hass.states.set("switch.zone_1", "off")
    thermostat = _create_thermostat(fake_hass, controller, control_mode="pwm", price_charging=True)
    manager = controller.price_charging
    manager.mode = "auto"
    manager._slots = [PriceSlot(now - timedelta(hours=1), now + timedelta(hours=4), 0.1)]
    manager.window = ChargeWindow(now - timedelta(minutes=1), now + timedelta(hours=3), 0.1, 0.4)
    await thermostat._control_heating()
    assert thermostat._pwm_duty_cycle > 0
    assert controller._zone_status["living_room"]["target"] == 20.5
    manager.mode = "off"
    await thermostat._control_heating()
    assert thermostat._pwm_duty_cycle == 0
    assert fake_hass.states.get("switch.zone_1").state == "off"
    assert thermostat._attr_target_temperature == 20
    await controller.async_shutdown()


@pytest.mark.parametrize("outside", ["19", "unavailable"])
def test_price_charging_respects_automatic_heating_lockout(fake_hass, outside):
    controller = HeatPumpController(fake_hass, _config())
    now = datetime.now(timezone.utc)
    manager = controller.price_charging
    manager.mode = "auto"
    manager._slots = [PriceSlot(now - timedelta(hours=1), now + timedelta(hours=4), 0.1)]
    manager.window = ChargeWindow(now - timedelta(minutes=1), now + timedelta(hours=3), 0.1, 0.4)
    fake_hass.states.set("sensor.outside", outside)
    thermostat = _create_thermostat(fake_hass, controller, price_charging=True)
    assert thermostat.price_charging_boost == 0


@pytest.mark.asyncio
async def test_default_price_charging_does_not_fetch_and_removes_timer(fake_hass, monkeypatch):
    remove = Mock()
    monkeypatch.setattr(price_module, "async_track_time_interval", Mock(return_value=remove))
    fake_hass.services.async_call = AsyncMock()
    manager = PriceChargingManager(fake_hass, {}, Mock())
    await manager.async_start()
    fake_hass.services.async_call.assert_not_called()
    await manager.async_stop()
    remove.assert_called_once()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,temperature,expected', [('monitor','49.9',False),('auto','unavailable',False),('auto','49.9',True)])
async def test_hot_water_respects_monitor_and_sensor_validity(fake_hass,mode,temperature,expected):
    from custom_components.thermozona.hot_water import HotWaterManager
    now=datetime.now(timezone.utc)
    config={'mode':mode,'temperature_sensor':'sensor.tank','soc_sensor':'sensor.soc',
            'demand_entity':'input_boolean.dhw','source_entity':'input_select.source',
            'last_off_entity':'input_datetime.off','started_at_entity':'input_datetime.start',
            'start_service':'input_boolean.turn_on','stop_service':'input_boolean.turn_off',
            'start_data':{'entity_id':'input_boolean.dhw'},'stop_data':{'entity_id':'input_boolean.dhw'}}
    manager=HotWaterManager(fake_hass,config)
    manager._prices.async_refresh=AsyncMock()
    manager._prices._slots=[PriceSlot(now-timedelta(hours=1),now+timedelta(hours=3),.1)]
    manager.window=ChargeWindow(now-timedelta(minutes=1),now+timedelta(hours=1),.1,.1)
    for entity,value in [('sensor.tank',temperature),('sensor.soc','24'),('input_boolean.dhw','off'),('input_select.source','none'),('input_datetime.off',''),('input_datetime.start','')]:
        fake_hass.states.set(entity,value)
    fake_hass.states.get('input_datetime.off').attributes={'timestamp':now.timestamp()-18000}
    fake_hass.states.get('input_datetime.start').attributes={'timestamp':now.timestamp()-86400}
    fake_hass.services.async_call=AsyncMock()
    await manager.async_refresh()
    assert manager._owned is expected
    if expected:
        assert manager.state=='requested'
        fake_hass.states.set('input_boolean.dhw','on')
        fake_hass.states.set('input_select.source','price')
        await manager.async_refresh()
        assert manager._owned
        manager.window=ChargeWindow(now-timedelta(hours=2),now-timedelta(minutes=1),.1,.1)
        await manager.async_refresh()
        assert not manager._owned
        assert any(c.args[1]=='turn_off' for c in fake_hass.services.async_call.call_args_list)
    else:
        fake_hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
async def test_price_and_hot_water_select_listener_lifecycle(fake_hass):
    from custom_components.thermozona.select import ThermozonaPriceChargingSelect,ThermozonaHotWaterSelect
    from custom_components.thermozona.hot_water import HotWaterManager
    controller=HeatPumpController(fake_hass,_config())
    controller.hot_water=HotWaterManager(fake_hass,{"mode":"monitor"})
    for cls,manager in [(ThermozonaPriceChargingSelect,controller.price_charging),(ThermozonaHotWaterSelect,controller.hot_water)]:
        entity=cls("entry-1",controller)
        await entity.async_added_to_hass()
        manager._notify()
        assert entity._attr_current_option==manager.mode
        await entity.async_will_remove_from_hass()
        assert not manager._listeners


@pytest.mark.asyncio
@pytest.mark.parametrize('demand,active,blocked',[('on','off',True),('off','on',True),('off','unknown',True),('off','off',False)])
async def test_boiler_priority_blocks_cv_until_actual_boiler_is_idle(fake_hass,demand,active,blocked):
    from custom_components.thermozona.hot_water import HotWaterManager
    controller=HeatPumpController(fake_hass,_config(heat_pump_mode='sensor.mode'))
    controller.hot_water=HotWaterManager(fake_hass,{'demand_entity':'input_boolean.dhw','active_sensors':['binary_sensor.dhw']})
    fake_hass.states.set('input_boolean.dhw',demand)
    fake_hass.states.set('binary_sensor.dhw',active)
    fake_hass.states.set('sensor.mode','heat')
    thermostat=_create_thermostat(fake_hass,controller)
    assert controller.space_heating_suspended is blocked
    assert thermostat._resolve_effective_mode('heat')==(HVACMode.OFF if blocked else HVACMode.HEAT)
    assert thermostat._resolve_effective_mode('cool')==(HVACMode.OFF if blocked else HVACMode.COOL)
    if blocked:
        fake_hass.states.set('switch.zone_1','on')
        await controller.async_update_heat_pump_state()
        assert controller._pump_state=='idle'
        assert controller._last_flow_factors['command_active'] is False
    assert thermostat._attr_target_temperature==20


def test_house_charge_window_excludes_reserved_boiler_time():
    now=datetime(2026,11,7,tzinfo=timezone.utc)
    slots=parse_prices(_price_response(now,[.4,.4,.1,.1,.1,.2,.2,.2]+[.5]*20))
    blocked=(now+timedelta(hours=3),now+timedelta(hours=4))
    window=choose_charge_window(slots,now,excluded_windows=[blocked])
    assert window is not None
    assert window.end<=blocked[0] or window.start>=blocked[1]


@pytest.mark.asyncio
async def test_absence_schedule_lowers_office_target_and_prevents_price_charging(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("sensor.living", "19.5")
    fake_hass.states.set("switch.zone_1", "on")
    fake_hass.states.set("schedule.work", "on")
    now = datetime.now(timezone.utc)
    manager = controller.price_charging
    manager.mode = "auto"
    manager._slots = [PriceSlot(now-timedelta(hours=1), now+timedelta(hours=4), .1)]
    manager.window = ChargeWindow(now-timedelta(minutes=1), now+timedelta(hours=3), .1, .4)
    thermostat = _create_thermostat(fake_hass, controller, control_mode="pwm",
        price_charging=True, setback_schedule="schedule.work", setback_c=1)
    thermostat._pwm_integral = 100
    await thermostat._control_heating()
    assert thermostat._attr_target_temperature == 20
    assert thermostat.target_temperature == 20
    assert thermostat.scheduled_target_temperature == 19
    assert thermostat.extra_state_attributes["scheduled_target_temperature"] == 19
    assert thermostat.effective_target_temperature == 19
    assert thermostat.price_charging_boost == 0
    assert fake_hass.states.get("switch.zone_1").state == "off"
    fake_hass.states.set("schedule.work", "off")
    await thermostat._control_heating()
    assert thermostat.target_temperature == 20
    assert thermostat.effective_target_temperature == 20.5
    assert thermostat.extra_state_attributes["comfort_temperature"] == 20
    await controller.async_shutdown()


def test_schedule_does_not_lower_cooling_target_or_enable_an_off_zone(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("schedule.work", "on")
    fake_hass.states.set("sensor.mode", "cool")
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work")
    assert thermostat.target_temperature == 20
    fake_hass.states.set("sensor.mode", "heat")
    thermostat._manual_mode = HVACMode.OFF
    assert thermostat.target_temperature == 20
    assert thermostat.price_charging_boost == 0


@pytest.mark.asyncio
async def test_heating_setback_does_not_create_automatic_cooling_demand(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    fake_hass.states.set("schedule.work", "on")
    fake_hass.states.set("sensor.outside", "25")
    fake_hass.states.set("sensor.living", "19.5")
    fake_hass.states.set("switch.zone_1", "off")
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work")
    await thermostat._control_heating()
    assert controller.determine_auto_mode() == HVACMode.OFF
    assert fake_hass.states.get("switch.zone_1").state == "off"
    fake_hass.states.set("sensor.living", "21")
    await thermostat._control_heating()
    assert controller.determine_auto_mode() == HVACMode.COOL
    assert thermostat.target_temperature == 20
    await controller.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("setback", [0.5, 1.0])
@pytest.mark.parametrize("initial_schedule", ["on", "off"])
async def test_editing_base_is_independent_of_schedule(fake_hass, setback, initial_schedule):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("schedule.work", initial_schedule)
    fake_hass.states.set("sensor.living", "20")
    thermostat = _create_thermostat(fake_hass, controller,
        setback_schedule="schedule.work", setback_c=setback)
    for schedule in [initial_schedule, "off", "on", "off"]:
        fake_hass.states.set("schedule.work", schedule)
        await thermostat.async_set_temperature(temperature=20.5)
        assert thermostat.target_temperature == 20.5
        assert thermostat.extra_state_attributes["comfort_temperature"] == 20.5
        adjusted = 20.5 - setback if schedule == "on" else 20.5
        assert thermostat.scheduled_target_temperature == adjusted
        assert thermostat.effective_target_temperature == adjusted
    await controller.async_shutdown()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,manual", [
    ("heat", HVACMode.OFF), ("cool", HVACMode.AUTO), ("off", HVACMode.AUTO),
])
async def test_editing_base_in_cooling_or_off_preserves_setting(fake_hass, mode, manual):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("schedule.work", "on")
    fake_hass.states.set("sensor.living", "20")
    thermostat = _create_thermostat(fake_hass, controller,
        setback_schedule="schedule.work", setback_c=0.5)
    thermostat._manual_mode = manual
    await thermostat.async_set_temperature(temperature=21)
    assert thermostat.target_temperature == 21
    assert thermostat.extra_state_attributes["comfort_temperature"] == 21
    assert thermostat._manual_mode == manual
    if mode == "cool" or manual == HVACMode.OFF:
        assert thermostat.effective_target_temperature == 21
    await controller.async_shutdown()


@pytest.mark.asyncio
async def test_editing_base_during_price_boost_keeps_boost_separate(fake_hass):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.living", "20")
    now = datetime.now(timezone.utc)
    manager = controller.price_charging
    manager.mode = "auto"
    manager._slots = [PriceSlot(now-timedelta(hours=1), now+timedelta(hours=4), .1)]
    manager.window = ChargeWindow(now-timedelta(minutes=1), now+timedelta(hours=3), .1, .4)
    thermostat = _create_thermostat(fake_hass, controller, price_charging=True)
    await thermostat.async_set_temperature(temperature=20.5)
    assert thermostat.target_temperature == 20.5
    assert thermostat.scheduled_target_temperature == 20.5
    assert thermostat.effective_target_temperature == 21
    manager.mode = "off"
    assert thermostat.target_temperature == 20.5
    assert thermostat.effective_target_temperature == 20.5
    await controller.async_shutdown()


def _smart_hot_water_config():
    return {"mode": "auto", "temperature_sensor": "sensor.tank", "soc_sensor": "sensor.soc",
            "demand_entity": "input_boolean.dhw", "source_entity": "input_select.source",
            "last_off_entity": "input_datetime.off", "started_at_entity": "input_datetime.start",
            "start_service": "input_boolean.turn_on", "stop_service": "input_boolean.turn_off",
            "start_data": {"entity_id": "input_boolean.dhw"}, "stop_data": {"entity_id": "input_boolean.dhw"},
            "smart_charging": {"target_entity": "input_number.target", "normal_temperature": 50,
                "max_temperature": 55, "thermal_model": {"charge_cop": 2.5, "normal_cop": 3,
                    "loss_percent_per_hour": 1, "min_saving_percent": 5}}}


@pytest.mark.asyncio
@pytest.mark.parametrize("soc", ["24", "unavailable"])
async def test_smart_hot_water_charges_before_learned_use_and_stops_at_bounded_target(fake_hass, monkeypatch, soc):
    from custom_components.thermozona import hot_water as module
    from custom_components.thermozona.thermal_planning import UsagePeriod, UsageProfile
    clock = SimpleNamespace(now=datetime(2026, 11, 7, 4, tzinfo=timezone.utc))
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _tz: clock.now))
    manager = module.HotWaterManager(fake_hass, _smart_hot_water_config())
    manager._prices.async_refresh = AsyncMock()
    manager._prices._slots = [PriceSlot(clock.now+timedelta(hours=i),clock.now+timedelta(hours=i+1),
        .1 if i < 1 else .4) for i in range(12)]
    manager._usage = UsageProfile((UsagePeriod(7*60, 8, 5),), 7, 5)
    manager._usage_updated = clock.now
    for entity, value in [("sensor.tank", "49.8"), ("sensor.soc", soc),
                          ("input_boolean.dhw", "off"), ("input_select.source", "none"),
                          ("input_number.target", "50"), ("input_datetime.off", ""), ("input_datetime.start", "")]:
        fake_hass.states.set(entity, value)
    fake_hass.states.get("input_datetime.off").attributes = {"timestamp": clock.now.timestamp()-18000}
    fake_hass.states.get("input_datetime.start").attributes = {"timestamp": clock.now.timestamp()-86400}
    await manager.async_refresh()
    assert manager._owned
    assert 50 < manager._active_target <= 55
    assert manager.window.end <= manager.window.use_time - timedelta(minutes=15)
    assert fake_hass.services.calls[0][:2] == ("input_number", "set_value")
    fake_hass.states.set("sensor.tank", str(manager._active_target))
    fake_hass.states.set("input_select.source", "price")
    await manager.async_refresh()
    assert not manager._owned
    assert any(service == "turn_off" for _, service, _, _ in fake_hass.services.calls)


def _hot_water_start_fixture(fake_hass, monkeypatch, temperature="49.4"):
    """Reproduce a boost with Ecoforest's five-degree startup hysteresis."""
    from custom_components.thermozona import hot_water as module

    clock = SimpleNamespace(now=datetime(2026, 11, 9, 3, 45, tzinfo=timezone.utc))
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _tz: clock.now))
    config = _smart_hot_water_config()
    config["smart_charging"]["start_differential_sensor"] = "sensor.start_delta"
    config["heating_active_sensor"] = "binary_sensor.actual_dhw"
    config["active_sensors"] = ["binary_sensor.actual_dhw", "sensor.bus_dhw"]
    manager = module.HotWaterManager(fake_hass, config)
    manager._prices.async_refresh = AsyncMock()
    manager._prices._slots = [PriceSlot(clock.now, clock.now + timedelta(hours=2), .1)]
    manager._refresh_usage = AsyncMock()
    window = ChargeWindow(clock.now, clock.now + timedelta(hours=1), .1, .4,
                          target_temperature=53.5)
    manager._smart_window = Mock(return_value=window)
    for entity, value in [
        ("sensor.tank", temperature), ("sensor.soc", "24"),
        ("input_boolean.dhw", "off"), ("input_select.source", "none"),
        ("input_number.target", "50"), ("input_datetime.off", ""),
        ("input_datetime.start", ""), ("sensor.start_delta", "5"),
        ("binary_sensor.actual_dhw", "off"), ("sensor.bus_dhw", "0"),
    ]:
        fake_hass.states.set(entity, value)
    fake_hass.states.get("input_datetime.off").attributes = {"timestamp": clock.now.timestamp()-18000}
    fake_hass.states.get("input_datetime.start").attributes = {"timestamp": clock.now.timestamp()-86400}
    return manager, clock


@pytest.mark.asyncio
async def test_hot_water_boost_crosses_native_start_threshold_within_limit(fake_hass, monkeypatch):
    manager, _clock = _hot_water_start_fixture(fake_hass, monkeypatch)
    await manager.async_refresh()

    assert manager._active_target == 55
    assert float(fake_hass.states.get("input_number.target").state) == 55
    assert manager._active_target - 5 > 49.4
    assert manager.blocks_space_heating
    assert manager.attributes["heating_confirmed"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("temperature", ["50", "50.2"])
async def test_hot_water_skips_unreachable_start_without_blocking_rooms(fake_hass, monkeypatch, temperature):
    manager, _clock = _hot_water_start_fixture(fake_hass, monkeypatch, temperature)
    await manager.async_refresh()

    assert manager.state == "waiting_for_start_threshold"
    assert not manager._owned
    assert not manager.blocks_space_heating
    assert fake_hass.services.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("differential,unit", [
    ("unavailable", "°C"), ("nan", "°C"), ("inf", "°C"),
    ("-1", "°C"), ("21", "°C"), ("5", "°F"),
])
async def test_hot_water_skips_invalid_start_differential(fake_hass, monkeypatch, differential, unit):
    manager, _clock = _hot_water_start_fixture(fake_hass, monkeypatch)
    fake_hass.states.set("sensor.start_delta", differential)
    fake_hass.states.get("sensor.start_delta").attributes = {"unit_of_measurement": unit}
    await manager.async_refresh()

    assert manager.state == "start_conditions_unavailable"
    assert not manager.blocks_space_heating
    assert fake_hass.services.calls == []


@pytest.mark.asyncio
async def test_hot_water_releases_unconfirmed_start_and_does_not_retry_same_window(fake_hass, monkeypatch):
    manager, clock = _hot_water_start_fixture(fake_hass, monkeypatch)
    await manager.async_refresh()
    fake_hass.states.set("input_select.source", "price")
    fake_hass.states.set("sensor.bus_dhw", "1")
    clock.now += timedelta(minutes=4)
    await manager.async_refresh()
    assert manager.state == "waiting_for_start"

    clock.now += timedelta(minutes=6)
    await manager.async_refresh()
    assert manager.state == "start_failed"
    assert manager.error == "heating_not_started"
    assert fake_hass.states.get("input_boolean.dhw").state == "off"
    assert not manager._owned
    # A protected gateway can retain demand for its minimum-runtime stop delay.
    assert manager.blocks_space_heating
    fake_hass.states.set("sensor.bus_dhw", "0")
    fake_hass.states.set("input_select.source", "none")
    assert not manager.blocks_space_heating

    writes = len(fake_hass.services.calls)
    clock.now += timedelta(minutes=1)
    await manager.async_refresh()
    assert manager.state == "start_failed"
    assert len(fake_hass.services.calls) == writes


@pytest.mark.asyncio
async def test_hot_water_native_activity_confirms_start_and_target_ends_request(fake_hass, monkeypatch):
    manager, clock = _hot_water_start_fixture(fake_hass, monkeypatch)
    await manager.async_refresh()
    fake_hass.states.set("input_select.source", "price")
    fake_hass.states.set("binary_sensor.actual_dhw", "on")
    clock.now += timedelta(minutes=4)
    await manager.async_refresh()
    assert manager.state == "heating"
    assert manager.attributes["heating_confirmed"] is True

    clock.now += timedelta(minutes=10)
    await manager.async_refresh()
    assert manager._owned
    assert manager.error is None
    fake_hass.states.set("sensor.tank", "55")
    await manager.async_refresh()
    assert not manager._owned
    assert fake_hass.states.get("input_boolean.dhw").state == "off"
    assert manager.attributes["request_started_at"] is None


@pytest.mark.asyncio
async def test_hot_water_does_not_start_without_configured_activity_feedback(fake_hass, monkeypatch):
    manager, _clock = _hot_water_start_fixture(fake_hass, monkeypatch)
    fake_hass.states.set("binary_sensor.actual_dhw", "unavailable")
    await manager.async_refresh()
    assert not manager._owned
    assert fake_hass.services.calls == []


@pytest.mark.asyncio
async def test_hot_water_restarted_pending_request_still_times_out(fake_hass, monkeypatch):
    manager, clock = _hot_water_start_fixture(fake_hass, monkeypatch)
    fake_hass.states.set("input_boolean.dhw", "on")
    fake_hass.states.set("input_select.source", "price")
    fake_hass.states.set("input_number.target", "55")
    fake_hass.states.get("input_datetime.start").attributes = {"timestamp": clock.now.timestamp()-720}
    await manager.async_refresh()
    assert manager.state == "start_failed"
    assert manager.error == "heating_not_started"
    assert fake_hass.states.get("input_boolean.dhw").state == "off"


@pytest.mark.parametrize("activity,blocked", [("off", False), ("on", True), ("unavailable", True)])
def test_hot_water_verification_signal_also_protects_native_priority(fake_hass, activity, blocked):
    from custom_components.thermozona.hot_water import HotWaterManager

    controller = HeatPumpController(fake_hass, _config())
    controller.hot_water = HotWaterManager(fake_hass, {
        "demand_entity": "input_boolean.dhw",
        "heating_active_sensor": "binary_sensor.actual_dhw",
    })
    fake_hass.states.set("input_boolean.dhw", "off")
    fake_hass.states.set("binary_sensor.actual_dhw", activity)
    thermostat = _create_thermostat(fake_hass, controller)
    assert controller.space_heating_suspended is blocked
    for mode in ["heat", "cool"]:
        assert (thermostat._resolve_effective_mode(mode) == HVACMode.OFF) is blocked


@pytest.mark.parametrize("minutes", ["nan", "inf", 4, 31])
def test_hot_water_schema_rejects_invalid_start_timeout(minutes):
    hot_water = _smart_hot_water_config()
    hot_water["start_timeout_minutes"] = minutes
    with pytest.raises(vol.Invalid):
        thermozona.CONFIG_SCHEMA({"thermozona": _config(hot_water=hot_water)})


@pytest.mark.asyncio
async def test_smart_hot_water_does_not_guess_usage_when_history_fails(fake_hass, monkeypatch):
    from custom_components.thermozona import hot_water as module
    monkeypatch.setattr(module, "async_temperature_history", AsyncMock(side_effect=RuntimeError("history offline")))
    manager = module.HotWaterManager(fake_hass, _smart_hot_water_config())
    manager._prices.async_refresh = AsyncMock()
    now = datetime.now(timezone.utc)
    manager._prices._slots = [PriceSlot(now, now+timedelta(hours=24), .1)]
    await manager._refresh_usage(now)
    assert not manager._usage.periods
    assert manager._smart_window(manager._prices._slots, now) is None
    assert manager._usage_error == "usage_history_unavailable"
    assert fake_hass.services.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("saved", [
    {"temperature": 19, "comfort_temperature": 20},
    {"temperature": 20, "comfort_temperature": 20},
    {"temperature": 20},
])
async def test_scheduled_comfort_restores_from_saved_baseline_and_tracks_schedule(fake_hass, monkeypatch, saved):
    from custom_components.thermozona import thermostat as module
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("schedule.work", "on")
    fake_hass.states.set("sensor.living", "20")
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work")
    thermostat.async_get_last_state = AsyncMock(return_value=SimpleNamespace(
        state="auto", attributes=saved))
    remover = Mock()
    tracker = Mock(return_value=remover)
    monkeypatch.setattr(module, "async_track_state_change_event", tracker)
    await thermostat.async_added_to_hass()
    assert thermostat.target_temperature == 20
    assert thermostat.scheduled_target_temperature == 19
    assert thermostat.effective_target_temperature == 19
    assert thermostat._attr_target_temperature == 20
    assert any(call.args[1] == ["sensor.living", "schedule.work"] for call in tracker.call_args_list)
    await controller.async_shutdown()
    await thermostat.async_will_remove_from_hass()
    assert remover.called


@pytest.mark.parametrize("value", ["nan", "inf", -1, 6])
def test_setback_schema_rejects_invalid_offsets(value):
    config = _config()
    config["zones"]["living_room"]["setback_c"] = value
    with pytest.raises(vol.Invalid):
        thermozona.CONFIG_SCHEMA({"thermozona": config})


@pytest.mark.asyncio
async def test_recovery_restores_normal_comfort_early_without_price_boost(fake_hass, monkeypatch):
    from custom_components.thermozona import thermostat as module
    from custom_components.thermozona.room_recovery import HeatingRate
    from custom_components.thermozona.hot_water import HotWaterManager
    now = datetime(2026, 11, 9, 15, tzinfo=timezone.utc)
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _tz: now))
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.living", "19")
    fake_hass.states.set("sensor.outside", "10")
    fake_hass.states.set("schedule.work", "on")
    fake_hass.states.get("schedule.work").attributes = {"next_event": now+timedelta(hours=2)}
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work",
        price_charging=True, schedule_recovery={"enabled": True})
    original_call = fake_hass.services.async_call
    fake_hass.services.async_call = AsyncMock(return_value={
        "schedule.work": {"monday": [{"from": "08:00", "to": "17:00"}]},
    })
    await thermostat._async_refresh_recovery_schedule()
    fake_hass.services.async_call = original_call
    thermostat._recovery.profile = HeatingRate(.4, 10, 3)
    assert thermostat.recovery_plan.active
    assert thermostat.target_temperature == 20
    assert thermostat._attr_target_temperature == 20
    assert thermostat.price_charging_boost == 0
    # Early recovery is still ordinary demand, subject to the boiler interlock.
    controller.hot_water = HotWaterManager(fake_hass, {"demand_entity": "input_boolean.dhw"})
    fake_hass.states.set("input_boolean.dhw", "on")
    await thermostat._control_heating()
    assert fake_hass.states.get("switch.zone_1").state == "off"
    assert thermostat.extra_state_attributes["recovery_waiting_for_boiler"]
    await controller.async_shutdown()


@pytest.mark.asyncio
async def test_recovery_uses_actual_absence_end_and_refreshes_changes(fake_hass, monkeypatch):
    from custom_components.thermozona import thermostat as module
    from zoneinfo import ZoneInfo
    zone = ZoneInfo("Europe/Amsterdam")
    now = datetime(2026, 11, 22, 23, tzinfo=zone).astimezone(timezone.utc)
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _tz: now))
    fake_hass.config = SimpleNamespace(time_zone="Europe/Amsterdam")
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.living", "19")
    fake_hass.states.set("schedule.work", "on")
    state = fake_hass.states.get("schedule.work")
    state.last_updated = now
    state.attributes = {"next_event": now + timedelta(hours=1)}
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work",
        schedule_recovery={"enabled": True})
    fake_hass.services.async_call = AsyncMock(return_value={
        "schedule.work": {day: [{"from": "00:00", "to": "24:00"}]
                          for day in ("friday", "saturday", "sunday", "monday")},
    })
    await thermostat._async_refresh_recovery_schedule()
    assert not thermostat.recovery_plan.active
    assert thermostat.scheduled_target_temperature == 19
    assert thermostat.recovery_plan.ready_at == now + timedelta(hours=25)
    await thermostat._async_refresh_recovery_schedule()
    assert fake_hass.services.async_call.await_count == 1
    state.last_updated += timedelta(seconds=1)
    fake_hass.services.async_call.return_value = {
        "schedule.work": {"sunday": [{"from": "00:00", "to": "24:00"}]},
    }
    await thermostat._async_refresh_recovery_schedule()
    assert thermostat.recovery_plan.active
    assert thermostat.scheduled_target_temperature == 20
    assert thermostat._attr_target_temperature == 20
    await controller.async_shutdown()


@pytest.mark.asyncio
async def test_recovery_schedule_failure_does_not_trust_midnight(fake_hass, monkeypatch):
    from custom_components.thermozona import thermostat as module
    now = datetime(2026, 11, 22, 23, tzinfo=timezone.utc)
    monkeypatch.setattr(module, "datetime", SimpleNamespace(now=lambda _tz: now))
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", "heat")
    fake_hass.states.set("sensor.living", "19")
    fake_hass.states.set("schedule.work", "on")
    fake_hass.states.get("schedule.work").attributes = {"next_event": now + timedelta(hours=1)}
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work",
        schedule_recovery={"enabled": True})
    fake_hass.services.async_call = AsyncMock(side_effect=TimeoutError)
    await thermostat._async_refresh_recovery_schedule()
    assert thermostat._recovery_schedule_error == "schedule_unavailable"
    assert not thermostat.recovery_plan.active
    assert thermostat.scheduled_target_temperature == 19
    now += timedelta(minutes=1)
    fake_hass.services.async_call.side_effect = None
    fake_hass.services.async_call.return_value = {
        "schedule.work": {"sunday": [{"from": "00:00", "to": "24:00"}]},
    }
    await thermostat._async_refresh_recovery_schedule()
    assert thermostat._recovery_schedule_error is None
    assert thermostat.recovery_plan.active
    fake_hass.states.set("schedule.work", "off")
    assert thermostat.scheduled_target_temperature == 20
    await controller.async_shutdown()


@pytest.mark.parametrize("mode,manual,current", [
    ("cool", HVACMode.AUTO, "19"), ("heat", HVACMode.OFF, "19"),
    ("heat", HVACMode.AUTO, "unavailable"), ("off", HVACMode.AUTO, "19"),
])
def test_recovery_cannot_activate_off_cooling_or_missing_sensor(fake_hass, mode, manual, current):
    controller = HeatPumpController(fake_hass, _config(heat_pump_mode="sensor.mode"))
    fake_hass.states.set("sensor.mode", mode)
    fake_hass.states.set("sensor.living", current)
    fake_hass.states.set("schedule.work", "on")
    fake_hass.states.get("schedule.work").attributes = {
        "next_event": datetime.now(timezone.utc)+timedelta(minutes=30)}
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work",
        schedule_recovery={"enabled": True})
    thermostat._manual_mode = manual
    assert not thermostat.recovery_plan.active


@pytest.mark.asyncio
async def test_recovery_learning_task_is_cancelled_on_removal(fake_hass):
    controller = HeatPumpController(fake_hass, _config())
    thermostat = _create_thermostat(fake_hass, controller, setback_schedule="schedule.work",
        schedule_recovery={"enabled": True})
    thermostat._recovery_task = asyncio.create_task(asyncio.Event().wait())
    task = thermostat._recovery_task
    await thermostat.async_prepare_shutdown()
    assert task.cancelled()
    assert thermostat._recovery_task is None


@pytest.mark.parametrize("field,value", [("max_temperature", 49), ("target_entity", "switch.boiler"),
                                         ("min_days", 8), ("normal_temperature", "nan")])
def test_smart_hot_water_schema_rejects_inconsistent_or_invalid_limits(field, value):
    hot_water = _smart_hot_water_config()
    hot_water["smart_charging"][field] = value
    with pytest.raises(vol.Invalid):
        thermozona.CONFIG_SCHEMA({"thermozona": _config(hot_water=hot_water)})


@pytest.mark.asyncio
async def test_smart_hot_water_skips_price_boost_without_useful_advantage(fake_hass):
    from custom_components.thermozona.hot_water import HotWaterManager
    from custom_components.thermozona.thermal_planning import UsagePeriod, UsageProfile
    manager = HotWaterManager(fake_hass, _smart_hot_water_config())
    manager._prices.async_refresh = AsyncMock()
    now = datetime.now(timezone.utc)
    manager._usage_updated = now
    manager._usage = UsageProfile((UsagePeriod((now.hour * 60 + now.minute + 240) % 1440, 8, 5),), 7, 5)
    manager._prices._slots = [PriceSlot(now, now+timedelta(hours=30), .3)]
    for e, v in [("sensor.tank", "49.8"), ("sensor.soc", "24"), ("input_boolean.dhw", "off"), ("input_select.source", "none"), ("input_datetime.off", "")]:
        fake_hass.states.set(e, v)
    fake_hass.states.get("input_datetime.off").attributes = {"timestamp": now.timestamp()-18000}
    await manager.async_refresh()
    assert manager.state == "no_economic_window"
    assert not manager._owned
    assert manager.window is None
    assert fake_hass.services.calls == []


@pytest.mark.asyncio
async def test_hot_water_does_not_request_heat_if_disabled_during_history_fetch(fake_hass):
    from custom_components.thermozona.hot_water import HotWaterManager
    manager = HotWaterManager(fake_hass, _smart_hot_water_config())
    entered, resume = asyncio.Event(), asyncio.Event()
    manager._prices.async_refresh = AsyncMock()
    async def pending_history(_now):
        entered.set()
        await resume.wait()
    manager._refresh_usage = pending_history
    refreshing = asyncio.create_task(manager.async_refresh())
    await entered.wait()
    disabling = asyncio.create_task(manager.async_set_mode("off"))
    await asyncio.sleep(0)
    resume.set()
    await asyncio.gather(refreshing, disabling)
    assert manager.state == "off"
    assert not manager._owned
    assert fake_hass.services.calls == []
