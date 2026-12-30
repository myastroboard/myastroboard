"""Physical ephemeris of the Moon: illumination, colongitude, libration, terminator features, Lunar X and V.

Orientation of the Moon: IAU 2009 rotation model (Archinal et al. 2011, Celest. Mech. Dyn. Astr.
109, 101-135), with the coefficients as published by NAIF in the generic text kernel
``pck00010.tpc`` (``BODY301_POLE_RA``, ``BODY301_POLE_DEC``, ``BODY301_PM``, their
``NUT_PREC`` terms and ``BODY3_NUT_PREC_ANGLES``). Positions of the Sun, the Earth and the Moon
come from astropy's built-in ephemeris, like the rest of the Moon code.

Results agree with JPL Horizons (target 301, quantities 14 and 15, ``MOON_ME`` frame) to a few
hundredths of a degree; see ``tests/astroweather/test_moon_physical.py``.

Definitions (Meeus, Astronomical Algorithms, 2nd ed., ch. 53):
- the illuminated fraction of the disc is ``k = (1 + cos i) / 2`` (ch. 48), ``i`` being the phase
  angle, i.e. the angle between the Sun and the Earth seen from the Moon;
- selenographic longitudes are counted positive towards the east (Mare Crisium side);
- the Sun's selenographic colongitude is ``c0 = 90 - l0`` (mod 360), ``l0`` being the
  selenographic longitude of the sub-solar point: the morning terminator lies at longitude
  ``-c0``, so c0 = 0 near First Quarter, 90 near Full Moon, 180 near Last Quarter;
- the altitude of the Sun above the lunar horizon at (lon, lat) is
  ``sin h = sin b0 sin lat + cos b0 cos lat sin(c0 + lon)``.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from typing import Any, cast

import astropy.units as u
import numpy as np
from astropy.coordinates import AltAz, EarthLocation, get_body, get_body_barycentric, get_sun
from astropy.time import Time

from utils.logging_config import get_logger

logger = get_logger(__name__)

# ── IAU 2009 rotation model of the Moon (NAIF pck00010.tpc) ──────────────────
# Nutation/precession angles E1..E13: degrees at J2000 + degrees per Julian century.
_NUT_PREC_ANGLES = np.array(
    [
        (125.045, -1935.5364525000),
        (250.089, -3871.0729050000),
        (260.008, 475263.3328725000),
        (176.625, 487269.6299850000),
        (357.529, 35999.0509575000),
        (311.589, 964468.4993100000),
        (134.963, 477198.8693250000),
        (276.617, 12006.3007650000),
        (34.226, 63863.5132425000),
        (15.134, -5806.6093575000),
        (119.743, 131.8406400000),
        (239.961, 6003.1503825000),
        (25.053, 473327.7964200000),
    ]
)
_POLE_RA = (269.9949, 0.0031)  # degrees, degrees per century
_POLE_DEC = (66.5392, 0.0130)  # degrees, degrees per century
_PRIME_MERIDIAN = (38.3213, 13.17635815, -1.4e-12)  # degrees, per day, per day^2
_NUT_PREC_RA = np.array([-3.8787, -0.1204, 0.0700, -0.0172, 0.0, 0.0072, 0.0, 0.0, 0.0, -0.0052, 0.0, 0.0, 0.0043])
_NUT_PREC_DEC = np.array([1.5419, 0.0239, -0.0278, 0.0068, 0.0, -0.0029, 0.0009, 0.0, 0.0, 0.0008, 0.0, 0.0, -0.0009])
_NUT_PREC_PM = np.array(
    [3.5610, 0.1208, -0.0642, 0.0158, 0.0252, -0.0066, -0.0047, -0.0046, 0.0028, 0.0052, 0.0040, 0.0019, -0.0044]
)
_J2000_JD = 2451545.0

# ── Lunar X and V ─────────────────────────────────────────────────────────────
# The X forms on the rims of Blanchinus, La Caille and Purbach (near Werner, about 25 S 1 E),
# the V near Ukert, a few hours before First Quarter. Generic prediction: Sun colongitude
# 358.0 deg, +/- 1.2 deg (D. M. F. Chapman, "The Lunar X Files", JRASC). The spread comes from
# the Sun's selenographic latitude, so the moment is computed as the local Sun reaching, at the
# X, the altitude it has there at colongitude 358.0 with the Sun on the lunar equator. This
# reproduces the ALPO Lunar Section's "Lunar X Predictions" table (one prediction for the X and
# the V) within about a quarter of an hour. The effect then lasts a few hours (ALPO).
LUNAR_X_LAT = -25.0
LUNAR_X_LON = 1.0
LUNAR_X_COLONGITUDE = 358.0
LUNAR_X_SUN_ALTITUDE = float(
    np.degrees(np.arcsin(np.cos(np.radians(LUNAR_X_LAT)) * np.sin(np.radians(LUNAR_X_COLONGITUDE + LUNAR_X_LON))))
)
LUNAR_X_DURATION_HOURS = 3.0
# The effect is worth going out for with the Moon this high, the Sun this low (civil dusk).
_EFFECT_MIN_MOON_ALT_DEG = 10.0
_EFFECT_MAX_SUN_ALT_DEG = -6.0
# Secant steps refining a sunrise crossing: two to four reach a second, from any sampling step
_SECANT_STEPS = 4

# ── Terminator features ───────────────────────────────────────────────────────
# Relief stands out while the local Sun is low: listed when it is between these altitudes.
TERMINATOR_SUN_ALT_RANGE = (0.0, 12.0)
# Kept away from the limb, where foreshortening hides the relief.
_MAX_LIMB_DISTANCE_DEG = 80.0
_FEATURES_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'catalogues', 'lunar_features.json')
_features_cache: list[dict[str, Any]] | None = None


def _wrap180(angle: Any) -> Any:
    """Wrap degrees to [-180, 180)."""
    return (np.asarray(angle) + 180.0) % 360.0 - 180.0


def moon_illumination(time: Time) -> float:
    """Illuminated fraction of the Moon's disc seen from the Earth's centre, from 0 (new) to 1 (full)."""
    sun: Any = get_sun(time)
    moon: Any = get_body('moon', time)
    elongation = sun.separation(moon)
    phase_angle = np.arctan2(sun.distance * np.sin(elongation), moon.distance - sun.distance * np.cos(elongation))
    return float((1.0 + np.cos(phase_angle)) / 2.0)


def moon_orientation(times: Time) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """IAU 2009 pole right ascension, pole declination and prime meridian angle (degrees)."""
    jd = np.atleast_1d(np.asarray(cast(Any, times).tdb.jd, dtype=float))
    d = jd - _J2000_JD
    t = d / 36525.0
    angles = np.radians(_NUT_PREC_ANGLES[:, 0][:, None] + _NUT_PREC_ANGLES[:, 1][:, None] * t[None, :])
    ra = _POLE_RA[0] + _POLE_RA[1] * t + _NUT_PREC_RA @ np.sin(angles)
    dec = _POLE_DEC[0] + _POLE_DEC[1] * t + _NUT_PREC_DEC @ np.cos(angles)
    pm = _PRIME_MERIDIAN[0] + _PRIME_MERIDIAN[1] * d + _PRIME_MERIDIAN[2] * d * d + _NUT_PREC_PM @ np.sin(angles)
    return ra, dec, pm % 360.0


def _to_selenographic(vectors: np.ndarray, times: Time) -> tuple[np.ndarray, np.ndarray]:
    """Selenographic longitude (east positive, [-180, 180)) and latitude of ICRS direction vectors.

    ``vectors`` has shape (3, n): one direction per time, seen from the Moon's centre.
    """
    ra, dec, pm = (np.radians(v) for v in moon_orientation(times))
    pole = np.array([np.cos(dec) * np.cos(ra), np.cos(dec) * np.sin(ra), np.sin(dec)])
    # Node of the lunar equator on the ICRF equator, then the prime meridian W from it.
    node = np.array([-np.sin(ra), np.cos(ra), np.zeros_like(ra)])
    across = np.cross(pole, node, axis=0)
    x_axis = node * np.cos(pm) + across * np.sin(pm)
    y_axis = np.cross(pole, x_axis, axis=0)
    unit = vectors / np.linalg.norm(vectors, axis=0)
    x = np.sum(unit * x_axis, axis=0)
    y = np.sum(unit * y_axis, axis=0)
    z = np.sum(unit * pole, axis=0)
    lon = np.degrees(np.arctan2(y, x))
    lat = np.degrees(np.arcsin(np.clip(z, -1.0, 1.0)))
    return _wrap180(lon), lat


def selenographic_state(times: Time) -> dict[str, np.ndarray]:
    """Sub-Earth point (geocentric libration), sub-solar point and Sun colongitude, per time."""
    flat: Any = cast(Any, times)
    if flat.isscalar:
        flat = flat.reshape((1,))
    moon = cast(Any, get_body_barycentric('moon', flat)).xyz.to_value(u.km)
    earth = cast(Any, get_body_barycentric('earth', flat)).xyz.to_value(u.km)
    sun = cast(Any, get_body_barycentric('sun', flat)).xyz.to_value(u.km)
    earth_lon, earth_lat = _to_selenographic(earth - moon, flat)
    sun_lon, sun_lat = _to_selenographic(sun - moon, flat)
    return {
        'libration_lon': earth_lon,
        'libration_lat': earth_lat,
        'subsolar_lon': sun_lon,
        'subsolar_lat': sun_lat,
        'colongitude': (90.0 - sun_lon) % 360.0,
    }


def local_sun_altitude(lat: Any, lon: Any, colongitude: Any, subsolar_lat: Any) -> Any:
    """Altitude of the Sun (degrees) above the lunar horizon at selenographic (lat, lon)."""
    lat_r = np.radians(lat)
    b0 = np.radians(subsolar_lat)
    sin_h = np.sin(b0) * np.sin(lat_r) + np.cos(b0) * np.cos(lat_r) * np.sin(np.radians(colongitude + np.asarray(lon)))
    return np.degrees(np.arcsin(np.clip(sin_h, -1.0, 1.0)))


def _angular_distance(lat1: Any, lon1: Any, lat2: float, lon2: float) -> Any:
    """Great-circle distance (degrees) between selenographic points."""
    lat1_r, lat2_r = np.radians(lat1), np.radians(lat2)
    cos_d = np.sin(lat1_r) * np.sin(lat2_r) + np.cos(lat1_r) * np.cos(lat2_r) * np.cos(
        np.radians(np.asarray(lon1) - lon2)
    )
    return np.degrees(np.arccos(np.clip(cos_d, -1.0, 1.0)))


def load_lunar_features() -> list[dict[str, Any]]:
    """The vendored IAU / USGS feature list (read once per process, never modified)."""
    global _features_cache
    if _features_cache is None:
        try:
            with open(_FEATURES_FILE, encoding='utf-8') as handle:
                _features_cache = list(json.load(handle).get('features', []))
        except (OSError, ValueError) as error:
            logger.error(f"Could not read the lunar feature list {_FEATURES_FILE}: {error}")
            return []
    return _features_cache


def terminator_features(
    state: dict[str, float], features: list[dict[str, Any]], limit: int = 12
) -> list[dict[str, Any]]:
    """Features where the Sun is low (relief at its best), largest first.

    ``state`` holds the scalar colongitude, sub-solar latitude and libration of one instant.
    Each result carries the local Sun altitude and whether the Sun is rising (morning
    terminator) or setting there.
    """
    if not features:
        return []
    lat = np.array([f['lat'] for f in features], dtype=float)
    lon = np.array([f['lon'] for f in features], dtype=float)
    altitude = local_sun_altitude(lat, lon, state['colongitude'], state['subsolar_lat'])
    limb = _angular_distance(lat, lon, state['libration_lat'], state['libration_lon'])
    low, high = TERMINATOR_SUN_ALT_RANGE
    keep = (altitude > low) & (altitude <= high) & (limb <= _MAX_LIMB_DISTANCE_DEG)
    # The colongitude grows with time: the Sun rises where sin(c0 + lon) is increasing.
    rising = np.cos(np.radians(state['colongitude'] + lon)) > 0
    rows = [
        {
            'name': features[i]['name'],
            'type': features[i]['type'],
            'lat': features[i]['lat'],
            'lon': features[i]['lon'],
            'diameter_km': features[i]['diameter_km'],
            'sun_altitude_deg': round(float(altitude[i]), 1),
            'sunrise': bool(rising[i]),
        }
        for i in np.flatnonzero(keep)
    ]
    rows.sort(key=lambda row: -row['diameter_km'])
    return rows[:limit]


def sunrise_crossings(
    start: Time, end: Time, lat: float, lon: float, altitude: float, step_hours: float = 6.0
) -> list[Time]:
    """Instants between ``start`` and ``end`` when the Sun, rising at selenographic
    (``lat``, ``lon``), reaches ``altitude`` degrees: once per lunation.

    The local altitude is sampled every ``step_hours`` (it rises about 0.5 deg an hour near
    sunrise) and each crossing is refined by secant steps to well under a minute.
    """
    origin: Any = start
    span_days = float((end - origin).to_value(u.day))
    if span_days <= 0:
        return []

    def height(offsets: Any) -> np.ndarray:
        state = selenographic_state(origin + np.atleast_1d(offsets) * u.day)
        return np.asarray(local_sun_altitude(lat, lon, state['colongitude'], state['subsolar_lat'])) - altitude

    offsets = np.arange(0.0, span_days + step_hours / 24.0, step_hours / 24.0)
    values = height(offsets)
    crossings: list[Time] = []
    for index in np.flatnonzero((values[:-1] < 0) & (values[1:] >= 0)):
        t0, t1 = float(offsets[index]), float(offsets[index + 1])
        v0, v1 = float(values[index]), float(values[index + 1])
        for _ in range(_SECANT_STEPS):
            guess = t1 - v1 * (t1 - t0) / (v1 - v0)
            t0, v0 = t1, v1
            t1, v1 = guess, float(height(guess)[0])
            if abs(t1 - t0) < 1e-5:
                break
        crossings.append(origin + t1 * u.day)
    return crossings


def _utc_iso(value: Time) -> str:
    """ISO 8601 UTC string (seconds precision) of an astropy time."""
    return cast(Any, value).utc.to_datetime().replace(microsecond=0).isoformat() + 'Z'


def _moon_and_sun_altitudes(times: Time, location: EarthLocation) -> tuple[np.ndarray, np.ndarray]:
    """Topocentric altitudes (degrees) of the Moon and the Sun at each time."""
    frame = AltAz(obstime=times, location=location)
    moon = cast(Any, get_body('moon', times, location)).transform_to(frame).alt.to_value(u.deg)
    sun = cast(Any, get_sun(times)).transform_to(frame).alt.to_value(u.deg)
    return np.asarray(moon), np.asarray(sun)


def _best_visible_time(
    window_start: Time, window_end: Time, location: EarthLocation
) -> tuple[Time | None, float | None]:
    """The time of the window with the Moon highest while the sky is dark enough, if any."""
    span: Any = window_end - window_start
    samples = max(2, int(float(span.to_value(u.min)) // 10) + 1)
    times: Any = window_start + np.linspace(0.0, 1.0, samples) * span
    moon_alt, sun_alt = _moon_and_sun_altitudes(times, location)
    ok = (moon_alt >= _EFFECT_MIN_MOON_ALT_DEG) & (sun_alt <= _EFFECT_MAX_SUN_ALT_DEG)
    if not ok.any():
        return None, None
    best = int(np.argmax(np.where(ok, moon_alt, -90.0)))
    return times[best], float(moon_alt[best])


def lunar_x_events(start: Time, days: float, location: EarthLocation) -> list[dict[str, Any]]:
    """Next Lunar X and V appearances, with the best moment to see each from ``location``."""
    events: list[dict[str, Any]] = []
    duration = LUNAR_X_DURATION_HOURS * u.hour
    # Searched from one duration back: every appearance found is still on, or ahead
    for begin in sunrise_crossings(
        start - duration, start + days * u.day, LUNAR_X_LAT, LUNAR_X_LON, LUNAR_X_SUN_ALTITUDE
    ):
        finish = begin + duration
        best, moon_alt = _best_visible_time(begin, finish, location)
        events.append(
            {
                'start': _utc_iso(begin),
                'end': _utc_iso(finish),
                'visible': best is not None,
                'best_time': _utc_iso(best) if best is not None else None,
                'best_moon_altitude_deg': round(moon_alt, 1) if moon_alt is not None else None,
            }
        )
    return events


def _observing_instant(now: Time, location: EarthLocation) -> tuple[Time, bool]:
    """When to describe the Moon tonight: now if it is up in a dark enough sky, otherwise the
    first such moment of the next 24 hours, otherwise now (and False)."""
    times: Any = cast(Any, now) + np.arange(0, 24 * 4 + 1) * 15 * u.min
    moon_alt, sun_alt = _moon_and_sun_altitudes(times, location)
    ok = np.flatnonzero((moon_alt >= _EFFECT_MIN_MOON_ALT_DEG) & (sun_alt <= _EFFECT_MAX_SUN_ALT_DEG))
    if ok.size == 0:
        return now, False
    return cast(Time, times[int(ok[0])]), True


def build_moon_tonight(
    latitude: float, longitude: float, elevation: float = 0.0, now: datetime | None = None
) -> dict[str, Any]:
    """Colongitude, libration and terminator features for tonight, plus the next Lunar X and V.

    ``now`` is a naive UTC datetime (defaults to the current time).
    """
    location = EarthLocation(lat=latitude * u.deg, lon=longitude * u.deg, height=elevation * u.m)
    start: Time = Time(now if now is not None else datetime.now(UTC).replace(tzinfo=None), scale='utc')
    instant, moon_up = _observing_instant(start, location)
    raw = selenographic_state(instant)
    state = {key: float(values[0]) for key, values in raw.items()}
    return {
        'time': _utc_iso(instant),
        'moon_up': moon_up,
        'colongitude_deg': round(state['colongitude'], 2),
        'subsolar_lat_deg': round(state['subsolar_lat'], 2),
        'libration_lon_deg': round(state['libration_lon'], 2),
        'libration_lat_deg': round(state['libration_lat'], 2),
        # Waxing (colongitude 270 -> 90 through 0): the morning terminator is the one on view.
        'terminator': 'evening' if 90.0 <= state['colongitude'] < 270.0 else 'morning',
        'features': terminator_features(state, load_lunar_features()),
        'lunar_x': lunar_x_events(start, 35.0, location),
    }
