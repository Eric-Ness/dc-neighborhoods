import json
import tempfile
import types
import unittest
from pathlib import Path

import helper
from helper import IN_LAT, IN_LON, NOW, SQUARE, Case, dcdata, epoch, features, ms

import run


class HundredBlock(unittest.TestCase):
    """The privacy rule for 311: a block, never a house number."""

    def test_forms_dc_sends(self):
        for address, want in {
            "1234 UPSHUR STREET NW": "1200 block of UPSHUR STREET NW",
            "50 M STREET SE": "Unit block of M STREET SE",
            "3600 - 3649 BLOCK OF YUMA STREET NW": "3600 block of YUMA STREET NW",
            "1200 BLOCK OF K STREET NW": "1200 block of K STREET NW",
            "100 BLOCK 22ND STREET SE": "100 block of 22ND STREET SE",
            "1912 9 1/2 STREET NW": "1900 block of 9 1/2 STREET NW",
            "1234 A STREET NE": "1200 block of A STREET NE",
        }.items():
            self.assertEqual(run.hundred_block(address), want)

    def test_never_keeps_part_of_the_house_number(self):
        for address in ("3712 1/2 KANAWHA STREET NW", "3712A KANAWHA STREET NW", "3712-3714 KANAWHA STREET NW",
                        "3712 - 3714 KANAWHA STREET NW", "3712/3714 KANAWHA STREET NW", "3712 & 3714 KANAWHA STREET NW",
                        "REAR 3712 KANAWHA STREET NW"):
            self.assertEqual(run.hundred_block(address), "3700 block of KANAWHA STREET NW", address)

    def test_places_without_a_house_number_are_left_alone(self):
        for address in ("14TH STREET NW AND U STREET NW", "9 1/2 STREET NW AND W STREET NW", "MALCOLM X PARK"):
            self.assertEqual(run.hundred_block(address), address)
        self.assertIsNone(run.hundred_block(None))
        self.assertIsNone(run.hundred_block(""))


class Small(unittest.TestCase):
    def test_iso(self):
        self.assertEqual(run.iso(epoch(2026, 1, 2, 3, 4) * 1000), "2026-01-02T03:04:00Z")
        self.assertIsNone(run.iso(None))

    def test_years_in_spans_new_year(self):
        self.assertEqual(run.years_in(epoch(2026, 12, 20), epoch(2027, 1, 5)), [2026, 2027])

    def test_permit_group(self):
        for args, want in {
            ("CONSTRUCTION", "RAZE", ""): "Demolition",
            ("CONSTRUCTION", "ALTERATION", "raze the rear garage"): "Demolition",
            ("CONSTRUCTION", "NEW BUILDING", ""): "New construction",
            ("CONSTRUCTION", "", "two-story addition"): "Additions",
            ("CONSTRUCTION", None, "new kitchen"): "Renovation & repair",
            ("SUPPLEMENTAL", "ELECTRICAL", ""): "Electrical, plumbing & mechanical",
            ("HOME OCCUPATION", None, ""): "Home businesses",
            ("POSTCARD", None, ""): "Minor work",
            (None, None, ""): "Other",
        }.items():
            self.assertEqual(run.permit_group(*args), want, args)

    def test_centroid_and_point_in_rings(self):
        box = [[0, 0], [0, 4], [4, 4], [4, 0], [0, 0]]
        hole = [[1, 1], [1, 3], [3, 3], [3, 1], [1, 1]]
        self.assertEqual(run.ring_centroid(box), (2, 2))
        self.assertEqual(run.ring_centroid([[5, 6], [5, 6]]), (5, 6))  # no area
        self.assertTrue(run.point_in_rings(2, 2, [box]))
        self.assertFalse(run.point_in_rings(2, 2, [box, hole]))
        self.assertFalse(run.point_in_rings(9, 2, [box]))

    def test_find_forbidden_looks_everywhere(self):
        self.assertEqual(run.find_forbidden({"a": [{"Owner_Name": "x"}], "ok": {"ccn": 1}}), ["$.a[0].Owner_Name", "$.ok.ccn"])


def permit(**kw):
    return {"PERMIT_ID": "B1", "ISSUE_DATE": ms(-1), "PERMIT_TYPE_NAME": "CONSTRUCTION", "PERMIT_SUBTYPE_NAME": None,
            "FULL_ADDRESS": "1234 UPSHUR ST NW, WASHINGTON, DC 20011", "DESC_OF_WORK": " Kitchen ", "ZONING": "RF-1",
            "LATITUDE": 38.9412345, "LONGITUDE": -77.0212345, "SMD": "4C01", **kw}


class Permits(Case):
    def setUp(self):
        super().setUp()
        run._citywide_permits.clear()
        self.patch_on(dcdata, "resolve_yearly_layer", lambda title, year: f"L{year}")

    def test_shape(self):
        rows = [permit(PERMIT_ID="old", ISSUE_DATE=ms(-9), DESC_OF_WORK="undefined"), permit(DESC_OF_WORK="x" * 900)]
        self.patch_on(dcdata, "query_features", lambda *a: rows)
        got, confirmed = run.fetch_permits(SQUARE, NOW)
        self.assertEqual([p["id"] for p in got], ["B1", "old"])  # newest first
        self.assertEqual((got[0]["address"], got[0]["lat"], len(got[0]["work"]), got[1]["work"]),
                         ("1234 UPSHUR ST NW 20011", 38.94123, 400, ""))
        self.assertFalse(confirmed)
        self.assertEqual(self.slept, [])

    def test_no_permits_here_but_some_citywide_is_a_real_zero(self):
        self.patch_on(dcdata, "query_features", lambda *a: [])
        self.patch_on(dcdata, "count_where", lambda *a: 800)
        self.assertEqual(run.fetch_permits(SQUARE, NOW), ([], True))
        self.assertEqual(self.slept, [])

    def test_none_citywide_means_dc_is_reloading_so_wait(self):
        answers = [[], [], [permit()]]
        self.patch_on(dcdata, "query_features", lambda *a: answers.pop(0))
        self.patch_on(dcdata, "count_where", lambda *a: 0)
        got, confirmed = run.fetch_permits(SQUARE, NOW)
        self.assertEqual((len(got), confirmed, self.slept), (1, False, [60, 180]))

    def test_an_outage_that_never_ends_is_not_a_confirmed_zero(self):
        self.patch_on(dcdata, "query_features", lambda *a: [])
        self.patch_on(dcdata, "count_where", lambda *a: 0)
        self.assertEqual(run.fetch_permits(SQUARE, NOW), ([], False))

    def test_no_layer_at_all_is_an_error(self):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda *a: None)
        with self.assertRaisesRegex(RuntimeError, "no Open Data DC layer"):
            run.fetch_permits(SQUARE, NOW)


def request(id_, day, **kw):
    return {"SERVICEREQUESTID": id_, "SERVICECODEDESCRIPTION": "Pothole", "SERVICETYPECODEDESCRIPTION": "x",
            "ORGANIZATIONACRONYM": "DDOT", "ADDDATE": ms(day), "RESOLUTIONDATE": None, "SERVICEORDERSTATUS": "Open",
            "STREETADDRESS": "1234 1/2 UPSHUR STREET NW", "LATITUDE": 38.9412345, "LONGITUDE": -77.0212345, **kw}


class Requests311(Case):
    def fetch(self, rows):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda title, year: f"L{year}")
        self.patch_on(dcdata, "query_features", lambda *a: rows)
        return run.fetch_311(SQUARE, NOW)

    def test_windows_duplicates_and_open_count(self):
        got = self.fetch([request("a", -1), request("a", -1), request("b", -2, SERVICEORDERSTATUS="CLOSED", RESOLUTIONDATE=ms(-1)),
                          request("c", -40), request("d", -41, SERVICECODEDESCRIPTION="Trash")])
        self.assertEqual((got["total"], got["previous_total"], got["open"]), (2, 2, 1))
        self.assertEqual(got["by_type"], [{"type": "Pothole", "count": 2, "previous": 1}])
        self.assertEqual([r["status"] for r in got["recent"]], ["Open", "CLOSED"])

    def test_no_exact_place_is_published(self):
        got = self.fetch([request("a", -1)])
        self.assertNotIn("1234", json.dumps(got))
        self.assertNotIn("1/2", json.dumps(got))
        self.assertEqual((got["recent"][0]["lat"], got["recent"][0]["lon"]), (38.941, -77.021))

    def test_map_groups_by_block(self):
        got = self.fetch([request("a", -1), request("b", -2, SERVICECODEDESCRIPTION="Trash", SERVICEORDERSTATUS="Closed", RESOLUTIONDATE=ms(-1)),
                          request("c", -3, LATITUDE=None)])["mapped"]
        self.assertEqual(got["types"], ["Pothole", "Trash"])
        self.assertEqual(len(got["blocks"]), 1)
        self.assertEqual(got["blocks"][0]["r"], [[0, "2026-12-20", None, 1], [1, "2026-12-19", "2026-12-20", 0]])


class CrimeAndSmds(Case):
    def test_crime_is_counts_only(self):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda title, year: "L")
        self.patch_on(dcdata, "count_by", lambda layer, geom, where, field: {"THEFT": 1} if " AND " in where else {"THEFT": 2, "ROBBERY": 3})
        got = run.fetch_crime_counts(SQUARE, NOW)
        self.assertEqual((got["total"], got["previous_total"]), (5, 1))
        self.assertEqual(got["by_offense"][0], {"offense": "ROBBERY", "count": 3, "previous": 0})

    def test_smds_that_only_touch_the_edge_are_left_out(self):
        def smd(id_, x):
            ring = [[x, 38.935], [x, 38.945], [x + .004, 38.945], [x + .004, 38.935], [x, 38.935]]
            return {"attributes": {"SMD_ID": id_, "ANC_ID": "4C", "REP_NAME": "A", "WEB_URL": None}, "geometry": {"rings": [ring]}}
        self.dc(lambda u, p: {"features": [smd("4C02", -77.02), smd("4C01", -77.025), smd("9Z99", -77.011)]})
        self.assertEqual([s["smd"] for s in run.fetch_smds(SQUARE)], ["4C01", "4C02"])


class BuildAndCheck(Case):
    def build(self, **parts):
        self.patch_on(dcdata, "hood_boundary", lambda c, h: SQUARE)
        got = {"fetch_permits": ([{"id": 1}], False), "fetch_311": {"total": 5}, "fetch_crime_counts": {"total": 1},
               "fetch_smds": [{"smd": "4C01"}], **parts}
        for name, value in got.items():
            self.patch_on(run, name, lambda *a, v=value: v)
        good = types.SimpleNamespace(build=lambda *a: {"fine": True}, check=lambda s: [])
        bad = types.SimpleNamespace(build=lambda *a: 1 / 0, check=lambda s: [])
        self.patch_on(run, "MODULES", ("good", "bad"))
        self.patch("importlib.import_module", {"good": good, "bad": bad}.__getitem__)
        self.patch_on(run, "CONFIRMED_NO_PERMITS", set())
        return run.build({"slug": "petworth", "name": "Petworth"}, {"boundary_source": "DC"}, NOW)

    def check(self, data):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.patch_on(run, "OUT_DIR", Path(tmp.name))
        (Path(tmp.name) / "petworth.json").write_text(json.dumps(data), encoding="utf-8")
        return run.check({"petworth": data})

    def test_one_broken_section_does_not_sink_the_page_but_fails_check(self):
        data = self.build()
        self.assertEqual(data["good"], {"fine": True})
        self.assertNotIn("bad", data)
        errors = self.check(data)
        self.assertEqual(len(errors), 1)
        self.assertIn("bad missing (ZeroDivisionError", errors[0])

    def test_check_reports_empty_answers_and_personal_fields(self):
        data = self.build(fetch_permits=([], False), fetch_311={"total": 0}, fetch_smds=[{"OWNER": "x"}])
        text = "\n".join(self.check(data))
        for want in ("no permits", "no 311 requests", "forbidden field $.smds[0].OWNER"):
            self.assertIn(want, text)

    def test_a_confirmed_zero_passes(self):
        self.assertNotIn("no permits", "\n".join(self.check(self.build(fetch_permits=([], True)))))

    def test_check_reports_a_missing_boundary_or_a_file_from_another_run(self):
        data = self.build(fetch_smds=[])
        data["boundary"] = {"rings": []}
        self.check(data)
        text = "\n".join(run.check({"petworth": {**data, "generated_at": "later"}}))
        for want in ("no SMDs", "empty boundary", "does not match this run"):
            self.assertIn(want, text)


if __name__ == "__main__":
    unittest.main()
