// The panel's views, rendered from what the tools return (tests/fixtures/panel.json, checked by tests/test_panel.py).
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { esc, formArgs, load, render } from "../../custom_components/chargekeeper/frontend/chargekeeper-panel.js";

const tools = JSON.parse(readFileSync(new URL("../fixtures/panel.json", import.meta.url)));
const data = { ...tools, status: tools.status.cars[0] };
const TZ = "Europe/London";

test("the main board shows now, charges, forecast, needs, usage, health and command use", () => {
  const html = render("main", data, TZ);

  for (const title of ["Now", "Next charges", "Next 7 days", "Upcoming needs", "Usage by weekday", "Battery health", "API use today"]) {
    assert.match(html, new RegExp(`<h2>${title}`));
  }
  assert.match(html, /<p class="big">64%<\/p>/);
  assert.match(html, /<span class="note">charge limit 80%<\/span>/);
  assert.match(html, /Health band 30%–60% · ready floor 30%/);
  assert.match(html, /Wed 04:16 → 07:00/);
  assert.match(html, /<span class="tag">Grid · Weekly calibration charge<\/span>/);
  assert.match(html, /<polyline class="level"/);
  assert.match(html, /Oxford - Gran&#39;s/);
  assert.match(html, /<p class="big">0 <small>\/ 30<\/small><\/p>/);
  assert.match(html, /<p class="big">97% <small>of new<\/small><\/p>/);
  assert.match(html, /50.7 of 52.5 kWh · 3 sessions/);
  assert.match(html, /<span class="note">p90 day –<\/span>/);
});

test("battery health sits on the first row, and the forecast spans the board above the charges and needs", () => {
  const html = render("main", data, TZ);
  const order = ["<h2>Now", "<h2>Battery health", "<h2>API use today", "<h2>Next 7 days", "<h2>Next charges", "<h2>Usage by weekday", "<h2>Upcoming needs"];

  const tiles = html.slice(html.indexOf('<div class="tiles">'), html.indexOf("<h2>Next 7 days"));
  for (const title of order.slice(0, 3)) assert.ok(tiles.includes(title), title);
  const positions = order.map((title) => html.indexOf(title));
  assert.deepEqual(positions, positions.toSorted((a, b) => a - b));
});

test("the forecast says how low the level goes, against the ready floor, and what charges are planned", () => {
  const html = render("main", data, TZ);

  assert.match(html, /<span class="pill">Never below 64%<\/span>/);
  assert.match(html, /Lowest point now, 34 points above the ready floor. One charge planned./);
  assert.match(html, /Ready floor: never go below/);
  assert.match(html, /<text class="label" [^>]*>Grid \+36%<\/text>/);
  assert.match(html, /<text class="floor" [^>]*>Ready floor 30%<\/text>/);
  assert.doesNotMatch(html, />Low /);
});

test("the forecast names each day at noon and marks event needs, not daily ones", () => {
  const html = render("main", data, TZ);

  assert.deepEqual([...html.matchAll(/text-anchor="middle">(\w{3})<\/text>/g)].map((m) => m[1]), ["Wed", "Thu", "Fri", "Sat", "Sun", "Mon", "Tue"]);
  assert.equal(html.match(/<circle class="need"/g).length, 1);
  assert.match(html, />Oxford - Gran&#39;s 76%<\/text>/);
  assert.doesNotMatch(html, />Ready Wednesday morning 30%<\/text>/);
});

test("a forecast that dips below the ready floor says so and marks the low point", () => {
  const forecast = [
    { at: "2026-12-01T20:00:00+00:00", level: 40 },
    { at: "2026-12-02T08:00:00+00:00", level: 40 },
    { at: "2026-12-02T08:00:00+00:00", level: 25 },
    { at: "2026-12-03T08:00:00+00:00", level: 25 },
  ];
  const charges = [
    { ...data.plan.charges[0], start: "2026-12-02T23:00:00+00:00", end: "2026-12-03T02:00:00+00:00", solar: true },
    { ...data.plan.charges[0], start: "2026-12-04T11:00:00+00:00", end: "2026-12-04T13:00:00+00:00", solar: false },
  ];
  const html = render("main", { ...data, plan: { ...data.plan, forecast, charges } }, TZ);

  assert.match(html, /<span class="pill bad">Dips to 25%<\/span>/);
  assert.match(html, /Lowest point Wed 08:00, 5 points below the ready floor. Two charges planned, one from solar./);
  assert.match(html, />Low 25%<\/text>/);
  assert.match(html, /Wed 23:00 → Thu 02:00/);
});

test("the forecast sentence covers one point off the floor, on the floor and charges all from solar", () => {
  const to = (level) => [
    { at: "2026-12-01T20:00:00+00:00", level: 50 },
    { at: "2026-12-02T08:00:00+00:00", level },
  ];
  const solar = data.plan.charges.map((c) => ({ ...c, solar: true }));
  const one = render("main", { ...data, plan: { ...data.plan, forecast: to(31), charges: solar } }, TZ);
  const both = render("main", { ...data, plan: { ...data.plan, forecast: to(30), charges: [...solar, ...solar] } }, TZ);

  assert.match(one, /1 point above the ready floor. One charge planned, from solar./);
  assert.match(both, /Lowest point Wed 08:00, at the ready floor. Two charges planned, all from solar./);
  assert.match(render("main", { ...data, plan: { ...data.plan, charges: [] } }, TZ), /No charges planned./);
});

test("an assumed level says when it was last seen", () => {
  const assumed = { ...data, plan: { ...data.plan, level_seen_at: "2026-12-01T17:00:00+00:00" } };

  assert.match(render("main", assumed, TZ), /Assumed until the car reports · last seen Tue 17:00/);
  assert.doesNotMatch(render("main", data, TZ), /Assumed until/);
});

test("the header shows the car, its learning, one Active switch and that Passive only plans", () => {
  const html = render("main", data, TZ);

  assert.match(html, /<h1>Tessi<\/h1>/);
  assert.match(html, /#tessi · LFP · 52.5 kWh · 0 of 28 days learned/);
  assert.match(html, /<button class="switch" role="switch" aria-checked="false" data-mode="active">/);
  assert.equal(html.match(/data-mode=/g).length, 1);
  assert.match(html, /Passive: Chargekeeper only plans/);
});

test("Active mode has no Passive banner", () => {
  const html = render("main", { ...data, status: { ...data.status, mode: "active" } }, TZ);

  assert.match(html, /<button class="switch" role="switch" aria-checked="true" data-mode="passive">/);
  assert.doesNotMatch(html, /class="banner"/);
});

test("a need added by hand is removed, a planned one is skipped, a skipped one put back", () => {
  const plan = { ...data.plan, skipped: ["morning-2026-12-02"] };
  const html = render("main", { ...data, plan }, TZ);

  assert.match(html, /data-tool="remove_need" data-need="need-added"/);
  assert.match(html, /data-tool="skip_need" data-need="morning-2026-12-03">Skip/);
  assert.match(html, /data-need="morning-2026-12-02" data-undo="1">Put back/);
});

test("each need puts its level and its time in their own aligned columns", () => {
  const html = render("main", data, TZ);

  assert.match(html, /<ul class="list needs">/);
  assert.match(html, /<span class="level">30%<\/span><span class="muted">by Wed 07:00<\/span>/);
  assert.match(html, /<span class="level">76%<\/span><span class="muted">by Sat 08:00<\/span>/);
});

test("a week with no charges and no forecast says so", () => {
  const plan = { ...data.plan, charges: [], forecast: [] };
  const html = render("main", { ...data, plan }, TZ);

  assert.match(html, /No charges needed this week/);
  assert.match(html, /No forecast yet/);
});

test("solar charges are marked as solar", () => {
  const plan = { ...data.plan, charges: [{ ...data.plan.charges[0], solar: true, cost: null, short: true }] };
  const html = render("main", { ...data, plan }, TZ);

  assert.match(html, /<li class="solar">/);
  assert.match(html, /<rect class="solar"/);
  assert.match(html, /<span class="tag">Solar · Weekly calibration charge · short<\/span>/);
  assert.match(html, /Solar \+36%/);
});

test("the explain board lists every step", () => {
  const html = render("explain", data, TZ);

  for (const step of data.explain.steps) assert.ok(html.includes(`<h3>${esc(step.title)}</h3>`));
  assert.match(html, /replans when the prices/);
});

test("the settings board holds every setting, the tariff, solar, calendars and notify", () => {
  const html = render("settings", data, TZ);

  for (const name of Object.keys(data.status.settings)) assert.match(html, new RegExp(`name="${name}"`));
  for (const tool of ["set_settings", "set_tariff", "set_solar", "set_calendars", "set_notify"]) {
    assert.match(html, new RegExp(`<form data-tool="${tool}"`));
  }
  assert.match(html, /<option selected>90<\/option>/);
  assert.match(html, /<option selected>flat<\/option>/);
});

test("the solar form holds the forecast entry ids and names the entries", () => {
  const forecast = [{ entry_id: "01SSE", title: "SSE" }, { entry_id: "01WSW", title: null }];
  const html = render("settings", { ...data, solar: { ...data.solar, forecast } }, TZ);

  assert.match(html, /name="forecast" value="01SSE, 01WSW"/);
  assert.match(html, /SSE, 01WSW/);
});

test("the settings board works before a tariff is set", () => {
  const html = render("settings", { ...data, status: { ...data.status, tariff: null } }, TZ);

  assert.match(html, /<option selected>flat<\/option>/);
});

test("the sessions board lists sessions, exports CSV and plots capacity", () => {
  const html = render("sessions", data, TZ);

  assert.equal(html.match(/<tr><td>/g).length, 3);
  assert.match(html, /Supercharger/);
  assert.match(html, /90%/);
  assert.match(html, /data-records="sessions"/);
  assert.match(html, /data-records="trips"/);
  assert.equal(html.match(/<circle/g).length, 3);
});

test("a car with no sessions says so", () => {
  const html = render("sessions", { ...data, sessions: { ...data.sessions, sessions: [] } }, TZ);

  assert.match(html, /No sessions yet/);
});

test("the decisions board scores the week, explains the miss and lists the log newest first", () => {
  const html = render("decisions", data, TZ);

  assert.match(html, /<h2>Last 7 days/);
  assert.match(html, /<option value="7" selected>/);
  assert.match(html, /Needs met<\/div><p class="big">0 \/ 1<\/p><div class="bad">1 missed/);
  assert.match(html, /avg 0 a day of 30/);
  assert.match(html, /Missed: Departure Tue 07:30/);
  assert.match(html, /Needed 62%, had 58%. Short by 4%./);
  assert.deepEqual([...html.matchAll(/<span class="seq">#(\d+)/g)].map((m) => m[1]), ["3", "2", "1"]);
  assert.equal(html.match(/<li class="lead"/g).length, 2);
  assert.match(html, /02:00–02:45/);
  assert.match(html, /3 runs folded/);
  assert.match(html, /data-records="decisions"/);
});

test("the decisions board filters by kind", () => {
  const html = render("decisions", data, TZ, "held");

  assert.match(html, /<button class="tab on" data-kind="held">Held back/);
  assert.deepEqual([...html.matchAll(/data-kind="(\w+)"><span/g)].map((m) => m[1]), ["held"]);
});

test("a quiet stretch has no miss and says nothing is logged", () => {
  const review = { ...data.review, days: 30, needs: { met: 2, missed: 0, unknown: 0 }, misses: [], cost: 3.1, planned_cost: 3.5 };
  const html = render("decisions", { ...data, review, decisions: { ...data.decisions, decisions: [] } }, TZ);

  assert.match(html, /<h2>Last 30 days/);
  assert.doesNotMatch(html, /Missed:/);
  assert.match(html, /none missed/);
  assert.match(html, /0.40 under plan/);
  assert.match(html, /Nothing logged yet/);
  assert.match(render("decisions", { ...data, review: { ...review, days: 3, cost: 4 } }, TZ), /Last 3 days[\s\S]*0.50 over plan/);
});

test("text from calendars is escaped", () => {
  assert.equal(esc(`<img src=x onerror="a">&'`), "&lt;img src=x onerror=&quot;a&quot;&gt;&amp;&#39;");
});

test("form fields become tool arguments", () => {
  assert.deepEqual(
    formArgs("set_settings", [["reserve_floor", "25"], ["readiness_percentile", "95"], ["solar", "on"]]),
    { reserve_floor: 25, readiness_percentile: 95, solar: true, calibration: false },
  );
  assert.deepEqual(formArgs("set_calendars", [["calendars", "calendar.family, calendar.work,"]]), {
    calendars: ["calendar.family", "calendar.work"],
  });
  assert.deepEqual(formArgs("add_need", [["at", "2026-12-05T09:00"], ["km", ""], ["label", "Gran"]]), {
    at: "2026-12-05T09:00",
    label: "Gran",
  });
  assert.deepEqual(formArgs("set_notify", [["service", ""]]), {});
});

test("load reads every board through the tools for the chosen car", async () => {
  const calls = [];
  const byTool = { get_status: tools.status, get_plan: tools.plan, explain_plan: tools.explain, get_usage: tools.usage, get_health: tools.health, list_sessions: tools.sessions, get_solar: tools.solar, list_needs: tools.needs, list_decisions: tools.decisions, review_decisions: tools.review };
  const loaded = await load(async (tool, args) => (calls.push([tool, args]), byTool[tool]), "Tessi", 30);

  assert.deepEqual(loaded, data);
  assert.deepEqual(calls.find(([tool]) => tool === "get_plan"), ["get_plan", { car: "Tessi" }]);
  assert.deepEqual(calls.find(([tool]) => tool === "get_status"), ["get_status", {}]);
  assert.deepEqual(calls.find(([tool]) => tool === "review_decisions"), ["review_decisions", { car: "Tessi", days: 30 }]);
});
