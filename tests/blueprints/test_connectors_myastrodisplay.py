"""Route tests for the MyAstroDisplay blueprint (/api/myastrodisplay/*)."""

import uuid
from unittest.mock import patch

import pytest

from blueprints import connectors_myastrodisplay as bp
from connectors import myastrodisplay_devices as devices
from connectors.myastrodisplay_summary import SETUP_LABEL_KEYS
from db import settings_store
from tests.session_helpers import fill_session

HOME = {
    'id': 'home',
    'name': 'Garden',
    'latitude': 48.85,
    'longitude': 2.35,
    'timezone': 'Europe/Paris',
    'is_install_default': True,
}
DARK = {'id': 'dark', 'name': 'Dark site', 'latitude': 44.1, 'longitude': 6.2, 'timezone': 'Europe/Paris'}


def _config(enabled=True, **settings):
    block = {'enabled': enabled, **settings}
    return {'connectors': {'myastrodisplay': block}, 'locations': [HOME, DARK]}


@pytest.fixture(autouse=True)
def clean_state(monkeypatch):
    for counter in (bp._pair_attempts, bp._pair_polls, bp._summary_polls):
        counter.clear()
    settings_store.put_setting(devices.PAIRINGS_SETTING, {})
    monkeypatch.setattr(bp, 'load_config', lambda: _config())
    yield
    settings_store.put_setting(devices.PAIRINGS_SETTING, {})


@pytest.fixture
def real_user():
    from utils.auth import user_manager

    created = user_manager.create_user(f'display_{uuid.uuid4().hex[:8]}', 'password123', 'user')
    yield created
    user_manager.delete_user(created.user_id)


def _signed_in(user):
    from app import app as flask_app

    flask_app.config['TESTING'] = True
    client = flask_app.test_client()
    with client.session_transaction() as sess:
        fill_session(sess, user)
    return client


@pytest.fixture
def client():
    from app import app as flask_app

    flask_app.config['TESTING'] = True
    # No `with`: several clients take turns in one test, and a client used as a context manager
    # keeps its last request context pushed.
    return flask_app.test_client()


@pytest.fixture
def client_user(real_user):
    return _signed_in(real_user)


@pytest.fixture
def client_admin():
    from utils.auth import user_manager

    admin = user_manager.get_user_by_username('admin')
    assert admin is not None
    return _signed_in(admin)


def _pair_through_routes(client, client_user, name='Desk'):
    """The full pairing as the screen and the browser do it; return the screen's token."""
    started = client.post('/api/myastrodisplay/v1/pair/start', json={'firmware': '0.1.0'}).get_json()
    assert (
        client_user.post('/api/myastrodisplay/devices/pair', json={'code': started['code'], 'name': name}).status_code
        == 201
    )
    polled = client.get(
        '/api/myastrodisplay/v1/pair/poll', headers={'Authorization': f"Bearer {started['pairing_secret']}"}
    )
    assert polled.status_code == 200
    return polled.get_json()['token']


def _fake_summary(config, user, device, poll_interval_s, now=None):
    return {'api': 1, 'generated_at': 'now', 'next_poll_s': poll_interval_s, 'device': device['name']}


class TestDisabledConnector:
    @pytest.mark.parametrize(
        'method, url',
        [
            ('GET', '/api/myastrodisplay/v1/info'),
            ('POST', '/api/myastrodisplay/v1/pair/start'),
            ('GET', '/api/myastrodisplay/v1/pair/poll'),
            ('GET', '/api/myastrodisplay/v1/summary'),
            ('GET', '/api/myastrodisplay/devices'),
            ('POST', '/api/myastrodisplay/devices/pair'),
            ('PATCH', '/api/myastrodisplay/devices/x'),
            ('DELETE', '/api/myastrodisplay/devices/x'),
        ],
    )
    def test_every_route_is_404(self, client_user, monkeypatch, method, url):
        """Off by default: no route answers, signed in or not, pairing included."""
        monkeypatch.setattr(bp, 'load_config', lambda: _config(enabled=False))
        assert client_user.open(url, method=method, json={}).status_code == 404

    def test_admin_routes_are_404_too(self, client_admin, monkeypatch):
        """The admin list is not there either."""
        monkeypatch.setattr(bp, 'load_config', lambda: _config(enabled=False))
        assert client_admin.get('/api/myastrodisplay/admin/devices').status_code == 404
        assert client_admin.delete('/api/myastrodisplay/admin/devices/a/b').status_code == 404


class TestScreenSide:
    def test_info_describes_the_server(self, client):
        """Discovery tells the screen which API versions are served and how often to poll."""
        data = client.get('/api/myastrodisplay/v1/info').get_json()
        assert data['server'] == 'myastroboard'
        assert data['api'] == 1
        assert data['api_versions'] == [1]
        assert data['poll_interval_s'] == 300
        assert set(data['labels']) == set(SETUP_LABEL_KEYS)
        assert data['labels']['pairing_title'] == 'Pairing code'
        assert data['labels']['decimal_separator'] == '.'

    @pytest.mark.parametrize(
        'url, headers, title, separator',
        [
            ('/api/myastrodisplay/v1/info', {'Accept-Language': 'fr-FR,fr;q=0.9,en;q=0.8'}, 'Code de jumelage', ','),
            ('/api/myastrodisplay/v1/info', {'Accept-Language': 'ja,de;q=0.5'}, 'Kopplungscode', ','),
            ('/api/myastrodisplay/v1/info', {'Accept-Language': 'ja'}, 'Pairing code', '.'),
            ('/api/myastrodisplay/v1/info?lang=it', {'Accept-Language': 'fr'}, 'Codice di abbinamento', ','),
            ('/api/myastrodisplay/v1/info?lang=xx', {'Accept-Language': 'es-ES'}, 'Código de emparejamiento', ','),
        ],
    )
    def test_info_labels_follow_the_requested_language(self, client, url, headers, title, separator):
        """Setup texts come in ?lang=, else the best supported Accept-Language entry, else English."""
        data = client.get(url, headers=headers).get_json()
        assert data['labels']['pairing_title'] == title
        assert data['labels']['decimal_separator'] == separator

    def test_pair_start_returns_code_and_secret(self, client):
        """The screen gets a code to display, a secret to poll with, and the poll pace."""
        resp = client.post('/api/myastrodisplay/v1/pair/start', json={})
        assert resp.status_code == 201
        data = resp.get_json()
        assert len(data['code']) == 6
        assert data['pairing_secret']
        assert data['poll_interval_s'] == bp.PAIR_POLL_INTERVAL_S

    def test_pair_start_is_rate_limited_per_ip(self, client):
        """Five pairings a minute per address, then 429 with Retry-After."""
        for _ in range(5):
            assert client.post('/api/myastrodisplay/v1/pair/start', json={}).status_code == 201
        resp = client.post('/api/myastrodisplay/v1/pair/start', json={})
        assert resp.status_code == 429
        assert int(resp.headers['Retry-After']) >= 1

    def test_info_without_a_readable_version_sends_an_empty_one(self, client, monkeypatch):
        """A server whose version cannot be read still answers discovery, with an empty version."""
        from utils import txtconf_loader

        def _unreadable():
            raise OSError('VERSION file missing')

        monkeypatch.setattr(txtconf_loader, 'get_repo_version', _unreadable)
        resp = client.get('/api/myastrodisplay/v1/info')
        assert resp.status_code == 200
        assert resp.get_json()['server_version'] == ''

    def test_pair_poll_is_rate_limited_per_ip(self, client):
        """Thirty pairing polls a minute per address, then 429 with Retry-After."""
        headers = {'Authorization': 'Bearer unknown-secret'}
        for _ in range(30):
            assert client.get('/api/myastrodisplay/v1/pair/poll', headers=headers).status_code == 410
        resp = client.get('/api/myastrodisplay/v1/pair/poll', headers=headers)
        assert resp.status_code == 429
        assert int(resp.headers['Retry-After']) >= 1

    def test_summary_of_a_vanished_account_is_401(self, client, client_user):
        """A valid token whose owner no longer exists is refused like an unknown one."""
        token = _pair_through_routes(client, client_user)
        # Scoped to the request: the fixture's teardown still needs the real lookup to delete the user.
        with patch.object(bp.user_manager, 'get_user_by_id', return_value=None):
            resp = client.get('/api/myastrodisplay/v1/summary', headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 401
        assert resp.get_json() == {'error': 'unauthorized'}

    def test_summary_failure_is_500_without_details(self, client, client_user, monkeypatch):
        """An unexpected error while building the summary is logged and answered with a generic 500."""

        def _broken(*_args, **_kwargs):
            raise RuntimeError('cache file corrupt at /app/data')

        monkeypatch.setattr(bp, 'build_summary', _broken)
        token = _pair_through_routes(client, client_user)
        resp = client.get('/api/myastrodisplay/v1/summary', headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 500
        assert resp.get_json() == {'error': 'Internal server error'}

    def test_poll_states(self, client, client_user):
        """202 while waiting, 200 with the token once, 410 afterwards."""
        started = client.post('/api/myastrodisplay/v1/pair/start', json={}).get_json()
        headers = {'Authorization': f"Bearer {started['pairing_secret']}"}
        assert client.get('/api/myastrodisplay/v1/pair/poll', headers=headers).status_code == 202
        client_user.post('/api/myastrodisplay/devices/pair', json={'code': started['code'], 'name': 'Desk'})
        assert client.get('/api/myastrodisplay/v1/pair/poll', headers=headers).status_code == 200
        assert client.get('/api/myastrodisplay/v1/pair/poll', headers=headers).status_code == 410

    def test_the_code_alone_cannot_collect_the_token(self, client, client_user):
        """Knowing the displayed code is not enough: the poll needs the screen's secret."""
        started = client.post('/api/myastrodisplay/v1/pair/start', json={}).get_json()
        client_user.post('/api/myastrodisplay/devices/pair', json={'code': started['code'], 'name': 'Desk'})
        resp = client.get(f"/api/myastrodisplay/v1/pair/poll?code={started['code']}")
        assert resp.status_code == 410

    def test_summary_needs_a_valid_token(self, client):
        """No token or an unknown one: 401, and the screen goes back to pairing."""
        assert client.get('/api/myastrodisplay/v1/summary').status_code == 401
        resp = client.get('/api/myastrodisplay/v1/summary', headers={'Authorization': 'Bearer mad_nope'})
        assert resp.status_code == 401

    def test_summary_with_etag(self, client, client_user, monkeypatch):
        """200 with an ETag, then 304 for the same content."""
        monkeypatch.setattr(bp, 'build_summary', _fake_summary)
        token = _pair_through_routes(client, client_user)
        headers = {'Authorization': f'Bearer {token}', 'X-MyAstroDisplay-Firmware': '0.1.1'}
        first = client.get('/api/myastrodisplay/v1/summary', headers=headers)
        assert first.status_code == 200
        assert first.get_json()['device'] == 'Desk'
        tag = first.headers['ETag']

        bp._summary_polls.clear()
        second = client.get('/api/myastrodisplay/v1/summary', headers={**headers, 'If-None-Match': tag})
        assert second.status_code == 304
        assert second.headers['ETag'] == tag

    def test_summary_test_fixture_follows_debug_mode(self, client, client_user, monkeypatch):
        """The summary goes through the dev test fixture, told whether the app runs in debug mode."""
        monkeypatch.setattr(bp, 'build_summary', _fake_summary)
        seen = []
        monkeypatch.setattr(bp, 'apply_fixture', lambda summary, debug: seen.append(debug) or {**summary, 'plan': 'x'})
        token = _pair_through_routes(client, client_user)
        resp = client.get('/api/myastrodisplay/v1/summary', headers={'Authorization': f'Bearer {token}'})
        assert resp.get_json()['plan'] == 'x'
        assert seen == [False]

    def test_summary_records_the_visit_and_firmware(self, client, client_user, real_user, monkeypatch):
        """The firmware the screen reports shows up in My screens."""
        monkeypatch.setattr(bp, 'build_summary', _fake_summary)
        token = _pair_through_routes(client, client_user)
        client.get(
            '/api/myastrodisplay/v1/summary',
            headers={'Authorization': f'Bearer {token}', 'X-MyAstroDisplay-Firmware': '0.3.0'},
        )
        device = devices.list_devices(real_user.user_id)[0]
        assert device['firmware'] == '0.3.0'
        assert device['last_seen_at']

    def test_summary_is_rate_limited_per_device(self, client, client_user, monkeypatch):
        """One summary per 30 seconds per screen."""
        monkeypatch.setattr(bp, 'build_summary', _fake_summary)
        token = _pair_through_routes(client, client_user)
        headers = {'Authorization': f'Bearer {token}'}
        assert client.get('/api/myastrodisplay/v1/summary', headers=headers).status_code == 200
        resp = client.get('/api/myastrodisplay/v1/summary', headers=headers)
        assert resp.status_code == 429
        assert 'Retry-After' in resp.headers

    def test_pair_start_busy_is_503_with_retry_after(self, client, monkeypatch):
        """Too many pairings pending: 503 with Retry-After, so the screen knows when to try again."""

        def _busy(*_args, **_kwargs):
            raise devices.PairingError('busy')

        monkeypatch.setattr(devices, 'start_pairing', _busy)
        resp = client.post('/api/myastrodisplay/v1/pair/start', json={'firmware': '0.0.1'})
        assert resp.status_code == 503
        assert resp.get_json() == {'error': 'busy'}
        assert resp.headers['Retry-After'] == str(bp.PAIR_BUSY_RETRY_S)

    def test_pairing_from_one_network_leaves_room_for_the_others(self, client, monkeypatch):
        """The addresses of one IPv6 network are one client: same limit, and same share of the codes."""
        opened = {}

        def _start(address):
            return client.post('/api/myastrodisplay/v1/pair/start', json={}, environ_base={'REMOTE_ADDR': address})

        opened['other'] = _start('2001:db8:9::1').get_json()
        statuses = [_start(f'2001:db8:1:2::{n}').status_code for n in range(1, 8)]
        assert statuses == [201] * 5 + [429] * 2
        bp._pair_attempts.clear()
        assert _start('2001:db8:1:2::8').status_code == 201
        assert len(devices.settings_store.get_setting(devices.PAIRINGS_SETTING)) == 1 + devices.MAX_PENDING_PER_NETWORK
        headers = {'Authorization': f'Bearer {opened["other"]["pairing_secret"]}'}
        assert client.get('/api/myastrodisplay/v1/pair/poll', headers=headers).status_code == 202

    def test_summary_not_ready_is_503(self, client, client_user, monkeypatch):
        """Before the first cache run: 503 with Retry-After."""

        def _not_ready(*_args, **_kwargs):
            raise bp.SummaryNotReady('home')

        monkeypatch.setattr(bp, 'build_summary', _not_ready)
        token = _pair_through_routes(client, client_user)
        resp = client.get('/api/myastrodisplay/v1/summary', headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 503
        assert resp.headers['Retry-After'] == str(bp.NOT_READY_RETRY_S)

    def test_a_device_token_opens_nothing_else(self, client, client_user):
        """The token is read by the screen routes only, never by the session-based API."""
        token = _pair_through_routes(client, client_user)
        headers = {'Authorization': f'Bearer {token}'}
        assert client.get('/api/myastrodisplay/devices', headers=headers).status_code == 401
        assert client.get('/api/auth/preferences', headers=headers).status_code == 401


class TestBrowserSide:
    def test_list_shows_devices_without_token_hash(self, client, client_user):
        """My screens lists the user's screens and their locations, never a token hash."""
        _pair_through_routes(client, client_user, name='Office')
        data = client_user.get('/api/myastrodisplay/devices').get_json()
        assert [d['name'] for d in data['devices']] == ['Office']
        assert 'token_hash' not in data['devices'][0]
        assert data['devices'][0]['effective_location_mode'] == 'default'
        assert data['max_devices'] == 3
        assert all(set(loc) == {'id', 'name'} for loc in data['locations'])

    def test_list_still_shows_a_device_whose_locations_cannot_be_resolved(self, client, client_user, monkeypatch):
        """A failure resolving a screen's locations drops the effective location, not the screen."""
        _pair_through_routes(client, client_user, name='Office')

        def _unresolvable(*_args, **_kwargs):
            raise KeyError('home')

        monkeypatch.setattr(bp, 'resolve_locations', _unresolvable)
        listed = client_user.get('/api/myastrodisplay/devices').get_json()['devices']
        assert [d['name'] for d in listed] == ['Office']
        assert 'effective_location_mode' not in listed[0]
        assert 'display' in listed[0]

    def test_claim_errors(self, client_user, monkeypatch):
        """A wrong code is 400; a user at the cap gets 409."""
        assert client_user.post('/api/myastrodisplay/devices/pair', json={'code': 'abc'}).status_code == 400
        monkeypatch.setattr(bp, 'load_config', lambda: _config(max_devices_per_user=1))
        monkeypatch.setattr(devices, 'list_devices', lambda _uid: [{'id': 'x'}])
        resp = client_user.post('/api/myastrodisplay/devices/pair', json={'code': '123456'})
        assert resp.status_code == 409
        assert resp.get_json()['error'] == 'too_many_devices'

    def test_claims_are_rate_limited(self, client_user):
        """Five code attempts per minute per address, then 429."""
        for _ in range(5):
            client_user.post('/api/myastrodisplay/devices/pair', json={'code': '000000'})
        assert client_user.post('/api/myastrodisplay/devices/pair', json={'code': '000000'}).status_code == 429

    def test_update_location_and_name(self, client, client_user):
        """The user renames a screen and points it at a fixed location."""
        _pair_through_routes(client, client_user)
        device_id = client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]['id']
        resp = client_user.patch(
            f'/api/myastrodisplay/devices/{device_id}',
            json={'name': 'Kitchen', 'location_mode': 'fixed', 'location_ids': ['home']},
        )
        assert resp.status_code == 200
        device = resp.get_json()['device']
        assert device['name'] == 'Kitchen'
        assert device['effective_location_mode'] == 'fixed'

    def test_update_display_settings(self, client, client_user):
        """The user sets brightness, night dimming, orientation and page turning; the list shows them back."""
        _pair_through_routes(client, client_user)
        listed = client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]
        assert listed['display'] == {'brightness_pct': 80, 'dim': None, 'rotation': 0, 'carousel': None}
        settings = {
            'brightness_pct': 70,
            'dim': {'start': '22:30', 'end': '07:00', 'brightness_pct': 10},
            'rotation': 270,
            'carousel': {'interval_s': 30},
        }
        resp = client_user.patch(f'/api/myastrodisplay/devices/{listed["id"]}', json={'display': settings})
        assert resp.status_code == 200
        assert resp.get_json()['device']['display'] == settings
        assert client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]['display'] == settings

    def test_update_refuses_invalid_display_settings(self, client, client_user):
        """An empty or brightening dim window, a bad rotation or a too-fast page turn is 400 and changes nothing."""
        _pair_through_routes(client, client_user)
        device_id = client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]['id']
        for display in (
            {'brightness_pct': 80, 'dim': {'start': '22:00', 'end': '22:00', 'brightness_pct': 10}},
            {'brightness_pct': 30, 'dim': {'start': '22:00', 'end': '07:00', 'brightness_pct': 40}},
            {'brightness_pct': 0},
            {'brightness_pct': 80, 'dim': None, 'rotation': 45},
            {'brightness_pct': 80, 'dim': None, 'carousel': {'interval_s': 5}},
        ):
            resp = client_user.patch(f'/api/myastrodisplay/devices/{device_id}', json={'display': display})
            assert resp.status_code == 400
            assert resp.get_json()['error'] == 'invalid_display'
        listed = client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]
        assert listed['display'] == {'brightness_pct': 80, 'dim': None, 'rotation': 0, 'carousel': None}

    def test_update_refuses_an_inaccessible_location(self, client, client_user):
        """A plain user cannot point a screen at a location not attributed to them."""
        _pair_through_routes(client, client_user)
        device_id = client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]['id']
        resp = client_user.patch(
            f'/api/myastrodisplay/devices/{device_id}', json={'location_mode': 'fixed', 'location_ids': ['dark']}
        )
        assert resp.status_code == 400
        assert resp.get_json()['error'] == 'invalid_location'

    def test_update_refuses_a_blank_name(self, client, client_user):
        """A name made of spaces is refused."""
        _pair_through_routes(client, client_user)
        device_id = client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]['id']
        assert client_user.patch(f'/api/myastrodisplay/devices/{device_id}', json={'name': '   '}).status_code == 400

    def test_revoke_cuts_the_screen_off(self, client, client_user, monkeypatch):
        """After revocation the screen's next summary is 401."""
        monkeypatch.setattr(bp, 'build_summary', _fake_summary)
        token = _pair_through_routes(client, client_user)
        device_id = client_user.get('/api/myastrodisplay/devices').get_json()['devices'][0]['id']
        assert client_user.delete(f'/api/myastrodisplay/devices/{device_id}').status_code == 200
        resp = client.get('/api/myastrodisplay/v1/summary', headers={'Authorization': f'Bearer {token}'})
        assert resp.status_code == 401

    def test_a_user_cannot_touch_another_users_screen(self, client, client_user):
        """Device ids are looked up in the signed-in user's own list only."""
        from utils.auth import user_manager

        other = user_manager.create_user(f'display_{uuid.uuid4().hex[:8]}', 'password123', 'user')
        try:
            _pair_through_routes(client, _signed_in(other))
            device_id = devices.list_devices(other.user_id)[0]['id']
            assert client_user.delete(f'/api/myastrodisplay/devices/{device_id}').status_code == 404
            assert client_user.patch(f'/api/myastrodisplay/devices/{device_id}', json={'name': 'x'}).status_code == 404
            assert len(devices.list_devices(other.user_id)) == 1
        finally:
            user_manager.delete_user(other.user_id)


class TestAdminSide:
    def test_admin_lists_and_revokes_any_screen(self, client, client_user, client_admin, real_user):
        """The admin sees every screen with its owner's name, and can revoke it."""
        _pair_through_routes(client, client_user, name='Lost one')
        listed = client_admin.get('/api/myastrodisplay/admin/devices').get_json()['devices']
        mine = [d for d in listed if d['user_id'] == real_user.user_id]
        assert [d['name'] for d in mine] == ['Lost one']
        assert 'token_hash' not in mine[0]
        assert mine[0]['owner']

        resp = client_admin.delete(f"/api/myastrodisplay/admin/devices/{real_user.user_id}/{mine[0]['id']}")
        assert resp.status_code == 200
        assert devices.list_devices(real_user.user_id) == []

    def test_admin_revoking_an_unknown_screen_is_404(self, client_admin, real_user):
        """Revoking a screen that does not exist answers 404."""
        assert client_admin.delete(f'/api/myastrodisplay/admin/devices/{real_user.user_id}/nope').status_code == 404

    def test_plain_users_cannot_use_the_admin_routes(self, client_user):
        """The admin routes are admin-only."""
        assert client_user.get('/api/myastrodisplay/admin/devices').status_code == 403
        assert client_user.delete('/api/myastrodisplay/admin/devices/a/b').status_code == 403
