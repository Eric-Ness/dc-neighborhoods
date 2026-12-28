"""Shared by every Python test: the ingest modules on the path, no network, no waiting, and a fake DC server."""
from __future__ import annotations

import calendar
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "ingest"))

import dcdata  # noqa: E402

DAY = 86400


def epoch(y: int, m: int, d: int, h: int = 0, mi: int = 0) -> int:
    return calendar.timegm((y, m, d, h, mi, 0))


NOW = epoch(2026, 12, 21, 12)
SQUARE = {"rings": [[[-77.03, 38.93], [-77.03, 38.95], [-77.01, 38.95], [-77.01, 38.93], [-77.03, 38.93]]],
          "spatialReference": {"wkid": 4326}}
IN_LON, IN_LAT = -77.02, 38.94  # inside SQUARE


CONFIG = {"boundary_layer": "B", "boundary_source": "DC", "neighborhoods": [
    {"slug": slug, "name": name, "enabled": on, "hosts": [f"{slug}.org"], "redirect_hosts": [], "boundary_where": slug}
    for slug, name, on in (("petworth", "Petworth", True), ("anacostia", "Anacostia", True), ("notlive", "Not live", False))]}


def ms(day: float) -> int:
    """Epoch milliseconds, as ArcGIS sends dates, `day` days from NOW (negative is the past)."""
    return int((NOW + day * DAY) * 1000)


def features(rows: list[dict], **extra) -> dict:
    return {"features": [{"attributes": r} for r in rows], **extra}


class Case(unittest.TestCase):
    """Any real request fails the test; sleeps are recorded in self.slept instead of waited out."""

    def setUp(self):
        self.slept: list[float] = []
        self.patch("time.sleep", self.slept.append)
        self.patch("urllib.request.urlopen", mock.Mock(side_effect=AssertionError("a test tried to use the network")))
        dcdata._layer_cache.clear()
        self.screen = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="", write_through=True)
        for redirect in (contextlib.redirect_stdout(self.screen), contextlib.redirect_stderr(self.screen)):
            redirect.__enter__()
            self.addCleanup(redirect.__exit__, None, None, None)

    def patch(self, target, new):
        p = mock.patch(target, new)
        p.start()
        self.addCleanup(p.stop)
        return new

    def patch_on(self, obj, name, new):
        p = mock.patch.object(obj, name, new)
        p.start()
        self.addCleanup(p.stop)
        return new

    def printed(self) -> str:
        return self.screen.buffer.getvalue().decode("utf-8")

    def folder(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def project(self, *modules) -> Path:
        """A temporary project folder with CONFIG in it, which these modules then read from and write to."""
        root = self.folder()
        (root / "ingest").mkdir()
        (root / "site" / "src" / "data").mkdir(parents=True)
        (root / "ingest" / "neighborhoods.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        for m in modules:
            self.patch_on(m, "ROOT", root)
        return root

    def command(self, module, *args) -> int:
        """What `python ingest/<module>.py <args>` returns."""
        self.patch_on(sys, "argv", [module.__name__, *args])
        return module.main()

    def dc(self, answer):
        """Answer every ArcGIS request with answer(url, params); the calls are kept in self.calls."""
        self.calls: list[tuple[str, dict]] = []

        def fake(url, params, post=False, retries=5, multipart=False):
            self.calls.append((url, params))
            return answer(url, params)
        self.patch_on(dcdata, "_request", fake)
