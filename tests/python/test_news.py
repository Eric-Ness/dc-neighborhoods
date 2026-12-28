import io
import json
import re
import unittest
import urllib.error

from helper import NOW, SQUARE, Case, dcdata, ms

import news
from run import iso


class Robots(Case):
    def setUp(self):
        super().setUp()
        for store in (news._robots, news._delays, news._last_request, news._fetched):
            store.clear()

    def test_star_group_and_longest_rule_wins(self):
        rules = news.parse_robots("User-agent: *\nDisallow: /private\nAllow: /private/feed # ok\n\nUser-agent: other\nDisallow: /")
        self.assertTrue(news.robots_allows(rules, "/feed"))
        self.assertFalse(news.robots_allows(rules, "/private/x"))
        self.assertTrue(news.robots_allows(rules, "/private/feed/1"))

    def test_our_own_group_replaces_the_star_group(self):
        text = f"User-agent: *\nDisallow:\n\nUser-agent: {news.AGENT_TOKEN}\nDisallow: /"
        self.assertFalse(news.robots_allows(news.parse_robots(text), "/feed"))

    def test_wildcards_and_end_anchor(self):
        self.assertTrue(news._rule_matches("/*?paged=", "/feed/?paged=2"))
        self.assertTrue(news._rule_matches("/*.xml$", "/a.xml"))
        self.assertFalse(news._rule_matches("/*.xml$", "/a.xml?x"))
        self.assertFalse(news._rule_matches("/a.b", "/aXb"))

    def test_crawl_delay(self):
        text = f"User-agent: *\nCrawl-delay: 10\nDisallow: /x\nUser-agent: {news.AGENT_TOKEN}\nCrawl-delay: 3"
        self.assertEqual(news.parse_crawl_delay(text), 3)
        self.assertEqual(news.parse_crawl_delay("User-agent: *\nCrawl-delay: 10"), 10)
        self.assertEqual(news.parse_crawl_delay("User-agent: *\nCrawl-delay: soon"), 0)

    def serve(self, robots):
        self.asked = []

        def urlopen(req, timeout=None):
            self.asked.append(req.full_url)
            if req.full_url.endswith("/robots.txt"):
                if isinstance(robots, int):
                    raise urllib.error.HTTPError(req.full_url, robots, "", {}, None)
                return io.BytesIO(robots.encode())
            return io.BytesIO(b"body")
        self.patch("urllib.request.urlopen", urlopen)

    def test_a_refused_robots_file_means_stay_out_a_missing_one_does_not(self):
        for code, want in {401: False, 403: False, 404: True, 500: True}.items():
            news._robots.clear()
            self.serve(code)
            self.assertEqual(news.allowed("https://x.org/feed"), want, code)

    def test_the_query_string_counts(self):
        self.serve("User-agent: *\nDisallow: /*?s=")
        self.assertFalse(news.allowed("https://x.org/?s=petworth"))
        self.assertTrue(news.allowed("https://x.org/feed"))
        self.assertEqual(len(self.asked), 1)  # robots.txt is read once per site

    def test_fetch_keeps_the_crawl_delay_and_asks_once_per_url(self):
        self.serve("User-agent: *\nCrawl-delay: 10")
        self.patch("time.time", lambda: 1000.0)
        for url in ("https://x.org/1", "https://x.org/1", "https://x.org/2"):
            self.assertEqual(news.fetch(url), b"body")
        self.assertEqual(self.slept, [10])
        self.assertEqual(len(self.asked), 3)

    def test_fetch_gives_up_on_a_delay_too_long_to_wait(self):
        self.serve("User-agent: *\nCrawl-delay: 3000")
        self.patch("time.time", lambda: 1000.0)
        news.fetch("https://x.org/1")
        with self.assertRaises(news.CrawlDelayed):
            news.fetch("https://x.org/2")
        self.assertEqual(self.slept, [])

    def test_an_unreachable_robots_file_does_not_stop_us(self):
        self.patch("urllib.request.urlopen", lambda *a, **kw: (_ for _ in ()).throw(TimeoutError()))
        self.assertTrue(news.allowed("https://x.org/feed"))

    def test_lines_that_are_not_rules_are_skipped(self):
        self.assertEqual(news.parse_crawl_delay("hello\nUser-agent: *\nCrawl-delay: 4"), 4)


RSS = b"""<?xml version="1.0"?><rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><title>Petworth &amp; caf\xc3\xa9&nbsp;news</title><link>https://x.org/a?utm_source=rss&amp;id=1#top</link>
<pubDate>Sun, 20 Dec 2026 10:00:00 -0500</pubDate><description>&lt;p&gt;Short&lt;/p&gt;</description><category>Upshur</category>
<content:encoded>full body</content:encoded></item>
<item><title>No date</title><link>https://x.org/b</link></item></channel></rss>"""
ATOM = b"""<feed xmlns="http://www.w3.org/2005/Atom"><entry><title>T</title><link href="https://x.org/c"/>
<updated>2026-12-20T10:00:00Z</updated><summary>S</summary></entry></feed>"""
WP = (b'[{"title":{"rendered":"A &#8211; B"},"link":"https://x.org/d","date":"2026-12-20T10:00:00",'
      b'"excerpt":{"rendered":"<p>E</p>"},"content":{"rendered":"BODY"}},{"title":null,"link":null}]')


class Feeds(unittest.TestCase):
    def test_rss(self):
        [it] = news.parse_feed(RSS)
        self.assertEqual((it["title"], it["url"]), ("Petworth & café news", "https://x.org/a?id=1"))
        self.assertEqual(it["published"].isoformat(), "2026-12-20T10:00:00-05:00")
        self.assertIn("Short", it["text"])
        self.assertIn("Upshur", it["text"])
        self.assertNotIn("full body", it["text"])
        self.assertIn("full body", news.parse_feed(RSS, body=True)[0]["text"])

    def test_atom(self):
        self.assertEqual([i["url"] for i in news.parse_feed(ATOM)], ["https://x.org/c"])

    def test_wordpress_json(self):
        [it] = news.parse_feed(WP)
        self.assertEqual((it["title"], it["text"]), ("A – B", "A – B E "))
        self.assertIsNotNone(it["published"].tzinfo)
        self.assertIn("BODY", news.parse_feed(WP, body=True)[0]["text"])

    def test_bad_dates(self):
        for s in (None, "", "yesterday"):
            self.assertIsNone(news.parse_date(s))


class Headlines(Case):
    def build(self, feeds, prev=None, texts=None):
        self.patch_on(news, "FEEDS", {"petworth": feeds})
        self.patch_on(news, "TERMS", {"petworth": re.compile("petworth", re.I)})
        self.patch_on(news, "NOT_HERE", {})
        self.patch_on(news, "allowed", lambda url: "blocked" not in url)

        def fetch(url):
            if "down" in url:
                raise TimeoutError()
            return texts[url]
        self.patch_on(news, "fetch", fetch)
        return news.build_headlines("petworth", NOW, prev or {})

    @staticmethod
    def feed(*items):
        import datetime
        out = b""
        for title, url, day in items:
            when = datetime.datetime.fromtimestamp(ms(day) / 1000, datetime.timezone.utc).isoformat()
            out += f"<item><title>{title}</title><link>https://{url}</link><date>{when}</date></item>".encode()
        return b"<rss>" + out + b"</rss>"

    def test_only_matching_recent_stories_newest_first(self):
        items, status = self.build([("A", "a", "h", "match")], texts={"a": self.feed(
            ("Petworth old", "x/1", -200), ("Petworth one", "x/2", -3), ("Elsewhere", "x/3", -1), ("Petworth two", "x/4", -1), ("Petworth future", "x/5", 5))})
        self.assertEqual([i["title"] for i in items], ["Petworth two", "Petworth one"])
        self.assertEqual((status[0]["state"], status[0]["matched"]), ("ok", 2))

    def test_only_headline_and_link_are_kept(self):
        items, _ = self.build([("A", "a", "h", "all")], texts={"a": self.feed(("Any", "x/1", -1))})
        self.assertEqual(set(items[0]), {"title", "url", "source", "published", "first_seen"})

    def test_archive_is_merged_and_same_headline_counts_once(self):
        old = {"title": "Kept", "url": "https://x/9", "source": "A", "published": iso(ms(-50)), "first_seen": iso(ms(-50))}
        prev = {"items": [old, {**old, "url": "https://x/8", "title": "Gone", "published": iso(ms(-300))},
                          {**old, "url": "https://x/1", "title": "Petworth now", "first_seen": iso(ms(-2))}]}
        items, _ = self.build([("A", "a", "h", "match"), ("B", "b", "h", "match")], prev,
                              {"a": self.feed(("Petworth now", "x/1", -1)), "b": self.feed(("PETWORTH: now!", "y/1", -2))})
        self.assertEqual([i["title"] for i in items], ["Petworth now", "Kept"])
        self.assertEqual(items[0]["first_seen"], iso(ms(-2)))

    def test_one_outlet_down_or_blocked_does_not_stop_the_rest(self):
        items, status = self.build([("Down", "down", "h", "all"), ("No", "blocked", "h", "all"), ("Half", "a", "h", "all"), ("Half", "down2", "h", "all")],
                                   texts={"a": self.feed(("Story", "x/1", -1))})
        self.assertEqual(len(items), 1)
        self.assertEqual([s["state"] for s in status], ["error: TimeoutError", "skipped: robots.txt", "partial"])

    def test_an_outlet_whose_first_page_failed_is_partial(self):
        _, status = self.build([("Half", "down", "h", "all"), ("Half", "a", "h", "all")], texts={"a": self.feed(("Story", "x/1", -1))})
        self.assertEqual((status[0]["state"], status[0]["matched"]), ("partial", 1))

    def test_a_namesake_elsewhere_is_left_out_unless_the_story_is_local(self):
        self.patch_on(news, "TERMS", {})
        feeds = [("A", "a", "h", "match")]
        texts = {"a": self.feed(("Petworth House, England", "x/1", -1), ("Petworth House, England, and Upshur Street", "x/2", -2))}
        original = self.patch_on

        def patch_on(obj, name, new):
            return original(obj, name, {"petworth": (re.compile("England"), re.compile("Upshur"))} if name == "NOT_HERE" else new)
        self.patch_on = patch_on
        items, _ = self.build(feeds, texts=texts)
        self.assertEqual([i["url"] for i in items], ["https://x/2"])


def lic(number, name="Bar", address="1 A ST NW"):
    return {"LICENSE": number, "TRADE_NAME": name, "ADDRESS": address, "TYPE": "Restaurant", "STATUS": "Active", "CANCELLATION_DATE": None}


class Licenses(Case):
    def build(self, active, cancelled=(), old=None):
        self.wheres = []

        def query(layer, geom, where, fields, *a):
            self.wheres.append(where)
            self.assertNotIn("APPLICANT", fields)
            return list(active if layer == news.LICENSES else cancelled)
        self.patch_on(dcdata, "query_features", query)
        return news.build_licenses(SQUARE, NOW, {"licenses": old} if old else {})

    OLD = {"ids": ["ABRA-131000"], "tracked_since": iso(ms(-50)), "new": [], "cancelled": []}

    def test_status_matches_in_any_case(self):
        """Dec 21, 2026: DC changed ACTIVE to Active and every list came back empty."""
        self.build([lic("ABRA-131000")])
        self.assertEqual(self.wheres[0], "UPPER(STATUS) = 'ACTIVE'")

    def test_first_run_calls_nothing_new(self):
        got = self.build([lic("ABRA-131000")], [lic("ABRA-1", "Gone")])
        self.assertEqual((got["active"], got["new"], got["ids"]), (1, [], ["ABRA-131000"]))
        self.assertIsNone(got["cancelled"][0]["first_seen"])

    def test_new_license_but_not_an_old_place_coming_back(self):
        got = self.build([lic("ABRA-131000"), lic("ABRA-132000", "Fresh"), lic("ABRA-008946", "Trattoria Alberto")], old=self.OLD)
        self.assertEqual([n["trade_name"] for n in got["new"]], ["Fresh"])

    def test_openings_expire(self):
        def entry(n, day):
            return {"license": n, "trade_name": n, "address": "", "type": "", "first_seen": iso(ms(day))}
        old = {**self.OLD, "tracked_since": iso(ms(-300)), "new": [entry("ABRA-131500", -200), entry("ABRA-131600", -20)]}
        self.assertEqual([n["license"] for n in self.build([lic("ABRA-131000")], old=old)["new"]], ["ABRA-131600"])

    def test_is_opening(self):
        start = iso(ms(-50))
        self.assertFalse(news.is_opening({"license": "ABRA-131000", "first_seen": iso(ms(-49.5))}, start))  # list still filling in
        self.assertTrue(news.is_opening({"license": "ABRA-131000", "first_seen": iso(ms(-40))}, start))
        self.assertFalse(news.is_opening({"license": "none", "first_seen": iso(ms(-40))}, start))

    def test_a_relicensed_place_is_not_a_closing(self):
        got = self.build([lic("ABRA-131000", "Whole Foods Market", "5 B ST NW")],
                         [lic("ABRA-2", "WHOLE FOODS", "5 b st nw"), lic("ABRA-3", "Corner Market", "5 B ST NW")], old=self.OLD)
        self.assertEqual([(c["license"], c["first_seen"]) for c in got["cancelled"]], [("ABRA-3", iso(NOW * 1000))])


class Check(unittest.TestCase):
    GOOD = {"generated_at": "x", "sources": [], "outlets": [{"state": "ok"}, {"state": "error: X"}], "licenses": {"active": 3},
            "items": [{"title": "t", "url": "http://x", "source": "s", "published": "p"}]}

    def test_good_and_bad(self):
        self.assertEqual(news.check(self.GOOD), [])
        item = {**self.GOOD["items"][0], "body": "article text"}
        errors = "\n".join(news.check({**self.GOOD, "licenses": {"active": 0}, "items": [item], "outlets": [{"state": "error: X"}] * 3}))
        for want in ("no active liquor licenses", "extra fields", "only 0 of 3"):
            self.assertIn(want, errors)
        self.assertEqual(news.check({}), [f"news: missing {k}" for k in ("generated_at", "sources", "outlets", "items", "licenses")])


class Section(Case):
    def test_build_starts_from_last_nights_page(self):
        root = self.project(news)
        self.patch_on(news, "FEEDS", {"petworth": [("Paper", "u", "https://paper", "all")]})
        self.patch_on(news, "allowed", lambda url: False)
        self.patch_on(dcdata, "query_features", lambda layer, *a: [lic("ABRA-131000")] if layer == news.LICENSES else [])
        page = root / "site" / "src" / "data" / "petworth.json"
        old = {"title": "Kept", "url": "https://x/9", "source": "Paper", "published": iso(ms(-5)), "first_seen": iso(ms(-5))}
        for text, want in ((None, []), ("not json", []), (json.dumps({"news": {"items": [old]}}), ["Kept"])):
            if text:
                page.write_text(text, encoding="utf-8")
            got = news.build(SQUARE, {"slug": "petworth"}, NOW)
            self.assertEqual([i["title"] for i in got["items"]], want)
        self.assertEqual((got["outlets"][0]["state"], got["licenses"]["active"]), ("skipped: robots.txt", 1))
        self.assertIn({"name": "Paper", "url": "https://paper"}, got["sources"])

    def test_check_catches_a_story_without_a_link(self):
        self.assertIn("news: incomplete item None", news.check({**Check.GOOD, "items": [{"title": "t"}]}))


if __name__ == "__main__":
    unittest.main()
