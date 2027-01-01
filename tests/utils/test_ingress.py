"""Home Assistant ingress support (utils/ingress.py): middleware, session cookie, base URL.

The middleware is only wired in app.py when MYASTROBOARD_HA_INGRESS is set, so the Flask
level tests wrap ``app.wsgi_app`` themselves and send requests the way the Supervisor does.
"""

import sys
import types

import pytest
from werkzeug.middleware.proxy_fix import ProxyFix

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from tests.session_helpers import fill_session
from utils import app_settings, ingress, instance_identity

PREFIX = '/api/hassio_ingress/tok3n-XyZ'
SUPERVISOR = {'REMOTE_ADDR': ingress.SUPERVISOR_IP}
INGRESS_HEADERS = {
    'X-Ingress-Path': PREFIX,
    'X-Forwarded-For': '203.0.113.7, 172.30.32.1',
    'X-Forwarded-Proto': 'https',
    'X-Forwarded-Host': 'ha.example.org',
}


def _run(environ, proxy_ip=None):
    """Pass ``environ`` through the middleware and return what the wrapped app received."""
    seen = {}

    def inner(env, start_response):
        seen.update(env)
        return [b'']

    base = {'REMOTE_ADDR': '127.0.0.1', 'PATH_INFO': '/api/x', 'SCRIPT_NAME': '', 'wsgi.url_scheme': 'http'}
    base.update(environ)
    ingress.IngressMiddleware(inner, proxy_ip=proxy_ip)(base, lambda *a: None)
    return seen


def _supervisor_environ(**extra):
    env = {
        'REMOTE_ADDR': ingress.SUPERVISOR_IP,
        'HTTP_X_INGRESS_PATH': PREFIX,
        'HTTP_X_FORWARDED_FOR': '203.0.113.7, 172.30.32.1',
        'HTTP_X_FORWARDED_PROTO': 'https',
        'HTTP_X_FORWARDED_HOST': 'ha.example.org',
        'HTTP_HOST': 'a0d7b954-myastroboard:5000',
    }
    env.update(extra)
    return env


# ---------------------------------------------------------------------------
# Middleware
# ---------------------------------------------------------------------------


class TestMiddleware:
    def test_request_without_ingress_header_is_untouched(self):
        seen = _run({'HTTP_X_FORWARDED_FOR': '198.51.100.1'})
        assert seen['SCRIPT_NAME'] == ''
        assert seen['REMOTE_ADDR'] == '127.0.0.1'
        # Left for ProxyFix (trust_proxy_headers) to handle, as before
        assert seen['HTTP_X_FORWARDED_FOR'] == '198.51.100.1'
        assert 'myastroboard.ingress' not in seen

    def test_supervisor_request_gets_prefix_client_ip_scheme_and_host(self):
        seen = _run(_supervisor_environ())
        assert seen['SCRIPT_NAME'] == PREFIX
        assert seen['PATH_INFO'] == '/api/x'
        assert seen['REMOTE_ADDR'] == '203.0.113.7'
        assert seen['wsgi.url_scheme'] == 'https'
        assert seen['HTTP_HOST'] == 'ha.example.org'
        assert seen['myastroboard.ingress'] is True

    def test_ipv4_mapped_supervisor_address_is_trusted(self):
        """gunicorn listens on [::]:5000, so the Supervisor arrives as ::ffff:172.30.32.2."""
        seen = _run(_supervisor_environ(REMOTE_ADDR='::ffff:172.30.32.2'))
        assert seen['SCRIPT_NAME'] == PREFIX
        assert seen['REMOTE_ADDR'] == '203.0.113.7'
        assert seen['myastroboard.ingress'] is True

    def test_ipv4_mapped_untrusted_address_is_still_ignored(self):
        seen = _run(_supervisor_environ(REMOTE_ADDR='::ffff:192.168.1.50'))
        assert seen['SCRIPT_NAME'] == ''
        assert 'myastroboard.ingress' not in seen

    def test_invalid_trusted_proxy_trusts_nobody(self):
        seen = _run(_supervisor_environ(), proxy_ip='not-an-ip')
        assert seen['SCRIPT_NAME'] == ''

    def test_forwarded_headers_are_consumed(self):
        """An inner ProxyFix must not re-apply them and swap the client IP for the HA core hop."""
        seen = _run(_supervisor_environ(HTTP_X_FORWARDED_PREFIX='/evil'))
        for key in (
            'HTTP_X_INGRESS_PATH',
            'HTTP_X_FORWARDED_FOR',
            'HTTP_X_FORWARDED_PROTO',
            'HTTP_X_FORWARDED_HOST',
            'HTTP_X_FORWARDED_PREFIX',
        ):
            assert key not in seen

    def test_ingress_header_from_another_address_is_stripped_and_ignored(self):
        """On the directly published port anyone can send X-Ingress-Path."""
        seen = _run(_supervisor_environ(REMOTE_ADDR='192.168.1.50'))
        assert seen['SCRIPT_NAME'] == ''
        assert seen['REMOTE_ADDR'] == '192.168.1.50'
        assert 'HTTP_X_INGRESS_PATH' not in seen
        assert 'myastroboard.ingress' not in seen

    @pytest.mark.parametrize('prefix', ['relative/path', '/a//b', '/a/<script>', '/a b', ''])
    def test_malformed_prefix_is_ignored(self, prefix):
        seen = _run(_supervisor_environ(HTTP_X_INGRESS_PATH=prefix))
        assert seen['SCRIPT_NAME'] == ''
        assert 'myastroboard.ingress' not in seen

    def test_trailing_slash_is_dropped_from_the_prefix(self):
        seen = _run(_supervisor_environ(HTTP_X_INGRESS_PATH=PREFIX + '/'))
        assert seen['SCRIPT_NAME'] == PREFIX

    def test_prefix_forwarded_in_the_path_is_stripped(self):
        seen = _run(_supervisor_environ(PATH_INFO=PREFIX + '/api/x'))
        assert seen['PATH_INFO'] == '/api/x'

    def test_invalid_forwarded_proto_keeps_the_scheme(self):
        seen = _run(_supervisor_environ(HTTP_X_FORWARDED_PROTO='gopher'))
        assert seen['wsgi.url_scheme'] == 'http'

    def test_missing_forwarded_host_keeps_the_host(self):
        env = _supervisor_environ()
        del env['HTTP_X_FORWARDED_HOST']
        assert _run(env)['HTTP_HOST'] == 'a0d7b954-myastroboard:5000'

    def test_missing_forwarded_for_keeps_the_supervisor_address(self):
        env = _supervisor_environ()
        del env['HTTP_X_FORWARDED_FOR']
        assert _run(env)['REMOTE_ADDR'] == ingress.SUPERVISOR_IP

    def test_trusted_proxy_can_be_overridden(self, monkeypatch):
        monkeypatch.setenv(ingress.INGRESS_PROXY_ENV, '127.0.0.1')
        assert ingress.trusted_proxy_ip() == '127.0.0.1'
        seen = _run(_supervisor_environ(REMOTE_ADDR='127.0.0.1'), proxy_ip=ingress.trusted_proxy_ip())
        assert seen['SCRIPT_NAME'] == PREFIX


class TestClientIp:
    @pytest.mark.parametrize(
        'forwarded, expected',
        [
            ('203.0.113.7, 172.30.32.1', '203.0.113.7'),
            # Everything left of the hop HA core appended can be spoofed by the browser
            ('6.6.6.6, 203.0.113.7, 172.30.32.1', '203.0.113.7'),
            ('2001:db8::1, 172.30.33.5', '2001:db8::1'),
            # IPv4-mapped hops: HA core's own hop must still count as hassio, the client unwrapped
            ('::ffff:203.0.113.7, ::ffff:172.30.32.1', '203.0.113.7'),
            # A proxy installed as a Home Assistant app may join by the IPv6 side of that network
            ('203.0.113.7, fd0c:ac1e:2100::5, 172.30.32.1', '203.0.113.7'),
            ('203.0.113.7, not-an-ip, 172.30.32.1', '203.0.113.7'),
            ('172.30.32.1, 172.30.32.2', None),
            ('', None),
        ],
    )
    def test_rightmost_hop_outside_the_hassio_network(self, forwarded, expected):
        assert ingress._client_ip(ingress._client_route(forwarded)) == expected


class TestTrustedNetwork:
    SETTINGS = {'trusted_networks': ['192.168.1.0/24', '2001:db8:5::/48', '127.0.0.0/8'], 'two_factor_enabled': True}

    @staticmethod
    def _request(flask_app, forwarded):
        """The request the application gets, once through the middleware."""
        environ = _run(_supervisor_environ(HTTP_X_FORWARDED_FOR=forwarded))
        return flask_app.test_request_context('/', environ_overrides=environ)

    @pytest.mark.parametrize(
        'forwarded, trusted',
        [
            # A browser of the local network, directly or through a proxy that says so
            ('192.168.1.42, 172.30.32.1', True),
            ('192.168.1.42', True),
            ('2001:db8:5::42, 172.30.32.1', True),
            ('192.168.1.42, 192.168.1.10, 172.30.32.1', True),
            ('192.168.1.42, 172.30.33.4, 172.30.32.1', True),
            ('203.0.113.7, 172.30.32.1', False),
            # Forwarded by a proxy of the local network for somebody who is not there
            ('203.0.113.7, 192.168.1.10, 172.30.32.1', False),
            ('203.0.113.7, 192.168.1.20, 192.168.1.10, 172.30.32.1', False),
            ('192.168.1.42, 203.0.113.7, 192.168.1.10, 172.30.32.1', False),
            # Remote access arrives from the Home Assistant machine itself, whatever is said before
            ('127.0.0.1, 172.30.32.1', False),
            ('::1, 172.30.32.1', False),
            ('::ffff:127.0.0.1, 172.30.32.1', False),
            ('192.168.1.42, 127.0.0.1, 172.30.32.1', False),
            # Nothing is known about the way, or about a part of it
            ('172.30.33.4, 172.30.32.1', False),
            ('172.30.32.1', False),
            ('unknown, 192.168.1.10, 172.30.32.1', False),
        ],
    )
    def test_every_address_of_the_way_is_trusted(self, flask_app, forwarded, trusted):
        with self._request(flask_app, forwarded):
            assert ingress.from_trusted_network(self.SETTINGS) is trusted

    def test_without_a_forwarded_address_nothing_is_trusted(self, flask_app):
        """Not even with the internal network of Home Assistant in the list."""
        with self._request(flask_app, ''):
            assert ingress.from_trusted_network({'trusted_networks': ['172.30.32.0/23']}) is False

    @pytest.mark.parametrize('address, trusted', [('192.168.1.42', True), ('127.0.0.1', True), ('203.0.113.7', False)])
    def test_a_direct_request_is_judged_on_its_address(self, flask_app, address, trusted):
        with flask_app.test_request_context('/', environ_base={'REMOTE_ADDR': address}):
            assert ingress.from_trusted_network(self.SETTINGS) is trusted

    @pytest.mark.parametrize(
        'forwarded, expected',
        [
            ('203.0.113.7, 172.30.32.1', "'203.0.113.7' (through Home Assistant)"),
            (
                '203.0.113.7, 192.168.1.10, 172.30.32.1',
                "'192.168.1.10' (through Home Assistant, forwarded for 203.0.113.7)",
            ),
        ],
    )
    def test_the_log_tells_who_a_proxy_speaks_for(self, flask_app, forwarded, expected):
        with self._request(flask_app, forwarded):
            assert ingress.client_description() == expected


class TestEnabledFlag:
    @pytest.mark.parametrize('value, expected', [('1', True), ('true', True), ('ON', True), ('0', False), ('', False)])
    def test_flag_values(self, monkeypatch, value, expected):
        monkeypatch.setenv(ingress.INGRESS_ENV_FLAG, value)
        assert ingress.ingress_enabled() is expected

    def test_unset_flag_is_disabled(self, monkeypatch):
        monkeypatch.delenv(ingress.INGRESS_ENV_FLAG, raising=False)
        assert ingress.ingress_enabled() is False


# ---------------------------------------------------------------------------
# Through the real Flask app
# ---------------------------------------------------------------------------


@pytest.fixture
def flask_app(monkeypatch):
    from app import app as _flask_app

    _flask_app.config['TESTING'] = True
    monkeypatch.setattr(_flask_app, 'wsgi_app', ingress.IngressMiddleware(_flask_app.wsgi_app))
    return _flask_app


@pytest.fixture
def ingress_client(flask_app):
    with flask_app.test_client() as c:
        yield c


class TestPagesUnderIngress:
    def test_login_page_prefixes_assets_and_skips_the_pwa_manifest(self, ingress_client):
        resp = ingress_client.get('/login', headers=INGRESS_HEADERS, environ_base=SUPERVISOR)
        html = resp.get_data(as_text=True)
        assert resp.status_code == 200
        assert f'href="{PREFIX}/static/css/bs_main.css' in html
        assert f'src="{PREFIX}/static/js/api_helper.js' in html
        assert f'action="{PREFIX}/api/auth/login"' in html
        assert f'<meta name="app-base" content="{PREFIX}">' in html
        assert 'rel="manifest"' not in html
        assert '"/static/' not in html

    def test_login_page_without_ingress_is_unchanged(self, ingress_client):
        """Plain Docker installs: root-relative URLs, PWA manifest, empty base."""
        html = ingress_client.get('/login').get_data(as_text=True)
        assert 'href="/static/css/bs_main.css' in html
        assert 'rel="manifest"' in html
        assert '<meta name="app-base" content="">' in html

    def test_the_logo_of_the_instance_is_prefixed(self, ingress_client, monkeypatch):
        """Every address of the logo stays inside the prefix, or Home Assistant answers for it."""
        identity = instance_identity.InstanceIdentity(name='Club', logo='0123456789abcdef')
        monkeypatch.setattr(instance_identity, 'get_identity', lambda: identity)
        html = ingress_client.get('/login', headers=INGRESS_HEADERS, environ_base=SUPERVISOR).get_data(as_text=True)
        assert html.count(f'{PREFIX}/instance/') == html.count('/instance/') == 4

    def test_unauthenticated_root_redirects_inside_the_prefix(self, ingress_client):
        resp = ingress_client.get('/', headers=INGRESS_HEADERS, environ_base=SUPERVISOR)
        assert resp.status_code == 302
        assert resp.headers['Location'].endswith(f'{PREFIX}/login')

    def test_dashboard_under_ingress_prefixes_assets(self, flask_app):
        from utils.auth import user_manager

        user = user_manager.get_user_by_username('admin')
        assert user is not None
        with flask_app.test_client() as c:
            with c.session_transaction(environ_overrides={'myastroboard.ingress': True, 'SCRIPT_NAME': PREFIX}) as sess:
                fill_session(sess, user)
            resp = c.get(PREFIX + '/', headers=INGRESS_HEADERS, environ_base=SUPERVISOR)
        html = resp.get_data(as_text=True)
        assert resp.status_code == 200
        assert f'src="{PREFIX}/static/js/app.js' in html
        assert 'id="pwa-manifest"' not in html
        assert '"/static/' not in html


class TestSubPath:
    """The prefix ends up in script addresses, redirects and the cookie: only a plain path is used."""

    @pytest.fixture
    def proxied_client(self, flask_app, monkeypatch):
        monkeypatch.setattr(flask_app, 'wsgi_app', ProxyFix(flask_app.wsgi_app, 1, 1, 1, 1, 1))
        with flask_app.test_client() as client:
            yield client

    @pytest.mark.parametrize(
        'prefix',
        [
            '//files.example.org',
            'https://files.example.org',
            '/a//b',
            '/a b',
            '/a"b',
            '/a;b',
            '/../b',
            '/a/./b',
            '/a\\b',
            'myastroboard',
            '/ok, //files.example.org',
        ],
    )
    def test_anything_but_a_plain_path_is_ignored(self, proxied_client, prefix):
        """The page is then served as if the app were at the root."""
        page = proxied_client.get('/login', headers={'X-Forwarded-Prefix': prefix})
        html = page.get_data(as_text=True)
        assert page.status_code == 200
        assert '<meta name="app-base" content="">' in html
        assert 'src="/static/js/api_helper.js' in html
        assert 'files.example.org' not in html
        redirect = proxied_client.get('/', headers={'X-Forwarded-Prefix': prefix})
        assert redirect.headers['Location'] == '/login'

    @pytest.mark.parametrize(
        'prefix, base', [('/myastroboard', '/myastroboard'), ('/apps/board/', '/apps/board'), ('/', ''), ('', '')]
    )
    def test_documented_prefixes_keep_working(self, proxied_client, prefix, base):
        html = proxied_client.get('/login', headers={'X-Forwarded-Prefix': prefix}).get_data(as_text=True)
        assert f'<meta name="app-base" content="{base}">' in html
        assert f'src="{base}/static/js/api_helper.js' in html

    def test_the_prefix_given_by_the_web_server_is_checked_too(self, flask_app):
        """Whatever set SCRIPT_NAME, not only the proxy header."""
        with flask_app.test_client() as client:
            html = client.get('/login', environ_overrides={'SCRIPT_NAME': '//files.example.org'}).get_data(as_text=True)
        assert 'files.example.org' not in html


class TestSessionCookie:
    def test_ingress_cookie_has_its_own_name_and_the_prefix_as_path(self, flask_app):
        with flask_app.test_request_context(environ_overrides={'myastroboard.ingress': True, 'SCRIPT_NAME': PREFIX}):
            assert flask_app.session_interface.get_cookie_name(flask_app) == ingress.PREFIXED_SESSION_COOKIE_NAME
            assert flask_app.session_interface.get_cookie_path(flask_app) == PREFIX

    def test_direct_access_keeps_the_flask_defaults(self, flask_app):
        """No forced re-login for existing Docker installs."""
        with flask_app.test_request_context():
            assert flask_app.session_interface.get_cookie_name(flask_app) == 'session'
            assert flask_app.session_interface.get_cookie_path(flask_app) == '/'

    def test_sub_path_cookie_is_scoped_like_the_ingress_one(self, flask_app):
        """Served under /myastroboard by a proxy, the cookie stays out of the other apps of that host."""
        with flask_app.test_request_context(environ_overrides={'SCRIPT_NAME': '/myastroboard'}):
            assert flask_app.session_interface.get_cookie_name(flask_app) == ingress.PREFIXED_SESSION_COOKIE_NAME
            assert flask_app.session_interface.get_cookie_path(flask_app) == '/myastroboard'

    def test_sub_path_session_works(self, flask_app, monkeypatch):
        """Signing in behind a trusted proxy that serves the app under a sub-path."""
        from utils.auth import user_manager

        username = 'sub_path_user'
        if not user_manager.get_user_by_username(username):
            user_manager.create_user(username, 'password123', 'user')
        monkeypatch.setattr(flask_app, 'wsgi_app', ProxyFix(flask_app.wsgi_app, 1, 1, 1, 1, 1))
        with flask_app.test_client() as client:
            resp = client.post(
                '/api/auth/login',
                json={'username': username, 'password': 'password123'},
                headers={'X-Forwarded-Prefix': '/myastroboard'},
            )
        cookies = resp.headers.getlist('Set-Cookie')
        assert {cookie.partition('=')[0] for cookie in cookies} == {
            'myastroboard_session',
            'myastroboard_known_browser',
        }
        assert all('Path=/myastroboard' in cookie for cookie in cookies)

    def test_login_sets_the_prefixed_cookie(self, ingress_client):
        from utils.auth import user_manager

        username = 'ingress_cookie_user'
        if not user_manager.get_user_by_username(username):
            user_manager.create_user(username, 'password123', 'user')
        resp = ingress_client.post(
            '/api/auth/login',
            json={'username': username, 'password': 'password123'},
            headers=INGRESS_HEADERS,
            environ_base=SUPERVISOR,
        )
        assert resp.status_code == 200
        cookies = [h for h in resp.headers.getlist('Set-Cookie') if h.startswith('myastroboard_session=')]
        assert cookies and f'Path={PREFIX}' in cookies[0]


class TestSecureCookie:
    """The HTTPS-only session cookie is flagged Secure only where the browser can keep it."""

    @pytest.mark.parametrize(
        'address, keeps',
        [
            ('https://demo.example.org', True),
            ('http://localhost:5000', True),
            ('http://LOCALHOST', True),
            ('http://127.0.0.1:5000', True),
            ('http://[::1]:5000', True),
            ('http://myastroboard.localhost:5000', True),
            ('http://192.168.1.10:5050', False),
            ('http://demo.example.org', False),
            ('http://[fe80::1]:5000', False),
        ],
    )
    def test_rule_follows_what_browsers_accept(self, flask_app, address, keeps):
        """Browsers keep a Secure cookie over HTTPS and on loopback addresses only."""
        with flask_app.test_request_context('/', base_url=address):
            assert ingress.browser_keeps_secure_cookies() is keeps

    def test_rule_treats_a_malformed_host_as_insecure(self, flask_app, monkeypatch):
        """A Host header that is not a valid address is never a secure context: Werkzeug already
        empties it, and a host urlsplit still cannot parse is refused too."""
        with flask_app.test_request_context('/', environ_overrides={'HTTP_HOST': '[::1'}):
            assert ingress.browser_keeps_secure_cookies() is False

        def _unparsable(url):
            raise ValueError('Invalid IPv6 URL')

        monkeypatch.setattr(ingress, 'urlsplit', _unparsable)
        with flask_app.test_request_context('/', base_url='http://localhost:5000'):
            assert ingress.browser_keeps_secure_cookies() is False

    @pytest.mark.parametrize(
        'headers, keeps',
        [
            ({'Sec-Fetch-Site': 'same-origin'}, True),
            ({'Sec-Fetch-Site': 'none'}, True),
            ({'X-Forwarded-Proto': 'https'}, True),
            ({'X-Forwarded-Proto': 'https, http'}, True),
            ({'X-Forwarded-Proto': 'http'}, False),
            ({'Origin': 'http://demo.example.org'}, False),
        ],
    )
    def test_rule_sees_https_through_a_proxy_that_is_not_trusted(self, flask_app, headers, keeps):
        """The app only sees plain HTTP from the proxy, but the browser sends Sec-Fetch-* to HTTPS and
        loopback addresses only, and the proxy usually names the scheme."""
        with flask_app.test_request_context('/', base_url='http://demo.example.org', headers=headers):
            assert ingress.browser_keeps_secure_cookies() is keeps

    @staticmethod
    def _save_setting(secure):
        app_settings.save_app_settings({**app_settings.get_app_settings(), 'session_cookie_secure': secure})

    @pytest.fixture(autouse=True)
    def restore_setting(self):
        before = app_settings.get_app_settings()
        yield
        app_settings.save_app_settings(before)

    @pytest.fixture
    def secure_setting_on(self):
        self._save_setting(True)

    @staticmethod
    def _sign_in(client, base_url):
        from utils.auth import user_manager

        username = 'secure_cookie_user'
        if not user_manager.get_user_by_username(username):
            user_manager.create_user(username, 'password123', 'user')
        resp = client.post('/api/auth/login', json={'username': username, 'password': 'password123'}, base_url=base_url)
        assert resp.status_code == 200
        cookies = [h for h in resp.headers.getlist('Set-Cookie') if h.startswith('session=')]
        assert cookies
        return cookies[0]

    def test_https_page_gets_a_secure_cookie(self, flask_app, secure_setting_on):
        """Over HTTPS the setting applies: the cookie never travels over plain HTTP afterwards."""
        with flask_app.test_client() as client:
            cookie = self._sign_in(client, 'https://demo.example.org')
        assert '; Secure' in cookie

    def test_plain_http_lan_page_gets_a_cookie_the_browser_keeps(self, flask_app, secure_setting_on):
        """Over http://<lan address> a Secure cookie would be dropped and the page would reload
        forever: the cookie goes without the flag, and the session works."""
        with flask_app.test_client() as client:
            cookie = self._sign_in(client, 'http://192.168.1.10:5050')
            status = client.get('/api/auth/status', base_url='http://192.168.1.10:5050').get_json()
        assert '; Secure' not in cookie
        assert status['authenticated'] is True

    def test_https_behind_an_untrusted_proxy_gets_a_secure_cookie(self, flask_app, secure_setting_on):
        """HTTPS-only cookie on, proxy headers not trusted: the flag is set all the same."""
        from utils.auth import user_manager

        username = 'secure_cookie_user'
        if not user_manager.get_user_by_username(username):
            user_manager.create_user(username, 'password123', 'user')
        with flask_app.test_client() as client:
            resp = client.post(
                '/api/auth/login',
                json={'username': username, 'password': 'password123'},
                base_url='http://demo.example.org',
                headers={'Sec-Fetch-Site': 'same-origin', 'Origin': 'https://demo.example.org'},
            )
        assert resp.status_code == 200
        assert '; Secure' in resp.headers['Set-Cookie']

    def test_a_change_saved_by_another_worker_applies_here(self, flask_app, secure_setting_on, monkeypatch):
        """Each worker process follows the saved setting, whichever one handled the change."""
        monkeypatch.setitem(flask_app.config, 'SESSION_COOKIE_SECURE', False)
        with flask_app.test_client() as client:
            assert '; Secure' in self._sign_in(client, 'https://demo.example.org')
        self._save_setting(False)
        monkeypatch.setitem(flask_app.config, 'SESSION_COOKIE_SECURE', True)
        with flask_app.test_client() as client:
            assert '; Secure' not in self._sign_in(client, 'https://demo.example.org')

    def test_setting_off_never_flags_the_cookie(self, flask_app):
        """With the setting off the cookie is never Secure, even over HTTPS (Flask's default)."""
        self._save_setting(False)
        with flask_app.test_client() as client:
            cookie = self._sign_in(client, 'https://demo.example.org')
        assert '; Secure' not in cookie

    def test_outside_a_request_the_setting_is_returned_as_is(self, flask_app, secure_setting_on):
        """No request to look at (a session saved by hand): the setting itself."""
        assert flask_app.session_interface.get_cookie_secure(flask_app) is True


class TestClientIpReachesTheApp:
    def test_failed_login_is_counted_against_the_real_client(self, ingress_client):
        """One ingress user's failed logins must not lock out every other ingress user."""
        from blueprints import auth as auth_bp_module

        ingress_client.post(
            '/api/auth/login',
            json={'username': 'nobody_here', 'password': 'wrong'},
            headers=INGRESS_HEADERS,
            environ_base=SUPERVISOR,
        )
        keys = set(auth_bp_module._login_failures_by_ip._events)
        assert '203.0.113.7' in keys
        assert ingress.SUPERVISOR_IP not in keys

    @pytest.mark.parametrize(
        'forwarded, status',
        [
            ('192.168.1.42, 172.30.32.1', 200),
            ('127.0.0.1, 172.30.32.1', 403),
            ('203.0.113.7, 192.168.1.10, 172.30.32.1', 403),
        ],
    )
    def test_a_local_account_signs_in_from_the_local_network_only(self, ingress_client, forwarded, status):
        from utils import security_settings
        from utils.auth import ROLE_USER, user_manager

        security_settings.save_security_settings({'trusted_networks': ['192.168.1.0/24']})
        user_manager.create_user('stay-home', 'test-password', ROLE_USER, 'local')

        resp = ingress_client.post(
            '/api/auth/login',
            json={'username': 'stay-home', 'password': 'test-password'},
            headers={**INGRESS_HEADERS, 'X-Forwarded-For': forwarded},
            environ_base=SUPERVISOR,
        )

        assert resp.status_code == status


# ---------------------------------------------------------------------------
# External base URL
# ---------------------------------------------------------------------------


class TestExternalBaseUrl:
    @pytest.fixture(autouse=True)
    def _settings(self, monkeypatch):
        self.saved = {}
        monkeypatch.setattr(app_settings, 'get_app_settings', lambda: dict(self.saved))

    def test_setting_wins(self, flask_app):
        self.saved['external_base_url'] = 'https://astro.example.org/'
        with flask_app.test_request_context(environ_overrides={'myastroboard.ingress': True}):
            assert ingress.external_base_url() == 'https://astro.example.org'

    def test_ingress_without_setting_has_no_usable_address(self, flask_app):
        with flask_app.test_request_context(environ_overrides={'myastroboard.ingress': True, 'SCRIPT_NAME': PREFIX}):
            assert ingress.external_base_url() is None

    def test_direct_access_falls_back_to_the_request_address(self, flask_app):
        with flask_app.test_request_context(base_url='http://192.168.1.9:5000/sub'):
            assert ingress.external_base_url() == 'http://192.168.1.9:5000/sub'

    @pytest.mark.parametrize(
        'value, expected',
        [
            ('', ''),
            ('   ', ''),
            (None, ''),
            ('https://astro.example.org/', 'https://astro.example.org'),
            ('http://192.168.1.9:5000/board', 'http://192.168.1.9:5000/board'),
            ('ftp://example.org', None),
            ('example.org', None),
            ('https://example.org/?x=1', None),
            ('https://user:pw@example.org', None),
            ('http://example.org:99999', None),
        ],
    )
    def test_normalize(self, value, expected):
        assert app_settings.normalize_external_base_url(value) == expected


class TestAdminSetting:
    @pytest.fixture(autouse=True)
    def _store(self, monkeypatch):
        self.saved = {}
        monkeypatch.setattr(app_settings, 'get_app_settings', lambda: dict(self.saved))
        monkeypatch.setattr(app_settings, 'save_app_settings', lambda s: self.saved.update(s))

    def test_valid_url_is_saved_normalized(self, client_admin):
        resp = client_admin.post('/api/admin/app-settings', json={'external_base_url': 'https://astro.example.org/'})
        assert resp.status_code == 200
        assert self.saved['external_base_url'] == 'https://astro.example.org'
        assert (
            client_admin.get('/api/admin/app-settings').get_json()['external_base_url'] == 'https://astro.example.org'
        )

    def test_invalid_url_is_rejected(self, client_admin):
        resp = client_admin.post('/api/admin/app-settings', json={'external_base_url': 'javascript:alert(1)'})
        assert resp.status_code == 400
        assert self.saved == {}
