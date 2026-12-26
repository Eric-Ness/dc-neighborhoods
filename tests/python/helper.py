"""Shared by every Python test: the ingest modules on the path, no network, no waiting, and a fake DC server."""
from __future__ import annotations

import calendar
import contextlib
import io
import sys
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
        out = io.StringIO()
        for redirect in (contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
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

    def dc(self, answer):
        """Answer every ArcGIS request with answer(url, params); the calls are kept in self.calls."""
        self.calls: list[tuple[str, dict]] = []

        def fake(url, params, post=False, retries=5, multipart=False):
            self.calls.append((url, params))
            return answer(url, params)
        self.patch_on(dcdata, "_request", fake)
