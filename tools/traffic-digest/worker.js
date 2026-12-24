// Emails a daily traffic summary for every site in the Cloudflare account: yesterday's visits and page views per
// site (Eastern time), the change from the same day a week earlier, and the most-viewed pages.
//
// Numbers come from Cloudflare Web Analytics (the beacon Cloudflare adds to each page), read through the GraphQL
// Analytics API. The beacon runs only in browsers, which leaves out simple crawlers but not bots that drive a real
// browser. Sites with Web Analytics turned off don't appear; the email lists the known sites that had no data so a gap is visible.
//
// Setup and deploy: see README.md in this folder.

import hoods from '../../site/src/data/index.json';
import { EmailMessage } from 'cloudflare:email';

const GRAPHQL = 'https://api.cloudflare.com/client/v4/graphql';
const TZ = 'America/New_York';
// One row per page. The API returns the busiest pages first and silently drops the rest, so the email says if this is hit.
const ROW_LIMIT = 10000;

// Which project each site belongs to, for grouping in the email. Hosts not listed here go under "Other sites".
const DC = new Map(hoods.flatMap((h) => h.hosts.map((host) => [host, h.name])));
const DATA = ['airdata', 'carbondata', 'climatedata', 'economicdata', 'electiondata', 'healthdata', 'housingdata',
  'justicedata', 'satellitedata', 'visualizedata', 'waterdata', 'wildfiredata'].map((s) => `${s}.dev`);
const GROUPS = [
  { name: 'DC neighborhoods', has: (h) => DC.has(h), known: [...DC.keys()] },
  { name: 'Data sites', has: (h) => DATA.includes(h) || h.startsWith('api.') && DATA.includes(h.slice(4)), known: DATA },
  { name: 'visualizedata.org', has: (h) => h === 'visualizedata.org', known: ['visualizedata.org'] },
  // Far busier than the rest together, much of it probably automated, so it is kept out of the total and the top pages.
  { name: 'newsanalysis.com', has: (h) => h === 'newsanalysis.com' || h.endsWith('.newsanalysis.com'), known: ['newsanalysis.com'], apart: true },
];
const APART = GROUPS.filter((g) => g.apart);
const isApart = (host) => APART.some((g) => g.has(host));
const EXCEPT = APART.map((g) => g.name).join(', ');
const groupOf = (host) => GROUPS.find((g) => g.has(host))?.name ?? 'Other sites';

/** The UTC instant of midnight at the start of an Eastern-time calendar date (YYYY-MM-DD). */
export function easternMidnight(date) {
  // Eastern time's offset from UTC at an instant: 4 or 5 hours, depending on daylight saving time.
  const offsetAt = (instant) => {
    const p = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
      timeZone: TZ, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit',
    }).formatToParts(instant).map((x) => [x.type, x.value]));
    return instant.getTime() - Date.UTC(+p.year, +p.month - 1, +p.day, +p.hour, +p.minute);
  };
  // Measure at 05:00 UTC, which is still the night before or just after midnight Eastern, never past the 2 a.m.
  // clock change: on the two changeover days the offset at noon would be the wrong one for midnight.
  const midnightUtc = Date.parse(`${date}T00:00:00Z`);
  return new Date(midnightUtc + offsetAt(new Date(midnightUtc + 5 * 3600e3)));
}

/** The Eastern-time date (YYYY-MM-DD) of an instant, moved by a number of days. */
export function easternDate(instant, addDays = 0) {
  const d = new Intl.DateTimeFormat('en-CA', { timeZone: TZ, year: 'numeric', month: '2-digit', day: '2-digit' }).format(instant);
  const t = new Date(`${d}T12:00:00Z`);
  t.setUTCDate(t.getUTCDate() + addDays);
  return t.toISOString().slice(0, 10);
}

function windowFor(date) {
  const next = new Date(`${date}T12:00:00Z`);
  next.setUTCDate(next.getUTCDate() + 1);
  return { start: easternMidnight(date).toISOString(), end: easternMidnight(next.toISOString().slice(0, 10)).toISOString() };
}

/**
 * The GraphQL query for one day: page views and visits per page. Site totals and the top pages are both added up from
 * these rows, so they can't disagree.
 */
export function buildQuery(account, w, withInterval = true) {
  if (!/^[0-9a-f]{32}$/.test(account)) throw new Error('ACCOUNT_ID must be the 32-character account id (npx wrangler whoami)');
  return `{
  viewer {
    accounts(filter: { accountTag: "${account}" }) {
      rows: rumPageloadEventsAdaptiveGroups(limit: ${ROW_LIMIT}, filter: { datetime_geq: "${w.start}", datetime_lt: "${w.end}" }, orderBy: [count_DESC]) {
        count
        sum { visits }${withInterval ? '\n        avg { sampleInterval }' : ''}
        dimensions { requestHost requestPath }
      }
    }
  }
}`;
}

// An answer read from at least GOOD of the page views is used at once. Failing that after every try, the best one is used
// if it has at least USABLE, with a note in the email. A 10% or 1% sample is never used.
const GOOD = 0.9, USABLE = 0.5;

/**
 * The share of page views an answer was really read from, 0 to 1. Cloudflare keeps this data at several levels of detail
 * and picks one per query (developers.cloudflare.com/analytics/graphql-api/sampling/). At 1%, a day of 200 views is one
 * row or none: the Dec 17 and 19, 2026 reports. But an answer can also be nearly whole with a few sampled rows (Dec 23),
 * so this measures instead of rejecting on any: a row's count divided by its sampleInterval is the views read for it.
 * The busy site reported apart must not hide a poor answer for the others, so the lower of the two shares counts.
 */
export function coverage(rows) {
  // Without sampleInterval, only the scaled-up counts of a 10% or 1% sample give it away. No rows is a sample too.
  if (rows.every((r) => r.count % 10 === 0)) return 0;
  const share = (list) => {
    const views = list.reduce((a, r) => a + r.count, 0);
    return views ? list.reduce((a, r) => a + r.count / Math.max(1, r.avg?.sampleInterval || 1), 0) / views : 0;
  };
  return Math.min(share(rows), share(rows.filter((r) => !isApart(hostOf(r)))));
}

const hostOf = (r) => (r.dimensions?.requestHost || '(unknown)').toLowerCase().replace(/^www\./, '');

/** Totals per host, with www. folded into the bare name. */
export function byHost(rows = []) {
  const out = new Map();
  for (const r of rows) {
    const host = hostOf(r);
    const t = out.get(host) || { views: 0, visits: 0 };
    t.views += r.count || 0;
    t.visits += r.sum?.visits || 0;
    out.set(host, t);
  }
  return out;
}

const num = (n) => n.toLocaleString('en-US');
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]);
function change(now, before) {
  if (!before) return now ? 'new' : '';
  const pct = Math.round(((now - before) / before) * 100);
  return pct === 0 ? 'same' : `${pct > 0 ? '+' : ''}${pct}%`;
}

/** The ten most-viewed pages, with www. folded into the bare name, leaving out the sites reported apart. */
export function topPages(rows) {
  const views = new Map();
  for (const r of rows) {
    const host = hostOf(r);
    if (isApart(host)) continue;
    const url = `${host}${r.dimensions?.requestPath || ''}`;
    views.set(url, (views.get(url) || 0) + (r.count || 0));
  }
  return [...views].map(([url, n]) => ({ url, views: n })).sort((a, b) => b.views - a.views).slice(0, 10);
}

/**
 * Builds the email's subject, plain text and HTML from the two days' rows. `weekRows` is null when only a sample was
 * available for the earlier day; the comparison is then left out. `read` is the lower share of page views the two days'
 * numbers were read from (see coverage).
 */
export function render(date, dayRows, weekRows, read = 1) {
  const day = byHost(dayRows), week = byHost(weekRows || []);
  const earlier = (n) => (weekRows ? `${num(n)} visits` : 'not available today (Cloudflare returned only a sample)');
  const hosts = [...new Set([...day.keys(), ...week.keys()])];
  const total = [...day].filter(([h]) => !isApart(h)).reduce((a, [, t]) => ({ views: a.views + t.views, visits: a.visits + t.visits }), { views: 0, visits: 0 });
  const totalWeek = [...week].filter(([h]) => !isApart(h)).reduce((a, [, t]) => a + t.visits, 0);
  const label = new Date(`${date}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric', timeZone: 'UTC' });

  const sections = [...GROUPS.filter((g) => !g.apart).map((g) => g.name), 'Other sites', ...APART.map((g) => g.name)].map((name) => {
    const rows = hosts.filter((h) => groupOf(h) === name).map((h) => {
      const t = day.get(h) || { views: 0, visits: 0 };
      return { host: h, ...t, change: weekRows ? change(t.visits, week.get(h)?.visits || 0) : '' };
    }).sort((a, b) => b.visits - a.visits || a.host.localeCompare(b.host));
    const known = GROUPS.find((g) => g.name === name)?.known || [];
    const silent = known.filter((h) => !day.has(h) && !week.has(h)).sort();
    const sum = rows.reduce((a, r) => ({ visits: a.visits + r.visits, views: a.views + r.views }), { visits: 0, views: 0 });
    return { name, rows, silent, sum };
  }).filter((s) => s.rows.length || s.silent.length);

  const pages = topPages(dayRows);
  const notes = [
    ...([dayRows, weekRows].some((rows) => rows?.length >= ROW_LIMIT)
      ? [`Counts are low: Cloudflare returned only the ${num(ROW_LIMIT)} busiest pages for at least one of the two days.`] : []),
    ...(read < GOOD ? [`Counts are estimates: Cloudflare read only about ${Math.round(read * 100)}% of the page views for at least one of the two days.`] : []),
  ].join(' ');
  const subject = `Traffic for ${label}: ${num(total.visits)} visits${weekRows ? ` (${change(total.visits, totalWeek) || 'no data a week earlier'})` : ''}`;

  const text = [
    `Traffic for ${label} (Eastern time), from Cloudflare Web Analytics.`,
    `All sites except ${EXCEPT}: ${num(total.visits)} visits, ${num(total.views)} page views. A week earlier: ${earlier(totalWeek)}.`,
    ...(notes ? [notes] : []), '',
    ...sections.flatMap((s) => [
      `${s.name}: ${num(s.sum.visits)} visits, ${num(s.sum.views)} page views`,
      ...s.rows.map((r) => `  ${r.host.padEnd(26)} ${String(num(r.visits)).padStart(7)} visits ${String(num(r.views)).padStart(7)} views  ${r.change}`),
      ...(s.silent.length ? [`  No data: ${s.silent.join(', ')}`] : []), '',
    ]),
    `Most-viewed pages (except ${EXCEPT}):`,
    ...pages.map((p) => `  ${String(num(p.views)).padStart(6)}  ${p.url}`),
  ].join('\n');

  const th = 'style="text-align:left;padding:4px 12px 4px 0;font-weight:600;border-bottom:1px solid #ccc"';
  const thr = 'style="text-align:right;padding:4px 0 4px 12px;font-weight:600;border-bottom:1px solid #ccc"';
  const td = 'style="padding:3px 12px 3px 0"', tdr = 'style="padding:3px 0 3px 12px;text-align:right;font-variant-numeric:tabular-nums"';
  const html = `<!doctype html><html><body style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;color:#1a1a1a;font-size:14px;line-height:1.45">
<h2 style="margin:0 0 4px">Traffic for ${esc(label)}</h2>
<p style="margin:0 0 16px;color:#555">All sites except ${esc(EXCEPT)}: <b>${num(total.visits)}</b> visits and <b>${num(total.views)}</b> page views (Eastern time). A week earlier: ${earlier(totalWeek)}.${notes ? ` <b>${esc(notes)}</b>` : ''}</p>
${sections.map((s) => `<h3 style="margin:20px 0 6px">${esc(s.name)} <span style="font-weight:400;color:#555">${num(s.sum.visits)} visits, ${num(s.sum.views)} page views</span></h3>
${s.rows.length ? `<table style="border-collapse:collapse"><tr><th ${th}>Site</th><th ${thr}>Visits</th><th ${thr}>Page views</th><th ${thr}>vs. a week ago</th></tr>
${s.rows.map((r) => `<tr><td ${td}>${esc(r.host)}</td><td ${tdr}>${num(r.visits)}</td><td ${tdr}>${num(r.views)}</td><td ${tdr}>${esc(r.change)}</td></tr>`).join('\n')}</table>` : ''}
${s.silent.length ? `<p style="margin:6px 0;color:#777">No data: ${esc(s.silent.join(', '))}</p>` : ''}`).join('\n')}
<h3 style="margin:20px 0 6px">Most-viewed pages <span style="font-weight:400;color:#555">except ${esc(EXCEPT)}</span></h3>
<table style="border-collapse:collapse">${pages.map((p) => `<tr><td ${tdr}>${num(p.views)}</td><td style="padding:3px 0 3px 12px">${esc(p.url)}</td></tr>`).join('\n')}</table>
<p style="margin:24px 0 0;color:#777;font-size:12px">Visits and page views counted by Cloudflare Web Analytics, which runs only in browsers; bots that drive a real browser are still counted. "No data" sites had no counted visits on either day; check that Web Analytics is on for them.</p>
</body></html>`;
  return { subject, text, html };
}

/** A small error email, so a broken token or query is noticed instead of the email just stopping. */
export function renderError(date, message) {
  return {
    subject: `Traffic report for ${date} failed`,
    text: `The traffic report for ${date} could not be built:\n\n${message}\n\nSee tools/traffic-digest/README.md.`,
    html: `<p>The traffic report for ${esc(date)} could not be built:</p><pre>${esc(message)}</pre><p>See tools/traffic-digest/README.md.</p>`,
  };
}

/** A MIME message with plain-text and HTML parts. */
export function mime({ from, to, subject, text, html }, now = new Date()) {
  const base64 = (s) => {
    const bytes = new TextEncoder().encode(s);
    let bin = '';
    for (let i = 0; i < bytes.length; i += 8192) bin += String.fromCharCode(...bytes.subarray(i, i + 8192));
    return btoa(bin);
  };
  const b64 = (s) => base64(s).replace(/.{76}/g, '$&\r\n');
  const word = (s) => (/^[\x20-\x7e]*$/.test(s) ? s : `=?UTF-8?B?${base64(s)}?=`);
  const boundary = `b${crypto.randomUUID().replace(/-/g, '')}`;
  return [
    `From: Site traffic <${from}>`, `To: ${to}`, `Subject: ${word(subject)}`, `Date: ${now.toUTCString().replace('GMT', '+0000')}`,
    `Message-ID: <${crypto.randomUUID()}@${from.split('@')[1]}>`, 'MIME-Version: 1.0',
    `Content-Type: multipart/alternative; boundary="${boundary}"`, '',
    `--${boundary}`, 'Content-Type: text/plain; charset=utf-8', 'Content-Transfer-Encoding: base64', '', b64(text),
    `--${boundary}`, 'Content-Type: text/html; charset=utf-8', 'Content-Transfer-Encoding: base64', '', b64(html),
    `--${boundary}--`, '',
  ].join('\r\n');
}

// Seconds between tries, about 11 minutes in all; a cron run may last 15.
const WAITS = [20, 40, 60, 120, 180, 240];
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function ask(env, query, fetcher) {
  const res = await fetcher(GRAPHQL, {
    method: 'POST',
    headers: { authorization: `Bearer ${env.CF_API_TOKEN}`, 'content-type': 'application/json' },
    body: JSON.stringify({ query }),
  });
  const body = await res.json().catch(() => null);
  if (!res.ok || !body || body.errors?.length) {
    throw new Error(`Analytics API answered ${res.status}: ${JSON.stringify(body?.errors || body).slice(0, 1500)}`);
  }
  return body.data?.viewer?.accounts?.[0]?.rows || [];
}

/** One day's rows. Falls back to a query without sampleInterval if the API refuses that field. */
async function dayRows(env, date, fetcher) {
  const w = windowFor(date);
  try {
    return await ask(env, buildQuery(env.ACCOUNT_ID, w), fetcher);
  } catch (e) {
    if (!/sampleInterval|\bavg\b/.test(e.message)) throw e;
    return ask(env, buildQuery(env.ACCOUNT_ID, w, false), fetcher);
  }
}

/** Fetches yesterday's numbers (relative to `now`) and builds the email. Never throws: failures become an error email. */
export async function report(env, now = new Date(), fetcher = fetch, wait = sleep) {
  const date = easternDate(now, -1);
  try {
    const day = { date, rows: [], read: 0 }, week = { date: easternDate(now, -8), rows: [], read: 0 };
    for (let i = 0; ; i++) {
      for (const d of [day, week]) {
        if (d.read >= GOOD) continue;
        const rows = await dayRows(env, d.date, fetcher), read = coverage(rows);
        if (read > d.read) Object.assign(d, { rows, read });
      }
      if ((day.read >= GOOD && week.read >= GOOD) || i === WAITS.length) break;
      await wait(WAITS[i] * 1000);
    }
    if (day.read < USABLE) {
      throw new Error(`Cloudflare returned only a sample of the day's page views in ${WAITS.length + 1} tries over about `
        + `11 minutes (the best was read from ${Math.round(day.read * 100)}% of them). A sample that small is far off for `
        + 'sites this size, so no numbers were sent.');
    }
    const usableWeek = week.read >= USABLE;
    return { date, ...render(date, day.rows, usableWeek ? week.rows : null, usableWeek ? Math.min(day.read, week.read) : day.read) };
  } catch (e) {
    return { date, failed: true, ...renderError(date, e.message || String(e)) };
  }
}

export default {
  async scheduled(controller, env, ctx) {
    const r = await report(env, new Date(controller.scheduledTime));
    const raw = mime({ from: env.REPORT_FROM, to: env.REPORT_TO, subject: r.subject, text: r.text, html: r.html });
    await env.EMAIL.send(new EmailMessage(env.REPORT_FROM, env.REPORT_TO, raw));
  },
  // Only reachable under `wrangler dev` (the deployed Worker has no route): shows the report without sending it.
  async fetch(request, env) {
    const r = await report(env);
    return new Response(new URL(request.url).searchParams.has('text') ? r.text : r.html, {
      headers: { 'content-type': `${new URL(request.url).searchParams.has('text') ? 'text/plain' : 'text/html'}; charset=utf-8` },
    });
  },
};
