"""The commands themselves: the nightly run, the crime counts, the archive prefetch, the setup report, and each section on its own."""
import json
import unittest

from helper import IN_LAT, NOW, SQUARE, Case, dcdata, features

import blocks
import crime
import events
import history
import homes
import news
import prefetch_archive
import run
import setup_hood
import streets
import transit

SALES = {"median_12mo": 1, "count_12mo": 1, "median_prev_12mo": None, "count_prev_12mo": 0}
# The least each command's printed summary needs.
SECTIONS = {
    homes: {"house": SALES, "condo": SALES, "last_60d": {"median": None, "count": 0, "median_ppsf": None}, "above_assessment_12mo": {"n": 0, "of": 0}, "boundary_fit": {}},
    streets: {"curb": {"active_this_week": 1, "starting_next_7d": 0, "reserved_ft": 4000, "long_running_90d": 0, "freshness_note": "", "by_type": [{"type": "Moving", "count": 1}]},
              "trees": {"total": 1, "species": 1, "planted_5y": 0, "empty_boxes": 0, "inventory_date": ""},
              "service": [{"type": "Pothole", "median_days": 1, "city_median_days": 2, "closed_n": 3}]},
    history: {"buildings": {"records": 1, "year_min": 1900, "year_max": 1926, "by_decade": [], "featured_block": None}, "archive": {"week_label": "", "clips": []}},
    news: {"items": [{"published": "2026-12-20T", "source": "Paper", "title": "Café"}], "outlets": [{"name": "Paper", "state": "ok", "matched": 1}], "licenses": {"active": 1, "new": []}},
    events: {"today": "2026-12-21", "events": [{"date": "2026-12-22", "title": "Fête", "source": "S"}], "calendars": [{"name": "C", "state": "ok"}], "unscheduled": [{"title": "M", "schedule": "?"}]},
    blocks: {"items": [{"snow_emergency": True, "parking": [{"rpp": "4"}], "trash_day": "Tuesday"}], "basemap": {"streets": []}, "leaf_status": {}, "schools": {}, "lookup_errors": []},
    transit: {"stations": [{"name": "M", "lines": ["green"], "km_outside": 0}], "bus_stops": [], "bike_docks": []},
}


class OneSection(Case):
    def test_writes_the_section_and_fails_only_when_the_check_does(self):
        for module, section in SECTIONS.items():
            name = module.__name__
            with self.subTest(name):
                root = self.project(module)
                self.patch_on(module, "__file__", str(root / "ingest" / f"{name}.py"))  # homes writes beside itself
                self.patch_on(dcdata, "hood_boundary", lambda config, hood: SQUARE)
                self.patch_on(module, "build", lambda geom, hood, now, s=section: {**s, "built_for": hood["slug"]})
                self.patch_on(module, "check", lambda s: [])
                self.assertEqual(self.command(module, "anacostia"), 0)
                written = json.loads((root / "ingest" / "_out" / f"{name}-anacostia.json").read_text(encoding="utf-8"))
                self.assertEqual(written, {**section, "built_for": "anacostia"})
                self.patch_on(module, "check", lambda s: [f"{name} is wrong"])
                self.assertEqual(self.command(module, "anacostia"), 1)
                self.assertIn(f"{name} is wrong", self.printed())
                self.assertEqual(self.command(module, "atlantis"), 2)
                if module in (homes, streets, blocks, transit):  # the others default to Petworth
                    self.assertEqual(self.command(module), 2)


class Nightly(Case):
    def setUp(self):
        super().setUp()
        self.data = self.project() / "site" / "src" / "data"
        self.patch_on(run, "CONFIG", self.data.parents[2] / "ingest" / "neighborhoods.json")
        self.patch_on(run, "OUT_DIR", self.data)
        self.patch_on(run, "MODULES", ())
        self.patch_on(history, "UNCACHED", [])
        self.requests = 5
        self.patch_on(run, "build", lambda hood, config, now: {
            "slug": hood["slug"], "generated_at": now, "boundary": SQUARE, "permits": [{"id": 1}], "requests": {"total": self.requests},
            "crime": {"total": 1}, "smds": [{"smd": "4C01"}], "module_errors": {}})

    def files(self):
        return sorted(p.name for p in self.data.iterdir())

    def test_writes_every_live_neighborhood_and_the_list(self):
        self.assertEqual(self.command(run, "--check"), 0)
        self.assertEqual(self.files(), ["anacostia.json", "index.json", "petworth.json"])
        self.assertEqual([h["slug"] for h in json.loads((self.data / "index.json").read_text(encoding="utf-8"))], ["petworth", "anacostia"])
        self.assertIn("ingest verified", self.printed())
        self.assertNotIn("::warning::", self.printed())

    def test_only_rebuilds_the_named_ones_but_lists_them_all(self):
        self.assertEqual(self.command(run, "--only=anacostia"), 0)
        self.assertEqual(self.files(), ["anacostia.json", "index.json"])
        self.assertEqual(len(json.loads((self.data / "index.json").read_text(encoding="utf-8"))), 2)

    def test_a_failed_check_fails_the_run(self):
        self.requests = 0
        self.assertEqual(self.command(run, "--check"), 1)
        self.assertIn("anacostia: no 311 requests", self.printed())

    def test_a_lapsed_prefetch_is_reported(self):
        self.patch_on(history, "UNCACHED", list("fedcba"))
        self.command(run)
        self.assertIn("::warning::No archive_cache for this week's 1926 clips in 6 neighborhoods (a, b, c, d, e, ...)", self.printed())


class CrimeCounts(Case):
    def setUp(self):
        super().setUp()
        root = self.project()
        self.out = root / "crime" / "src" / "data" / "crime.json"
        self.patch_on(crime, "CONFIG", root / "ingest" / "neighborhoods.json")
        self.patch_on(crime, "OUT", self.out)
        self.patch_on(dcdata, "hood_boundary", lambda config, hood: SQUARE)
        self.patch_on(dcdata, "resolve_yearly_layer", lambda title, year: f"L{year}")
        self.patch("time.time", lambda: NOW)
        self.thefts = 900

        def answer(url, p):
            if p["groupByFieldsForStatistics"] == "OFFENSE":
                return features([{"OFFENSE": "THEFT", "N": 3}])
            return features([{"WARD": "1", "OFFENSE": "THEFT", "N": self.thefts}, {"WARD": "8", "OFFENSE": "ROBBERY", "N": 5},
                             {"WARD": None, "OFFENSE": None, "N": 2}, {"WARD": "Unknown", "OFFENSE": None, "N": 1}])
        self.dc(answer)

    def test_wards_add_up_and_only_counts_are_asked_for(self):
        self.assertEqual(self.command(crime, "--check"), 0)
        data = json.loads(self.out.read_text(encoding="utf-8"))
        self.assertEqual(data["dc"]["offenses"], {"ROBBERY": [5] * 24, "THEFT": [900] * 24, "UNKNOWN": [3] * 24})
        self.assertEqual(data["wards"][0], {"ward": "1", "offenses": {"THEFT": [900] * 24}})
        self.assertEqual(data["unknown_ward"], {"UNKNOWN": [3] * 24})
        self.assertEqual([(a["name"], a["offenses"]) for a in data["areas"]], [("Anacostia", {"THEFT": [3] * 24}), ("Petworth", {"THEFT": [3] * 24})])
        self.assertEqual((data["months"][0], data["months"][-1]), ("2024-12", "2026-11"))
        for url, p in self.calls:
            self.assertIn("outStatistics", p)  # never the records themselves
            self.assertNotIn("outFields", p)
            self.assertIn(f">= TIMESTAMP '{url[1:5]}-", p["where"])  # each month from its own year's layer

    def test_a_near_empty_answer_fails(self):
        self.thefts = 10
        self.assertEqual(self.command(crime, "--check"), 1)
        self.assertIn("DC 2026-11: only 18 reports", self.printed())
        self.assertEqual(self.command(crime), 0)

    def test_a_missing_year_stops_before_writing(self):
        self.patch_on(dcdata, "resolve_yearly_layer", lambda title, year: None if year == 2025 else "L")
        self.assertEqual(self.command(crime), 1)
        self.assertFalse(self.out.exists())
        self.assertIn("no crime layer for [2025]", self.printed())


class Prefetch(Case):
    def setUp(self):
        super().setUp()
        self.project(prefetch_archive)
        self.cache = self.patch_on(history, "ARCHIVE_CACHE", self.folder())
        self.patch_on(history, "ARCHIVE_BUDGET_S", 110)
        self.patch_on(history, "ARCHIVE", {"petworth": {"terms": ["petworth"]}})
        self.patch("time.time", lambda: NOW)
        self.note, self.built = "fine", 0

        def build(slug, t):
            self.built += 1
            return {"terms": ["petworth"], "clips": [], "note": self.note}
        self.patch_on(history, "build_archive", build)

    def weeks(self):
        return sorted(p.parent.name for p in self.cache.glob("*/petworth.json"))

    def test_fills_only_the_gaps(self):
        self.assertEqual(self.command(prefetch_archive, "--weeks", "2"), 0)
        self.assertEqual(self.weeks(), ["1926-12-19", "1926-12-26"])
        self.command(prefetch_archive, "--weeks=3")
        self.assertEqual((len(self.weeks()), self.built), (3, 3))

    def test_a_failed_search_is_not_saved(self):
        self.note = "The Library of Congress search could not be reached this run"
        self.assertEqual(self.command(prefetch_archive), 0)
        self.assertEqual((self.weeks(), self.built), ([], 6))
        self.assertIn("1926-12-19 petworth: loc.gov failed, not cached", self.printed())

    def test_only(self):
        self.command(prefetch_archive, "--only=anacostia")
        self.assertEqual(self.built, 0)


class SetupReport(Case):
    def report(self, slug="petworth", houses=900, condos=60, squares="1234"):
        self.project(setup_hood)
        other = {"rings": [[[0, 0], [0, 1], [1, 1], [0, 0]]]}
        self.patch_on(dcdata, "hood_boundary", lambda config, hood: SQUARE if hood["slug"] == "petworth" else other)
        self.patch_on(dcdata, "resolve_yearly_layer", lambda t, y: "https://itspe/0")

        def answer(url, p):
            if url.startswith(homes.ADDRESS_POINTS):
                here = json.loads(p["geometry"])["rings"] == SQUARE["rings"]
                return features([{"SQUARE": s, "N": 1} for s in (squares if here else squares[:3])] + [{"SQUARE": None, "N": 1}])
            if url.startswith(run.SMD_LAYER):
                if "geometry" in p:
                    return features([{"SMD_ID": "4C01", "ANC_ID": "4C"}, {"SMD_ID": "5A02", "ANC_ID": "5A"}])
                x = -77.02 if "4C01" in p["where"] else -76.9
                return {"features": [{"geometry": {"rings": [[[x, IN_LAT], [x, IN_LAT + .001], [x + .001, IN_LAT], [x, IN_LAT]]]}}]}
            if p["where"].startswith("SQUARE IN"):
                return features([{"NBHDNAME": n, "SUBNBHD": s, "USECODE": c, "N": k} for n, s, c, k in
                                 (("Petworth", "A", "011", houses), ("Petworth", "A", "016", condos), ("Edge", None, "011", 35), ("Noise", None, "011", 5))])
            return features([{"NBHDNAME": "x", "N": 1920}])
        self.dc(answer)
        return self.command(setup_hood, slug)

    def test_report(self):
        self.assertEqual(self.report(), 0)
        text = self.printed()
        self.assertIn("Petworth: 1 ring(s), 3.83 km²", text)
        self.assertIn("SMDs inside (centroid): 4C01  ->  ANCs ['4C']", text)
        self.assertIn('''"petworth": {"otr": [('Petworth', 'A')], "primary": "house"}''', text)  # Edge is 3.5% of homes, under the 5% line
        self.assertRegex(text, r"Petworth +A +900 +60 +96% +50%")
        self.assertIn("Edge", text)
        self.assertNotIn("Noise", text)
        self.assertRegex(text, r"Anacostia +3 \(75%\)")

    def test_condos_lead_at_three_to_one(self):
        self.report(houses=100, condos=420)  # and 40 houses in the smaller areas
        self.assertIn('"primary": "condo"', self.printed())

    def test_nothing_inside(self):
        self.assertEqual(self.report(squares=""), 0)
        self.assertIn("0 tax squares", self.printed())
        self.assertNotIn("Anacostia", self.printed())

    def test_wrong_use(self):
        self.assertEqual(self.report("atlantis"), 2)
        self.assertEqual(self.command(setup_hood), 2)


if __name__ == "__main__":
    unittest.main()
