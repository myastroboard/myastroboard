"""Close approaches and lunar occultations, against JPL DE421 positions computed with Skyfield.

The reference times and separations were computed once with Skyfield 1.55 and the DE421 ephemeris, an
implementation independent of the one under test (Astronomy Engine).
"""

from datetime import UTC, datetime

import pytest
from astronomy import Observer, Time

from astroweather import close_approaches as ca

PARIS = Observer(48.85, 2.35, 50)
CAPE_TOWN = Observer(-33.9, 18.4, 10)
REYKJAVIK = Observer(64.1, -21.9, 20)

OBJECTS = {item.name: item for item in (ca.MOON, *ca.PLANETS, *ca.load_stars())}


def _time(text):
    when = datetime.fromisoformat(text)
    return Time.Make(when.year, when.month, when.day, when.hour, when.minute, when.second)


def _seconds_from(t, text):
    return abs((t.Utc().replace(tzinfo=UTC) - datetime.fromisoformat(text).replace(tzinfo=UTC)).total_seconds())


def _closest(a, b, around, observer, half_width):
    """The closest moment near ``around``, as find_approaches searches it."""
    return ca._minimum(
        lambda t: ca.separation_deg(OBJECTS[a], OBJECTS[b], t, observer),
        _time(around).AddDays(-half_width),
        _time(around).AddDays(half_width),
        1e-4,
    )


@pytest.mark.parametrize(
    'a, b, when, separation, half_width',
    [
        ('Moon', 'Jupiter', '2027-01-23T22:05:00', 1.7316, 0.1),
        ('Jupiter', 'Regulus', '2027-07-27T05:24:00', 0.4410, 1.0),
        ('Venus', 'Jupiter', '2027-08-26T02:55:00', 0.4942, 1.0),
        ('Venus', 'Mars', '2027-11-25T00:41:00', 0.3100, 1.0),
    ],
)
def test_closest_moment_and_separation(a, b, when, separation, half_width):
    """To 0.003 deg, and as sharply in time as the motion of the pair allows."""
    closest = _closest(a, b, when, PARIS, half_width)
    assert ca.separation_deg(OBJECTS[a], OBJECTS[b], closest, PARIS) == pytest.approx(separation, abs=0.003)
    assert _seconds_from(closest, when) < (60 if a == 'Moon' else 600)


@pytest.mark.parametrize(
    'name, observer, disappearance, reappearance, altitudes, visible, limbs',
    [
        # A star in the last hours of the night: back once it is too low
        (
            'Alcyone', PARIS, '2027-12-12T05:27:58', '2027-12-12T06:11:34', (7.3, 1.5), (True, False),
            ('dark', 'lit'),
        ),
        ('Alcyone', PARIS, '2027-08-24T22:53:10', '2027-08-24T23:38:10', (12.7, 19.7), (True, True), ('lit', 'dark')),
        # Southern hemisphere, almost overhead
        (
            'Antares', CAPE_TOWN, '2027-07-14T19:55:54', '2027-07-14T21:27:18', (82.4, 67.3), (True, True),
            ('dark', 'lit'),
        ),
        # Planets: the second contact comes with the Sun just above -6 deg
        ('Mars', REYKJAVIK, '2024-12-18T09:07:26', '2024-12-18T10:03:32', (26.9, 20.8), (True, False), ('lit', 'dark')),
        ('Saturn', PARIS, '2024-08-21T03:27:52', '2024-08-21T04:26:12', (26.3, 19.4), (True, False), ('lit', 'dark')),
    ],
)  # fmt: skip
def test_occultation_contacts(name, observer, disappearance, reappearance, altitudes, visible, limbs):
    """Both contacts to half a minute, with the altitude, the darkness of the sky and the side of the Moon."""
    middle = _time(disappearance).AddDays((_time(reappearance).ut - _time(disappearance).ut) / 2)
    closest = _closest('Moon', name, middle.Utc().isoformat()[:19], observer, 0.04)
    found = ca.occultation(OBJECTS[name], closest, observer)
    assert found is not None and found['grazing'] is False
    for key, when, altitude, seen, limb in zip(
        ('disappearance', 'reappearance'), (disappearance, reappearance), altitudes, visible, limbs, strict=True
    ):
        contact = found[key]
        assert _seconds_from(contact['time'], when) < 30
        assert contact['altitude_deg'] == pytest.approx(altitude, abs=0.15)
        assert (contact['visible'], contact['limb']) == (seen, limb)


def test_the_moon_passing_beside_a_planet_hides_nothing():
    closest = _closest('Moon', 'Jupiter', '2027-01-23T22:05:00', PARIS, 0.1)
    assert ca.occultation(OBJECTS['Jupiter'], closest, PARIS) is None


def test_a_graze_is_told_apart():
    """Going north or south, the chord shortens until the star only brushes the Moon."""
    found = []
    for tenth in range(300, 700):
        observer = Observer(tenth / 10.0, 2.35, 50)
        closest = _closest('Moon', 'Alcyone', '2027-08-24T23:15:00', observer, 0.05)
        found.append(ca.occultation(OBJECTS['Alcyone'], closest, observer))
    seen = [item for item in found if item]
    assert seen and any(item is None for item in found)
    grazes = [item for item in seen if item['grazing']]
    assert 1 <= len(grazes) < len(seen) / 10
    longest = max(item['reappearance']['time'].ut - item['disappearance']['time'].ut for item in seen)
    for item in grazes:
        assert item['reappearance']['time'].ut - item['disappearance']['time'].ut < longest / 2


@pytest.fixture(scope='module')
def paris_year():
    return ca.find_approaches(PARIS, Time.Make(2027, 1, 1, 12, 0, 0), 365)


def test_every_approach_is_under_its_limit_and_dark_when_seen(paris_year):
    for approach in paris_year:
        assert approach['separation_deg'] < approach['limit_deg']
        assert approach['from'].ut < approach['time'].ut < approach['to'].ut
        for end in (approach['from'], approach['to']):
            # A pair still together at the edge of the year is the only one cut short
            gap = ca.separation_deg(approach['a'], approach['b'], end, PARIS)
            inside = Time.Make(2027, 1, 1, 12, 0, 0).ut < end.ut < Time.Make(2028, 1, 1, 0, 0, 0).ut
            assert (
                gap == pytest.approx(approach['limit_deg'], abs=1e-3) if inside else gap <= approach['limit_deg'] + 1e-3
            )
        view = approach['view']
        if view:
            assert abs(view['time'].ut - approach['time'].ut) <= 0.5
            assert ca._is_dark(view['time'], PARIS)
            assert view['altitude_deg'] >= ca.MIN_ALTITUDE_DEG
            assert view['separation_deg'] >= approach['separation_deg'] - 1e-6


def test_stars_are_listed_only_when_something_can_be_seen(paris_year):
    """Antares goes by every month: only the passes seen from here are worth a line."""
    with_star = [approach for approach in paris_year if approach['b'].body is None]
    assert with_star
    assert all(approach['view'] or approach['occultation'] for approach in with_star)
    faint = [approach for approach in with_star if not approach['b'].naked_eye]
    assert faint and all(approach['occultation'] for approach in faint)


def test_an_approach_just_past_stays_while_it_can_be_watched():
    """The Moon and Jupiter are closest at 13:01 UTC; the evening that follows is when they are seen."""
    afternoon = ca.find_approaches(PARIS, Time.Make(2027, 4, 15, 16, 0, 0), 2)
    jupiter = [item for item in afternoon if item['b'].name == 'Jupiter' and item['a'] is ca.MOON]
    assert [str(item['time'])[:13] for item in jupiter] == ['2027-04-15T13']
    assert jupiter[0]['view']['time'].ut > Time.Make(2027, 4, 15, 16, 0, 0).ut

    next_morning = ca.find_approaches(PARIS, Time.Make(2027, 4, 16, 8, 0, 0), 2)
    assert not [item for item in next_morning if item['b'].name == 'Jupiter' and item['a'] is ca.MOON]


def test_nothing_is_visible_under_the_midnight_sun():
    """Tromso in June: the sky never gets dark, so no pair can be watched."""
    tromso = Observer(69.65, 18.96, 10)
    for approach in ca.find_approaches(tromso, Time.Make(2027, 6, 1, 0, 0, 0), 30):
        assert approach['view'] is None and approach['occultation'] is None


@pytest.mark.parametrize(
    'a, b, hidden, gap, expected',
    [
        ('Venus', 'Mars', False, 0.35, True),
        ('Venus', 'Mars', False, 1.2, False),
        ('Venus', 'Mars', False, None, False),
        ('Venus', 'Neptune', False, 0.1, False),
        ('Moon', 'Saturn', False, 0.6, True),
        ('Moon', 'Saturn', True, None, True),
        ('Moon', 'Uranus', True, None, False),
        ('Moon', 'Antares', False, 0.4, False),
        ('Moon', 'Antares', True, None, True),
        ('Moon', 'Alcyone', True, None, False),
        ('Jupiter', 'Regulus', False, 0.5, True),
    ],
)
def test_what_is_remarkable(a, b, hidden, gap, expected):
    """Two objects seen with the naked eye, under one degree, or one of them hidden by the Moon."""
    approach = {
        'a': OBJECTS[a],
        'b': OBJECTS[b],
        'occultation': {'grazing': False} if hidden else None,
        'view': None if gap is None else {'separation_deg': gap},
    }
    assert ca.is_remarkable(approach) is expected


def test_proper_motion_is_applied():
    """Porrima moves by 0.6 arcsec a year: 61 arcsec to the west in a century."""
    porrima = OBJECTS['Porrima']
    start, end = Time(0.0), Time(36525.0)
    moved = [porrima.position[i] + porrima.motion_per_day[i] * (end.tt - start.tt) for i in range(3)]
    assert ca._angle_deg(porrima.position, tuple(moved)) * 3600 == pytest.approx(61.1, abs=0.3)


def test_an_unreadable_star_catalogue_leaves_the_planets(monkeypatch, tmp_path):
    monkeypatch.setattr(ca, '_STARS_FILE', str(tmp_path / 'absent.json'))
    ca.load_stars.cache_clear()
    try:
        assert ca.load_stars() == ()
        found = ca.find_approaches(PARIS, Time.Make(2027, 1, 20, 0, 0, 0), 10)
        assert [approach['b'].name for approach in found] == ['Jupiter']
    finally:
        ca.load_stars.cache_clear()
