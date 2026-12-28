import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { hood, petworth, story } from "./hoods.mjs";

const load = (name) => import(`../../site/src/lib/${name}.ts`);
const data = await load("data"), blocks = await load("blocks"), front = await load("front"), c5 = await load("c5"), ics = await load("ics"), atlas = await load("atlas");
const { basemap } = await load("basemap");
const crime = await import("../../crime/src/lib/crime.ts");

test("only live neighborhoods get pages", () => {
  assert.deepEqual(data.neighborhoods.map((n) => n.slug), ["anacostia", "columbiaheights", "petworth"]);
  assert.equal(data.hostOf("petworth"), "petworth.org");
  assert.equal(data.titleCase("UPSHUR STREET NW"), "Upshur Street NW");
  assert.deepEqual(data.staticPaths().map((p) => [p.params.slug, p.props.n.name]), [["anacostia", "Anacostia"], ["columbiaheights", "Columbia Heights"], ["petworth", "Petworth"]]);
});

// ---- blocks
test("every way DC writes an address finds the same block", () => {
  for (const s of ["812 Upshur Street NW", "812A UPSHUR ST NW 20011", "800 block of Upshur St NW", "899-801 Block Upshur St NW", "800 - 899 BLOCK OF UPSHUR STREET NW"]) {
    assert.equal(blocks.blockKey(s), "800-upshur-st-nw", s);
  }
  assert.equal(blocks.blockKey("Unit block of M Street SE"), "0-m-st-se");
  assert.equal(blocks.blockKey("4131 9 St NW"), "4100-9th-st-nw");
  for (const s of [null, "", "Malcolm X Park"]) assert.equal(blocks.blockKey(s), null);
});

test("the site and the ingest name streets the same way", () => {
  const py = readFileSync(new URL("../../ingest/blocks.py", import.meta.url), "utf8").match(/SUFFIX = \{([\s\S]*?)\}/)[1];
  for (const [, long, short] of py.matchAll(/"(\w+)": "(\w+)"/g)) assert.equal(blocks.streetKey(`X ${long} NW`), `X ${short} NW`);
});

test("places on the map", () => {
  assert.equal(blocks.placePoint(petworth, "812 Upshur St NW").key, "800-upshur-st-nw");
  assert.deepEqual(blocks.placePoint(petworth, "Upshur St & 9th St NW"), { lon: -77.02, lat: 38.94 });
  assert.equal(blocks.placePoint(petworth, "Upshur St & 14th St NW"), null); // never guessed
  assert.deepEqual(blocks.neighborsOf(petworth).map((n) => n.slug), ["columbiaheights"]);
});

test("block activity", () => {
  const n = hood("x", "X", 0, { permits: [{ address: "812 UPSHUR ST NW" }, { address: "912 UPSHUR ST NW" }], requests: { recent: [{ block: "800 block of UPSHUR STREET NW" }] } });
  const got = blocks.blockActivity(n, "800-upshur-st-nw");
  assert.deepEqual([got.permits.length, got.requests.length, got.sales.length], [1, 1, 0]);
});

// ---- front page
test("a crime story never leads the news", () => {
  assert.deepEqual(front.ownNews(petworth, 5).map((i) => i.title), ["New bakery opens", "Man shot on Georgia Avenue"]);
  const only = hood("x", "X", 0, { news: { items: [story("Two shootings", 20)] } });
  assert.equal(front.ownNews(only, 5).length, 1);
  for (const t of ["Carjacking on 14th", "Suspect in stabbing held", "Homicide count", "Homicides fall", "Two robbed at gunpoint", "Arrested for Robbing Him", "Surge in gun violence", "November 2026 Crime Report"]) assert.ok(front.isCrime(t), t);
  for (const t of ["Shotgun house for sale", "Skilled workers", "Robbie Robertson tribute"]) assert.ok(!front.isCrime(t), t);
});

test("the build check uses the same crime words", () => {
  const words = (f) => readFileSync(new URL(f, import.meta.url), "utf8").match(/const CRIME = (.*);/)[1];
  assert.equal(words("../../tools/verify.mjs"), words("../../site/src/lib/front.ts"));
});

test("news from next door and from elsewhere", () => {
  assert.deepEqual(front.nearbyNews(petworth, 5, 10).map((i) => i.title), ["Park reopens"]); // no repeats, nothing old
  assert.deepEqual(front.elsewhereNews(petworth, 5).map((i) => i.title), ["Library hours"]); // no crime
});

test("percentages need 100 on both sides", () => {
  assert.deepEqual([front.pctOk(100, 100), front.pctOk(99, 500), front.pctOk(500, 99)], [true, false, false]);
  assert.equal(c5.reading(150, 100).txt, "+50 (+50%)");
  assert.equal(c5.reading(150, 99).txt, "+51");
  assert.deepEqual([c5.reading(103, 100).state, c5.reading(80, 100).state], ["steady", "easing"]);
  assert.match(crime.change({ prev: 99, cur: 200 }).text, /^101 more$/);
  assert.equal(crime.change({ prev: 200, cur: 100 }).text, "down 50%");
  assert.equal(crime.change({ prev: 1000, cur: 1001 }).short, "≈ same");
  assert.equal(crime.change({ prev: 5, cur: 5 }).text, "no change");
});

test("the 311 sentence", () => {
  const n = hood("x", "Petworth", 0, { requests: { total: 300, previous_total: 200, recent: [], by_type: [{ type: "Pothole", count: 40, previous: 10 }, { type: "Bulk Collection", count: 5, previous: 25 }, { type: "New", count: 11, previous: 0 }] } });
  const { lead, tally } = front.condition(n);
  assert.equal(lead, "311 requests in Petworth rose to 300 in the last 30 days, from 200 the 30 days before (+50%). The biggest swing: pothole reports rose to 40 from 10. Biggest drop: bulk trash pickups fell to 5 from 25.");
  assert.deepEqual(tally, { rising: 2, easing: 1, steady: 0 });
});

test("events, curb permits and projects", () => {
  const ev = (title, date, place = null) => ({ title, date, place, time: null, url: "u", source: "s" });
  const n = { ...petworth,
    events: { today: "2026-12-21", events: [ev("Later", "2027-01-15"), ev("B", "2026-12-23", "812 Upshur St NW"), ev("A", "2026-12-21", "Online")] },
    streets: { curb: { upcoming: [800, 900].map((b) => ({ type: "Moving", block: `${b} block of Upshur St NW`, start: "a", end: "b", hours: null, ft: 40 })) } },
    permits: [{ id: "1", address: "812 UPSHUR ST NW 20011", group: "Additions", issued: "2026-12-01", work: "", lat: 1, lon: 1 }, { id: "2", address: "812 UPSHUR ST NW 20011", group: "Minor work", issued: "2026-12-02", work: "", lat: 1, lon: 1 }, { id: "3", address: "x", group: "Demolition", issued: null, work: "", lat: null, lon: null }] };
  const places = front.eventPlaces(n, 14);
  assert.deepEqual([places.soon.map((e) => e.title), places.later.length, [...places.places.values()].map((p) => p.letter)], [["A", "B"], 1, ["A"]]);
  const [curb] = front.curbGroups(n);
  assert.deepEqual([curb.where, curb.ft], ["800–900 blocks of Upshur St", 80]);
  const projects = front.bigProjects(n);
  assert.deepEqual(projects.map((p) => [p.addr, p.others]), [["812 Upshur St NW", 1]]);
  const layers = front.mapLayers(n, projects, places, [curb]);
  assert.ok(!JSON.stringify(Object.keys(layers)).includes("crime"));
  assert.match(atlas.plate(n, layers), /<svg/);
});

test("front page parts with no data are left empty", () => {
  const n = hood("x", "X", 0);
  assert.deepEqual([front.eventPlaces(n, 14).soon, front.curbGroups(n), front.bigProjects(n), front.ownNews(n, 3)], [[], [], [], []]);
});

// ---- maps
// A box 0.02 degrees wide, crossed by 9th St (north-south, three pieces) and Upshur St (east-west, three pieces).
const ns = (a, b, over = {}) => ({ n: "9TH ST NW", k: "major", p: [[-77.02, a], [-77.02, b]], ...over });
const ew = (a, b, over = {}) => ({ n: "UPSHUR ST NW", k: "major", p: [[a, 38.936], [b, 38.936]], ...over });
const streets = [ns(38.931, 38.937), ns(38.937, 38.943, { b: "4200-9th-st-nw" }), ns(38.943, 38.949),
  ew(-77.029, -77.0235), ew(-77.0235, -77.0165, { b: "800-upshur-st-nw" }), ew(-77.0165, -77.011),
  ...[-77.029, -77.023, -77.017].map((w) => ({ n: "I-295 RAMP", k: "major", p: [[w, 38.946], [w + 0.006, 38.946]] })), { n: "A ST NW", k: "minor", p: [[-77.0291, 38.933], [-77.0289, 38.933]] }];
const mapped = hood("petworth", "Petworth <DC>", -77.03, { blocks: { ...petworth.blocks, basemap: { bbox: [0, 0, 0, 0], streets } } });
const none = { projects: [], minor: [], events: [], curb: [], requests: [], stations: [], docks: [] };
const count = (s, re) => [...s.matchAll(re)].length;

test("map squares", () => {
  const pr = atlas.projection(petworth);
  assert.deepEqual([pr.ref(38.9499, -77.0299), pr.ref(38.9301, -77.0101), pr.ref(39.5, -77.02)], ["A1", `F${pr.ROWS}`, null]);
  const [x, y] = pr.P(38.94, -77.02);
  assert.ok(Math.abs(x - pr.MW / 2) < 0.01 && Math.abs(y - pr.MH / 2) < 0.01); // the middle is in the middle
});

test("street names go on the map once, readable, without ramps", () => {
  const svg = atlas.plate(mapped, none);
  const names = [...svg.matchAll(/<text class="(avl|sl)" transform="translate\([^)]*\) rotate\(([-\d.]+)\)"[^>]*>([^<]*)</g)].map((m) => [m[3], Math.abs(+m[2])]);
  assert.deepEqual(names.sort(), [["9th St", 90], ["Upshur St", 0]]);
  assert.match(svg, /<title id="plate-t">Map of Petworth &lt;DC&gt;</);
});

test("everything on the map, and nothing outside it", () => {
  const at = { lat: 38.94, lon: -77.021 }, away = { lat: 39.5, lon: -77.021 };
  const svg = atlas.plate(mapped, { ...none,
    projects: [{ id: "p1", ...at, label: "1", title: "1. House & garage", addr: "812 UPSHUR ST NW" }],
    events: [{ id: "e1", ...at, label: "A", title: "A. Hall" }],
    minor: [{ ...at, n: 1 }, { ...at, n: 5 }, { ...away, n: 1 }], requests: [{ ...at, n: 2 }, { ...away, n: 1 }],
    stations: [{ name: "Georgia Ave", ...at }, { name: "Far", ...away }], docks: [{ name: "9th & Upshur", ...at }, { name: "Far", ...away }],
    curb: [{ id: "c1", keys: ["800-upshur-st-nw"], title: "Moving" }, { id: "c2", keys: ["none"], title: "Dumpster", at }, { id: "c3", keys: [], title: "Unplaced" }],
    then: { key: "4200-9th-st-nw", title: "5 buildings in 1926", year: 1926 } });
  assert.deepEqual(["proj mk", "evt mk", "pm", "req", "metro", "dock", "curb mk", "curbdot mk", "thenb mk", "thenl"].map((c) => count(svg, new RegExp(`class="${c}"`, "g"))),
    [1, 1, 2, 1, 1, 1, 1, 1, 1, 1]);
  for (const t of ["1. House &amp; garage", "5 smaller permits", "1 smaller permit<", "2 recent 311 requests", "Metro: Georgia Ave", "9th &amp; Upshur", ">1926<", "8 building permit locations"]) assert.match(svg, new RegExp(t));
  assert.doesNotMatch(svg, /Far|Unplaced|NaN|undefined/);
  assert.match(svg, /Crime is not mapped/);
});

test("the featured block shows on the map only where the streets know it", () => {
  const featured = (b) => ({ ...petworth, history: { buildings: { featured_block: { block: b, buildings: 5, year: 1926 } } }, requests: { recent: [{ lat: 1, lon: 2 }, { lat: 1, lon: 2 }, { lat: null, lon: null }] },
    transit: { stations: [{ name: "S", lat: 1, lon: 1, lines: [] }], bike_docks: [{ name: "D", lat: 1, lon: 1 }] } });
  const layers = (n) => front.mapLayers(n, [], front.eventPlaces(n, 1), []);
  const got = layers(featured("800 block of Upshur St NW"));
  assert.deepEqual(got.then, { key: "800-upshur-st-nw", title: "800 block of Upshur St NW: 5 buildings in 1926", year: 1926 });
  assert.deepEqual([got.requests, got.stations.length, got.docks.length], [[{ lat: 1, lon: 2, n: 2 }], 1, 1]);
  assert.equal(layers(featured("100 block of Upshur St NW")).then, undefined);
});

test("the street map behind the bus and 311 maps", () => {
  const m = basemap(mapped);
  assert.equal(m.W, 640);
  assert.ok(Math.abs(m.x(-77.02) - 320) < 0.2 && Math.abs(m.y(38.94) - m.H / 2) < 1);
  assert.ok(m.y(38.949) < m.y(38.931) && m.x(-77.029) < m.x(-77.011)); // north up, west left
  assert.deepEqual(m.labels.map((l) => [l.name, Math.abs(l.a)]), [["9th St", 90], ["Upshur St", 0]]);
  assert.equal(m.segs.length, streets.length);
  assert.ok(m.inBox(-77.02, 38.94) && !m.inBox(-77.2, 38.94));
  assert.ok(basemap(mapped, [[-77.0, 38.94]]).east > m.east); // makes room for an extra point
  assert.deepEqual(basemap(hood("x", "X", -77.03)).segs, []);
});

test("the edge two districts share is not drawn", () => {
  const box = (w, e) => [[w, 38.93], [w, 38.95], [e, 38.95], [e, 38.93], [w, 38.93]];
  const two = { ...petworth, boundary: { source: "", rings: [box(-77.03, -77.02), box(-77.02, -77.01)] } };
  const sides = (d) => count(d, /L/g);
  assert.equal(sides(basemap(petworth).edge), 4);
  assert.equal(sides(basemap(two).edge), 6); // eight sides, less the shared one from each
  const bline = (n) => atlas.plate(n, none).match(/class="bline" d="([^"]*)"/)[1];
  assert.deepEqual([sides(bline(petworth)), sides(bline(two))], [5, 8]); // each ring also closes on itself
});

test("neighborhood-wide lookups", () => {
  const got = front.lookups(petworth);
  assert.deepEqual([got.trash, got.snow, got.rpp], [[["Tuesday", 2], ["Friday", 1]], ["UPSHUR ST NW"], [["4", 1]]]);
  assert.deepEqual(got.leafZones, [{ zone: "4A", blocks: 3, status: "Second pass", done: 1 }]);
  assert.equal(got.schools.elementary[0].name, "Powell");
  assert.equal(front.dayList(got.trash, 3), "Tuesday for most blocks (2 of 3); Friday for 1");
});

// ---- wording
test("text helpers", () => {
  assert.equal(c5.esc('<a href="x">&'), "&lt;a href=&quot;x&quot;&gt;&amp;");
  assert.equal(c5.addr("1234 9TH ST NW 20011"), "1234 9th St NW");
  assert.equal(c5.sentenceCase("REPLACE HVAC UNIT. NEW ROOF"), "Replace HVAC unit. New roof");
  assert.equal(c5.cleanWork("one two three", 9), "one two…");
  assert.deepEqual([c5.money(1_250_000), c5.money(499_600), c5.money(null)], ["$1.25M", "$500K", "—"]);
  assert.equal(c5.evTime("9:00 AM - 1:30 p.m."), "9 AM–1:30 PM");
  assert.equal(atlas.streetLabel("9TH ST NW"), "9th St");
});

test("dates are Washington dates", () => {
  const now = "2026-12-21T12:00:00Z";
  assert.equal(c5.newsDate("2026-12-21T05:00:00Z", now), "Today");
  assert.equal(c5.newsDate("2026-12-21T04:59:00Z", now), "Yesterday");
  assert.equal(c5.newsDate("2025-12-01T12:00:00Z", now), "Dec 1, 2025");
  assert.deepEqual(c5.eventDay("2026-12-22", "2026-12-21"), { label: "Tomorrow", sub: "Tue, Dec 22" });
  assert.deepEqual(c5.byDay([{ date: "a" }, { date: "a" }, { date: "b" }]).map((d) => d.items.length), [2, 1]);
});

test("arrows and bars", () => {
  assert.match(c5.stateTag("easing"), /class="tag s-easing">.*Easing</);
  assert.notEqual(c5.icon("rising"), c5.icon("easing"));
  assert.match(c5.bar(25, 100, "fill"), /class="fill" width="25\.0"/);
  assert.match(c5.bar(0, 0, "fill"), /width="0\.6"/); // a sliver, so zero still shows
  const html = c5.pair("Now", 50, "50", "Before", 100, "100", "fill");
  assert.match(html, /class="fill" width="50\.0".*class="prev" width="100\.0"/);
});

test("permit marks", () => {
  assert.match(c5.glyph("num", "newc"), /gl-newc/);
  assert.match(c5.glyph("num"), /gl-add/);
  assert.equal(c5.glyph("unknown"), c5.glyph("small"));
  assert.deepEqual(c5.groupCounts([{ group: "Additions" }, { group: "Additions" }, { group: "Other" }]), { Additions: 2, Other: 1 });
});

test("dates and times are shown in Washington time", () => {
  const late = "2026-12-22T03:05:00Z"; // still Monday evening there
  assert.equal(c5.asOf(late).replace(/\s/g, " "), "Dec 21, 2026, 10:05 PM ET");
  assert.equal(c5.asOfDay(late), "Monday, December 21");
  assert.deepEqual([c5.shortDate(late), c5.shortDate(null)], ["Dec 21", ""]);
  assert.deepEqual([c5.eventDay("2026-12-21", "2026-12-21").label, c5.eventDay("2026-12-26", "2026-12-21").label], ["Today", "Sat, Dec 26"]);
});

test("the summary sentence", () => {
  const of = (total, previous_total, by_type) => c5.model(hood("x", "X", 0, { requests: { total, previous_total, by_type, recent: [], open: 0 } }));
  const up = { type: "DC Health Rodent & Vector Control", count: 60, previous: 40 }, down = { type: "Pothole", count: 20, previous: 90 };
  assert.equal(of(500, 600, [down, up]).leadSentence, "Rodent complaints rose to 60 in the past 30 days, up from 40, even as total 311 requests in X fell from 600 to 500.");
  assert.equal(of(500, 600, [down]).leadSentence, "Pothole requests fell to 20 in the past 30 days, down from 90, while total 311 requests in X fell from 600 to 500.");
  assert.equal(of(5, 6, [{ type: "Pothole", count: 5, previous: 6 }]).leadSentence, "X residents filed 5 311 requests in the past 30 days.");
  const got = c5.model(hood("x", "X", 0, { permits: [{ group: "Additions", issued: "2026-12-01" }, { group: "Demolition", issued: "2026-12-20" }, { group: "Other", issued: null }] }));
  assert.deepEqual(got.projects.map((p) => [p.n, p.key, p.isNew]), [[1, "demo", true], [2, "add", false]]);
});

// ---- calendars
const lines = (s) => s.replace(/\r\n /g, "").split("\r\n");

test("pickup calendars", () => {
  assert.deepEqual(ics.weekdays("Tuesday/Friday"), [2, 5]);
  assert.equal(ics.pickupFeed("Tuesday/Friday", null), "pickup-tuesday-friday-none");
  assert.equal(ics.pickupFeed(null, "unknown"), null);
  const same = lines(ics.pickupCalendar(petworth, "petworth.org", "f", "Tuesday", "Tuesday"));
  assert.equal(same.filter((l) => l === "BEGIN:VEVENT").length, 1);
  assert.ok(same.includes("DTSTART;VALUE=DATE:20261222")); // the first Tuesday from Monday, Dec 21
  assert.ok(same.includes("RRULE:FREQ=WEEKLY;BYDAY=TU"));
  assert.equal(lines(ics.pickupCalendar(petworth, "petworth.org", "f", "Tuesday", "Friday")).filter((l) => l === "BEGIN:VEVENT").length, 2);
});

test("event times", () => {
  assert.deepEqual(ics.parseTimes("9:00 AM - 1:00 PM"), { start: "090000", end: "130000" });
  assert.deepEqual(ics.parseTimes("6:30 PM to 8"), { start: "183000", end: "200000" });
  assert.deepEqual(ics.parseTimes("12 PM"), { start: "120000", end: null });
  assert.deepEqual(ics.parseTimes("10 PM to 1 AM"), { start: "220000", end: null });
  assert.equal(ics.parseTimes("All day"), null);
});

test("event calendars follow the format", () => {
  const e = (title, time) => ({ title, date: "2026-12-31", time, place: "Hall, Upshur; St", url: "https://e", source: "S" });
  const out = ics.eventsCalendar({ ...petworth, events: { events: [e("Fête ".repeat(30), "7 PM to 9 PM"), e("Fair", null)] } }, "petworth.org");
  assert.ok(out.split("\r\n").every((l) => Buffer.byteLength(l) <= 75));
  const l = lines(out);
  assert.ok(l.includes("DTSTART;TZID=America/New_York:20261231T190000"));
  assert.ok(l.includes("DTEND;VALUE=DATE:20270101")); // all day ends the next day
  assert.ok(l.includes("LOCATION:Hall\\, Upshur\\; St"));
  assert.equal(new Set(l.filter((x) => x.startsWith("UID:"))).size, 2);
});

// ---- crime counts
test("crime tables", () => {
  const s = { HOMICIDE: Array(24).fill(0), ROBBERY: [...Array(12).fill(1), ...Array(12).fill(2)], "THEFT/OTHER": Array(24).fill(10) };
  assert.deepEqual(crime.offenseRows(s).map((r) => [r.name, r.prev, r.cur, r.violent]), [["Other theft", 120, 120, false], ["Robbery", 12, 24, true]]);
  assert.deepEqual(crime.summary(s).violent, { prev: 12, cur: 24 });
  assert.equal(crime.offenseName("NEW KIND"), "New kind");
  assert.equal(crime.curLabel, "Dec 2025 to Nov 2026");
});
