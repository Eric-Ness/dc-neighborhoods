// Two small made-up neighborhoods next to each other and one across town, under real slugs so data.ts lists them.
const ring = (lon) => [[lon, 38.93], [lon, 38.95], [lon + 0.02, 38.95], [lon + 0.02, 38.93], [lon, 38.93]];
export const block = (hundred, over = {}) => ({
  key: `${hundred}-upshur-st-nw`, hundred, street: "UPSHUR ST NW", name: `${hundred} block of Upshur St NW`, lat: 38.94, lon: -77.02,
  trash_day: "Tuesday", recycling_day: "Tuesday", leaf_zone: "4A", leaf_done: false, snow_emergency: false, schools: {}, parking: [], ...over,
});
export const story = (title, day, url = title) => ({ title, url: `https://news/${url}`, source: "Paper", published: `2026-12-${day}T12:00:00Z`, first_seen: "" });

export function hood(slug, name, lon, over = {}) {
  return {
    slug, name, generated_at: "2026-12-21T12:00:00Z", boundary: { source: "", rings: [ring(lon)] },
    windows: { permits_days: 30, requests_days: 30 }, permits: [], smds: [], sources: {},
    requests: { total: 0, previous_total: 0, open: 0, by_type: [], recent: [] }, crime: { total: 0, previous_total: 0, by_offense: [], note: "" }, ...over,
  };
}

export const petworth = hood("petworth", "Petworth", -77.03, {
  news: { items: [story("Man shot on Georgia Avenue", 20), story("New bakery opens", 19)] },
  blocks: {
    leaf_status: { "4A": "Second pass" }, schools: { a: { name: "Powell", address: null, url: null, grades: null } },
    basemap: { bbox: [0, 0, 0, 0], streets: [{ n: "UPSHUR ST NW", k: "minor", p: [[-77.03, 38.94], [-77.02, 38.94]] }, { n: "9TH ST NW", k: "minor", p: [[-77.02, 38.94], [-77.02, 38.95]] }] },
    items: [block(800, { schools: { elementary: "a" }, snow_emergency: true, leaf_done: true, parking: [{ rpp: "4" }] }), block(900, { trash_day: "Friday", schools: { elementary: "a" } }), block(1000)],
  },
});
export const columbia = hood("columbiaheights", "Columbia Heights", -77.05, { news: { items: [story("New bakery opens", 19), story("Park reopens", 18), story("Old story", "01")] } });
export const anacostia = hood("anacostia", "Anacostia", -76.95, { news: { items: [story("Two robbed", 20), story("Library hours", 17)] } });

const mods = Object.fromEntries([petworth, columbia, anacostia, hood("notlive", "Not live", -77.5)].map((n) => [`../data/${n.slug}.json`, { default: n }]));
globalThis.__HOODS__ = { ...mods, "../data/index.json": { default: [] } };
