"""The planetary score: forecast seeing, brought down to the height of each planet."""

from datetime import UTC, datetime, timedelta

import pytest

from astroweather import planetary_score as ps
from astroweather.planets_tonight import build_planets_tonight

PARIS = (48.85, 2.35, 50.0)
# Jupiter is near opposition: up all night
EVENING = datetime(2027, 1, 23, 18, 0, tzinfo=UTC)


def _report(*points):
    """A cached forecast: ``(hours after EVENING, seeing class, cloud class)``."""
    return {
        'forecast': [
            {'time': (EVENING + timedelta(hours=hours)).isoformat(), 'seeing': seeing, 'cloudcover': clouds}
            for hours, seeing, clouds in points
        ]
    }


@pytest.fixture(scope='module')
def planets():
    return build_planets_tonight(*PARIS, now=EVENING.replace(tzinfo=None))['planets']


def _jupiter(planets, report, now=EVENING):
    return ps.planetary_scores(planets, report, *PARIS, now=now)['jupiter']


@pytest.mark.parametrize('altitude, expected', [(90, 1.0), (60, 1.154), (30, 1.994), (10, 5.59)])
def test_airmass(altitude, expected):
    """Kasten and Young's table values."""
    assert ps.airmass(altitude) == pytest.approx(expected, abs=0.01)


def test_seeing_gets_worse_towards_the_horizon():
    assert ps.seeing_at(1.0, 90) == pytest.approx(1.0, abs=0.001)
    assert ps.seeing_at(1.0, 30) == pytest.approx(2**0.6, abs=0.01)


def test_the_scale_goes_from_0_to_10_and_stops_there():
    assert [ps.score(value) for value in (0.3, 0.6, 3.0, 6.0)] == [10.0, 10.0, 0.0, 0.0]
    # Logarithmic: the geometric middle of both ends is worth half
    assert ps.score((0.6 * 3.0) ** 0.5) == 5.0
    values = [ps.score(arcsec / 10.0) for arcsec in range(6, 31)]
    assert values == sorted(values, reverse=True)


def test_the_best_moment_is_high_in_steady_air(planets):
    """Same air all night: the best moment is when Jupiter is highest."""
    found = _jupiter(planets, _report(*[(hours, 3, 1) for hours in range(0, 15, 3)]))
    jupiter = next(planet for planet in planets if planet['id'] == 'jupiter')
    gap = datetime.fromisoformat(found['time']) - datetime.fromisoformat(jupiter['best_time'])
    assert abs(gap) <= timedelta(minutes=15)
    assert found['altitude_deg'] == pytest.approx(jupiter['max_altitude_deg'], abs=0.2)
    assert found['score'] == ps.score(ps.seeing_at(0.875, found['altitude_deg']))
    assert found['cloudy'] is False


def test_steadier_air_wins_over_a_few_degrees(planets):
    steady_late = [(0, 6, 1), (3, 6, 1), (6, 6, 1), (9, 2, 1), (12, 6, 1)]
    found = _jupiter(planets, _report(*steady_late))
    assert abs(datetime.fromisoformat(found['time']) - (EVENING + timedelta(hours=9))) <= timedelta(minutes=90)


def test_a_covered_sky_comes_last_and_is_told(planets):
    """A clear hour with poor seeing is worth more than a perfect one behind clouds."""
    found = _jupiter(planets, _report((3, 1, 9), (6, 6, 2), (9, 1, 9)))
    assert abs(datetime.fromisoformat(found['time']) - (EVENING + timedelta(hours=6))) <= timedelta(minutes=90)
    assert found['cloudy'] is False
    assert _jupiter(planets, _report((6, 2, ps.CLOUDY_CLASS)))['cloudy'] is True


def test_the_past_of_the_night_does_not_count(planets):
    report = _report(*[(hours, 2 if hours < 6 else 6, 1) for hours in range(0, 15, 3)])
    now = EVENING + timedelta(hours=7)
    found = _jupiter(planets, report, now=now)
    assert datetime.fromisoformat(found['time']) >= now
    assert found['score'] < _jupiter(planets, report)['score']


def test_no_score_without_a_forecast_for_the_night(planets):
    """Never a made-up value: no report, unusable points, or a forecast for another day."""
    for report in (None, {}, {'forecast': []}, {'forecast': [{'time': 'x', 'seeing': 2}, {'seeing': 2}]}):
        assert set(ps.planetary_scores(planets, report, *PARIS, now=EVENING).values()) == {None}
    assert _jupiter(planets, _report((6, 99, 1))) is None
    assert _jupiter(planets, _report((72, 2, 1))) is None


def test_a_planet_too_low_has_no_score(planets):
    scores = ps.planetary_scores(planets, _report((0, 2, 1), (3, 2, 1), (6, 2, 1)), *PARIS, now=EVENING)
    hidden = [planet['id'] for planet in planets if not planet['visible']]
    assert hidden and all(scores[name] is None for name in hidden)
    assert set(scores) == {planet['id'] for planet in planets}
