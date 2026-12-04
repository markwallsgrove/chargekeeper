// Chargekeeper's dashboard. Every read and change goes through the chargekeeper/tool websocket command, which runs
// the same tools as the MCP server. The views are pure functions of the tools' JSON, so node tests render them.

const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const VIEWS = ["main", "explain", "settings", "sessions"];

export function esc(value) {
  return String(value ?? "").replace(
    /[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c],
  );
}

const pct = (value) => (value == null ? "–" : `${Math.round(value)}%`);
const kwh = (value) => (value == null ? "–" : `${value.toFixed(1)} kWh`);

export function when(iso, timeZone) {
  return new Date(iso).toLocaleString("en-GB", {
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    timeZone,
  });
}

function card(title, body, extra = "") {
  return `<section class="card"><h2>${esc(title)}${extra}</h2>${body}</section>`;
}

export function header(car, plan, view) {
  const tabs = VIEWS.map(
    (name) =>
      `<button class="tab${name === view ? " on" : ""}" data-view="${name}">${name[0].toUpperCase()}${name.slice(1)}</button>`,
  ).join("");
  const mode = ["passive", "active"]
    .map((m) => `<button class="mode${m === car.mode ? " on" : ""}" data-mode="${m}">${m === "passive" ? "Passive" : "Active"}</button>`)
    .join("");
  return `<header>
  <div><h1>${esc(car.name)}</h1><p class="muted">${esc(car.tag)} · ${esc(car.chemistry.toUpperCase().replace("_", "/"))} · ${car.usable_capacity_kwh} kWh · ${plan.readiness.days_learned} of ${plan.readiness.window_days} days learned</p></div>
  <div class="toggle">${mode}</div>
</header><nav>${tabs}</nav>${
    car.mode === "passive"
      ? `<p class="banner">Passive: Chargekeeper only plans. ${esc(plan.readiness.summary)}</p>`
      : ""
  }`;
}

export function nowCard(plan, timeZone) {
  const s = plan.settings;
  const seen = plan.level_seen_at ? `<p class="muted">Assumed until the car reports · last seen ${when(plan.level_seen_at, timeZone)}</p>` : "";
  const bar = `<div class="bar" role="img" aria-label="Level ${pct(plan.level)}">
  <span class="level" style="width:${plan.level ?? 0}%"></span>
  <span class="band" style="left:${s.band_low}%;width:${s.band_high - s.band_low}%"></span>
  <span class="floor" style="left:${plan.ready_level}%"></span></div>`;
  return card(
    "Now",
    `<p class="big">${pct(plan.level)}</p>${seen}${bar}<p class="muted">Health band ${pct(s.band_low)}–${pct(s.band_high)} · ready floor ${pct(plan.ready_level)} · charge limit ${esc(plan.charge_limit ?? "–")}%</p>`,
  );
}

export function chargesCard(plan, timeZone) {
  const rows = plan.charges.length
    ? plan.charges
        .map(
          (c) => `<li class="${c.solar ? "solar" : "grid"}"><span>${when(c.start, timeZone)} → ${when(c.end, timeZone)}</span>
  <span>${pct(c.level_from)} → ${pct(c.level_to)} · ${kwh(c.energy_kwh)}${c.cost == null ? "" : ` · ${c.cost.toFixed(2)}`}</span>
  <span class="muted">${c.solar ? "Solar" : "Grid"} · ${esc(c.for)}${c.short ? " · short" : ""}</span></li>`,
        )
        .join("")
    : `<li class="muted">No charges needed this week.</li>`;
  return card("Next charges", `<ul class="list">${rows}</ul>`, ` <a href="#" data-view="explain">Why this plan →</a>`);
}

export function forecastChart(plan) {
  const points = plan.forecast;
  if (points.length < 2) return card("7-day forecast", `<p class="muted">No forecast yet.</p>`);
  const t0 = Date.parse(points[0].at);
  const span = Math.max(Date.parse(points.at(-1).at) - t0, 1);
  const x = (iso) => ((Date.parse(iso) - t0) / span) * 700;
  const y = (level) => 200 - level * 2;
  const s = plan.settings;
  const line = points.map((p) => `${x(p.at).toFixed(1)},${y(p.level).toFixed(1)}`).join(" ");
  const marks = plan.charges
    .map(
      (c) =>
        `<rect class="${c.solar ? "solar" : "grid"}" x="${x(c.start).toFixed(1)}" y="196" width="${Math.max(x(c.end) - x(c.start), 2).toFixed(1)}" height="4"/>`,
    )
    .join("");
  return card(
    "7-day forecast",
    `<svg viewBox="0 0 700 200" class="chart" role="img" aria-label="Forecast level">
  <rect class="band" x="0" y="${y(s.band_high)}" width="700" height="${(s.band_high - s.band_low) * 2}"/>
  <line class="floor" x1="0" x2="700" y1="${y(plan.ready_level)}" y2="${y(plan.ready_level)}"/>
  <polyline class="level" points="${line}"/>${marks}</svg>`,
  );
}

export function needsCard(plan, needs, timeZone) {
  const added = new Set(needs.needs.filter((n) => n.source === "manual").map((n) => n.id));
  const rows = plan.needs
    .map(
      (n) => `<li><span>${esc(n.label)}</span><span>${pct(n.level)} by ${when(n.ready_by, timeZone)}</span>
  ${
    added.has(n.key)
      ? `<button class="link" data-tool="remove_need" data-need="${esc(n.key)}">Remove</button>`
      : `<button class="link" data-tool="skip_need" data-need="${esc(n.key)}">Skip</button>`
  }</li>`,
    )
    .join("");
  const back = plan.skipped
    .map((key) => `<li class="muted"><span>${esc(key)} skipped</span><button class="link" data-tool="skip_need" data-need="${esc(key)}" data-undo="1">Put back</button></li>`)
    .join("");
  const form = `<form data-tool="add_need"><input name="at" type="datetime-local" required aria-label="Leaves at">
  <input name="km" type="number" min="0" max="2000" placeholder="km" aria-label="Trip km">
  <input name="label" placeholder="What for" maxlength="100" aria-label="What for"><button>Add need</button></form>`;
  return card("Upcoming needs", `<ul class="list">${rows}${back}</ul>${form}`);
}

export function usageCard(usage) {
  const bars = DAYS.map((day) => {
    const d = usage.departures[day];
    const height = usage.window_days ? Math.round((d.departed_on / Math.max(d.days, 1)) * 100) : 0;
    return `<div class="day"><span class="col" style="height:${height}%"></span><b>${day.slice(0, 2)}</b><small>${esc(d.usual ?? "–")}</small></div>`;
  }).join("");
  return card(
    "Usage by weekday",
    `<div class="days">${bars}</div><p class="muted">${esc(usage.pattern)} · p90 day ${pct(usage.daily_use_p90_percent)} · ${usage.days_learned} of ${usage.window_days} days</p>`,
  );
}

export function healthCard(health) {
  return card(
    "Battery health",
    `<p class="big">${pct(health.state_of_health_percent)}</p><p class="muted">${kwh(health.usable_capacity_kwh)} of ${kwh(health.new_capacity_kwh)} new · from ${health.sessions_used} sessions</p>`,
  );
}

export function commandsCard(plan) {
  const { used, budget } = plan.commands_today;
  return card(
    "API use today",
    `<p class="big">${used} / ${budget}</p><div class="bar"><span class="level" style="width:${(used / budget) * 100}%"></span></div><p class="muted">Tesla commands against the daily budget</p>`,
  );
}

export function mainView(data, timeZone) {
  return `<div class="grid">${nowCard(data.plan, timeZone)}${commandsCard(data.plan)}${chargesCard(data.plan, timeZone)}${forecastChart(data.plan)}${needsCard(data.plan, data.needs, timeZone)}${usageCard(data.usage)}${healthCard(data.health)}</div>`;
}

export function explainView(data) {
  const steps = data.explain.steps.map((s) => `<li><h3>${esc(s.title)}</h3><p>${esc(s.text)}</p></li>`).join("");
  return card("Why this plan", `<ol class="steps">${steps}</ol><p class="muted">Planned ${esc(data.explain.planned_at)} · replans ${esc(data.explain.replans)}</p>`);
}

function field(name, label, value, attrs = "") {
  return `<label>${esc(label)}<input name="${name}" value="${esc(value)}" ${attrs}></label>`;
}

function check(name, label, value) {
  return `<label class="check"><input type="checkbox" name="${name}"${value ? " checked" : ""}>${esc(label)}</label>`;
}

export function settingsView(data) {
  const car = data.status;
  const s = car.settings;
  const num = 'type="number" step="any"';
  const battery = `<form data-tool="set_settings">
  ${field("reserve_floor", "Reserve floor %", s.reserve_floor, num)}${field("band_low", "Band low %", s.band_low, num)}${field("band_high", "Band high %", s.band_high, num)}
  <label>Readiness margin<select name="readiness_percentile">${[75, 90, 95].map((v) => `<option${v === s.readiness_percentile ? " selected" : ""}>${v}</option>`).join("")}</select></label>
  ${field("ready_before_minutes", "Ready before need, min", s.ready_before_minutes, num)}${check("calibration", "Weekly calibration charge", s.calibration)}
  ${check("solar", "Charge from spare solar", s.solar)}${field("solar_start_w", "Solar start, W", s.solar_start_w, num)}${field("solar_start_minutes", "Solar start after, min", s.solar_start_minutes, num)}
  ${field("solar_import_w", "Grid import allowed, W", s.solar_import_w, num)}${field("solar_margin", "Forecast margin %", s.solar_margin, num)}
  <button>Save</button> <button type="button" class="link" data-tool="set_settings" data-reset="1">Reset to defaults</button></form>`;
  const t = car.tariff ?? { preset: "flat", price: "", export_price: 0 };
  const presets = ["octopus_go", "intelligent_octopus_go", "flat", "custom", "price_entities"];
  const tariff = `<form data-tool="set_tariff">
  <label>Preset<select name="preset">${presets.map((p) => `<option${p === t.preset ? " selected" : ""}>${p}</option>`).join("")}</select></label>
  ${field("price", "Price per kWh", t.price, num + " required")}${field("off_peak_price", "Off-peak price per kWh", t.off_peak_price ?? "", num)}
  ${field("export_price", "Export price per kWh", t.export_price, num)}${field("price_entities", "Price entities, comma separated", (t.price_entities ?? []).join(", "))}
  <button>Save</button></form>`;
  const solar = data.solar;
  const solarForm = `<form data-tool="set_solar">
  ${field("forecast", "Forecast entries, comma separated", solar.forecast.map((f) => f.entry_id).join(", "))}
  ${solar.forecast.length ? `<p class="muted">${esc(solar.forecast.map((f) => f.title ?? f.entry_id).join(", "))}</p>` : ""}
  ${field("weather", "Weather entity", solar.weather ?? "")}${field("grid_export", "Grid export sensor", solar.grid_export ?? "")}<button>Save</button></form>`;
  const alerts = `<form data-tool="set_calendars">${field("calendars", "Calendars, comma separated", data.needs.calendars.join(", "))}<button>Save</button></form>
  <form data-tool="set_notify">${field("service", "Notify service", car.notify ?? "", 'placeholder="notify.mobile_app_phone"')}<button>Save</button></form>
  <p class="muted">Car tag ${esc(car.tag)}: tag calendar events with it.</p>`;
  return `<div class="grid">${card("Battery and solar", battery)}${card("Tariff", tariff)}${card("Solar forecast", solarForm)}${card("Calendar and alerts", alerts)}</div>`;
}

export function sessionsView(data, timeZone) {
  const rows = data.sessions.sessions
    .map(
      (s) => `<tr><td>${when(s.started_at, timeZone)}</td><td>${esc(s.location)}</td><td>${pct(s.level_before)} → ${pct(s.level_after)}</td>
  <td>${kwh(s.energy_added_kwh)}</td><td>${kwh(s.wall_energy_kwh)}</td><td>${s.efficiency == null ? "–" : pct(s.efficiency * 100)}</td><td>${kwh(s.capacity_kwh)}</td></tr>`,
    )
    .join("");
  const capacities = data.sessions.sessions.filter((s) => s.capacity_kwh != null).reverse();
  const top = data.health.new_capacity_kwh;
  const chart = capacities
    .map((s, i) => `<circle cx="${((i + 0.5) / capacities.length) * 700}" cy="${200 - (s.capacity_kwh / top) * 180}" r="4"/>`)
    .join("");
  const table = `<table><thead><tr><th>When</th><th>Where</th><th>Level</th><th>Into battery</th><th>From wall</th><th>Efficiency</th><th>Capacity est.</th></tr></thead><tbody>${rows || `<tr><td colspan="7" class="muted">No sessions yet.</td></tr>`}</tbody></table>`;
  const exports = `<button data-tool="export_csv" data-records="sessions">Export sessions CSV</button> <button data-tool="export_csv" data-records="trips">Export trips CSV</button>`;
  return `<div class="grid">${card("Charge sessions", table + exports)}${card("Capacity", `<svg viewBox="0 0 700 200" class="chart" role="img" aria-label="Capacity per session"><line class="floor" x1="0" x2="700" y1="20" y2="20"/>${chart}</svg>`)}${healthCard(data.health)}</div>`;
}

export function render(view, data, timeZone) {
  const body = {
    main: () => mainView(data, timeZone),
    explain: () => explainView(data),
    settings: () => settingsView(data),
    sessions: () => sessionsView(data, timeZone),
  }[view]();
  return header(data.status, data.plan, view) + body;
}

const NUMBERS = new Set([
  "reserve_floor", "band_low", "band_high", "readiness_percentile", "ready_before_minutes", "solar_start_w",
  "solar_start_minutes", "solar_import_w", "solar_margin", "price", "off_peak_price", "export_price", "km",
]);
const LISTS = new Set(["calendars", "price_entities", "forecast"]);

// A form's fields as tool arguments: numbers as numbers, lists split on commas, empty optional fields left out.
export function formArgs(tool, entries) {
  const args = {};
  for (const [name, value] of entries) {
    if (LISTS.has(name)) args[name] = value.split(",").map((v) => v.trim()).filter(Boolean);
    else if (value === "") continue;
    else if (value === "on") args[name] = true;
    else args[name] = NUMBERS.has(name) ? Number(value) : value;
  }
  if (tool === "set_settings") for (const name of ["calibration", "solar"]) args[name] ??= false;
  return args;
}

export async function load(call, car) {
  const reads = { status: "get_status", plan: "get_plan", explain: "explain_plan", usage: "get_usage", health: "get_health", sessions: "list_sessions", solar: "get_solar", needs: "list_needs" };
  const entries = await Promise.all(Object.entries(reads).map(async ([key, tool]) => [key, await call(tool, tool === "get_status" ? {} : { car })]));
  const data = Object.fromEntries(entries);
  data.status = data.status.cars.find((c) => c.name === car) ?? data.status.cars[0];
  return data;
}

const STYLE = `:host{display:block;background:#F4F5F7;color:#16181D;font:14px/1.5 Inter,system-ui,sans-serif;min-height:100vh;padding:24px 16px}
header{display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap;max-width:1100px;margin:auto}
h1{margin:0;font-size:24px}h2{font-size:15px;margin:0 0 12px;display:flex;justify-content:space-between}h3{margin:0;font-size:14px}
.muted{color:#5B6270}.big{font-size:32px;font-weight:600;margin:0}a,.link{color:#1F5FC4;background:none;border:0;cursor:pointer;font:inherit;padding:0}
nav,.grid,.banner,.error{max-width:1100px;margin:16px auto}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
.card{background:#fff;border:1px solid #E3E6EB;border-radius:14px;padding:20px;overflow-x:auto}
.banner{background:#fff;border:1px solid #E3E6EB;border-radius:14px;padding:12px 20px}.error{color:#B42318}
button{font:inherit;border:1px solid #E3E6EB;background:#fff;border-radius:8px;padding:6px 12px;cursor:pointer}
.tab.on,.mode.on{background:#1F5FC4;color:#fff;border-color:#1F5FC4}.toggle{display:flex;gap:4px}
.bar{position:relative;height:12px;background:#EEF0F3;border-radius:6px;margin:12px 0;overflow:hidden}
.bar span{position:absolute;top:0;bottom:0}.bar .band{background:#CDE7E4;opacity:.6}.bar .level{left:0;background:#1F5FC4;opacity:.8}.bar .floor{width:2px;background:#8A5300}
.list{list-style:none;margin:0;padding:0}.list li{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;padding:8px 0;border-top:1px solid #E3E6EB}
.list li.solar{border-left:3px solid #E6A23C;padding-left:8px}.list li.grid{border-left:3px solid #1F5FC4;padding-left:8px}
.chart{width:100%;height:auto}.chart .band{fill:#CDE7E4}.chart .floor{stroke:#8A5300;stroke-dasharray:6 4}.chart .level{fill:none;stroke:#1F5FC4;stroke-width:2}
.chart .solar{fill:#E6A23C}.chart .grid{fill:#1F5FC4}.chart circle{fill:#1F5FC4}
.days{display:flex;gap:8px;height:120px;align-items:flex-end}.day{flex:1;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;height:100%}
.col{width:100%;background:#CDE7E4;border-radius:4px 4px 0 0}.steps li{margin-bottom:12px}
form{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin-top:12px}label{display:flex;flex-direction:column;gap:4px;color:#5B6270}
label.check{flex-direction:row;align-items:center}input,select{font:inherit;padding:6px 8px;border:1px solid #E3E6EB;border-radius:8px}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 8px;border-top:1px solid #E3E6EB;white-space:nowrap}`;

// Node has no DOM: the tests only import the views.
class ChargekeeperPanel extends (globalThis.HTMLElement ?? class {}) {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.view = "main";
    this.car = null;
    this.data = null;
    this.shadowRoot.addEventListener("click", (event) => this.onClick(event));
    this.shadowRoot.addEventListener("submit", (event) => this.onSubmit(event));
  }

  set hass(hass) {
    const first = !this._hass;
    this._hass = hass;
    if (first) this.refresh();
  }

  call(tool, args) {
    return this._hass.callWS({ type: "chargekeeper/tool", tool, args });
  }

  async refresh() {
    try {
      if (!this.car) this.car = (await this.call("get_status", {})).cars[0]?.name;
      if (!this.car) return this.show(`<p class="banner">Add a car to Chargekeeper first.</p>`);
      this.data = await load((tool, args) => this.call(tool, args), this.car);
      this.show(render(this.view, this.data, this._hass.config.time_zone));
    } catch (err) {
      this.show(`<p class="error">${esc(err.message)}</p>`);
    }
  }

  show(html) {
    this.shadowRoot.innerHTML = `<style>${STYLE}</style>${html}`;
  }

  async run(tool, args) {
    try {
      const result = await this.call(tool, { car: this.car, ...args });
      if (result?.confirm_needed && confirm(result.question)) return this.run(tool, { ...args, confirm: true });
      if (tool === "export_csv") {
        const link = document.createElement("a");
        link.href = URL.createObjectURL(new Blob([result.csv], { type: "text/csv" }));
        link.download = result.filename;
        link.click();
      }
      await this.refresh();
    } catch (err) {
      this.shadowRoot.prepend(Object.assign(document.createElement("p"), { className: "error", textContent: err.message }));
    }
  }

  onClick(event) {
    const target = event.target.closest("[data-view],[data-mode],button[data-tool]");
    if (!target) return;
    event.preventDefault();
    const d = target.dataset;
    if (d.view) {
      this.view = d.view;
      this.show(render(this.view, this.data, this._hass.config.time_zone));
    } else if (d.mode) this.run("set_mode", { mode: d.mode });
    else if (d.tool === "skip_need") this.run("skip_need", { need: d.need, undo: !!d.undo });
    else if (d.tool === "remove_need") this.run("remove_need", { id: d.need });
    else if (d.tool === "export_csv") this.run("export_csv", { records: d.records });
    else if (d.reset) this.run("set_settings", { reset: true });
  }

  onSubmit(event) {
    event.preventDefault();
    const tool = event.target.dataset.tool;
    this.run(tool, formArgs(tool, new FormData(event.target).entries()));
  }
}

if (globalThis.customElements && !customElements.get("chargekeeper-panel")) {
  customElements.define("chargekeeper-panel", ChargekeeperPanel);
}
