import io
import json
import unittest
import urllib.error

from helper import SQUARE, Case, dcdata, epoch, features


class Request(Case):
    def serve(self, *answers):
        """Answer urlopen calls in order; an exception is raised, anything else is sent as JSON."""
        self.requests, queue = [], list(answers)

        def urlopen(req, timeout=None):
            self.requests.append(req)
            a = queue.pop(0)
            if isinstance(a, Exception):
                raise a
            return io.BytesIO(json.dumps(a).encode())
        self.patch("urllib.request.urlopen", urlopen)

    def test_get_and_post(self):
        self.serve({"ok": 1}, {"ok": 2})
        self.assertEqual(dcdata._request("https://x/q", {"a": "b c"}), {"ok": 1})
        self.assertEqual(self.requests[0].full_url, "https://x/q?a=b+c")
        self.assertEqual(dcdata._request("https://x/q", {"a": 1}, post=True), {"ok": 2})
        self.assertEqual(self.requests[1].data, b"a=1")

    def test_retries_with_growing_waits(self):
        self.serve(urllib.error.URLError("down"), ConnectionResetError(), {"error": {"code": 503}}, {"ok": 1})
        self.assertEqual(dcdata._request("https://x", {}), {"ok": 1})
        self.assertEqual(self.slept, [5, 10, 20])

    def test_gives_up_with_the_error(self):
        self.serve(*[{"error": {"code": 500, "message": "no"}}] * 5)
        with self.assertRaisesRegex(RuntimeError, "ArcGIS error"):
            dcdata._request("https://x", {})
        self.assertEqual(len(self.requests), 5)

    def test_refused_multipart_boundary_is_not_retried(self):
        self.serve({"error": {"code": 400}})
        with self.assertRaises(dcdata.BoundaryRefused):
            dcdata._request("https://x", {}, multipart=True)
        self.assertEqual(self.slept, [])


class Layers(Case):
    def test_exact_title_only_and_cached(self):
        self.dc(lambda u, p: {"features": [
            {"properties": {"title": "Building Permits in 2026 (archive)", "url": "wrong"}},
            {"properties": {"title": " building permits in 2026", "url": "right"}}]})
        for _ in range(2):
            self.assertEqual(dcdata.resolve_yearly_layer("Building Permits in {year}", 2026), "right")
        self.assertEqual(len(self.calls), 1)

    def test_missing_layer(self):
        self.dc(lambda u, p: {"features": []})
        self.assertIsNone(dcdata.resolve_yearly_layer("Building Permits in {year}", 2027))

    def test_boundary_needs_the_expected_number_of_parts(self):
        part = {"geometry": {"rings": [[[0, 0], [1, 1], [0, 0]]]}}
        self.dc(lambda u, p: {"features": [part, part]})
        self.assertEqual(len(dcdata.boundary("L", "x", parts=2)["rings"]), 2)
        with self.assertRaisesRegex(RuntimeError, "expected 1"):
            dcdata.boundary("L", "x")

    def test_hood_boundary_override(self):
        self.dc(lambda u, p: {"features": [{"geometry": {"rings": [[[0, 0]]]}}]})
        dcdata.hood_boundary({"boundary_layer": "default"}, {"boundary_where": "a"})
        dcdata.hood_boundary({"boundary_layer": "default"}, {"boundary_where": "a", "boundary_layer": "own"})
        self.assertEqual([u for u, _ in self.calls], ["default/query", "own/query"])


class Queries(Case):
    def test_pages_through_every_row(self):
        def answer(url, p):
            start = p["resultOffset"]
            rows = [{"n": i} for i in range(start, min(start + 2, 5))]
            return features(rows, exceededTransferLimit=start + 2 < 5)
        self.dc(answer)
        self.assertEqual([r["n"] for r in dcdata.query_features("L", SQUARE, "1=1", ["n"])], [0, 1, 2, 3, 4])
        self.assertEqual([p["resultOffset"] for _, p in self.calls], [0, 2, 4])

    def test_refused_boundary_is_asked_in_parts_without_duplicates(self):
        two = {**SQUARE, "rings": [[[0, 0], [1, 1]], [[2, 2], [3, 3]]]}

        def answer(url, p):
            rings = json.loads(p["geometry"])["rings"]
            if len(rings) > 1:
                raise dcdata.BoundaryRefused()
            return features([{"d": 5}, {"d": 9 if rings[0][0] == [0, 0] else 7}])
        self.dc(answer)
        self.assertEqual([r["d"] for r in dcdata.query_features("L", two, "1=1", ["d"], "d DESC")], [9, 7, 5])

    def test_refused_boundary_counts_are_added_up(self):
        two = {**SQUARE, "rings": [[[0, 0]], [[2, 2]]]}

        def answer(url, p):
            if len(json.loads(p["geometry"])["rings"]) > 1:
                raise dcdata.BoundaryRefused()
            return features([{"OFFENSE": "ROBBERY", "N": 2}])
        self.dc(answer)
        self.assertEqual(dcdata.count_by("L", two, "1=1", "OFFENSE"), {"ROBBERY": 4})
        self.assertEqual(json.loads(self.calls[0][1]["outStatistics"])[0]["statisticType"], "count")

    def test_count_where(self):
        self.dc(lambda u, p: {"count": 12} if p["where"] == "a" else {})
        self.assertEqual((dcdata.count_where("L", "a"), dcdata.count_where("L", "b")), (12, 0))

    def test_thin_keeps_rings_closed_and_under_the_limit(self):
        ring = [[i, i] for i in range(7000)] + [[0, 0]]
        out = dcdata._thin({"rings": [ring]})["rings"][0]
        self.assertLessEqual(len(out), dcdata.MAX_QUERY_VERTICES)
        self.assertEqual(out[0], out[-1])
        self.assertIs(dcdata._thin(SQUARE), SQUARE)

    def test_date_where(self):
        self.assertEqual(dcdata.date_where("D", epoch(2026, 1, 2), epoch(2026, 1, 3)),
                         "D >= TIMESTAMP '2026-01-02 00:00:00' AND D < TIMESTAMP '2026-01-03 00:00:00'")


if __name__ == "__main__":
    unittest.main()
