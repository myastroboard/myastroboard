"""Tests for astroweather.planet_physical: magnitudes, phases, diameters and sub-points of the planets.

Reference values are JPL Horizons observer tables (geocentric, 00:00 UT), retrieved 2026-12-13:
APmag (Mallama & Hilton 2018), Illu%, Ang-diam, and the sub-observer / sub-solar points.
"""

import math

import pytest
from astronomy import Time

from astroweather import planet_physical
from astroweather.planet_physical import apparent_magnitude, physical_ephemeris

# (planet, (year, month, day), APmag, Illu%, Ang-diam arcsec) from JPL Horizons.
HORIZONS_PHYSICAL = [
    ('mercury', (2026, 12, 13), -0.708, 95.55386, 4.890695),
    ('mercury', (2027, 3, 14), 0.305, 48.95068, 7.707559),
    ('mercury', (2027, 6, 13), 2.792, 8.15166, 11.29167),
    ('venus', (2026, 12, 13), -4.772, 36.95634, 32.65558),
    ('venus', (2027, 3, 14), -4.010, 76.90308, 14.21489),
    ('venus', (2027, 6, 13), -3.872, 95.92112, 10.18408),
    ('mars', (2026, 12, 13), 0.234, 90.65518, 8.729947),
    ('mars', (2027, 3, 14), -0.796, 97.68159, 12.82587),
    ('mars', (2027, 6, 13), 0.822, 89.24064, 6.554707),
    ('jupiter', (2026, 12, 13), -2.276, 99.28209, 40.61741),
    ('jupiter', (2027, 3, 14), -2.459, 99.71886, 43.70864),
    ('jupiter', (2027, 6, 13), -1.868, 99.32359, 33.92839),
    ('saturn', (2026, 12, 13), 0.662, 99.74920, 18.30638),
    ('saturn', (2027, 3, 14), 0.764, 99.96229, 16.13106),
    ('saturn', (2027, 6, 13), 0.658, 99.79398, 16.82496),
    ('uranus', (2026, 12, 13), 5.604, 99.99388, 3.811993),
    ('uranus', (2027, 3, 14), 5.745, 99.94290, 3.569458),
    ('uranus', (2027, 6, 13), 5.809, 99.99535, 3.459464),
    ('neptune', (2026, 12, 13), 7.739, 99.97380, 2.300912),
    ('neptune', (2027, 3, 14), 7.823, 99.99907, 2.213525),
    ('neptune', (2027, 6, 13), 7.770, 99.97292, 2.267761),
]

# Mars from JPL Horizons: ObsSub-LON, SunSub-LON (west, deg).
HORIZONS_MARS_LONGITUDES = [
    ((2026, 12, 13), 57.051195, 93.558073),
    ((2027, 3, 14), 322.081877, 304.075200),
    ((2027, 6, 13), 191.411516, 149.459773),
]

# Saturn from JPL Horizons: ObsSub-LAT and SunSub-LAT (planetodetic, deg).
HORIZONS_SATURN_LATITUDES = [
    ((2026, 12, 13), -7.487990, -10.683985),
    ((2027, 3, 14), -11.384779, -12.296314),
    ((2027, 6, 13), -16.554893, -13.881130),
]


def _time(date: tuple[int, int, int]) -> Time:
    return Time.Make(date[0], date[1], date[2], 0, 0, 0)


def _planetocentric(latitude: float, polar: float, equatorial: float) -> float:
    return math.degrees(math.atan((polar / equatorial) ** 2 * math.tan(math.radians(latitude))))


@pytest.mark.parametrize(('name', 'date', 'magnitude', 'illuminated', 'diameter'), HORIZONS_PHYSICAL)
def test_physical_ephemeris_matches_horizons(name, date, magnitude, illuminated, diameter):
    """Magnitude, illuminated fraction and apparent diameter agree with JPL Horizons."""
    result = physical_ephemeris(name, _time(date))
    assert result['magnitude'] == pytest.approx(magnitude, abs=0.005)
    assert result['illuminated_percent'] == pytest.approx(illuminated, abs=0.03)
    assert result['diameter_arcsec'] == pytest.approx(diameter, abs=0.01)


@pytest.mark.parametrize(('date', 'earth_lon', 'sun_lon'), HORIZONS_MARS_LONGITUDES)
def test_mars_sub_longitudes_match_horizons(date, earth_lon, sun_lon):
    """The sub-Earth and sub-solar longitudes that drive the Mars magnitude agree with Horizons."""
    result = physical_ephemeris('mars', _time(date))
    assert result['sub_earth_lon_deg'] == pytest.approx(earth_lon, abs=0.05)
    assert result['sub_sun_lon_deg'] == pytest.approx(sun_lon, abs=0.05)


@pytest.mark.parametrize(('date', 'earth_lat', 'sun_lat'), HORIZONS_SATURN_LATITUDES)
def test_saturn_ring_tilt_matches_horizons(date, earth_lat, sun_lat):
    """Saturn's ring tilt is the planetocentric sub-Earth latitude, south face on view when negative."""
    model = planet_physical.PLANETS['saturn']
    result = physical_ephemeris('saturn', _time(date))
    expected_earth = _planetocentric(earth_lat, model.polar_radius_km, model.equatorial_radius_km)
    expected_sun = _planetocentric(sun_lat, model.polar_radius_km, model.equatorial_radius_km)
    assert result['ring_tilt_deg'] == pytest.approx(expected_earth, abs=0.02)
    assert result['ring_tilt_deg'] < 0.0
    assert result['sub_sun_lat_deg'] == pytest.approx(expected_sun, abs=0.02)


def test_mars_magnitude_with_horizons_geometry():
    """The Mars model, fed Horizons' own geometry, gives Horizons' magnitude to the thousandth."""
    geometry = {'earth_lon': 57.051195, 'sun_lon': 93.558073, 'helio_lon': 119.9317, 'earth_lat': 0.0, 'sun_lat': 0.0}
    value = apparent_magnitude('mars', 1.633557294523, 1.07277853039978, 35.6013, geometry)
    assert value == pytest.approx(0.234, abs=0.001)


def test_mars_central_meridian_wraps_across_zero():
    """Sub-Earth and sub-solar longitudes on either side of 0 deg average across the wrap, not across 180."""
    near = {'earth_lon': 355.0, 'sun_lon': 5.0, 'helio_lon': 85.0, 'earth_lat': 0.0, 'sun_lat': 0.0}
    same = {'earth_lon': 0.0, 'sun_lon': 0.0, 'helio_lon': 85.0, 'earth_lat': 0.0, 'sun_lat': 0.0}
    assert apparent_magnitude('mars', 1.5, 1.0, 10.0, near) == pytest.approx(
        apparent_magnitude('mars', 1.5, 1.0, 10.0, same), abs=1e-9
    )


def test_mars_beyond_fifty_degrees_uses_the_large_phase_curve():
    """Past a 50 deg phase angle Mars follows the second curve, which joins the first at the limit."""
    geometry = {'earth_lon': 100.0, 'sun_lon': 100.0, 'helio_lon': 200.0, 'earth_lat': 0.0, 'sun_lat': 0.0}
    below = apparent_magnitude('mars', 1.5, 1.0, 50.0, geometry)
    above = apparent_magnitude('mars', 1.5, 1.0, 50.0001, geometry)
    assert above == pytest.approx(below, abs=0.01)


def test_venus_past_its_inflection_uses_the_crescent_curve():
    """Venus beyond a 163.7 deg phase angle uses the crescent formula, which stays continuous."""
    below = apparent_magnitude('venus', 0.72, 0.27, 163.7, {})
    above = apparent_magnitude('venus', 0.72, 0.27, 163.7001, {})
    assert above == pytest.approx(below, abs=0.02)


def test_saturn_rings_lit_from_the_other_side_add_nothing():
    """Earth and Sun on opposite sides of the ring plane: the rings add no light."""
    opposite = apparent_magnitude('saturn', 9.5, 8.5, 3.0, {'earth_lat': 2.0, 'sun_lat': -1.0})
    edge_on = apparent_magnitude('saturn', 9.5, 8.5, 3.0, {'earth_lat': 0.0, 'sun_lat': 0.0})
    assert opposite == pytest.approx(edge_on, abs=1e-9)


def test_uranus_and_neptune_ignore_small_phase_angles():
    """The giant-planet phase terms only start past the largest phase angle seen from Earth."""
    poles = {'earth_lat': 70.0, 'sun_lat': 70.0}
    assert apparent_magnitude('uranus', 19.4, 18.5, 3.0, poles) == pytest.approx(
        apparent_magnitude('uranus', 19.4, 18.5, 0.0, poles), abs=1e-9
    )
    assert apparent_magnitude('uranus', 19.4, 18.5, 3.2, poles) > apparent_magnitude('uranus', 19.4, 18.5, 3.0, poles)
    assert apparent_magnitude('neptune', 29.9, 29.0, 1.9, {}) == pytest.approx(
        apparent_magnitude('neptune', 29.9, 29.0, 0.0, {}), abs=1e-9
    )
    assert apparent_magnitude('neptune', 29.9, 29.0, 2.0, {}) > apparent_magnitude('neptune', 29.9, 29.0, 1.9, {})


def test_unknown_planet_is_rejected():
    """Asking for a body outside the model raises instead of returning an invented value."""
    with pytest.raises(ValueError):
        apparent_magnitude('pluto', 39.0, 38.0, 1.0, {})


def test_only_saturn_carries_a_ring_tilt():
    """The ring tilt is reported for Saturn alone."""
    t = _time((2026, 12, 13))
    assert 'ring_tilt_deg' in physical_ephemeris('saturn', t)
    assert 'ring_tilt_deg' not in physical_ephemeris('jupiter', t)
