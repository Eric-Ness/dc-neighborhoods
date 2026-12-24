# Daily traffic email

A Cloudflare Worker that emails, every morning at 12:23 UTC (7:23 a.m. Eastern in winter, 8:23 a.m. in summer), yesterday's
visits and page views for every site in the Cloudflare account:

- totals for all sites except newsanalysis.com, and the change from the same day a week earlier
- one table per project (DC neighborhoods, data sites, visualizedata.org, other sites), busiest site first
- the known sites that had no counted visits, so a site whose analytics stopped is visible
- the ten most-viewed pages, again without newsanalysis.com
- newsanalysis.com in a section of its own at the end: it is far busier than the rest together, so it would drown them out

The numbers come from Cloudflare Web Analytics, the beacon Cloudflare adds to each page. It runs only in browsers, so
simple crawlers aren't counted, but bots that drive a real browser are. Days run midnight to midnight Eastern time. talkingpoints.net isn't on Cloudflare,
so it doesn't appear.

Cloudflare answers some queries from a 10% or 1% sample when it is busy, which is useless for sites this small. The
Worker measures how much of the day each answer was read from and asks again for about 11 minutes until it gets 90%, so
the email can arrive that much later. If the best answer covers 50% to 90%, it is sent with a note that counts are estimates.

If no answer covers half the day, or the analytics query fails (an expired token, say), the email still goes out, with the error in it.

## One-time setup

1. **Token.** dash.cloudflare.com > My Profile > API Tokens > Create Token > Custom token, with one permission:
   Account > Account Analytics > Read. Give it no other permissions.
2. **Recipient.** The address in `REPORT_TO` and `send_email` (ericness@hotmail.com) must be a verified destination
   address: Email > Email Routing > Destination addresses, on any zone. If it isn't listed there, add it and click
   the link in the email Cloudflare sends.
3. **Sender.** `REPORT_FROM` (traffic@visualizedata.dev) must be on a zone with Email Routing turned on. It doesn't
   need a routing rule.
4. **Secrets**, from the repository folder. Clear any API token first, so wrangler uses your login:

   ```powershell
   Remove-Item Env:CLOUDFLARE_API_TOKEN -ErrorAction SilentlyContinue
   npx --yes wrangler@4.156.0 whoami
   npx --yes wrangler@4.156.0 secret put ACCOUNT_ID -c tools/traffic-digest/wrangler.jsonc
   npx --yes wrangler@4.156.0 secret put CF_API_TOKEN -c tools/traffic-digest/wrangler.jsonc
   ```

   `whoami` prints the account id to paste at the first prompt; paste the token at the second. On the first
   `secret put`, wrangler offers to create the Worker: say yes.
5. **Deploy:**

   ```powershell
   npx --yes wrangler@4.156.0 deploy -c tools/traffic-digest/wrangler.jsonc
   ```

## Trying it without waiting a day

In the dashboard: Workers & Pages > traffic-digest > Settings > Trigger Events, then use the cron's test
button if your dashboard shows one. Or run it locally, which shows the report in the browser without sending it:

```powershell
# .dev.vars in tools/traffic-digest (the repository's .gitignore already keeps .dev.vars out of git):
#   ACCOUNT_ID=<id>
#   CF_API_TOKEN=<token>
npx --yes wrangler@4.156.0 dev -c tools/traffic-digest/wrangler.jsonc
```

Then open http://localhost:8787/ (add `?text` for the plain-text version).

## Changing it

- Another recipient: change `REPORT_TO` and `destination_address` together, and verify the new address (step 2).
- Another time: change `triggers.crons`. Cron times are UTC.
- A new project's sites: add them to `GROUPS` in `worker.js`. The DC neighborhood list comes from
  `site/src/data/index.json` each time the Worker is deployed. `apart: true` keeps a group out of the total and top pages.
