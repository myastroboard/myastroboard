"""Tests for astroweather.jupiter_moons: Galilean moon positions and phenomena.

Reference: JPL Horizons satellite visibility codes (quantity 12, one-minute steps, retrieved
2026-12-13), geocentric for transits, occultations and eclipses, and seen from the Sun for shadow
transits. Horizons lists the first minute in the new state, so a contact falls within the minute
before that stamp.
"""

import math
from datetime import UTC, datetime

import pytest
from astronomy import Body, Time

from astroweather import jupiter_moons
from astroweather.planet_physical import light_time_state, physical_ephemeris

_LIGHT_DAYS_PER_AU = 0.0057755183

# (moon, phenomenon, start stamp, end stamp), UTC, from Horizons as seen from Earth.
HORIZONS_EARTH = [
    ('io', 'transit', (12, 13, 16, 59), (12, 13, 19, 20)),
    ('io', 'eclipse', (12, 14, 13, 4), (12, 14, 15, 26)),
    ('io', 'occultation', (12, 14, 14, 12), (12, 14, 16, 34)),
    ('io', 'transit', (12, 15, 11, 26), (12, 15, 13, 47)),
    ('europa', 'eclipse', (12, 13, 14, 17), (12, 13, 17, 12)),
    ('europa', 'occultation', (12, 13, 16, 32), (12, 13, 19, 26)),
    ('europa', 'transit', (12, 15, 11, 7), (12, 15, 14, 4)),
    ('ganymede', 'eclipse', (12, 13, 11, 6), (12, 13, 14, 51)),
    ('ganymede', 'occultation', (12, 13, 15, 43), (12, 13, 19, 30)),
]

# Angular separation moon - Jupiter centre (arcsec) from Horizons, at two instants.
HORIZONS_SEPARATIONS = [
    ((12, 13, 4, 31), {'io': 107.8800, 'europa': 160.4431, 'ganymede': 139.6843, 'callisto': 259.0052}),
    ((12, 14, 22, 0), {'io': 99.8022, 'europa': 167.9468, 'ganymede': 263.0819, 'callisto': 491.9541}),
]

# (moon, start stamp, end stamp), UTC, moon transiting the disc as seen from the Sun (its shadow).
HORIZONS_FROM_SUN = [
    ('io', (12, 13, 15, 55), (12, 13, 18, 17)),
    ('io', (12, 15, 10, 24), (12, 15, 12, 45)),
    ('europa', (12, 15, 8, 53), (12, 15, 11, 51)),
]


def _stamp(value: tuple[int, int, int, int]) -> Time:
    return Time.Make(2026, value[0], value[1], value[2], value[3], 0)


@pytest.fixture(scope='module')
def phenomena():
    """Phenomena of 2026-12-13 to 2026-12-16, computed once."""
    return jupiter_moons.find_phenomena(Time.Make(2026, 12, 13, 0, 0, 0), Time.Make(2026, 12, 16, 0, 0, 0))


def _find(phenomena, moon: str, kind: str, near: Time):
    matches = [e for e in phenomena if e['moon'] == moon and e['type'] == kind and e['start'] is not None]
    return min(matches, key=lambda e: abs(e['start'].ut - near.ut))


def _within_minute_before(value: Time, stamp: Time) -> bool:
    seconds = (stamp.ut - value.ut) * 86400.0
    return -15.0 <= seconds <= 75.0


@pytest.mark.parametrize(('moon', 'kind', 'start', 'end'), HORIZONS_EARTH)
def test_contacts_match_horizons(phenomena, moon, kind, start, end):
    """Transit, occultation and eclipse contacts fall within Horizons' one-minute step."""
    event = _find(phenomena, moon, kind, _stamp(start))
    assert _within_minute_before(event['start'], _stamp(start))
    assert _within_minute_before(event['end'], _stamp(end))


@pytest.mark.parametrize(('moon', 'start', 'end'), HORIZONS_FROM_SUN)
def test_shadow_transits_match_horizons_seen_from_the_sun(phenomena, moon, start, end):
    """A shadow transit is the moon crossing the disc seen from the Sun, moved to Earth's light time."""

    def to_earth(stamp: Time) -> Time:
        _emitted, geo, helio = light_time_state(Body.Jupiter, stamp)
        return stamp.AddDays((geo.Length() - helio.Length()) * _LIGHT_DAYS_PER_AU)

    expected_start, expected_end = to_earth(_stamp(start)), to_earth(_stamp(end))
    event = _find(phenomena, moon, 'shadow', expected_start)
    assert _within_minute_before(event['start'], expected_start)
    assert _within_minute_before(event['end'], expected_end)


def test_every_phenomenon_found_is_a_horizons_one(phenomena):
    """No phenomenon is invented: the three days hold exactly the Horizons list."""
    assert len(phenomena) == len(HORIZONS_EARTH) + len(HORIZONS_FROM_SUN)


def test_phenomena_are_sorted_by_start(phenomena):
    """The list comes back in chronological order."""
    starts = [e['start'].ut for e in phenomena]
    assert starts == sorted(starts)


def test_phenomenon_in_progress_at_the_edges_is_open():
    """A transit already under way at the start, or still under way at the end, has no start or end."""
    in_transit = Time.Make(2026, 12, 13, 18, 0, 0)
    events = jupiter_moons.find_phenomena(in_transit, in_transit.AddDays(0.01))
    transit = next(e for e in events if e['moon'] == 'io' and e['type'] == 'transit')
    assert transit['start'] is None
    assert transit['end'] is None


def test_states_late_in_a_transit():
    """Late in its transit, after its shadow has left the disc, Io is only in front of the disc."""
    states = jupiter_moons.phenomena_states(Time.Make(2026, 12, 13, 19, 0, 0))
    assert states['io'] == {'transit': True, 'occultation': False, 'shadow': False, 'eclipse': False}


def test_states_with_moon_and_shadow_on_the_disc():
    """Io and its shadow can cross the disc together."""
    states = jupiter_moons.phenomena_states(Time.Make(2026, 12, 13, 18, 0, 0))
    assert states['io']['transit'] is True
    assert states['io']['shadow'] is True


@pytest.mark.parametrize(('stamp', 'separations'), HORIZONS_SEPARATIONS)
def test_positions_match_horizons_separations(stamp, separations):
    """Each moon's distance from Jupiter on the sky agrees with Horizons to 0.6 arcsec (0.25 %)."""
    t = _stamp(stamp)
    radius_arcsec = physical_ephemeris('jupiter', t)['diameter_arcsec'] / 2.0
    for position in jupiter_moons.moon_positions(t):
        distance = (position['x'] ** 2 + position['y'] ** 2) ** 0.5 * radius_arcsec
        assert distance == pytest.approx(separations[position['moon']], abs=0.6)


def test_positions_lie_along_jupiters_equator():
    """Drawn on Jupiter's own axes, the moons stay within a couple of radii of its equator."""
    positions = jupiter_moons.moon_positions(_stamp((12, 13, 4, 31)))
    assert all(abs(p['y']) < 2.0 for p in positions)
    west_or_east = {p['moon']: p['x'] > 0 for p in positions}
    assert west_or_east['io'] != west_or_east['europa']


def test_positions_put_a_transiting_moon_on_the_disc():
    """During a transit the moon sits inside one Jupiter radius, in front of the planet."""
    positions = {p['moon']: p for p in jupiter_moons.moon_positions(Time.Make(2026, 12, 13, 18, 10, 0))}
    io = positions['io']
    assert io['in_front'] is True
    assert (io['x'] ** 2 + io['y'] ** 2) ** 0.5 < 1.0
    assert set(positions) == {'io', 'europa', 'ganymede', 'callisto'}


def test_positions_stay_within_callisto_orbit():
    """No moon strays beyond Callisto's distance (about 26.3 Jupiter radii)."""
    when = datetime(2027, 1, 20, 22, 0, tzinfo=UTC)
    positions = jupiter_moons.moon_positions(Time.Make(when.year, when.month, when.day, when.hour, 0, 0))
    assert all((p['x'] ** 2 + p['y'] ** 2) ** 0.5 < 27.0 for p in positions)


def test_positive_x_is_towards_celestial_east():
    """A moon with a larger right ascension than Jupiter (east of it on the sky) has a positive x."""
    t = _stamp((12, 13, 4, 31))
    sight, _sun, moons = jupiter_moons._system(t)
    jupiter_ra = math.atan2(sight[1], sight[0])
    _emitted, geo, _helio = light_time_state(Body.Jupiter, t)
    for position in jupiter_moons.moon_positions(t):
        moon = moons[position['moon']]
        moon_ra = math.atan2(geo.y + moon[1], geo.x + moon[0])
        east_of_jupiter = math.remainder(moon_ra - jupiter_ra, 2 * math.pi) > 0
        assert (position['x'] > 0) == east_of_jupiter
