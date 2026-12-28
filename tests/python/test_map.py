"""ingest/build_map.py. It needs shapely, which GitHub doesn't install, so without it a stand-in handles the boxes used here."""
import json
import sys
import types
import unittest
from unittest import mock

from helper import Case, dcdata


class Box:
    """Enough of a shapely polygon for upright boxes that are nested or apart."""

    def __init__(self, ring):
        self.exterior, self.interiors = types.SimpleNamespace(coords=[tuple(p) for p in ring]), []
        xs, ys = [p[0] for p in ring], [p[1] for p in ring]
        self.sides = min(xs), min(ys), max(xs), max(ys)
        self.area = (self.sides[2] - self.sides[0]) * (self.sides[3] - self.sides[1])
        self.centroid = types.SimpleNamespace(x=(self.sides[0] + self.sides[2]) / 2, y=(self.sides[1] + self.sides[3]) / 2)

    def buffer(self, *a, **kw):
        return self

    simplify = buffer

    def difference(self, other):
        def shared(a, b):
            return max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
        return types.SimpleNamespace(area=self.area - max(shared(self.sides, g.sides) for g in getattr(other, "geoms", [other])))


def stand_in():
    ops = types.SimpleNamespace(polylabel=lambda q, tolerance: q.centroid, unary_union=lambda qs: qs[0] if len(qs) == 1 else types.SimpleNamespace(geoms=qs))
    return {"shapely": types.SimpleNamespace(geometry=None, ops=ops), "shapely.geometry": types.SimpleNamespace(Polygon=Box), "shapely.ops": ops}


try:
    import shapely  # noqa: F401
    import build_map
except ImportError:
    with mock.patch.dict(sys.modules, stand_in()):
        import build_map


def box(w, s, e, n):
    return [[w, s], [w, n], [e, n], [e, s], [w, s]]


class Shapes(unittest.TestCase):
    def test_area_names(self):
        self.assertEqual(build_map.area_name("ADAMS MORGAN/16TH STREET"), "Adams Morgan / 16th Street")
        self.assertEqual(build_map.area_name("DC MEDICAL CENTER"), "DC Medical Center")

    def test_rdp_drops_only_what_nobody_can_see(self):
        self.assertEqual(build_map.rdp([(0, 0), (5, .1), (10, 0)], .7), [(0, 0), (10, 0)])
        self.assertEqual(build_map.rdp([(0, 0), (5, 4), (10, 0)], .7), [(0, 0), (5, 4), (10, 0)])
        self.assertEqual(build_map.rdp([(0, 0), (3, 4), (0, 0)], .7), [(0, 0), (3, 4), (0, 0)])  # ends where it starts
        self.assertEqual(build_map.rdp([(0, 0), (1, 1)], .7), [(0, 0), (1, 1)])


class Map(Case):
    def test_build(self):
        west, east, north = box(-77.04, 38.90, -77.02, 38.92), box(-77.02, 38.90, -77.00, 38.92), box(-77.04, 38.92, -77.00, 38.94)
        self.dc(lambda u, p: {"features": [{"attributes": {"DC_HPN_NAME": n}, "geometry": {"rings": [r]}}
                                          for n, r in (("PETWORTH", west), ("ADAMS MORGAN", east), ("BELLEVUE", north))]})
        data = self.patch_on(build_map, "DATA", self.folder())
        sites = {"small": ("Small", box(-77.035, 38.905, -77.03, 38.91)), "petworth": ("Petworth", west)}
        (data / "index.json").write_text(json.dumps([{"slug": s, "name": n, "hosts": [f"{s}.org"]} for s, (n, _) in sites.items()]), encoding="utf-8")
        for s, (_, ring) in sites.items():
            (data / f"{s}.json").write_text(json.dumps({"boundary": {"rings": [ring]}}), encoding="utf-8")
        build_map.main()
        got = json.loads((data / "map.json").read_text(encoding="utf-8"))
        self.assertEqual([s["slug"] for s in got["sites"]], ["petworth", "small"])  # the small one on top, so it can be clicked
        self.assertEqual(set(got["sites"][0]), {"slug", "name", "host", "d", "label"})
        areas = {a["name"]: a for a in got["areas"]}
        self.assertNotIn("label", areas["Petworth"])  # a site covers it
        self.assertNotIn("label", areas["Bellevue"])  # in NO_LABEL
        height = got["height"]
        self.assertEqual(got["width"], 1016)
        x, y = areas["Adams Morgan"]["label"]
        self.assertEqual((x, abs(y - (8 + (height - 16) * .75)) <= 1), (758, True))  # middle of the southeast quarter
        self.assertEqual(got["sites"][0]["label"][0], 258)
        points = [tuple(map(float, q.split(","))) for q in got["sites"][0]["d"][1:-1].split("L")]
        self.assertEqual({round(px) for px, _ in points}, {8, 508})  # drawn in the west half, north up
        self.assertEqual({abs(py - height + 8) < 1 or abs(py - height / 2) < 1 for _, py in points}, {True})


if __name__ == "__main__":
    unittest.main()
