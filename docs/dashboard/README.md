# Compact Thermozona dashboard card

`thermozona-room-card.js` provides room controls with an editable
**Basistemperatuur** and a separate read-only **Doel nu**. The latter includes
the current schedule reduction or price-charging boost. The measured room
temperature is labelled **Gemeten**. Selecting the room name opens Home
Assistant's normal entity dialog, including its on/off controls.

Each room also shows its reported activity: **Verwarmen** with an orange flame,
**Koelen** with a blue snowflake, **In rust**, or **Uit**. This follows the room's
`hvac_action`, including idle phases between PWM pulses, rather than the selected
heat-pump mode or temperature deficit. Missing activity shows **Status onbekend**;
an unavailable room shows **Niet beschikbaar**. Room activity does not indicate
whether the shared compressor is running.

Copy this file to `/config/www/thermozona-room-card.js` and add
`/local/thermozona-room-card.js` as a JavaScript module resource. The card
requires Thermozona 1.5.0 or later so temperature edits set the saved comfort
temperature.

```yaml
type: custom:thermozona-room-card
entity: climate.thermozona_verdieping_1_badkamer
name: Badkamer
icon: mdi:shower
grid_options:
  columns: 6
  rows: 4
```

For example, a base of 19.5°C and an active 0.5°C setback display separately as
19.5°C and 19.0°C. Raising the base to 20°C makes the adjusted target 19.5°C; after
the setback ends, the adjusted target returns to 20°C. Edits while a room is off
do not turn it on. No additional card dependencies are needed.

`thermozona-control-card.js` provides one compact Lovelace card with heating mode
buttons, automatic house/boiler charging switches, local-time charging windows,
and actionable sensor warnings. The charging switches appear with Thermozona Pro. It uses browser APIs and Home Assistant elements,
with no additional HACS dependencies.

**Kamers plannen** opens a weekly editor inside the card. Each climate entity
with a `setback_schedule` attribute appears in the room selector. Add the periods
when that room may be cooler, then select **Opslaan**. Multiple blocks per day
are supported; split overnight periods at midnight. End time `00:00` means the
end of that day. Empty days leave normal comfort active. A room that is off
stays off. With Thermozona Pro and `schedule_recovery.enabled`, normal comfort can
resume before the period ends, using the estimated warming time.

The editor reads and writes UI Schedule helpers through Home Assistant's native
WebSocket API; administrator access is required. It preserves custom block data
and checks for concurrent edits before saving. Live sensor updates do not reset
unsaved input. The editor reports a successful save only after reading it back.

Copy the JavaScript file to `/config/www/thermozona-control-card.js` and add
`/local/thermozona-control-card.js` as a JavaScript module resource in Home
Assistant's dashboard resources. Reload the frontend after adding or updating it.

```yaml
type: custom:thermozona-control-card
```

For a visible **Kamerschema’s** dashboard tab, add a view with the editor opened
directly. The room selector lists every linked room, including rooms that are off.

```yaml
title: Kamerschema’s
path: schemas
icon: mdi:calendar-week
type: sections
max_columns: 1
sections:
  - type: grid
    cards:
      - type: custom:thermozona-control-card
        view: planner
```

Empty weeks mean no cooler periods have been configured yet. Select a room and
add its time blocks. Use **Wijzigingen verwerpen** to discard unsaved edits.

The card uses the standard Thermozona entity IDs and the installation's
`sensor.elektriciteitsprijs_actief` price sensor. Its navigation links target the
Boiler and Detail views at `/dashboard-vloerverwarming/boiler` and
`/dashboard-vloerverwarming/detail`. The visible dashboard title can be
**Thermozona** while retaining that URL for existing links.

The switches enable or disable additional automatic charging. Ordinary comfort
control and native hot-water production remain governed by their existing
settings. Preview/monitor selections remain available through the standard
Home Assistant select entities, for example on the Detail view.

Run card regression checks with `node --test tests/test_dashboard_card.cjs tests/test_room_card.cjs`.
