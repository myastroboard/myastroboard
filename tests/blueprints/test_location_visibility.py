"""What an account can read about the location presets an administrator did not give it."""

import json
import uuid

import pytest

from blueprints import skytonight_api
from cache import cache_store
from tests.session_helpers import fill_session
from utils.auth import user_manager
from utils.repo_config import get_install_default_location, get_user_location_prefs, load_config, save_config

# app is imported by the fixtures below, once conftest has set the environment


def _client(username: str):
    from app import app

    app.config['TESTING'] = True
    client = app.test_client()
    with client.session_transaction() as session:
        fill_session(session, user_manager.get_user_by_username(username))
    return client


@pytest.fixture
def admin():
    return _client('admin')


@pytest.fixture
def places(admin):
    """The install default, a 'shared' preset the member can use, and a 'hidden' one they cannot."""
    member = user_manager.create_user(f'member_{uuid.uuid4().hex[:8]}', 'password123', 'user')

    def _create(name, latitude):
        payload = {
            'name': name,
            'latitude': latitude,
            'longitude': 3.21987,
            'elevation': 432,
            'timezone': 'Europe/Paris',
        }
        response = admin.post('/api/locations', json=payload)
        assert response.status_code == 201, response.get_json()
        return response.get_json()['location']['id']

    ids = {
        'member': member,
        'default': get_install_default_location(load_config())['id'],
        'shared': _create('Shared Hill', 44.12345),
        'hidden': _create('Hidden Valley', 45.67891),
    }
    response = admin.post(f"/api/locations/{ids['hidden']}/attribute", json={'user_ids': []})
    assert response.status_code == 200
    return ids


@pytest.fixture
def member(places):
    return _client(places['member'].username)


@pytest.fixture
def without_default(admin, places):
    """The member keeps only the 'shared' preset."""
    assert admin.post(f"/api/locations/{places['default']}/attribute", json={'user_ids': []}).status_code == 200


class TestConfiguration:
    """GET /api/config"""

    def test_member_reads_only_their_presets(self, member, places):
        """The configuration of a member holds the presets they can use, nothing about the others."""
        response = member.get('/api/config')
        body = response.get_json()

        assert response.status_code == 200
        assert {location['id'] for location in body['locations']} == {places['default'], places['shared']}
        assert body['location']['id'] in {places['default'], places['shared']}
        assert 'Hidden Valley' not in response.get_data(as_text=True)
        assert '45.67891' not in response.get_data(as_text=True)

    def test_member_gets_no_section_meant_for_administrators(self, member):
        """Only the sections the interface adapts to: a new one is private until it is listed."""
        config = load_config()
        config['connectors'] = {'allsky': {'enabled': True, 'url': 'http://192.168.1.20'}}
        config['a_future_section'] = {'key': 'value'}
        save_config(config)

        body = member.get('/api/config').get_json()

        assert set(body) <= {'astrodex', 'community', 'skytonight', 'location_configured', 'locations', 'location'}
        assert 'astrodex' in body and 'skytonight' in body

    def test_administrator_reads_everything(self, admin, places):
        """An administrator keeps the complete configuration."""
        body = admin.get('/api/config').get_json()
        assert places['hidden'] in {location['id'] for location in body['locations']}
        assert set(load_config()) <= set(body)


class TestOwnPreferences:
    """PUT /api/auth/preferences"""

    def test_member_cannot_give_themselves_a_preset(self, member, places):
        """The list of presets of an account is the administrators' choice: a new one is ignored."""
        every_id = [places['default'], places['shared'], places['hidden']]
        response = member.put(
            '/api/auth/preferences',
            json={
                'preferences': {
                    'location': {
                        'attributed_location_ids': every_id,
                        'active_location_id': places['hidden'],
                        'default_location_id': places['hidden'],
                        'order': every_id,
                    }
                }
            },
        )

        assert response.status_code == 200
        prefs = get_user_location_prefs(user_manager.get_user_by_id(places['member'].user_id))
        assert places['hidden'] not in json.dumps(prefs)
        assert places['shared'] in prefs['attributed_location_ids']
        mine = member.get('/api/locations/mine').get_json()
        assert {location['id'] for location in mine['locations']} == {places['default'], places['shared']}

    def test_member_still_chooses_among_their_presets(self, member, places):
        """The default and the order of the presets they can use stay theirs to set."""
        response = member.put(
            '/api/auth/preferences',
            json={
                'preferences': {
                    'location': {
                        'default_location_id': places['shared'],
                        'order': [places['shared'], places['default']],
                    }
                }
            },
        )

        assert response.status_code == 200
        prefs = get_user_location_prefs(user_manager.get_user_by_id(places['member'].user_id))
        assert prefs['default_location_id'] == places['shared']
        assert prefs['order'] == [places['shared'], places['default']]
        assert set(prefs['attributed_location_ids']) >= {places['shared'], places['default']}


class TestCacheStatus:
    """GET /api/cache"""

    @pytest.fixture(autouse=True)
    def _own_cache_file(self, tmp_path, monkeypatch):
        monkeypatch.setattr(cache_store, '_SHARED_CACHE_FILE', str(tmp_path / 'astro_cache.json'))
        monkeypatch.setattr(cache_store, '_SHARED_CACHE_LOCK', str(tmp_path / 'astro_cache.lock'))

    def _record(self, places):
        cache_store.record_cache_execution('iers', 1.0, True)
        cache_store.record_cache_execution('sun_report', 1.0, True, location_id=places['default'])
        for name in ('shared', 'hidden'):
            cache_store.record_cache_execution(f'sun_report@{places[name]}', 1.0, True, location_id=places[name])

    def test_member_sees_only_their_presets(self, member, places):
        """Neither the names, the ids nor the jobs of the other presets are listed."""
        self._record(places)

        response = member.get('/api/cache')
        body = response.get_json()

        assert response.status_code == 200
        assert body['location_names'][places['shared']] == 'Shared Hill'
        assert body['install_default_location_id'] == places['default']
        assert set(body['details']['execution_metrics']) == {'iers', 'sun_report', f"sun_report@{places['shared']}"}
        assert places['hidden'] not in response.get_data(as_text=True)
        assert 'Hidden Valley' not in response.get_data(as_text=True)

    def test_running_job_of_another_preset_is_not_named(self, member, admin, places):
        """The update banner says which job runs, not for which preset the member cannot use."""
        cache_store.set_cache_initialization_in_progress(True, 1, 10, f"sun_report@{places['hidden']}")
        try:
            assert member.get('/api/cache').get_json()['step_name'] == 'sun_report'
            assert admin.get('/api/cache').get_json()['step_name'] == f"sun_report@{places['hidden']}"
            cache_store.set_cache_initialization_in_progress(True, 2, 10, f"sun_report@{places['shared']}")
            assert member.get('/api/cache').get_json()['step_name'] == f"sun_report@{places['shared']}"
        finally:
            cache_store.set_cache_initialization_in_progress(False)

    def test_install_default_is_not_given_without_access(self, member, places, without_default):
        """A member without the install default does not learn its id."""
        self._record(places)
        response = member.get('/api/cache')
        assert response.get_json()['install_default_location_id'] is None
        assert places['default'] not in response.get_data(as_text=True)

    def test_administrator_sees_every_preset(self, admin, places):
        """The Metrics tab of an administrator keeps all the presets."""
        self._record(places)
        body = admin.get('/api/cache').get_json()
        assert body['location_names'][places['hidden']] == 'Hidden Valley'
        assert f"sun_report@{places['hidden']}" in body['details']['execution_metrics']


class TestSchedulerStatus:
    """The SkyTonight scheduler and dataset status, and the calculation log"""

    ROUTES = ('/api/skytonight/scheduler/status', '/api/scheduler/status')

    @pytest.fixture(params=['this_worker', 'other_worker'])
    def status(self, request, places, monkeypatch):
        """A complete status, served by the worker that runs the scheduler or read from its file."""
        full = {
            'running': True,
            'enabled': True,
            'is_executing': False,
            'mode': 'smart',
            'server_time_valid': True,
            'progress': {'phase': 'idle'},
            'last_run': '2026-12-28T17:03:00+01:00',
            'next_run': '2026-12-29T17:04:00+01:00',
            'reason': 'nautical_dusk',
            'server_time': '2026-12-29T10:00:00+01:00',
            'timezone': 'Europe/Paris',
            'last_error': 'failed for Hidden Valley',
            'last_result': {
                'dataset_generated': True,
                'calculation': {'night_start': '18:01'},
                'calculations': {
                    places['default']: {'night_start': '18:01'},
                    places['shared']: {'night_start': '18:02'},
                    places['hidden']: {'night_start': '18:03'},
                },
            },
        }
        if request.param == 'this_worker':
            scheduler = type('Scheduler', (), {'get_status': lambda self: full})()
            monkeypatch.setattr(skytonight_api, 'get_skytonight_scheduler_for_api', lambda: scheduler)
        else:
            monkeypatch.setattr(skytonight_api, 'get_skytonight_scheduler_for_api', lambda: 'remote_scheduler')
            monkeypatch.setattr(skytonight_api, 'get_remote_skytonight_scheduler_status', lambda: full)
        return full

    @pytest.mark.parametrize('route', ROUTES)
    def test_member_reads_the_runs_of_their_presets(self, route, status, member, places):
        """The night hours of a preset tell where it is: only those of the member's presets are given."""
        response = member.get(route)
        body = response.get_json()

        assert response.status_code == 200
        assert body['running'] is True and body['progress'] == {'phase': 'idle'}
        assert body['next_run'] == status['next_run']
        assert set(body['last_result']['calculations']) == {places['default'], places['shared']}
        assert body['last_result']['dataset_generated'] is True
        assert 'last_error' not in body
        assert '18:03' not in response.get_data(as_text=True)

    @pytest.mark.parametrize('route', ROUTES)
    def test_member_without_the_install_default_gets_no_schedule(self, route, status, member, places, without_default):
        """The runs follow the twilight of the install default location."""
        body = member.get(route).get_json()

        assert body['running'] is True
        assert not {'last_run', 'next_run', 'reason', 'server_time', 'timezone', 'last_error'} & set(body)
        assert 'calculation' not in body['last_result']
        assert body['last_result']['calculations'] == {places['shared']: {'night_start': '18:02'}}

    def test_dataset_status_follows_the_same_rule(self, status, admin, member, without_default):
        """The dataset status repeats the schedule: it is empty for the same accounts."""
        assert admin.get('/api/skytonight/dataset/status').get_json()['scheduler']['next_run'] == status['next_run']
        scheduler = member.get('/api/skytonight/dataset/status').get_json()['scheduler']
        assert scheduler['running'] is True
        assert (scheduler['last_run'], scheduler['next_run'], scheduler['reason']) == (None, None, None)

    @pytest.mark.parametrize('route', ROUTES)
    def test_administrator_reads_the_complete_status(self, route, status, admin):
        """An administrator keeps everything, the last error included."""
        assert admin.get(route).get_json() == status

    @pytest.mark.parametrize('route', ['/api/skytonight/log', '/api/skytonight/logs/Messier'])
    def test_calculation_log_is_for_administrators(self, route, admin, member, tmp_path, monkeypatch):
        """The log covers the runs of every preset."""
        log_file = tmp_path / 'last_calculation.log'
        log_file.write_text('{"location": "Hidden Valley"}\n', encoding='utf-8')
        monkeypatch.setattr(skytonight_api, 'SKYTONIGHT_CALCULATION_LOG_FILE', str(log_file))

        assert member.get(route).status_code == 403
        assert admin.get(route).status_code == 200
        assert member.get('/api/skytonight/logs/Messier/exists').status_code == 200


class TestObservationSessionSkyQuality:
    """The SQM of a preset pre-fills the nights logged there"""

    def test_sqm_of_a_preset_stops_with_the_access(self, admin, member, places):
        """A session keeps the place it was logged at, but no longer reads what the preset becomes."""
        assert admin.put(f"/api/locations/{places['shared']}", json={'sqm': 21.1}).status_code == 200
        created = member.post(
            '/api/observation-sessions', json={'date': '2026-07-14', 'location_id': places['shared']}
        ).get_json()['data']
        assert created['nights'][0]['sqm'] == pytest.approx(21.1)

        assert admin.post(f"/api/locations/{places['shared']}/attribute", json={'user_ids': []}).status_code == 200
        assert admin.put(f"/api/locations/{places['shared']}", json={'sqm': 18.4}).status_code == 200
        night = member.post(
            f"/api/observation-sessions/{created['id']}/nights", json={'date': '2026-07-15'}
        ).get_json()['data']
        assert night.get('sqm') is None
