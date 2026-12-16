"""API tests for the exports blueprint (backend/blueprints/exports.py)."""

import json
import sys
import types

import pytest

from blueprints import exports as exports_bp_module
from tests.exports.conftest import fake_dataset  # noqa: F401 - pytest fixture
from utils.auth import user_manager

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app


@pytest.fixture
def client():
    """Admin-authenticated test client."""
    app.config['TESTING'] = True
    with app.test_client() as test_client:
        user = user_manager.get_user_by_username('admin')
        assert user is not None
        with test_client.session_transaction() as session:
            session['user_id'] = user.user_id
            session['username'] = user.username
            session['role'] = user.role
        yield test_client


@pytest.fixture
def plan_payload(monkeypatch):
    """The plan the route reads, without going through Plan My Night storage."""
    payload = {
        'plan': {
            'plan_date': '2026-12-16',
            'combination_name': 'Refractor / ASI',
            'entries': [
                {'name': 'NGC 7000', 'catalogue': 'OpenNGC', 'planned_minutes': 90},
                {'name': 'Jupiter', 'type': 'Planet'},
            ],
        }
    }
    monkeypatch.setattr(exports_bp_module.plan_my_night, 'get_plan_with_timeline', lambda *a, **k: payload)
    return payload


class TestFormats:
    def test_lists_formats_per_kind(self, client):
        response = client.get('/api/exports/formats')
        assert response.status_code == 200
        formats = response.get_json()['formats']
        assert [item['key'] for item in formats['targets']] == ['csv', 'nina', 'stellarium']
        assert [item['key'] for item in formats['acquisition']] == ['astrobin', 'caption']

    def test_requires_login(self):
        app.config['TESTING'] = True
        with app.test_client() as anonymous:
            assert anonymous.get('/api/exports/formats').status_code == 401


@pytest.mark.usefixtures('fake_dataset')
class TestTargetLists:
    def test_plan_as_nina_file(self, client, plan_payload):
        """A download named after the plan; the moving target is left out of N.I.N.A.'s list."""
        response = client.get('/api/plan-my-night/export/nina')
        assert response.status_code == 200
        assert 'plan-my-night_20261216_Refractor_ASI_nina.csv' in response.headers['Content-Disposition']
        lines = response.get_data(as_text=True).splitlines()
        assert lines[0].startswith('Catalogue Entry,')
        assert lines[1].startswith('NGC 7000,North America Nebula,20h 59m')
        assert len(lines) == 2

    def test_plan_as_stellarium_list_with_translated_title(self, client, plan_payload):
        response = client.get('/api/plan-my-night/export/stellarium?lang=fr')
        assert response.status_code == 200
        document = json.loads(response.get_data(as_text=True))
        (observing_list,) = document['observingLists'].values()
        assert observing_list['name'] == 'MyAstroBoard - Plan My Night 2026-12-16 (Refractor / ASI)'
        assert observing_list['description'] == 'Exporté depuis MyAstroBoard. Coordonnées J2000.'
        assert [item['designation'] for item in observing_list['objects']] == ['NGC 7000', 'Jupiter']

    def test_unknown_format(self, client, plan_payload):
        assert client.get('/api/plan-my-night/export/skysafari').status_code == 400
        assert client.get('/api/plan-my-night/export/caption').status_code == 400

    def test_nothing_placed_is_404_empty(self, client, monkeypatch):
        monkeypatch.setattr(
            exports_bp_module.plan_my_night,
            'get_plan_with_timeline',
            lambda *a, **k: {'plan': {'entries': [{'name': 'Jupiter', 'type': 'Planet'}]}},
        )
        response = client.get('/api/plan-my-night/export/nina')
        assert response.status_code == 404
        assert response.get_json()['reason'] == 'empty'

    def test_wishlist_as_csv(self, client, monkeypatch):
        monkeypatch.setattr(
            exports_bp_module.wishlist,
            'load_user_wishlist',
            lambda *a, **k: {'items': [{'name': 'M 42', 'ra_deg': 83.82, 'dec_deg': -5.39}]},
        )
        response = client.get('/api/wishlist/export/csv')
        assert response.status_code == 200
        assert 'wishlist_csv.csv' in response.headers['Content-Disposition']
        assert response.get_data(as_text=True).splitlines()[1].startswith('M 42,Great Orion Nebula,')

    def test_skytonight_rows_posted(self, client):
        response = client.post('/api/skytonight/export/csv', json={'targets': [{'name': 'NGC 1976'}, {'name': 'M 31'}]})
        assert response.status_code == 200
        rows = response.get_data(as_text=True).splitlines()[1:]
        assert [row.split(',')[0] for row in rows] == ['M 42', 'M 31']

    def test_skytonight_requires_a_list(self, client):
        assert client.post('/api/skytonight/export/csv', json={'targets': 'NGC 7000'}).status_code == 400
        assert client.post('/api/skytonight/export/csv', data='x').status_code == 400


@pytest.mark.usefixtures('fake_dataset')
class TestAcquisitions:
    @pytest.fixture
    def logged_entry(self, client):
        """A session with one entry captured on two filters, deleted afterwards with its Astrodex item."""
        session = client.post('/api/observation-sessions', json={'date': '2026-12-14'}).get_json()['data']
        entry = client.post(
            f"/api/observation-sessions/{session['id']}/entries",
            json={
                'name': 'NGC 7000',
                'catalogue': 'OpenNGC',
                'filter_breakdown': [
                    {'filter': 'Ha', 'frame_count': 20, 'sub_exposure_seconds': 300},
                    {'filter': 'OIII', 'frame_count': 15, 'sub_exposure_seconds': 300},
                ],
            },
        ).get_json()['data']
        yield session, entry
        client.delete(f"/api/observation-sessions/{session['id']}")
        if entry.get('astrodex_item_id'):
            client.delete(f"/api/astrodex/items/{entry['astrodex_item_id']}")

    def test_log_entry_as_astrobin_csv(self, client, logged_entry):
        session, entry = logged_entry
        response = client.get(f"/api/observation-sessions/{session['id']}/entries/{entry['id']}/export/astrobin")
        assert response.status_code == 200
        payload = response.get_json()
        assert payload['format'] == 'astrobin'
        assert payload['filename'] == 'NGC_7000_astrobin.csv'
        assert payload['content'] == 'date,filter,number,duration\n2026-12-14,,20,300\n2026-12-14,,15,300\n'

    def test_log_entry_as_caption_in_french(self, client, logged_entry):
        session, entry = logged_entry
        response = client.get(f"/api/observation-sessions/{session['id']}/entries/{entry['id']}/export/caption?lang=fr")
        assert response.get_json()['content'] == (
            'NGC 7000 (North America Nebula) | Ha 20x300s, OIII 15x300s | Intégration totale : 2h 55m\n'
        )

    def test_astrodex_item_gathers_its_log_entries(self, client, logged_entry):
        _session, entry = logged_entry
        assert entry['astrodex_item_id'], 'a captured entry is registered in Astrodex'
        response = client.get(f"/api/astrodex/items/{entry['astrodex_item_id']}/export/caption")
        assert response.status_code == 200
        assert 'Ha 20x300s, OIII 15x300s' in response.get_json()['content']

    def test_unknown_entry_or_item(self, client):
        assert client.get('/api/observation-sessions/nope/entries/nope/export/caption').status_code == 404
        assert client.get('/api/astrodex/items/nope/export/caption').status_code == 404

    def test_target_format_refused_for_an_acquisition(self, client, logged_entry):
        session, entry = logged_entry
        url = f"/api/observation-sessions/{session['id']}/entries/{entry['id']}/export/nina"
        assert client.get(url).status_code == 400

    def test_entry_without_frames_is_404_empty(self, client):
        session = client.post('/api/observation-sessions', json={'date': '2026-12-14'}).get_json()['data']
        try:
            entry = client.post(f"/api/observation-sessions/{session['id']}/entries", json={'name': 'M 42'}).get_json()[
                'data'
            ]
            response = client.get(f"/api/observation-sessions/{session['id']}/entries/{entry['id']}/export/astrobin")
            assert response.status_code == 404
            assert response.get_json()['reason'] == 'empty'
        finally:
            client.delete(f"/api/observation-sessions/{session['id']}")


class TestFailures:
    """Unknown formats and unexpected errors on every export route."""

    @pytest.fixture
    def boom(self):
        def fail(*args, **kwargs):
            raise RuntimeError('boom')

        return fail

    def test_unknown_format_on_every_route(self, client):
        assert client.get('/api/wishlist/export/skysafari').status_code == 400
        assert client.post('/api/skytonight/export/skysafari', json={'targets': []}).status_code == 400
        assert client.get('/api/astrodex/items/x/export/nina').status_code == 400

    def test_unexpected_errors_are_500s(self, client, monkeypatch, boom):
        monkeypatch.setattr(exports_bp_module.plan_my_night, 'get_plan_with_timeline', boom)
        monkeypatch.setattr(exports_bp_module.wishlist, 'load_user_wishlist', boom)
        monkeypatch.setattr(exports_bp_module.sources, 'targets_from_records', boom)
        monkeypatch.setattr(exports_bp_module.sources, 'entry_pairs', boom)
        monkeypatch.setattr(exports_bp_module.astrodex, 'get_astrodex_item', boom)
        assert client.get('/api/plan-my-night/export/csv').status_code == 500
        assert client.get('/api/wishlist/export/csv').status_code == 500
        assert client.post('/api/skytonight/export/csv', json={'targets': []}).status_code == 500
        assert client.get('/api/observation-sessions/s/entries/e/export/caption').status_code == 500
        assert client.get('/api/astrodex/items/x/export/caption').status_code == 500

    @pytest.mark.usefixtures('fake_dataset')
    def test_an_unreadable_location_dates_the_list_in_utc(self, client, monkeypatch, boom):
        """The list is still sent; only its date falls back to UTC."""
        monkeypatch.setattr(exports_bp_module, '_resolve_active_location', boom)
        response = client.post('/api/skytonight/export/csv', json={'targets': [{'name': 'M 31'}]})
        assert response.status_code == 200

    @pytest.mark.usefixtures('fake_dataset')
    def test_a_location_without_timezone_dates_the_list_in_utc(self, client, monkeypatch):
        monkeypatch.setattr(exports_bp_module, '_resolve_active_location', lambda: {'timezone': ''})
        response = client.post('/api/skytonight/export/csv', json={'targets': [{'name': 'M 31'}]})
        assert response.status_code == 200
