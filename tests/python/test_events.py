import datetime
import json
import unittest
from datetime import date

from helper import NOW, SQUARE, Case, dcdata, epoch

import events
import news

TODAY = date(2026, 12, 21)  # a Monday


class Dates(unittest.TestCase):
    def test_eastern_today_follows_daylight_saving(self):
        for args, want in {
            (2026, 12, 21, 4, 59): "2026-12-20", (2026, 12, 21, 5, 0): "2026-12-21",
            (2026, 7, 4, 3, 59): "2026-07-03", (2026, 7, 4, 4, 0): "2026-07-04",
            (2026, 3, 8, 4, 59): "2026-03-07", (2026, 3, 9, 4, 0): "2026-03-09",  # clocks change March 8
            (2026, 11, 1, 4, 0): "2026-11-01", (2026, 11, 2, 4, 59): "2026-11-01",  # and November 1
        }.items():
            self.assertEqual(events.eastern_today(epoch(*args)).isoformat(), want, args)

    def test_season(self):
        self.assertTrue(events.in_season(date(2026, 6, 1), "April", "November"))
        self.assertFalse(events.in_season(date(2026, 12, 1), "April", "November"))
        self.assertTrue(events.in_season(date(2026, 11, 30), "April", "November"))  # through the last day
        self.assertTrue(events.in_season(date(2027, 1, 5), "May", "March"))  # over the new year
        self.assertFalse(events.in_season(date(2027, 4, 5), "May", "March"))
        self.assertTrue(events.in_season(date(2026, 1, 1), "Year-round", None))
        self.assertTrue(events.in_season(date(2026, 5, 2), "20260502", "20261031"))
        self.assertIsNone(events.in_season(date(2026, 1, 1), "spring", None))

    def test_market_dates(self):
        def got(*a):
            r = events.market_dates(*a, TODAY)
            return r and [d.isoformat() for d in r]
        self.assertEqual(got("Saturdays", "Year Round", None), ["2026-12-26", "2027-01-02", "2027-01-09", "2027-01-16"])
        self.assertEqual(got("1st and 3rd Sunday", "Year Round", None), ["2027-01-03", "2027-01-17"])
        self.assertEqual(got("Last Thursday", "Year Round", None), ["2026-12-31"])
        self.assertEqual(got("Wed", "April", "December"), ["2026-12-23", "2026-12-30"])
        self.assertIsNone(got("Daily", "Year Round", None))
        self.assertIsNone(got("Sundays", None, None))  # no season: can't be dated


class Text(unittest.TestCase):
    def test_times(self):
        self.assertEqual(events.parse_tms_time("Dec 4, 7:00 PM"), "7 p.m.")
        self.assertEqual(events.parse_tms_time("Dec 4, 10:30 AM"), "10:30 a.m.")
        self.assertIsNone(events.parse_tms_time(None))
        self.assertEqual([events.tribe_time(f"2026-12-04 {t}:00") for t in ("00:00", "12:15", "19:00")], ["12 AM", "12:15 PM", "7 PM"])
        self.assertIsNone(events.tribe_time(""))

    def test_dc_venue(self):
        for v in ({"state": "D.C."}, {"city": "Washington"}, {"address": "7000 Piney Branch Rd NW"}):
            self.assertTrue(events.dc_venue(v))
        self.assertFalse(events.dc_venue({"state": "MD", "city": "Takoma Park", "address": "7000 Carroll Ave"}))

    def test_anc_meeting_titles(self):
        for title, want in {
            "January 13, 2027, ANC 4C Public Meeting": ("4C", False), "January 13, 2027 4d Special Public Meeting": ("4d", True),
            "January 13, 2027, ANC 3/4G In-Person Meeting": ("3/4G", False),
        }.items():
            m = events.OANC_TITLE.match(title)
            self.assertEqual((m.group(2), bool(m.group(3))), want)
        self.assertIsNone(events.OANC_TITLE.match("Holiday office hours"))


class Build(Case):
    def setUp(self):
        super().setUp()
        self.patch_on(news, "allowed", lambda url: True)
        self.patch_on(events, "previous", lambda slug: {})
        self.pages = {}

        def fetch(url):
            for part, body in self.pages.items():
                if part in url:
                    if isinstance(body, Exception):
                        raise body
                    return body
            raise TimeoutError()
        self.patch_on(news, "fetch", fetch)
        self.markets = [{"NAME": "Upshur Market", "ADDRESS": "800 Upshur St NW", "DAYS": "Saturdays", "TIMES": "9:00 AM - 1:00 PM",
                         "WEBSITE": "www.market.org", "STARTDATE": "Year Round", "ENDDATE": None}]
        self.patch_on(dcdata, "query_features", lambda *a: self.markets)

    def oanc(self, *titles):
        items = "".join(f"<item><title>{t}</title><link>https://oanc.dc.gov/{i}</link><pubDate>Mon, 21 Dec 2026 09:00:00 GMT</pubDate></item>"
                        for i, t in enumerate(titles))
        self.pages["oanc"] = f"<rss>{items}</rss>".encode()

    def build(self, slug="petworth"):
        return events.build(SQUARE, {"slug": slug}, NOW)

    def test_markets_and_meetings(self):
        self.oanc("January 13, 2027, ANC 4C Public Meeting", "January 13, 2027, ANC 1A Public Meeting", "December 2, 2026, ANC 4D Public Meeting")
        got = self.build()
        self.assertEqual([e["date"] for e in got["events"]], ["2026-12-26", "2027-01-02", "2027-01-09", "2027-01-13", "2027-01-16"])
        self.assertEqual(got["events"][0]["url"], "https://www.market.org")
        self.assertEqual(got["events"][3]["title"], "ANC 4C public meeting")
        self.assertEqual([m["anc"] for m in got["anc_meetings"]], ["ANC 4C", "ANC 4D"])
        self.assertEqual(events.check(got), [])

    def test_unreadable_schedule_is_listed_not_guessed(self):
        self.oanc()
        self.markets[0]["DAYS"] = "See website"
        got = self.build()
        self.assertEqual((got["events"], got["unscheduled"][0]["schedule"]), ([], "See website"))

    def test_past_meetings_are_remembered_for_a_while(self):
        def meeting(day):
            return {"anc": "ANC 4C", "date": day, "special": False, "title": "t", "url": f"https://oanc/{day}"}
        self.patch_on(events, "previous", lambda slug: {"anc_meetings": [meeting("2026-06-01"), meeting("2025-01-01")]})
        got = self.build()  # and the feed is down
        self.assertEqual([m["date"] for m in got["anc_meetings"]], ["2026-06-01"])
        self.assertEqual(got["calendars"][-1]["state"], "error: TimeoutError")
        self.assertEqual(events.check(got), [])

    def test_community_calendar_pages_and_filters(self):
        def event(title, day, **kw):
            return {"title": title, "start_date": f"{day} 19:00:00", "end_date": f"{day} 20:30:00", "url": "https://e", **kw}
        self.pages["page=2"] = json.dumps({"total_pages": 2, "events": [event("Choral &amp; organ concert", "2026-12-23", all_day=True)]}).encode()
        self.pages["nationalshrine"] = json.dumps({"total_pages": 2, "events": [
            event("Organ recital", "2026-12-22", venue={"venue": "Hall", "address": "400 Mich Ave NE"}), event("Daily Mass", "2026-12-22"),
            event("Late concert", "2027-03-01")]}).encode()
        rows, state = events.build_tribe("shrine", TODAY)
        self.assertEqual((state, [r["title"] for r in rows]), ("ok", ["Organ recital", "Choral & organ concert"]))
        self.assertEqual((rows[0]["time"], rows[0]["place"], rows[1]["time"]), ("7 PM to 8:30 PM", "Hall, 400 Mich Ave NE", None))

    def test_calendar_that_crosses_the_dc_line(self):
        def event(title, state):
            return {"title": title, "start_date": "2026-12-22 19:00:00", "venue": {"state": state}}
        self.pages["mainstreettakoma"] = json.dumps({"events": [event("In DC", "DC"), event("In Maryland", "MD")]}).encode()
        rows, _ = events.build_tribe("mainstreettakoma", TODAY)
        self.assertEqual([r["title"] for r in rows], ["In DC"])

    def test_tenleytown_main_street(self):
        row = {"title": "Lights", "start": "2026-12-22", "url": "https://e", "extendedProps": {"start": "Dec 22 6:00 PM", "end": "Dec 22 8:00 PM", "address": "Wisconsin Ave"}}
        self.pages["period=2026-12"] = json.dumps([row, {**row, "start": "2026-12-01"}, {"start": "bad"}]).encode()
        rows, state = events.build_tms(TODAY)
        self.assertEqual([(r["title"], r["time"]) for r in rows], [("Lights", "6 p.m. to 8 p.m.")])
        self.assertEqual((state, self.slept), ("error: TimeoutError", [events.TMS_DELAY]))  # January's page was down

    def test_anc_agendas_replace_the_office_notice_for_the_same_day(self):
        self.pages["anc3e.org"] = (b"<rss><item><title>January 14, 2027 Public Meeting Agenda</title><link>https://anc3e.org/a</link>"
                                   b"<pubDate>Mon, 21 Dec 2026 09:00:00 GMT</pubDate></item></rss>")
        self.oanc("January 14, 2027, ANC 3E Public Meeting")
        self.markets.clear()
        self.assertEqual([e["url"] for e in self.build("friendshipheights")["events"]], ["https://anc3e.org/a"])

    def test_robots_refusal_is_reported(self):
        self.patch_on(news, "allowed", lambda url: False)
        for got in (events.build_tribe("shrine", TODAY), events.build_tms(TODAY), events.build_anc("tenleytown", TODAY), events.build_oanc("petworth", TODAY, {})):
            self.assertEqual(got, ([], "skipped: robots.txt"))

    def test_check_catches_bad_events(self):
        self.oanc()
        got = self.build()
        got["events"][0]["date"] = "2027-09-01"
        got["events"][1]["note"] = "x"
        got["events"][2]["url"] = "none"
        got["calendars"][0]["state"] = "error"
        text = "\n".join(events.check(got))
        for want in ("outside the window", "extra fields", "incomplete", "farmers market list not read"):
            self.assertIn(want, text)

    def test_a_later_page_down_keeps_the_earlier_ones(self):
        def event(title, start):
            return {"title": title, "start_date": start}
        self.pages["page=2"] = TimeoutError()
        self.pages["brightwoodcommunity"] = json.dumps({"total_pages": 2, "events": [event("Meeting", "2026-12-22 19:00:00"), event("No date", "soon")]}).encode()
        rows, state = events.build_tribe("bca", TODAY)
        self.assertEqual((state, [r["title"] for r in rows]), ("ok", ["Meeting"]))
        self.assertEqual(self.slept, [10, 10])  # this site asks for ten seconds between requests

    def test_calendars_down_are_named_on_the_page(self):
        self.oanc()
        for slug, name in (("brightwood", "Brightwood Community Association"), ("tenleytown", "Tenleytown Main Street")):
            got = self.build(slug)
            self.assertIn((name, "error: TimeoutError"), [(c["name"], c["state"]) for c in got["calendars"]])
            self.assertEqual(events.check(got), [])

    def test_anc_agenda_feed(self):
        self.assertEqual(events.build_anc("friendshipheights", TODAY), ([], "error: TimeoutError"))
        item = "<item><title>{}</title><link>https://anc3e.org/{}</link><pubDate>Mon, 21 Dec 2026 09:00:00 GMT</pubDate></item>"
        self.pages["anc3e.org"] = f"<rss>{item.format('Snow news', 1)}{item.format('January 14, 2027 Meeting Agenda', 2)}</rss>".encode()
        self.assertEqual([e["url"] for e in events.build_anc("friendshipheights", TODAY)[0]], ["https://anc3e.org/2"])


class Previous(Case):
    def test_last_nights_page(self):
        root = self.project(events)
        self.assertEqual(events.previous("petworth"), {})
        (root / "site" / "src" / "data" / "petworth.json").write_text('{"events": {"today": "2026-12-20"}}', encoding="utf-8")
        self.assertEqual(events.previous("petworth"), {"today": "2026-12-20"})

    def test_check_names_what_is_missing(self):
        self.assertIn("events: missing calendars", events.check({}))


if __name__ == "__main__":
    unittest.main()
