"""The new supernovae and novae over HTTP: the list, the highlights, the chart, and the setting of the admin."""

import time
from datetime import UTC, datetime, timedelta

import pytest

from blueprints import skytonight_api
from cache import cache_store
from skytonight import transients, transients_tonight
from utils import app_settings

LIST = '/api/skytonight/data/transients'
HIGHLIGHTS = '/api/skytonight/transients/highlights'
SETTINGS = '/api/admin/app-settings'


def _item(name='2026abc', **more):
    found = datetime.now(UTC) - timedelta(days=4)
    return {
        'id': f'transient-{name}',
        'name': f'SN {name}',
        'page': name,
        'kind': 'supernova',
        'type': 'SN Ia',
        'redshift': 0.002,
        'ra_hours': 1.5,
        'dec_degrees': 89.0,
        'discovered': found.isoformat(timespec='minutes'),
        'magnitude': 12.4,
        'filter': 'G-Gaia',
        'galaxy': 'NGC 3000',
        'nearby': True,
        'other_names': '',
        'constellation': 'Ursa Minor',
        'news_at': found.isoformat(timespec='minutes'),
        **more,
    }


@pytest.fixture(autouse=True)
def no_list():
    """Each test starts, and leaves, without a list."""
    transients._store(None, 0.0)
    transients_tonight.clear_cache()
    yield
    transients._store(None, 0.0)


def _name(value='Club Orion'):
    app_settings.save_app_settings({**app_settings.get_app_settings(), 'tns_contact_name': value})


@pytest.fixture
def listed():
    """The list turned on, with one supernova near the celestial pole: up all night in the north."""
    _name()
    data = {**transients._EMPTY, 'through': datetime.now(UTC).date().isoformat(), 'objects': [_item()]}
    transients._store(data, time.time())


class TestReading:
    """For the members only, like the rest of SkyTonight."""

    @pytest.mark.parametrize('path', [LIST, HIGHLIGHTS])
    def test_signed_in_only(self, client, path):
        """Nothing for a visitor, even when public pages are on."""
        assert client.get(path).status_code == 401

    def test_off_by_default(self, client_user):
        """A new instance asks nobody anything, and its page does not offer the sub-tab."""
        answer = client_user.get(LIST).get_json()
        assert (answer['state'], answer['objects']) == ('off', [])
        assert client_user.get(HIGHLIGHTS).get_json() | {'timezone': ''} == {
            'enabled': False,
            'timezone': '',
            'objects': [],
        }
        assert b'data-transients="off"' in client_user.get('/').data

    def test_the_list(self, client_user, listed):
        """Each object with its visibility, its type and what the user already did with it."""
        answer = client_user.get(LIST).get_json()
        assert answer['state'] == 'ready' and answer['source_url'] == 'https://www.wis-tns.org/object/'
        (row,) = answer['objects']
        assert row['object_type'] == 'Supernova' and row['catalogue'] == 'TNS'
        assert row['ra_hms'].startswith('01h 30m') and row['dec_dms'].lstrip('+').startswith('89')
        assert {row['in_astrodex'], row['in_plan_my_night'], row['in_wishlist']} == {False}
        assert {'observable', 'hours', 'max_altitude', 'best_time', 'moon_distance'} <= set(row)
        assert b'data-transients="on"' in client_user.get('/').data

    def test_nothing_about_the_admin_is_given_to_the_members(self, client_user, listed):
        """The name sent to the TNS is the business of the admin."""
        for path in (LIST, HIGHLIGHTS, '/'):
            assert b'Club Orion' not in client_user.get(path).data

    def test_what_is_in_the_wishlist_is_marked(self, client_user, listed):
        """Found under the name it was added with."""
        added = client_user.post(
            '/api/wishlist',
            json={'targets': [{'name': 'SN 2026abc', 'catalogue': 'TNS', 'type': 'Supernova'}]},
        )
        assert added.status_code in (200, 201)
        assert client_user.get(LIST).get_json()['objects'][0]['in_wishlist'] is True

    def test_a_failure_is_a_plain_500(self, client_user, listed, monkeypatch):
        """No detail of the error leaves the server."""

        def broken(*_args, **_kwargs):
            raise RuntimeError('secret detail')

        monkeypatch.setattr(transients_tonight, 'tonight', broken)
        for path in (LIST, HIGHLIGHTS):
            answer = client_user.get(path)
            assert answer.status_code == 500 and b'secret' not in answer.data


class TestChart:
    """The altitude of an object of the list, computed when it is asked for."""

    def test_altitude_over_the_night(self, client_user, listed, monkeypatch):
        """In the shape of the saved files of the other targets."""
        # A latitude where every night of the year is a nautical one
        place = {'latitude': 43.93, 'longitude': 5.71, 'elevation': 650, 'timezone': 'Europe/Paris'}
        monkeypatch.setattr(skytonight_api, '_skytonight_request_location_override', lambda _id: place)
        chart = client_user.get('/api/skytonight/alttime/transient-2026abc').get_json()
        assert chart['name'] == 'SN 2026abc' and len(chart['altitudes']) == len(chart['times_utc']) > 1

    @pytest.mark.parametrize('name', ['transient-2026zzz', 'transient-..%2F..%2Fconfig', 'transient-'])
    def test_an_unknown_object(self, client_user, listed, name):
        """No file is looked for under that name."""
        assert client_user.get(f'/api/skytonight/alttime/{name}').status_code in (400, 404)


class TestSetting:
    """The contact name: typed by an admin, checked by the server, and the only switch of the list."""

    def test_saved_and_read_back(self, client_admin):
        """With its limits and the state of the list, for the page."""
        assert client_admin.post(SETTINGS, json={'tns_contact_name': '  Club   Orion '}).status_code == 200
        settings = client_admin.get(SETTINGS).get_json()
        assert settings['tns_contact_name'] == 'Club Orion' and settings['tns_contact_name_max_length'] == 80
        assert settings['transients'] == {'state': 'pending', 'through': None, 'stale': False, 'failure': None}

    @pytest.mark.parametrize(
        ('name', 'key'),
        [
            ('MyAstroBoard', 'settings.tns_name_application'),
            ('mon myastro a moi', 'settings.tns_name_application'),
            ('x' * 81, 'settings.tns_name_too_long'),
            ('1', 'settings.tns_name_invalid'),
            ({'a': 1}, 'settings.tns_name_invalid'),
        ],
    )
    def test_refused(self, client_admin, name, key):
        """The reason is a key of the translations, and the name in place stays."""
        _name()
        answer = client_admin.post(SETTINGS, json={'tns_contact_name': name})
        assert (answer.status_code, answer.get_json()['error_key']) == (400, key)
        assert app_settings.get_tns_contact_name() == 'Club Orion'

    def test_a_member_cannot_turn_it_on(self, client_user):
        """Nor read the name."""
        assert client_user.post(SETTINGS, json={'tns_contact_name': 'Jo'}).status_code == 403
        assert client_user.get(SETTINGS).status_code == 403
        assert app_settings.get_tns_contact_name() == ''

    def test_an_emptied_name_forgets_the_list(self, client_admin, listed):
        """Off is off: nothing is shown or kept."""
        assert client_admin.post(SETTINGS, json={'tns_contact_name': ''}).status_code == 200
        assert client_admin.get(LIST).get_json()['state'] == 'off'
        assert cache_store.load_shared_cache_entry('transients')['data'] is None

    def test_other_settings_leave_the_list_alone(self, client_admin, listed):
        """The page sends every setting back at each save."""
        settings = client_admin.get(SETTINGS).get_json()
        assert client_admin.post(SETTINGS, json=settings).status_code == 200
        assert client_admin.post(SETTINGS, json={'instance_name': 'Club'}).status_code == 200
        assert len(client_admin.get(LIST).get_json()['objects']) == 1

    def test_a_bad_name_from_a_backup_does_not_block_the_settings(self, client_admin):
        """It counts as none, and the next save of anything else removes it."""
        _name('MyAstroBoard')
        assert client_admin.get(SETTINGS).get_json()['tns_contact_name'] == ''
        assert client_admin.post(SETTINGS, json={'instance_name': 'Club'}).status_code == 200
        assert app_settings.get_tns_contact_name() == ''

    def test_the_name_is_not_logged(self, client_admin, caplog):
        """It may be a person's: the log says whether there is one."""
        client_admin.post(SETTINGS, json={'tns_contact_name': 'Jeanne Inconnue'})
        assert 'tns_contact=set' in caplog.text and 'Jeanne' not in caplog.text
