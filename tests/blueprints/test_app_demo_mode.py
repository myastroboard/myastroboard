"""Route-level tests for the public demo mode (DEMO_MODE=true).

A visitor is signed in automatically on the shared demo account, reads everything,
keeps UI preferences in their own session, and every write is refused with a 403.
"""

import sys
import types

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from tests.session_helpers import fill_session
from utils.auth import ROLE_ADMIN, user_manager


@pytest.fixture
def demo_client(monkeypatch):
    """A fresh visitor on an instance running with DEMO_MODE on."""
    monkeypatch.setenv('DEMO_MODE', 'true')
    monkeypatch.delenv('DEMO_USERNAME', raising=False)
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def demo_visitor(demo_client):
    """A visitor who already opened the demo, so the session is the demo account."""
    response = demo_client.get('/')
    assert response.status_code == 200
    return demo_client


@pytest.fixture
def owner_client(monkeypatch):
    """The maintainer, signed in with their own password on an instance running with DEMO_MODE on."""
    monkeypatch.setenv('DEMO_MODE', 'true')
    app.config['TESTING'] = True
    owner = user_manager.create_user('owner', 'their-own-password', ROLE_ADMIN)
    with app.test_client() as c:
        with c.session_transaction() as sess:
            fill_session(sess, owner)
        yield c


def test_index_signs_a_visitor_in_on_the_demo_account(demo_client):
    """Opening the app on a demo lands in the dashboard, with the demo banner, instead of /login."""
    response = demo_client.get('/')
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert 'id="demo-banner"' in page
    assert '<meta name="demo-mode" content="1">' in page
    status = demo_client.get('/api/auth/status').get_json()
    assert status['authenticated'] is True
    assert status['username'] == 'demo'
    assert status['demo_mode'] is True


def test_index_without_demo_mode_still_redirects_to_login(client, monkeypatch):
    """A normal install keeps asking for a sign-in and never shows the banner."""
    monkeypatch.delenv('DEMO_MODE', raising=False)
    response = client.get('/')
    assert response.status_code == 302
    assert '/login' in response.headers['Location']


def test_index_falls_back_to_login_when_the_demo_account_cannot_be_made(demo_client, monkeypatch):
    """If the demo account cannot be created, the visitor gets the normal sign-in page."""
    from utils import demo_mode

    monkeypatch.setattr(demo_mode, 'get_or_create_demo_user', lambda um: None)
    response = demo_client.get('/')
    assert response.status_code == 302
    assert '/login' in response.headers['Location']


def test_login_page_leads_into_the_demo(demo_client):
    """/login on a demo sends the visitor into the app (which signs them in)."""
    response = demo_client.get('/login')
    assert response.status_code == 302
    assert response.headers['Location'].endswith('/')


def test_login_page_with_signin_shows_the_form(demo_client):
    """/login?signin keeps the real sign-in form reachable for the maintainer."""
    response = demo_client.get('/login?signin=1')
    assert response.status_code == 200


def test_login_page_with_signin_shows_the_form_to_a_demo_visitor(demo_client):
    """A browser already browsing the demo (session cookie kept) still reaches the real form."""
    demo_client.get('/')  # signs the visitor in on the demo account
    assert demo_client.get('/login?signin=1').status_code == 200
    assert demo_client.get('/login').status_code == 302


def test_login_page_with_signin_redirects_another_signed_in_account(owner_client):
    """Someone signed in on their own account has nothing to sign in to: back to the app."""
    response = owner_client.get('/login?signin=1')
    assert response.status_code == 302


def test_status_flag_is_false_for_another_account(owner_client):
    """The maintainer signed in on the demo instance is not treated as a demo visitor."""
    status = owner_client.get('/api/auth/status').get_json()
    assert status['authenticated'] is True
    assert status['demo_mode'] is False


def test_a_visitor_session_ends_with_the_demo(demo_visitor, monkeypatch):
    """Opened without a password, a visitor's session opens nothing once demo mode is off."""
    assert demo_visitor.get('/api/auth/preferences').status_code == 200
    monkeypatch.setenv('DEMO_MODE', 'false')
    assert demo_visitor.get('/api/auth/preferences').status_code == 401
    assert demo_visitor.get('/').headers['Location'].endswith('/login')


def test_a_visitor_session_ends_when_another_account_becomes_the_demo_one(demo_visitor, monkeypatch):
    """The account visitors shared is then somebody's again."""
    monkeypatch.setenv('DEMO_USERNAME', 'showcase')
    assert demo_visitor.get('/api/auth/preferences').status_code == 401


def test_a_renamed_demo_account_stays_read_only_for_its_visitors(demo_visitor, monkeypatch):
    """A visitor is recognized by how the session was opened, not by the name it holds."""
    user_manager.update_user(user_manager.get_user_by_username('demo').user_id, username='showcase')
    monkeypatch.setenv('DEMO_USERNAME', 'showcase')
    assert demo_visitor.post('/api/astrodex/items', json={'name': 'M31'}).status_code == 403
    assert demo_visitor.get('/api/auth/preferences').status_code == 401


def test_a_session_on_the_default_password_is_refused_on_a_demo(client_admin, monkeypatch):
    """As at sign-in: anyone could have opened it before the demo was turned on."""
    assert client_admin.get('/api/config').status_code == 200
    monkeypatch.setenv('DEMO_MODE', 'true')
    assert client_admin.get('/api/config').status_code == 401


def test_signing_a_visitor_out_stores_nothing_on_the_shared_account(demo_visitor):
    """Visitors come and go: their sign-outs would fill the list kept on the account."""
    assert demo_visitor.post('/api/auth/logout').status_code == 200
    assert user_manager.get_user_by_username('demo').ended_sessions == {}


@pytest.mark.parametrize(
    ('method', 'path'),
    [
        ('post', '/api/astrodex/items'),
        ('delete', '/api/plan-my-night/clear'),
        ('post', '/api/locations/active'),
        ('post', '/api/push/subscribe'),
        ('post', '/api/auth/change-password'),
        ('post', '/api/translate/on-demand'),
    ],
)
def test_writes_from_the_demo_session_are_refused(demo_visitor, method, path):
    """Every write from the demo account answers the demo 403, before the route runs."""
    response = getattr(demo_visitor, method)(path, json={})
    assert response.status_code == 403
    assert response.get_json()['error'] == 'demo_read_only'


def test_reads_from_the_demo_session_work(demo_visitor):
    """Reading routes answer normally for a demo visitor."""
    response = demo_visitor.get('/api/auth/preferences')
    assert response.status_code == 200


def test_allowlisted_calculation_runs_for_the_demo_session(demo_visitor):
    """A pure calculation (coordinate conversion) is not a write and still answers."""
    response = demo_visitor.post('/api/convert-coordinates', json={})
    assert response.get_json().get('error') != 'demo_read_only'


@pytest.mark.parametrize(
    'path',
    [
        '/api/astrodex/upload',
        '/api/profile/avatar',
        '/api/observation-sessions/any-session/attachments',
        '/api/backup/restore',
    ],
)
def test_uploads_from_the_demo_session_are_refused_before_reading_the_file(demo_visitor, monkeypatch, path):
    """A file sent by a visitor never reaches a route, nor the disk: the guard answers first."""
    import io

    from werkzeug.formparser import FormDataParser

    def must_not_parse(*args, **kwargs):
        raise AssertionError('the upload body was parsed')

    monkeypatch.setattr(FormDataParser, 'parse', must_not_parse)
    payload = {'file': (io.BytesIO(b'<?php system($_GET["c"]); ?>'), 'shell.php.jpg')}
    response = demo_visitor.post(path, data=payload, content_type='multipart/form-data')
    assert response.status_code == 403
    assert response.get_json()['error'] == 'demo_read_only'


@pytest.mark.parametrize(
    ('method', 'path'),
    [
        ('post', '/api/observation-sessions/import'),
        ('post', '/api/imaging-projects'),
        ('patch', '/api/imaging-projects/any-project'),
        ('put', '/api/imaging-projects/any-project/framing'),
        ('delete', '/api/fits-mappings/equipment/any-mapping'),
    ],
)
def test_new_writes_of_1_10_are_refused(demo_visitor, method, path):
    """The imaging projects and the FITS import itself stay read-only in the demo."""
    response = getattr(demo_visitor, method)(path, json={})
    assert response.status_code == 403
    assert response.get_json()['error'] == 'demo_read_only'


def _fits_record():
    return {
        'object': 'M 31',
        'date_obs': '2026-10-04T21:00:00',
        'exposure': 300,
        'filter': 'Ha',
        'imagetyp': 'Light',
        'telescop': 'Refractor',
        'instrume': 'Camera',
        'eqmode': '',
    }


def test_fits_import_preview_runs_for_the_demo_session_and_stores_nothing(demo_visitor):
    """A visitor sees the review of their files (headers only); nothing is written."""
    from observation import fits_import, observation_sessions

    demo = user_manager.get_user_by_username('demo')
    sessions_before = observation_sessions.get_user_sessions(demo.user_id)
    mappings_before = fits_import.load_mappings(demo.user_id)
    response = demo_visitor.post(
        '/api/observation-sessions/import/preview', json={'frames': [_fits_record()], 'timezone': 'UTC'}
    )
    assert response.status_code == 200
    assert response.get_json()['nights'][0]['groups'][0]['frame_count'] == 1
    assert observation_sessions.get_user_sessions(demo.user_id) == sessions_before
    assert fits_import.load_mappings(demo.user_id) == mappings_before


def test_skytonight_export_runs_for_the_demo_session(demo_visitor):
    """Exporting the listed SkyTonight rows builds a file, and writes nothing."""
    response = demo_visitor.post('/api/skytonight/export/csv', json={'targets': []})
    assert (response.get_json(silent=True) or {}).get('error') != 'demo_read_only'
    assert response.status_code != 403


def test_an_allowed_demo_write_has_a_body_size_cap(demo_visitor, monkeypatch):
    """Past the cap, the request is refused before its body is read (every visitor is signed in)."""
    from utils import request_limits

    monkeypatch.setitem(request_limits._ENDPOINT_MAX_BYTES, 'observation_sessions.preview_fits_import', 2000)
    frames = [_fits_record() for _ in range(40)]
    response = demo_visitor.post('/api/observation-sessions/import/preview', json={'frames': frames})
    assert response.status_code == 413
    small = demo_visitor.post('/api/observation-sessions/import/preview', json={'frames': frames[:1]})
    assert small.status_code == 200


def test_writes_from_another_account_are_not_blocked(owner_client):
    """The maintainer's account keeps full write access on a demo instance."""
    response = owner_client.post('/api/astrodex/items', json={})
    assert response.status_code != 401
    assert (response.get_json() or {}).get('error') != 'demo_read_only'


def test_preferences_stay_in_the_visitor_session(demo_client, monkeypatch):
    """A visitor's theme choice is theirs alone: saved in their session, not on the shared account."""
    demo_client.get('/')
    demo_user = user_manager.get_user_by_username('demo')

    response = demo_client.put('/api/auth/preferences', json={'preferences': {'theme_mode': 'dark', 'bogus': 1}})
    assert response.status_code == 200
    assert response.get_json()['preferences']['theme_mode'] == 'dark'
    assert demo_client.get('/api/auth/preferences').get_json()['preferences']['theme_mode'] == 'dark'

    # The shared account itself is unchanged, and another visitor gets the default
    assert user_manager.get_user_preferences(demo_user.user_id)['theme_mode'] == 'auto'
    with app.test_client() as other:
        other.get('/')
        assert other.get('/api/auth/preferences').get_json()['preferences']['theme_mode'] == 'auto'


def test_preferences_cannot_override_server_state(demo_visitor):
    """A visitor cannot point the shared account at another location through preferences."""
    demo_visitor.put('/api/auth/preferences', json={'preferences': {'location': {'active_location_id': 'evil'}}})
    with demo_visitor.session_transaction() as sess:
        assert 'location' not in sess.get('demo_preferences', {})


def test_invalid_preferences_are_rejected_for_the_demo_session(demo_visitor):
    """Session-scoped preferences are validated exactly like stored ones."""
    response = demo_visitor.put('/api/auth/preferences', json={'preferences': {'theme_mode': 'neon'}})
    assert response.status_code == 400
    assert response.get_json()['error_key'] == 'settings.pref_invalid_theme'


def test_non_dict_preferences_are_rejected_for_the_demo_session(demo_visitor):
    """A preferences payload that is not an object is a bad request."""
    response = demo_visitor.put('/api/auth/preferences', json={'preferences': ['dark']})
    assert response.status_code == 400


def test_password_sign_in_on_the_demo_account_is_refused(demo_client):
    """The demo account is never signed in with a password, even a correct one."""
    user_manager.create_user('demo', 'known-password', 'user')
    response = demo_client.post('/api/auth/login', json={'username': 'demo', 'password': 'known-password'})
    assert response.status_code == 403
    assert response.get_json()['error_key'] == 'demo.signin_refused'


def test_default_password_sign_in_is_refused_on_a_demo(demo_client):
    """admin/admin on a public demo would hand the instance to anyone: it is refused."""
    response = demo_client.post('/api/auth/login', json={'username': 'admin', 'password': 'admin'})
    assert response.status_code == 403
    assert response.get_json()['error_key'] == 'demo.signin_refused'


@pytest.mark.parametrize('new_name', ['Admin', 'maintainer'])
def test_default_password_sign_in_is_refused_after_a_renaming(demo_client, new_name):
    user_manager.update_user(user_manager.get_user_by_username('admin').user_id, username=new_name)
    response = demo_client.post('/api/auth/login', json={'username': new_name, 'password': 'admin'})
    assert response.status_code == 403
    assert response.get_json()['error_key'] == 'demo.signin_refused'


def test_real_account_signs_in_on_a_demo(demo_client):
    """An account with its own password signs in normally on a demo instance."""
    user_manager.create_user('maintainer', 'a-strong-password', 'admin')
    response = demo_client.post('/api/auth/login', json={'username': 'maintainer', 'password': 'a-strong-password'})
    assert response.status_code == 200
    assert response.get_json()['username'] == 'maintainer'


def test_logout_then_return_signs_in_again(demo_visitor):
    """Logging out of the demo is allowed; the next visit simply opens the demo again."""
    assert demo_visitor.post('/api/auth/logout').status_code == 200
    assert demo_visitor.get('/api/auth/status').get_json()['authenticated'] is False
    assert demo_visitor.get('/').status_code == 200
    assert demo_visitor.get('/api/auth/status').get_json()['authenticated'] is True


def test_demo_preferences_carry_no_language_until_the_visitor_picks_one(demo_visitor):
    """The browser language applies on a demo; a language picked by the visitor is then kept."""
    assert 'language' not in demo_visitor.get('/api/auth/preferences').get_json()['preferences']
    demo_visitor.put('/api/auth/preferences', json={'preferences': {'language': 'fr'}})
    assert demo_visitor.get('/api/auth/preferences').get_json()['preferences']['language'] == 'fr'
