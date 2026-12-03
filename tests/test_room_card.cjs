/* Run with: node --test tests/test_room_card.cjs */
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");
const { test } = require("node:test");
const assert = require("node:assert/strict");
let Card;
runInNewContext(readFileSync("docs/dashboard/thermozona-room-card.js", "utf8"), {
  HTMLElement: class {}, window: {},
  customElements: { get: () => undefined, define: (_, cls) => { Card = cls; } },
});

function fixture(attrs = {}, state = "auto") {
  const entity = "climate.thermozona_bathroom", calls = [], card = new Card();
  card._config = { entity, name: "Badkamer" };
  card._render = () => {};
  card._hass = { states: { [entity]: { entity_id: entity, state, attributes: {
    temperature: 19.5, comfort_temperature: 19.5, current_temperature: 19.2,
    scheduled_target_temperature: 19, effective_target_temperature: 19,
    setback_active: true, setback_c: 0.5, target_temp_step: 0.5, min_temp: 5, max_temp: 30,
    ...attrs,
  } } }, callService: async (...args) => calls.push(args) };
  return { card, calls, room: card._state() };
}

test("setback separates base and adjusted target; plus edits the base directly", async () => {
  const { card, calls } = fixture();
  const html = card._html();
  assert.match(html, /Basistemperatuur/);
  assert.match(html, /class="base">19,5/);
  assert.match(html, /Doel nu/);
  assert.match(html, /class="target-value">19,0 °C/);
  assert.match(html, /Schema −0,5 °C/);
  await card._changeBase(1);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], "climate"); assert.equal(calls[0][1], "set_temperature");
  assert.equal(calls[0][2].temperature, 20);
  assert.equal(calls[0][2].entity_id, "climate.thermozona_bathroom");
});

test("a schedule change before a click does not change the base edit", async () => {
  const { card, room, calls } = fixture();
  room.attributes.scheduled_target_temperature = 19.5;
  room.attributes.effective_target_temperature = 19.5;
  room.attributes.setback_active = false;
  await card._changeBase(1);
  assert.equal(calls[0][2].temperature, 20);
  assert.equal(card._description(), "Geen aanpassing");
});

test("price boost is read-only and never added to the base command", async () => {
  const { card, calls } = fixture({ scheduled_target_temperature: 19.5,
    effective_target_temperature: 20, price_charging_boost_c: 0.5, setback_active: false });
  assert.equal(card._description(), "Extra warmte +0,5 °C");
  await card._changeBase(-1);
  assert.equal(calls[0][2].temperature, 19);
});

test("editing an off room changes only its saved base and does not turn it on", async () => {
  const { card, calls } = fixture({}, "off");
  assert.match(card._html(), /class="target-value">— °C/);
  assert.equal(card._description(), "Kamer staat uit");
  await card._changeBase(1);
  assert.equal(calls.length, 1); assert.equal(calls[0][1], "set_temperature");
});

for (const state of ["unknown", "unavailable"]) {
  test(`unavailable room (${state}) cannot issue commands`, async () => {
    const { card, calls } = fixture({}, state);
    await card._changeBase(1);
    assert.equal(calls.length, 0);
    assert.match(card._html(), /Kamer niet beschikbaar/);
  });
}

test("limits are respected without redundant writes", async () => {
  const { card, calls, room } = fixture({ comfort_temperature: 30 });
  await card._changeBase(1); assert.equal(calls.length, 0);
  room.attributes.comfort_temperature = 5;
  await card._changeBase(-1); assert.equal(calls.length, 0);
  room.attributes.comfort_temperature = 5.1;
  await card._changeBase(-1); assert.equal(calls[0][2].temperature, 5);
});

test("pending changes suppress duplicate clicks and failures keep the last reported base", async () => {
  const { card } = fixture();
  let reject, calls = 0;
  card._hass.callService = () => { calls++; return new Promise((_, r) => { reject = r; }); };
  const first = card._changeBase(1);
  await card._changeBase(1); assert.equal(calls, 1);
  reject(new Error("not saved")); await first;
  assert.match(card._html(), /Basistemperatuur niet gewijzigd/);
  assert.equal(card._base(), 19.5); assert.equal(card._pending, false);
});

test("missing sensor is not shown as zero; room names are escaped", () => {
  const { card } = fixture({ current_temperature: null });
  card._config.name = '<img src=x onerror="bad()">';
  const html = card._html();
  assert.match(html, /Gemeten — °C/);
  assert.match(html, /Temperatuurmeting ontbreekt/);
  assert.doesNotMatch(html, /<img/);
});

test("recovery and hot-water priority are explained without changing base", () => {
  const { card } = fixture({ recovery_active: true });
  assert.equal(card._description(), "Voorverwarmen naar basis");
  card._hass.states["sensor.thermozona_hot_water"] = { attributes: { space_heating_blocked: true } };
  assert.equal(card._description(), "Warm water heeft voorrang");
  assert.equal(card._base(), 19.5);
});

test("room activity distinguishes heating and cooling from selected mode and deficit", () => {
  const { card, room } = fixture({ hvac_action: "heating" });
  card._hass.states["select.thermozona_heat_pump_mode"] = { state: "auto" };
  assert.match(card._html(), /class="activity heating" role="status">Verwarmen/);
  assert.match(card._html(), /icon="mdi:fire"/);
  room.attributes.hvac_action = "cooling";
  assert.match(card._html(), /class="activity cooling" role="status">Koelen/);
  assert.match(card._html(), /icon="mdi:snowflake"/);
  room.attributes.hvac_action = "idle";
  room.attributes.current_temperature = 17;
  card._hass.states["select.thermozona_heat_pump_mode"].state = "heat";
  assert.match(card._html(), /class="activity idle" role="status">In rust/);
  assert.doesNotMatch(card._html(), /icon="mdi:fire"/);
  room.attributes.hvac_action = "off";
  assert.match(card._html(), /class="activity off" role="status">Uit/);
});

test("unavailable or missing activity never presents stale heating as current", () => {
  const { card, room } = fixture({ hvac_action: "heating" }, "unavailable");
  assert.match(card._html(), /class="activity unavailable" role="status">Niet beschikbaar/);
  assert.doesNotMatch(card._html(), /icon="mdi:fire"/);
  room.state = "auto";
  for (const action of [undefined, "unknown", "unexpected"]) {
    room.attributes.hvac_action = action;
    assert.match(card._html(), /class="activity unknown" role="status">Status onbekend/);
  }
  room.state = "off";
  assert.equal(card._activity().label, "Uit");
});

test("new room activity updates the card without changing base or adjusted target", () => {
  const { card, room, calls } = fixture({ hvac_action: "idle" });
  let rendered;
  card._render = () => { rendered = card._html(); };
  card.hass = card._hass;
  assert.match(rendered, /role="status">In rust/);
  const updated = { ...room, attributes: { ...room.attributes, hvac_action: "heating" } };
  card.hass = { ...card._hass, states: { ...card._hass.states, [room.entity_id]: updated } };
  assert.match(rendered, /role="status">Verwarmen/);
  assert.match(rendered, /class="base">19,5/);
  assert.match(rendered, /class="target-value">19,0 °C/);
  assert.equal(calls.length, 0);
});
