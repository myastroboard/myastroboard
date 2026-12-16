"""Tests for astroweather.planets_tonight: the night window, rise / transit / set and the payload.

Rise, transit and set are checked against JPL Horizons for Greenwich (site 000: 51.4773207 N,
0 E, 67.07 m; retrieved 2026-12-13). Horizons measures rise and set against the ellipsoid horizon,
which a 67 m site sees lowered by its dip: the test passes that height to reproduce them, while the
app uses the flat-horizon almanac convention. Horizons lists the minute after each event.
"""

from datetime import datetime

import pytest
from astronomy import Body, Observer, Refraction, Time

from astroweather import planets_tonight
from astroweather.planets_tonight import build_planets_tonight, night_window, rise_transit_set

GREENWICH = Observer(51.4773207, 0.0, 67.07)
GREENWICH_HEIGHT_M = 67.07

# Rise, transit, set at Greenwich, 2026-12-12 (UTC stamps from Horizons, one-minute steps).
HORIZONS_RTS = {
    Body.Mercury: ('2026-12-12T06:59', '2026-12-12T11:06', '2026-12-12T15:13'),
    Body.Venus: ('2026-12-12T03:44', '2026-12-12T08:53', '2026-12-12T14:02'),
    Body.Mars: ('2026-12-12T22:02', '2026-12-12T05:11', '2026-12-12T12:17'),
    Body.Jupiter: ('2026-12-12T21:17', '2026-12-12T04:35', '2026-12-12T11:49'),
    Body.Saturn: ('2026-12-12T12:59', '2026-12-12T19:08', '2026-12-12T01:20'),
    Body.Uranus: ('2026-12-12T14:40', '2026-12-12T22:38', '2026-12-12T06:40'),
    Body.Neptune: ('2026-12-12T12:42', '2026-12-12T18:43', '2026-12-12T00:48'),
}


def _seconds_before(value: str, stamp: str) -> float:
    computed = datetime.fromisoformat(value.rstrip('Z'))
    reference = datetime.fromisoformat(stamp)
    return (reference - computed).total_seconds()


@pytest.mark.parametrize('body', list(HORIZONS_RTS))
def test_rise_transit_set_match_horizons(body):
    """With Horizons' horizon, every rise, transit and set lands within its one-minute step."""
    anchor = Time.Make(2026, 12, 12, 12, 0, 0)
    events = rise_transit_set(body, GREENWICH, anchor, GREENWICH_HEIGHT_M)
    for computed, stamp in zip((events['rise'], events['transit'], events['set']), HORIZONS_RTS[body], strict=True):
        assert computed is not None
        assert -15.0 <= _seconds_before(computed, stamp) <= 75.0


def test_flat_horizon_rises_later_and_sets_earlier():
    """Without the dip a planet rises a little later and sets a little earlier, transit unchanged."""
    anchor = Time.Make(2026, 12, 12, 12, 0, 0)
    flat = rise_transit_set(Body.Jupiter, GREENWICH, anchor)
    dipped = rise_transit_set(Body.Jupiter, GREENWICH, anchor, GREENWICH_HEIGHT_M)
    assert flat['rise'] > dipped['rise']
    assert flat['set'] < dipped['set']
    assert flat['transit'] == dipped['transit']


def test_circumpolar_planet_has_no_rise_or_set():
    """From the far north in winter a high planet never sets: rise and set are None, transit is not."""
    observer = Observer(78.22, 15.65, 0.0)
    events = rise_transit_set(Body.Uranus, observer, Time.Make(2026, 12, 21, 0, 0, 0))
    assert events['rise'] is None and events['set'] is None
    assert events['transit'] is not None


def test_night_window_from_the_afternoon_is_the_coming_night():
    """In daytime the window is the next civil dusk to the following civil dawn."""
    start, end = night_window(GREENWICH, Time.Make(2026, 12, 12, 13, 0, 0))
    assert start.Utc().hour == 16
    assert end.Utc().day == 13 and end.Utc().hour == 7
    assert planets_tonight.altitude(Body.Sun, GREENWICH, start, Refraction.Airless) == pytest.approx(-6.0, abs=0.01)


def test_night_window_in_the_small_hours_is_the_current_night():
    """At 02:00 the window is the night already under way, from the previous dusk."""
    start, end = night_window(GREENWICH, Time.Make(2026, 12, 13, 2, 0, 0))
    assert start.Utc().day == 12 and start.Utc().hour == 16
    assert end.Utc().day == 13 and end.Utc().hour == 7


def test_no_night_under_the_midnight_sun():
    """North of the Arctic circle at midsummer the Sun never reaches -6 deg: no window."""
    assert night_window(Observer(69.65, 18.96, 0.0), Time.Make(2026, 6, 21, 12, 0, 0)) is None


def test_polar_night_is_capped_at_one_day():
    """In the polar night the window starts now and lasts one day."""
    now = Time.Make(2026, 12, 21, 12, 0, 0)
    start, end = night_window(Observer(78.22, 15.65, 0.0), now)
    assert start.ut == pytest.approx(now.ut)
    assert end.ut - start.ut == pytest.approx(1.0)


def test_last_days_of_the_polar_night_are_capped_at_one_day():
    """At the end of the polar night the next civil dawn is over a day away: the window stops at one day."""
    now = Time.Make(2026, 1, 29, 0, 0, 0)
    start, end = night_window(Observer(78.22, 15.65, 0.0), now)
    assert start.ut == pytest.approx(now.ut)
    assert end.ut - start.ut == pytest.approx(1.0)


@pytest.fixture(scope='module')
def greenwich_night():
    """Payload for Greenwich, built in the afternoon of 2026-12-12."""
    return build_planets_tonight(51.4773207, 0.0, 67.07, now=datetime(2026, 12, 12, 13, 0))


def test_payload_lists_the_seven_planets_in_order(greenwich_night):
    """Mercury to Neptune, in order from the Sun."""
    assert [p['id'] for p in greenwich_night['planets']] == [
        'mercury',
        'venus',
        'mars',
        'jupiter',
        'saturn',
        'uranus',
        'neptune',
    ]
    assert greenwich_night['night']['start'].startswith('2026-12-12T16:')


def test_best_time_is_the_transit_when_it_falls_in_the_night(greenwich_night):
    """Jupiter transits at 04:31 in the night: its best time is within one sampling step of it."""
    jupiter = next(p for p in greenwich_night['planets'] if p['id'] == 'jupiter')
    best = datetime.fromisoformat(jupiter['best_time'].rstrip('Z'))
    transit = datetime.fromisoformat(jupiter['transit'].rstrip('Z'))
    assert abs((best - transit).total_seconds()) <= 600
    assert jupiter['max_altitude_deg'] == pytest.approx(51.8, abs=0.2)
    assert jupiter['visible'] is True
    assert jupiter['visible_from'] < jupiter['best_time'] < jupiter['visible_to']


def test_planet_lost_in_the_twilight_is_not_visible(greenwich_night):
    """Mercury, a few degrees from the Sun, never clears 10 deg while the Sun is below -6 deg."""
    mercury = next(p for p in greenwich_night['planets'] if p['id'] == 'mercury')
    assert mercury['visible'] is False
    assert mercury['visible_from'] is None and mercury['visible_to'] is None
    assert mercury['max_altitude_deg'] < 10.0


def test_saturn_reports_its_ring_tilt_and_face(greenwich_night):
    """Saturn's rings are tilted about 6 deg with their south face on view in December 2026."""
    saturn = next(p for p in greenwich_night['planets'] if p['id'] == 'saturn')
    assert saturn['ring_tilt_deg'] == pytest.approx(6.1, abs=0.2)
    assert saturn['ring_face'] == 'south'


def test_venus_is_a_morning_planet_in_december_2026(greenwich_night):
    """Venus is west of the Sun (a morning object) and a 37 % crescent then."""
    venus = next(p for p in greenwich_night['planets'] if p['id'] == 'venus')
    assert venus['elongation_side'] == 'morning'
    assert venus['illuminated_percent'] == pytest.approx(37.0, abs=1.0)


def test_jupiter_section_lists_the_night_phenomena(greenwich_night):
    """The Jupiter section holds the four moons and the phenomena overlapping the night."""
    section = greenwich_night['jupiter']
    assert {m['moon'] for m in section['moons']} == {'io', 'europa', 'ganymede', 'callisto'}
    night_start = greenwich_night['night']['start']
    night_end = greenwich_night['night']['end']
    for event in section['events']:
        assert (event['end'] is None or event['end'] >= night_start) and (
            event['start'] is None or event['start'] <= night_end
        )
        assert event['visible'] in (True, False)


def test_without_a_night_nothing_is_observable():
    """Under the midnight sun every planet still gets its ephemeris but no night track or phenomena."""
    payload = build_planets_tonight(69.65, 18.96, 0.0, now=datetime(2026, 6, 21, 12, 0))
    assert payload['night'] is None
    assert all(p['visible'] is False and p['best_time'] is None for p in payload['planets'])
    assert payload['jupiter']['events'] == []


def test_defaults_to_the_current_time():
    """Called without ``now`` the payload is built for the present moment."""
    payload = build_planets_tonight(51.4773207, 0.0)
    assert payload['time'][:4] >= '2026'
