"""Print the DS record each domain needs at its registrar, and whether the registry has it yet.

DNSSEC has two halves. Cloudflare signs the zone and publishes its key (DNSKEY), which
cloudflare-zone-security.py turns on. The registrar must then publish a DS record in the parent zone
(.org, .net, .dev) that vouches for that key. Until it does, resolvers can't validate the chain and audits
report "DNSKEY found but AD flag not set".

This reads each domain's public DNSKEY over DNS-over-HTTPS and works out its DS record (SHA-256,
digest type 2), so no token is needed. Paste each line's four values into the registrar's DNSSEC page:
Key tag, Algorithm (13 = ECDSA P-256 SHA-256), Digest type (2 = SHA-256), Digest.

  python tools/dnssec-ds.py                          # every neighborhood domain
  python tools/dnssec-ds.py electiondata.dev visualizedata.org
  python tools/dnssec-ds.py --missing                # only the domains still waiting for a DS record
"""

from __future__ import annotations

import argparse
import base64
import concurrent.futures as cf
import hashlib
import json
import struct
import sys
import urllib.parse
import urllib.request
from pathlib import Path

INDEX = Path(__file__).resolve().parent.parent / "site" / "src" / "data" / "index.json"
DOH = "https://cloudflare-dns.com/dns-query"


def query(name: str, rtype: str) -> dict:
    url = f"{DOH}?{urllib.parse.urlencode({'name': name, 'type': rtype, 'do': 1})}"
    req = urllib.request.Request(url, headers={"accept": "application/dns-json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)


def wire(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.lower().encode() for p in name.rstrip(".").split(".")) + b"\0"


def key_tag(rdata: bytes) -> int:  # RFC 4034 appendix B
    ac = sum(b if i & 1 else b << 8 for i, b in enumerate(rdata))
    return (ac + (ac >> 16)) & 0xFFFF


def ds_for(domain: str) -> dict:
    out = {"domain": domain, "ds": None, "at_registry": False, "validates": False, "error": None}
    try:
        keys = query(domain, "DNSKEY")
        for a in keys.get("Answer", []):
            if a["type"] != 48:
                continue
            flags, proto, alg, key = a["data"].split(" ", 3)
            if flags != "257":  # the key-signing key is the one the DS points at
                continue
            rdata = struct.pack("!HBB", 257, int(proto), int(alg)) + base64.b64decode(key.replace(" ", ""))
            out["ds"] = (key_tag(rdata), int(alg), 2, hashlib.sha256(wire(domain) + rdata).hexdigest().upper())
        parent = query(domain, "DS")
        out["at_registry"] = any(a["type"] == 43 for a in parent.get("Answer", []))
        out["validates"] = bool(keys.get("AD"))
    except Exception as e:  # network trouble for one domain shouldn't stop the rest
        out["error"] = str(e)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Show the DS record each domain needs at its registrar.")
    ap.add_argument("domains", nargs="*", help="domains to check (default: every neighborhood domain)")
    ap.add_argument("--missing", action="store_true", help="only list domains whose registry has no DS yet")
    args = ap.parse_args()
    domains = args.domains or sorted({h for x in json.loads(INDEX.read_text(encoding="utf-8")) for h in x["hosts"]})

    with cf.ThreadPoolExecutor(12) as ex:
        rows = list(ex.map(ds_for, domains))

    waiting = 0
    for r in rows:
        if r["error"]:
            print(f"{r['domain']:<26} could not check ({r['error']})")
            continue
        if not r["ds"]:
            print(f"{r['domain']:<26} no DNSSEC key published: turn DNSSEC on in Cloudflare first")
            continue
        state = "validates" if r["validates"] else ("DS published, not validating yet" if r["at_registry"] else "NEEDS DS")
        waiting += state == "NEEDS DS"
        if args.missing and state != "NEEDS DS":
            continue
        tag, alg, dtype, digest = r["ds"]
        print(f"{r['domain']:<26} {state:<10}  key tag {tag}  algorithm {alg}  digest type {dtype}  digest {digest}")
    print(f"\n{waiting} of {len(rows)} domains still need their DS record at the registrar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
