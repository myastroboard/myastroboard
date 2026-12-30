"""API tests for the Observation Log import from FITS headers
(/api/observation-sessions/import*, /api/fits-mappings*).

The grouping and merge rules are covered by tests/observation/test_fits_import.py; these
cover authentication, validation, the server-side checks of the reviewed import (target
resolved again, combination access, location), the Astrodex link and the remembered
mappings.
"""

import sys
import types
import uuid
from typing import Any

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from blueprints import observation_sessions as sessions_bp_module
from db import documents
from equipment import equipment_profiles
from observation import astrodex, fits_import, imaging_projects, observation_sessions
from tests.session_helpers import fill_session
from utils.auth import user_manager

DATASET = {
    'm31': {
        'group_id': 'dso-openngc-ngc0224',
        'aliases': {'Messier': 'M 31', 'OpenNGC': 'NGC 0224', 'CommonName': 'Andromeda Galaxy'},
        'object_type': 'Galaxy',
        'constellation': 'And',
        'ra_deg': 10.6848,
        'dec_deg': 41.2690,
    },
}


@pytest.fixture(autouse=True)
def fake_dataset(monkeypatch):
    def lookup(name: Any, catalogue: Any = '') -> dict[str, Any]:
        return dict(DATASET.get(fits_import.normalize_object(str(name)), {}))

    monkeypatch.setattr(fits_import.target_coordinates, 'lookup_dataset_entry', lookup)


def _client_for(user):
    app.config['TESTING'] = True
    test_client = app.test_client()
    with test_client.session_transaction() as session:
        fill_session(session, user)
    return test_client


def _new_user(role: str = 'user'):
    username = f'fitsapi_{uuid.uuid4().hex[:8]}'
    user_manager.create_user(username, 'test123', role)
    return user_manager.get_user_by_username(username)


@pytest.fixture
def user():
    return _new_user()


@pytest.fixture
def client(user):
    with _client_for(user) as test_client:
        yield test_client


def _frame(**fields: Any) -> dict[str, Any]:
    frame = {
        'object': 'M 31',
        'date_obs': '2026-10-04T21:00:00',
        'exposure': 10,
        'filter': 'IRCUT',
        'imagetyp': 'Light',
        'telescop': 'S50_1234',
        'instrume': 'Seestar S50',
        'eqmode': '0',
        'stack_count': 300,
        'total_exposure': 3000,
    }
    frame.update(fields)
    return frame


def _combination(user, name: str = 'Seestar alt-az') -> dict[str, Any]:
    telescope = equipment_profiles.create_telescope(
        user.user_id, {'name': 'S50', 'telescope_type': 'refractor', 'aperture_mm': 50, 'focal_length_mm': 250}
    )
    return equipment_profiles.create_combination(user.user_id, {'name': name, 'telescope_id': telescope['id']})


def _reviewed(preview: dict[str, Any], **fields: Any) -> list[dict[str, Any]]:
    nights = []
    for night in preview['nights']:
        groups = []
        for group in night['groups']:
            reviewed = {key: group[key] for key in ('object', 'telescop', 'instrume', 'eqmode', 'panels', 'filters')}
            reviewed.update(
                {
                    'frame_count': group['frame_count'],
                    'integration_minutes': group['integration_minutes'],
                    'target_name': (group['target'] or {}).get('name') or group['object'],
                    'combination_id': group['combination_id'],
                    'include': True,
                }
            )
            reviewed.update(fields)
            groups.append(reviewed)
        nights.append({**night, 'groups': groups})
    return nights


class TestAccess:
    def test_login_is_required(self):
        app.config['TESTING'] = True
        with app.test_client() as anonymous:
            assert anonymous.post('/api/observation-sessions/import/preview', json={}).status_code == 401
            assert anonymous.get('/api/fits-mappings').status_code == 401

    def test_read_only_role_cannot_import(self):
        with _client_for(_new_user('read-only')) as read_only:
            assert read_only.post('/api/observation-sessions/import/preview', json={}).status_code == 403
            assert read_only.post('/api/observation-sessions/import', json={}).status_code == 403
            assert read_only.get('/api/fits-mappings').status_code == 200
            assert read_only.delete('/api/fits-mappings/equipment/x').status_code == 403


class TestPreview:
    def test_requires_files(self, client):
        assert client.post('/api/observation-sessions/import/preview', json={}).status_code == 400
        assert client.post('/api/observation-sessions/import/preview', json={'frames': 'x'}).status_code == 400

    def test_too_many_files_are_refused(self, client, monkeypatch):
        monkeypatch.setattr(fits_import, 'MAX_FRAMES', 2)
        response = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()] * 3})
        assert response.status_code == 400
        assert response.get_json()['error'] == 'too_many_files'

    def test_more_targets_than_a_real_folder_are_refused(self, client, monkeypatch):
        monkeypatch.setattr(fits_import, 'MAX_GROUPS', 1)
        frames = [_frame(), _frame(object='M 42')]
        response = client.post('/api/observation-sessions/import/preview', json={'frames': frames})
        assert response.status_code == 400
        assert response.get_json() == {'error': 'import_too_large'}

    def test_nights_are_read_in_the_presets_time_zone(self, client, monkeypatch):
        """A preset's own zone wins over the browser's; without one the browser's is used."""
        monkeypatch.setattr(sessions_bp_module, 'get_locations_for_user', lambda config, user: [{'id': 'loc-1'}])
        monkeypatch.setattr(
            sessions_bp_module, 'get_location_by_id', lambda config, location_id: {'timezone': 'Pacific/Auckland'}
        )
        # 23:30 UTC: 01:30 in Paris (still the night of the 4th), 12:30 in Auckland (the 5th)
        frames = [_frame(date_obs='2026-10-04T23:30:00')]
        with_preset = client.post(
            '/api/observation-sessions/import/preview',
            json={'frames': frames, 'location_id': 'loc-1', 'timezone': 'Europe/Paris'},
        ).get_json()
        assert with_preset['timezone'] == 'Pacific/Auckland'
        assert with_preset['nights'][0]['date'] == '2026-10-05'
        browser = client.post(
            '/api/observation-sessions/import/preview', json={'frames': frames, 'timezone': 'Europe/Paris'}
        ).get_json()
        assert browser['timezone'] == 'Europe/Paris' and browser['nights'][0]['date'] == '2026-10-04'

    def test_a_preset_the_user_cannot_use_or_without_zone_gives_the_browsers_zone(self, client, monkeypatch):
        monkeypatch.setattr(sessions_bp_module, 'get_locations_for_user', lambda config, user: [{'id': 'loc-1'}])
        monkeypatch.setattr(sessions_bp_module, 'get_location_by_id', lambda config, location_id: {'timezone': ''})
        for location_id in ('loc-1', 'someone-elses'):
            data = client.post(
                '/api/observation-sessions/import/preview',
                json={'frames': [_frame()], 'location_id': location_id, 'timezone': 'Europe/Paris'},
            ).get_json()
            assert data['timezone'] == 'Europe/Paris'

    def test_unexpected_error_is_a_500(self, client, monkeypatch):
        def fail(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError('boom')

        monkeypatch.setattr(fits_import, 'build_preview', fail)
        response = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]})
        assert response.status_code == 500

    def test_preview_resolves_the_target(self, client):
        data = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        group = data['nights'][0]['groups'][0]
        assert group['target']['name'] == 'M 31'
        assert group['stacked'] and group['frame_count'] == 300


class TestImport:
    def test_full_import_links_astrodex_and_remembers_the_camera(self, client, user):
        combination = _combination(user)
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        response = client.post(
            '/api/observation-sessions/import',
            json={
                'nights': _reviewed(preview, combination_id=combination['id']),
                'location_name': 'Field',
                'location_latitude': 45.1234,
                'location_longitude': 5.4321,
            },
        )
        assert response.status_code == 201
        result = response.get_json()
        assert result['created_entries'] == 1 and 'touched' not in result
        session = observation_sessions.get_session(user.user_id, result['session_ids'][0])
        assert session['combination_id'] == combination['id']
        assert session['combination_name'] == 'Seestar alt-az'
        assert session['location_name'] == 'Field' and session['location_latitude'] == 45.1234
        entry = session['entries'][0]
        assert entry['combination_id'] is None
        assert entry['astrodex_item_id']
        assert astrodex.find_item_in_astrodex(user.user_id, 'M 31', 'Messier')

        # The camera is remembered: the next preview suggests the combination
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        assert preview['nights'][0]['groups'][0]['combination_id'] == combination['id']

    def test_a_combination_the_user_cannot_use_is_dropped(self, client, user):
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        response = client.post(
            '/api/observation-sessions/import', json={'nights': _reviewed(preview, combination_id='not-mine')}
        )
        session = observation_sessions.get_session(user.user_id, response.get_json()['session_ids'][0])
        assert session['combination_id'] is None
        assert fits_import.load_mappings(user.user_id)['equipment'] == []

    def test_target_is_resolved_again_and_free_names_are_remembered(self, client, user):
        """A name typed for an unknown OBJECT is kept, and remembered for that OBJECT."""
        frames = [_frame(object='Andromeda wide field')]
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': frames}).get_json()
        assert preview['nights'][0]['groups'][0]['target'] is None
        nights = _reviewed(preview, target_name='M31', catalogue_group_id='spoofed')
        result = client.post('/api/observation-sessions/import', json={'nights': nights}).get_json()
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert entry['name'] == 'M 31' and entry['catalogue_group_id'] == 'dso-openngc-ngc0224'
        objects = fits_import.load_mappings(user.user_id)['objects']
        assert [(row['object'], row['target']) for row in objects] == [('Andromeda wide field', 'M 31')]

    def test_unknown_name_is_kept_as_typed(self, client, user):
        preview = client.post(
            '/api/observation-sessions/import/preview', json={'frames': [_frame(object='Comet C/2026 A1')]}
        ).get_json()
        result = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview)}).get_json()
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert entry['name'] == 'Comet C/2026 A1'

    def test_malformed_nights_and_nameless_groups_are_left_out(self, client, user):
        """A night that is not an object, or a group whose target name was cleared, is skipped."""
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        nights = _reviewed(preview)
        nights[0]['groups'].append({**nights[0]['groups'][0], 'target_name': ''})
        response = client.post('/api/observation-sessions/import', json={'nights': ['junk', *nights]})
        assert response.status_code == 201 and response.get_json()['created_entries'] == 1

    def test_a_combination_chosen_for_files_without_camera_is_not_remembered(self, client, user):
        combination = _combination(user)
        preview = client.post(
            '/api/observation-sessions/import/preview', json={'frames': [_frame(telescop='')]}
        ).get_json()
        nights = _reviewed(preview, combination_id=combination['id'])
        result = client.post('/api/observation-sessions/import', json={'nights': nights}).get_json()
        session = observation_sessions.get_session(user.user_id, result['session_ids'][0])
        assert session['combination_id'] == combination['id']
        assert fits_import.load_mappings(user.user_id)['equipment'] == []

    @pytest.mark.parametrize('limit', ['MAX_NIGHTS', 'MAX_GROUPS', 'MAX_FILTER_ROWS'])
    def test_larger_than_a_real_import_is_refused_whole(self, client, user, monkeypatch, limit):
        """Nothing is written rather than a part of what was reviewed."""
        frames = [_frame(), _frame(date_obs='2026-10-10T21:00:00')]
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': frames}).get_json()
        monkeypatch.setattr(fits_import, limit, 1)
        response = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview)})
        assert response.status_code == 400
        assert response.get_json() == {'error': 'import_too_large'}
        assert observation_sessions.get_user_sessions(user.user_id) == []

    def test_every_document_is_written_once(self, client, user, monkeypatch):
        """However many targets, the Astrodex and the projects are saved once, the log once more for its links."""
        project = imaging_projects.create_project(
            user.user_id, user.username, {'name': 'T1', 'status': 'planning', 'goal_minutes': 60}
        )
        frames = [_frame(object=f'T{number}') for number in range(40)]
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': frames}).get_json()
        saved: list[str] = []
        put_document = documents.put_document

        def counted(user_id: str, kind: str, *args: Any, **kwargs: Any) -> Any:
            saved.append(kind)
            return put_document(user_id, kind, *args, **kwargs)

        monkeypatch.setattr(documents, 'put_document', counted)
        response = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview)})
        assert response.status_code == 201
        assert saved.count(astrodex.ASTRODEX_KIND) == 1
        assert saved.count(imaging_projects.PROJECTS_KIND) == 1
        assert saved.count(observation_sessions.SESSIONS_KIND) == 2

        entries = observation_sessions.get_user_sessions(user.user_id)[0]['entries']
        items = {item['id']: item['name'] for item in astrodex.load_user_astrodex(user.user_id)['items']}
        assert len(entries) == len(items) == 40
        assert all(items[entry['astrodex_item_id']] == entry['name'] for entry in entries)
        assert [entry['name'] for entry in entries if entry['project_id']] == ['T1']
        assert imaging_projects.get_project(user.user_id, project['id'])['status'] == 'active'

    def test_astrodex_failure_keeps_the_import(self, client, user, monkeypatch):
        """The log is what the user asked for: a link that fails is not a failed import."""
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()

        def fail(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError('unavailable')

        monkeypatch.setattr(sessions_bp_module.astrodex, 'ensure_astrodex_items', fail)
        response = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview)})
        assert response.status_code == 201
        assert observation_sessions.get_user_sessions(user.user_id)[0]['entries'][0]['astrodex_item_id'] is None

    def test_an_entry_gone_before_the_astrodex_link_is_skipped(self, client, user, monkeypatch):
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        monkeypatch.setattr(sessions_bp_module.observation_sessions, 'get_user_sessions', lambda *args: [])
        response = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview)})
        assert response.status_code == 201
        assert not astrodex.find_item_in_astrodex(user.user_id, 'M 31', 'Messier')

    def test_unexpected_error_is_a_500(self, client, monkeypatch):
        def fail(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError('boom')

        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        monkeypatch.setattr(fits_import, 'apply_import', fail)
        response = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview)})
        assert response.status_code == 500

    def test_nothing_selected_is_a_400(self, client):
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        assert client.post('/api/observation-sessions/import', json={'nights': []}).status_code == 400
        response = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview, include=False)})
        assert response.status_code == 400
        assert response.get_json()['error'] == 'nothing_to_import'

    def test_counts_that_are_not_numbers_are_not_a_500(self, client, user):
        """A tampered review completing an entry is cleaned, not stored or crashed on."""
        first = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame(filter='')]})
        client.post('/api/observation-sessions/import', json={'nights': _reviewed(first.get_json())})
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame(filter='')]})
        nights = _reviewed(preview.get_json(), frame_count='abc', integration_minutes={'x': 1})
        nights[0]['groups'][0]['filters'] = [{'filter': '', 'frame_count': 1e15, 'sub_exposure_seconds': 'x'}]
        response = client.post('/api/observation-sessions/import', json={'nights': nights})
        assert response.status_code == 201
        entry = observation_sessions.get_user_sessions(user.user_id)[0]['entries'][0]
        assert entry['frame_count'] == 300 and entry['integration_minutes'] == 50.0

    def test_each_new_night_gets_its_own_moon(self, client, user, monkeypatch):
        """The Moon is computed for every night the import adds, from its own date."""
        monkeypatch.setattr(sessions_bp_module, '_compute_moon_illumination_for_date', lambda date: float(date[-2:]))
        frames = [_frame(), _frame(date_obs='2026-10-10T21:00:00'), _frame(date_obs='2026-10-12T21:00:00')]
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': frames}).get_json()
        result = client.post('/api/observation-sessions/import', json={'nights': _reviewed(preview)}).get_json()
        session = observation_sessions.get_session(user.user_id, result['session_ids'][0])
        moons = {night['date']: night['moon_illumination_percent'] for night in session['nights']}
        assert moons == {'2026-10-04': 4.0, '2026-10-10': 10.0, '2026-10-12': 12.0}


class TestFilterLinks:
    def test_linked_filter_is_saved_on_the_row_and_remembered(self, client, user):
        """The row takes the equipment filter's name, and the next preview suggests it."""
        equipment_filter = equipment_profiles.create_filter(
            user.user_id, {'name': 'UV/IR Cut', 'filter_type': 'Broadband'}
        )
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        nights = _reviewed(preview)
        nights[0]['groups'][0]['filters'][0]['filter_id'] = equipment_filter['id']
        result = client.post('/api/observation-sessions/import', json={'nights': nights}).get_json()
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        row = entry['filter_breakdown'][0]
        assert row['filter_id'] == equipment_filter['id'] and row['filter'] == 'UV/IR Cut'

        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        suggested = preview['nights'][0]['groups'][0]['filters'][0]
        assert suggested['filter_id'] == equipment_filter['id'] and suggested['filter_remembered'] is True
        listed = client.get('/api/fits-mappings').get_json()['filters']
        assert [(row['filter'], row['filter_name']) for row in listed] == [('IRCUT', 'UV/IR Cut')]

    def test_a_linked_row_without_header_value_takes_the_filter_name_only(self, client, user):
        """Nothing to remember without a FILTER value; malformed rows are dropped."""
        equipment_filter = equipment_profiles.create_filter(user.user_id, {'name': 'L-Pro', 'filter_type': 'Broadband'})
        preview = client.post(
            '/api/observation-sessions/import/preview', json={'frames': [_frame(filter='')]}
        ).get_json()
        nights = _reviewed(preview)
        group = nights[0]['groups'][0]
        group['filters'] = ['junk', {**group['filters'][0], 'filter_id': equipment_filter['id']}]
        result = client.post('/api/observation-sessions/import', json={'nights': nights}).get_json()
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert [(row['filter'], row['filter_id']) for row in entry['filter_breakdown']] == [
            ('L-Pro', equipment_filter['id'])
        ]
        assert fits_import.load_mappings(user.user_id)['filters'] == []

    def test_linking_a_filter_between_two_imports_does_not_double_it(self, client, user):
        """First import before the filter exists, second once it is linked: one row, same count."""
        first = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        result = client.post('/api/observation-sessions/import', json={'nights': _reviewed(first)}).get_json()
        equipment_filter = equipment_profiles.create_filter(
            user.user_id, {'name': 'UV/IR Cut', 'filter_type': 'Broadband'}
        )
        second = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        assert second['nights'][0]['existing_session_id'] == result['session_ids'][0]
        nights = _reviewed(second)
        nights[0]['groups'][0]['filters'][0]['filter_id'] = equipment_filter['id']
        client.post('/api/observation-sessions/import', json={'nights': nights})
        entry = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0]
        assert [(row['filter'], row['filter_id'], row['frame_count']) for row in entry['filter_breakdown']] == [
            ('IRCUT', equipment_filter['id'], 300)
        ]

    def test_a_filter_the_user_cannot_use_is_dropped(self, client, user):
        preview = client.post('/api/observation-sessions/import/preview', json={'frames': [_frame()]}).get_json()
        nights = _reviewed(preview)
        nights[0]['groups'][0]['filters'][0]['filter_id'] = 'not-mine'
        result = client.post('/api/observation-sessions/import', json={'nights': nights}).get_json()
        row = observation_sessions.get_session(user.user_id, result['session_ids'][0])['entries'][0][
            'filter_breakdown'
        ][0]
        assert row['filter_id'] is None and row['filter'] == 'IRCUT'
        assert fits_import.load_mappings(user.user_id)['filters'] == []


class TestMappings:
    def test_list_and_forget(self, client, user):
        combination = _combination(user, 'EQ rig')
        mappings = fits_import.load_mappings(user.user_id)
        fits_import.remember_equipment(mappings, 'S50_1234', '1', 'Seestar S50', combination['id'])
        fits_import.save_mappings(user.user_id, mappings)
        data = client.get('/api/fits-mappings').get_json()
        assert data['equipment'][0]['combination_name'] == 'EQ rig'
        mapping_id = data['equipment'][0]['id']
        assert client.delete(f'/api/fits-mappings/equipment/{mapping_id}').status_code == 200
        assert client.delete(f'/api/fits-mappings/equipment/{mapping_id}').status_code == 404
        assert client.get('/api/fits-mappings').get_json()['equipment'] == []

    def test_unexpected_errors_are_500s(self, client, monkeypatch):
        def fail(*args: Any, **kwargs: Any) -> None:
            raise RuntimeError('boom')

        monkeypatch.setattr(fits_import, 'load_mappings', fail)
        monkeypatch.setattr(fits_import, 'delete_mapping', fail)
        assert client.get('/api/fits-mappings').status_code == 500
        assert client.delete('/api/fits-mappings/equipment/x').status_code == 500

    def test_mappings_are_private(self, client, user):
        mappings = fits_import.load_mappings(user.user_id)
        fits_import.remember_object(mappings, 'Field 1', 'M 31')
        fits_import.save_mappings(user.user_id, mappings)
        with _client_for(_new_user()) as other:
            assert other.get('/api/fits-mappings').get_json()['objects'] == []
            mapping_id = fits_import.load_mappings(user.user_id)['objects'][0]['id']
            assert other.delete(f'/api/fits-mappings/objects/{mapping_id}').status_code == 404
