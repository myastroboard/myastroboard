"""Physical ephemeris of the planets: apparent magnitude, phase, apparent diameter, sub-points.

Positions come from Astronomy Engine. The rest follows primary references:

- Orientation (pole and prime meridian of each planet): IAU WGCCRE 2009 report, coefficients
  from NAIF ``pck00010.tpc`` (the PCK that JPL Horizons uses).
- Radii: the same PCK (equatorial radius; Saturn's polar radius for its ring-tilt conversions).
- Apparent V magnitude: Mallama & Hilton (2018), "Computing apparent planetary magnitudes for
  The Astronomical Almanac", Astronomy and Computing 25, 10-24 - the model JPL Horizons uses.
  The Mars corrections for the effective central meridian and for the season are the tables of
  Mallama (2007), Icarus 192, 404-416, interpolated with Stirling's formula as in that paper.

Checked against JPL Horizons on three dates (2026-12-13, 2027-03-14, 2027-06-13): magnitudes agree
to 0.003 mag, illuminated fraction to 0.02 %, apparent diameter to 0.01 arcsec (see
``tests/astroweather/test_planet_physical.py``).
"""

import math
from dataclasses import dataclass
from typing import Any

from astronomy import KM_PER_AU, Body, EclipticLongitude, HelioVector, Illumination, Time, Vector

# Light travel time across one astronomical unit, in days.
_LIGHT_DAYS_PER_AU = 0.0057755183


@dataclass(frozen=True)
class PlanetModel:
    """IAU orientation and size of one planet (``pck00010.tpc``)."""

    body: Body
    equatorial_radius_km: float
    polar_radius_km: float
    pole_ra: tuple[float, float]  # degrees, degrees per Julian century
    pole_dec: tuple[float, float]
    prime_meridian: tuple[float, float]  # degrees, degrees per day


PLANETS: dict[str, PlanetModel] = {
    'mercury': PlanetModel(
        Body.Mercury, 2439.7, 2439.7, (281.0097, -0.0328), (61.4143, -0.0049), (329.5469, 6.1385025)
    ),
    'venus': PlanetModel(Body.Venus, 6051.8, 6051.8, (272.76, 0.0), (67.16, 0.0), (160.20, -1.4813688)),
    'mars': PlanetModel(
        Body.Mars, 3396.19, 3376.20, (317.68143, -0.1061), (52.88650, -0.0609), (176.630, 350.89198226)
    ),
    'jupiter': PlanetModel(
        Body.Jupiter, 71492.0, 66854.0, (268.056595, -0.006499), (64.495303, 0.002413), (284.95, 870.536)
    ),
    'saturn': PlanetModel(Body.Saturn, 60268.0, 54364.0, (40.589, -0.036), (83.537, -0.004), (38.90, 810.7939024)),
    'uranus': PlanetModel(Body.Uranus, 25559.0, 24973.0, (257.311, 0.0), (-15.175, 0.0), (203.81, -501.1600928)),
    # Neptune's periodic pole terms (0.7 deg at most) are left out: no value shown depends on its orientation.
    'neptune': PlanetModel(Body.Neptune, 24764.0, 24341.0, (299.36, 0.0), (43.46, 0.0), (253.18, 536.3128492)),
}

# Mallama (2007) table 6: magnitude correction for the effective central meridian of Mars, every 10 deg
# from -20 to 370 deg (two entries of padding at each end for the 5-point interpolation).
_MARS_ROTATION_CORRECTION = (
    0.024, 0.034, 0.036, 0.045, 0.038, 0.023, 0.015, 0.011, 0.000, -0.012,
    -0.018, -0.036, -0.044, -0.059, -0.060, -0.055, -0.043, -0.041, -0.041, -0.036,
    -0.036, -0.018, -0.038, -0.011, 0.002, 0.004, 0.018, 0.019, 0.035, 0.050,
    0.035, 0.027, 0.037, 0.048, 0.025, 0.022, 0.024, 0.034, 0.036, 0.045,
)  # fmt: skip
# Mallama (2007) table 8: magnitude correction for the Martian season (Ls), same layout.
_MARS_SEASON_CORRECTION = (
    -0.030, -0.017, -0.029, -0.017, -0.014, -0.006, -0.018, -0.020, -0.014, -0.030,
    -0.008, -0.040, -0.024, -0.037, -0.036, -0.032, 0.010, 0.010, -0.001, 0.044,
    0.025, -0.004, -0.016, -0.008, 0.029, -0.054, -0.033, 0.055, 0.017, 0.052,
    0.006, 0.087, 0.006, 0.064, 0.030, 0.019, -0.030, -0.017, -0.029, -0.017,
)  # fmt: skip
# Mallama & Hilton (2018): Ls is Mars' heliocentric ecliptic longitude minus 85 deg.
_MARS_LS_OFFSET_DEG = -85.0
# Uranus flattening, for its planetographic latitudes (Mallama & Hilton eq. 13).
_URANUS_FLATTENING = 0.0022927


def _unit(v: Vector) -> tuple[float, float, float]:
    length = v.Length()
    return (v.x / length, v.y / length, v.z / length)


def _dot(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _normalise(a: tuple[float, float, float]) -> tuple[float, float, float]:
    length = math.sqrt(_dot(a, a))
    return (a[0] / length, a[1] / length, a[2] / length)


def pole_vector(model: PlanetModel, t: Time) -> tuple[float, float, float]:
    """Unit vector of the planet's north pole (IAU) in J2000 equatorial coordinates."""
    centuries = t.tt / 36525.0
    ra = math.radians(model.pole_ra[0] + model.pole_ra[1] * centuries)
    dec = math.radians(model.pole_dec[0] + model.pole_dec[1] * centuries)
    return (math.cos(dec) * math.cos(ra), math.cos(dec) * math.sin(ra), math.sin(dec))


def light_time_state(body: Body, t: Time) -> tuple[Time, Vector, Vector]:
    """The planet as seen from Earth at ``t``: (emission time, geocentric vector, heliocentric vector).

    Vectors are J2000 equatorial, in AU; the planet is taken at the time its light left it.
    """
    earth = HelioVector(Body.Earth, t)
    emitted = t
    helio = HelioVector(body, t)
    for _ in range(3):
        geo = Vector(helio.x - earth.x, helio.y - earth.y, helio.z - earth.z, t)
        emitted = t.AddDays(-geo.Length() * _LIGHT_DAYS_PER_AU)
        helio = HelioVector(body, emitted)
    geo = Vector(helio.x - earth.x, helio.y - earth.y, helio.z - earth.z, t)
    return emitted, geo, helio


def sub_point(model: PlanetModel, emitted: Time, direction: tuple[float, float, float]) -> tuple[float, float]:
    """Planetocentric latitude and west longitude (deg) of the point facing ``direction``.

    ``direction`` is a unit vector from the planet's centre (J2000 equatorial); ``emitted`` the
    planet's own time. West longitude is the IAU convention for these planets (Horizons' too).
    """
    pole = pole_vector(model, emitted)
    node = _normalise(_cross((0.0, 0.0, 1.0), pole))
    w = math.radians((model.prime_meridian[0] + model.prime_meridian[1] * emitted.tt) % 360.0)
    q90 = _cross(pole, node)
    meridian = tuple(math.cos(w) * n + math.sin(w) * q for n, q in zip(node, q90, strict=True))
    meridian = (meridian[0], meridian[1], meridian[2])
    east_axis = _cross(pole, meridian)
    latitude = math.degrees(math.asin(max(-1.0, min(1.0, _dot(direction, pole)))))
    east_longitude = math.degrees(math.atan2(_dot(direction, east_axis), _dot(direction, meridian)))
    return latitude, (-east_longitude) % 360.0


def _stirling(table: tuple[float, ...], angle: float) -> float:
    """Stirling's 5-point interpolation in a 10-deg table padded by two entries at each end."""
    zero = int(angle / 10.0)
    p = angle / 10.0 - zero
    d1 = [table[zero + i + 1] - table[zero + i] for i in range(4)]
    d2 = [d1[i + 1] - d1[i] for i in range(3)]
    d3 = [d2[i + 1] - d2[i] for i in range(2)]
    d4 = d3[1] - d3[0]
    a4 = d4 / 24.0
    a3 = (d3[0] + d3[1]) / 12.0
    a2 = d2[1] / 2.0 - a4
    a1 = (d1[1] + d1[2]) / 2.0 - a3
    return table[zero + 2] + a1 * p + a2 * p * p + a3 * p**3 + a4 * p**4


def _planetographic(latitude_c: float, flattening: float) -> float:
    return math.degrees(math.atan(math.tan(math.radians(latitude_c)) / (1.0 - flattening) ** 2))


def apparent_magnitude(name: str, r: float, delta: float, phase: float, geometry: dict[str, float]) -> float:
    """Apparent V magnitude (Mallama & Hilton 2018) from distances (AU) and phase angle (deg).

    ``geometry`` carries the sub-Earth / sub-Sun points the model needs for Mars, Saturn, Uranus.
    """
    distance = 5.0 * math.log10(r * delta)
    a = phase
    if name == 'mercury':
        return (
            -0.613 + distance + 6.3280e-2 * a - 1.6336e-3 * a**2 + 3.3644e-5 * a**3
            - 3.4265e-7 * a**4 + 1.6893e-9 * a**5 - 3.0334e-12 * a**6
        )  # fmt: skip
    if name == 'venus':
        if a <= 163.7:
            return -4.384 + distance - 1.044e-3 * a + 3.687e-4 * a**2 - 2.814e-6 * a**3 + 8.938e-9 * a**4
        return 236.05828 + distance - 2.81914 * a + 8.39034e-3 * a**2
    if name == 'mars':
        central = (geometry['earth_lon'] + geometry['sun_lon']) / 2.0
        if abs(geometry['earth_lon'] - geometry['sun_lon']) > 180.0:
            central += 180.0
        central %= 360.0
        season = (geometry['helio_lon'] + _MARS_LS_OFFSET_DEG) % 360.0
        corrections = _stirling(_MARS_ROTATION_CORRECTION, central) + _stirling(_MARS_SEASON_CORRECTION, season)
        if a <= 50.0:
            return -1.601 + distance + 2.267e-2 * a - 1.302e-4 * a**2 + corrections
        return -0.367 + distance - 0.02573 * a + 0.0003445 * a**2 + corrections
    if name == 'jupiter':
        # Valid to 12 deg, beyond any phase angle seen from Earth.
        return -9.395 + distance - 3.7e-4 * a + 6.16e-4 * a**2
    if name == 'saturn':
        product = geometry['earth_lat'] * geometry['sun_lat']
        tilt = math.sqrt(product) if product >= 0.0 else 0.0
        # Globe and rings, valid to a 6.5 deg phase angle and a 27 deg tilt: all of Saturn seen from Earth.
        s = math.sin(math.radians(tilt))
        return -8.914 + distance - 1.825 * s + 0.026 * a - 0.378 * s * math.exp(-2.25 * a)
    if name == 'uranus':
        mean_lat = (
            abs(_planetographic(geometry['earth_lat'], _URANUS_FLATTENING))
            + abs(_planetographic(geometry['sun_lat'], _URANUS_FLATTENING))
        ) / 2.0
        value = -7.110 + distance - 8.4e-4 * mean_lat
        return value + (6.587e-3 * a + 1.045e-4 * a**2 if a > 3.1 else 0.0)
    if name == 'neptune':
        # Brightness constant since 2000 (eq. 16); the phase term only past the geocentric range.
        return -7.00 + distance + (7.944e-3 * a + 9.617e-5 * a**2 if a > 1.9 else 0.0)
    raise ValueError(f'Unknown planet: {name}')


def physical_ephemeris(name: str, t: Time) -> dict[str, Any]:
    """Magnitude, illuminated fraction, apparent diameter and distances of a planet at ``t``.

    Saturn also gets its ring tilt as seen from Earth (planetocentric, positive when the north
    face of the rings is on view).
    """
    model = PLANETS[name]
    emitted, geo, helio = light_time_state(model.body, t)
    illumination = Illumination(model.body, t)
    to_earth = _unit(Vector(-geo.x, -geo.y, -geo.z, t))
    to_sun = _unit(Vector(-helio.x, -helio.y, -helio.z, t))
    earth_lat, earth_lon = sub_point(model, emitted, to_earth)
    sun_lat, sun_lon = sub_point(model, emitted, to_sun)
    r = helio.Length()
    delta = geo.Length()
    phase = math.degrees(math.acos(max(-1.0, min(1.0, _dot(to_earth, to_sun)))))
    geometry = {
        'earth_lat': earth_lat,
        'earth_lon': earth_lon,
        'sun_lat': sun_lat,
        'sun_lon': sun_lon,
        'helio_lon': EclipticLongitude(model.body, t),
    }
    result: dict[str, Any] = {
        'magnitude': apparent_magnitude(name, r, delta, phase, geometry),
        'illuminated_percent': illumination.phase_fraction * 100.0,
        'phase_angle_deg': phase,
        'diameter_arcsec': math.degrees(2.0 * math.atan(model.equatorial_radius_km / (delta * KM_PER_AU))) * 3600.0,
        'distance_au': delta,
        'sun_distance_au': r,
        'sub_earth_lat_deg': earth_lat,
        'sub_earth_lon_deg': earth_lon,
        'sub_sun_lat_deg': sun_lat,
        'sub_sun_lon_deg': sun_lon,
    }
    if name == 'saturn':
        result['ring_tilt_deg'] = earth_lat
    return result
