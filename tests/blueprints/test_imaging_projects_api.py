"""API tests for the Imaging Projects blueprint (/api/imaging-projects*) and the project link
of Observation Log entries (/api/observation-sessions/.../entries).

The project logic itself is covered by tests/observation/test_imaging_projects.py; these
cover authentication, self-scoping, validation, the derived progress in the responses and
the automatic linking of log entries.
"""

import sys
import types
import uuid

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from blueprints import imaging_projects as imaging_projects_bp_module
from equipment import equipment_profiles
from observation import imaging_projects, observation_sessions
from utils.auth import user_manager

LOCATION = {'id': 'loc-test', 'name': 'Test Site', 'latitude': 48.0, 'longitude': 2.0, 'timezone': 'Europe/Paris'}


@pytest.fixture
def stub_outlook(monkeypatch):
    """A fixed location and outlook: no ephemeris work in route tests."""
    monkeypatch.setattr(imaging_projects_bp_module, '_resolve_active_location', lambda: LOCATION)
    calls = []

    def outlook(projects, location):
        calls.append(len(projects))
        rows = [
            {'tonight_hours': 5.0 if index % 2 == 0 else 0.0, 'weeks_left': 10 - index, 'next_window': '2026-12-16'}
            for index, _project in enumerate(projects)
        ]
        return rows, {'moon_level': 'moonlit', 'moon_illumination_pct': 80.0, 'dark_hours': 10.0}

    monkeypatch.setattr(imaging_projects_bp_module.imaging_projects, 'season_outlook', outlook)
    return calls


def _client_for(user):
    app.config['TESTING'] = True
    test_client = app.test_client()
    with test_client.session_transaction() as session:
        session['user_id'] = user.user_id
        session['username'] = user.username
        session['role'] = user.role
    return test_client


@pytest.fixture
def user():
    username = f'imager_{uuid.uuid4().hex[:8]}'
    user_manager.create_user(username, 'test123', 'user')
    return user_manager.get_user_by_username(username)


@pytest.fixture
def client(user, stub_outlook):
    with _client_for(user) as test_client:
        yield test_client


def _create(client, **fields):
    payload = {'name': 'M 42', 'catalogue': 'Messier', 'goal_minutes': 600}
    payload.update(fields)
    return client.post('/api/imaging-projects', json=payload)


def _log_entry(user, name='M 42', date_value='2026-12-10', **fields):
    session = observation_sessions.create_session(user.user_id, user.username, {'date': date_value})
    payload = {'name': name, 'catalogue': 'Messier', 'integration_minutes': 90, 'frame_count': 30}
    payload.update(fields)
    entry = observation_sessions.add_entry(user.user_id, session['id'], payload)
    return session, entry


class TestAccess:
    def test_routes_require_login(self):
        app.config['TESTING'] = True
        with app.test_client() as anonymous:
            assert anonymous.get('/api/imaging-projects').status_code == 401
            assert anonymous.post('/api/imaging-projects', json={}).status_code == 401
            assert anonymous.get('/api/imaging-projects/tonight').status_code == 401

    def test_read_only_role_may_read_but_not_write(self, stub_outlook):
        username = f'ro_{uuid.uuid4().hex[:8]}'
        user_manager.create_user(username, 'test123', 'read-only')
        with _client_for(user_manager.get_user_by_username(username)) as read_only:
            assert read_only.get('/api/imaging-projects').status_code == 200
            assert _create(read_only).status_code == 403
            assert read_only.patch('/api/imaging-projects/x', json={'notes': 'x'}).status_code == 403
            assert read_only.delete('/api/imaging-projects/x').status_code == 403
            assert read_only.put('/api/imaging-projects/x/framing', json={}).status_code == 403

    def test_another_users_project_is_not_found(self, client, stub_outlook):
        project_id = _create(client).get_json()['data']['id']
        username = f'other_{uuid.uuid4().hex[:8]}'
        user_manager.create_user(username, 'test123', 'user')
        with _client_for(user_manager.get_user_by_username(username)) as other:
            assert other.get(f'/api/imaging-projects/{project_id}').status_code == 404
            assert other.patch(f'/api/imaging-projects/{project_id}', json={'notes': 'x'}).status_code == 404
            assert other.delete(f'/api/imaging-projects/{project_id}').status_code == 404
            assert other.get('/api/imaging-projects').get_json()['projects'] == []


class TestCrud:
    def test_create_list_and_read(self, client, stub_outlook):
        """A created project comes back with its progress, and with its outlook in the list."""
        created = _create(client, filter_goals=[{'filter': 'Ha', 'goal_minutes': 300}])
        assert created.status_code == 201
        project = created.get_json()['data']
        assert project['progress']['done_minutes'] == 0
        assert created.get_json()['linked_entries'] == 0

        listed = client.get('/api/imaging-projects').get_json()
        assert [item['id'] for item in listed['projects']] == [project['id']]
        assert listed['projects'][0]['outlook']['tonight_hours'] == 5.0
        assert listed['night']['moon_level'] == 'moonlit'
        assert listed['location_name'] == 'Test Site'

        without = client.get('/api/imaging-projects?outlook=0').get_json()
        assert 'outlook' not in without['projects'][0]
        assert stub_outlook == [1]

        detail = client.get(f'/api/imaging-projects/{project["id"]}').get_json()
        assert detail['entries'] == []

    @pytest.mark.parametrize(
        ('fields', 'error'), [({'name': ''}, 'missing_name'), ({'goal_minutes': 0}, 'invalid_goal')]
    )
    def test_invalid_creations_are_refused(self, client, fields, error):
        response = _create(client, **fields)
        assert response.status_code == 400
        assert response.get_json()['error'] == error

    def test_too_many_projects_is_a_conflict(self, client, monkeypatch):
        monkeypatch.setattr(imaging_projects, 'MAX_IMAGING_PROJECTS', 1)
        assert _create(client).status_code == 201
        response = _create(client, name='M 31')
        assert response.status_code == 409
        assert response.get_json()['error'] == 'too_many_projects'

    def test_combination_must_be_the_users_and_its_name_is_frozen(self, client, user):
        assert _create(client, combination_id='not-mine').status_code == 400
        telescope = equipment_profiles.create_telescope(
            user.user_id, {'name': 'Scope', 'telescope_type': 'refractor', 'aperture_mm': 80, 'focal_length_mm': 500}
        )
        combination = equipment_profiles.create_combination(
            user.user_id, {'name': 'Scope rig', 'telescope_id': telescope['id']}
        )
        project = _create(client, combination_id=combination['id'], combination_name='spoofed').get_json()['data']
        assert project['combination_name'] == 'Scope rig'
        cleared = client.patch(f'/api/imaging-projects/{project["id"]}', json={'combination_id': ''}).get_json()
        assert cleared['data']['combination_id'] is None

    def test_patch_status_and_refusals(self, client):
        project_id = _create(client).get_json()['data']['id']
        assert client.patch(f'/api/imaging-projects/{project_id}', json={}).status_code == 400
        bad = client.patch(f'/api/imaging-projects/{project_id}', json={'status': 'someday'})
        assert bad.status_code == 400 and bad.get_json()['error'] == 'invalid_status'
        done = client.patch(f'/api/imaging-projects/{project_id}', json={'status': 'done'}).get_json()['data']
        assert done['status'] == 'done' and done['completed_at']
        assert client.patch('/api/imaging-projects/nope', json={'notes': 'x'}).status_code == 404

    def test_framing_save_and_clear(self, client):
        project_id = _create(client).get_json()['data']['id']
        url = f'/api/imaging-projects/{project_id}/framing'
        assert client.put(url, json={'ra_deg': 400, 'dec_deg': 0}).status_code == 400
        saved = client.put(url, json={'ra_deg': 83.8, 'dec_deg': -5.4, 'rotation_deg': 45}).get_json()['data']
        assert saved['framing']['rotation_deg'] == 45
        assert client.delete(url).get_json()['data']['framing'] is None
        assert client.put('/api/imaging-projects/nope/framing', json={'ra_deg': 1, 'dec_deg': 1}).status_code == 404
        assert client.delete('/api/imaging-projects/nope/framing').status_code == 404

    def test_delete_unlinks_the_log_entries(self, client, user):
        """Deleting a project keeps its log entries, without the link."""
        project_id = _create(client).get_json()['data']['id']
        _session, entry = _log_entry(user, project_id=project_id)
        response = client.delete(f'/api/imaging-projects/{project_id}')
        assert response.get_json() == {'status': 'success', 'unlinked_entries': 1}
        stored = observation_sessions.get_user_sessions(user.user_id)[0]['entries'][0]
        assert stored['id'] == entry['id'] and stored['project_id'] is None
        assert client.delete(f'/api/imaging-projects/{project_id}').status_code == 404


class TestProgressAndLinking:
    def test_link_existing_counts_the_earlier_unlinked_entries_on_the_target(self, client, user):
        """Earlier entries on the target are linked; other targets and linked entries are not."""
        _log_entry(user, date_value='2026-12-01')
        _log_entry(user, name='NGC 1976', date_value='2026-12-02', catalogue_aliases={'Messier': 'M 42'})
        _log_entry(user, name='M 31')
        _log_entry(user, date_value='2026-12-03', project_id='elsewhere')

        response = _create(client, link_existing=True)
        assert response.get_json()['linked_entries'] == 2
        project = response.get_json()['data']
        assert project['progress']['done_minutes'] == 180
        assert project['progress']['night_count'] == 2

        detail = client.get(f'/api/imaging-projects/{project["id"]}').get_json()
        assert [row['date'] for row in detail['entries']] == ['2026-12-01', '2026-12-02']

    def test_a_new_log_entry_links_itself_to_the_project_in_progress(self, client, user):
        project_id = _create(client).get_json()['data']['id']
        session = observation_sessions.create_session(user.user_id, user.username, {'date': '2026-12-12'})
        response = client.post(
            f'/api/observation-sessions/{session["id"]}/entries',
            json={'name': 'M42', 'catalogue': 'Messier', 'integration_minutes': 60},
        )
        assert response.status_code == 201
        assert response.get_json()['data']['project_id'] == project_id

        unlinked = client.post(
            f'/api/observation-sessions/{session["id"]}/entries', json={'name': 'M 42', 'project_id': None}
        )
        assert unlinked.get_json()['data']['project_id'] is None

    def test_an_entry_can_change_or_drop_its_project_but_not_take_an_unknown_one(self, client, user):
        project_id = _create(client).get_json()['data']['id']
        session, entry = _log_entry(user)
        url = f'/api/observation-sessions/{session["id"]}/entries/{entry["id"]}'
        refused = client.put(url, json={'project_id': 'someone-elses'})
        assert refused.status_code == 400
        assert client.put(url, json={'project_id': project_id}).get_json()['data']['project_id'] == project_id
        # An update without project_id leaves the link alone
        assert client.put(url, json={'notes': 'clouds'}).get_json()['data']['project_id'] == project_id
        assert client.put(url, json={'project_id': ''}).get_json()['data']['project_id'] is None

    def test_a_project_in_preparation_starts_with_its_first_capture(self, client, user):
        project_id = _create(client, status='planning').get_json()['data']['id']
        session = observation_sessions.create_session(user.user_id, user.username, {'date': '2026-12-12'})
        client.post(f'/api/observation-sessions/{session["id"]}/entries', json={'name': 'M 42'})
        assert imaging_projects.get_project(user.user_id, project_id)['status'] == 'planning'
        client.post(f'/api/observation-sessions/{session["id"]}/entries', json={'name': 'M 42', 'frame_count': 10})
        assert imaging_projects.get_project(user.user_id, project_id)['status'] == 'active'


class TestTonight:
    def test_only_active_projects_up_tonight_most_urgent_first(self, client):
        """Paused projects and those not up tonight are left out; fewer weeks left comes first."""
        first = _create(client, name='M 42').get_json()['data']['id']
        _create(client, name='M 31')  # second row of the stub: not up tonight
        third = _create(client, name='M 33', filter_goals=[{'filter': 'Ha', 'goal_minutes': 60}]).get_json()['data'][
            'id'
        ]
        paused = _create(client, name='M 51').get_json()['data']['id']
        client.patch(f'/api/imaging-projects/{paused}', json={'status': 'paused'})

        payload = client.get('/api/imaging-projects/tonight').get_json()
        assert [project['id'] for project in payload['projects']] == [third, first]
        assert payload['projects'][0]['advice'] == {'filter': 'Ha', 'reason': 'moon_line'}
        assert payload['projects'][1]['advice'] is None
        assert payload['night']['moon_level'] == 'moonlit'

    def test_an_outlook_failure_leaves_an_empty_list(self, client, monkeypatch):
        def broken(projects, location):
            raise RuntimeError('ephemeris')

        monkeypatch.setattr(imaging_projects_bp_module.imaging_projects, 'season_outlook', broken)
        _create(client)
        assert client.get('/api/imaging-projects/tonight').get_json()['projects'] == []
        listed = client.get('/api/imaging-projects').get_json()
        assert listed['projects'][0]['outlook'] == {}


class TestFailures:
    """Refused updates and unexpected errors on every project route."""

    @staticmethod
    def _boom(*args, **kwargs):
        raise RuntimeError('boom')

    def test_patch_with_a_combination_the_user_cannot_use_is_refused(self, client):
        project_id = _create(client).get_json()['data']['id']
        response = client.patch(f'/api/imaging-projects/{project_id}', json={'combination_id': 'not-mine'})
        assert response.status_code == 400

    def test_framing_save_failure_is_reported(self, client, monkeypatch):
        project_id = _create(client).get_json()['data']['id']
        monkeypatch.setattr(imaging_projects, 'save_user_projects', lambda *args, **kwargs: False)
        url = f'/api/imaging-projects/{project_id}/framing'
        saved = client.put(url, json={'ra_deg': 83.8, 'dec_deg': -5.4})
        assert saved.status_code == 500 and saved.get_json()['error'] == 'save_failed'
        cleared = client.delete(url)
        assert cleared.status_code == 500 and cleared.get_json()['error'] == 'save_failed'

    def test_unexpected_errors_are_500s(self, client, monkeypatch):
        project_id = _create(client).get_json()['data']['id']
        monkeypatch.setattr(imaging_projects_bp_module, '_logged_by_project', self._boom)
        monkeypatch.setattr(imaging_projects, 'delete_project', self._boom)
        monkeypatch.setattr(imaging_projects, 'set_framing', self._boom)
        url = f'/api/imaging-projects/{project_id}'
        assert client.get('/api/imaging-projects').status_code == 500
        assert _create(client, name='M 31').status_code == 500
        assert client.get('/api/imaging-projects/tonight').status_code == 500
        assert client.get(url).status_code == 500
        assert client.patch(url, json={'notes': 'x'}).status_code == 500
        assert client.delete(url).status_code == 500
        assert client.put(f'{url}/framing', json={'ra_deg': 1, 'dec_deg': 1}).status_code == 500
        assert client.delete(f'{url}/framing').status_code == 500
