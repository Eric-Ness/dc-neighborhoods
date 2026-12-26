import { test } from "node:test";
import assert from "node:assert/strict";
import worker from "../../worker/index.js";
import hoods from "../../site/src/data/index.json" with { type: "json" };

const env = { ASSETS: { fetch: async (r) => new Response(new URL(r.url).pathname) } };
const get = (url, headers) => worker.fetch(new Request(url, { headers }), env);
const served = async (url) => (await get(url)).text();
const redirect = async (url) => { const r = await get(url); return [r.status, r.headers.get("location")]; };

test("each domain serves its own neighborhood", async () => {
  for (const h of hoods) for (const host of h.hosts) assert.equal(await served(`https://${host}/news/`), `/${h.slug}/news/`);
  assert.equal(await served("https://petworth.org/"), "/petworth/");
  assert.equal(await served("https://PETWORTH.org/map/"), "/petworth/map/");
});

test("shared files and unknown hosts are served as they are", async () => {
  assert.equal(await served("https://petworth.org/_astro/a.css"), "/_astro/a.css");
  assert.equal(await served("https://petworth.org/favicon.svg"), "/favicon.svg");
  assert.equal(await served("https://preview.workers.dev/petworth/"), "/petworth/");
});

test("old addresses reach the right one in a single hop", async () => {
  for (const h of hoods) {
    for (const host of [...h.hosts.map((x) => `www.${x}`), ...h.redirect_hosts, ...h.redirect_hosts.map((x) => `www.${x}`)]) {
      assert.deepEqual(await redirect(`http://${host}/news/?a=1`), [301, `https://${h.hosts[0]}/news/?a=1`]);
    }
  }
  assert.deepEqual(await redirect("http://petworth.org/x"), [301, "https://petworth.org/x"]);
  assert.deepEqual(await redirect("https://petworth.org/petworth/news/?a=1"), [301, "https://petworth.org/news/?a=1"]);
  assert.deepEqual(await redirect("https://petworth.org/petworth"), [301, "https://petworth.org/"]);
  assert.equal(await served("http://localhost:8787/petworth/"), "/petworth/"); // wrangler dev
  assert.equal(await served("https://petworth.org/petworthnews/"), "/petworth/petworthnews/");
});

test("every kind of response carries the security headers", async () => {
  for (const url of ["https://petworth.org/", "http://petworth.org/", "https://petworth.org/api/transit", "https://petworth.org/.well-known/security.txt"]) {
    const h = (await get(url)).headers;
    assert.match(h.get("strict-transport-security"), /max-age=31536000/);
    assert.equal(h.get("x-content-type-options"), "nosniff");
    assert.equal(h.get("x-frame-options"), "DENY");
    const scripts = h.get("content-security-policy").split("; ").find((d) => d.startsWith("script-src"));
    assert.match(scripts, /'sha256-/);
    assert.doesNotMatch(scripts, /unsafe/);
  }
});

test("security.txt names its own domain and expires in the future", async () => {
  const text = await served("https://petworth.org/.well-known/security.txt");
  assert.match(text, /^Contact: mailto:/);
  assert.match(text, /Canonical: https:\/\/petworth\.org\//);
  assert.ok(Date.parse(text.match(/Expires: (.*)/)[1]) > Date.now() + 300 * 86400e3);
});
