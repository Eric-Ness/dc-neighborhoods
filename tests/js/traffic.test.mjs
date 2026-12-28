import { test } from "node:test";
import assert from "node:assert/strict";
import worker, { byHost, coverage, easternDate, easternMidnight, buildQuery, mime, render, report, topPages } from "../../tools/traffic-digest/worker.js";

const row = (host, path, count, visits, interval = 1) => ({ count, sum: { visits }, avg: { sampleInterval: interval }, dimensions: { requestHost: host, requestPath: path } });
const good = [row("georgetowndc.org", "/", 13, 7), row("www.electiondata.dev", "/x", 5, 3), row("foo.com", "/", 2, 1),
  row("newsanalysis.com", "/a", 901, 800), row("www.newsanalysis.com", "/b", 99, 55)];
const sample = [row("newsanalysis.com", "/a", 100, 100, 100)];
const partial = [row("georgetowndc.org", "/", 13, 7), row("foo.com", "/", 10, 5, 10), row("foo.com", "/z", 7, 3)];
const env = { ACCOUNT_ID: "a".repeat(32), CF_API_TOKEN: "secret-token", REPORT_FROM: "from@x.org", REPORT_TO: "to@x.org" };

/** Runs a report; answer(call number, is it the reported day, query) gives the rows, or { error, status }. */
async function run(answer) {
  let calls = 0;
  const waits = [];
  const r = await report(env, new Date("2026-12-24T12:23:00Z"), async (_, o) => {
    const { query } = JSON.parse(o.body);
    const a = answer(calls++, query.includes('geq: "2026-12-23'), query);
    if (a.error) return Response.json({ errors: [{ message: a.error }] }, { status: a.status ?? 200 });
    return Response.json({ data: { viewer: { accounts: [{ rows: a }] } } });
  }, async (ms) => { waits.push(ms); });
  return { ...r, calls, waits };
}

test("days run midnight to midnight in Washington, also when the clocks change", () => {
  for (const [day, want] of [["2026-12-21", "05:00"], ["2026-07-04", "04:00"], ["2026-03-08", "05:00"], ["2026-03-09", "04:00"], ["2026-11-01", "04:00"], ["2026-11-02", "05:00"]]) {
    assert.equal(easternMidnight(day).toISOString(), `${day}T${want}:00.000Z`);
  }
  assert.equal(easternDate(new Date("2026-12-24T04:59:00Z"), -1), "2026-12-22");
  assert.equal(easternDate(new Date("2027-01-01T12:00:00Z"), -1), "2026-12-31");
});

test("a normal day", async () => {
  const r = await run(() => good);
  assert.equal(r.subject, "Traffic for Wednesday, December 23, 2026: 11 visits (same)"); // the busy site is not in the total
  assert.match(r.text, /newsanalysis\.com: 855 visits, 1,000 page views/);
  assert.doesNotMatch(r.text, /estimates/);
  assert.equal(r.calls, 2);
  assert.ok(!topPages(good).some((p) => p.url.includes("newsanalysis")));
  assert.equal(byHost(good).get("electiondata.dev").visits, 3); // www. folded in
});

test("a few sampled rows among many whole ones are fine (Dec 23, 2026)", async () => {
  const rows = [...Array.from({ length: 895 }, (_, i) => row("newsanalysis.com", `/${i}`, 1, 1)), ...Array.from({ length: 5 }, (_, i) => row("newsanalysis.com", `/s${i}`, 10, 10, 10)), ...good.slice(0, 3)];
  const r = await run(() => rows);
  assert.ok(!r.failed && r.calls === 2);
});

test("a 1% sample or an empty answer is never sent as real (Dec 17, 2026)", async () => {
  for (const bad of [sample, []]) {
    const r = await run(() => bad);
    assert.ok(r.failed && r.calls === 14 && r.waits.length === 6);
    assert.match(r.subject, /failed/);
  }
  const recovered = await run((n) => (n < 2 ? sample : good));
  assert.ok(!recovered.failed && recovered.waits.length === 1);
});

test("a partial answer is used last, and says so", async () => {
  const r = await run(() => partial);
  assert.ok(!r.failed && r.waits.length === 6);
  assert.match(r.text, /read only about 70%/);
  const best = await run((n, day) => (day && n === 0 ? partial : day ? sample : good));
  assert.match(best.text, /about 70%/); // the best answer, not the last
});

test("the busy site can't hide a poor answer for the others", () => {
  const rows = [...Array.from({ length: 900 }, (_, i) => row("newsanalysis.com", `/${i}`, 1, 1)), row("foo.com", "/", 10, 10, 10), row("foo.com", "/q", 3, 3, 3)];
  assert.ok(coverage(rows) < 0.5);
});

test("no comparison when only the earlier day is a sample", async () => {
  const r = await run((_, day) => (day ? good : sample));
  assert.ok(!r.failed);
  assert.match(r.text, /A week earlier: not available today/);
});

test("API trouble", async () => {
  const older = await run((_, __, q) => (q.includes("sampleInterval") ? { error: "unknown field sampleInterval" } : good.map(({ avg, ...o }) => o)));
  assert.ok(!older.failed);
  const refused = await run(() => ({ error: "bad token", status: 403 }));
  assert.ok(refused.failed && refused.text.includes("403") && !refused.text.includes("secret-token"));
  assert.throws(() => buildQuery('x" }', {}), /ACCOUNT_ID/);
});

test("too many pages for one answer is mentioned", () => {
  const rows = Array.from({ length: 10000 }, (_, i) => row("foo.com", `/${i}`, 1, 1));
  assert.match(render("2026-12-23", rows, good).text, /Counts are low/);
});

test("page addresses can't inject HTML into the email", () => {
  const { html } = render("2026-12-23", [row("foo.com", "/<script>alert(1)</script>", 3, 1)], []);
  assert.ok(!html.includes("<script>") && html.includes("&lt;script&gt;"));
});

test("the message that is sent", async () => {
  const raw = mime({ from: "a@x.org", to: "b@x.org", subject: "Café", text: "héllo", html: "<p>x</p>" });
  assert.match(raw, /Subject: =\?UTF-8\?B\?Q2Fmw6k=\?=/);
  assert.ok(raw.includes(Buffer.from("héllo").toString("base64")));
  assert.ok(raw.split("\r\n").every((l) => l.length < 200));
  const sent = [];
  globalThis.fetch = async () => Response.json({ data: { viewer: { accounts: [{ rows: good }] } } });
  await worker.scheduled({ scheduledTime: Date.parse("2026-12-24T12:23:00Z") }, { ...env, EMAIL: { send: async (m) => sent.push(m) } });
  assert.deepEqual([sent.length, sent[0].from, sent[0].to], [1, "from@x.org", "to@x.org"]);
});

test("the preview page shows the same report without sending it", async () => {
  globalThis.fetch = async () => Response.json({ data: { viewer: { accounts: [{ rows: good }] } } });
  const get = async (url) => { const r = await worker.fetch(new Request(url), env); return [r.headers.get("content-type"), await r.text()]; };
  const [htmlType, html] = await get("http://localhost/");
  const [textType, text] = await get("http://localhost/?text");
  assert.deepEqual([htmlType, textType], ["text/html; charset=utf-8", "text/plain; charset=utf-8"]);
  assert.match(html, /<h2[^>]*>Traffic for /);
  assert.match(text, /newsanalysis\.com: 855 visits/);
  assert.doesNotMatch(text, /<h2/);
});
