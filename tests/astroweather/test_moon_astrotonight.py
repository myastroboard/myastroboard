"""
Tests for moon_astrotonight.py (AstroTonightService).
Focuses on pure-logic _score, BestWindow dataclass, and mocked best_windows_all_modes.
"""

import datetime
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

import astronomy
import astropy.units as u
import numpy as np
import pytest
from astropy.time import Time

from astroweather import moon_astrotonight
from astroweather.moon_astrotonight import AstroTonightService, BestWindow


class TestAstroTonightScore:
    """Tests for AstroTonightService._score pure logic."""

    def setup_method(self):
        self.svc = AstroTonightService(45.5, -73.5, "America/Montreal")

    def test_score_6_plus_returns_100(self):
        assert self.svc._score(6) == 100
        assert self.svc._score(8) == 100

    def test_score_4_to_6_returns_85(self):
        assert self.svc._score(4) == 85
        assert self.svc._score(5.9) == 85

    def test_score_2_to_4_returns_65(self):
        assert self.svc._score(2) == 65
        assert self.svc._score(3.9) == 65

    def test_score_gt0_lt2_returns_40(self):
        assert self.svc._score(0.1) == 40
        assert self.svc._score(1.99) == 40

    def test_score_0_returns_10(self):
        assert self.svc._score(0) == 10

    def test_score_negative_returns_10(self):
        assert self.svc._score(-5) == 10


class TestBestWindowDataclass:
    """Tests for the BestWindow dataclass."""

    def test_creation(self):
        bw = BestWindow(
            start="2026-01-30 22:00",
            end="2026-01-31 04:00",
            duration_hours=6.0,
            moon_condition="strict",
            score=100,
        )
        assert bw.start == "2026-01-30 22:00"
        assert bw.duration_hours == 6.0
        assert bw.score == 100

    def test_not_found_window(self):
        bw = BestWindow(
            start="Not found",
            end="Not found",
            duration_hours=0,
            moon_condition="unfavorable",
            score=0,
        )
        assert bw.score == 0


class TestBestWindowsTonightMocked:
    """Tests for best_windows_all_modes with mocked astronomical calls."""

    def _make_service(self):
        return AstroTonightService(45.5, -73.5, "America/Montreal")

    def test_best_windows_returns_three_modes(self):
        svc = self._make_service()
        mock_result = {
            "strict": BestWindow("2026-06-04 23:00", "2026-06-05 03:00", 4.0, "strict", 85),
            "practical": BestWindow("2026-06-04 22:30", "2026-06-05 03:30", 5.0, "practical", 85),
            "illumination": BestWindow("Not found", "Not found", 0, "unfavorable", 0),
        }
        with patch.object(svc, "best_windows_all_modes", return_value=mock_result):
            result = svc.best_windows_all_modes()
        assert "strict" in result
        assert "practical" in result
        assert "illumination" in result

    def test_best_window_tonight_uses_strict_by_default(self):
        svc = self._make_service()
        mock_strict = BestWindow("2026-06-04 23:00", "2026-06-05 04:00", 5.0, "strict", 85)
        mock_result = {
            "strict": mock_strict,
            "practical": BestWindow("2026-06-04 23:00", "2026-06-05 04:00", 5.0, "practical", 85),
            "illumination": BestWindow("Not found", "Not found", 0, "unfavorable", 0),
        }
        with patch.object(svc, "best_windows_all_modes", return_value=mock_result):
            result = svc.best_window_tonight()
        assert result is mock_strict

    def test_best_window_tonight_with_explicit_mode(self):
        svc = self._make_service()
        mock_practical = BestWindow("2026-06-04 22:30", "2026-06-05 04:30", 6.0, "practical", 100)
        mock_result = {
            "strict": BestWindow("2026-06-04 23:00", "2026-06-05 04:00", 5.0, "strict", 85),
            "practical": mock_practical,
            "illumination": BestWindow("Not found", "Not found", 0, "unfavorable", 0),
        }
        with patch.object(svc, "best_windows_all_modes", return_value=mock_result):
            result = svc.best_window_tonight(mode="practical")
        assert result is mock_practical


class TestAstroTonightInit:
    """Tests for AstroTonightService initialization."""

    def test_init_stores_location(self):
        svc = AstroTonightService(51.5, -0.1, "Europe/London")
        assert svc.latitude == 51.5
        assert svc.longitude == -0.1
        assert svc.timezone.key == "Europe/London"


class TestBestWindowsAllModesReal:
    """Tests for best_windows_all_modes using real astropy computation."""

    def test_returns_dict_with_three_mode_keys(self):
        """Call the actual implementation to exercise it."""
        svc = AstroTonightService(45.5, -73.5, "America/Montreal")
        result = svc.best_windows_all_modes()
        assert isinstance(result, dict)
        for mode in ("strict", "practical", "illumination"):
            assert mode in result

    def test_each_window_is_bestwindow_instance(self):
        svc = AstroTonightService(45.5, -73.5, "America/Montreal")
        result = svc.best_windows_all_modes()
        for window in result.values():
            assert isinstance(window, BestWindow)

    def test_duration_is_non_negative(self):
        svc = AstroTonightService(45.5, -73.5, "America/Montreal")
        result = svc.best_windows_all_modes()
        for window in result.values():
            assert window.duration_hours >= 0.0

    def test_score_is_valid(self):
        svc = AstroTonightService(45.5, -73.5, "America/Montreal")
        result = svc.best_windows_all_modes()
        valid_scores = {0, 10, 40, 65, 85, 100}
        for window in result.values():
            assert window.score in valid_scores


PARIS = ZoneInfo("Europe/Paris")


def _freeze(monkeypatch, moment):
    """``datetime.datetime.now()`` of the service returns this moment."""

    class _Frozen(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz)

    # The name used by the service only: astropy reads the clock of the datetime module too
    clock = SimpleNamespace(datetime=_Frozen, date=datetime.date, timedelta=datetime.timedelta, UTC=datetime.UTC)
    monkeypatch.setattr(moon_astrotonight, "datetime", clock)


def _grid_of(sun_alts, moon_alts, illumination=50.0):
    """A night grid (noon to noon, one sample every 5 minutes) with these altitudes."""
    start = Time("2026-12-21T11:00:00", scale="utc")
    return {
        "time": start + np.arange(len(sun_alts)) * 5 * u.min,
        "sun_alt_deg": sun_alts,
        "moon_alt_deg": moon_alts,
        "moon_illumination_pct": illumination,
    }


class TestWholeNight:
    """The window covers the astronomical night, which lasts past 18:00 - 06:00 in winter."""

    @pytest.mark.parametrize(
        ("moment", "night"),
        [
            (datetime.datetime(2026, 12, 10, 15, 0, tzinfo=PARIS), datetime.date(2026, 12, 10)),
            (datetime.datetime(2026, 12, 10, 23, 0, tzinfo=PARIS), datetime.date(2026, 12, 10)),
            (datetime.datetime(2026, 12, 11, 2, 0, tzinfo=PARIS), datetime.date(2026, 12, 10)),
            # Still dark at 06:20 in December: the night in progress, not the next one
            (datetime.datetime(2026, 12, 11, 6, 20, tzinfo=PARIS), datetime.date(2026, 12, 10)),
            (datetime.datetime(2026, 12, 11, 9, 0, tzinfo=PARIS), datetime.date(2026, 12, 11)),
        ],
    )
    def test_new_moon_window_runs_from_dusk_to_dawn(self, monkeypatch, moment, night):
        """Checked against an independent ephemeris (Astronomy Engine): the Moon is new on 2026-12-09."""
        observer = astronomy.Observer(48.85, 2.35, 0)
        noon = astronomy.Time.Make(night.year, night.month, night.day, 11, 0, 0)
        dusk = astronomy.SearchAltitude(astronomy.Body.Sun, observer, astronomy.Direction.Set, noon, 1, -18.0)
        assert dusk is not None
        dawn = astronomy.SearchAltitude(astronomy.Body.Sun, observer, astronomy.Direction.Rise, dusk, 1, -18.0)
        assert dawn is not None
        _freeze(monkeypatch, moment)

        window = AstroTonightService(48.85, 2.35, "Europe/Paris").best_windows_all_modes()["illumination"]

        for shown, exact in ((window.start, dusk), (window.end, dawn)):
            local = datetime.datetime.strptime(shown, "%Y-%m-%d %H:%M").replace(tzinfo=PARIS)
            expected = exact.Utc().replace(tzinfo=datetime.UTC)
            assert abs((local - expected).total_seconds()) <= 6 * 60
        assert window.score == 100

    def test_no_window_where_the_night_never_gets_dark(self, monkeypatch):
        _freeze(monkeypatch, datetime.datetime(2026, 6, 21, 2, 0, tzinfo=ZoneInfo("Europe/Stockholm")))
        windows = AstroTonightService(59.33, 18.07, "Europe/Stockholm").best_windows_all_modes()
        assert {window.start for window in windows.values()} == {"Not found"}
        assert {window.score for window in windows.values()} == {0}


class TestLongestWindow:
    """Which run of usable samples is kept."""

    def _windows(self, monkeypatch, sun_alts, moon_alts, illumination=50.0):
        _freeze(monkeypatch, datetime.datetime(2026, 12, 21, 20, 0, tzinfo=PARIS))
        monkeypatch.setattr(
            moon_astrotonight,
            "night_body_altitude_grid",
            lambda *_args, **_kw: _grid_of(sun_alts, moon_alts, illumination),
        )
        return AstroTonightService(48.85, 2.35, "Europe/Paris").best_windows_all_modes()

    def test_the_longest_run_wins_wherever_it_is(self, monkeypatch):
        sun_alts = np.full(289, 5.0)
        sun_alts[20:40] = -20.0
        sun_alts[60:110] = -20.0
        sun_alts[150:170] = -20.0
        window = self._windows(monkeypatch, sun_alts, np.full(289, -5.0))["strict"]
        assert window.duration_hours == pytest.approx(50 * 5 / 60, abs=0.01)
        assert window.start == "2026-12-21 17:00"
        assert window.end == "2026-12-21 21:10"

    def test_a_run_that_lasts_to_the_end_is_closed(self, monkeypatch):
        window = self._windows(monkeypatch, np.full(289, -20.0), np.full(289, -5.0))["strict"]
        assert window.end == "2026-12-22 12:00"

    def test_each_mode_has_its_own_moon_rule(self, monkeypatch):
        """Down for strict, below 5 degrees for practical, faint for illumination."""
        sun_alts = np.full(289, -20.0)
        moon_alts = np.full(289, 40.0)
        moon_alts[:12] = -1.0
        moon_alts[12:36] = 3.0
        bright = self._windows(monkeypatch, sun_alts, moon_alts)
        assert bright["strict"].duration_hours == 1.0
        assert bright["practical"].duration_hours == 3.0
        assert bright["illumination"].start == "Not found"
        faint = self._windows(monkeypatch, sun_alts, moon_alts, illumination=14.9)
        assert faint["illumination"].duration_hours == pytest.approx(24.08, abs=0.01)
