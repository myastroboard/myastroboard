"""The best deep-sky targets of one night ahead, on request.

SkyTonight computes tonight in full and writes its files; the week outlook only needs a handful of
targets for a night the user opens. This module scores the whole catalogue for that night with the
same gates and the same AstroScore as :mod:`skytonight.skytonight_calculator`, in one vectorized
pass, and builds full results for the best few only. Nothing is written to disk.

The positions are those of the night itself: the catalogue coordinates are brought to the true
equator of the date, then turned into altitude and azimuth with the local sidereal time. The
result agrees with astropy's ``AltAz`` to a thousandth of a degree.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import astropy.units as u
import numpy as np
from astropy.coordinates import TETE, EarthLocation, SkyCoord

from astroweather.moon_planner import darkness_interval, night_body_altitude_grid
from skytonight.skytonight_calculator import (
    _MIN_OBSERVABLE_HOURS_DSO,
    _compute_target_result,
    _horizon_floor_array,
    _MoonInfo,
    _sample_times,
    compute_astro_score,
    location_sqm,
    observing_settings,
)
from skytonight.skytonight_models import SkyTonightTarget
from skytonight.skytonight_targets import load_targets_dataset
from utils.logging_config import get_logger
from utils.lru_cache import LruCache
from utils.repo_config import load_config

logger = get_logger(__name__)

# SkyTonight works on the nautical night
_NAUTICAL_SUN_ALT = -12.0
MAX_TARGETS = 8

# One entry per (place, night, settings): five places over a week, and some room for edits
_cache = LruCache(48)


def clear_cache() -> None:
    """Drop every stored night (tests)."""
    _cache.clear()


@dataclass(frozen=True)
class Night:
    """One nautical night at one place: its limits, the times it is sampled at, and the settings there."""

    date: date
    start: datetime
    end: datetime
    site: EarthLocation
    times: Any
    times_local: list[datetime]
    constraints: dict[str, Any]

    @property
    def hours(self) -> float:
        return (self.times_local[-1] - self.times_local[0]).total_seconds() / 3600


def _night_interval(location: dict[str, Any], night_date: date) -> tuple[datetime, datetime] | None:
    timezone_name = str(location.get('timezone') or 'UTC')
    grid = night_body_altitude_grid(
        float(location.get('latitude') or 0.0), float(location.get('longitude') or 0.0), timezone_name, night_date
    )
    interval = darkness_interval(np.asarray(grid['time'].unix), grid['sun_alt_deg'], _NAUTICAL_SUN_ALT)
    if interval is None:
        return None
    tz = ZoneInfo(timezone_name)
    return datetime.fromtimestamp(interval[0], tz), datetime.fromtimestamp(interval[1], tz)


def night_of(location: dict[str, Any], night_date: date, config: dict[str, Any]) -> Night | None:
    """The night that begins on ``night_date``, None where the Sun does not go 12 degrees below the horizon."""
    interval = _night_interval(location, night_date)
    if interval is None:
        return None
    site = EarthLocation(
        lat=float(location.get('latitude') or 0.0) * u.deg,
        lon=float(location.get('longitude') or 0.0) * u.deg,
        height=float(location.get('elevation') or 0.0) * u.m,
    )
    times = _sample_times(*interval)
    tz = interval[0].tzinfo
    return Night(
        date=night_date,
        start=interval[0],
        end=interval[1],
        site=site,
        times=times,
        times_local=[moment.astimezone(tz) for moment in times.to_datetime(timezone=UTC)],
        constraints=observing_settings(config, location)[0],
    )


def current_night_date(location: dict[str, Any], now: datetime) -> date:
    """The evening of the night in progress until it ends, else of the coming one."""
    local = now.astimezone(ZoneInfo(str(location.get('timezone') or 'UTC')))
    if local.hour < 12:
        yesterday = local.date() - timedelta(days=1)
        interval = _night_interval(location, yesterday)
        if interval is not None and interval[1] > now:
            return yesterday
    return local.date()


def altaz_matrix(targets: list[SkyTonightTarget], times: Any, location: EarthLocation) -> tuple[np.ndarray, np.ndarray]:
    """``(altitude, azimuth)`` in degrees, one row per target and one column per time."""
    coordinates = [target.coordinates for target in targets if target.coordinates is not None]
    catalogue = SkyCoord(
        ra=np.array([c.ra_hours for c in coordinates]) * u.hourangle,
        dec=np.array([c.dec_degrees for c in coordinates]) * u.deg,
        frame='icrs',
    )
    of_date = catalogue.transform_to(TETE(obstime=times[len(times) // 2], location=location))
    # astropy SkyCoord attributes are untyped (inferred as SkyCoord | Any | None)
    ra = np.asarray(of_date.ra.rad)[:, None]  # pyright: ignore[reportOptionalMemberAccess]
    dec = np.asarray(of_date.dec.rad)[:, None]  # pyright: ignore[reportOptionalMemberAccess]
    hour_angle = np.asarray(times.sidereal_time('apparent', longitude=location.lon).rad)[None, :] - ra
    latitude = math.radians(float(np.asarray(location.lat.deg)))

    # Horizontal components of the unit vector to the target: up, north, east
    up = np.sin(dec) * math.sin(latitude) + np.cos(dec) * math.cos(latitude) * np.cos(hour_angle)
    north = np.sin(dec) * math.cos(latitude) - np.cos(dec) * math.sin(latitude) * np.cos(hour_angle)
    east = -np.cos(dec) * np.sin(hour_angle)
    altitude = np.degrees(np.arcsin(np.clip(up, -1.0, 1.0)))
    azimuth = np.degrees(np.arctan2(east, north)) % 360.0
    return altitude, azimuth


def _effective_altitude_min(constraints: dict[str, Any]) -> float:
    """The altitude floor, airmass limit included (as SkyTonight applies it)."""
    altitude = float(constraints.get('altitude_constraint_min', 30))
    airmass = float(constraints.get('airmass_constraint', 2.0))
    if airmass < 1.0:
        return altitude
    return max(altitude, math.degrees(math.asin(1.0 / airmass)))


def observable_samples(altitude: np.ndarray, azimuth: np.ndarray, constraints: dict[str, Any]) -> np.ndarray:
    """Where the targets are between the lowest and highest altitudes of the place, its horizon included."""
    floor = np.full_like(altitude, _effective_altitude_min(constraints))
    horizon = constraints.get('horizon_profile') or []
    if horizon:
        floor = np.maximum(floor, _horizon_floor_array(azimuth.ravel(), horizon).reshape(azimuth.shape))
    return (altitude >= floor) & (altitude <= float(constraints.get('altitude_constraint_max', 80)))


def moon_separations(targets: list[SkyTonightTarget], moon: _MoonInfo) -> np.ndarray | None:
    """Angular distance of each target to the Moon in degrees, None without a Moon position."""
    if moon.ra_deg is None or moon.dec_deg is None:
        return None
    coordinates = [target.coordinates for target in targets if target.coordinates is not None]
    ra = np.radians([c.ra_hours * 15.0 for c in coordinates])
    dec = np.radians([c.dec_degrees for c in coordinates])
    moon_ra, moon_dec = math.radians(moon.ra_deg), math.radians(moon.dec_deg)
    cosine = np.sin(dec) * math.sin(moon_dec) + np.cos(dec) * math.cos(moon_dec) * np.cos(ra - moon_ra)
    return np.degrees(np.arccos(np.clip(cosine, -1.0, 1.0)))


def _ranked(
    targets: list[SkyTonightTarget],
    altitude: np.ndarray,
    azimuth: np.ndarray,
    night: Night,
    moon: _MoonInfo,
    sqm: float | None,
) -> list[int]:
    """Indices of the targets SkyTonight would keep that night, best AstroScore first."""
    constraints = night.constraints
    in_window = observable_samples(altitude, azimuth, constraints)

    fraction = in_window.mean(axis=1)
    hours = fraction * night.hours
    threshold = float(constraints.get('fraction_of_time_observable_threshold', 0.5))
    kept = (fraction >= threshold) | (hours >= _MIN_OBSERVABLE_HOURS_DSO)

    separations = moon_separations(targets, moon)
    if separations is not None:
        by_phase = bool(constraints.get('moon_separation_use_illumination', True))
        kept &= separations >= (moon.phase * 100.0 if by_phase else float(constraints.get('moon_separation_min', 45)))

    smallest = float(constraints.get('size_constraint_min', 10))
    largest = float(constraints.get('size_constraint_max', 300))
    highest = altitude.max(axis=1)
    first_hour = in_window.argmax(axis=1)
    scores: list[tuple[float, int]] = []
    for index in np.flatnonzero(kept & in_window.any(axis=1)):
        target = targets[index]
        if target.size_arcmin is not None and not smallest <= target.size_arcmin <= largest:
            continue
        score = compute_astro_score(
            max_altitude=float(highest[index]),
            observable_hours=float(hours[index]),
            meridian_altitude=float(highest[index]),
            moon_phase=moon.phase,
            angular_distance_moon=float(separations[index]) if separations is not None else None,
            magnitude=target.magnitude,
            size_arcmin=target.size_arcmin,
            observable_hours_in_window=float(hours[index]),
            window_start_hour=night.times_local[int(first_hour[index])].hour,
            is_messier='Messier' in (target.catalogue_names or {}),
            sqm=sqm,
            object_type=target.object_type,
        )
        scores.append((score, int(index)))
    return [index for _score, index in sorted(scores, key=lambda item: (-item[0], item[1]))]


def _compute(location: dict[str, Any], night_date: date, config: dict[str, Any]) -> dict[str, Any]:
    empty = {'date': night_date.isoformat(), 'night_start': None, 'night_end': None, 'targets': []}
    night = night_of(location, night_date, config)
    if night is None:
        return empty
    moon = _MoonInfo(night.times, night.site)
    name_order = observing_settings(config, location)[1]
    sqm = location_sqm(location)

    targets: list[SkyTonightTarget] = [
        target
        for target in load_targets_dataset().get('targets', [])
        if target.category == 'deep_sky' and target.coordinates is not None
    ]
    best: list[dict[str, Any]] = []
    if targets:
        altitude, azimuth = altaz_matrix(targets, night.times, night.site)
        sidereal = np.asarray(night.times.sidereal_time('apparent', longitude=night.site.lon).hour)
        for index in _ranked(targets, altitude, azimuth, night, moon, sqm):
            result = _compute_target_result(
                target=targets[index],
                times=night.times,
                altaz_values=altitude[index],
                location=night.site,
                moon=moon,
                constraints=night.constraints,
                night_start=night.start,
                night_end=night.end,
                lat=float(location.get('latitude') or 0.0),
                lon=float(location.get('longitude') or 0.0),
                az_values=azimuth[index],
                lst_hours=sidereal,
                times_local=night.times_local,
                preferred_name_order=name_order,
                sqm=sqm,
            )
            if result is not None:
                best.append(result)
            if len(best) == MAX_TARGETS:
                break
    return {
        **empty,
        'night_start': night.start.isoformat(timespec='seconds'),
        'night_end': night.end.isoformat(timespec='seconds'),
        'targets': best,
    }


def best_targets_for_night(location: dict[str, Any], night_date: date) -> dict[str, Any]:
    """The ``MAX_TARGETS`` best deep-sky targets of the night that begins on ``night_date``.

    ``{'date', 'night_start', 'night_end', 'targets'}``, the targets in the shape of SkyTonight's
    own results. The list is empty where the Sun does not go 12 degrees below the horizon.
    """
    config = load_config()
    dataset = load_targets_dataset()
    key = (
        night_date.isoformat(),
        json.dumps([location, observing_settings(config, location)], sort_keys=True, default=str),
        dataset.get('file_mtime_ns'),
    )
    stored = _cache.get(key)
    if stored is not None:
        return stored
    return _cache.put(key, _compute(location, night_date, config))
