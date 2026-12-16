"""Harden mail for the zones that receive email through Cloudflare Email Routing.

The no-mail script (cloudflare-no-mail.py) skips any zone with a real MX record, because that zone takes
mail. This script covers exactly those zones. For each zone whose MX records all point at Cloudflare Email
Routing (*.mx.cloudflare.net) it makes four changes:

  SPF       "v=spf1 include:_spf.mx.cloudflare.net ~all"  becomes  "... -all"
            (only that exact Cloudflare record is changed; any other SPF record is reported and left alone)
  TLS-RPT   TXT _smtp._tls   "v=TLSRPTv1; rua=mailto:<report address>"
  MTA-STS   TXT _mta-sts     "v=STSv1; id=<date>"
            The policy itself (mode enforce, mx *.mx.cloudflare.net) is served at
            https://mta-sts.<zone>/.well-known/mta-sts.txt by the Worker in tools/mta-sts/, which you deploy
            once with your wrangler login (it attaches every mta-sts.<zone> name listed in its wrangler.jsonc):
              Remove-Item Env:CLOUDFLARE_API_TOKEN -ErrorAction SilentlyContinue
              npx --yes wrangler@4.156.0 deploy -c tools/mta-sts/wrangler.jsonc
            The TXT record is added only once that policy answers over HTTPS, so senders never see a policy
            id that points at nothing. A new hostname can take a few minutes to get its certificate: if the
            policy isn't answering yet, run this script again later.

Existing TLS-RPT and MTA-STS records are left alone. Nothing is deleted. Zones whose MX points somewhere
other than Cloudflare are skipped with a note.

Dry run by default: it only reads and prints the plan. Add --apply to make the changes.

Token: dash.cloudflare.com > My Profile > API Tokens, with
  Zone > Zone > Read   and   Zone > DNS > Edit   (for the zones to cover)
then set it for this shell only:
  PowerShell:  $env:CLOUDFLARE_API_TOKEN = "<token>"
Remove it afterwards (Remove-Item Env:CLOUDFLARE_API_TOKEN) or wrangler will use it instead of your login.

  python tools/cloudflare-mail-hardening.py --all-zones              # show the plan
  python tools/cloudflare-mail-hardening.py --all-zones --apply      # make the changes
  python tools/cloudflare-mail-hardening.py --only electiondata.dev --apply
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.cloudflare.com/client/v4"
COMMENT = "Mail hardening, set by tools/cloudflare-mail-hardening.py"
REPORTS = "mailto:eric.ness@nulllabs.com"
CF_SPF_SOFT = "v=spf1 include:_spf.mx.cloudflare.net ~all"
CF_SPF_HARD = "v=spf1 include:_spf.mx.cloudflare.net -all"
CF_MX = ".mx.cloudflare.net"



class ApiError(Exception):
    pass


def call(token: str, method: str, path: str, body: dict | None = None, raw: bytes | None = None,
         content_type: str = "application/json") -> dict:
    req = urllib.request.Request(
        API + path,
        method=method,
        data=raw if raw is not None else (None if body is None else json.dumps(body).encode()),
        headers={"Authorization": f"Bearer {token}", "Content-Type": content_type,
                 "User-Agent": "dc-neighborhoods-dns-tool"},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        try:
            data = json.load(e)
        except ValueError:
            raise ApiError(f"HTTP {e.code}") from None
    if not data.get("success"):
        msgs = "; ".join(f"{x.get('code')}: {x.get('message')}" for x in data.get("errors") or [])
        raise ApiError(msgs or "request failed")
    return data


def paged(token: str, path: str, params: dict | None = None) -> list[dict]:
    out, page = [], 1
    while True:
        q = urllib.parse.urlencode({**(params or {}), "page": page, "per_page": 100})
        data = call(token, "GET", f"{path}?{q}")
        out += data["result"]
        info = data.get("result_info") or {}
        if page >= (info.get("total_pages") or 1):
            return out
        page += 1


def txt(value: str) -> str:
    v = value.strip()
    return "".join(v.split('"')[1::2]) if v.startswith('"') else v


def plan_zone(records: list[dict], domain: str) -> tuple[list[tuple], list[str], str | None]:
    """Return (steps, notes, reason to skip). A step is (kind, description, payload)."""
    apex = [r for r in records if r["name"] == domain]
    mx = [r for r in apex if r["type"] == "MX" and r["content"].strip().rstrip(".")]
    if not mx:
        return [], [], "takes no mail (no real MX): cloudflare-no-mail.py covers it"
    if not all(r["content"].rstrip(".").endswith(CF_MX) for r in mx):
        return [], [], f"MX is not Cloudflare Email Routing ({mx[0]['content']})"

    steps, notes = [], []
    spf = [r for r in apex if r["type"] == "TXT" and txt(r["content"]).lower().startswith("v=spf1")]
    if len(spf) == 1 and txt(spf[0]["content"]) == CF_SPF_SOFT:
        steps.append(("spf", f"SPF  {domain}  ~all -> -all", spf[0]))
    elif len(spf) == 1 and txt(spf[0]["content"]) == CF_SPF_HARD:
        notes.append("SPF already -all")
    else:
        notes.append(f"SPF left as is ({'; '.join(txt(r['content']) for r in spf) or 'none'})")

    rpt = [r for r in records if r["name"] == f"_smtp._tls.{domain}" and r["type"] == "TXT"]
    if rpt:
        notes.append("TLS-RPT already set")
    else:
        steps.append(("txt", f"TXT  _smtp._tls.{domain}  v=TLSRPTv1; rua={REPORTS}",
                      {"type": "TXT", "name": f"_smtp._tls.{domain}", "content": f'"v=TLSRPTv1; rua={REPORTS}"',
                       "ttl": 1, "comment": COMMENT}))

    sts = [r for r in records if r["name"] == f"_mta-sts.{domain}" and r["type"] == "TXT"]
    if sts:
        notes.append("MTA-STS already set")
    else:
        steps.append(("sts", f"TXT  _mta-sts.{domain}  v=STSv1; id=<now>  (once the policy answers)", None))
    return steps, notes, None



def policy_answers(domain: str) -> bool:
    try:
        with urllib.request.urlopen(f"https://mta-sts.{domain}/.well-known/mta-sts.txt", timeout=15) as r:
            return r.status == 200 and r.read().decode().startswith("version: STSv1")
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser(description="SPF -all, TLS-RPT and MTA-STS for zones on Cloudflare Email Routing.")
    ap.add_argument("--apply", action="store_true", help="make the changes (default: dry run)")
    ap.add_argument("--all-zones", action="store_true", help="every zone the token can see")
    ap.add_argument("--only", nargs="+", metavar="DOMAIN", help="limit to these zones")
    args = ap.parse_args()
    if not (args.all_zones or args.only):
        ap.error("name the zones with --only, or use --all-zones")

    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not token:
        print("Set CLOUDFLARE_API_TOKEN first (see the top of this file).", file=sys.stderr)
        return 2
    try:
        zones = {z["name"]: z for z in paged(token, "/zones")}
    except ApiError as e:
        print(f"Could not list zones: {e}", file=sys.stderr)
        return 1
    wanted = sorted(zones)
    if args.only:
        unknown = sorted(set(args.only) - set(zones))
        if unknown:
            print(f"Not zones the token can see: {', '.join(unknown)}", file=sys.stderr)
            return 2
        wanted = sorted(args.only)

    print(("Applying" if args.apply else "Dry run (add --apply to make these changes)") + f": {len(wanted)} zones\n")
    changed = failed = skipped = done = 0
    pending: list[str] = []
    for domain in wanted:
        zone = zones[domain]
        try:
            records = paged(token, f"/zones/{zone['id']}/dns_records")
        except ApiError as e:
            print(f"{domain}: could not read DNS records ({e})")
            failed += 1
            continue
        steps, notes, skip = plan_zone(records, domain)
        if skip:
            print(f"{domain}: skipped, {skip}")
            skipped += 1
            continue
        if not steps:
            print(f"{domain}: nothing to do ({', '.join(notes)})")
            done += 1
            continue
        print(f"{domain}:" + (f" ({', '.join(notes)})" if notes else ""))
        for kind, desc, payload in steps:
            if not args.apply:
                print(f"  would do   {desc}")
                continue
            try:
                if kind == "spf":
                    call(token, "PATCH", f"/zones/{zone['id']}/dns_records/{payload['id']}",
                         {"content": f'"{CF_SPF_HARD}"', "comment": COMMENT})
                elif kind == "txt":
                    call(token, "POST", f"/zones/{zone['id']}/dns_records", payload)
                elif kind == "sts":
                    if not policy_answers(domain):
                        print(f"  waiting    mta-sts.{domain} doesn't serve the policy yet: deploy tools/mta-sts "
                              "(see the top of this file), wait a few minutes for its certificate, and run again")
                        pending.append(domain)
                        continue
                    call(token, "POST", f"/zones/{zone['id']}/dns_records",
                         {"type": "TXT", "name": f"_mta-sts.{domain}", "ttl": 1, "comment": COMMENT,
                          "content": f'"v=STSv1; id={time.strftime("%Y%m%d%H%M", time.gmtime())}"'})
                print(f"  done       {desc}")
                changed += 1
            except ApiError as e:
                print(f"  FAILED     {desc}: {e}")
                failed += 1

    print(f"\nSkipped: {skipped}. Already complete: {done}.")
    if args.apply:
        print(f"Changes made: {changed}. Failures: {failed}.")
        if pending:
            print(f"MTA-STS still waiting for its policy on: {', '.join(pending)}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
