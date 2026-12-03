/* Base-temperature controls with a separate, read-only adjusted target. */
class ThermozonaRoomCard extends HTMLElement {
  setConfig(config) {
    if (!config.entity?.startsWith("climate.")) throw new Error("Kies een Thermozona-thermostaat.");
    this._config = config;
    if (!this.shadowRoot) {
      this.attachShadow({ mode: "open" });
      this.shadowRoot.addEventListener("click", event => this._click(event));
    }
    this._render();
  }

  set hass(hass) {
    this._hass = hass;
    const watched = [hass.states[this._config?.entity], hass.states["select.thermozona_heat_pump_mode"],
      hass.states["sensor.thermozona_hot_water"]];
    if (!this._previous || watched.some((state, i) => state !== this._previous[i])) {
      this._previous = watched;
      this._render();
    }
  }

  getCardSize() { return 4; }
  getGridOptions() { return { columns: 6, rows: 4, min_columns: 6 }; }
  _state() { return this._hass?.states[this._config?.entity]; }
  _available() { return ![undefined, "unknown", "unavailable"].includes(this._state()?.state); }
  _base() { const a = this._state()?.attributes || {}; return a.comfort_temperature ?? a.temperature; }
  _number(value) {
    return typeof value === "number" && Number.isFinite(value) ?
      value.toLocaleString("nl-NL", { minimumFractionDigits: 1, maximumFractionDigits: 1 }) : "—";
  }
  _escape(value) {
    return String(value ?? "").replace(/[&<>"']/g, c => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[c]));
  }
  _activity() {
    if (!this._available()) return { state: "unavailable", label: "Niet beschikbaar" };
    const action = this._state().attributes.hvac_action;
    if (action === "heating") return { state: "heating", label: "Verwarmen", icon: "mdi:fire" };
    if (action === "cooling") return { state: "cooling", label: "Koelen", icon: "mdi:snowflake" };
    if (action === "idle") return { state: "idle", label: "In rust" };
    if (action === "off" || this._state().state === "off") return { state: "off", label: "Uit" };
    return { state: "unknown", label: "Status onbekend" };
  }
  _description() {
    const s = this._state(), a = s?.attributes || {};
    if (!this._available()) return "Kamer niet beschikbaar";
    if (s.state === "off") return "Kamer staat uit";
    if (this._hass.states["select.thermozona_heat_pump_mode"]?.state === "off") return "Warmtepomp staat uit";
    if (!Number.isFinite(a.current_temperature)) return "Temperatuurmeting ontbreekt";
    if (this._hass.states["sensor.thermozona_hot_water"]?.attributes.space_heating_blocked) return "Warm water heeft voorrang";
    if (a.recovery_active) return "Voorverwarmen naar basis";
    const reduction = this._base() - a.scheduled_target_temperature;
    if (Number.isFinite(reduction) && reduction > 0.001) return `Schema −${this._number(reduction)} °C`;
    if (a.price_charging_boost_c > 0) return `Extra warmte +${this._number(a.price_charging_boost_c)} °C`;
    return "Geen aanpassing";
  }
  _html() {
    const s = this._state(), a = s?.attributes || {};
    const name = this._config.name || (a.friendly_name || this._config.entity).replace(/^Thermozona\s+/i, "");
    const base = this._base(), disabled = this._pending || !this._available() || !Number.isFinite(base);
    const off = s?.state === "off" || this._hass.states["select.thermozona_heat_pump_mode"]?.state === "off";
    const adjusted = this._available() && !off ? this._number(a.effective_target_temperature) : "—";
    const activity = this._activity();
    return `<style>
      :host{display:block;height:100%;container-type:inline-size;color:var(--primary-text-color,#212121);font-family:var(--primary-font-family,Roboto,sans-serif)}
      *{box-sizing:border-box}ha-card{display:flex;flex-direction:column;gap:12px;height:100%;padding:16px;border-radius:var(--ha-card-border-radius,12px);background:var(--ha-card-background,var(--card-background-color,#fff));border:1px solid var(--ha-card-border-color,var(--divider-color,#e0e0e0))}
      button{font:inherit;color:inherit;cursor:pointer;-webkit-tap-highlight-color:transparent}button:focus-visible{outline:2px solid var(--primary-color,#03a9f4);outline-offset:2px}button:disabled{opacity:.4;cursor:default}
      .room{display:flex;align-items:center;gap:8px;text-align:left;padding:0;border:0;background:none;min-height:40px;width:100%}.room ha-icon{flex:none;width:22px;--mdc-icon-size:22px;color:var(--secondary-text-color,#727272)}
      .room.heating ha-icon{color:var(--state-climate-heat-color,#ff9800)}.room.cooling ha-icon{color:var(--state-climate-cool-color,#2196f3)}
      .room-text{min-width:0}.activity{font-size:12px;font-weight:600;line-height:16px;margin-top:2px}.activity:not(.heating):not(.cooling){font-weight:400;color:var(--secondary-text-color,#727272)}
      .name{font-size:14px;font-weight:600;line-height:19px;overflow-wrap:anywhere}.measured{font-size:12px;font-weight:400;color:var(--secondary-text-color,#727272);margin-top:2px}
      .base-label{font-size:12px;color:var(--secondary-text-color,#727272);text-align:center;margin-bottom:6px}.controls{display:flex;align-items:center;justify-content:space-between;gap:6px}.adjust{width:38px;height:38px;border:1px solid var(--divider-color,#e0e0e0);border-radius:50%;background:var(--secondary-background-color,#f5f5f5);font-size:24px;line-height:1;flex:none}
      .base{font-size:26px;font-weight:500;font-variant-numeric:tabular-nums;white-space:nowrap}.unit{font-size:14px;font-weight:400}
      .target{margin-top:auto;border-top:1px solid var(--divider-color,#e0e0e0);padding-top:10px}.target-row{display:flex;align-items:baseline;justify-content:space-between;gap:8px;font-size:13px}.target-value{font-size:17px;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap}.reason{font-size:12px;line-height:17px;color:var(--secondary-text-color,#727272);margin-top:3px;overflow-wrap:anywhere}
      .error{font-size:12px;color:var(--error-color,#db4437);line-height:17px}
      @container(max-width:210px){ha-card{padding:12px;gap:8px}.adjust{width:34px;height:34px}.base{font-size:22px}.name{font-size:13px}.unit{font-size:12px}}
      @container(max-width:170px){ha-card{padding:10px}.room{gap:6px}.room ha-icon{width:18px;--mdc-icon-size:18px}.controls{gap:2px}.adjust{width:30px;height:34px}.base{font-size:20px}.unit{font-size:10px}}
    </style><ha-card>
      <button class="room ${activity.state}" data-action="info" aria-label="${this._escape(`Meer informatie over ${name}: ${activity.label}`)}">
        <ha-icon aria-hidden="true" icon="${this._escape(activity.icon || this._config.icon || "mdi:thermometer")}"></ha-icon>
        <div class="room-text"><div class="name">${this._escape(name)}</div><div class="activity ${activity.state}" role="status">${activity.label}</div><div class="measured">Gemeten ${this._number(a.current_temperature)} °C</div></div>
      </button>
      <div><div class="base-label">Basistemperatuur</div><div class="controls" role="group" aria-label="Basistemperatuur ${this._escape(name)}">
        <button class="adjust" data-action="decrease" aria-label="Basistemperatuur verlagen" ${disabled || base <= (a.min_temp ?? 5) ? "disabled" : ""}>−</button>
        <span class="base">${this._number(base)}<span class="unit"> °C</span></span>
        <button class="adjust" data-action="increase" aria-label="Basistemperatuur verhogen" ${disabled || base >= (a.max_temp ?? 30) ? "disabled" : ""}>+</button>
      </div></div>
      <div class="target" aria-live="polite"><div class="target-row"><span>Doel nu</span><span class="target-value">${adjusted} °C</span></div><div class="reason">${this._escape(this._description())}</div></div>
      ${this._error ? `<div class="error" role="alert">${this._escape(this._error)}</div>` : ""}
    </ha-card>`;
  }
  _render() {
    if (this.shadowRoot && this._hass && this._config) this.shadowRoot.innerHTML = this._html();
  }
  async _changeBase(direction) {
    if (this._pending || !this._available() || ![-1, 1].includes(direction)) return;
    const a = this._state().attributes, base = this._base();
    if (!Number.isFinite(base)) return;
    const step = a.target_temp_step > 0 ? a.target_temp_step : 0.5;
    const value = Math.min(a.max_temp ?? 30, Math.max(a.min_temp ?? 5, Number((base + direction * step).toFixed(3))));
    if (value === base) return;
    this._pending = true; this._error = ""; this._render();
    try {
      await this._hass.callService("climate", "set_temperature", { entity_id: this._config.entity, temperature: value });
    } catch (_) {
      this._error = "Basistemperatuur niet gewijzigd. Probeer opnieuw.";
    } finally {
      this._pending = false; this._render();
    }
  }
  async _click(event) {
    const button = event.target.closest?.("button[data-action]");
    if (!button || button.disabled || !this._hass) return;
    if (button.dataset.action === "info") {
      this.dispatchEvent(new CustomEvent("hass-more-info", { bubbles: true, composed: true, detail: { entityId: this._config.entity } }));
    } else if (button.dataset.action === "increase" || button.dataset.action === "decrease") {
      await this._changeBase(button.dataset.action === "increase" ? 1 : -1);
    }
  }
}

if (!customElements.get("thermozona-room-card")) customElements.define("thermozona-room-card", ThermozonaRoomCard);
window.customCards = window.customCards || [];
window.customCards.push({ type: "thermozona-room-card", name: "Thermozona kamer", description: "Basistemperatuur en huidig aangepast doel" });
