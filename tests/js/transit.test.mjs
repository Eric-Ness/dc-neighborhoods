import { beforeEach, test } from "node:test";
import assert from "node:assert/strict";
import { transit } from "../../worker/transit.js";
import { stopArrivals } from "../../worker/gtfsrt.js";

// ---- a tiny protobuf writer, enough to build a GTFS-Realtime feed
const varint = (n) => { const out = []; while (n > 127) { out.push((n % 128) | 128); n = Math.floor(n / 128); } return [...out, n]; };
const num = (field, n) => [...varint(field * 8), ...varint(n)];
const msg = (field, bytes) => { const b = typeof bytes === "string" ? [...new TextEncoder().encode(bytes)] : bytes; return [...varint(field * 8 + 2), ...varint(b.length), ...b]; };
const arrival = (stop, time, { field = 2, relation } = {}) => msg(2, [...msg(field, num(2, time)), ...msg(4, stop), ...(relation ? num(5, relation) : [])]);
const entity = (route, direction, vehicle, ...updates) =>
  msg(2, [...msg(1, "id"), ...msg(3, [...msg(1, [...msg(5, route), ...num(6, direction)]), ...updates.flat(), ...msg(3, msg(1, vehicle))])]);
const feed = (time, ...entities) => new Uint8Array([...msg(1, num(3, time)), ...entities.flat()]);

const NOW = Math.floor(Date.now() / 1000);
let asked, answers, store;
beforeEach(() => {
  asked = []; store = new Map();
  answers = {};
  globalThis.caches = { default: { match: async (k) => store.get(k.url)?.clone(), put: async (k, v) => { store.set(k.url, v); } } };
  globalThis.fetch = async (url, init) => {
    asked.push({ url, key: init?.headers?.api_key });
    const hit = Object.entries(answers).find(([part]) => url.includes(part));
    if (!hit) return new Response("down", { status: 500 });
    return new Response(hit[1] instanceof Uint8Array ? hit[1] : JSON.stringify(hit[1]));
  };
});

const ask = async (query, { env = { WMATA_API_KEY: "test-key" }, headers = { "sec-fetch-site": "same-origin" } } = {}) => {
  const r = await transit(new Request(`https://petworth.org/api/transit?${query}`, { headers }), env);
  return { status: r.status, text: await r.clone().text(), body: await r.json() };
};

test("only our own pages may ask", async () => {
  for (const headers of [{}, { "sec-fetch-site": "cross-site" }, { referer: "https://evil.org/" }, { referer: "nonsense" }]) {
    assert.equal((await ask("docks=1", { headers })).status, 403);
  }
  assert.equal(asked.length, 0);
  assert.equal((await ask("", { headers: { referer: "https://petworth.org/transit/" } })).status, 200);
});

test("requests are capped, checked and cached, and the key stays in a header", async () => {
  answers = { jPredictions: { Predictions: [{ RouteID: "70", DirectionText: "South", Minutes: 4, Extra: 1 }] } };
  const q = "stops=1001,1002,1003,1004,1005,1006,1007,1008,abc,1";
  const { body, text } = await ask(q);
  assert.equal(body.bus.length, 6);
  assert.deepEqual(body.bus[0], { stop: "1001", preds: [{ route: "70", dir: "South", min: 4 }] });
  await ask(q);
  assert.equal(asked.length, 6); // the second answer came from the cache
  assert.ok(asked.every((a) => a.key === "test-key" && !a.url.includes("test-key")));
  assert.ok(!text.includes("test-key") && ![...store.keys()].some((k) => k.includes("test-key")));
});

test("trains match the station under either spelling, with alerts for its lines", async () => {
  answers = {
    jStations: { Stations: [{ Name: "Georgia Ave-Petworth", Code: "E05", LineCode1: "GR" }, { Name: "Takoma", Code: "B07", LineCode1: "RD" }] },
    GetPrediction: { Trains: [{ LocationCode: "E05", Line: "GR", Destination: "Brnch", DestinationName: "Branch Ave", Min: "3" }, { LocationCode: "E05", Line: "No", Destination: "x" }] },
    Incidents: { Incidents: [{ LinesAffected: "GR; YL;", Description: "Delays" }, { LinesAffected: "RD;", Description: "Other line" }] },
  };
  const { body } = await ask("rail=GEORGIA AVE PETWORTH");
  assert.deepEqual(body.rail, [{ station: "GEORGIA AVE PETWORTH", trains: [{ line: "GR", dest: "Branch Ave", min: "3" }] }]);
  assert.deepEqual(body.alerts, ["Delays"]);
});

test("when predictions are down, the realtime feed answers (Dec 9, 2026)", async () => {
  answers = {
    "tripupdates.pb": feed(NOW, entity("70", 1, "v1", arrival("1001", NOW + 300), arrival("1001", NOW + 9000)), entity("70", 1, "v2", arrival("1001", NOW + 120))),
    jBusPositions: { BusPositions: [{ VehicleID: "v1", RouteID: "70", DirectionNum: 1, DirectionText: "SOUTH", TripHeadsign: "ARCHIVES" }] },
  };
  const { body } = await ask("stops=1001");
  assert.deepEqual(body.bus, [{ stop: "1001", preds: [{ route: "70", dir: "South to Archives", min: 2 }, { route: "70", dir: "South to Archives", min: 5 }] }]);
});

test("a stale feed is not shown as live", async () => {
  answers = { "tripupdates.pb": feed(NOW - 3600, entity("70", 1, "v1", arrival("1001", NOW + 300))) };
  assert.deepEqual((await ask("stops=1001")).body.bus, [{ stop: "1001", preds: [] }]);
});

test("buses on the map stay inside a neighborhood-sized box", async () => {
  const bus = (Lon, DateTime) => ({ RouteID: "70", Lon, Lat: 38.94, DateTime });
  answers = { jBusPositions: { BusPositions: [bus(-77.02, "2026-12-21T12:00:00"), bus(-77.021, "2026-12-21T11:59:30"), bus(-76.9, "2026-12-21T12:00:00")] } };
  assert.deepEqual((await ask("bbox=-77.03,38.93,-77.01,38.95")).body.positions.map((p) => p.age), [0, 30]);
  assert.equal((await ask("bbox=-78,38,-76,39")).body.positions, null);
});

test("one service down leaves the others; no key means bikes only", async () => {
  answers = { station_status: { data: { stations: [{ station_id: "d1", num_bikes_available: 3, num_docks_available: 5, is_renting: 1 }, { station_id: "d2" }] } } };
  const bikes = [{ id: "d1", bikes: 3, ebikes: 0, docks: 5, renting: true }];
  const down = (await ask("rail=Takoma&docks=d1&bbox=-77.03,38.93,-77.01,38.95")).body;
  assert.deepEqual([down.rail, down.positions, down.bikes], [null, null, bikes]);
  const none = (await ask("rail=Takoma&stops=1001&docks=d1", { env: {} })).body;
  assert.deepEqual([none.rail, none.bus, none.bikes], [null, null, bikes]);
  assert.match(none.note, /aren't switched on/);
});

test("the feed reader keeps real arrivals only", () => {
  const f = feed(5e9, entity("70", 0, "v1", arrival("1001", 5e9 + 1), arrival("1001", 7, { relation: 1 }), arrival("1002", 9, { field: 3 })), entity("S2", 1, "v2", arrival("9999", 8)));
  const { feedTime, byStop } = stopArrivals(f, ["1001", "1002"]);
  assert.equal(feedTime, 5e9); // past 32 bits
  assert.deepEqual(byStop.get("1001"), [{ route: "70", direction: 0, vehicle: "v1", time: 5e9 + 1 }]);
  assert.equal(byStop.get("1002")[0].time, 9); // departure when there is no arrival
  assert.throws(() => stopArrivals(new Uint8Array([3]), []), /wire type/);
});
