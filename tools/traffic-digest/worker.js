// Emails a daily traffic summary for every site in the Cloudflare account: yesterday's visits and page views per
// site (Eastern time), the change from the same day a week earlier, and the most-viewed pages.
//
// Numbers come from Cloudflare Web Analytics (the beacon Cloudflare adds to each page), read through the GraphQL
// Analytics API. The beacon runs only in browsers, so these are people, not bots or crawlers. Sites with Web
// Analytics turned off don't appear; the email lists the known sites that had no data so a gap is visible.
//
// Setup and deploy: see README.md in this folder.

import hoods from '../../site/src/data/index.json';
import { EmailMessage } from 'cloudflare:email';

const GRAPHQL = 'https://api.cloudflare.com/client/v4/graphql';
const TZ = 'America/New_York';

// Which project each site belongs to, for grouping in the email. Hosts not listed here go under "Other sites".
const DC = new Map(hoods.flatMap((h) => h.hosts.map((host) => [host, h.name])));
const DATA = ['airdata', 'carbondata', 'climatedata', 'economicdata', 'electiondata', 'healthdata', 'housingdata',
  'justicedata', 'satellitedata', 'visualizedata', 'waterdata', 'wildfiredata'].map((s) => `${s}.dev`);
const GROUPS = [
  { name: 'DC neighborhoods', has: (h) => DC.has(h), known: [...DC.keys()] },
  { name: 'Data sites', has: (h) => DATA.includes(h) || h.startsWith('api.') && DATA.includes(h.slice(4)), known: DATA },
  { name: 'visualizedata.org', has: (h) => h === 'visualizedata.org', known: ['visualizedata.org'] },
];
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

/** The GraphQL query: per-site totals for the day and for a week earlier, and the day's top pages. */
export function buildQuery(account, day, weekAgo) {
  if (!/^[0-9a-f]{32}$/.test(account)) throw new Error('ACCOUNT_ID must be the 32-character account id (npx wrangler whoami)');
  const f = (w) => `{ datetime_geq: "${w.start}", datetime_lt: "${w.end}" }`;
  return `{
  viewer {
    accounts(filter: { accountTag: "${account}" }) {
      day: rumPageloadEventsAdaptiveGroups(limit: 1000, filter: ${f(day)}, orderBy: [count_DESC]) {
        count
        sum { visits }
        dimensions { requestHost }
      }
      weekAgo: rumPageloadEventsAdaptiveGroups(limit: 1000, filter: ${f(weekAgo)}, orderBy: [count_DESC]) {
        count
        sum { visits }
        dimensions { requestHost }
      }
      pages: rumPageloadEventsAdaptiveGroups(limit: 10, filter: ${f(day)}, orderBy: [count_DESC]) {
        count
        dimensions { requestHost requestPath }
      }
    }
  }
}`;
}

/** Totals per host, with www. folded into the bare name. */
export function byHost(rows = []) {
  const out = new Map();
  for (const r of rows) {
    const host = (r.dimensions?.requestHost || '(unknown)').toLowerCase().replace(/^www\./, '');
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

/** Builds the email's subject, plain text and HTML from the API's answer. */
export function render(date, data) {
  const acct = data?.viewer?.accounts?.[0] || {};
  const day = byHost(acct.day), week = byHost(acct.weekAgo);
  const hosts = [...new Set([...day.keys(), ...week.keys()])];
  const total = [...day.values()].reduce((a, t) => ({ views: a.views + t.views, visits: a.visits + t.visits }), { views: 0, visits: 0 });
  const totalWeek = [...week.values()].reduce((a, t) => a + t.visits, 0);
  const label = new Date(`${date}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric', year: 'numeric', timeZone: 'UTC' });

  const sections = [...GROUPS.map((g) => g.name), 'Other sites'].map((name) => {
    const rows = hosts.filter((h) => groupOf(h) === name).map((h) => {
      const t = day.get(h) || { views: 0, visits: 0 };
      return { host: h, ...t, change: change(t.visits, week.get(h)?.visits || 0) };
    }).sort((a, b) => b.visits - a.visits || a.host.localeCompare(b.host));
    const known = GROUPS.find((g) => g.name === name)?.known || [];
    const silent = known.filter((h) => !day.has(h) && !week.has(h)).sort();
    const sum = rows.reduce((a, r) => ({ visits: a.visits + r.visits, views: a.views + r.views }), { visits: 0, views: 0 });
    return { name, rows, silent, sum };
  }).filter((s) => s.rows.length || s.silent.length);

  const pages = (acct.pages || []).map((p) => ({ url: `${(p.dimensions.requestHost || '').replace(/^www\./, '')}${p.dimensions.requestPath || ''}`, views: p.count }));
  const subject = `Traffic for ${label}: ${num(total.visits)} visits (${change(total.visits, totalWeek) || 'no data a week earlier'})`;

  const text = [
    `Traffic for ${label} (Eastern time), from Cloudflare Web Analytics.`,
    `All sites: ${num(total.visits)} visits, ${num(total.views)} page views. Visits a week earlier: ${num(totalWeek)}.`, '',
    ...sections.flatMap((s) => [
      `${s.name}: ${num(s.sum.visits)} visits, ${num(s.sum.views)} page views`,
      ...s.rows.map((r) => `  ${r.host.padEnd(26)} ${String(num(r.visits)).padStart(7)} visits ${String(num(r.views)).padStart(7)} views  ${r.change}`),
      ...(s.silent.length ? [`  No data: ${s.silent.join(', ')}`] : []), '',
    ]),
    'Most-viewed pages:',
    ...pages.map((p) => `  ${String(num(p.views)).padStart(6)}  ${p.url}`),
  ].join('\n');

  const th = 'style="text-align:left;padding:4px 12px 4px 0;font-weight:600;border-bottom:1px solid #ccc"';
  const thr = 'style="text-align:right;padding:4px 0 4px 12px;font-weight:600;border-bottom:1px solid #ccc"';
  const td = 'style="padding:3px 12px 3px 0"', tdr = 'style="padding:3px 0 3px 12px;text-align:right;font-variant-numeric:tabular-nums"';
  const html = `<!doctype html><html><body style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;color:#1a1a1a;font-size:14px;line-height:1.45">
<h2 style="margin:0 0 4px">Traffic for ${esc(label)}</h2>
<p style="margin:0 0 16px;color:#555">All sites: <b>${num(total.visits)}</b> visits and <b>${num(total.views)}</b> page views (Eastern time). A week earlier: ${num(totalWeek)} visits.</p>
${sections.map((s) => `<h3 style="margin:20px 0 6px">${esc(s.name)} <span style="font-weight:400;color:#555">${num(s.sum.visits)} visits, ${num(s.sum.views)} page views</span></h3>
${s.rows.length ? `<table style="border-collapse:collapse"><tr><th ${th}>Site</th><th ${thr}>Visits</th><th ${thr}>Page views</th><th ${thr}>vs. a week ago</th></tr>
${s.rows.map((r) => `<tr><td ${td}>${esc(r.host)}</td><td ${tdr}>${num(r.visits)}</td><td ${tdr}>${num(r.views)}</td><td ${tdr}>${esc(r.change)}</td></tr>`).join('\n')}</table>` : ''}
${s.silent.length ? `<p style="margin:6px 0;color:#777">No data: ${esc(s.silent.join(', '))}</p>` : ''}`).join('\n')}
<h3 style="margin:20px 0 6px">Most-viewed pages</h3>
<table style="border-collapse:collapse">${pages.map((p) => `<tr><td ${tdr}>${num(p.views)}</td><td style="padding:3px 0 3px 12px">${esc(p.url)}</td></tr>`).join('\n')}</table>
<p style="margin:24px 0 0;color:#777;font-size:12px">Visits and page views counted by Cloudflare Web Analytics, which runs only in browsers. "No data" sites had no counted visits on either day; check that Web Analytics is on for them.</p>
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

/**
 * True when the answer contradicts itself: a site's per-day total is below the views of one of its own top pages.
 * The Dec 17, 2026 email had an empty per-site list while the top-pages list from the same window had views, so every
 * site read 0 and -100%. Such an answer is asked for again rather than emailed.
 */
export function inconsistent(data) {
  const acct = data?.viewer?.accounts?.[0] || {};
  const day = byHost(acct.day);
  return (acct.pages || []).some((p) => {
    const host = (p.dimensions?.requestHost || '').toLowerCase().replace(/^www\./, '');
    return (day.get(host)?.views || 0) < (p.count || 0);
  });
}

const TRIES = 4;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/** Fetches yesterday's numbers (relative to `now`) and builds the email. Never throws: failures become an error email. */
export async function report(env, now = new Date(), fetcher = fetch, wait = sleep) {
  const date = easternDate(now, -1);
  try {
    const query = buildQuery(env.ACCOUNT_ID, windowFor(date), windowFor(easternDate(now, -8)));
    let data;
    for (let i = 1; i <= TRIES; i++) {
      const res = await fetcher(GRAPHQL, {
        method: 'POST',
        headers: { authorization: `Bearer ${env.CF_API_TOKEN}`, 'content-type': 'application/json' },
        body: JSON.stringify({ query }),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok || !body || body.errors?.length) {
        throw new Error(`Analytics API answered ${res.status}: ${JSON.stringify(body?.errors || body).slice(0, 1500)}`);
      }
      data = body.data;
      if (!inconsistent(data)) break;
      if (i === TRIES) {
        throw new Error(`After ${TRIES} tries the per-site totals still disagreed with the top pages `
          + `(the per-site list had ${(data?.viewer?.accounts?.[0]?.day || []).length} rows), so no numbers were sent.`);
      }
      await wait(20000 * i);
    }
    return { date, ...render(date, data) };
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
