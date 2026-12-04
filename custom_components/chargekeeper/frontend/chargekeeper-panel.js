// Chargekeeper's dashboard. Every read and change goes through the chargekeeper/tool websocket command, which runs
// the same tools as the MCP server. The views are pure functions of the tools' JSON, so node tests render them.

const DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"];
const VIEWS = ["main", "explain", "settings", "sessions", "decisions"];
const KINDS = { All: null, Plans: "plan", Actions: "act", "Held back": "held", Outcomes: "outcome" };
const RANGES = { 7: "Last 7 days", 30: "Last 30 days", 365: "Last year" };
const COUNTS = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten"];
const WEEK_MS = 7 * 24 * 60 * 60 * 1000;
const TICK_MS = 15 * 60 * 1000;
// The forecast chart's drawing area inside its 1000 × 210 viewBox: room on the left for the axis, above for charge labels.
const PLOT = { left: 40, right: 990, top: 26, bottom: 180 };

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

// One formatter per time zone: building one is slow, and the forecast asks for every 15-minute tick of the week.
const FORMATTERS = new Map();

// The weekday, day of month, hour and minute at an instant in the Owner's time zone.
function localParts(ms, timeZone) {
  if (!FORMATTERS.has(timeZone)) {
    FORMATTERS.set(
      timeZone,
      new Intl.DateTimeFormat("en-GB", {
        weekday: "short",
        day: "numeric",
        hour: "numeric",
        minute: "numeric",
        hourCycle: "h23",
        timeZone,
      }),
    );
  }
  const parts = FORMATTERS.get(timeZone).formatToParts(ms);
  return Object.fromEntries(parts.map((p) => [p.type, p.value]));
}

function card(title, body, extra = "") {
  return `<section class="card"><h2>${esc(title)}${extra}</h2>${body}</section>`;
}

export function header(car, plan, view) {
  const tabs = VIEWS.map(
    (name) =>
      `<button class="tab${name === view ? " on" : ""}" data-view="${name}">${name[0].toUpperCase()}${name.slice(1)}</button>`,
  ).join("");
  const active = car.mode === "active";
  const mode = `<button class="switch" role="switch" aria-checked="${active}" data-mode="${active ? "passive" : "active"}"><span class="track"></span>Active</button>`;
  return `<header>
  <div><h1>${esc(car.name)}</h1><p class="muted">${esc(car.tag)} · ${esc(car.chemistry.toUpperCase().replace("_", "/"))} · ${car.usable_capacity_kwh} kWh · ${plan.readiness.days_learned} of ${plan.readiness.window_days} days learned</p></div>
  ${mode}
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
    `<p class="big">${pct(plan.level)}</p>${seen}${bar}<p class="muted">Health band ${pct(s.band_low)}–${pct(s.band_high)} · ready floor ${pct(plan.ready_level)}</p>`,
    ` <span class="note">charge limit ${esc(plan.charge_limit ?? "–")}%</span>`,
  );
}

export function chargesCard(plan, timeZone) {
  const rows = plan.charges.length
    ? plan.charges
        .map(
          (c) => `<li class="${c.solar ? "solar" : "grid-charge"}"><span>${when(c.start, timeZone)} → ${sameDay(c.start, c.end, timeZone) ? clock(c.end, timeZone) : when(c.end, timeZone)}</span>
  <span>${pct(c.level_from)} → ${pct(c.level_to)} · ${kwh(c.energy_kwh)}${c.cost == null ? "" : ` · ${c.cost.toFixed(2)}`}</span>
  <span class="tag">${c.solar ? "Solar" : "Grid"} · ${esc(c.for)}${c.short ? " · short" : ""}</span></li>`,
        )
        .join("")
    : `<li class="muted">No charges needed this week.</li>`;
  return card("Next charges", `<ul class="list">${rows}</ul>`, ` <a href="#" data-view="explain">Why this plan →</a>`);
}

function sameDay(a, b, timeZone) {
  const [first, second] = [a, b].map((iso) => localParts(Date.parse(iso), timeZone));
  return first.weekday === second.weekday && first.day === second.day;
}

// The forecast's level at a time: points are sorted, and a use is two points at one time, before and after.
function levelAt(points, t) {
  let before = points[0];
  for (const point of points) {
    if (point.t > t) return before.level + ((t - before.t) / (point.t - before.t)) * (point.level - before.level);
    before = point;
  }
  return before.level;
}

const FORECAST_LEGEND = `<div class="legend">
  <span><i class="key line"></i>Predicted level</span>
  <span><i class="key band"></i>Health band: keep the battery here</span>
  <span><i class="key floor"></i>Ready floor: never go below</span>
  <span><i class="key solar"></i>Solar charge</span>
  <span><i class="key grid-charge"></i>Grid charge</span>
  <span><i class="key need"></i>Need</span></div>`;

function chargesSentence(charges) {
  const total = charges.length;
  if (!total) return "No charges planned.";
  const solar = charges.filter((c) => c.solar).length;
  const planned = `${COUNTS[total] ?? total} charge${total === 1 ? "" : "s"} planned`;
  if (!solar) return `${planned}.`;
  if (solar === total) return `${planned}, ${total === 1 ? "from" : "all from"} solar.`;
  return `${planned}, ${(COUNTS[solar] ?? String(solar)).toLowerCase()} from solar.`;
}

export function forecastCard(plan, timeZone) {
  if (plan.forecast.length < 2) return card("Next 7 days", `<p class="muted">No forecast yet.</p>`);
  const points = plan.forecast.map((p) => ({ t: Date.parse(p.at), level: p.level }));
  const t0 = points[0].t;
  const end = t0 + WEEK_MS;
  // The forecast ends at its last change; the level holds from there.
  if (points.at(-1).t < end) points.push({ t: end, level: points.at(-1).level });
  const x = (t) => PLOT.left + ((Math.min(t, end) - t0) / WEEK_MS) * (PLOT.right - PLOT.left);
  const y = (level) => PLOT.bottom - (level / 100) * (PLOT.bottom - PLOT.top);
  const labelX = (t) => Math.min(Math.max(x(t), PLOT.left + 40), PLOT.right - 40);
  const s = plan.settings;
  const floor = plan.ready_level;
  const low = points.reduce((lowest, p) => (p.level < lowest.level ? p : lowest));
  const lowIsNow = low.t === t0;

  const svg = [];
  for (const level of [0, 50, 100]) {
    svg.push(`<line class="rule" x1="${PLOT.left}" x2="${PLOT.right}" y1="${y(level)}" y2="${y(level)}"/><text x="${PLOT.left - 8}" y="${y(level) + 4}" text-anchor="end">${level}%</text>`);
  }
  svg.push(`<rect class="band" x="${PLOT.left}" y="${y(s.band_high)}" width="${PLOT.right - PLOT.left}" height="${y(s.band_low) - y(s.band_high)}"/>`);
  svg.push(`<text x="${x(t0)}" y="${PLOT.bottom + 18}">Now</text>`);
  for (let t = Math.ceil(t0 / TICK_MS) * TICK_MS; t < end; t += TICK_MS) {
    const local = localParts(t, timeZone);
    const [hour, minute] = [Number(local.hour), Number(local.minute)];
    if (hour === 0 && minute === 0) svg.push(`<line class="rule" x1="${x(t)}" x2="${x(t)}" y1="${PLOT.top}" y2="${PLOT.bottom}"/>`);
    // Day names sit at noon, clear of the Now label.
    if (hour === 12 && minute === 0 && x(t) > x(t0) + 40) svg.push(`<text x="${x(t)}" y="${PLOT.bottom + 18}" text-anchor="middle">${local.weekday}</text>`);
  }
  for (const c of plan.charges) {
    const [start, stop] = [Date.parse(c.start), Date.parse(c.end)];
    svg.push(`<rect class="${c.solar ? "solar" : "grid-charge"}" x="${x(start)}" y="${PLOT.top}" width="${Math.max(x(stop) - x(start), 2)}" height="${PLOT.bottom - PLOT.top}"/>`);
    svg.push(`<text class="label" x="${labelX((start + stop) / 2)}" y="${PLOT.top - 8}" text-anchor="middle">${c.solar ? "Solar" : "Grid"} +${Math.round(c.level_to - c.level_from)}%</text>`);
  }
  svg.push(`<line class="floor" x1="${PLOT.left}" x2="${PLOT.right}" y1="${y(floor)}" y2="${y(floor)}"/><text class="floor" x="${PLOT.right}" y="${y(floor) + 14}" text-anchor="end">Ready floor ${pct(floor)}</text>`);
  const line = points.map((p) => `${x(p.t).toFixed(1)},${y(p.level).toFixed(1)}`).join(" ");
  svg.push(`<polygon class="area" points="${x(t0)},${PLOT.bottom} ${line} ${x(end)},${PLOT.bottom}"/><polyline class="level" points="${line}"/>`);
  svg.push(`<circle class="point" cx="${x(t0)}" cy="${y(points[0].level)}" r="4"/><text class="label" x="${x(t0) + 8}" y="${y(points[0].level) - 8}">${pct(points[0].level)}</text>`);
  if (!lowIsNow) {
    svg.push(`<circle class="point" cx="${x(low.t)}" cy="${y(low.level)}" r="4"/><text class="label" x="${x(low.t) - 6}" y="${Math.min(y(low.level) + 18, PLOT.bottom - 4)}" text-anchor="end">Low ${pct(low.level)}</text>`);
  }
  // Morning and departure needs sit on the ready floor, and a calibration need is its charge: only events get a marker.
  for (const need of plan.needs.filter((n) => n.reason === "event")) {
    const t = Date.parse(need.ready_by);
    if (t > end) continue;
    const level = levelAt(points, t);
    svg.push(`<circle class="need" cx="${x(t)}" cy="${y(level)}" r="4.5"/><text x="${labelX(t)}" y="${y(level) - 10}" text-anchor="middle">${esc(need.label)} ${pct(need.level)}</text>`);
  }

  const gap = Math.round(low.level - floor);
  const above = low.level >= floor;
  const pill = above ? `<span class="pill">Never below ${pct(low.level)}</span>` : `<span class="pill bad">Dips to ${pct(low.level)}</span>`;
  const distance = gap === 0 ? "at the ready floor" : `${Math.abs(gap)} point${Math.abs(gap) === 1 ? "" : "s"} ${above ? "above" : "below"} the ready floor`;
  const summary = `Lowest point ${lowIsNow ? "now" : when(new Date(low.t).toISOString(), timeZone)}, ${distance}. ${chargesSentence(plan.charges)}`;
  return card(
    "Next 7 days",
    `<p class="muted">${summary}</p>${FORECAST_LEGEND}
<div class="chartbox"><svg viewBox="0 0 1000 210" class="chart forecast" role="img" aria-label="Predicted charge level for the next 7 days">${svg.join("")}</svg></div>`,
    ` ${pill}`,
  );
}

export function needsCard(plan, needs, timeZone) {
  const added = new Set(needs.needs.filter((n) => n.source === "manual").map((n) => n.id));
  const rows = plan.needs
    .map(
      (n) => `<li><span>${esc(n.label)}</span><span class="level">${pct(n.level)}</span><span class="muted">by ${when(n.ready_by, timeZone)}</span>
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
  return card("Upcoming needs", `<ul class="list needs">${rows}${back}</ul>${form}`);
}

export function usageCard(usage) {
  const bars = DAYS.map((day) => {
    const d = usage.departures[day];
    const height = usage.window_days ? Math.round((d.departed_on / Math.max(d.days, 1)) * 100) : 0;
    return `<div class="day"><span class="well"><span class="fill" style="height:${height}%"></span></span><b>${day.slice(0, 2)}</b><span class="muted">${esc(d.usual ?? "–")}</span></div>`;
  }).join("");
  return card(
    "Usage by weekday",
    `<div class="days">${bars}</div><p class="muted">${esc(usage.pattern)} · ${usage.days_learned} of ${usage.window_days} days</p>`,
    ` <span class="note">p90 day ${pct(usage.daily_use_p90_percent)}</span>`,
  );
}

export function healthCard(health) {
  const usable = health.usable_capacity_kwh == null ? "–" : health.usable_capacity_kwh.toFixed(1);
  const sessions = `${health.sessions_used} session${health.sessions_used === 1 ? "" : "s"}`;
  return card(
    "Battery health",
    `<p class="big">${pct(health.state_of_health_percent)} <small>of new</small></p><p class="muted">${usable} of ${kwh(health.new_capacity_kwh)} · ${sessions}</p>`,
  );
}

export function commandsCard(plan) {
  const { used, budget } = plan.commands_today;
  return card(
    "API use today",
    `<p class="big">${used} <small>/ ${budget}</small></p><div class="bar" role="img" aria-label="${used} of ${budget} Tesla commands"><span class="level" style="width:${(used / budget) * 100}%"></span></div>`,
  );
}

export function mainView(data, timeZone) {
  return `<div class="board">
<div class="tiles">${nowCard(data.plan, timeZone)}${healthCard(data.health)}${commandsCard(data.plan)}</div>
${forecastCard(data.plan, timeZone)}
<div class="columns"><div class="side">${chargesCard(data.plan, timeZone)}${usageCard(data.usage)}</div><div class="side">${needsCard(data.plan, data.needs, timeZone)}</div></div>
</div>`;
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

const clock = (iso, timeZone) =>
  new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone });
const money = (value) => (value == null ? "–" : value.toFixed(2));

function score(label, value, note, tone = "muted") {
  return `<div class="score"><div class="label">${esc(label)}</div><p class="big">${value}</p><div class="${tone}">${note}</div></div>`;
}

function scores(review) {
  const { met, missed } = review.needs;
  const diff = review.cost == null || review.planned_cost == null ? null : review.cost - review.planned_cost;
  const days = Math.max(review.days_scored, 1);
  return `<div class="scores">${[
    score("Needs met", `${met} / ${met + missed}`, missed ? `${missed} missed` : "none missed", missed ? "bad" : "good"),
    score(
      "Home charging",
      money(review.cost),
      diff == null ? `${kwh(review.home_kwh)} at home` : `${money(Math.abs(diff))} ${diff > 0 ? "over" : "under"} plan`,
      diff == null ? "muted" : diff > 0 ? "bad" : "good",
    ),
    score("Above band high", `${review.hours_above} h`, `above ${pct(review.band_high)}`),
    score("Below reserve", `${review.hours_below} h`, `below ${pct(review.reserve_floor)}`),
    score("Tesla commands", review.commands, `avg ${Math.round(review.commands / days)} a day of ${review.budget}`),
  ].join("")}</div>`;
}

function entryRow(entry, lead, timeZone) {
  const time = entry.last_at ? `${clock(entry.at, timeZone)}–${clock(entry.last_at, timeZone)}` : clock(entry.at, timeZone);
  const folded = entry.repeats > 1 ? ` · ${entry.repeats} runs folded` : "";
  return `<li class="${lead.has(entry.seq) ? "lead" : ""}" data-kind="${entry.kind}"><span class="seq">#${entry.seq}</span><span class="seq" title="${esc(entry.at)}">${time}</span><span class="kind ${entry.kind}">${entry.kind}</span><span><b>${esc(entry.summary)}</b><div class="muted">${esc(entry.detail)}${folded}</div></span></li>`;
}

export function decisionsView(data, timeZone, kind = null) {
  const review = data.review;
  const miss = review.misses[0];
  const lead = new Set(miss?.lead ?? []);
  const range = `<select data-range aria-label="Range">${Object.entries(RANGES)
    .map(([days, label]) => `<option value="${days}"${Number(days) === review.days ? " selected" : ""}>${label}</option>`)
    .join("")}</select> <button data-tool="export_csv" data-records="decisions">Export CSV</button>`;
  const missCard = miss
    ? `<section class="card miss"><h2>Missed: ${esc(miss.outcome.data.label)} ${when(miss.outcome.data.ready_by, timeZone)}</h2><p>${esc(miss.outcome.detail)}.</p><p class="muted">Highlighted entries below led to it.</p></section>`
    : "";
  const filters = Object.entries(KINDS)
    .map(([label, value]) => `<button class="tab${value === kind ? " on" : ""}" data-kind="${value ?? ""}">${label}</button>`)
    .join(" ");
  const entries = data.decisions.decisions.filter((entry) => !kind || entry.kind === kind);
  const rows = entries.map((entry) => entryRow(entry, lead, timeZone)).join("") || `<li class="muted">Nothing logged yet.</li>`;
  return `<div class="stack">${card(RANGES[review.days] ?? `Last ${review.days} days`, scores(review), range)}${missCard}${card("Decision log", `<p>${filters}</p><ol class="log" aria-label="Decision log, newest first">${rows}</ol>`)}</div>`;
}

export function render(view, data, timeZone, kind = null) {
  const body = {
    main: () => mainView(data, timeZone),
    explain: () => explainView(data),
    settings: () => settingsView(data),
    sessions: () => sessionsView(data, timeZone),
    decisions: () => decisionsView(data, timeZone, kind),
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

export async function load(call, car, days = 7) {
  const reads = { status: "get_status", plan: "get_plan", explain: "explain_plan", usage: "get_usage", health: "get_health", sessions: "list_sessions", solar: "get_solar", needs: "list_needs", decisions: "list_decisions", review: "review_decisions" };
  const args = (tool) => (tool === "get_status" ? {} : tool === "review_decisions" ? { car, days } : { car });
  const entries = await Promise.all(Object.entries(reads).map(async ([key, tool]) => [key, await call(tool, args(tool))]));
  const data = Object.fromEntries(entries);
  data.status = data.status.cars.find((c) => c.name === car) ?? data.status.cars[0];
  return data;
}

const STYLE = `:host{display:block;background:#F4F5F7;color:#16181D;font:14px/1.5 Inter,system-ui,sans-serif;min-height:100vh;padding:24px 16px}
header{display:grid;grid-template-columns:minmax(0,1fr) auto;align-items:center;gap:4px 16px;max-width:1100px;margin:auto}header>div{display:contents}header .muted{grid-column:1/-1;margin:0}header .switch{grid-row:1;grid-column:2}
h1{margin:0;font-size:24px}h2{font-size:15px;margin:0 0 12px;display:flex;justify-content:space-between}h3{margin:0;font-size:14px}
.muted{color:#5B6270}.big{font-size:32px;font-weight:600;margin:0}a,.link{color:#1F5FC4;background:none;border:0;cursor:pointer;font:inherit;padding:0}
nav,.grid,.banner,.error{max-width:1100px;margin:16px auto}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
.card{background:#fff;border:1px solid #E3E6EB;border-radius:14px;padding:20px;overflow-x:auto}
.banner{box-sizing:border-box;background:#fff;border:1px solid #E3E6EB;border-radius:14px;padding:12px 20px}.error{color:#B42318}
button{font:inherit;border:1px solid #E3E6EB;background:#fff;border-radius:8px;padding:6px 12px;cursor:pointer}
.tab.on{background:#1F5FC4;color:#fff;border-color:#1F5FC4}.switch{display:flex;align-items:center;gap:8px;border:0;background:none;padding:4px 0;font-weight:500}.track{position:relative;width:36px;height:20px;border-radius:10px;background:#C9CED6;transition:background .15s}.track::after{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:#fff;transition:transform .15s}.switch[aria-checked=true] .track{background:#1F5FC4}.switch[aria-checked=true] .track::after{transform:translateX(16px)}.switch:focus-visible{outline:2px solid #1F5FC4;outline-offset:2px}
.bar{position:relative;height:12px;background:#EEF0F3;border-radius:6px;margin:12px 0;overflow:hidden}
.bar span{position:absolute;top:0;bottom:0}.bar .band{background:#CDE7E4;opacity:.6}.bar .level{left:0;background:#1F5FC4;opacity:.8}.bar .floor{width:2px;background:#8A5300}
.list{list-style:none;margin:0;padding:0}.list li{display:flex;flex-wrap:wrap;justify-content:space-between;gap:8px;padding:8px 0;border-top:1px solid #E3E6EB}
.chart{width:100%;height:auto}.chart .band{fill:#CDE7E4}.chart .floor{stroke:#8A5300;stroke-dasharray:6 4}.chart .level{fill:none;stroke:#1F5FC4;stroke-width:2}
.chart circle{fill:#1F5FC4}.steps li{margin-bottom:12px}
.board{display:grid;gap:12px;max-width:1100px;margin:16px auto}.board .card{padding:16px 20px;display:grid;gap:8px;align-content:start;min-width:0}
.board h2{margin:0;align-items:baseline;gap:8px}.board p{margin:0}.board .bar{height:10px;margin:0}
.board .big{font-size:28px;line-height:1.1;font-variant-numeric:tabular-nums}.big small,.note{font-size:14px;font-weight:400;color:#5B6270}.note{font-size:13px}
.tiles{display:grid;grid-template-columns:2fr 1fr 1fr;gap:12px}.columns{display:grid;grid-template-columns:1fr 1fr;gap:12px;align-items:start}.side{display:grid;gap:12px}
.pill{font-size:12px;font-weight:500;border-radius:999px;padding:1px 8px;background:#EEF0F3;color:#1E7F4F;white-space:nowrap}.pill.bad{color:#B3261E}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:12px;color:#5B6270}.key{display:inline-block;width:14px;height:10px;border-radius:2px;margin-right:6px;vertical-align:-1px}
.key.line{height:3px;background:#1F5FC4;vertical-align:3px}.key.band{background:#CDE7E4}.key.floor{height:0;border-top:2px dashed #8A5300;vertical-align:3px}
.key.solar{background:#E6A23C;opacity:.5}.key.grid-charge{background:#1F5FC4;opacity:.3}.key.need{width:8px;height:8px;border:1.5px solid #16181D;border-radius:50%}
.chartbox{overflow-x:auto}.chart.forecast{display:block;min-width:620px}.forecast text{fill:#5B6270;font:11px Inter,system-ui,sans-serif}.forecast .label{fill:#16181D;font-weight:500}
.forecast text.floor{fill:#8A5300;stroke:none}.forecast line.floor{stroke-dasharray:5 4;stroke-width:1.5}.forecast .rule{stroke:#E3E6EB}
.forecast .area{fill:#1F5FC4;opacity:.08}.forecast .solar{fill:#E6A23C;opacity:.18}.forecast .grid-charge{fill:#1F5FC4;opacity:.12}.forecast .need{fill:#fff;stroke:#16181D;stroke-width:1.5}
.board .list li:first-child{border-top:0}.tag{font-size:12px;font-weight:500}.list li.solar .tag{color:#E6A23C}.list li.grid-charge .tag{color:#1F5FC4}
.board h2 a{font-size:13px;font-weight:400;text-decoration:none}
.list.needs li{display:grid;grid-template-columns:1fr 3.5em 8.5em 4.5em;align-items:baseline;gap:12px}.needs .level{text-align:right;font-variant-numeric:tabular-nums}.needs .link{justify-self:end}.needs li.muted span{grid-column:1/4}
.days{display:grid;grid-template-columns:repeat(7,1fr);gap:6px;text-align:center;font-size:12px}.day b{display:block;font-weight:500}
.well{height:44px;display:flex;align-items:flex-end;background:#EEF0F3;border-radius:4px;overflow:hidden}.fill{width:100%;background:#CDE7E4}
.board form{margin-top:0;gap:8px}.board input{min-width:0;flex:1 1 90px;padding:5px 8px}
@media (max-width:760px){.tiles{grid-template-columns:1fr 1fr}.tiles>:first-child{grid-column:1/-1}.columns{grid-template-columns:1fr}}
form{display:flex;flex-wrap:wrap;gap:12px;align-items:end;margin-top:12px}label{display:flex;flex-direction:column;gap:4px;color:#5B6270}
label.check{flex-direction:row;align-items:center}input,select{font:inherit;padding:6px 8px;border:1px solid #E3E6EB;border-radius:8px}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 8px;border-top:1px solid #E3E6EB;white-space:nowrap}
.stack{display:grid;gap:16px;max-width:1100px;margin:16px auto}.scores{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:16px}
.score .big{font-size:26px}.score .label{font-size:12px;color:#5B6270;text-transform:uppercase;letter-spacing:.05em}.good{color:#1E7F4F}.bad{color:#B3261E}
.miss{border-left:3px solid #B3261E}.miss p{margin:0 0 8px;max-width:65ch}.log{list-style:none;margin:0;padding:0}
.log li{display:grid;grid-template-columns:52px 96px 74px 1fr;gap:12px;padding:10px 0;border-top:1px solid #E3E6EB;align-items:baseline}
.log li:first-child{border-top:0}.log li.lead{background:#FBEFEE}.seq{font:12px ui-monospace,Menlo,monospace;color:#5B6270}
.kind{font-size:11px;text-transform:uppercase;letter-spacing:.06em;border-radius:4px;padding:1px 6px;justify-self:start;background:#EEF1F6}
.kind.act{color:#1F5FC4}.kind.held{color:#9A6700}.kind.outcome{color:#1E7F4F}
@media (max-width:560px){.log li{grid-template-columns:44px 1fr}.log li>:nth-child(n+2){grid-column:2}.log li>:last-child{grid-column:1/-1}.list.needs li{grid-template-columns:1fr auto 4.5em;row-gap:2px}.needs li>:nth-child(3){grid-row:2;grid-column:1/-1}
.legend{flex-direction:column}nav{display:grid;grid-template-columns:repeat(5,auto);gap:4px}.tab{padding:6px 4px}
form[data-tool="add_need"]{display:grid;grid-template-columns:1fr 1fr}form[data-tool="add_need"]>:first-child,form[data-tool="add_need"]>button{grid-column:1/-1}}`;

// Node has no DOM: the tests only import the views.
class ChargekeeperPanel extends (globalThis.HTMLElement ?? class {}) {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this.view = "main";
    this.kind = null;
    this.days = 7;
    this.car = null;
    this.data = null;
    this.shadowRoot.addEventListener("click", (event) => this.onClick(event));
    this.shadowRoot.addEventListener("submit", (event) => this.onSubmit(event));
    this.shadowRoot.addEventListener("change", (event) => this.onChange(event));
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
      this.data = await load((tool, args) => this.call(tool, args), this.car, this.days);
      this.redraw();
    } catch (err) {
      this.show(`<p class="error">${esc(err.message)}</p>`);
    }
  }

  redraw() {
    this.show(render(this.view, this.data, this._hass.config.time_zone, this.kind));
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
    const target = event.target.closest("[data-view],[data-mode],button[data-tool],button[data-kind]");
    if (!target) return;
    event.preventDefault();
    const d = target.dataset;
    if (d.view) {
      this.view = d.view;
      this.redraw();
    } else if (d.kind !== undefined) {
      this.kind = d.kind || null;
      this.redraw();
    } else if (d.mode) this.run("set_mode", { mode: d.mode });
    else if (d.tool === "skip_need") this.run("skip_need", { need: d.need, undo: !!d.undo });
    else if (d.tool === "remove_need") this.run("remove_need", { id: d.need });
    else if (d.tool === "export_csv") this.run("export_csv", { records: d.records });
    else if (d.reset) this.run("set_settings", { reset: true });
  }

  onChange(event) {
    if (!("range" in event.target.dataset)) return;
    this.days = Number(event.target.value);
    this.refresh();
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
