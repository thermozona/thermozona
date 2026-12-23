"""Thermozona integration entrypoint."""
import math

from homeassistant.config import async_hass_config_yaml
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.config_entries import ConfigEntry, SOURCE_IMPORT
from homeassistant.const import Platform
import voluptuous as vol
from homeassistant.helpers import config_validation as cv
from homeassistant.exceptions import HomeAssistantError

DOMAIN = "thermozona"
PLATFORMS = [Platform.CLIMATE, Platform.NUMBER, Platform.SELECT, Platform.SENSOR]

SERVICE_RELOAD = "reload"

CONF_ZONES = "zones"
CONF_CIRCUITS = "circuits"
CONF_TEMP_SENSOR = "temp_sensor"
CONF_OUTSIDE_TEMP_SENSOR = "outside_temp_sensor"
CONF_FLOW_TEMP_SENSOR = "flow_temp_sensor"
CONF_HEAT_PUMP_MODE = "heat_pump_mode"
CONF_HEATING_BASE_OFFSET = "heating_base_offset"
CONF_COOLING_BASE_OFFSET = "cooling_base_offset"
CONF_FLOW_CURVE_OFFSET = "flow_curve_offset"
CONF_WEATHER_SLOPE_HEAT = "weather_slope_heat"
CONF_WEATHER_SLOPE_COOL = "weather_slope_cool"
CONF_AUTO_HEAT_LOCKOUT_ABOVE_C = "auto_heat_lockout_above_c"
CONF_AUTO_COOL_LOCKOUT_BELOW_C = "auto_cool_lockout_below_c"
CONF_AUTO_MIN_CHANGEOVER_MINUTES = "auto_min_changeover_minutes"
CONF_FLOW = "flow"
CONF_WRITE_DEADBAND_C = "write_deadband_c"
CONF_WRITE_MIN_INTERVAL_MINUTES = "write_min_interval_minutes"
CONF_PRO_KP = "kp"
CONF_PRO_USE_INTEGRAL = "use_integral"
CONF_PRO_TI_MINUTES = "ti_minutes"
CONF_PRO_I_MAX = "i_max"
CONF_PRO_ERROR_NORM_MAX = "error_norm_max"
CONF_PRO_DUTY_EMA_MINUTES = "duty_ema_minutes"
CONF_PRO_ERROR_WEIGHT = "error_weight"
CONF_PRO_DUTY_WEIGHT = "duty_weight"
CONF_PRO_SLOW_MIX_WEIGHT = "slow_mix_weight"
CONF_PRO_FAST_MIX_WEIGHT = "fast_mix_weight"
CONF_PRO_FAST_ERROR_DEADBAND_C = "fast_error_deadband_c"
CONF_PRO_FAST_BOOST_GAIN = "fast_boost_gain"
CONF_PRO_FAST_BOOST_CAP_C = "fast_boost_cap_c"
CONF_PRO_SLEW_UP_C_PER_5M = "slew_up_c_per_5m"
CONF_PRO_SLEW_DOWN_C_PER_5M = "slew_down_c_per_5m"
CONF_PRO_PREHEAT_ENABLED = "preheat_enabled"
CONF_PRO_PREHEAT_FORECAST_SENSOR = "preheat_forecast_sensor"
CONF_PRO_PREHEAT_SOLAR_SENSOR = "preheat_solar_sensor"
CONF_PRO_PREHEAT_GAIN = "preheat_gain"
CONF_PRO_PREHEAT_SOLAR_GAIN_PER_W_M2 = "preheat_solar_gain_per_w_m2"
CONF_PRO_PREHEAT_CAP_C = "preheat_cap_c"
CONF_PRO_PREHEAT_MIN_SLOW_DI = "preheat_min_slow_di"
CONF_COOLING_DEWPOINT_SENSOR = "cooling_dewpoint_sensor"
CONF_COOLING_FLOOR_DEWPOINT_MARGIN = "cooling_floor_dewpoint_margin"
CONF_COOLING_DEHUMIDIFICATION_MIN_FLOW = "cooling_dehumidification_min_flow"
CONF_COOLING_AIR_COIL_ONLY_OFFSET = "cooling_air_coil_only_offset"
CONF_CONTROL_MODE = "control_mode"
CONF_PWM_CYCLE_TIME = "pwm_cycle_time"
CONF_PWM_MIN_ON_TIME = "pwm_min_on_time"
CONF_PWM_MIN_OFF_TIME = "pwm_min_off_time"
CONF_PWM_KP = "pwm_kp"
CONF_PWM_KI = "pwm_ki"
CONF_PWM_ACTUATOR_DELAY = "pwm_actuator_delay"
CONF_PWM_STAGGERING = "pwm_staggering"
CONF_DEMAND_OFF_DELAY_MINUTES = "demand_off_delay_minutes"
CONF_ZONE_RESPONSE = "zone_response"
CONF_ZONE_FLOW_WEIGHT = "zone_flow_weight"
CONF_ZONE_HEATING_MIN_FLOW = "heating_min_flow_c"
CONF_ZONE_SOLAR_WEIGHT = "zone_solar_weight"
CONF_ZONE_TYPE = "zone_type"
CONF_PRICE_CHARGING = "price_charging"
CONF_HOT_WATER = "hot_water"
CONF_HOT_WATER_START_DIFFERENTIAL_SENSOR = "start_differential_sensor"
CONF_HOT_WATER_HEATING_ACTIVE_SENSOR = "heating_active_sensor"
CONF_HOT_WATER_START_TIMEOUT_MINUTES = "start_timeout_minutes"
DEFAULT_HOT_WATER_START_TIMEOUT_MINUTES = 10
CONF_PRICE_MODE = "mode"
CONF_PRICE_HOME = "home"
CONF_PRICE_BOOST = "boost_c"
CONF_PRICE_CHARGE_HOURS = "charge_hours"
CONF_PRICE_COAST_HOURS = "coast_hours"
CONF_PRICE_MIN_SPREAD = "min_price_spread"
DEFAULT_PRICE_BOOST = 0.5
DEFAULT_PRICE_CHARGE_HOURS = 3.0
DEFAULT_PRICE_COAST_HOURS = 6.0
DEFAULT_PRICE_MIN_SPREAD = 0.03
CONF_AIR_COIL_REQUESTED_WATER_SENSOR = "air_coil_requested_water_sensor"
CONF_AIR_COIL_MEASURED_WATER_SENSOR = "air_coil_measured_water_sensor"
CONF_AIR_COIL_HEATING_MAX_WATER = "air_coil_heating_max_water_c"
CONF_FLOOR_MATERIAL = "floor_material"
CONF_COOLING_DEWPOINT_MARGIN = "cooling_dewpoint_margin"
CONF_COOLING_DEWPOINT_PROTECTION = "cooling_dewpoint_protection"

CONTROL_MODE_BANG_BANG = "bang_bang"
CONTROL_MODE_PWM = "pwm"
ZONE_RESPONSE_SLOW = "slow"
ZONE_RESPONSE_FAST = "fast"
ZONE_TYPE_FLOOR = "floor"
ZONE_TYPE_WALL = "wall"
ZONE_TYPE_AIR_COIL = "air_coil"
FLOOR_MATERIAL_WOOD = "wood"

DEFAULT_HEATING_BASE_OFFSET = 3.0
DEFAULT_COOLING_BASE_OFFSET = 2.5
DEFAULT_FLOW_CURVE_OFFSET = 0.0
DEFAULT_WEATHER_SLOPE_HEAT = 0.25
DEFAULT_WEATHER_SLOPE_COOL = 0.2
DEFAULT_AUTO_HEAT_LOCKOUT_ABOVE_C = 18.0
DEFAULT_AUTO_COOL_LOCKOUT_BELOW_C = 20.0
DEFAULT_AUTO_MIN_CHANGEOVER_MINUTES = 30
DEFAULT_PRO_KP = 1.0
DEFAULT_PRO_USE_INTEGRAL = False
DEFAULT_PRO_TI_MINUTES = 180
DEFAULT_PRO_I_MAX = 1.5
DEFAULT_PRO_ERROR_NORM_MAX = 2.0
DEFAULT_PRO_DUTY_EMA_MINUTES = 20
DEFAULT_PRO_ERROR_WEIGHT = 0.6
DEFAULT_PRO_DUTY_WEIGHT = 0.4
DEFAULT_PRO_SLOW_MIX_WEIGHT = 0.8
DEFAULT_PRO_FAST_MIX_WEIGHT = 0.2
DEFAULT_PRO_FAST_ERROR_DEADBAND_C = 0.4
DEFAULT_PRO_FAST_BOOST_GAIN = 1.2
DEFAULT_PRO_FAST_BOOST_CAP_C = 1.2
DEFAULT_PRO_SLEW_UP_C_PER_5M = 0.3
DEFAULT_PRO_SLEW_DOWN_C_PER_5M = 0.2
DEFAULT_PRO_WRITE_DEADBAND_C = 0.3
DEFAULT_PRO_WRITE_MIN_INTERVAL_MINUTES = 10
DEFAULT_PRO_PREHEAT_ENABLED = False
DEFAULT_PRO_PREHEAT_FORECAST_SENSOR = None
DEFAULT_PRO_PREHEAT_SOLAR_SENSOR = None
DEFAULT_PRO_PREHEAT_GAIN = 0.35
DEFAULT_PRO_PREHEAT_SOLAR_GAIN_PER_W_M2 = 0.0
DEFAULT_PRO_PREHEAT_CAP_C = 1.2
DEFAULT_PRO_PREHEAT_MIN_SLOW_DI = 0.25
DEFAULT_COOLING_DEWPOINT_SENSOR = None
DEFAULT_COOLING_FLOOR_DEWPOINT_MARGIN = 2.0
DEFAULT_COOLING_DEHUMIDIFICATION_MIN_FLOW = 5.0
DEFAULT_COOLING_AIR_COIL_ONLY_OFFSET = 0.0
DEFAULT_ZONE_RESPONSE = ZONE_RESPONSE_SLOW
DEFAULT_ZONE_FLOW_WEIGHT = 1.0
DEFAULT_ZONE_SOLAR_WEIGHT = 1.0
DEFAULT_AIR_COIL_REQUESTED_WATER_SENSOR = "sensor.thermozona_flow_temperature"
DEFAULT_AIR_COIL_MEASURED_WATER_SENSOR = "sensor.heatpump_heating_out"
DEFAULT_AIR_COIL_HEATING_MAX_WATER = 27.0
CONF_HYSTERESIS = "hysteresis"
CONF_SETBACK_SCHEDULE = "setback_schedule"
CONF_SETBACK_C = "setback_c"
CONF_SCHEDULE_RECOVERY = "schedule_recovery"
CONF_THERMAL_COMPENSATION = "thermal_compensation"
CONF_PRO = "pro"
CONF_PRO_LICENSE_KEY = "license_key"

DEFAULT_CONTROL_MODE = CONTROL_MODE_BANG_BANG
DEFAULT_PWM_CYCLE_TIME = 15
DEFAULT_PWM_MIN_ON_TIME = 3
DEFAULT_PWM_MIN_OFF_TIME = 3
DEFAULT_PWM_KP = 30.0
DEFAULT_PWM_KI = 2.0
DEFAULT_PWM_ACTUATOR_DELAY = 3
DEFAULT_PWM_STAGGERING = True
DEFAULT_DEMAND_OFF_DELAY_MINUTES = 5.0

FLOW_SCHEMA = vol.Schema(
    {
        vol.Optional(
            CONF_PRO_KP,
            default=DEFAULT_PRO_KP,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_PRO_USE_INTEGRAL,
            default=DEFAULT_PRO_USE_INTEGRAL,
        ): vol.In([True, False]),
        vol.Optional(
            CONF_PRO_TI_MINUTES,
            default=DEFAULT_PRO_TI_MINUTES,
        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=1440)),
        vol.Optional(
            CONF_PRO_I_MAX,
            default=DEFAULT_PRO_I_MAX,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_PRO_ERROR_NORM_MAX,
            default=DEFAULT_PRO_ERROR_NORM_MAX,
        ): vol.All(vol.Coerce(float), vol.Range(min=0.1, max=20)),
        vol.Optional(
            CONF_PRO_DUTY_EMA_MINUTES,
            default=DEFAULT_PRO_DUTY_EMA_MINUTES,
        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=360)),
        vol.Optional(
            CONF_PRO_ERROR_WEIGHT,
            default=DEFAULT_PRO_ERROR_WEIGHT,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional(
            CONF_PRO_DUTY_WEIGHT,
            default=DEFAULT_PRO_DUTY_WEIGHT,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional(
            CONF_PRO_SLOW_MIX_WEIGHT,
            default=DEFAULT_PRO_SLOW_MIX_WEIGHT,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional(
            CONF_PRO_FAST_MIX_WEIGHT,
            default=DEFAULT_PRO_FAST_MIX_WEIGHT,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional(
            CONF_PRO_FAST_ERROR_DEADBAND_C,
            default=DEFAULT_PRO_FAST_ERROR_DEADBAND_C,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=5)),
        vol.Optional(
            CONF_PRO_FAST_BOOST_GAIN,
            default=DEFAULT_PRO_FAST_BOOST_GAIN,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_PRO_FAST_BOOST_CAP_C,
            default=DEFAULT_PRO_FAST_BOOST_CAP_C,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_PRO_SLEW_UP_C_PER_5M,
            default=DEFAULT_PRO_SLEW_UP_C_PER_5M,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_PRO_SLEW_DOWN_C_PER_5M,
            default=DEFAULT_PRO_SLEW_DOWN_C_PER_5M,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_WRITE_DEADBAND_C,
            default=DEFAULT_PRO_WRITE_DEADBAND_C,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=5)),
        vol.Optional(
            CONF_WRITE_MIN_INTERVAL_MINUTES,
            default=DEFAULT_PRO_WRITE_MIN_INTERVAL_MINUTES,
        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
        vol.Optional(
            CONF_PRO_PREHEAT_ENABLED,
            default=DEFAULT_PRO_PREHEAT_ENABLED,
        ): vol.In([True, False]),
        vol.Optional(
            CONF_PRO_PREHEAT_FORECAST_SENSOR,
            default=DEFAULT_PRO_PREHEAT_FORECAST_SENSOR,
        ): vol.Any(None, cv.entity_id),
        vol.Optional(
            CONF_PRO_PREHEAT_SOLAR_SENSOR,
            default=DEFAULT_PRO_PREHEAT_SOLAR_SENSOR,
        ): vol.Any(None, cv.entity_id),
        vol.Optional(
            CONF_PRO_PREHEAT_GAIN,
            default=DEFAULT_PRO_PREHEAT_GAIN,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_PRO_PREHEAT_SOLAR_GAIN_PER_W_M2,
            default=DEFAULT_PRO_PREHEAT_SOLAR_GAIN_PER_W_M2,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional(
            CONF_PRO_PREHEAT_CAP_C,
            default=DEFAULT_PRO_PREHEAT_CAP_C,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=20)),
        vol.Optional(
            CONF_PRO_PREHEAT_MIN_SLOW_DI,
            default=DEFAULT_PRO_PREHEAT_MIN_SLOW_DI,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=1)),
        vol.Optional(
            CONF_COOLING_DEWPOINT_SENSOR,
            default=DEFAULT_COOLING_DEWPOINT_SENSOR,
        ): vol.Any(None, cv.entity_id),
        vol.Optional(
            CONF_COOLING_FLOOR_DEWPOINT_MARGIN,
            default=DEFAULT_COOLING_FLOOR_DEWPOINT_MARGIN,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=10)),
        vol.Optional(
            CONF_COOLING_DEHUMIDIFICATION_MIN_FLOW,
            default=DEFAULT_COOLING_DEHUMIDIFICATION_MIN_FLOW,
        ): vol.All(vol.Coerce(float), vol.Range(min=5, max=25)),
        vol.Optional(
            CONF_COOLING_AIR_COIL_ONLY_OFFSET,
            default=DEFAULT_COOLING_AIR_COIL_ONLY_OFFSET,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=15)),
    }
)

def _finite_float(value: object) -> float:
    """Reject nonfinite numeric configuration before it reaches control logic."""
    number = float(value)
    if not math.isfinite(number):
        raise vol.Invalid("Value must be finite")
    return number


def _validate_recovery(config: dict) -> dict:
    """Keep fallback and safety allowance within the configured hard limit."""
    if max(config["fallback_minutes"], config["buffer_minutes"]) > config["max_minutes"]:
        raise vol.Invalid("Recovery fallback and buffer cannot exceed max_minutes")
    return config


RECOVERY_SCHEMA = vol.All(vol.Schema({
    vol.Optional("enabled", default=False): cv.boolean,
    vol.Optional("fallback_minutes", default=120): vol.All(vol.Coerce(int), vol.Range(min=5, max=360)),
    vol.Optional("max_minutes", default=180): vol.All(vol.Coerce(int), vol.Range(min=15, max=360)),
    vol.Optional("buffer_minutes", default=15): vol.All(vol.Coerce(int), vol.Range(min=5, max=60)),
    vol.Optional("history_days", default=7): vol.All(vol.Coerce(int), vol.Range(min=2, max=14)),
}), _validate_recovery)


def _validate_thermal_compensation(config: dict) -> dict:
    """Require a measured sensor before opting in to water/weather correction."""
    if config["enabled"] and not config.get("supply_sensor"):
        raise vol.Invalid("Enabled thermal_compensation requires supply_sensor")
    if config["reference_supply_c"] <= 20:
        raise vol.Invalid("reference_supply_c must exceed a normal room temperature")
    return config


THERMAL_COMPENSATION_SCHEMA = vol.All(vol.Schema({
    vol.Optional("enabled", default=False): cv.boolean,
    vol.Optional("supply_sensor"): cv.entity_id,
    vol.Optional("reference_supply_c", default=25.0): vol.All(
        vol.Coerce(_finite_float), vol.Range(min=21, max=40)),
    vol.Optional("reference_outside_c", default=10.0): vol.All(
        vol.Coerce(_finite_float), vol.Range(min=-20, max=20)),
    vol.Optional("max_sensor_age_minutes", default=30): vol.All(
        vol.Coerce(int), vol.Range(min=5, max=120)),
    vol.Optional("solar_forecast_sensor"): cv.entity_id,
    vol.Optional("solar_gain_per_w_m2", default=0.002): vol.All(
        vol.Coerce(_finite_float), vol.Range(min=0, max=0.01)),
}), _validate_thermal_compensation)


ZONE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CIRCUITS): [cv.entity_id],
        vol.Required(CONF_TEMP_SENSOR): cv.entity_id,
        vol.Optional(CONF_PRICE_CHARGING, default=False): cv.boolean,
        vol.Optional(CONF_SETBACK_SCHEDULE): cv.entity_id,
        vol.Optional(CONF_SETBACK_C, default=1.0): vol.All(
            vol.Coerce(_finite_float), vol.Range(min=0, max=5)
        ),
        vol.Optional(CONF_SCHEDULE_RECOVERY, default={}): RECOVERY_SCHEMA,
        vol.Optional(CONF_HYSTERESIS): vol.All(
            vol.Coerce(float),
            vol.Range(min=0, max=5),
        ),
        vol.Optional(
            CONF_ZONE_RESPONSE,
            default=DEFAULT_ZONE_RESPONSE,
        ): vol.In([ZONE_RESPONSE_SLOW, ZONE_RESPONSE_FAST]),
        vol.Optional(
            CONF_ZONE_FLOW_WEIGHT,
            default=DEFAULT_ZONE_FLOW_WEIGHT,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=2)),
        vol.Optional(CONF_ZONE_HEATING_MIN_FLOW): vol.All(
            vol.Coerce(float), vol.Range(min=15, max=35)
        ),
        vol.Optional(
            CONF_ZONE_SOLAR_WEIGHT,
            default=DEFAULT_ZONE_SOLAR_WEIGHT,
        ): vol.All(vol.Coerce(float), vol.Range(min=0, max=2)),
        vol.Optional(
            CONF_ZONE_TYPE,
            default=ZONE_TYPE_FLOOR,
        ): vol.In([ZONE_TYPE_FLOOR, ZONE_TYPE_WALL, ZONE_TYPE_AIR_COIL]),
        vol.Optional(
            CONF_AIR_COIL_REQUESTED_WATER_SENSOR,
            default=DEFAULT_AIR_COIL_REQUESTED_WATER_SENSOR,
        ): cv.entity_id,
        vol.Optional(
            CONF_AIR_COIL_MEASURED_WATER_SENSOR,
            default=DEFAULT_AIR_COIL_MEASURED_WATER_SENSOR,
        ): cv.entity_id,
        vol.Optional(
            CONF_AIR_COIL_HEATING_MAX_WATER,
            default=DEFAULT_AIR_COIL_HEATING_MAX_WATER,
        ): vol.All(vol.Coerce(_finite_float), vol.Range(min=20, max=60)),
        vol.Optional(CONF_FLOOR_MATERIAL): cv.string,
        vol.Optional(CONF_COOLING_DEWPOINT_MARGIN): vol.All(
            vol.Coerce(float),
            vol.Range(min=0, max=10),
        ),
        vol.Optional(
            CONF_COOLING_DEWPOINT_PROTECTION,
            default=True,
        ): cv.boolean,
        vol.Optional(
            CONF_CONTROL_MODE,
            default=DEFAULT_CONTROL_MODE,
        ): vol.In([CONTROL_MODE_BANG_BANG, CONTROL_MODE_PWM]),
        vol.Optional(
            CONF_PWM_CYCLE_TIME,
            default=DEFAULT_PWM_CYCLE_TIME,
        ): vol.All(vol.Coerce(int), vol.Range(min=5, max=30)),
        vol.Optional(
            CONF_PWM_MIN_ON_TIME,
            default=DEFAULT_PWM_MIN_ON_TIME,
        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=10)),
        vol.Optional(
            CONF_PWM_MIN_OFF_TIME,
            default=DEFAULT_PWM_MIN_OFF_TIME,
        ): vol.All(vol.Coerce(int), vol.Range(min=1, max=10)),
        vol.Optional(
            CONF_PWM_KP,
            default=DEFAULT_PWM_KP,
        ): vol.Coerce(float),
        vol.Optional(
            CONF_PWM_KI,
            default=DEFAULT_PWM_KI,
        ): vol.Coerce(float),
        vol.Optional(
            CONF_PWM_ACTUATOR_DELAY,
            default=DEFAULT_PWM_ACTUATOR_DELAY,
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=10)),
    }
)

THERMAL_MODEL_SCHEMA = vol.Schema({
    vol.Required("charge_cop"): vol.All(vol.Coerce(_finite_float), vol.Range(min=1, max=15)),
    vol.Required("normal_cop"): vol.All(vol.Coerce(_finite_float), vol.Range(min=1, max=15)),
    vol.Optional("loss_percent_per_hour", default=1.0): vol.All(vol.Coerce(_finite_float), vol.Range(min=0, max=20)),
    vol.Optional("min_saving_percent", default=5.0): vol.All(vol.Coerce(_finite_float), vol.Range(min=0, max=90)),
    vol.Optional("full_charge_saving_percent", default=25.0): vol.All(vol.Coerce(_finite_float), vol.Range(min=1, max=100)),
})

SMART_HOT_WATER_SCHEMA = vol.Schema({
    vol.Required("target_entity"): cv.entity_id,
    vol.Optional(CONF_HOT_WATER_START_DIFFERENTIAL_SENSOR): cv.entity_id,
    vol.Required("thermal_model"): THERMAL_MODEL_SCHEMA,
    vol.Optional("normal_temperature", default=50.0): vol.All(vol.Coerce(_finite_float), vol.Range(min=45, max=65)),
    vol.Optional("max_temperature", default=55.0): vol.All(vol.Coerce(_finite_float), vol.Range(min=45, max=65)),
    vol.Optional("min_boost_c", default=2.0): vol.All(vol.Coerce(_finite_float), vol.Range(min=0.5, max=10)),
    vol.Optional("history_days", default=7): vol.All(vol.Coerce(int), vol.Range(min=3, max=14)),
    vol.Optional("min_days", default=3): vol.All(vol.Coerce(int), vol.Range(min=3, max=14)),
    vol.Optional("max_storage_hours", default=12.0): vol.All(vol.Coerce(_finite_float), vol.Range(min=1, max=24)),
    vol.Optional("min_price_spread", default=0.03): vol.All(vol.Coerce(_finite_float), vol.Range(min=0, max=2)),
})


def _validate_smart_hot_water(config: dict) -> dict:
    """Reject contradictory limits and unsupported target output domains."""
    if config["normal_temperature"] > config["max_temperature"]:
        raise vol.Invalid("max_temperature must be at least normal_temperature")
    if config["min_boost_c"] > config["max_temperature"] - config["normal_temperature"]:
        raise vol.Invalid("min_boost_c exceeds available temperature headroom")
    if config["min_days"] > config["history_days"]:
        raise vol.Invalid("min_days cannot exceed history_days")
    if config["target_entity"].split(".")[0] not in {"input_number", "number"}:
        raise vol.Invalid("target_entity must be a number or input_number")
    return config

PRICE_CHARGING_SCHEMA = vol.Schema({
    vol.Optional("thermal_model"): THERMAL_MODEL_SCHEMA,
    vol.Optional(CONF_PRICE_MODE, default="off"): vol.In(["off", "preview", "auto"]),
    vol.Optional(CONF_PRICE_HOME): cv.string,
    vol.Optional(CONF_PRICE_BOOST, default=DEFAULT_PRICE_BOOST): vol.All(
        vol.Coerce(_finite_float), vol.Range(min=0, max=2)
    ),
    vol.Optional(CONF_PRICE_CHARGE_HOURS, default=DEFAULT_PRICE_CHARGE_HOURS): vol.All(
        vol.Coerce(_finite_float), vol.Range(min=0.5, max=6)
    ),
    vol.Optional(CONF_PRICE_COAST_HOURS, default=DEFAULT_PRICE_COAST_HOURS): vol.All(
        vol.Coerce(_finite_float), vol.Range(min=1, max=12)
    ),
    vol.Optional(CONF_PRICE_MIN_SPREAD, default=DEFAULT_PRICE_MIN_SPREAD): vol.All(
        vol.Coerce(_finite_float), vol.Range(min=0, max=10)
    ),
})

HOT_WATER_SCHEMA = vol.Schema({
    vol.Optional("smart_charging"): vol.All(SMART_HOT_WATER_SCHEMA, _validate_smart_hot_water),
    **{vol.Required(key): cv.entity_id for key in (
        "temperature_sensor", "soc_sensor", "demand_entity", "source_entity",
        "last_off_entity", "started_at_entity",
    )},
    vol.Optional("grid_sensor"): cv.entity_id,
    vol.Optional("active_sensors", default=[]): [cv.entity_id],
    vol.Optional(CONF_HOT_WATER_HEATING_ACTIVE_SENSOR): cv.entity_id,
    vol.Optional(
        CONF_HOT_WATER_START_TIMEOUT_MINUTES,
        default=DEFAULT_HOT_WATER_START_TIMEOUT_MINUTES,
    ): vol.All(vol.Coerce(_finite_float), vol.Range(min=5, max=30)),
    vol.Required("start_service"): cv.string,
    vol.Required("stop_service"): cv.string,
    vol.Optional("start_data", default={}): dict,
    vol.Optional("stop_data", default={}): dict,
    vol.Optional("mode", default="monitor"): vol.In(["off", "monitor", "auto"]),
})

PRO_SCHEMA = vol.Schema({vol.Optional(CONF_PRO_LICENSE_KEY): cv.string})

CONFIG_SCHEMA = vol.Schema({
    DOMAIN: vol.Schema({
        vol.Optional(CONF_PRO): PRO_SCHEMA,
        vol.Required(CONF_OUTSIDE_TEMP_SENSOR): cv.entity_id,
        vol.Optional(CONF_FLOW_TEMP_SENSOR): cv.entity_id,
        vol.Optional(CONF_HEAT_PUMP_MODE): cv.entity_id,
        vol.Optional(
            CONF_PWM_STAGGERING, default=DEFAULT_PWM_STAGGERING
        ): cv.boolean,
        vol.Optional(
            CONF_DEMAND_OFF_DELAY_MINUTES, default=DEFAULT_DEMAND_OFF_DELAY_MINUTES
        ): vol.All(vol.Coerce(_finite_float), vol.Range(min=0, max=30)),
        vol.Optional(
            CONF_HEATING_BASE_OFFSET,
            default=DEFAULT_HEATING_BASE_OFFSET,
        ): vol.Coerce(float),
        vol.Optional(
            CONF_COOLING_BASE_OFFSET,
            default=DEFAULT_COOLING_BASE_OFFSET,
        ): vol.Coerce(float),
        vol.Optional(
            CONF_FLOW_CURVE_OFFSET,
            default=DEFAULT_FLOW_CURVE_OFFSET,
        ): vol.Coerce(float),
        vol.Optional(
            CONF_WEATHER_SLOPE_HEAT,
            default=DEFAULT_WEATHER_SLOPE_HEAT,
        ): vol.Coerce(float),
        vol.Optional(
            CONF_WEATHER_SLOPE_COOL,
            default=DEFAULT_WEATHER_SLOPE_COOL,
        ): vol.Coerce(float),
        vol.Optional(
            CONF_AUTO_HEAT_LOCKOUT_ABOVE_C,
            default=DEFAULT_AUTO_HEAT_LOCKOUT_ABOVE_C,
        ): vol.All(vol.Coerce(float), vol.Range(min=-30, max=50)),
        vol.Optional(
            CONF_AUTO_COOL_LOCKOUT_BELOW_C,
            default=DEFAULT_AUTO_COOL_LOCKOUT_BELOW_C,
        ): vol.All(vol.Coerce(float), vol.Range(min=-30, max=50)),
        vol.Optional(
            CONF_AUTO_MIN_CHANGEOVER_MINUTES,
            default=DEFAULT_AUTO_MIN_CHANGEOVER_MINUTES,
        ): vol.All(vol.Coerce(int), vol.Range(min=0, max=1440)),
        vol.Optional(
            CONF_FLOW,
            default={},
        ): FLOW_SCHEMA,
        vol.Optional(CONF_PRICE_CHARGING, default={}): PRICE_CHARGING_SCHEMA,
        vol.Optional(CONF_HOT_WATER): HOT_WATER_SCHEMA,
        vol.Optional(CONF_THERMAL_COMPENSATION, default={}): THERMAL_COMPENSATION_SCHEMA,
        vol.Required(CONF_ZONES): {
            cv.string: ZONE_SCHEMA
        }
    })
}, extra=vol.ALLOW_EXTRA)


async def _async_load_yaml_config(hass: HomeAssistant) -> dict:
    """Return the current Thermozona YAML configuration."""
    yaml_config = await async_hass_config_yaml(hass)
    domain_config = yaml_config.get(DOMAIN)
    if domain_config is None:
        raise HomeAssistantError(
            "Thermozona is not configured in configuration.yaml"
        )

    return domain_config


def _validate_domain_config(domain_config: dict) -> dict:
    """Validate Thermozona YAML config against CONFIG_SCHEMA."""
    try:
        validated_config = CONFIG_SCHEMA({DOMAIN: domain_config})[DOMAIN]
    except vol.Invalid as err:
        raise HomeAssistantError(
            f"Invalid Thermozona configuration: {err}"
        ) from err

    return validated_config


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Set up the Thermozona component."""
    if DOMAIN not in config:
        return True

    hass.data[DOMAIN] = {}

    async def _async_handle_reload(_: ServiceCall) -> None:
        """Handle the reload service to re-import YAML configuration."""
        domain_config = await _async_load_yaml_config(hass)
        validated_config = _validate_domain_config(domain_config)

        entries = hass.config_entries.async_entries(DOMAIN)
        if entries:
            entry = entries[0]
            hass.config_entries.async_update_entry(entry, data=validated_config)
            await hass.config_entries.async_reload(entry.entry_id)
            return

        hass.async_create_task(
            hass.config_entries.flow.async_init(
                DOMAIN,
                context={"source": SOURCE_IMPORT},
                data=validated_config,
            )
        )

    hass.services.async_register(DOMAIN, SERVICE_RELOAD, _async_handle_reload)

    hass.async_create_task(
        hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_IMPORT},
            data=_validate_domain_config(config[DOMAIN]),
        )
    )

    return True

async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Thermozona from a config entry."""
    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = {}

    domain_config = await _async_load_yaml_config(hass)
    validated_config = _validate_domain_config(domain_config)
    hass.config_entries.async_update_entry(entry, data=validated_config)

    hass.data[DOMAIN][entry.entry_id] = validated_config

    from .heat_pump import HeatPumpController
    from .planning_loader import async_load_planning

    planning = await async_load_planning(hass, validated_config)
    controllers = hass.data[DOMAIN].setdefault("controllers", {})
    controller = controllers.get(entry.entry_id)
    if controller is None:
        controller = HeatPumpController(hass, validated_config, planning)
        controllers[entry.entry_id] = controller
    else:
        controller.refresh_entry_config(validated_config, planning)
    controller.begin_platform_setup()

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await controller.price_charging.async_start()
    if controller.hot_water is not None:
        await controller.hot_water.async_start()
    return True

async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    controllers = hass.data.get(DOMAIN, {}).get("controllers", {})
    controller = controllers.get(entry.entry_id)
    if controller is not None:
        await controller.async_shutdown()

    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok and DOMAIN in hass.data:
        if controllers:
            controllers.pop(entry.entry_id, None)
            if not controllers:
                hass.data[DOMAIN].pop("controllers")
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok
