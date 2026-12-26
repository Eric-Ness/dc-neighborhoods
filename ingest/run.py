"""Nightly ingest: pull DC open data for each enabled neighborhood and write site JSON.

Usage:
    python ingest/run.py            # write site/src/data/<slug>.json
    python ingest/run.py --check    # same, then validate the output (used by CI and GATES.md)
    python ingest/run.py --only=georgetown,chevychase   # rebuild just those (others keep their snapshot)

Privacy rules are enforced here, at ingest, so nothing personal reaches the repo or the site:
- Permits keep an allowlist of fields; owner and applicant names are never requested.
- 311 addresses are coarsened to the hundred block; inspector names and free-text details are never requested.
- Crime is fetched only as server-side counts by offense, never as individual incidents.
"""

from __future__ import annotations

import importlib
import json
import re
import sys
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import dcdata  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "ingest" / "neighborhoods.json"
OUT_DIR = ROOT / "site" / "src" / "data"

DAY = 86400
PERMIT_DAYS = 30
SR_DAYS = 30

PERMITS_TITLE = "Building Permits in {year}"
SR_TITLE = "311 City Service Requests in {year}"
CRIME_TITLE = "Crime Incidents in {year}"
SMD_LAYER = "https://maps2.dcgis.dc.gov/dcgis/rest/services/DCGIS_DATA/Administrative_Other_Boundaries_WebMercator/MapServer/55"

PERMIT_FIELDS = [
    "PERMIT_ID", "ISSUE_DATE", "PERMIT_TYPE_NAME", "PERMIT_SUBTYPE_NAME", "PERMIT_CATEGORY_NAME",
    "FULL_ADDRESS", "DESC_OF_WORK", "ZONING", "LATITUDE", "LONGITUDE", "SMD",
]
SR_FIELDS = [
    "SERVICEREQUESTID", "SERVICECODEDESCRIPTION", "SERVICETYPECODEDESCRIPTION", "ORGANIZATIONACRONYM",
    "ADDDATE", "RESOLUTIONDATE", "SERVICEORDERSTATUS", "STREETADDRESS", "LATITUDE", "LONGITUDE",
]
# Fields that must never appear in output. tools/verify.mjs checks the written JSON against this list too.
FORBIDDEN_KEYS = {"OWNER_NAME", "OWNERNAME", "OWNNAME", "OWNER", "PERMIT_APPLICANT", "APPLICANT", "INSPECTORNAME", "DETAILS", "CCN"}

# Extra sections, one module each (see ingest/MODULES.md). Order is the order they run.
MODULES = ("homes", "streets", "history", "news", "events", "blocks", "transit")

# Neighborhoods built at once. DC's map servers take up to 17 s per page of results (Dec 2026), and one at a time
# the 40 sites ran past the workflow's 150-minute limit on Dec 15-17, 2026. Four keeps DC's load modest.
WORKERS = 4
# Modules that pace their requests to outside sites (robots.txt Crawl-delay, loc.gov, event calendars) assume one
# caller at a time, so each runs for one neighborhood at a time; the DC queries and other modules run in parallel.
ONE_AT_A_TIME = {name: threading.Lock() for name in ("history", "news", "events")}


def years_in(start: float, end: float) -> list[int]:
    return sorted({time.gmtime(start).tm_year, time.gmtime(end).tm_year})


def yearly_layers(title: str, start: float, end: float) -> list[str]:
    layers = []
    for year in years_in(start, end):
        url = dcdata.resolve_yearly_layer(title, year)
        if url:
            layers.append(url)
    if not layers:
        raise RuntimeError(f"no Open Data DC layer found for {title!r} in {years_in(start, end)}")
    return layers


def iso(ms: int | None) -> str | None:
    return None if ms is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ms / 1000))


# A house number in any form DC sends, then the street: "1234", "1234A", "1234 1/2", "1234-1236", "1234/1236",
# "3600 - 3649 BLOCK OF", "1200 BLOCK", with or without "REAR" in front. All of it is dropped but the hundred.
_NUMBER = r"\d+[A-Z]?(?:\s+1/2)?"
_HOUSE = re.compile(rf"^\s*(?:(?:REAR|OPP|NEAR|BEHIND)\s+)?(?=(\d+)){_NUMBER}(?:\s*[-/&]\s*{_NUMBER})*\s+(?:BLOCK\s+(?:OF\s+)?)?(.*)$", re.I)


def hundred_block(address: str | None) -> str | None:
    """'1234 UPSHUR STREET NW' -> '1200 block of UPSHUR STREET NW'."""
    if not address:
        return None
    m = _HOUSE.match(address)
    if not m or re.match(r"\s*\d+\s+1/2\s+ST(REET)?\b", address, re.I):  # "9 1/2 STREET NW AND ..." is a street name
        return address  # intersections and landmarks carry no house number
    base = int(m.group(1)) // 100 * 100
    # DC usage: numbers 1-99 are the "unit block".
    return f"{'Unit' if base == 0 else base} block of {m.group(2).strip()}"


def round_coord(value: float | None, places: int) -> float | None:
    return None if value is None else round(value, places)


# Seconds to wait before each new ask after an empty permit answer. DC's permit layer answers with no rows, not an
# error, for several minutes around 10:27-10:34 UTC (seen Nov 10, 16 and 20, 2026), most likely while DC reloads it;
# a 20-second retry landed inside that window every time. These waits span about 11 minutes and cost nothing on a
# night when the first answer has rows.
PERMIT_RETRY_WAITS = (60, 180, 420)

# Sites whose empty permit list was checked against DC's citywide count this run, so --check accepts the zero.
# A small site can really have none: Stadium Armory had 3 in the window on Nov 19, 2026.
CONFIRMED_NO_PERMITS: set[str] = set()
_citywide_permits: dict[float, int] = {}


def citywide_permits(start: float, now: float) -> int:
    """Permits DC has issued anywhere since start. Only a non-zero answer is cached, since zero may be the outage."""
    if start not in _citywide_permits:
        n = sum(dcdata.count_where(layer, dcdata.date_where("ISSUE_DATE", start)) for layer in yearly_layers(PERMITS_TITLE, start, now))
        if not n:
            return 0
        _citywide_permits[start] = n
    return _citywide_permits[start]


def fetch_permits(geom: dict, now: float) -> tuple[list[dict], bool]:
    """Returns the permits and whether an empty list was confirmed as real (DC has permits elsewhere)."""
    start = now - PERMIT_DAYS * DAY
    rows, confirmed_zero = [], False
    # An empty answer is either a quiet stretch or DC's reload, which answers "none" for every area. One citywide count
    # tells them apart: if DC has permits elsewhere, this area really has none; if not, wait and ask again, since an
    # unconfirmed empty list fails --check and holds back every site's update for the night.
    for wait in (0, *PERMIT_RETRY_WAITS):
        if wait:
            print(f"  permits came back empty citywide too; asking again in {wait} s", flush=True)
            time.sleep(wait)
        for layer in yearly_layers(PERMITS_TITLE, start, now):
            rows += dcdata.query_features(layer, geom, dcdata.date_where("ISSUE_DATE", start), PERMIT_FIELDS, "ISSUE_DATE DESC")
        if rows:
            break
        if (n := citywide_permits(start, now)) > 0:
            print(f"  no permits here in {PERMIT_DAYS} days; DC has {n} citywide, so the zero is real", flush=True)
            confirmed_zero = True
            break
    permits = []
    for r in rows:
        work = (r["DESC_OF_WORK"] or "").strip()
        if work.lower() in ("undefined", "null", "none", "n/a"):
            work = ""
        permits.append(_permit(r, work[:400]))
    permits.sort(key=lambda p: p["issued"] or "", reverse=True)
    return permits, confirmed_zero


def _permit(r: dict, work: str) -> dict:
    return {
        "id": r["PERMIT_ID"],
        "issued": iso(r["ISSUE_DATE"]),
        "group": permit_group(r["PERMIT_TYPE_NAME"], r["PERMIT_SUBTYPE_NAME"], work),
        "type": r["PERMIT_TYPE_NAME"],
        "subtype": r["PERMIT_SUBTYPE_NAME"],
        "address": (r["FULL_ADDRESS"] or "").replace(", WASHINGTON, DC", "").strip(),
        "work": work,
        "zoning": r["ZONING"],
        "lat": round_coord(r["LATITUDE"], 5),
        "lon": round_coord(r["LONGITUDE"], 5),
        "smd": r["SMD"],
    }


def fetch_311(geom: dict, now: float) -> dict:
    # Two windows so the page can show change versus the previous 30 days.
    start = now - 2 * SR_DAYS * DAY
    rows = []
    for layer in yearly_layers(SR_TITLE, start, now):
        rows += dcdata.query_features(layer, geom, dcdata.date_where("ADDDATE", start), SR_FIELDS)
    # DC's layer lists many requests twice (identical rows under two OBJECTIDs): count each request id once.
    rows = list({r["SERVICEREQUESTID"] or id(r): r for r in rows}.values())
    cutoff_ms = (now - SR_DAYS * DAY) * 1000
    current = [r for r in rows if (r["ADDDATE"] or 0) >= cutoff_ms]
    previous = [r for r in rows if (r["ADDDATE"] or 0) < cutoff_ms]
    cur_counts = Counter(r["SERVICECODEDESCRIPTION"] for r in current)
    prev_counts = Counter(r["SERVICECODEDESCRIPTION"] for r in previous)
    by_type = [
        {"type": t, "count": n, "previous": prev_counts.get(t, 0)}
        for t, n in cur_counts.most_common()
    ]
    newest = sorted(current, key=lambda r: r["ADDDATE"] or 0, reverse=True)
    recent = newest[:50]
    return {
        "total": len(current),
        "previous_total": len(previous),
        "by_type": by_type,
        "open": sum(1 for r in current if (r["SERVICEORDERSTATUS"] or "").upper() not in ("CLOSED", "CLOSE")),
        "recent": [
            {
                "type": r["SERVICECODEDESCRIPTION"],
                "agency": r["ORGANIZATIONACRONYM"],
                "added": iso(r["ADDDATE"]),
                "resolved": iso(r["RESOLUTIONDATE"]),
                "status": r["SERVICEORDERSTATUS"],
                "block": hundred_block(r["STREETADDRESS"]),
                # ~110 m precision: enough for a block-level map dot, not a front door.
                "lat": round_coord(r["LATITUDE"], 3),
                "lon": round_coord(r["LONGITUDE"], 3),
            }
            for r in recent
        ],
        "mapped": _mapped_311(newest),
    }


def _mapped_311(rows: list[dict]) -> dict:
    """Every request of the last 30 days for the Streets page map, grouped by hundred block: per request only
    its type (an index into `types`), the days it was opened and closed, and whether it is still open."""
    types: list[str] = []
    blocks: dict[tuple, dict] = {}
    for r in rows:
        lat, lon = round_coord(r["LATITUDE"], 3), round_coord(r["LONGITUDE"], 3)
        if lat is None or lon is None:
            continue
        t = r["SERVICECODEDESCRIPTION"] or "Other"
        if t not in types:
            types.append(t)
        block = hundred_block(r["STREETADDRESS"])
        b = blocks.setdefault((block, lat, lon), {"block": block, "lat": lat, "lon": lon, "r": []})
        is_open = (r["SERVICEORDERSTATUS"] or "").upper() not in ("CLOSED", "CLOSE")
        b["r"].append([types.index(t), (iso(r["ADDDATE"]) or "")[:10], (iso(r["RESOLUTIONDATE"]) or "")[:10] or None, 1 if is_open else 0])
    return {"types": types, "blocks": list(blocks.values())}


def fetch_crime_counts(geom: dict, now: float) -> dict:
    start = now - 2 * SR_DAYS * DAY
    mid = now - SR_DAYS * DAY
    current: Counter = Counter()
    previous: Counter = Counter()
    for layer in yearly_layers(CRIME_TITLE, start, now):
        current.update(dcdata.count_by(layer, geom, dcdata.date_where("REPORT_DAT", mid), "OFFENSE"))
        previous.update(dcdata.count_by(layer, geom, dcdata.date_where("REPORT_DAT", start, mid), "OFFENSE"))
    offenses = sorted(set(current) | set(previous), key=lambda o: -current.get(o, 0))
    return {
        "total": sum(current.values()),
        "previous_total": sum(previous.values()),
        "by_offense": [{"offense": o, "count": current.get(o, 0), "previous": previous.get(o, 0)} for o in offenses],
        "note": "Preliminary MPD counts by DC Code offense; not FBI NIBRS totals.",
    }


def ring_centroid(ring: list[list[float]]) -> tuple[float, float]:
    """Area-weighted centroid of one polygon ring (shoelace formula)."""
    area = cx = cy = 0.0
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        cross = x1 * y2 - x2 * y1
        area += cross
        cx += (x1 + x2) * cross
        cy += (y1 + y2) * cross
    if area == 0:
        return ring[0][0], ring[0][1]
    return cx / (3 * area), cy / (3 * area)


def point_in_rings(x: float, y: float, rings: list[list[list[float]]]) -> bool:
    """Even-odd ray casting across all rings, so holes are handled."""
    inside = False
    for ring in rings:
        for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def fetch_smds(geom: dict) -> list[dict]:
    """SMDs whose centroid lies inside the neighborhood. Plain 'intersects' also returns
    neighbors that merely share a border street, which would overstate who represents the area."""
    data = dcdata._request(
        f"{SMD_LAYER}/query",
        {
            "where": "1=1",
            "outFields": "SMD_ID,ANC_ID,REP_NAME,WEB_URL",
            "returnGeometry": "true",
            "outSR": 4326,
            "f": "json",
            "geometry": json.dumps(geom),
            "geometryType": "esriGeometryPolygon",
            "inSR": 4326,
            "spatialRel": "esriSpatialRelIntersects",
        },
        post=True,
    )
    smds = []
    for f in data.get("features", []):
        outer = max(f["geometry"]["rings"], key=len)
        if not point_in_rings(*ring_centroid(outer), geom["rings"]):
            continue
        smds.append(
            {
                "smd": f["attributes"]["SMD_ID"],
                "anc": f["attributes"]["ANC_ID"],
                # Elected commissioners are public officials; their names are public record.
                "commissioner": f["attributes"]["REP_NAME"],
                "url": f["attributes"]["WEB_URL"],
            }
        )
    return sorted(smds, key=lambda s: s["smd"])


def permit_group(permit_type: str | None, subtype: str | None, work: str) -> str:
    """Collapse DOB's type/subtype codes into the handful of groups a resident cares about."""
    t, s, w = (permit_type or "").upper(), (subtype or "").upper(), work.upper()
    if "RAZE" in s or "RAZE" in w or "DEMOLITION" in s:
        return "Demolition"
    if "NEW BUILDING" in s or "NEW CONSTRUCTION" in w:
        return "New construction"
    if "ADDITION" in s or "ADDITION" in w:
        return "Additions"
    if t == "CONSTRUCTION":
        return "Renovation & repair"
    if t == "SUPPLEMENTAL":
        return "Electrical, plumbing & mechanical"
    if t == "HOME OCCUPATION":
        return "Home businesses"
    if t in ("POST CARD", "POSTCARD"):
        return "Minor work"
    return "Other"


def build(hood: dict, config: dict, now: float) -> dict:
    geom = dcdata.hood_boundary(config, hood)
    boundary_source = hood.get("boundary_source", config["boundary_source"])
    permits, confirmed_zero = fetch_permits(geom, now)
    if confirmed_zero:
        CONFIRMED_NO_PERMITS.add(hood["slug"])
    sr = fetch_311(geom, now)
    crime = fetch_crime_counts(geom, now)
    smds = fetch_smds(geom)
    extra, module_errors = {}, {}
    for name in MODULES:
        # A broken feed must not take down the core page; it is recorded and fails --check instead.
        try:
            mod = importlib.import_module(name)
            with ONE_AT_A_TIME.get(name, nullcontext()):
                extra[name] = mod.build(geom, hood, now)
        except Exception as exc:  # noqa: BLE001 - any feed failure is reported, never fatal here
            module_errors[name] = f"{type(exc).__name__}: {exc}"
            print(f"  {hood['slug']}: module {name} failed: {module_errors[name]}", file=sys.stderr)
    return {
        "slug": hood["slug"],
        "name": hood["name"],
        "generated_at": iso(int(now * 1000)),
        "boundary": {"source": boundary_source, "rings": geom["rings"]},
        "windows": {"permits_days": PERMIT_DAYS, "requests_days": SR_DAYS},
        "permits": permits,
        "requests": sr,
        "crime": crime,
        "smds": smds,
        "sources": {
            "permits": "Open Data DC: Building Permits (DOB)",
            "requests": "Open Data DC: 311 City Service Requests (OUC)",
            "crime": "Open Data DC: Crime Incidents (MPD), counts only",
            "smds": "Open Data DC: Single Member Districts 2023",
            "license": "CC BY 4.0",
        },
        **extra,
        "module_errors": module_errors,
    }


def find_forbidden(obj, path="$") -> list[str]:
    hits = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.upper() in FORBIDDEN_KEYS:
                hits.append(f"{path}.{k}")
            hits += find_forbidden(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hits += find_forbidden(v, f"{path}[{i}]")
    return hits


def check(outputs: dict[str, dict]) -> list[str]:
    errors = []
    for slug, data in outputs.items():
        if not data["permits"] and slug not in CONFIRMED_NO_PERMITS:
            errors.append(f"{slug}: no permits, and DC's permit layer answered none citywide (likely its morning reload)")
        if data["requests"]["total"] <= 0:
            errors.append(f"{slug}: no 311 requests")
        if not data["smds"]:
            errors.append(f"{slug}: no SMDs")
        if len(data["boundary"]["rings"]) == 0:
            errors.append(f"{slug}: empty boundary")
        errors += [f"{slug}: forbidden field {h}" for h in find_forbidden(data)]
        for name in MODULES:
            if name not in data:
                errors.append(f"{slug}: {name} missing ({data['module_errors'].get(name, 'not built')})")
            else:
                errors += [f"{slug}: {name}: {e}" for e in importlib.import_module(name).check(data[name])]
        reread = json.loads((OUT_DIR / f"{slug}.json").read_text(encoding="utf-8"))
        if reread["generated_at"] != data["generated_at"]:
            errors.append(f"{slug}: written file does not match this run")
    return errors


def main() -> int:
    config = json.loads(CONFIG.read_text(encoding="utf-8"))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    now = time.time()
    outputs: dict[str, dict] = {}
    # --only a,b rebuilds just those neighborhoods (the others keep their last snapshot), e.g. after a boundary change.
    only = next((a.split("=", 1)[1].split(",") for a in sys.argv if a.startswith("--only=")), None)
    hoods = [h for h in config["neighborhoods"] if h["enabled"] and (not only or h["slug"] in only)]
    for name in MODULES:
        importlib.import_module(name)  # once, before the threads start

    def one(hood: dict) -> dict:
        started = time.time()
        data = build(hood, config, now)
        (OUT_DIR / f"{hood['slug']}.json").write_text(json.dumps(data, indent=1), encoding="utf-8")
        print(
            f"{hood['slug']}: {len(data['permits'])} permits, {data['requests']['total']} 311 requests, "
            f"{data['crime']['total']} crime reports, {len(data['smds'])} SMDs ({time.time() - started:.0f} s)",
            flush=True,
        )
        return data

    with ThreadPoolExecutor(WORKERS) as pool:
        for hood, data in zip(hoods, pool.map(one, hoods)):
            outputs[hood["slug"]] = data
    if uncached := sorted(importlib.import_module("history").UNCACHED):
        # "::warning::" shows on the run's summary page; the clips need ingest/prefetch_archive.py run from home.
        print(f"::warning::No archive_cache for this week's 1926 clips in {len(uncached)} neighborhoods "
              f"({', '.join(uncached[:5])}{', ...' if len(uncached) > 5 else ''}). Run ingest/prefetch_archive.py "
              "from a home connection and commit ingest/archive_cache.", flush=True)
    index = [
        {"slug": h["slug"], "name": h["name"], "hosts": h["hosts"], "redirect_hosts": h["redirect_hosts"]}
        for h in config["neighborhoods"]
        if h["enabled"]
    ]
    (OUT_DIR / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")

    if "--check" in sys.argv:
        errors = check(outputs)
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        print("ingest verified")
    return 0


if __name__ == "__main__":
    sys.exit(main())
