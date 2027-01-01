"""Which page a request comes from (utils/request_origin.py), and what the app does with it.

A browser says where a request comes from in ``Sec-Fetch-Site`` (HTTPS and localhost only) and
``Origin``; programs (curl, the desk screen, MyAstroShine) send neither.
"""

import sys
import types

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from werkzeug.middleware.proxy_fix import ProxyFix

from utils import ingress, request_origin
from utils.auth import user_manager
from utils.request_origin import APP_REQUEST_HEADER

BOARD = 'http://nas.lan:5000'
OTHER_PORT = 'http://nas.lan:8080'


@pytest.fixture
def flask_app():
    from app import app as _flask_app

    _flask_app.config['TESTING'] = True
    return _flask_app


def _from_another_site(flask_app, headers, base_url=BOARD, method='POST', environ=None):
    with flask_app.test_request_context(
        '/api/auth/logout', method=method, base_url=base_url, headers=headers, environ_overrides=environ or {}
    ):
        return request_origin.is_from_another_site()


class TestIsFromAnotherSite:
    @pytest.mark.parametrize(
        'site, expected',
        [('same-origin', False), ('none', False), ('same-site', True), ('cross-site', True), ('anything', True)],
    )
    def test_the_browser_says_it_directly(self, flask_app, site, expected):
        """Sec-Fetch-Site decides: another port or a sibling subdomain is 'same-site', not this app."""
        assert _from_another_site(flask_app, {'Sec-Fetch-Site': site}) is expected

    def test_same_origin_wins_over_a_host_rewritten_by_the_proxy(self, flask_app):
        """Behind an HTTPS proxy that changes the Host, the browser's own word is enough."""
        headers = {'Sec-Fetch-Site': 'same-origin', 'Origin': 'https://board.example.org'}
        assert _from_another_site(flask_app, headers, base_url='http://127.0.0.1:5000') is False

    def test_the_app_header_does_not_override_the_browser(self, flask_app):
        """A request the browser marks as coming from elsewhere is refused whatever else it carries."""
        headers = {'Sec-Fetch-Site': 'same-site', APP_REQUEST_HEADER: '1'}
        assert _from_another_site(flask_app, headers) is True

    @pytest.mark.parametrize(
        'origin, base_url, expected',
        [
            (BOARD, BOARD, False),
            ('http://NAS.lan:5000', BOARD, False),
            ('http://nas.lan', 'http://nas.lan', False),
            ('http://nas.lan', 'http://nas.lan:80', False),
            ('https://nas.lan', 'https://nas.lan', False),
            ('http://[fe80::1]:5000', 'http://[fe80::1]:5000', False),
            (OTHER_PORT, BOARD, True),
            ('http://nas.lan', BOARD, True),
            (OTHER_PORT, 'http://nas.lan', True),
            ('https://nas.lan:5000', BOARD, True),
            ('https://nas.lan', 'http://nas.lan', True),
            ('http://app.nas.lan:5000', BOARD, True),
            ('http://nas.lan.example.org:5000', BOARD, True),
            ('http://nas.lan:5000.example.org', BOARD, True),
            ('http://nas.lan:5000@example.org', BOARD, True),
            ('null', BOARD, True),
            ('nas.lan:5000', BOARD, True),
            ('file://', BOARD, True),
            ('http://[fe80::1', BOARD, True),
            ('http://nas.lan:99999', BOARD, True),
        ],
    )
    def test_without_it_the_origin_must_be_this_address(self, flask_app, origin, base_url, expected):
        """Plain HTTP on the local network: scheme, host and port must all be the ones asked for."""
        assert _from_another_site(flask_app, {'Origin': origin}, base_url=base_url) is expected

    def test_app_header_covers_a_proxy_that_rewrites_the_host(self, flask_app):
        """Plain-HTTP proxy that forwards its own upstream name: the app's pages still work."""
        headers = {'Origin': 'http://board.lan'}
        assert _from_another_site(flask_app, headers, base_url='http://127.0.0.1:5000') is True
        headers[APP_REQUEST_HEADER] = '1'
        assert _from_another_site(flask_app, headers, base_url='http://127.0.0.1:5000') is False

    def test_origin_is_compared_with_the_scheme_the_proxy_announces(self, flask_app):
        """A browser without Sec-Fetch-Site behind an HTTPS proxy that keeps the Host."""
        headers = {'Origin': 'https://board.example.org', 'X-Forwarded-Proto': 'https'}
        assert _from_another_site(flask_app, headers, base_url='http://board.example.org') is False

    def test_programs_are_not_browsers(self, flask_app):
        """curl, the desk screen and MyAstroShine send neither header: nothing to refuse."""
        assert _from_another_site(flask_app, {}) is False


class TestWritesFromAnotherPage:
    """Through the real app: the check runs before any route."""

    @pytest.fixture
    def signed_in(self, flask_app):
        username = 'origin_user'
        if not user_manager.get_user_by_username(username):
            user_manager.create_user(username, 'password123', 'user')
        with flask_app.test_client() as client:
            resp = client.post(
                '/api/auth/login', json={'username': username, 'password': 'password123'}, base_url=BOARD
            )
            assert resp.status_code == 200
            yield client

    @staticmethod
    def _authenticated(client):
        return client.get('/api/auth/status', base_url=BOARD).get_json()['authenticated']

    @pytest.mark.parametrize(
        'headers',
        [
            {'Origin': OTHER_PORT},
            {'Origin': 'null'},
            {'Sec-Fetch-Site': 'same-site', 'Origin': OTHER_PORT},
            {'Sec-Fetch-Site': 'cross-site', 'Origin': 'https://example.org'},
        ],
    )
    def test_a_write_from_another_page_is_refused(self, signed_in, headers):
        """The session cookie travels with it, but the action is not carried out."""
        resp = signed_in.post('/api/auth/logout', base_url=BOARD, headers=headers)
        assert resp.status_code == 403
        assert resp.get_json()['error_key'] == 'common.request_from_another_page'
        assert self._authenticated(signed_in) is True

    @pytest.mark.parametrize('method', ['POST', 'PUT', 'PATCH', 'DELETE'])
    def test_every_write_method_is_covered(self, signed_in, method):
        """Not only the methods a form can send."""
        resp = signed_in.open(
            '/api/auth/preferences', method=method, base_url=BOARD, headers={'Origin': OTHER_PORT}, json={}
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize(
        'headers',
        [
            {},
            {'Origin': BOARD},
            {'Sec-Fetch-Site': 'same-origin', 'Origin': BOARD},
            {'Origin': 'http://board.lan', APP_REQUEST_HEADER: '1'},
        ],
    )
    def test_writes_of_the_app_and_of_programs_go_through(self, signed_in, headers):
        """The app's own pages, and clients that are not browsers, are unaffected."""
        assert signed_in.post('/api/auth/logout', base_url=BOARD, headers=headers).status_code == 200
        assert self._authenticated(signed_in) is False

    def test_sign_in_from_another_page_is_refused(self, flask_app):
        """Another page cannot sign the browser in to an account of its choice."""
        with flask_app.test_client() as client:
            resp = client.post(
                '/api/auth/login',
                json={'username': 'admin', 'password': 'x'},
                base_url=BOARD,
                headers={'Origin': OTHER_PORT},
            )
        assert resp.status_code == 403

    def test_reading_and_opening_the_app_from_a_link_still_works(self, signed_in):
        """A link or a bookmark elsewhere opens the dashboard: only writes are checked."""
        headers = {'Sec-Fetch-Site': 'cross-site'}
        assert signed_in.get('/', base_url=BOARD, headers=headers).status_code == 200
        assert signed_in.get('/api/auth/status', base_url=BOARD, headers=headers).status_code == 200

    def test_home_assistant_panel_can_write(self, flask_app, monkeypatch):
        """Under ingress the page's origin is Home Assistant's, which the Supervisor announces."""
        monkeypatch.setattr(flask_app, 'wsgi_app', ingress.IngressMiddleware(flask_app.wsgi_app))
        with flask_app.test_client() as client:
            resp = client.post(
                '/api/auth/logout',
                headers={
                    'Origin': 'http://homeassistant.local:8123',
                    'X-Ingress-Path': '/api/hassio_ingress/tok3n',
                    'X-Forwarded-Proto': 'http',
                    'X-Forwarded-Host': 'homeassistant.local:8123',
                },
                environ_base={'REMOTE_ADDR': ingress.SUPERVISOR_IP},
            )
        assert resp.status_code != 403

    def test_trusted_proxy_on_another_port_can_write(self, flask_app, monkeypatch):
        """With the proxy headers trusted, the address compared is the one the proxy was asked for."""
        monkeypatch.setattr(flask_app, 'wsgi_app', ProxyFix(flask_app.wsgi_app, 1, 1, 1, 1, 1))
        with flask_app.test_client() as client:
            resp = client.post(
                '/api/auth/logout',
                headers={
                    'Origin': 'https://board.example.org:8443',
                    'X-Forwarded-Proto': 'https',
                    'X-Forwarded-Host': 'board.example.org',
                    'X-Forwarded-Port': '8443',
                },
            )
        assert resp.status_code != 403


class TestArchiveDownloads:
    """Building an archive is heavy: only the app's own page (or a program) starts one."""

    @pytest.mark.parametrize(
        'path',
        ['/api/backup/download', '/api/users/me/export', '/api/users/some-id/export', '/api/logs/export'],
    )
    @pytest.mark.parametrize('site', ['same-site', 'cross-site'])
    def test_not_started_by_another_page(self, flask_app, path, site):
        with flask_app.test_client() as client:
            resp = client.get(path, headers={'Sec-Fetch-Site': site})
        assert resp.status_code == 403

    def test_the_listed_downloads_exist(self, flask_app):
        """A renamed route must not silently leave the list."""
        assert request_origin.ARCHIVE_DOWNLOAD_ENDPOINTS <= set(flask_app.view_functions)

    @pytest.mark.parametrize('headers', [{}, {'Sec-Fetch-Site': 'same-origin'}, {'Sec-Fetch-Site': 'none'}])
    def test_the_app_and_scripts_reach_the_sign_in_check(self, flask_app, headers):
        with flask_app.test_client() as client:
            assert client.get('/api/backup/download', headers=headers).status_code == 401


class TestOtherOriginsCannotReadAnswers:
    @pytest.mark.parametrize('origin', [OTHER_PORT, 'https://example.org', 'null'])
    def test_no_answer_is_shared_with_another_origin(self, flask_app, origin):
        """No Access-Control-Allow-* header, on an answer or on a preflight."""
        with flask_app.test_client() as client:
            answer = client.get('/api/auth/status', base_url=BOARD, headers={'Origin': origin})
            preflight = client.options(
                '/api/auth/preferences',
                base_url=BOARD,
                headers={
                    'Origin': origin,
                    'Access-Control-Request-Method': 'PUT',
                    'Access-Control-Request-Headers': f'content-type,{APP_REQUEST_HEADER.lower()}',
                },
            )
        for response in (answer, preflight):
            assert not [name for name in response.headers.keys() if name.lower().startswith('access-control-')]


class TestPagesAreNotStored:
    @pytest.mark.parametrize('path', ['/login', '/', '/api/nothing.jpg'])
    def test_html_pages_are_never_kept_by_a_shared_cache(self, flask_app, path):
        """The sign-in page and the redirect to it depend on the request: no cache may reuse them."""
        with flask_app.test_client() as client:
            assert client.get(path).headers['Cache-Control'] == 'no-store'

    @pytest.mark.parametrize('path', ['/api/auth/status', '/api/astrodex', '/api/object/M31.jpg'])
    def test_data_is_never_kept_by_a_shared_cache(self, flask_app, path):
        """Without this header a CDN told to cache everything would hand the data of a member to the next visitor.

        An address that ends like a picture is enough for some, whatever the answer holds.
        """
        with flask_app.test_client() as client:
            assert client.get(path).headers['Cache-Control'] == 'private'

    def test_static_files_keep_their_own_rule(self, flask_app):
        with flask_app.test_client() as client:
            assert 'max-age' in client.get('/static/js/api_helper.js?v=1').headers['Cache-Control']
