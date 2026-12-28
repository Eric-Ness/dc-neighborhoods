"""homes, streets, blocks, transit and crime, each built whole against a fake DC server."""
import json
import unittest
from datetime import datetime, timedelta, timezone

from helper import IN_LAT, IN_LON, NOW, ROOT, SQUARE, Case, dcdata, epoch, features, ms

import blocks
import crime
import events
import history
import homes
import news
import streets
import transit

HOODS = [h for h in json.loads((ROOT / "ingest" / "neighborhoods.json").read_text(encoding="utf-8"))["neighborhoods"] if h["enabled"]]


def day(n):
    return (datetime.fromtimestamp(NOW, timezone.utc) + timedelta(days=n)).date().isoformat()


class Configuration(unittest.TestCase):
    def test_every_live_neighborhood_is_set_up_everywhere(self):
        for h in HOODS:
            for where, table in {"homes": homes.HOODS, "headlines": news.FEEDS, "terms": news.TERMS, "archive": history.ARCHIVE, "ancs": events.ANCS}.items():
                self.assertIn(h["slug"], table, where)

    def test_no_two_neighborhoods_share_a_slug_or_domain(self):
        slugs = [h["slug"] for h in HOODS]
        hosts = [x for h in HOODS for x in h["hosts"] + h["redirect_hosts"]]
        self.assertEqual((len(slugs), len(hosts)), (len(set(slugs)), len(set(hosts))))

    def test_calendars_exist(self):
        for slug, keys in events.CALENDARS.items():
            for key in keys:
                self.assertTrue(key == "tms" or key in events.TRIBE, f"{slug}: {key}")


class Homes(Case):
    def test_owner_fields_are_never_requested(self):
        for field in ("OWNERNAME", "ownername", "ADDRESS1"):
            with self.assertRaisesRegex(ValueError, "personal"):
                homes._fields(["SSL", field])

    def test_small_helpers(self):
        self.assertEqual(homes._address("1234  UPSHUR ST NW  WASHINGTON DC 20011", " 5 "), "1234 Upshur St NW #5")
        self.assertEqual(homes._address("9 9TH ST NW", None), "9 9th St NW")
        self.assertEqual(homes._area_where([("L'Enfant", None), ("Shaw", "A")]), "((NBHDNAME='L''Enfant') OR (NBHDNAME='Shaw' AND SUBNBHD='A'))")
        self.assertTrue(homes._in_area("Shaw", "A", [("Shaw", None)]))
        self.assertFalse(homes._in_area("Shaw", "B", [("Shaw", "A")]))
        self.assertEqual((homes._median([None, 1, 2, 9]), homes._median([])), (2, None))
        self.assertEqual((homes._day("2026-01-02T00"), homes._day(ms(0)), homes._day(None)), ("2026-01-02", "2026-12-21", None))

    def test_layer_address(self):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: "https://x/FeatureServer/")
        self.assertEqual(homes._layer("t", 2026), "https://x/FeatureServer/0")
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: None)
        with self.assertRaises(RuntimeError):
            homes._layer("t", 2026)

    def test_build(self):
        def sale(days, price, code="011", assessed=500_000, ssl="1"):
            return {"SSL": ssl, "PREMISEADD": f"{int(price / 1000)} UPSHUR ST NW", "UNITNUMBER": None, "USECODE": code,
                    "SALEPRICE": price, "SALEDATE": day(days), "NEWTOTAL": assessed}
        rows = [sale(5, 1_900_000), sale(-3, 600_000), sale(-4, 800_000, assessed=900_000, ssl="2"), sale(-5, 700_000), sale(-6, 400_000, "016"),
                sale(-364, 500_000), sale(-365, 300_000), sale(-366, 200_000), sale(-400, 450_000, "017")]
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: f"https://{t}/0")

        def answer(url, p):
            if homes.CAMA_RES_TITLE in url:
                return features([{"SSL": "1", "BLDG_NUM": 2, "GBA": 1, "BEDRM": 1}, {"SSL": "1", "BLDG_NUM": 1, "GBA": 1500, "BEDRM": 3}])
            if "groupByFieldsForStatistics" in p:
                return features([{"NBHDNAME": "Petworth", "SUBNBHD": "A", "N": 10, "SQUARE": "2900"}])
            return features(rows)
        self.dc(answer)
        got = homes.build(SQUARE, {"slug": "petworth", "name": "Petworth"}, NOW)
        # A year back is in the current window and the day before that in the previous one; next week's date is dropped.
        self.assertEqual((got["house"]["count_12mo"], got["house"]["count_prev_12mo"], got["condo"]["count_12mo"]), (5, 1, 1))
        self.assertEqual(got["house"]["median_12mo"], 600_000)
        self.assertEqual((got["last_60d"]["count"], got["last_60d"]["median"]), (3, 700_000))
        self.assertEqual(got["above_assessment_12mo"], {"n": 2, "of": 6})
        self.assertEqual((got["recent_sales"][0]["sqft"], got["recent_sales"][0]["beds"], got["recent_sales"][1]["sqft"]), (1500, 3, None))
        self.assertEqual((len(got["by_month"]), got["by_month"][-1]), (12, {"month": "2026-12", "median": 700_000, "count": 3}))
        self.assertIsNone(got["by_month"][0]["median"])  # too few sales for a median
        self.assertEqual(got["boundary_fit"]["area_share_inside"], 1)
        self.assertNotIn("OWNER", json.dumps([p.get("outFields", "") for _, p in self.calls]))
        self.assertEqual([e for e in homes.check(got) if "by_month" not in e], [])

    def test_check_catches_implausible_numbers(self):
        half = {"median_12mo": 5, "count_12mo": 0, "median_prev_12mo": None, "count_prev_12mo": 0}
        text = "\n".join(homes.check({"generated_at": 1, "sources": [{"name": "a", "url": "b"}], "area_note": "", "house": half, "condo": half,
                                      "last_60d": {"count": 0}, "above_assessment_12mo": {"n": 5, "of": 1}, "by_month": [], "by_month_basis": "",
                                      "recent_sales": [{"date": "2026-01-01", "OWNER": "x"}, {"date": "2026-02-01"}]}))
        for want in ("house.median_12mo implausible", "last_60d.count is zero", "inconsistent", "not newest first", "forbidden key"):
            self.assertIn(want, text)

    def test_long_lists_are_paged(self):
        self.dc(lambda u, p: features([{"SSL": str(p["resultOffset"])}], exceededTransferLimit=p["resultOffset"] < 2))
        self.assertEqual([r["SSL"] for r in homes._query("L", "1=1", ["SSL"])], ["0", "1", "2"])

    def test_boundary_fit_falls_back_to_the_last_measurement(self):
        root = self.project(homes)
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: f"https://{t}/0")
        self.dc(lambda u, p: features([]))
        hood = {"slug": "petworth", "name": "Petworth"}
        got = homes.build(SQUARE, hood, NOW)
        self.assertEqual(got["boundary_fit"], {})
        self.assertIn("could not be measured", got["area_note"])
        fit = {"squares": 9, "area_parcels": 1200, "area_share_inside": .9, "boundary_share_in_area": .8}
        (root / "site" / "src" / "data" / "petworth.json").write_text(json.dumps({"homes": {"boundary_fit": fit}}), encoding="utf-8")
        got = homes.build(SQUARE, hood, NOW)
        self.assertEqual(got["boundary_fit"], {**fit, "measured": "an earlier run"})
        self.assertIn("90% of the 1,200", got["area_note"])

    def test_a_neighborhood_without_a_tax_area_is_an_error(self):
        with self.assertRaisesRegex(KeyError, "add it to HOODS"):
            homes.build(SQUARE, {"slug": "elsewhere"}, NOW)

    def test_check_more(self):
        self.assertIn("missing by_month", homes.check({}))
        kind = {"median_12mo": 500_000, "count_12mo": 5, "median_prev_12mo": 500_000, "count_prev_12mo": 5}
        good = {"generated_at": 1, "sources": [{"name": "a", "url": "b"}], "area_note": "", "house": kind, "condo": kind,
                "last_60d": {"count": 1, "median": 500_000, "median_ppsf": 500}, "above_assessment_12mo": {"n": 1, "of": 2}, "by_month_basis": "",
                "by_month": [{"median": 500_000, "month": "m"}] * 12, "recent_sales": [{"date": "2026-01-01"}]}
        self.assertEqual(homes.check(good), [])
        for change, want in (({"sources": [{"name": "a"}]}, "sources incomplete"), ({"last_60d": {**good["last_60d"], "median_ppsf": 9}}, "median_ppsf implausible"),
                             ({"recent_sales": []}, "recent_sales is empty"), ({"recent_sales": good["recent_sales"] * (homes.RECENT_CAP + 1)}, "over cap")):
            self.assertIn(want, "\n".join(homes.check({**good, **change})))


class Streets(Case):
    def test_block_never_shows_a_house_number(self):
        for raw, want in {"OPP 4210 3RD STREET NW": "4200 block of 3rd Street NW", "4210 1/2 3RD ST NW, WASHINGTON, DC 20011": "4200 block of 3rd St NW",
                          "237/239 12th St SE": "200 block of 12th St SE", "5074-5080 Lowell St NW": "5000 block of Lowell St NW",
                          "1000 Block New Jersey Ave SE": "1000 block of New Jersey Ave SE", "1000 BLK K ST SE": "1000 block of K St SE",
                          "Lansburgh Park 1098 Delaware Ave SW": "1000 block of Delaware Ave SW", "Alley 3600 Block Camden St SE": "3600 block of Camden St SE",
                          "Benning Road NE And 19th Street NE": "Benning Road NE And 19th Street NE", "4210 3RD ST NW (rear)": "4200 block of 3rd St NW", None: "Location not listed"}.items():
            self.assertEqual(streets._block(raw), want)

    def test_hours_and_groups(self):
        self.assertEqual(streets._hours("7:00:00 AM", "18:30"), "7 am–6:30 pm")
        self.assertEqual((streets._hours("7:00", "7:00"), streets._hours(None, "7:00")), ("", ""))
        self.assertEqual((streets._clock("00:15"), streets._clock("12:00")), ("12:15 am", "12 pm"))
        self.assertEqual((streets._group("Moving Truck (large)"), streets._group(None)), ("Moving & storage", "Events & reserved parking"))

    def test_medians_across_two_years(self):
        a, b = [float(i) for i in range(21)], [float(i) + 10 for i in range(21)]
        self.assertEqual(streets._merged_median([(5, a)]), 10)
        self.assertAlmostEqual(streets._merged_median([(5, a), (5, b)]), 15, places=3)
        self.assertAlmostEqual(streets._merged_median([(5, a), (5, a)]), 10, places=3)
        self.assertEqual((streets._cdf(-1, a), streets._cdf(99, a), streets._cdf(5, a)), (0, 1, .25))

    def answer(self, url, p):
        if "Urban_Tree" in url:
            def tree(i, **kw):
                return {"OBJECTID": i, "CMMN_NM": "Red maple", "DBH": 10, "CONDITION": "Good", "TBOX_STAT": "Plant", "VICINITY": "4210 3RD ST NW",
                        "DATE_PLANT": None, "LAST_EDITED_DATE": ms(-2), **kw}
            return features([tree(1), tree(1), tree(2, CONDITION="Dead"), tree(3, TBOX_STAT="Open"), tree(4, CMMN_NM="Other (see notes)", DBH=30), tree(5, DBH=999)])
        if "occ" in url:
            if p.get("resultRecordCount") == 1:
                return features([{p["outFields"]: ms(-1)}])

            def curb(n, start, **kw):
                return {"TrackingNumber": n, "EventTypeDescription": "Moving Truck", "EffectiveDate": ms(start), "ExpirationDate": ms(start + 1),
                        "WorkLocationFullAddress": "4210 1/2 3RD ST NW", "CurbLaneLength": 40.0, "ParkingStartTime": "7:00", "ParkingEndTime": "19:00", **kw}
            return features([curb("a", 2), curb("a", 2), curb("b", -200, ExpirationDate=ms(3))])
        if "outStatistics" in p:
            return features([{"SERVICECODEDESCRIPTION": t, "N": 9, **{f"Q{i * 5}": float(i) for i in range(21)}} for t in "ABCD"])

        def closed(i, t, days, **kw):
            return {"SERVICEREQUESTID": i, "SERVICECODEDESCRIPTION": t, "ADDDATE": ms(-20), "RESOLUTIONDATE": ms(-20 + days), "LATITUDE": IN_LAT, "LONGITUDE": IN_LON, **kw}
        rows = [closed(f"{t}{i}", t, i) for t in "ABCD" for i in (1, 2, 6)]
        return features([*rows, rows[0], closed("far", "A", 9, LATITUDE=39.5), closed("none", "A", 9, LATITUDE=None)])

    def test_build(self):
        self.dc(self.answer)
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: "https://occ" if "Occupancy" in t else "https://sr" if y == 2026 else None)
        got = streets.build(SQUARE, {}, NOW)
        self.assertEqual({k: got["curb"][k] for k in ("active_this_week", "starting_next_7d", "reserved_ft", "long_running_90d")},
                         {"active_this_week": 2, "starting_next_7d": 1, "reserved_ft": 80, "long_running_90d": 1})
        self.assertEqual(got["curb"]["upcoming"][0]["block"], "4200 block of 3rd St NW")
        self.assertNotIn("stale", got["curb"]["freshness_note"])
        t = got["trees"]
        self.assertEqual((t["total"], t["dead"], t["empty_boxes"], t["species"], [b["dbh_in"] for b in t["biggest"]]), (3, 1, 1, 1, [30, 10]))
        self.assertEqual(got["service"][0], {"type": "A", "median_days": 2, "city_median_days": 10, "closed_n": 3})
        self.assertEqual(streets.check(got), [])
        got["curb"]["upcoming"][0]["block"] = "4210 3rd St NW"
        self.assertIn("house number", streets.check(got)[0])

    def test_check_on_nothing(self):
        text = "\n".join(streets.check({}))
        for want in ("missing generated_at", "active_this_week is zero", "trees.total is zero", "service has 0 rows"):
            self.assertIn(want, text)

    def test_missing_layers_are_errors(self):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: None)
        with self.assertRaisesRegex(RuntimeError, "layer not found"):
            streets._find_layer("t")
        with self.assertRaisesRegex(RuntimeError, "no 311 layer"):
            streets.build_service(SQUARE, NOW)

    def test_no_closed_requests(self):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: "https://sr" if y == 2026 else None)
        self.dc(lambda u, p: features([]))
        self.assertEqual(streets.build_service(SQUARE, NOW), ([], ["https://sr"]))

    def test_311_answers_are_paged(self):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: "https://sr" if y == 2026 else None)

        def answer(url, p):
            if "outStatistics" in p:
                return features([])
            i = p["resultOffset"]
            return features([{"SERVICEREQUESTID": str(i), "SERVICECODEDESCRIPTION": "A", "ADDDATE": ms(-9), "RESOLUTIONDATE": ms(-9 + i),
                              "LATITUDE": IN_LAT, "LONGITUDE": IN_LON}], exceededTransferLimit=i < 2)
        self.dc(answer)
        self.assertEqual(streets.build_service(SQUARE, NOW)[0], [{"type": "A", "median_days": 1, "city_median_days": None, "closed_n": 3}])

    def test_quantiles_inside_a_boundary(self):
        self.dc(lambda u, p: features([]))
        streets._quantile_stats("L", "1=1", SQUARE)
        self.assertIn("geometry", self.calls[0][1])

    def test_check_more(self):
        text = "\n".join(streets.check({"curb": {"upcoming": [{"block": "x"}] * (streets.UPCOMING_CAP + 1)}, "service": [{"type": "A", "median_days": -1}],
                                        "trees": {"list": [{"APPLICANT": 1, "OWNER": 1, "OWNERNAME": 1, "OWNER_NAME": 1}]}}))
        for want in ("over cap", "service A: bad median_days -1", "service A: bad city_median_days None", "forbidden key"):
            self.assertIn(want, text)


class Blocks(Case):
    def test_names(self):
        self.assertEqual(blocks.street_key("Upshur Street, NW"), "UPSHUR ST NW")
        self.assertEqual(blocks.nice("9TH ST NW/VARNUM ST NW"), "9th St NW / Varnum St NW")
        self.assertEqual(blocks._block_key("4300 - 4399 BLOCK OF GEORGIA AVENUE NW"), "4300-georgia-ave-nw")
        self.assertEqual(blocks._block_key("812 VARNUM ST NW"), "800-varnum-st-nw")
        self.assertIsNone(blocks._block_key(""))

    def test_geometry(self):
        self.assertEqual(blocks._mid([[0, 0], [0, 4], [4, 4]]), (0, 4))
        self.assertEqual(blocks._mid([[1, 2], [1, 2]]), (1, 2))
        self.assertEqual(blocks._simplify([[0, 0], [1, 0], [2, 0]]), [[0, 0], [2, 0]])
        self.assertEqual(blocks._simplify([[0, 0], [1, 1], [2, 0]]), [[0, 0], [1, 1], [2, 0]])

    def answer(self, url, p):
        zone = {"geometry": {"rings": SQUARE["rings"]}}
        if url.startswith(blocks.ROADWAY_BLOCKS):
            def road(low, lat=IN_LAT, **kw):
                a = {"ROUTENAME": "UPSHUR ST NW", "ADDRESS_RANGE_LOW": low, "FROMSTREET": "8TH ST NW", "TOSTREET": "9TH ST NW", "DCFUNCTIONALCLASS": 19, **kw}
                return {"attributes": a, "geometry": {"paths": [[[-77.021, lat], [-77.019, lat]]]}}
            return {"features": [road(800), road(850, FROMSTREET="9TH ST NW", TOSTREET="10TH ST NW", SNOWROUTE_DDOT="Y"), road(900, SPEEDLIMITS_IB=20, SPEEDLIMITS_OB=25),
                                 road(100, lat=39.5), road(None), {"attributes": {"ROUTENAME": None}}]}
        for layer, attrs in {blocks.TRASH: {"DAY_": "Tuesday"}, blocks.LEAF_ZONES: {"Route_Num": "4A"}, blocks.SCHOOL_ZONES["elementary"]: {"NAME": "Powell", "DCPS_ID": "dcps_300"}}.items():
            if url == f"{layer}/query":
                return {"features": [{"attributes": attrs, **zone}]}
        if url == f"{blocks.RECYCLING}/query":
            raise RuntimeError("down")
        if url == f"{blocks.LEAF_STREETS}/query":
            return features([{"BLOCKNAME": "800 UPSHUR ST NW", "QA_Streets": "Completed "}])
        if url == f"{blocks.LEAF_STATUS}/query":
            return features([{"Route_Num": "4A", "ResidentUp": "Second  pass"}])
        if url == f"{blocks.PARKING}/query":
            side = {"BLOCK_ADDRESS": "800 - 899 BLOCK OF UPSHUR STREET NW", "BLOCK_SIDE": "N", "RPP_ZONE": "4", "PTP_POLICY_DESC": None, "PARKING_SPACES": 9}
            return features([side, side])
        if url == f"{blocks.SCHOOLS}/query":
            return features([{"SCHOOL_ID": 300, "NAME": "Powell ES", "ADDRESS": "1350 Upshur St NW", "WEB_URL": "u", "GRADES": "PK-5"}])
        return {"features": []}

    def test_build(self):
        self.dc(self.answer)
        got = blocks.build(SQUARE, {}, NOW)
        self.assertEqual([b["key"] for b in got["items"]], ["800-upshur-st-nw", "900-upshur-st-nw"])
        b = got["items"][0]
        self.assertEqual((b["from"], b["to"], b["snow_emergency"]), ("8th St NW", "10th St NW", True))  # two segments joined
        self.assertEqual((b["trash_day"], b["recycling_day"], b["leaf_done"], b["schools"]), ("Tuesday", None, True, {"elementary": "dcps_300"}))
        self.assertEqual(b["parking"], [{"side": "N", "rpp": "4", "meter": None, "spaces": 9}])
        self.assertEqual(got["items"][1]["speed"], 25)
        self.assertEqual((got["leaf_status"], got["schools"]["dcps_300"]["name"]), ({"4A": "Second pass"}, "Powell ES"))
        self.assertEqual(got["lookup_errors"], ["recycling: RuntimeError: down"])  # one lookup down, the rest kept
        self.assertEqual(len(got["basemap"]["streets"]), 5)
        self.assertEqual(blocks.check(got), ["only 2 blocks"])

    def test_a_school_without_an_address_keeps_its_zone_name_and_lists_are_paged(self):
        def answer(url, p):
            if url == f"{blocks.SCHOOLS}/query":
                return features([])
            got = self.answer(url, p)
            if url.startswith(blocks.ROADWAY_BLOCKS):
                i = p["resultOffset"]
                return {"features": got["features"][i:i + 1], "exceededTransferLimit": i < 5}
            return got
        self.dc(answer)
        got = blocks.build(SQUARE, {}, NOW)
        self.assertEqual(len(got["items"]), 2)
        self.assertEqual(got["schools"]["dcps_300"], {"name": "Powell", "address": None, "url": None, "grades": None})

    def test_check(self):
        text = "\n".join(blocks.check({"items": [{"key": "Bad Key"}, {"key": "Bad Key"}]}))
        for want in ("missing basemap", "only 2 blocks", "duplicate block keys", "fewer streets", "bad key Bad Key"):
            self.assertIn(want, text)


class Transit(Case):
    def build(self, stops):
        def answer(url, p):
            if url.startswith(transit.METRO):
                return {"features": [{"attributes": {"NAME": n, "LINE": "green, yellow"}, "geometry": {"x": x, "y": IN_LAT}}
                                     for n, x in (("Near", -77.005), ("Inside", IN_LON), ("Far", -76.9))] + [{"attributes": {}}]}
            if url.startswith(transit.BUS):
                return features(stops)
            return features([{"STATION_ID": "d1", "NAME": "Dock", "CAPACITY": None, "LATITUDE": IN_LAT, "LONGITUDE": IN_LON}, {"STATION_ID": None}])
        self.dc(answer)
        return transit.build(SQUARE, {}, NOW)

    def test_build(self):
        stop = {"REG_ID": 1001, "BSTP_MSG_TEXT": "GEORGIA AV+UPSHUR ST", "BSTP_LAT": IN_LAT, "BSTP_LON": IN_LON}
        got = self.build([stop, {**stop, "REG_ID": 1002, "BSTP_LON": -77.0095}, {**stop, "REG_ID": 1003, "BSTP_LON": -76.99}, {**stop, "REG_ID": None}])
        self.assertEqual([(s["name"], s["lines"]) for s in got["stations"]], [("Inside", ["green", "yellow"])])
        self.assertEqual([s["id"] for s in got["bus_stops"]], ["1001"])
        self.assertEqual(got["bus_stops"][0]["name"], "GEORGIA AV & UPSHUR ST")
        self.assertEqual(got["bike_docks"][0]["capacity"], 0)
        self.assertEqual(transit.check(got), [])

    def test_stops_are_capped(self):
        got = self.build([{"REG_ID": i, "BSTP_MSG_TEXT": "S", "BSTP_LAT": IN_LAT, "BSTP_LON": IN_LON} for i in range(200)])
        self.assertLessEqual(len(got["bus_stops"]), transit.MAX_BUS)

    def test_check(self):
        self.assertEqual(transit.check({"bus_stops": [{"id": 1}, {"id": 1}]}), ["missing generated_at", "missing sources", "duplicate bus stop ids"])

    def test_check_without_stops(self):
        self.assertIn("no bus stops", transit.check({"generated_at": 1, "sources": 1}))


class Crime(Case):
    def test_last_24_whole_months(self):
        months = crime.month_bounds(NOW)
        self.assertEqual((len(months), months[0][0], months[-1][0]), (24, "2024-12", "2026-11"))
        self.assertEqual(months[-1][1:], (epoch(2026, 11, 1), epoch(2026, 12, 1)))
        self.assertTrue(all(a[2] == b[1] for a, b in zip(months, months[1:])))  # no gaps

    def test_series_fills_missing_months(self):
        self.assertEqual(crime.series([{"A": 1}, {"B": 2}]), {"A": [1, 0], "B": [0, 2]})

    def test_an_answer_without_features_is_an_error(self):
        self.dc(lambda u, p: {})
        with self.assertRaises(RuntimeError):
            crime.grouped("L", "1=1", "WARD")

    def data(self, n=1000):
        flat, none = {"THEFT": [n] * 24}, {}
        return {"months": [str(i) for i in range(24)], "dc": {"offenses": flat}, "unknown_ward": none, "wards": [{"ward": "1", "offenses": flat}],
                "areas": [{"slug": "petworth", "offenses": flat}]}

    def test_check(self):
        self.assertEqual(crime.check(self.data()), [])
        self.assertEqual(len(crime.check(self.data(5))), 24)
        bad = {**self.data(), "wards": [], "areas": [{"slug": "x", "offenses": {}, "BLOCK": "1200 block"}]}
        text = "\n".join(crime.check(bad))
        for want in ("wards do not add up", "x: no reports", "forbidden field BLOCK"):
            self.assertIn(want, text)


if __name__ == "__main__":
    unittest.main()
