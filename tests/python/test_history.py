import json
import os
import re
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from helper import NOW, SQUARE, Case, dcdata, epoch

import history


class Names(unittest.TestCase):
    def test_year_before_1970(self):
        self.assertEqual(history.year_of(epoch(1926, 6, 1) * 1000), 1926)
        self.assertIsNone(history.year_of(None))

    def test_clean_name(self):
        for raw, want in {"Thompson, D. D.": "D. D. Thompson", "Shannon & Luchs, Inc.": "Shannon & Luchs, Inc.", "Smith, Jr.": "Smith, Jr.",
                          "Unknown": None, "": None, None: None, " Harry  Wardman ": "Harry Wardman"}.items():
            self.assertEqual(history.clean_name(raw), want)

    def test_block_label(self):
        self.assertEqual(history.block_label("1234 9TH ST NW"), "1200 block of 9th St NW")
        self.assertEqual(history.block_label("7 UPSHUR ST NW"), "Unit block of Upshur St NW")
        self.assertIsNone(history.block_label("UPSHUR ST NW"))

    def test_cost(self):
        self.assertEqual((history.cost_of("$12,500"), history.cost_of(None), history.cost_of("n/a")), (12500, None, None))


class Weeks(unittest.TestCase):
    def test_the_week_runs_sunday_to_saturday(self):
        self.assertEqual(history.week_100_years_ago(NOW), (date(1926, 12, 19), date(1926, 12, 25)))
        self.assertEqual(history.week_100_years_ago(epoch(2026, 12, 19, 12)), (date(1926, 12, 19), date(1926, 12, 25)))

    def test_labels(self):
        self.assertEqual(history.week_label(date(1926, 12, 19), date(1926, 12, 25)), "December 19–25, 1926")
        self.assertEqual(history.week_label(date(1926, 11, 28), date(1926, 12, 4)), "November 28 – December 4, 1926")
        self.assertEqual(history.week_label(date(1926, 12, 26), date(1927, 1, 1)), "December 26, 1926 – January 1, 1927")


class Ocr(unittest.TestCase):
    def test_clean_and_legibility(self):
        self.assertEqual(history.clean("The build-\ning  __ stands"), "The building stands")
        self.assertEqual(history.legibility("The house on the corner was sold."), 1)
        self.assertLess(history.legibility("Tbe h0use xq zz co;rner w4s"), .3)

    def test_snippet_is_whole_sentences_and_mr_does_not_end_one(self):
        text = "Nothing here at all. Mr. Jones of Petworth opened a store on Georgia avenue. Another story follows."
        [(snip, score)] = history.snippets(text, "Petworth")
        self.assertEqual(snip, "Mr. Jones of Petworth opened a store on Georgia avenue.")
        self.assertGreater(score, .8)

    def test_screens(self):
        self.assertTrue(history.SCREEN.search(f"a {history.SCREEN_TERMS[0]} b"))
        self.assertTrue(history.LEGAL.search("recorded in Liber 5"))
        self.assertTrue(history.OWNER_NOTICE.search("J. Smith, owner, to erect two dwellings"))


def building(number, permit="5", builder="Wardman, Harry", year=1926, cost="$50,000"):
    return {"FULLADDRES": f"{number} UPSHUR ST NW", "Date": epoch(year, 5, 1) * 1000, "Architect": "A. Beers", "Builder": builder,
            "EstimatedCost": cost, "PermitNumber": permit}


class Buildings(Case):
    def test_summary_and_featured_block(self):
        rows = [building(1200 + i) for i in range(4)] + [building(1210, "6"), building(900, builder="Other"), building(800, year=1905)]
        self.patch_on(dcdata, "query_features", lambda *a: rows)
        got = history.build_buildings(SQUARE)
        self.assertEqual((got["records"], got["year_min"], got["year_max"]), (7, 1905, 1926))
        self.assertEqual(got["by_decade"], [{"decade": 1900, "count": 1}, {"decade": 1920, "count": 6}])
        self.assertEqual(got["featured_block"]["sentence"],
                         "In 1926, Harry Wardman built 5 buildings on the 1200 block of Upshur St NW under 2 permits, designed by A. Beers. "
                         "The largest permit covered 4 buildings at an estimated $50,000 in total.")

    def test_no_records(self):
        self.patch_on(dcdata, "query_features", lambda *a: [])
        got = history.build_buildings(SQUARE)
        self.assertIsNone(got["featured_block"])
        text = "\n".join(history.check({"generated_at": 1, "sources": 1, "buildings": got, "archive": {}}))
        self.assertIn("records is 0", text)

    def test_dropped_connection_is_retried(self):
        answers = [ConnectionResetError(), [building(1200)]]

        def query(*a):
            r = answers.pop(0)
            if isinstance(r, Exception):
                raise r
            return r
        self.patch_on(dcdata, "query_features", query)
        self.assertEqual(history.build_buildings(SQUARE)["records"], 1)


class Archive(Case):
    GOOD = "The new school in Petworth will open on Monday with a program of music."

    def setUp(self):
        super().setUp()
        self.patch_on(history, "ARCHIVE", {"petworth": {"terms": ["petworth"], "pattern": "Petworth", "local": "school"}})

    def test_picks_clean_clips_and_screens_the_rest(self):
        pages = {"1": f"The weather was fair. {self.GOOD}", "2": f"The Petworth homes are {history.SCREEN_TERMS[0]} and were sold there on Monday.",
                 "3": "The Petworth estate in Liber 5 and folio 6 was sold at the court house on Monday."}
        self.patch_on(history, "search", lambda *a: [{"id": f"http://www.loc.gov/r/?sp={k}", "date": "1926-12-20", "k": k} for k in pages])
        self.patch_on(history, "page_text", lambda r: pages[r["k"]])
        got = history.build_archive("petworth", NOW)
        self.assertEqual(got["clips"], [{"date": "1926-12-20", "page": 1, "text": self.GOOD, "url": "https://www.loc.gov/r/?sp=1"}])
        self.assertEqual(got["screened"], 1)

    def test_unreachable_library_is_not_called_a_quiet_week(self):
        self.patch_on(history, "search", mock.Mock(side_effect=TimeoutError()))
        self.assertIn("could not be reached", history.build_archive("petworth", NOW)["note"])
        self.patch_on(history, "search", lambda *a: [{"id": "x"}])
        self.patch_on(history, "page_text", mock.Mock(side_effect=TimeoutError()))
        self.assertIn("could not be reached", history.build_archive("petworth", NOW)["note"])
        self.patch_on(history, "search", lambda *a: [])
        self.assertIn("No usable mentions", history.build_archive("petworth", NOW)["note"])

    def test_cache_is_used_until_the_terms_change(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.patch_on(history, "ARCHIVE_CACHE", Path(tmp.name))
        self.assertIsNone(history.cached_archive("petworth", NOW))
        week = Path(tmp.name) / "1926-12-19"
        week.mkdir()
        (week / "petworth.json").write_text(json.dumps({"terms": ["petworth"]}), encoding="utf-8")
        self.assertIsNotNone(history.cached_archive("petworth", NOW))
        (week / "petworth.json").write_text(json.dumps({"terms": ["older"]}), encoding="utf-8")
        self.assertIsNone(history.cached_archive("petworth", NOW))

    def test_github_never_searches_live(self):
        """Dec 15-17, 2026: waiting out loc.gov's refusals ran the nightly job past its limit."""
        self.patch_on(history, "UNCACHED", [])
        self.patch_on(history, "search", mock.Mock(side_effect=AssertionError("searched")))
        with mock.patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}):
            got = history.uncached_archive("petworth", NOW)
        self.assertEqual((history.UNCACHED, got["clips"], got["terms"]), (["petworth"], [], ["petworth"]))
        self.assertIn("have not been fetched yet", got["note"])


class Configuration(unittest.TestCase):
    def test_every_search_pattern_compiles(self):
        for slug, cfg in history.ARCHIVE.items():
            for key in ("pattern", "local", "reject"):
                if cfg.get(key):
                    re.compile(cfg[key])
            self.assertTrue(cfg["terms"], slug)


if __name__ == "__main__":
    unittest.main()
