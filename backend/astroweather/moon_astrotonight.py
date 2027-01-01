"""
AstroTonightService

Computes the best astrophotography imaging window tonight.

Conditions:
- Sun altitude < -18° (astronomical night)
- Moon constraint depending on mode

Modes:
- strict      : Moon below horizon
- practical   : Moon altitude < 5°
- illumination: Moon illumination < 15%

Example output (on API call):
{
  "best_window": {
    "start": "2026-01-30 22:15",
    "end": "2026-01-31 04:40",
    "duration_hours": 6.42,
    "moon_condition": "strict",
    "score": 100
  }
}

"""

import datetime
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from astroweather.moon_planner import longest_run, night_body_altitude_grid

_ASTRONOMICAL_NIGHT_SUN_ALT = -18
_STEP_MINUTES = 5

# ============================================================
# Data structure
# ============================================================


@dataclass
class BestWindow:
    start: str
    end: str
    duration_hours: float
    moon_condition: str
    score: int


# ============================================================
# Main service
# ============================================================


class AstroTonightService:
    def __init__(self, latitude: float, longitude: float, timezone: str):

        self.latitude = latitude
        self.longitude = longitude
        self.timezone = ZoneInfo(timezone)

    # ============================================================
    # Public API
    # ============================================================

    def best_window_tonight(self, mode: str = "strict") -> BestWindow:
        """
        Returns the best continuous imaging window tonight.
        """
        windows = self.best_windows_all_modes()
        return windows[mode]

    def best_windows_all_modes(self) -> dict[str, Any]:
        """
        Compute best windows for all three modes from one altitude grid of the night.
        Returns a dict keyed by mode: {'strict': BestWindow, 'practical': BestWindow, 'illumination': BestWindow}
        """
        grid = self._night_grid(datetime.datetime.now(self.timezone))
        times = [moment.astimezone(self.timezone) for moment in grid["time"].to_datetime(timezone=datetime.UTC)]
        dark = grid["sun_alt_deg"] < _ASTRONOMICAL_NIGHT_SUN_ALT
        moon_alts = grid["moon_alt_deg"]
        usable = {
            "strict": dark & (moon_alts < 0),
            "practical": dark & (moon_alts < 5),
            "illumination": dark & (grid["moon_illumination_pct"] < 15),
        }
        return {mode: self._window(mode, longest_run(samples), times) for mode, samples in usable.items()}

    def _night_grid(self, now: datetime.datetime) -> dict[str, Any]:
        """The Sun and Moon altitudes of the night in progress, or of the coming one.

        Until noon the night of the previous evening is still the current one as long as it has
        darkness left; afterwards "tonight" is the night that begins this evening.
        """

        def _grid(night: datetime.date) -> dict[str, Any]:
            return night_body_altitude_grid(
                self.latitude, self.longitude, self.timezone.key, night, step_minutes=_STEP_MINUTES
            )

        today = now.date()
        if now.hour < 12:
            grid = _grid(today - datetime.timedelta(days=1))
            left = (grid["time"].unix > now.timestamp()) & (grid["sun_alt_deg"] < _ASTRONOMICAL_NIGHT_SUN_ALT)
            if left.any():
                return grid
        return _grid(today)

    def _window(self, mode: str, run: tuple[int, int] | None, times: list[datetime.datetime]) -> BestWindow:
        """The window of a run of samples ``[first, last + 1)`` of the night."""
        if run is None:
            return BestWindow(
                start="Not found", end="Not found", duration_hours=0, moon_condition="unfavorable", score=0
            )
        start, end = times[run[0]], times[min(run[1], len(times) - 1)]
        hours = (run[1] - run[0]) * _STEP_MINUTES / 60
        return BestWindow(
            start=start.strftime("%Y-%m-%d %H:%M"),
            end=end.strftime("%Y-%m-%d %H:%M"),
            duration_hours=round(hours, 2),
            moon_condition=mode,
            score=self._score(hours),
        )

    # ============================================================
    # Score function
    # ============================================================

    def _score(self, hours: float):

        if hours >= 6:
            return 100
        elif hours >= 4:
            return 85
        elif hours >= 2:
            return 65
        elif hours > 0:
            return 40
        return 10
