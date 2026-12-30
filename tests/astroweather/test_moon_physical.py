"""Tests for astroweather.moon_physical: illumination, colongitude, libration, terminator features, Lunar X.

Reference values:
- JPL Horizons, target 301 (Moon), geocentric (500@399), quantities 14 (ObsSub-LON/LAT) and
  15 (SunSub-LON/LAT), MOON_ME frame, east longitude positive, 00:00 UT; fetched 2026-12-13.
- JPL Horizons, same target and centre, quantity 10 (illuminated percentage); fetched 2026-12-30.
- ALPO Lunar Section, The Lunar Observer: Lunar X and V on 2025-07-03 00:15 UT (August 2025
  issue, quoting its prediction table) and on 2025-12-26 at 8:15 pm New York time, i.e.
  2025-12-27 01:15 UT (January 2026 issue), when it was imaged from the Sarasota area (Florida)
  with the Moon 42 deg high.
"""

from datetime import datetime

import astropy.units as u
import numpy as np
import pytest
from astropy.coordinates import EarthLocation
from astropy.time import Time

from astroweather import moon_physical as mp

# date, sub-Earth lon, sub-Earth lat, sub-solar lon, sub-solar lat (degrees)
HORIZONS_2026 = [
    ('2026-01-01', 358.716549, -6.556142, 32.519634, -1.346422),
    ('2026-02-07', 4.586048, 4.481765, 302.832130, -0.548010),
    ('2026-03-16', 354.322953, 2.532535, 212.433687, 0.430278),
    ('2026-04-22', 3.717273, -5.890368, 121.173910, 1.240608),
    ('2026-05-29', 3.494590, 6.073471, 29.498913, 1.581874),
    ('2026-07-05', 353.466590, -0.900445, 297.526723, 1.188714),
    ('2026-08-11', 1.657290, -3.910195, 205.298889, 0.296544),
    ('2026-09-17', 3.060682, 6.784840, 113.340855, -0.672204),
    ('2026-10-24', 354.063697, -3.740035, 22.343899, -1.375430),
    ('2026-11-30', 6.091614, -0.236717, 292.219304, -1.477058),
]
# UTC time, illuminated percentage
HORIZONS_ILLUMINATION = [
    ('2026-01-01 00:00', 91.39877),
    ('2026-02-07 00:00', 73.55217),
    ('2026-03-16 00:00', 10.71515),
    ('2026-04-22 00:00', 26.96214),
    ('2026-05-29 00:00', 94.81482),
    ('2026-07-05 00:00', 77.97735),
    ('2026-08-11 00:00', 4.28600),
    ('2026-08-12 17:37', 0.00614),  # New Moon, solar eclipse
    ('2026-08-28 04:19', 99.99835),  # Full Moon, lunar eclipse
    ('2026-09-17 00:00', 32.72270),
    ('2026-10-24 00:00', 94.00391),
    ('2026-11-30 00:00', 63.88954),
]
# Two hundredths of a degree: about two minutes of colongitude motion.
TOLERANCE_DEG = 0.02


def _angle_diff(a: float, b: float) -> float:
    return float((a - b + 180.0) % 360.0 - 180.0)


@pytest.mark.parametrize(('moment', 'percent'), HORIZONS_ILLUMINATION)
def test_moon_illumination_matches_jpl_horizons(moment, percent):
    """The illuminated fraction agrees with JPL Horizons to a hundredth of a percent."""
    fraction = mp.moon_illumination(Time(moment))
    assert isinstance(fraction, float)
    assert fraction * 100.0 == pytest.approx(percent, abs=0.01)


@pytest.mark.parametrize(('date', 'obs_lon', 'obs_lat', 'sun_lon', 'sun_lat'), HORIZONS_2026)
def test_selenographic_state_matches_jpl_horizons(date, obs_lon, obs_lat, sun_lon, sun_lat):
    """Libration (sub-Earth point) and sub-solar point agree with JPL Horizons."""
    state = mp.selenographic_state(Time(f'{date} 00:00', scale='utc'))
    assert abs(_angle_diff(state['libration_lon'][0], obs_lon)) < TOLERANCE_DEG
    assert abs(state['libration_lat'][0] - obs_lat) < TOLERANCE_DEG
    assert abs(_angle_diff(state['subsolar_lon'][0], sun_lon)) < TOLERANCE_DEG
    assert abs(state['subsolar_lat'][0] - sun_lat) < TOLERANCE_DEG


def test_colongitude_is_ninety_minus_the_subsolar_longitude():
    """c0 = 90 - l0, folded into [0, 360) (Meeus, ch. 53)."""
    state = mp.selenographic_state(Time(['2026-01-01', '2026-02-07'], scale='utc'))
    expected = (90.0 - state['subsolar_lon']) % 360.0
    assert np.allclose(state['colongitude'], expected)
    assert np.all((state['colongitude'] >= 0) & (state['colongitude'] < 360))


def test_moon_orientation_is_vectorised():
    """The IAU model returns one pole and prime meridian per time."""
    ra, dec, pm = mp.moon_orientation(Time(['2026-01-01', '2026-06-01', '2026-12-01'], scale='utc'))
    assert ra.shape == dec.shape == pm.shape == (3,)
    assert np.all(np.abs(ra - 270.0) < 5.0)
    assert np.all(np.abs(dec - 66.5) < 2.0)


class TestLocalSunAltitude:
    def test_zero_on_the_morning_terminator_at_the_equator(self):
        """At colongitude c0 the Sun rises at longitude -c0 on the equator."""
        assert mp.local_sun_altitude(0.0, -30.0, 30.0, 0.0) == pytest.approx(0.0, abs=1e-9)

    def test_ninety_at_the_subsolar_point(self):
        """The Sun is at the zenith of the sub-solar point (longitude 90 - c0)."""
        assert mp.local_sun_altitude(1.5, 60.0, 30.0, 1.5) == pytest.approx(90.0, abs=1e-6)

    def test_sun_latitude_lowers_the_sun_in_the_other_hemisphere(self):
        """With the Sun north of the lunar equator, a southern point sees it lower."""
        north_sun = mp.local_sun_altitude(-25.0, 1.0, 358.0, 1.5)
        equator_sun = mp.local_sun_altitude(-25.0, 1.0, 358.0, 0.0)
        assert north_sun < equator_sun


class TestLunarX:
    @pytest.mark.parametrize(
        ('start', 'end', 'published'),
        [
            ('2025-06-28', '2025-07-06', '2025-07-03 00:15'),
            ('2025-12-22', '2025-12-30', '2025-12-27 01:15'),
        ],
    )
    def test_matches_the_alpo_predictions(self, start, end, published):
        """The X appears within 20 minutes of the time the ALPO Lunar Section published."""
        crossings = mp.sunrise_crossings(
            Time(start), Time(end), mp.LUNAR_X_LAT, mp.LUNAR_X_LON, mp.LUNAR_X_SUN_ALTITUDE
        )
        assert len(crossings) == 1
        assert abs(float((crossings[0] - Time(published)).to_value(u.min))) < 20

    def test_generic_altitude_matches_colongitude_358_with_the_sun_on_the_equator(self):
        """The fixed Sun altitude is the one the X point has at c0 = 358.0, b0 = 0."""
        assert mp.LUNAR_X_SUN_ALTITUDE == pytest.approx(
            mp.local_sun_altitude(mp.LUNAR_X_LAT, mp.LUNAR_X_LON, 358.0, 0.0)
        )

    def test_one_appearance_per_lunation(self):
        """Over three months the X appears three times, about 29.5 days apart."""
        crossings = mp.sunrise_crossings(
            Time('2026-01-01'), Time('2026-04-01'), mp.LUNAR_X_LAT, mp.LUNAR_X_LON, mp.LUNAR_X_SUN_ALTITUDE
        )
        assert len(crossings) == 3
        gaps = [float((b - a).to_value(u.day)) for a, b in zip(crossings, crossings[1:], strict=False)]
        assert all(29.0 < gap < 30.2 for gap in gaps)

    def test_a_coarse_step_still_finds_the_published_appearance(self):
        """Sampled every two days instead of six hours, the crossing is refined to the same instant."""
        crossings = mp.sunrise_crossings(
            Time('2025-06-28'), Time('2025-07-08'), mp.LUNAR_X_LAT, mp.LUNAR_X_LON, mp.LUNAR_X_SUN_ALTITUDE, 48.0
        )
        assert len(crossings) == 1
        assert abs(float((crossings[0] - Time('2025-07-03 00:15')).to_value(u.min))) < 20

    def test_a_capped_refinement_returns_its_best_estimate(self, monkeypatch):
        """Stopped after one secant step, the crossing is still placed within minutes."""
        monkeypatch.setattr(mp, '_SECANT_STEPS', 1)
        crossings = mp.sunrise_crossings(
            Time('2025-06-28'), Time('2025-07-06'), mp.LUNAR_X_LAT, mp.LUNAR_X_LON, mp.LUNAR_X_SUN_ALTITUDE
        )
        assert len(crossings) == 1
        assert abs(float((crossings[0] - Time('2025-07-03 00:15')).to_value(u.min))) < 30

    def test_an_appearance_under_way_at_the_start_is_listed(self):
        """Started an hour before the asked time, the X is still on: it is listed."""
        florida = EarthLocation(lat=27.34 * u.deg, lon=-82.53 * u.deg, height=5 * u.m)
        events = mp.lunar_x_events(Time('2025-12-27 02:15'), 1.0, florida)
        assert len(events) == 1 and events[0]['start'].startswith('2025-12-27T01:')

    def test_empty_span_has_no_crossing(self):
        """A span that ends before it starts yields nothing."""
        assert mp.sunrise_crossings(Time('2026-01-02'), Time('2026-01-01'), 0.0, 0.0, 0.0) == []

    def test_visible_where_it_was_observed(self):
        """The December 2025 X was imaged from Florida with the Moon 42 deg high: visible there."""
        florida = EarthLocation(lat=27.34 * u.deg, lon=-82.53 * u.deg, height=5 * u.m)
        events = mp.lunar_x_events(Time('2025-12-26 12:00'), 2.0, florida)
        assert len(events) == 1
        assert events[0]['visible'] is True
        assert events[0]['best_moon_altitude_deg'] >= 30
        assert events[0]['start'].startswith('2025-12-27T01:')

    def test_not_visible_in_daylight(self):
        """The same appearance happens in daylight over Europe: not visible from Paris."""
        paris = EarthLocation(lat=48.85 * u.deg, lon=2.35 * u.deg, height=50 * u.m)
        events = mp.lunar_x_events(Time('2026-12-15 00:00'), 2.0, paris)
        assert len(events) == 1
        assert events[0]['visible'] is False
        assert events[0]['best_time'] is None


class TestTerminatorFeatures:
    FEATURES = [
        {'name': 'Rising big', 'type': 'crater', 'lat': 0.0, 'lon': -25.0, 'diameter_km': 100.0},
        {'name': 'Rising small', 'type': 'crater', 'lat': 0.0, 'lon': -27.0, 'diameter_km': 40.0},
        {'name': 'Sun too high', 'type': 'crater', 'lat': 0.0, 'lon': 10.0, 'diameter_km': 200.0},
        {'name': 'Night side', 'type': 'crater', 'lat': 0.0, 'lon': -40.0, 'diameter_km': 300.0},
        {'name': 'Setting', 'type': 'mountain', 'lat': 0.0, 'lon': 145.0, 'diameter_km': 80.0},
    ]
    STATE = {'colongitude': 30.0, 'subsolar_lat': 0.0, 'libration_lon': 0.0, 'libration_lat': 0.0}

    def test_keeps_low_sun_features_largest_first(self):
        """Only features with the Sun between 0 and 12 deg are listed, the largest first."""
        rows = mp.terminator_features(self.STATE, self.FEATURES)
        assert [row['name'] for row in rows] == ['Rising big', 'Rising small']
        assert rows[0]['sun_altitude_deg'] == pytest.approx(5.0, abs=0.1)
        assert all(row['sunrise'] for row in rows)

    def test_sunset_side_is_flagged(self):
        """Where the Sun is setting (evening terminator at longitude 180 - c0), sunrise is False."""
        setting = [{'name': 'Setting', 'type': 'crater', 'lat': 0.0, 'lon': 55.0, 'diameter_km': 50.0}]
        rows = mp.terminator_features({**self.STATE, 'colongitude': 120.0}, setting)
        assert len(rows) == 1
        assert rows[0]['sunrise'] is False
        assert rows[0]['sun_altitude_deg'] == pytest.approx(5.0, abs=0.1)

    def test_features_near_the_limb_are_left_out(self):
        """A low-Sun feature 85 deg from the disc centre is hidden; libration can bring it in."""
        limb = [{'name': 'Limb', 'type': 'crater', 'lat': 0.0, 'lon': 85.0, 'diameter_km': 50.0}]
        state = {**self.STATE, 'colongitude': 280.0}
        assert mp.terminator_features(state, limb) == []
        rows = mp.terminator_features({**state, 'libration_lon': 10.0}, limb)
        assert [row['name'] for row in rows] == ['Limb']

    def test_limit_and_empty_input(self):
        """The list is capped, and an empty catalogue gives an empty list."""
        assert len(mp.terminator_features(self.STATE, self.FEATURES, limit=1)) == 1
        assert mp.terminator_features(self.STATE, []) == []


def test_vendored_feature_list_is_the_iau_gazetteer_extract():
    """The vendored list holds the near-side IAU names, with their published positions."""
    features = mp.load_lunar_features()
    assert len(features) > 400
    by_name = {feature['name']: feature for feature in features}
    assert by_name['Werner']['lat'] == pytest.approx(-28.0, abs=0.1)
    assert by_name['Werner']['lon'] == pytest.approx(3.3, abs=0.1)
    assert by_name['Copernicus']['type'] == 'crater'
    assert all(-90.0 <= feature['lon'] <= 90.0 for feature in features)


def test_an_unreadable_feature_list_gives_no_features(monkeypatch, tmp_path):
    monkeypatch.setattr(mp, '_features_cache', None)
    monkeypatch.setattr(mp, '_FEATURES_FILE', str(tmp_path / 'missing.json'))
    assert mp.load_lunar_features() == []


class TestBuildMoonTonight:
    def test_midnight_sun_keeps_the_moon_out_of_a_dark_sky(self):
        """At 80 deg N in late June the sky never darkens: described now, flagged not up."""
        data = mp.build_moon_tonight(80.0, 15.0, 0.0, now=datetime(2026, 6, 21, 0, 0))
        assert data['moon_up'] is False
        assert data['time'] == '2026-06-21T00:00:00Z'

    def test_waxing_moon_shows_the_morning_terminator(self):
        """Four days after New Moon: colongitude near 320, sunrise terminator, features listed."""
        data = mp.build_moon_tonight(48.85, 2.35, 50.0, now=datetime(2026, 12, 13, 12, 0))
        assert data['moon_up'] is True
        assert data['terminator'] == 'morning'
        assert 300.0 < data['colongitude_deg'] < 340.0
        assert data['features']
        assert all(feature['sunrise'] for feature in data['features'])
        assert data['lunar_x'] and data['lunar_x'][0]['start'].startswith('2026-12-16')

    def test_waning_moon_shows_the_evening_terminator(self):
        """After Full Moon the terminator on view is the sunset one."""
        data = mp.build_moon_tonight(48.85, 2.35, 50.0, now=datetime(2026, 12, 28, 18, 0))
        assert data['terminator'] == 'evening'
        assert 90.0 <= data['colongitude_deg'] < 270.0
