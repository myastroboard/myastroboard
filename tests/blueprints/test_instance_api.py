"""The identity of the instance over HTTP: settings, logo, and the pages that show it.

The sign-in page shows it to anybody, so these tests also check what it must never do: run what the
admin typed, serve the file that was sent, or let somebody else change it.
"""

import io
import json
import re
import sys
import types

import pytest
from PIL import Image

from utils import app_settings, instance_identity
from utils.auth import ROLE_READ_ONLY, user_manager

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from tests.session_helpers import fill_session
from tests.utils.picture_files import encoded

SCRIPT = '<script>alert(1)</script>'


@pytest.fixture(autouse=True)
def instance_dir(tmp_path, monkeypatch):
    directory = tmp_path / 'instance'
    monkeypatch.setattr(instance_identity, 'INSTANCE_DIR', str(directory))
    return directory


def _png(size=(64, 64)):
    return encoded(Image.new('RGBA', size, (20, 90, 200, 255)), 'PNG')


def test_a_picture_address_never_carries_the_session_cookie():
    """A proxy told to cache pictures keeps the whole answer, and gives it to the next visitor."""
    user_manager.create_user('picture-cookie', 'password-123', 'user')
    user = user_manager.get_user_by_username('picture-cookie')
    with_cookie = []
    for path in ('/instance/logo.png', '/api/astrodex/images/a.jpg', '/static/favicon.ico', '/', '/api/profile'):
        browser = app.test_client()
        with browser.session_transaction() as session:
            fill_session(session, user)
            session.permanent = True
        if browser.get(path).headers.get('Set-Cookie'):
            with_cookie.append(path)
    assert with_cookie == ['/', '/api/profile']


def _upload(test_client, data=None, filename='logo.png'):
    return test_client.post(
        '/api/admin/instance/logo',
        data={'file': (io.BytesIO(_png() if data is None else data), filename)},
        content_type='multipart/form-data',
    )


def _set(**values):
    app_settings.save_app_settings({**app_settings.get_app_settings(), **values})


class TestSettings:
    def test_round_trip(self, client_admin):
        response = client_admin.post(
            '/api/admin/app-settings', json={'instance_name': ' Club Orion ', 'instance_description': 'One\r\nTwo'}
        )
        assert response.status_code == 200
        settings = client_admin.get('/api/admin/app-settings').get_json()
        assert settings['instance_name'] == 'Club Orion'
        assert settings['instance_description'] == 'One\nTwo'
        assert settings['instance_logo_path'] is None
        assert settings['instance_name_max_length'] == 40
        assert settings['instance_description_max_length'] == 280

    def test_nothing_set_shows_an_empty_field(self, client_admin):
        """The default name is a placeholder of the form, not a value."""
        assert client_admin.get('/api/admin/app-settings').get_json()['instance_name'] == ''

    @pytest.mark.parametrize(
        ('body', 'key'),
        [
            ({'instance_name': 'x' * 41}, 'settings.instance_name_too_long'),
            ({'instance_name': 'a\x07b'}, 'settings.instance_name_invalid'),
            ({'instance_description': 'x' * 281}, 'settings.instance_description_too_long'),
        ],
    )
    def test_invalid_values_are_refused(self, client_admin, body, key):
        response = client_admin.post('/api/admin/app-settings', json=body)
        assert response.status_code == 400
        assert response.get_json()['error_key'] == key

    def test_saving_another_section_keeps_the_identity(self, client_admin):
        _upload(client_admin)
        client_admin.post('/api/admin/app-settings', json={'instance_name': 'Club', 'instance_description': 'Hi'})
        before = instance_identity.get_identity()
        assert client_admin.post('/api/admin/app-settings', json={'log_retention_days': 20}).status_code == 200
        assert instance_identity.get_identity() == before
        assert before.logo

    def test_the_logo_cannot_be_set_through_the_settings(self, client_admin):
        """Only the upload names the file that is served."""
        client_admin.post('/api/admin/app-settings', json={'instance_logo': '../../myastroboard'})
        assert app_settings.get_app_settings()['instance_logo'] == ''


class TestLogoRoutes:
    def test_uploaded_logo_is_public(self, client_admin, client):
        path = _upload(client_admin).get_json()['logo_path']
        version = path.rsplit('=', 1)[-1]
        for variant in instance_identity.LOGO_VARIANTS:
            response = client.get(f'/instance/{variant}.png?v={version}')
            assert response.status_code == 200
            assert response.mimetype == 'image/png'
            assert response.headers['X-Content-Type-Options'] == 'nosniff'
            assert 'immutable' in response.headers['Cache-Control']
            assert 'Set-Cookie' not in response.headers

    def test_only_the_current_address_is_kept_by_browsers(self, client_admin, client):
        """An old address shows the new logo, which a browser must not keep under it."""
        _upload(client_admin)
        for address in ('/instance/logo.png', '/instance/logo.png?v=0123456789abcdef'):
            response = client.get(address)
            assert response.status_code == 200
            assert response.headers['Cache-Control'] == 'no-cache'

    @pytest.mark.parametrize('variant', ['logo', 'other', '..%2f..%2fsecret_key', '%2e%2e'])
    def test_there_is_nothing_to_serve_without_a_logo(self, client, variant):
        assert client.get(f'/instance/{variant}.png').status_code == 404

    @pytest.mark.parametrize('variant', ['other', 'icon-999', '..%2f..%2fsecret_key', 'logo.png%00'])
    def test_other_names_are_not_served(self, client_admin, client, variant):
        _upload(client_admin)
        assert client.get(f'/instance/{variant}.png').status_code == 404

    def test_remove(self, client_admin, client):
        _upload(client_admin)
        response = client_admin.delete('/api/admin/instance/logo')
        assert response.status_code == 200
        assert response.get_json()['logo_path'] is None
        assert client.get('/instance/logo.png').status_code == 404

    @pytest.mark.parametrize(
        ('data', 'filename'),
        [
            (f'<svg xmlns="http://www.w3.org/2000/svg">{SCRIPT}</svg>'.encode(), 'logo.svg'),
            (f'<svg xmlns="http://www.w3.org/2000/svg">{SCRIPT}</svg>'.encode(), 'logo.png'),
            (b'<html></html>', 'logo.png'),
            (b'', 'logo.png'),
            (None, 'logo'),
            (None, 'logo.html'),
        ],
    )
    def test_anything_but_a_picture_is_refused(self, client_admin, client, data, filename):
        response = _upload(client_admin, data, filename)
        assert response.status_code == 400
        assert response.get_json()['error_key'] == 'settings.instance_logo_invalid'
        assert client.get('/instance/logo.png').status_code == 404

    def test_a_request_without_a_file_is_refused(self, client_admin):
        assert client_admin.post('/api/admin/instance/logo').status_code == 400

    def test_an_error_gives_no_detail(self, client_admin, monkeypatch):
        def _fail(*_args):
            raise OSError('/app/data/instance is read-only')

        monkeypatch.setattr(instance_identity, 'set_logo', _fail)
        monkeypatch.setattr(instance_identity, 'remove_logo', _fail)
        for response in (_upload(client_admin), client_admin.delete('/api/admin/instance/logo')):
            assert response.status_code == 500
            assert response.get_json() == {'error': 'Internal server error'}


class TestWhoMayChangeIt:
    def test_a_visitor_cannot(self, client):
        assert _upload(client).status_code == 401
        assert client.delete('/api/admin/instance/logo').status_code == 401

    def test_a_user_cannot(self, client_user):
        assert _upload(client_user).status_code == 403
        assert client_user.delete('/api/admin/instance/logo').status_code == 403
        assert client_user.post('/api/admin/app-settings', json={'instance_name': 'Mine'}).status_code == 403

    def test_a_read_only_account_cannot(self, client):
        user = user_manager.create_user('reader', 'reader-pw-1', ROLE_READ_ONLY)
        with client.session_transaction() as session:
            fill_session(session, user)
        assert _upload(client).status_code == 403

    def test_a_demo_visitor_cannot(self, client, monkeypatch):
        """The public demo signs visitors in by itself; its account changes nothing."""
        monkeypatch.setenv('DEMO_MODE', 'true')
        assert client.get('/').status_code == 200
        assert _upload(client).status_code == 403
        assert instance_identity.get_identity() == instance_identity.InstanceIdentity()

    def test_another_site_cannot(self, client_admin):
        """A page of another site cannot make the admin's browser change the logo."""
        response = client_admin.post(
            '/api/admin/instance/logo',
            data={'file': (io.BytesIO(_png()), 'logo.png')},
            content_type='multipart/form-data',
            headers={'Origin': 'https://elsewhere.example', 'Sec-Fetch-Site': 'cross-site'},
        )
        assert response.status_code == 403
        assert instance_identity.get_identity().logo == ''


class TestPages:
    def test_sign_in_page_without_identity_is_myastroboard(self, client):
        page = client.get('/login').get_data(as_text=True)
        assert '<title data-i18n="auth.login_page_title">Login - MyAstroBoard</title>' in page
        assert '<span class="instance-name">MyAstroBoard</span>' in page
        assert '/static/img/favicon-animated.svg' in page
        assert '/static/favicon.svg' in page
        assert '/instance/' not in page
        assert 'class="instance-description"' not in page

    def test_sign_in_page_shows_the_identity(self, client_admin, client):
        _upload(client_admin)
        _set(instance_name='Club Orion', instance_description='Every Friday')
        page = client.get('/login').get_data(as_text=True)
        assert '<title data-i18n="auth.login_page_title">Login - Club Orion</title>' in page
        assert '<meta name="instance-name" content="Club Orion">' in page
        assert '<meta name="apple-mobile-web-app-title" content="Club Orion">' in page
        assert '<p class="instance-description">Every Friday</p>' in page
        assert re.search(r'/instance/logo\.png\?v=[0-9a-f]{16}', page)
        assert re.search(r'rel="apple-touch-icon"[^>]+/instance/icon-apple\.png', page)
        # The application itself stays named
        assert 'data-i18n="auth.powered_by_myastroboard"' in page

    def test_dashboard_shows_the_identity(self, client_admin):
        _set(instance_name='Club Orion', instance_description='Every Friday')
        page = client_admin.get('/').get_data(as_text=True)
        assert '<span class="instance-name">Club Orion</span>' in page
        assert '<div class="community-instance-name">Club Orion</div>' in page
        # The footer names the application, whoever runs it
        assert '<span class="footer-brand-name">MyAstroBoard</span>' in page

    @pytest.mark.parametrize('path', ['/login', '/', '/privacy'])
    def test_what_the_admin_typed_never_runs(self, client_admin, path):
        """Names and descriptions are text, in the tags and in the attributes."""
        quote_breaker = '"><img src=x onerror=alert(1)>'
        _set(instance_name=quote_breaker, instance_description=SCRIPT, privacy_notice_text='Notice')
        test_client = app.test_client() if path == '/login' else client_admin
        page = test_client.get(path).get_data(as_text=True)
        assert instance_identity.get_identity().name == quote_breaker
        assert quote_breaker not in page
        assert '<img src=x' not in page
        assert SCRIPT not in page

    def test_values_of_a_restored_backup_are_checked(self, client):
        _set(instance_name='x' * 5000, instance_description={'a': 1}, instance_logo=['x'])
        page = client.get('/login').get_data(as_text=True)
        assert '<span class="instance-name">MyAstroBoard</span>' in page
        assert 'xxxxx' not in page

    def test_a_reading_error_does_not_break_the_sign_in_page(self, client, monkeypatch):
        def _fail():
            raise OSError('database is locked')

        monkeypatch.setattr(instance_identity, 'get_identity', _fail)
        response = client.get('/login')
        assert response.status_code == 200
        assert '<span class="instance-name">MyAstroBoard</span>' in response.get_data(as_text=True)


class TestManifest:
    @pytest.mark.parametrize('path', ['/manifest.webmanifest', '/manifest.fr.webmanifest'])
    def test_default_manifest_is_the_static_file(self, client, path):
        response = client.get(path)
        assert response.status_code == 200
        assert response.mimetype == 'application/manifest+json'
        manifest = json.loads(response.get_data(as_text=True))
        static = json.loads(client.get(f'/static{path}').get_data(as_text=True))
        assert manifest == static
        assert manifest['short_name'] == 'MyAstroBoard'

    @pytest.mark.parametrize('path', ['/manifest.webmanifest', '/manifest.fr.webmanifest'])
    def test_manifest_follows_the_identity(self, client_admin, client, path):
        _upload(client_admin)
        _set(instance_name='Club "Orion"')
        response = client.get(path)
        manifest = json.loads(response.get_data(as_text=True))
        static = json.loads(client.get(f'/static{path}').get_data(as_text=True))
        assert response.mimetype == 'application/manifest+json'
        assert response.headers['Cache-Control'] == 'no-cache, must-revalidate'
        assert manifest['name'] == manifest['short_name'] == 'Club "Orion"'
        # Everything else, the identity of the installed app included, stays
        assert {key: value for key, value in manifest.items() if key not in ('name', 'short_name', 'icons')} == {
            key: value for key, value in static.items() if key not in ('name', 'short_name', 'icons')
        }
        for icon in manifest['icons']:
            assert client.get(icon['src']).status_code == 200

    def test_unknown_language(self, client):
        _set(instance_name='Club')
        assert client.get('/manifest.xx.webmanifest').status_code == 404

    def test_the_address_changes_with_the_identity(self, client):
        """Browsers fetch the manifest again when its address changes."""

        def _address():
            return re.search(r'rel="manifest" href="([^"]+)"', client.get('/login').get_data(as_text=True)).group(1)

        before = _address()
        _set(instance_name='Club')
        assert _address() != before
