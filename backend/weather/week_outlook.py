"""Seven-night outlook: which night of the week is worth setting the equipment up for?

Each night is summed up from sunset-side darkness to dawn, never by calendar day:

* its dark hours come from the Sun and Moon altitudes of
  :func:`astroweather.moon_planner.night_body_altitude_grid`, the grid the Moon planner and the
  best imaging window use;
* its score is the mean, over the dark hours, of the same 0-10 observation score as "tonight"
  (:func:`weather.weather_astro.observation_scores`).

Where the night is never astronomically dark (high latitudes in summer) the darkest twilight it
reaches is used instead, and the night says so (``darkness``). An hour the forecast does not cover
is left out, never filled in: a night with too few hours left is returned with ``available: False``.

``compute_week_outlook`` is run by the cache job and stores one night more than shown;
``current_outlook`` cuts the stored nights to the ones still to come when they are read, and names
the best one. Every reader (API, notification, MQTT) goes through it.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from astroweather.moon_planner import darkness_interval, night_body_altitude_grid
from utils.logging_config import get_logger
from weather.weather_astro import AstroWeatherAnalyzer, observation_scores

logger = get_logger(__name__)

# Nights shown, and nights stored: one more, so that seven are left once the first one is over
NIGHT_COUNT = 7
_STORED_NIGHTS = NIGHT_COUNT + 1
# Eight days from the current hour always reach the last dawn of the stored nights
FORECAST_HOURS = _STORED_NIGHTS * 24
_STEP_MINUTES = 10

# Darkest state the Sun reaches, by altitude of its centre (degrees)
_DARKNESS_LEVELS = (("astronomical", -18.0), ("nautical", -12.0), ("civil", -6.0))

# A forecast is a forecast up to here, a trend beyond
CONFIDENT_NIGHTS = 3
# "Good" on the 0-10 quality scale of the interface
GOOD_SCORE = 6.0
# Nights this close to the top score are equal as far as a forecast can tell: the Moon decides
_SCORE_TIE = 1.0
# Share of a night's dark hours the forecast must cover to sum the night up
_MIN_COVERAGE = 0.75
# A night with less darkness left than this, and than half of its own, is not "the best night"
_MIN_HOURS_LEFT = 3.0

# Verdict thresholds
_OVERCAST_CLEAR_SKY = 25.0
_CLOUDY_CLEAR_SKY = 60.0
_RAIN_MM = 0.1
_RAIN_HOURS_SHARE = 1 / 3
_BRIGHT_MOON_ILLUMINATION = 50.0
_MOONLESS_SHARE = 0.25

_DEW_ORDER = ("MINIMAL", "LOW", "MODERATE", "HIGH", "CRITICAL")

# What the score needs; a row with one of them missing says nothing about the sky
_REQUIRED_COLUMNS = (
    "temperature_2m",
    "dew_point_2m",
    "relative_humidity_2m",
    "wind_speed_10m",
    "visibility",
    "cloud_cover_low",
    "cloud_cover_mid",
    "cloud_cover_high",
    "lifted_index",
    "precipitation",
    "wind_speed_500hPa",
)


# ---------------------------------------------------------------------------
# Darkness of one night
# ---------------------------------------------------------------------------


def night_darkness(location: dict[str, Any], night_date: date) -> dict[str, Any]:
    """The darkness of the night that begins on the evening of ``night_date``.

    Returns ``darkness`` (``astronomical``, ``nautical``, ``civil`` or ``none``), its ``start`` and
    ``end`` (UTC datetimes, None without darkness), ``dark_hours``, ``moonless_hours``, the Moon's
    illumination, and the Moon altitudes of the grid (``grid_times``, ``moon_altitudes``).
    """
    grid = night_body_altitude_grid(
        float(location["latitude"]),
        float(location["longitude"]),
        str(location.get("timezone") or "UTC"),
        night_date,
        step_minutes=_STEP_MINUTES,
    )
    times, sun, moon = np.asarray(grid["time"].unix), grid["sun_alt_deg"], grid["moon_alt_deg"]
    night: dict[str, Any] = {
        "darkness": "none",
        "start": None,
        "end": None,
        "dark_hours": 0.0,
        "moonless_hours": 0.0,
        "moon_illumination_percent": round(float(grid["moon_illumination_pct"]), 1),
        "grid_times": times,
        "moon_altitudes": moon,
    }
    for name, limit in _DARKNESS_LEVELS:
        interval = darkness_interval(times, sun, limit)
        if interval is None:
            continue
        start, end, samples = interval
        moonless_share = float(np.mean(moon[samples] < 0))
        dark_hours = (end - start) / 3600
        night.update(
            darkness=name,
            start=datetime.fromtimestamp(start, UTC),
            end=datetime.fromtimestamp(end, UTC),
            dark_hours=round(dark_hours, 2),
            moonless_hours=round(dark_hours * moonless_share, 2),
        )
        break
    return night


def first_night(location: dict[str, Any], now: datetime) -> date:
    """The evening date of the night in progress if it has darkness left, else of the coming one."""
    local = now.astimezone(ZoneInfo(str(location.get("timezone") or "UTC")))
    if local.hour < 12:
        yesterday = local.date() - timedelta(days=1)
        end = night_darkness(location, yesterday)["end"]
        if end is not None and end > now:
            return yesterday
    return local.date()


# ---------------------------------------------------------------------------
# Weather of one night
# ---------------------------------------------------------------------------


def _usable_rows(frame: pd.DataFrame) -> pd.DataFrame:
    """The analysed forecast with its score, without the hours a variable is missing for."""
    required = [column for column in _REQUIRED_COLUMNS if column in frame.columns]
    rows = frame[frame[required].notna().all(axis=1)].copy()
    rows["score"] = observation_scores(rows)
    rows["unix"] = [moment.timestamp() for moment in rows["datetime"]]
    return rows


def _dark_hour_marks(start: datetime, end: datetime, now: datetime, phase: float) -> list[float]:
    """The forecast hours (unix time) inside the darkness still to come; the nearest one when it holds none.

    ``phase`` is where the forecast puts its hours: not on a UTC hour where the clock is a half hour off.
    """
    if end <= now:
        return []
    current_hour = (now.timestamp() - phase) // 3600
    first = max(int(np.ceil((start.timestamp() - phase) / 3600)), int(current_hour))
    last = int((end.timestamp() - phase) // 3600)
    if last < first:
        middle = (max(start, now).timestamp() + end.timestamp()) / 2
        return [round((middle - phase) / 3600) * 3600 + phase]
    return [hour * 3600 + phase for hour in range(first, last + 1)]


def _moon_altitudes(hours: pd.DataFrame, darkness: dict[str, Any]) -> np.ndarray:
    """Altitude of the Moon at each of these hours."""
    return np.interp(hours["unix"], darkness["grid_times"], darkness["moon_altitudes"])


def _verdict(night: dict[str, Any], hours: pd.DataFrame) -> str:
    """The one-line summary of a night, as a code the interface translates."""
    if float((hours["precipitation"] >= _RAIN_MM).mean()) >= _RAIN_HOURS_SHARE:
        return "rain"
    clear_sky = float(hours["cloud_discrimination"].mean())
    if clear_sky < _OVERCAST_CLEAR_SKY:
        return "overcast"
    if clear_sky < _CLOUDY_CLEAR_SKY:
        return "cloudy"
    if night["score"] >= GOOD_SCORE:
        bright = night["moon_illumination_percent"] >= _BRIGHT_MOON_ILLUMINATION
        moonlit = float((hours["moon_altitude"] < 0).mean()) < _MOONLESS_SHARE
        return "clear_moon" if bright and moonlit else "clear"
    # Clear enough, and still not good: name what holds the night back
    limits = {
        "turbulent": float(hours["seeing_pickering"].mean()) * 10,
        "hazy": float(hours["transparency_score"].mean()),
        "windy": float(hours["tracking_stability_score"].mean()),
    }
    return min(limits, key=lambda name: limits[name])


def _hour_row(row: dict[Any, Any], tz: ZoneInfo) -> dict[str, Any]:
    """One dark hour as shown in the detail of a night."""
    return {
        "time": datetime.fromtimestamp(row["unix"], tz).isoformat(),
        "score": round(float(row["score"]), 1),
        "clear_sky_percent": round(float(row["cloud_discrimination"])),
        "wind_kmh": round(float(row["wind_speed_10m"]), 1),
        "humidity_percent": round(float(row["relative_humidity_2m"])),
        "dew_risk": str(row["dew_risk_level"]),
        "precipitation_mm": round(float(row["precipitation"]), 1),
        "seeing_pickering": round(float(row["seeing_pickering"]), 1),
        "transparency_percent": round(float(row["transparency_score"])),
        "moon_altitude": round(float(row["moon_altitude"]), 1),
    }


def _night_summary(
    location: dict[str, Any], night_date: date, rows: pd.DataFrame, phase: float, now: datetime
) -> dict[str, Any] | None:
    """One night of the outlook; None for a night that is already over."""
    tz = ZoneInfo(str(location.get("timezone") or "UTC"))
    darkness = night_darkness(location, night_date)
    start, end = darkness["start"], darkness["end"]
    night: dict[str, Any] = {
        "date": night_date.isoformat(),
        "darkness": darkness["darkness"],
        "start": start.astimezone(tz).isoformat(timespec="seconds") if start else None,
        "end": end.astimezone(tz).isoformat(timespec="seconds") if end else None,
        "dark_hours": darkness["dark_hours"],
        "moonless_hours": darkness["moonless_hours"],
        "moon_illumination_percent": darkness["moon_illumination_percent"],
        "available": False,
        "verdict": "no_darkness" if start is None else "no_data",
        "hours": [],
    }
    if start is None or end is None:
        return night
    marks = _dark_hour_marks(start, end, now, phase)
    if not marks:
        return None

    hours = rows[rows["unix"].isin(marks)].copy()
    if len(hours) < len(marks) * _MIN_COVERAGE:
        return night

    hours["moon_altitude"] = _moon_altitudes(hours, darkness)
    night["available"] = True
    night["score"] = round(float(hours["score"].mean()), 1)
    probability = hours["precipitation_probability"].max() if "precipitation_probability" in hours else None
    night.update(
        good_hours=int((hours["score"].round(1) >= GOOD_SCORE).sum()),
        clear_sky_percent=round(float(hours["cloud_discrimination"].mean())),
        wind_kmh=round(float(hours["wind_speed_10m"].mean()), 1),
        wind_max_kmh=round(float(hours["wind_speed_10m"].max()), 1),
        humidity_percent=round(float(hours["relative_humidity_2m"].mean())),
        dew_risk=max(hours["dew_risk_level"], key=_DEW_ORDER.index),
        precipitation_mm=round(float(hours["precipitation"].sum()), 1),
        precipitation_probability_percent=round(float(probability)) if pd.notna(probability) else None,
        seeing_pickering=round(float(hours["seeing_pickering"].mean()), 1),
        transparency_percent=round(float(hours["transparency_score"].mean())),
        verdict=_verdict(night, hours),
        hours=[_hour_row(row, tz) for row in hours.to_dict(orient="records")],
    )
    return night


# ---------------------------------------------------------------------------
# The week
# ---------------------------------------------------------------------------


def compute_week_outlook(location: dict[str, Any], now: datetime | None = None) -> dict[str, Any] | None:
    """The coming nights of *location*, None when the forecast could not be fetched.

    One Open-Meteo request (the variables of the astrophotography analysis, over eight days).
    """
    now = now or datetime.now(UTC)
    analyzer = AstroWeatherAnalyzer(location=location)
    forecast = analyzer.fetch_extended_weather_data(FORECAST_HOURS)
    if not forecast:
        return None
    frame = forecast["data"]
    if frame.empty:
        return None
    phase = frame["datetime"].iloc[0].timestamp() % 3600
    rows = _usable_rows(analyzer.analyze_forecast(frame))

    start = first_night(location, now)
    nights = [
        _night_summary(location, start + timedelta(days=offset), rows, phase, now) for offset in range(_STORED_NIGHTS)
    ]
    return {
        "timezone": str(location.get("timezone") or "UTC"),
        "generated_at": now.isoformat(timespec="seconds"),
        "nights": [night for night in nights if night is not None],
    }


def _is_over(night: dict[str, Any], timezone_name: str, now: datetime) -> bool:
    """Whether the darkness of a stored night is past (its next noon when it had none)."""
    if night["end"]:
        return datetime.fromisoformat(night["end"]) <= now
    noon = datetime.fromisoformat(f"{night['date']}T12:00:00").replace(tzinfo=ZoneInfo(timezone_name))
    return noon + timedelta(days=1) <= now


def _hours_left(night: dict[str, Any], now: datetime) -> float:
    """Dark hours of a night still to come."""
    begin = max(datetime.fromisoformat(night["start"]), now)
    return (datetime.fromisoformat(night["end"]) - begin).total_seconds() / 3600


def is_good(night: dict[str, Any], now: datetime) -> bool:
    """Whether a night is worth an evening: a good score, no rain forecast, and enough of it left."""
    return bool(
        night["available"]
        and night["score"] >= GOOD_SCORE
        and night["verdict"] != "rain"
        and _hours_left(night, now) >= min(_MIN_HOURS_LEFT, night["dark_hours"] / 2)
    )


def best_night(nights: list[dict[str, Any]], now: datetime) -> dict[str, Any] | None:
    """The night to keep free: the best score, and among near-equal ones the darkest.

    None when no night is good: the best of seven bad nights is not worth an evening.
    """
    candidates = [night for night in nights if is_good(night, now)]
    if not candidates:
        return None
    top = max(night["score"] for night in candidates)
    close = [night for night in candidates if night["score"] >= top - _SCORE_TIE]
    return max(close, key=lambda night: (night["moonless_hours"], night["score"]))  # first one of equals


def current_outlook(stored: dict[str, Any] | None, now: datetime | None = None) -> dict[str, Any] | None:
    """The stored outlook as of *now*: the nights still to come (seven at most) and the best one.

    Each night gets its ``confidence`` (``forecast`` for the first three, ``trend`` beyond) and
    ``good``, whether it is worth an evening.
    """
    if not stored or not stored.get("nights"):
        return None
    now = now or datetime.now(UTC)
    coming = [night for night in stored["nights"] if not _is_over(night, stored["timezone"], now)][:NIGHT_COUNT]
    nights = [
        {**night, "confidence": "forecast" if index < CONFIDENT_NIGHTS else "trend", "good": is_good(night, now)}
        for index, night in enumerate(coming)
    ]
    best = best_night(nights, now)
    return {**stored, "nights": nights, "best_date": best["date"] if best else None}
