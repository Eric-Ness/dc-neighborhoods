"""Check every domain live for the fixes Vendor Audit asks for, in one table.

For each domain: the security headers on the home page (HSTS, CSP, clickjacking), security.txt, whether the
registry has a DS record (DNSSEC), and for domains that receive mail, SPF -all, MTA-STS and TLS-RPT. Reads
public DNS (over HTTPS) and the sites themselves; no token needed. Run it after any change instead of a full
audit of every domain.

  python tools/security-scan.py              # every neighborhood domain plus the other projects' domains
  python tools/security-scan.py electiondata.dev talkingpoints.net
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "site" / "src" / "data" / "index.json"
# The other projects' domains: datasites (the .dev sites and votingdata.net), visualizedata.org/.net, talkingpoints.net.
OTHER = ["airdata.dev", "carbondata.dev", "climatedata.dev", "economicdata.dev", "electiondata.dev", "healthdata.dev",
         "housingdata.dev", "justicedata.dev", "satellitedata.dev", "visualizedata.dev", "waterdata.dev",
         "wildfiredata.dev", "votingdata.net", "visualizedata.org", "visualizedata.net", "talkingpoints.net"]


def dns(name: str, rtype: str) -> list[str]:
    url = f"https://cloudflare-dns.com/dns-query?{urllib.parse.urlencode({'name': name, 'type': rtype})}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"accept": "application/dns-json"}), timeout=20) as r:
            code = {"TXT": 16, "MX": 15, "DS": 43}[rtype]
            return [a["data"].strip('"') for a in json.load(r).get("Answer", []) if a["type"] == code]
    except Exception:
        return []


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url: str) -> tuple[int | str, dict]:
    opener = urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(urllib.request.Request(url, headers={"user-agent": "security-scan"}), timeout=20) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}
    except Exception:
        return "no answer", {}


def check(domain: str) -> dict:
    status, h = fetch(f"https://{domain}/")
    redirect = status in (301, 302, 307, 308)
    csp = h.get("content-security-policy", "")
    missing = [name for name, ok in (
        ("HSTS", "strict-transport-security" in h),
        ("CSP", bool(csp) or redirect),  # a redirect has no page to protect
        ("frame", "x-frame-options" in h or "frame-ancestors" in csp or redirect),
        ("nosniff", "x-content-type-options" in h),
    ) if not ok]
    sec, _ = fetch(f"https://{domain}/.well-known/security.txt")
    mx = dns(domain, "MX")
    mail = bool(mx) and mx != ["0 ."]
    todo = [f"headers: {', '.join(missing)}"] if missing and status != "no answer" else []
    if status == "no answer":
        todo.append("HTTPS doesn't answer")
    if sec not in (200, 301, 302, 307, 308) and status != "no answer":
        todo.append("security.txt")
    if not dns(domain, "DS"):
        todo.append("DS at registrar")
    if mail:
        spf = next((t for t in dns(domain, "TXT") if t.startswith("v=spf1")), "")
        if not spf.endswith("-all"):
            todo.append("SPF -all")
        if not dns(f"_mta-sts.{domain}", "TXT"):
            todo.append("MTA-STS")
        if not dns(f"_smtp._tls.{domain}", "TXT"):
            todo.append("TLS-RPT")
    return {"domain": domain, "status": status, "mail": mail, "todo": todo}


def main() -> int:
    ap = argparse.ArgumentParser(description="Check the domains live for the Vendor Audit fixes.")
    ap.add_argument("domains", nargs="*")
    args = ap.parse_args()
    domains = args.domains or sorted({h for x in json.loads(INDEX.read_text(encoding="utf-8")) for h in x["hosts"]}) + OTHER
    with cf.ThreadPoolExecutor(16) as ex:
        rows = list(ex.map(check, domains))
    for r in rows:
        print(f"{r['domain']:<24} {str(r['status']):<10} {'; '.join(r['todo']) or 'all fixed'}")
    left = sum(bool(r["todo"]) for r in rows)
    print(f"\n{len(rows) - left} of {len(rows)} domains have nothing left.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
