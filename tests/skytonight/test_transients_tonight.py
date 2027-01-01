"""Where the new supernovae and novae are tonight, and which ones are pointed out."""

from datetime import UTC, datetime, timedelta

import astropy.units as u
import pytest
from astropy.coordinates import AltAz, EarthLocation, SkyCoord
from astropy.time import Time

from skytonight import transients, transients_tonight

OHP = {
    'id': 'ohp',
    'latitude': 43.9308,
    'longitude': 5.7133,
    'elevation': 650,
    'timezone': 'Europe/Paris',
    'bortle': 4,
    'horizon_profile': [],
}
NOW = datetime(2027, 1, 1, 17, 0, tzinfo=UTC)
CONSTRAINTS = {'altitude_constraint_min': 30, 'altitude_constraint_max': 90, 'airmass_constraint': 2}


def _item(name='2026abc', ra=10.0, dec=25.0, kind='supernova', magnitude=12.0, **more):
    return {
        'id': f'transient-{name}',
        'name': f'SN {name}',
        'page': name,
        'kind': kind,
        'ra_hours': ra,
        'dec_degrees': dec,
        'discovered': '2026-12-20T00:00+00:00',
        'magnitude': magnitude,
        'galaxy': '',
        'nearby': False,
        'constellation': 'Leo',
        'news_at': (NOW - timedelta(days=5)).isoformat(),
        **more,
    }


@pytest.fixture
def listed(monkeypatch):
    """Serve a made-up list; returns the (mutable) list of its objects."""
    objects = [_item()]
    monkeypatch.setattr(
        transients,
        'current',
        lambda now=None: {
            'state': 'ready',
            'through': '2026-12-31',
            'stale': False,
            'failure': None,
            'objects': list(objects),
        },
    )
    monkeypatch.setattr(transients_tonight, 'load_config', lambda: {'skytonight': {'constraints': dict(CONSTRAINTS)}})
    transients_tonight.clear_cache()
    yield objects
    transients_tonight.clear_cache()


def test_the_highest_point_of_the_night(listed):
    """Altitude and time agree with astropy, and the time is the one of the place."""
    found = transients_tonight.tonight(OHP, NOW)
    (item,) = found['objects']
    assert found['night'] == '2027-01-01' and found['night_start'] < item['best_time'] < found['night_end']
    assert item['best_time'].endswith('+01:00')
    site = EarthLocation(lat=43.9308 * u.deg, lon=5.7133 * u.deg, height=650 * u.m)
    frame = AltAz(obstime=Time(datetime.fromisoformat(item['best_time']).astimezone(UTC)), location=site)
    altitude = SkyCoord(ra=150.0 * u.deg, dec=25.0 * u.deg).transform_to(frame).alt.deg
    assert item['max_altitude'] == pytest.approx(altitude, abs=0.6)
    assert item['observable'] is True and 6 < item['hours'] < 10
    assert 0 <= item['moon_distance'] <= 180


def test_an_object_that_never_rises(listed):
    """Its highest point is still given: below the horizon is an answer."""
    listed[:] = [_item(dec=-80.0)]
    (item,) = transients_tonight.tonight(OHP, NOW)['objects']
    assert item['observable'] is False and item['hours'] == 0.0 and item['max_altitude'] < 0


def test_a_few_minutes_are_not_an_observation(listed):
    """Same minimum as the deep-sky targets: the limits of SkyTonight are those of this list."""
    listed[:] = [_item(dec=-15.9)]
    (item,) = transients_tonight.tonight(OHP, NOW)['objects']
    assert item['max_altitude'] == 30 and item['observable'] is False


def test_no_night_in_the_polar_summer(listed):
    """Nothing is observable, and the list is still there."""
    place = {**OHP, 'latitude': 69.6, 'longitude': 18.9, 'timezone': 'Europe/Oslo'}
    found = transients_tonight.tonight(place, datetime(2027, 6, 21, 12, tzinfo=UTC))
    assert found['night_start'] is None
    assert [(item['observable'], item['max_altitude']) for item in found['objects']] == [(False, None)]


@pytest.mark.parametrize('state', ['off', 'pending'])
def test_without_a_list_nothing_is_computed(listed, monkeypatch, state):
    """The state goes through as it is."""
    monkeypatch.setattr(transients, 'current', lambda now=None: {'state': state, 'objects': []})
    monkeypatch.setattr(transients_tonight, 'current_night_date', lambda *_args: pytest.fail('computed'))
    found = transients_tonight.tonight(OHP, NOW)
    assert (found['state'], found['night'], found['objects']) == (state, None, [])
    assert transients_tonight.highlights(OHP, NOW) == []


def test_an_empty_list(listed):
    """A quiet sky is not an error."""
    listed.clear()
    found = transients_tonight.tonight(OHP, NOW)
    assert found['objects'] == [] and found['night_start']


def test_a_night_is_computed_once_per_place_and_list(listed, monkeypatch):
    """Every member asks for the same figures; a new object, or another place, is computed."""
    computed = []
    real = transients_tonight._visibility
    monkeypatch.setattr(transients_tonight, '_visibility', lambda *args: computed.append(1) or real(*args))
    transients_tonight.tonight(OHP, NOW)
    transients_tonight.tonight(OHP, NOW + timedelta(hours=1))
    assert len(computed) == 1
    transients_tonight.tonight({**OHP, 'latitude': 40.0}, NOW)
    listed.append(_item('2026abd'))
    transients_tonight.tonight(OHP, NOW)
    assert len(computed) == 3


def test_the_shared_list_is_never_changed(listed):
    """What one place adds does not reach another."""
    before = dict(listed[0])
    transients_tonight.tonight(OHP, NOW)
    assert listed[0] == before


class TestHighlights:
    """What deserves a card in the banner."""

    def _names(self, listed, *items):
        listed[:] = items
        transients_tonight.clear_cache()
        return [item['page'] for item in transients_tonight.highlights(OHP, NOW)]

    def test_bright_or_nearby(self, listed):
        """Up to magnitude 13 when found, or close enough to get there."""
        assert self._names(listed, _item(magnitude=13.0)) == ['2026abc']
        assert self._names(listed, _item(magnitude=13.1)) == []
        assert self._names(listed, _item(magnitude=17.0, nearby=True)) == ['2026abc']

    @pytest.mark.parametrize('kind', ['unclassified', 'cataclysmic', 'tidal_disruption', 'other'])
    def test_only_what_is_known_to_be_one(self, listed, kind):
        """A bright unknown may be an asteroid."""
        assert self._names(listed, _item(kind=kind, magnitude=9.0)) == []

    def test_observable_from_here(self, listed):
        """A supernova of the other hemisphere is no news for this place."""
        assert self._names(listed, _item(dec=-80.0)) == []

    def test_recent_news_first_three_at_most(self, listed):
        """Older than a month is no longer news."""
        ages = {'2026aa': 29, '2026ab': 2, '2026ac': 10, '2026ad': 1, '2026ae': 31}
        items = [_item(name, news_at=(NOW - timedelta(days=age)).isoformat()) for name, age in ages.items()]
        assert self._names(listed, *items) == ['2026ad', '2026ab', '2026ac']

    def test_the_limit_can_be_chosen(self):
        """The notification of a user has its own magnitude."""
        assert transients_tonight.is_remarkable(_item(magnitude=15.0), 15)
        assert not transients_tonight.is_remarkable(_item(magnitude=15.0), 14)
