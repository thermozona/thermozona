# Thermozona

<p align="center">
  <img src="https://raw.githubusercontent.com/thermozona/thermozona/main/assets/logo@2x.png" alt="Thermozona logo" height="256" />
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=thermozona&repository=thermozona&category=integration">
    <img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open your Home Assistant instance and add Thermozona to HACS" />
  </a>
</p>

Thermozona is a Home Assistant custom integration for zoned underfloor heating and cooling. It turns rooms into climate entities, switches underfloor heating circuits, calculates heat or cool demand, and exposes helper entities you can use to drive your heat pump or mixing system.

Thermozona is YAML-first, local, and open source, with optional paid planning. It does not require cloud services.

Learn more at [thermozona.com](https://thermozona.com).

## What You Get

- One Home Assistant climate entity per configured zone.
- Heating and cooling support with manual or automatic mode selection.
- `bang_bang` and `pwm` zone control modes.
- Weather-aware flow temperature calculation.
- Internal helper entities for heat pump status, flow temperature, flow temperature history, and runtime curve offset.
- Demand-weighted heating flow calculation with slow/fast zone weighting, slew limiting, preheat forecast, and solar forecast compensation.
- Dew-point-aware floor cooling, air-coil cooling, and per-zone heating flow minimums.
- Hot-water priority on a shared heat pump.
- Per-room setback schedules.
- An optional dashboard card with a room schedule editor.
- Optional planning on electricity prices, learned behaviour and weather with [Thermozona Pro](#thermozona-pro).

## Requirements

- Home Assistant with YAML access.
- One temperature sensor per zone.
- One or more switch-like entities per zone for valves, relays, actuators, or manifold outputs.
- An outdoor temperature sensor.
- Optional: an indoor dew-point sensor for floor cooling protection.
- Optional: a heat pump, mixing valve, or automation that uses Thermozona's helper entities.

Circuit entities can be real switches, relay outputs, KNX switches, Zigbee relays, ESPHome outputs, MQTT switches, or `input_boolean` helpers for testing.

## Install

### HACS

1. Open HACS in Home Assistant.
2. Go to `Integrations`.
3. Search for `Thermozona`.
4. Install the integration.
5. Restart Home Assistant.

### Manual Install

1. Clone this repository.
2. Copy the integration into your Home Assistant config directory:

```bash
./scripts/install_manual.sh /path/to/home-assistant-config
```

Example for a typical container install:

```bash
./scripts/install_manual.sh /config
```

Restart Home Assistant after copying the files.

## Quick Start

Add this to `configuration.yaml` and change the entity IDs to match your Home Assistant setup:

```yaml
thermozona:
  outside_temp_sensor: sensor.outdoor_temperature

  zones:
    living_room:
      temp_sensor: sensor.living_room_temperature
      circuits:
        - switch.manifold_living_left
        - switch.manifold_living_right

    bathroom:
      temp_sensor: sensor.bathroom_temperature
      circuits:
        - switch.manifold_bathroom
```

Restart Home Assistant.

After startup you should see:

- `climate.thermozona_living_room`
- `climate.thermozona_bathroom`
- `select.thermozona_heat_pump_mode`
- `select.thermozona_cooling_strategy`
- `sensor.thermozona_heat_pump_status`
- `number.thermozona_flow_temperature`
- `sensor.thermozona_flow_temperature`
- `number.thermozona_flow_curve_offset`

Set a zone target temperature from the climate entity. Thermozona will turn the configured circuit entities on or off based on demand.

## Connect Your Heat Pump

Thermozona does not directly know every heat pump protocol. Instead, it exposes local Home Assistant helper entities that you can map to Modbus, KNX, MQTT, ESPHome, automations, or scripts.

Use these entities on the plant side:

- `sensor.thermozona_heat_pump_status`: current demand direction, one of `heat`, `cool`, or `idle`.
- `number.thermozona_flow_temperature`: current target supply temperature calculated by Thermozona.
- `sensor.thermozona_flow_temperature`: same calculated flow temperature as a sensor with history and diagnostic attributes.
- `select.thermozona_heat_pump_mode`: internal selector for `auto`, `heat`, `cool`, or `off`, unless you configure an external mode entity.
- `select.thermozona_cooling_strategy`: selects `auto` or `air_coil_only` cooling; its selection is restored across restarts.
- `number.thermozona_flow_curve_offset`: runtime offset for tuning the heating/cooling curve from the UI, restored across restarts.

For an Ecoforest Modbus example, see [`docs/heatpump-ecoforest.md`](docs/heatpump-ecoforest.md).

## Configuration Reference

Thermozona is configured exclusively through YAML. There is no UI config flow for settings yet.

### Minimal Required Keys

```yaml
thermozona:
  outside_temp_sensor: sensor.outdoor_temperature
  zones:
    living_room:
      temp_sensor: sensor.living_room_temperature
      circuits:
        - switch.manifold_living
```

### Full Example

```yaml
thermozona:
  outside_temp_sensor: sensor.outdoor_temperature

  # Optional: external entity that controls heat/cool/auto/off.
  # If omitted, Thermozona creates select.thermozona_heat_pump_mode.
  # heat_pump_mode: input_select.heat_pump_mode

  # Optional: external input_number to receive the calculated flow temperature.
  # If omitted, use number.thermozona_flow_temperature.
  # flow_temp_sensor: input_number.heat_pump_flow_temperature

  heating_base_offset: 3.0
  cooling_base_offset: 2.5
  flow_curve_offset: 0.0
  weather_slope_heat: 0.25
  weather_slope_cool: 0.20
  auto_heat_lockout_above_c: 18.0
  auto_cool_lockout_below_c: 20.0
  auto_min_changeover_minutes: 30

  flow:
    write_deadband_c: 0.3
    write_min_interval_minutes: 10
    kp: 1.0
    use_integral: false
    preheat_enabled: false

  zones:
    living_room:
      temp_sensor: sensor.living_room_temperature
      circuits:
        - switch.manifold_living_left
        - switch.manifold_living_right
      hysteresis: 0.3
      control_mode: bang_bang

    bathroom:
      temp_sensor: sensor.bathroom_temperature
      circuits:
        - switch.manifold_bathroom
      hysteresis: 0.2
```

### Top-Level Options

| Key | Required | Default | Description |
| --- | --- | --- | --- |
| `outside_temp_sensor` | Yes | none | Outdoor temperature entity used for weather compensation. |
| `zones` | Yes | none | Mapping of zone names to temperature sensors and circuit outputs. |
| `flow_temp_sensor` | No | internal number entity | Optional external `input_number` target for the calculated flow temperature. |
| `heat_pump_mode` | No | internal select entity | Optional external entity for heat/cool/auto/off mode. |
| `pwm_staggering` | No | `true` | Spread PWM zones over their cycles. Set `false` and use the same cycle length to group zone demand into shared heating/cooling windows. |
| `thermal_compensation` | No | disabled | Correction for measured water, weather and sun. Needs [Thermozona Pro](#thermozona-pro). |
| `price_charging` | No | off | House charging on electricity prices. Needs [Thermozona Pro](#thermozona-pro). |
| `hot_water` | No | none | [Hot-water priority](#domestic-hot-water-priority) on a shared heat pump. |
| `pro` | No | none | Licence key for [Thermozona Pro](#thermozona-pro). |
| `demand_off_delay_minutes` | No | `5` | Maximum shared-demand hold after the final circuit closes, range `0` to `30`. Grouped PWM bridges only planned gaps within this delay. Set `0` to release demand immediately; native pump run-on and protections remain in force. |
| `heating_base_offset` | No | `3.0` | Base degrees added above the warmest active target in heating. |
| `cooling_base_offset` | No | `2.5` | Base degrees subtracted below the coolest active target in cooling. |
| `flow_curve_offset` | No | `0.0` | Baseline offset applied to both heating and cooling flow calculations. |
| `weather_slope_heat` | No | `0.25` | Heating weather compensation slope. |
| `weather_slope_cool` | No | `0.20` | Cooling weather compensation slope. |
| `auto_heat_lockout_above_c` | No | `18.0` | Disables automatic heating above this outdoor temperature. |
| `auto_cool_lockout_below_c` | No | `20.0` | Disables automatic cooling below this outdoor temperature. |
| `auto_min_changeover_minutes` | No | `30` | Minimum interval between automatic heat/cool changes, range `0` to `1440` minutes. |
| `flow` | No | see schema | Flow write throttling, supervised heating tuning, preheat, and cooling settings. |

### Zone Options

| Key | Required | Default | Description |
| --- | --- | --- | --- |
| `temp_sensor` | Yes | none | Room temperature sensor for the zone. |
| `circuits` | Yes | none | List of switch-like entities controlled by the zone. |
| `hysteresis` | No | `0.3` | Deadband for `bang_bang` mode; maximum overshoot band for PWM comfort protection. |
| `control_mode` | No | `bang_bang` | `bang_bang` or `pwm`. |
| `setback_schedule` | No | none | Schedule/helper entity: while on, lower this zone's heating comfort target. Create a UI Schedule helper to edit days and times in Home Assistant. |
| `setback_c` | No | `1.0` | Scheduled heating reduction in °C, range `0` to `5`. |
| `schedule_recovery` | No | disabled | Early return to normal comfort before the absence ends. Needs [Thermozona Pro](#thermozona-pro). |
| `pwm_cycle_time` | No | `15` | PWM cycle length in minutes, range `5` to `30`. |
| `pwm_min_on_time` | No | `3` | Minimum PWM on time in minutes, range `1` to `10`. |
| `pwm_min_off_time` | No | `3` | Minimum PWM off time in minutes, range `1` to `10`. |
| `pwm_kp` | No | `30.0` | PWM proportional gain. |
| `pwm_ki` | No | `2.0` | PWM integral gain. |
| `pwm_actuator_delay` | No | `3` | Delay compensation for slow thermal actuators, in minutes. |
| `zone_response` | No | `slow` | `slow` or `fast`, used by the heating flow calculation. |
| `zone_flow_weight` | No | `1.0` | Demand weighting for heating flow and automatic heat/cool selection. |
| `zone_solar_weight` | No | `1.0` | Solar softening weight for preheat compensation. |
| `zone_type` | No | `floor` | `floor`, `wall`, or `air_coil`. |
| `air_coil_requested_water_sensor` | No | `sensor.thermozona_flow_temperature` | Requested supply-water temperature entity in °C for the air-coil heating interlock. |
| `air_coil_measured_water_sensor` | No | `sensor.heatpump_heating_out` | Measured supply-water temperature entity in °C for the air-coil heating interlock. |
| `air_coil_heating_max_water_c` | No | `27.0` | Heating-water cutoff for this coil, range `20`–`60`°C. Reopens two degrees below the cutoff; select a limit suitable for the installed coil. |
| `heating_min_flow_c` | No | none | Heating flow minimum requested while this zone is active and below target, range `15` to `35`°C. Changes are ramped. |
| `floor_material` | No | none | `wood` adds 1°C to the default dew-point margin unless a zone margin is explicitly configured. |
| `cooling_dewpoint_margin` | No | flow default | Zone-specific degrees above indoor dew point required during protected cooling, range `0` to `10`°C. |
| `cooling_dewpoint_protection` | No | `true` | Applies dew-point protection to this floor/wall zone when a dew-point sensor is configured. |

Legacy `groups` is still accepted as an alias for `circuits`, but new configs should use `circuits`.

### Automatic Mode

Automatic mode uses room temperature errors weighted by `zone_flow_weight`, ignoring errors within 0.2°C of target. Rooms asking for a direction that outdoor temperature locks out are ignored, so a sun-warmed room cannot stop heating for cold rooms in winter. When no room is more than 0.2°C off target, or opposite demands cancel out, the last direction stays available so that hysteresis and PWM can hold the target; circuits without demand still close. Automatic mode idles when the remaining direction is locked out, or when the configured outdoor sensor has no valid value.

With the defaults, heating is allowed at or below 18°C outdoors and cooling at or above 20°C. A change between heating and cooling normally waits 30 minutes, idling during the wait. The changeover wait is bypassed when outdoor temperature already locks out the previous direction. Explicit `heat` and `cool` modes bypass these automatic lockouts.

## Flow Temperature Calculation

Thermozona uses one flow-temperature path:

- Heating uses demand-weighted supervision. It considers zone demand, duty cycle, slow/fast zone behavior, optional integral trim, slew limits, weather compensation, and optional preheat forecast compensation.
- Cooling uses the cooling curve based on the coolest active target, cooling base offset, cooling weather slope, and flow curve offset.

Optional flow tuning:

Example:

```yaml
thermozona:
  flow:
    kp: 1.0
    use_integral: false
    ti_minutes: 180
    i_max: 1.5
    error_norm_max: 2.0
    duty_ema_minutes: 20
    error_weight: 0.6
    duty_weight: 0.4
    slow_mix_weight: 0.8
    fast_mix_weight: 0.2
    fast_error_deadband_c: 0.4
    fast_boost_gain: 1.2
    fast_boost_cap_c: 1.2
    slew_up_c_per_5m: 0.3
    slew_down_c_per_5m: 0.2
    write_deadband_c: 0.3
    write_min_interval_minutes: 10
```

Optional preheat forecast:

```yaml
thermozona:
  flow:
    preheat_enabled: true
    preheat_forecast_sensor: sensor.outdoor_forecast_2h
    preheat_solar_sensor: sensor.solar_irradiance_forecast_2h
    preheat_gain: 0.35
    preheat_solar_gain_per_w_m2: 0.002
    preheat_cap_c: 1.2
    preheat_min_slow_di: 0.25
```

`preheat_forecast_sensor` should expose a forecast outdoor temperature in degrees Celsius. `preheat_solar_sensor` should expose forecast solar irradiance in `W/m2`.

### Cooling and Dew-Point Protection

Cooling settings inside `flow`:

| Key | Default | Description |
| --- | --- | --- |
| `cooling_dewpoint_sensor` | none | Indoor dew-point sensor in °C. Protection requires a configured sensor. |
| `cooling_floor_dewpoint_margin` | `2.0` | Default margin above dew point for protected floor/wall zones, range `0` to `10`°C. |
| `cooling_dehumidification_min_flow` | `5.0` | Lower cooling flow bound, range `5` to `25`°C. |
| `cooling_air_coil_only_offset` | `0.0` | Extra degrees subtracted from flow when only air-coil zones cool, range `0` to `15`°C. |

For example, merge these settings into your existing configuration:

```yaml
thermozona:
  flow:
    cooling_dewpoint_sensor: sensor.indoor_dewpoint
    cooling_floor_dewpoint_margin: 2.0
    cooling_dehumidification_min_flow: 5.0
    cooling_air_coil_only_offset: 5.0
  zones:
    living_room:
      temp_sensor: sensor.living_room_temperature
      circuits:
        - switch.manifold_living
      zone_type: floor
      floor_material: wood
    ventilation_coil:
      temp_sensor: sensor.indoor_temperature
      circuits:
        - switch.ventilation_coil
      zone_type: air_coil
      zone_response: fast
      air_coil_requested_water_sensor: sensor.thermozona_flow_temperature
      air_coil_measured_water_sensor: sensor.heat_pump_supply_temperature
```

Protected floor/wall zones raise the shared flow target to at least indoor dew point plus their margin. They close when that constraint exceeds 25°C or conflicts with colder air-coil demand. A configured dew-point sensor becoming unavailable also closes protected zones and blocks cooling commands while protected floor circuits remain active. Setting `cooling_dewpoint_protection: false` explicitly excludes a zone from this protection. Without a configured dew-point sensor, no dew-point limit is applied.

Selecting `air_coil_only` closes all floor/wall cooling zones, including zones with dew-point protection disabled. `auto` lets zones participate according to demand and dew-point constraints. Air-coil-only demand can use the lower cooling bound and extra offset for dehumidification.

### Per-Zone Heating Minimums

A wall zone can set `heating_min_flow_c: 32.0`, for example. A floor zone that cannot reach comfort at the normal curve can also use a modest minimum. Its minimum contributes only while its circuit is active and its room remains below target. After the initial command, the shared command ramps up by at most 1.5°C and down by at most 2°C per five minutes, alongside the normal heating curve slew limits.

### Air-Coil Heating Interlock

Air-coil heating closes when requested or measured water reaches `air_coil_heating_max_water_c`, and reopens only once both values are at least two degrees below it. The default remains 27°C (reopening at 25°C). A coil designed for warmer heating water can use an explicit higher cutoff, for example 40°C (reopening at 38°C). This limits coil participation; it does not raise the heat pump's maximum flow setting. Missing or invalid water readings keep the coil closed, and hot-water priority still takes precedence.

Set `air_coil_requested_water_sensor` and `air_coil_measured_water_sensor` on each `air_coil` zone to match your installation. Both entities must report temperatures in °C. The defaults preserve existing configurations: `sensor.thermozona_flow_temperature` for requested water temperature and `sensor.heatpump_heating_out` for measured water temperature. An unavailable configured sensor keeps air-coil heating closed; the interlock does not apply during cooling.

## Zone Control Modes

### `control_mode: bang_bang`

This is the default. Thermozona turns circuit outputs on when the room needs heat or cooling, then turns them off when the target plus hysteresis is reached.

### `control_mode: pwm`

PWM mode calculates a 0-100% duty cycle each cycle. It is useful for high thermal-mass floors where plain on/off control overshoots.

The integral stops accumulating when it would push an already saturated command
past 0% or 100%. This avoids building negative demand while a warm room is off.
An update that crosses either limit retains the part needed to reach that limit,
so long PWM cycles cannot get stuck short of full demand or zero demand.
If heating takes the room above its effective target plus `hysteresis`, PWM closes
the circuit immediately and clears accumulated heat demand. Cooling applies the
same protection below target minus `hysteresis`. The circuit stays closed for
the rest of that aligned cycle and at least its minimum off time, so a changing
sensor reading cannot add extra pulses. Diagnostics expose `pwm_comfort_limited`.
Actuator-delay compensation also retains the configured minimum off time for
partial requests up to 95%; near-full and full demand can remain continuously on.

Startup platform holds, waiting for the first room reading, and boiler-priority pauses freeze the saved PI integral
while keeping valves closed. Paused time is excluded from integration when
control resumes. Explicit off and invalid room temperatures after the first valid reading still clear the
integral. `pwm_integral_mode` records its heating/cooling direction; changing
direction resets the integral and starts a fresh PWM cycle.

For a shared heat pump with small zone loads, staggered pulses can keep circulation active nearly continuously. Set `pwm_staggering: false` at the `thermozona` level and use a common `pwm_cycle_time` (for example, 30 minutes) to open demanding zones together. Each zone retains its own PI duty and on-time; grouping does not increase room targets or force satisfied zones open. `demand_off_delay_minutes: 0` also removes the additional demand hold after all circuits close. These options apply to both heating and cooling; existing mode, sensor, hot-water and dew-point interlocks still apply. They do not force a compressor minimum runtime or override native circulation settings. Check actual compressor cycles and room comfort after changing them.

With grouped PWM, a positive demand delay bridges only a planned PWM gap that
ends within that delay. Longer idle intervals release demand immediately,
avoiding extra demand while the room valves are scheduled to remain closed.
Already disabled zones do not cancel another zone's hold; new shutdowns and
safety interlocks still take precedence. Staggered PWM and installations without
PWM retain the ordinary delay after the final circuit closes.

PWM also checks elapsed relay OFF time before reopening, so late callbacks cannot
shorten the configured minimum pause at a cycle boundary. A new pulse is skipped
when the remaining aligned window is shorter than the minimum on time. Shared
demand bridging uses that earliest eligible start, rather than a nominal boundary.
These checks concern electrical relay state, not measured physical valve position.

Example:

```yaml
thermozona:
  zones:
    living_room:
      temp_sensor: sensor.living_room_temperature
      circuits:
        - switch.manifold_living
      control_mode: pwm
      pwm_cycle_time: 15
      pwm_min_on_time: 3
      pwm_min_off_time: 3
      pwm_kp: 30.0
      pwm_ki: 2.0
      pwm_actuator_delay: 3
```

## Editable work schedule

Create a **Schedule** helper in Settings → Devices & services → Helpers and mark the periods when the room should be cooler. Use a UI-managed helper so its days and times remain editable in Home Assistant:

```yaml
thermozona:
  zones:
    office:
      temp_sensor: sensor.office_temperature
      circuits:
        - switch.office_heating
      setback_schedule: schedule.office_away
      setback_c: 1.0
```

The thermostat always displays and edits the saved **base/comfort temperature**.
With a base of 20°C and a 1°C setback, it still displays 20°C while the room
controls to 19°C. Entering 21°C saves a 21°C base, giving a 20°C adjusted target
during setback and 21°C afterward. The saved base is retained over restarts.
The schedule does not activate zones that are off or lower cooling targets.
Missing schedule data retains normal comfort.

`comfort_temperature` and the climate entity's editable `temperature` both expose
the base. `scheduled_target_temperature` includes the schedule reduction;
`effective_target_temperature` also includes any temporary boost from Pro.
Automations needing the current adjusted target should read the latter attribute.
The [room dashboard card](docs/dashboard/README.md) labels these separately as
**Basistemperatuur** and **Doel nu**, with the active adjustment underneath.

Each room can use its own UI Schedule helper. The optional
[dashboard card](docs/dashboard/README.md) opens a room selector and weekly editor
directly in Thermozona. Fill in the periods when reduced heating is acceptable;
empty days retain normal comfort. Editing schedules requires an administrator.

## Domestic Hot Water Priority

When the same heat pump also makes hot water, configure `hot_water` to pause room demand while the boiler is being heated. Thermozona does not start hot-water heating itself; the heat pump keeps its native control.

```yaml
thermozona:
  hot_water:
    mode: monitor
    temperature_sensor: sensor.hot_water_temperature
    soc_sensor: sensor.hot_water_soc
    active_sensors:
      - binary_sensor.heat_pump_hot_water_active
    # Optional native activity feedback, also used for priority:
    heating_active_sensor: binary_sensor.heat_pump_hot_water_active
    demand_entity: input_boolean.hot_water_request
    source_entity: input_select.hot_water_source
    last_off_entity: input_datetime.hot_water_last_off
    started_at_entity: input_datetime.hot_water_started_at
    start_service: input_boolean.turn_on
    start_data:
      entity_id: input_boolean.hot_water_request
    stop_service: input_boolean.turn_off
    stop_data:
      entity_id: input_boolean.hot_water_request
```

The request entity must connect to your installation's existing protected start/stop automations. Those automations must record actual start/stop timestamps and enforce the equipment's minimum runtime. The source selector must provide `none`, `solar`, and `price`. Timestamp helpers must include both date and time.

Configure `active_sensors` with the heat pump's native DHW and bus-demand signals. Room demand pauses while a boiler request or native cycle is active, including the minimum-runtime stop delay. Normal room targets remain unchanged.

`select.thermozona_hot_water` offers `off` and `monitor`. In `monitor`, an unknown request or activity signal also pauses room demand. In `off`, only a signal that is actually active does, so an unavailable helper cannot stop heating. `sensor.thermozona_hot_water` exposes the temperature, SOC and `space_heating_blocked`.

At startup, Thermozona withdraws a `price` or `solar` request that was still active before the restart and that nothing supervises any more. Otherwise it would keep heating the boiler and keep the rooms waiting.

## Thermozona Pro

Room control, PWM, flow temperature, schedules, cooling with dew-point protection, boiler priority and all interlocks are free and open source. Thermozona Pro is a separate, paid package that adds planning on top:

- charging the house and the boiler during cheaper hours;
- learning how fast each room warms up, to end a setback just in time;
- correcting heating demand for measured water temperature, weather and sun.

Pro is installed next to this integration, as `custom_components/thermozona_pro`. Without a licence key it shows its price and boiler plans without carrying them out. The key is checked on your own Home Assistant:

```yaml
thermozona:
  pro:
    license_key: !secret thermozona_license_key
```

The options `price_charging`, `hot_water.smart_charging`, `schedule_recovery` and `thermal_compensation` are still accepted without Pro, but do nothing. Home Assistant then shows a repair notice; heating continues normally. These features were part of versions up to 1.5.0, which remain available under the MIT license.

See [thermozona.com](https://thermozona.com) for more information.

## Reloading YAML

After changing `configuration.yaml`, use one of these options:

- Restart Home Assistant.
- Reload Thermozona from the Integrations UI.
- Call the `thermozona.reload` service from Developer Tools.

Thermozona re-imports YAML on setup and reload so the YAML file remains the source of truth.

During integration unload/reload, pending control work is cancelled and circuits are closed, even if releasing a hot-water request fails. Startup holds control off until the mode and flow output platforms are ready. A missing or unavailable external mode entity keeps control off. Invalid room temperatures close the affected zone and reset its PWM state.

## Debugging

Enable debug logging:

```yaml
logger:
  logs:
    custom_components.thermozona: debug
```

Useful checks:

- Confirm each `temp_sensor` has a numeric state.
- Confirm each circuit entity can be turned on and off manually from Home Assistant.
- Inspect `sensor.thermozona_flow_temperature` attributes to see calculation details.
- Inspect `sensor.thermozona_heat_pump_status` to see whether Thermozona currently requests heat, cool, or idle.
- If no flow temperature is written, verify `outside_temp_sensor` exists and has a numeric state.

## Flow Temperature Attributes

`sensor.thermozona_flow_temperature` exposes diagnostic attributes for dashboards and tuning.

Common attributes include:

- `effective_mode`: `heat`, `cool`, or `idle` when a previous command becomes inactive.
- `command_active`: whether the cached flow value currently represents active demand.
- `command_updated_at`: timestamp of the latest command calculation or deactivation.
- `active_zones`: zones participating in the active command.
- `outside_temp_c`: outdoor temperature used in the calculation.
- `flow_curve_offset_c`: active flow curve offset.
- `flow_temp_unclamped_c`: calculated value before clamping.
- `flow_temp_c`: final value after clamping.
- `clamp_min_c` and `clamp_max_c`: applied bounds.

Cooling adds values such as `target_ref_c`, `base_offset_c`, `weather_slope`, `weather_comp_c`, `cooling_dewpoint_c`, `cooling_floor_constraint_c`, `cooling_air_coil_only_mode`, `cooling_active_floor_zones`, `cooling_active_air_coil_zones`, and `cooling_suppressed_floor_zones`.

Heating adds values such as `demand_index`, `di_slow`, `di_fast`, `trim_p_c`, `integral_c`, `fast_boost_c`, `preheat_boost_c`, `active_zone_min_flow_c`, and `active_min_flow_zones`.

The last numeric flow value is retained when demand ends. Use `command_active` and heat pump status to distinguish it from a current command.

## Safety

Thermozona is provided for DIY/home automation use at your own risk.

You are responsible for correct installation, wiring, relay sizing, actuator compatibility, hydronic safety, and heat pump protections. Follow local electrical and building codes and use a qualified installer where needed.

The authors and contributors are not liable for damages, losses, injuries, equipment failures, overheating, water damage, fire, or other incidents resulting from installation, configuration, or use.

## Contributing

Issues, feature requests, and pull requests are welcome. Please include your relevant YAML, entity IDs, logs, and hardware context when reporting problems.

## License

Thermozona is licensed under the MIT license. See [`LICENSE`](LICENSE).
