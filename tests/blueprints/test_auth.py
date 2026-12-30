"""Flask test client tests for the authentication blueprint.

Covers the full login state machine introduced with two-factor authentication and
local/global account scopes: /api/auth/login, /api/auth/login/verify-2fa,
/api/auth/2fa/*, /api/auth/security-settings and DELETE /api/users/<id>/2fa.
"""

import sys
import threading
import time
import types
import uuid
from datetime import UTC, datetime, timedelta

import pyotp
import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from blueprints import auth as auth_bp_mod
from tests.session_helpers import fill_session
from utils import auth as auth_mod
from utils import security_settings as security_settings_mod
from utils.auth import user_manager

# A client address that is never inside the loopback ranges nor the LAN block the
# tests configure, so it exercises the "untrusted network" arcs.
UNTRUSTED_IP = '203.0.113.5'
TRUSTED_LAN = '192.168.1.0/24'
TRUSTED_IP = '192.168.1.42'


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    """Unauthenticated test client."""
    app.config['TESTING'] = True
    with app.test_client() as c:
        yield c


@pytest.fixture
def client_admin():
    """Admin-authenticated test client (the bootstrap admin account)."""
    app.config['TESTING'] = True
    with app.test_client() as c:
        admin = user_manager.get_user_by_username('admin')
        assert admin is not None
        with c.session_transaction() as sess:
            fill_session(sess, admin)
        yield c


@pytest.fixture
def security_settings():
    """Drive the module cache directly so no security_settings.json is written.

    Returns a setter; the cache is restored afterwards so tests stay independent.
    """
    original = security_settings_mod._cache

    def configure(trusted_networks=None, two_factor_enabled=False):
        security_settings_mod._cache = {
            'trusted_networks': list(trusted_networks or []),
            'two_factor_enabled': two_factor_enabled,
        }
        return security_settings_mod._cache

    configure()
    yield configure
    security_settings_mod._cache = original


@pytest.fixture
def make_user():
    """Create throwaway accounts and remove them again after the test."""
    created = []

    def _make(password='test-password', role=auth_mod.ROLE_USER, account_scope=None, with_totp=False):
        username = f"pytest-{uuid.uuid4().hex[:10]}"
        user = user_manager.create_user(username, password, role, account_scope)
        secret = None
        if with_totp:
            secret = user_manager.start_totp_setup(user.user_id, password).totp_secret
            user_manager.confirm_totp_setup(user.user_id, pyotp.TOTP(secret).now())
            # As if set up a while ago: the code of this moment has not been used yet
            user_manager.modify_user(user.user_id, lambda stored: setattr(stored, 'totp_last_step', None))
            user = user_manager.get_user_by_id(user.user_id)
        created.append(user.user_id)
        return user, password, secret

    yield _make

    for user_id in created:
        try:
            user_manager.delete_user(user_id)
        except ValueError:
            pass  # already removed by the test itself


@pytest.fixture
def steady_clock(monkeypatch):
    """Stop the clock in the middle of a two-factor step, and return a function to move it."""
    now = [time.time() // 30 * 30 + 15]
    monkeypatch.setattr('time.time', lambda: now[0])

    def advance(seconds):
        now[0] += seconds
        return now[0]

    return advance


def login(client, username, password, remote_addr=UNTRUSTED_IP, remember_me=False):
    return client.post(
        '/api/auth/login',
        json={'username': username, 'password': password, 'remember_me': remember_me},
        environ_base={'REMOTE_ADDR': remote_addr},
    )


def send_code(client, code, remote_addr=UNTRUSTED_IP):
    return client.post('/api/auth/login/verify-2fa', json={'code': code}, environ_base={'REMOTE_ADDR': remote_addr})


def sign_in_with_code(user, password, code, remote_addr=UNTRUSTED_IP):
    """Both steps of a sign-in, from a browser never seen before. Returns the answer to the code."""
    with app.test_client() as browser:
        assert login(browser, user.username, password, remote_addr).get_json() == {'status': '2fa_required'}
        return send_code(browser, code, remote_addr)


def sign_out(client):
    """Drop the session, and keep the other cookies as a browser does."""
    with client.session_transaction() as sess:
        sess.clear()


# ---------------------------------------------------------------------------
# Regression baseline: nothing changes while both features are untouched
# ---------------------------------------------------------------------------


class TestLoginUnchanged:
    def test_plain_login_still_succeeds(self, client, security_settings, make_user):
        user, password, _ = make_user()

        resp = login(client, user.username, password)

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['status'] == 'success'
        assert data['username'] == user.username
        assert data['role'] == auth_mod.ROLE_USER
        assert 'using_default_password' in data

    def test_plain_login_sets_the_session(self, client, security_settings, make_user):
        user, password, _ = make_user()

        login(client, user.username, password)

        assert client.get('/api/auth/status').get_json()['authenticated'] is True

    def test_wrong_password_still_returns_401(self, client, security_settings, make_user):
        user, _, _ = make_user()

        resp = login(client, user.username, 'not-the-password')

        assert resp.status_code == 401
        assert resp.get_json()['error_key'] == 'auth.invalid_credentials'

    def test_missing_credentials_still_returns_400(self, client, security_settings):
        resp = client.post('/api/auth/login', json={})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.enter_username_password'

    @pytest.mark.parametrize('value', [1, 1.5, True, ['admin'], {'a': 1}, chr(0xD800)], ids=repr)
    def test_credentials_that_are_not_text_get_one_answer(self, client, security_settings, make_user, value):
        """The answer is the same whether the account exists or not, and is no failed attempt."""
        user, password, _ = make_user()
        for body in (
            {'username': user.username, 'password': value},
            {'username': 'nobody-here', 'password': value},
            {'username': value, 'password': password},
        ):
            resp = client.post('/api/auth/login', json=body)
            assert (resp.status_code, resp.get_json()['error_key']) == (400, 'auth.enter_username_password')

    @pytest.mark.parametrize('body', [b'[]', b'"text"', b'not json', b''])
    def test_a_body_that_is_not_an_object_is_a_missing_credential(self, client, security_settings, body):
        for path, error_key in (
            ('/api/auth/login', 'auth.enter_username_password'),
            ('/api/auth/login/verify-2fa', 'auth.otp_session_expired'),
        ):
            resp = client.post(path, data=body, content_type='application/json')
            assert (resp.status_code, resp.get_json()['error_key']) == (400, error_key)

    def test_user_without_2fa_is_not_challenged(self, client, security_settings, make_user):
        """The instance switch alone must not challenge accounts that never opted in."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user()

        assert login(client, user.username, password).get_json()['status'] == 'success'

    def test_remember_me_still_makes_the_session_permanent(self, client, security_settings, make_user):
        user, password, _ = make_user()

        login(client, user.username, password, remember_me=True)

        with client.session_transaction() as sess:
            assert sess.permanent is True


# ---------------------------------------------------------------------------
# Login-time 2FA challenge
# ---------------------------------------------------------------------------


class TestLoginTwoFactorChallenge:
    def test_challenge_returned_from_an_untrusted_network(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(with_totp=True)

        resp = login(client, user.username, password)

        assert resp.status_code == 200
        assert resp.get_json() == {'status': '2fa_required'}

    def test_pending_state_is_not_an_authenticated_session(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(with_totp=True)

        login(client, user.username, password)

        assert client.get('/api/auth/status').get_json()['authenticated'] is False
        assert client.get('/api/auth/preferences').status_code == 401

    def test_pending_session_is_never_permanent(self, client, security_settings, make_user):
        """The 30-day cookie only applies once the code has been verified."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(with_totp=True)

        login(client, user.username, password, remember_me=True)

        with client.session_transaction() as sess:
            assert sess.permanent is False
            assert sess['pending_2fa_remember_me'] is True

    def test_challenge_skipped_from_a_trusted_network(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(with_totp=True)

        resp = login(client, user.username, password, remote_addr=TRUSTED_IP)

        assert resp.get_json()['status'] == 'success'

    def test_challenge_skipped_from_localhost(self, client, security_settings, make_user):
        """Loopback is always trusted, even though it is never in the stored list."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(with_totp=True)

        resp = login(client, user.username, password, remote_addr='127.0.0.1')

        assert resp.get_json()['status'] == 'success'

    def test_no_challenge_when_the_instance_switch_is_off(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=False)
        user, password, _ = make_user(with_totp=True)

        assert login(client, user.username, password).get_json()['status'] == 'success'

    def test_wrong_password_never_reveals_the_challenge(self, client, security_settings, make_user):
        """Network/2FA state must not be probeable without valid credentials."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, _, _ = make_user(with_totp=True)

        resp = login(client, user.username, 'wrong')

        assert resp.status_code == 401
        with client.session_transaction() as sess:
            assert 'pending_2fa_user_id' not in sess


# ---------------------------------------------------------------------------
# /api/auth/login/verify-2fa
# ---------------------------------------------------------------------------


class TestVerifyTwoFactor:
    def test_correct_code_completes_the_login(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)

        resp = client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert resp.status_code == 200
        data = resp.get_json()
        assert data['status'] == 'success'
        assert data['username'] == user.username
        assert client.get('/api/auth/status').get_json()['authenticated'] is True

    def test_pending_markers_are_cleared_on_success(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)

        client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        with client.session_transaction() as sess:
            for key in auth_bp_mod._PENDING_2FA_KEYS:
                assert key not in sess

    def test_remember_me_is_carried_across_the_two_steps(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password, remember_me=True)

        client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        with client.session_transaction() as sess:
            assert sess.permanent is True

    def test_wrong_code_is_rejected_and_counted(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(with_totp=True)
        login(client, user.username, password)

        resp = client.post('/api/auth/login/verify-2fa', json={'code': '000000'})

        assert resp.status_code == 401
        assert resp.get_json()['error_key'] == 'auth.invalid_otp_code'
        # The counters live server-side, not in the session - see the next test.
        assert len(auth_bp_mod._otp_failures_by_user._events[user.user_id]) == 1
        assert [len(hits) for hits in auth_bp_mod._otp_failures_by_client._events.values()] == [1]
        assert client.get('/api/auth/status').get_json()['authenticated'] is False

    def test_attempt_counter_survives_a_fresh_login(self, client, security_settings, make_user):
        """The whole point of moving the counter server-side: an attacker who already
        has the password cannot reset their attempt budget by simply logging in again."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)

        for _ in range(auth_bp_mod.PENDING_2FA_MAX_ATTEMPTS):
            login(client, user.username, password)
            assert client.post('/api/auth/login/verify-2fa', json={'code': '000000'}).status_code == 401

        # A brand new login (fresh session, fresh pending state) still inherits the
        # already-exhausted server-side counter for this user.
        login(client, user.username, password)
        resp = client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert resp.status_code == 429
        assert resp.get_json()['error_key'] == 'auth.otp_too_many_attempts'

    def test_correct_code_clears_the_attempt_counter(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)
        client.post('/api/auth/login/verify-2fa', json={'code': '000000'})

        login(client, user.username, password)
        client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert auth_bp_mod._otp_failures_by_client._events == {}

    def test_too_many_attempts_abandons_the_pending_state(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)

        for _ in range(auth_bp_mod.PENDING_2FA_MAX_ATTEMPTS):
            assert client.post('/api/auth/login/verify-2fa', json={'code': '000000'}).status_code == 401

        resp = client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert resp.status_code == 429
        assert resp.get_json()['error_key'] == 'auth.otp_too_many_attempts'
        assert int(resp.headers['Retry-After']) > 0
        with client.session_transaction() as sess:
            assert 'pending_2fa_user_id' not in sess

    def test_expired_pending_state_is_rejected(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)

        with client.session_transaction() as sess:
            sess['pending_2fa_expires_at'] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()

        resp = client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.otp_session_expired'

    def test_unparseable_expiry_is_treated_as_expired(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)

        with client.session_transaction() as sess:
            sess['pending_2fa_expires_at'] = 'not-a-timestamp'

        resp = client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.otp_session_expired'

    def test_without_any_pending_state_is_rejected(self, client, security_settings):
        resp = client.post('/api/auth/login/verify-2fa', json={'code': '123456'})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.otp_session_expired'

    def test_pending_user_whose_2fa_was_removed_meanwhile(self, client, security_settings, make_user):
        """An admin clearing the user's 2FA mid-flow must invalidate the pending state."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)

        user_manager.disable_totp(user.user_id)

        resp = client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.otp_session_expired'

    def test_a_fresh_login_overwrites_a_stale_pending_state(self, client, security_settings, make_user):
        """Backing out of the OTP step needs no server call: logging in again resets it."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        challenged, challenged_password, _ = make_user(with_totp=True)
        plain, plain_password, _ = make_user()

        login(client, challenged.username, challenged_password)
        resp = login(client, plain.username, plain_password)

        assert resp.get_json()['status'] == 'success'
        with client.session_transaction() as sess:
            assert 'pending_2fa_user_id' not in sess

    def test_generic_exception_returns_500(self, client, security_settings, make_user, monkeypatch):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        login(client, user.username, password)

        def _boom():
            raise RuntimeError('settings file corrupted')

        monkeypatch.setattr(security_settings_mod, 'get_security_settings', _boom)

        resp = client.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert resp.status_code == 500
        assert resp.get_json()['error_key'] == 'auth.internal_server_error'


class TestTwoFactorCodeUsedOnce:
    @pytest.fixture
    def member(self, security_settings, make_user, steady_clock):
        """An account whose code is asked, and the function giving its code ``offset`` seconds from now."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        return user, password, lambda offset=0: pyotp.TOTP(secret).at(int(time.time()) + offset)

    def test_a_code_opens_one_session(self, member):
        user, password, code_at = member
        assert sign_in_with_code(user, password, code_at()).status_code == 200

        resp = sign_in_with_code(user, password, code_at())

        assert (resp.status_code, resp.get_json()['error_key']) == (401, 'auth.otp_code_already_used')

    def test_an_older_code_is_refused_after_a_newer_one(self, member):
        user, password, code_at = member
        assert sign_in_with_code(user, password, code_at()).status_code == 200

        assert sign_in_with_code(user, password, code_at(-30)).status_code == 401

    def test_the_next_code_is_accepted(self, member, steady_clock):
        user, password, code_at = member
        assert sign_in_with_code(user, password, code_at()).status_code == 200
        steady_clock(30)

        assert sign_in_with_code(user, password, code_at()).status_code == 200

    def test_a_used_code_counts_as_a_failed_attempt(self, member):
        user, password, code_at = member
        assert sign_in_with_code(user, password, code_at()).status_code == 200
        for _ in range(auth_bp_mod.PENDING_2FA_MAX_ATTEMPTS):
            assert sign_in_with_code(user, password, code_at()).status_code == 401

        assert sign_in_with_code(user, password, code_at()).status_code == 429

    def test_the_code_that_turned_2fa_on_does_not_sign_in(self, security_settings, make_user, steady_clock):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user()
        code = pyotp.TOTP(user_manager.start_totp_setup(user.user_id, password).totp_secret).now()
        user_manager.confirm_totp_setup(user.user_id, code)

        resp = sign_in_with_code(user, password, code)

        assert (resp.status_code, resp.get_json()['error_key']) == (401, 'auth.otp_code_already_used')

    def test_one_of_two_simultaneous_sign_ins_gets_the_code(self, member):
        """Both browsers are past the password, and send the same code at the same time."""
        user, password, code_at = member
        code, answers = code_at(), []
        browsers = [app.test_client() for _ in range(4)]
        for browser in browsers:
            login(browser, user.username, password)
        barrier = threading.Barrier(len(browsers))

        def _send(browser):
            barrier.wait()
            answers.append(send_code(browser, code).status_code)

        threads = [threading.Thread(target=_send, args=(browser,)) for browser in browsers]
        interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            sys.setswitchinterval(interval)

        assert sorted(answers) == [200, 401, 401, 401]


class TestTwoFactorThrottle:
    """Whose wrong codes keep whom out."""

    @pytest.fixture
    def member(self, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(with_totp=True)
        return user, password, pyotp.TOTP(secret)

    @staticmethod
    def _wrong_codes(user, password, times, remote_addr):
        for _ in range(times):
            assert sign_in_with_code(user, password, '000000', remote_addr).status_code == 401

    def test_somebody_elses_wrong_codes_do_not_keep_the_owner_out(self, member):
        user, password, totp = member
        self._wrong_codes(user, password, auth_bp_mod.PENDING_2FA_MAX_ATTEMPTS, '198.51.100.7')
        assert sign_in_with_code(user, password, '000000', '198.51.100.7').status_code == 429

        assert sign_in_with_code(user, password, totp.now()).status_code == 200

    def test_one_client_cannot_reach_the_limit_of_the_account(self, member, steady_clock):
        """However long it goes on: its own limit comes first."""
        user, password, totp = member
        for _ in range(12):
            self._wrong_codes(user, password, auth_bp_mod.PENDING_2FA_MAX_ATTEMPTS, '198.51.100.7')
            assert sign_in_with_code(user, password, '000000', '198.51.100.7').status_code == 429
            assert not auth_bp_mod._otp_failures_by_user.exceeded(user.user_id)
            steady_clock(auth_bp_mod.OTP_FAILURE_WINDOW_SECONDS + 1)

        assert sign_in_with_code(user, password, totp.now()).status_code == 200

    def test_the_codes_of_an_account_are_limited_whatever_the_addresses(self, member):
        user, password, totp = member
        for index in range(auth_bp_mod.OTP_MAX_FAILURES_PER_USER):
            self._wrong_codes(user, password, 1, f'198.51.100.{index}')

        resp = sign_in_with_code(user, password, totp.now())

        assert (resp.status_code, resp.get_json()['error_key']) == (429, 'auth.otp_too_many_attempts')

    def test_a_browser_that_signed_in_before_is_not_kept_out(self, client, member, steady_clock):
        user, password, totp = member
        login(client, user.username, password)
        assert send_code(client, totp.now()).status_code == 200
        sign_out(client)
        steady_clock(60)
        for index in range(auth_bp_mod.OTP_MAX_FAILURES_PER_USER):
            self._wrong_codes(user, password, 1, f'198.51.100.{index}')

        login(client, user.username, password)
        assert send_code(client, totp.now()).status_code == 200

    def test_the_browsers_that_signed_in_before_share_a_limit(self, member, steady_clock):
        """Collecting such browsers, from a trusted network for example, gives no more codes to try."""
        user, password, totp = member
        browsers = [app.test_client() for _ in range(auth_bp_mod.OTP_MAX_FAILURES_PER_USER + 1)]
        for browser in browsers:
            assert login(browser, user.username, password, TRUSTED_IP).get_json()['status'] == 'success'
            sign_out(browser)
            login(browser, user.username, password)

        *others, last = browsers
        assert {send_code(browser, '000000').status_code for browser in others} == {401}
        assert send_code(last, totp.now()).status_code == 429


class TestPasswordLoginThrottle:
    def _fail(self, client, username, times, remote_addr=UNTRUSTED_IP):
        for _ in range(times):
            assert login(client, username, 'wrong-password', remote_addr=remote_addr).status_code == 401

    def test_blocks_account_after_repeated_failures_even_with_right_password(
        self, client, security_settings, make_user
    ):
        user, password, _ = make_user()
        self._fail(client, user.username, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT)

        resp = login(client, user.username, password)

        assert resp.status_code == 429
        assert resp.get_json()['error_key'] == 'auth.login_too_many_attempts'
        assert int(resp.headers['Retry-After']) > 0

    def test_an_ipv6_connection_is_one_client(self, client, security_settings, make_user):
        """It holds a whole /64: another address of it changes nothing, a neighbour is not concerned."""
        user, password, _ = make_user()
        for index in range(auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT):
            self._fail(client, user.username, 1, remote_addr=f'2001:db8:1:2::{index + 1:x}')

        assert login(client, user.username, password, remote_addr='2001:db8:1:2:ffff::1').status_code == 429
        assert login(client, user.username, password, remote_addr='2001:db8:1:3::1').status_code == 200

    def test_a_long_name_takes_little_room_in_the_counts(self, client, security_settings):
        """What was typed is kept as long as its failures count, whether an account has that name or not."""
        self._fail(client, 'n' * 10_000, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT)
        assert login(client, 'n' * 10_000, 'wrong-password', remote_addr=UNTRUSTED_IP).status_code == 429
        assert max(map(len, auth_bp_mod._login_failures_by_account._events)) < 300

    def test_every_spelling_of_a_name_is_one_account(self, client, security_settings):
        """Accounts are found without regard to case: attempts are counted the same way."""
        user = user_manager.create_user('sirius-lab', 'test-password', auth_mod.ROLE_USER)
        long_s = chr(0x17F)
        spellings = ['sirius-lab', 'SIRIUS-LAB', f'{long_s}irius-lab', 'Sirius-Lab', 'sirius-LAB']
        assert user_manager.get_user_by_username(spellings[2]).user_id == user.user_id
        for spelling in spellings:
            self._fail(client, spelling, 1)

        assert login(client, 'sirius-lab', 'test-password').status_code == 429

    def test_a_browser_that_signed_in_before_has_its_own_count(self, client, security_settings, make_user):
        """Several people can share an address: the mistakes of one do not keep the others out."""
        user, password, _ = make_user()
        assert login(client, user.username, password).status_code == 200
        sign_out(client)
        with app.test_client() as stranger:
            self._fail(stranger, user.username, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT)
            for index in range(auth_bp_mod.LOGIN_MAX_FAILURES_PER_IP - auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT):
                self._fail(stranger, f'nobody-{index}', 1)
            assert login(stranger, user.username, password).status_code == 429

        assert login(client, user.username, password).status_code == 200

    def test_a_browser_that_signed_in_before_is_limited_too(self, client, security_settings, make_user):
        user, password, _ = make_user()
        assert login(client, user.username, password).status_code == 200
        for index in range(auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT):
            self._fail(client, user.username, 1, remote_addr=f'198.51.100.{index}')

        assert login(client, user.username, password, remote_addr='198.51.100.99').status_code == 429

    def test_signing_in_to_one_account_gives_nothing_on_another(self, client, security_settings, make_user):
        mine, my_password, _ = make_user()
        other, other_password, _ = make_user()
        self._fail(client, other.username, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT)
        assert login(client, mine.username, my_password).status_code == 200

        assert login(client, other.username, other_password).status_code == 429

    def test_the_browsers_that_signed_in_before_share_a_limit(self, security_settings, make_user):
        user, password, _ = make_user()
        browsers = [app.test_client() for _ in range(auth_bp_mod.LOGIN_MAX_FAILURES_PER_IP + 1)]
        for browser in browsers:
            assert login(browser, user.username, password).status_code == 200

        *others, last = browsers
        for index, browser in enumerate(others):
            self._fail(browser, user.username, 1, remote_addr=f'198.51.100.{index}')
        assert login(last, user.username, password).status_code == 429

    def test_other_address_is_not_blocked(self, client, security_settings, make_user):
        user, password, _ = make_user()
        self._fail(client, user.username, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT)

        assert login(client, user.username, password, remote_addr='198.51.100.7').status_code == 200

    def test_success_resets_the_account_counter(self, client, security_settings, make_user):
        user, password, _ = make_user()
        self._fail(client, user.username, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT - 1)
        assert login(client, user.username, password).status_code == 200

        self._fail(client, user.username, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT - 1)
        assert login(client, user.username, password).status_code == 200

    def test_blocks_address_spraying_many_usernames(self, client, security_settings, make_user):
        user, password, _ = make_user()
        for index in range(auth_bp_mod.LOGIN_MAX_FAILURES_PER_IP):
            self._fail(client, f'nobody-{index}', 1)

        assert login(client, user.username, password).status_code == 429

    def test_throttle_expires_after_the_window(self, client, security_settings, make_user, monkeypatch):
        user, password, _ = make_user()
        self._fail(client, user.username, auth_bp_mod.LOGIN_MAX_FAILURES_PER_ACCOUNT)
        later = time.time() + auth_bp_mod.LOGIN_FAILURE_WINDOW_SECONDS + 1
        monkeypatch.setattr('utils.rate_limit.time.time', lambda: later)

        assert login(client, user.username, password).status_code == 200


# ---------------------------------------------------------------------------
# Local vs. global account scope
# ---------------------------------------------------------------------------


class TestAccountScopeAtLogin:
    def test_local_account_blocked_from_an_untrusted_network(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN])
        user, password, _ = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_LOCAL)

        resp = login(client, user.username, password)

        assert resp.status_code == 403
        assert resp.get_json()['error_key'] == 'auth.local_account_network_restricted'
        assert client.get('/api/auth/status').get_json()['authenticated'] is False

    def test_local_account_allowed_from_a_trusted_network(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN])
        user, password, _ = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_LOCAL)

        resp = login(client, user.username, password, remote_addr=TRUSTED_IP)

        assert resp.get_json()['status'] == 'success'

    def test_local_account_allowed_from_localhost(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN])
        user, password, _ = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_LOCAL)

        assert login(client, user.username, password, remote_addr='127.0.0.1').get_json()['status'] == 'success'

    def test_local_account_allowed_anywhere_with_no_configured_network(self, client, security_settings, make_user):
        """Documented fallback: without a configured network, "local" is undefined, so
        enforcing it would be a silent full lockout."""
        security_settings([])
        user, password, _ = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_LOCAL)

        assert login(client, user.username, password).get_json()['status'] == 'success'

    def test_global_account_is_never_restricted(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN])
        user, password, _ = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_GLOBAL)

        assert login(client, user.username, password).get_json()['status'] == 'success'

    def test_scope_block_takes_priority_over_the_2fa_challenge(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_LOCAL, with_totp=True)

        resp = login(client, user.username, password)

        assert resp.status_code == 403
        with client.session_transaction() as sess:
            assert 'pending_2fa_user_id' not in sess

    @pytest.mark.parametrize('address', [UNTRUSTED_IP, TRUSTED_IP])
    def test_scope_change_mid_pending_2fa_means_starting_over(self, client, security_settings, make_user, address):
        """TOCTOU: an admin switching the account to 'local' while a 2FA challenge is
        pending must take effect immediately, not only on the user's next full login."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_GLOBAL, with_totp=True)
        assert login(client, user.username, password).get_json()['status'] == '2fa_required'

        user_manager.update_user(user.user_id, account_scope=auth_mod.ACCOUNT_SCOPE_LOCAL)

        # The Flask test client defaults REMOTE_ADDR to 127.0.0.1 (always trusted) when
        # not given one explicitly.
        resp = client.post(
            '/api/auth/login/verify-2fa',
            json={'code': pyotp.TOTP(secret).now()},
            environ_base={'REMOTE_ADDR': address},
        )

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.otp_session_expired'
        assert client.get('/api/auth/status').get_json()['authenticated'] is False

    @pytest.mark.parametrize(('address', 'status'), [(UNTRUSTED_IP, 403), (TRUSTED_IP, 200)])
    def test_the_verify_step_checks_the_network_itself(self, client, security_settings, make_user, address, status):
        """The second step applies the same trusted-network logic as login(), to the address it
        comes from, even for a scope changed without ending the pending sign-in."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, secret = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_GLOBAL, with_totp=True)
        assert login(client, user.username, password).get_json()['status'] == '2fa_required'

        user_manager.modify_user(
            user.user_id, lambda stored: setattr(stored, 'account_scope', auth_mod.ACCOUNT_SCOPE_LOCAL)
        )
        resp = client.post(
            '/api/auth/login/verify-2fa',
            json={'code': pyotp.TOTP(secret).now()},
            environ_base={'REMOTE_ADDR': address},
        )

        assert resp.status_code == status
        assert client.get('/api/auth/status').get_json()['authenticated'] is (status == 200)


# ---------------------------------------------------------------------------
# Self-service enrolment
# ---------------------------------------------------------------------------


class TestSelfServiceTwoFactor:
    @pytest.fixture
    def enrolled_client(self, client, security_settings, make_user):
        """A logged-in account with 2FA available but not yet enabled."""
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user()
        login(client, user.username, password, remote_addr=TRUSTED_IP)
        return client, user, password

    def test_setup_confirm_disable_round_trip(self, enrolled_client):
        client, user, password = enrolled_client

        setup = client.post('/api/auth/2fa/setup', json={'password': password})
        assert setup.status_code == 200
        body = setup.get_json()
        assert body['secret']
        assert body['otpauth_uri'].startswith('otpauth://totp/')

        # Persisted but not active until confirmed.
        assert user_manager.get_user_by_id(user.user_id).totp_enabled is False

        confirm = client.post('/api/auth/2fa/confirm', json={'code': pyotp.TOTP(body['secret']).now()})
        assert confirm.status_code == 200
        assert user_manager.get_user_by_id(user.user_id).totp_enabled is True

        disable = client.post('/api/auth/2fa/disable', json={'password': password})
        assert disable.status_code == 200
        refreshed = user_manager.get_user_by_id(user.user_id)
        assert refreshed.totp_enabled is False
        assert refreshed.totp_secret is None

    def test_setup_rejected_once_already_enabled(self, enrolled_client):
        """Regenerating the secret on an active account would silently turn 2FA off
        with no re-authentication - it must go through /2fa/disable (password-gated)
        first, not be callable again while already active."""
        client, user, password = enrolled_client
        secret = client.post('/api/auth/2fa/setup', json={'password': password}).get_json()['secret']
        client.post('/api/auth/2fa/confirm', json={'code': pyotp.TOTP(secret).now()})

        resp = client.post('/api/auth/2fa/setup', json={'password': password})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'settings.2fa_already_enabled'
        still_active = user_manager.get_user_by_id(user.user_id)
        assert still_active.totp_enabled is True
        assert still_active.totp_secret == secret

    def test_status_reports_availability_and_own_state(self, enrolled_client):
        client, user, password = enrolled_client

        before = client.get('/api/auth/status').get_json()
        assert before['two_factor_available'] is True
        assert before['totp_enabled'] is False

        secret = client.post('/api/auth/2fa/setup', json={'password': password}).get_json()['secret']
        client.post('/api/auth/2fa/confirm', json={'code': pyotp.TOTP(secret).now()})

        after = client.get('/api/auth/status').get_json()
        assert after['totp_enabled'] is True
        assert after['totp_confirmed_at'] is not None

    def test_confirm_with_a_wrong_code_is_rejected(self, enrolled_client):
        client, user, password = enrolled_client
        client.post('/api/auth/2fa/setup', json={'password': password})

        resp = client.post('/api/auth/2fa/confirm', json={'code': '000000'})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.invalid_otp_code'
        assert user_manager.get_user_by_id(user.user_id).totp_enabled is False

    def test_confirm_without_a_code_is_rejected(self, enrolled_client):
        client, _, password = enrolled_client
        client.post('/api/auth/2fa/setup', json={'password': password})

        resp = client.post('/api/auth/2fa/confirm', json={})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'auth.invalid_otp_code'

    def test_confirm_before_setup_is_rejected(self, enrolled_client):
        client, _, _ = enrolled_client

        resp = client.post('/api/auth/2fa/confirm', json={'code': '123456'})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'settings.2fa_setup_not_started'

    def test_disable_with_a_wrong_password_is_rejected(self, enrolled_client):
        client, user, password = enrolled_client
        secret = client.post('/api/auth/2fa/setup', json={'password': password}).get_json()['secret']
        client.post('/api/auth/2fa/confirm', json={'code': pyotp.TOTP(secret).now()})

        resp = client.post('/api/auth/2fa/disable', json={'password': 'wrong'})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.current_password_incorrect'
        assert user_manager.get_user_by_id(user.user_id).totp_enabled is True

    def test_disable_without_a_password_is_rejected(self, enrolled_client):
        client, _, _ = enrolled_client

        resp = client.post('/api/auth/2fa/disable', json={})

        assert resp.status_code == 400

    def test_disable_generic_failure_uses_its_own_error_key(self, enrolled_client, monkeypatch):
        """The disable endpoint's fallback must not reuse the setup flow's error key
        (which would show a misleading 'could not complete the two-factor setup'
        message for what is actually a disable failure) - review-flagged."""
        client, _, password = enrolled_client
        secret = client.post('/api/auth/2fa/setup', json={'password': password}).get_json()['secret']
        client.post('/api/auth/2fa/confirm', json={'code': pyotp.TOTP(secret).now()})

        def _boom(*_a, **_k):
            raise ValueError("Something unexpected")

        monkeypatch.setattr(user_manager, 'disable_totp', _boom)

        resp = client.post('/api/auth/2fa/disable', json={'password': password})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'settings.2fa_disable_error'

    def test_setup_generic_exception_returns_500(self, enrolled_client, monkeypatch):
        client, _, password = enrolled_client
        monkeypatch.setattr(
            user_manager, 'start_totp_setup', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('boom'))
        )

        resp = client.post('/api/auth/2fa/setup', json={'password': password})

        assert resp.status_code == 500

    def test_confirm_generic_exception_returns_500(self, enrolled_client, monkeypatch):
        client, _, password = enrolled_client
        client.post('/api/auth/2fa/setup', json={'password': password})
        monkeypatch.setattr(
            user_manager, 'confirm_totp_setup', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('boom'))
        )

        resp = client.post('/api/auth/2fa/confirm', json={'code': '123456'})

        assert resp.status_code == 500

    def test_disable_generic_exception_returns_500(self, enrolled_client, monkeypatch):
        client, _, password = enrolled_client
        secret = client.post('/api/auth/2fa/setup', json={'password': password}).get_json()['secret']
        client.post('/api/auth/2fa/confirm', json={'code': pyotp.TOTP(secret).now()})
        monkeypatch.setattr(user_manager, 'disable_totp', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('boom')))

        resp = client.post('/api/auth/2fa/disable', json={'password': password})

        assert resp.status_code == 500

    def test_setup_refused_when_the_instance_switch_is_off(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=False)
        user, password, _ = make_user()
        login(client, user.username, password, remote_addr=TRUSTED_IP)

        resp = client.post('/api/auth/2fa/setup', json={'password': password})

        assert resp.status_code == 403
        assert resp.get_json()['error_key'] == 'settings.2fa_not_available'

    @pytest.mark.parametrize('body', [None, {}, {'password': ''}, {'password': 'wrong'}, {'password': 123456}, ['x']])
    def test_setup_asks_for_the_current_password(self, enrolled_client, body):
        """A second factor bound from a browser left open would lock the owner out of the account."""
        client, user, _ = enrolled_client

        resp = client.post('/api/auth/2fa/setup', json=body)

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.current_password_incorrect'
        assert user_manager.get_user_by_id(user.user_id).totp_secret is None

    def test_endpoints_require_a_session(self, client, security_settings):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)

        assert client.post('/api/auth/2fa/setup').status_code == 401
        assert client.post('/api/auth/2fa/confirm', json={'code': '123456'}).status_code == 401
        assert client.post('/api/auth/2fa/disable', json={'password': 'x'}).status_code == 401


# ---------------------------------------------------------------------------
# Admin: forced 2FA removal and account scope
# ---------------------------------------------------------------------------


class TestAdminUserTwoFactor:
    def test_admin_can_clear_a_users_2fa(self, client_admin, security_settings, make_user):
        user, _, _ = make_user(with_totp=True)

        resp = client_admin.delete(f'/api/users/{user.user_id}/2fa')

        assert resp.status_code == 200
        refreshed = user_manager.get_user_by_id(user.user_id)
        assert refreshed.totp_enabled is False
        assert refreshed.totp_secret is None

    def test_clearing_2fa_lets_the_user_sign_in_with_a_password_alone(self, client, security_settings, make_user):
        security_settings([TRUSTED_LAN], two_factor_enabled=True)
        user, password, _ = make_user(with_totp=True)
        assert login(client, user.username, password).get_json()['status'] == '2fa_required'

        # One client throughout: two interleaved test clients would fight over Flask's
        # preserved request context. Switch this one's session to the admin instead.
        admin = user_manager.get_user_by_username('admin')
        with client.session_transaction() as sess:
            fill_session(sess, admin)
        assert client.delete(f'/api/users/{user.user_id}/2fa').status_code == 200

        assert login(client, user.username, password).get_json()['status'] == 'success'

    def test_unknown_user_returns_400(self, client_admin, security_settings):
        resp = client_admin.delete('/api/users/does-not-exist/2fa')

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.user_not_found'

    def test_generic_exception_returns_500(self, client_admin, security_settings, make_user, monkeypatch):
        user, _, _ = make_user(with_totp=True)
        monkeypatch.setattr(user_manager, 'disable_totp', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('boom')))

        resp = client_admin.delete(f'/api/users/{user.user_id}/2fa')

        assert resp.status_code == 500

    def test_requires_admin(self, client, security_settings, make_user):
        target, _, _ = make_user(with_totp=True)
        actor, actor_password, _ = make_user()
        login(client, actor.username, actor_password)

        assert client.delete(f'/api/users/{target.user_id}/2fa').status_code == 403

    def test_list_users_reports_scope_and_2fa(self, client_admin, security_settings, make_user):
        user, _, _ = make_user(account_scope=auth_mod.ACCOUNT_SCOPE_LOCAL, with_totp=True)

        entry = next(u for u in client_admin.get('/api/users').get_json() if u['user_id'] == user.user_id)

        assert entry['account_scope'] == auth_mod.ACCOUNT_SCOPE_LOCAL
        assert entry['totp_enabled'] is True
        assert 'totp_secret' not in entry

    def test_update_user_accepts_account_scope(self, client_admin, security_settings, make_user):
        user, _, _ = make_user()

        resp = client_admin.put(f'/api/users/{user.user_id}', json={'account_scope': 'local'})

        assert resp.status_code == 200
        assert resp.get_json()['user']['account_scope'] == 'local'
        assert user_manager.get_user_by_id(user.user_id).account_scope == 'local'

    def test_update_user_rejects_an_unknown_scope(self, client_admin, security_settings, make_user):
        user, _, _ = make_user()

        resp = client_admin.put(f'/api/users/{user.user_id}', json={'account_scope': 'interstellar'})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.invalid_account_scope'

    def test_create_user_accepts_account_scope(self, client_admin, security_settings):
        username = f"pytest-{uuid.uuid4().hex[:10]}"
        try:
            resp = client_admin.post(
                '/api/users',
                json={'username': username, 'password': 'test-password', 'role': 'user', 'account_scope': 'local'},
            )

            assert resp.status_code == 200
            assert resp.get_json()['user']['account_scope'] == 'local'
        finally:
            created = user_manager.get_user_by_username(username)
            if created:
                user_manager.delete_user(created.user_id)

    def test_a_login_name_that_is_a_display_name_is_refused_with_a_key(self, client_admin, make_user):
        """The administrator is told why: another member already appears under this name."""
        sam, lee = make_user()[0], make_user()[0]
        shown = f'Orion {sam.user_id[:8]}'
        user_manager.update_user_profile(sam.user_id, {'display_name': shown})

        created = client_admin.post('/api/users', json={'username': shown, 'password': 'password123', 'role': 'user'})
        renamed = client_admin.put(f'/api/users/{lee.user_id}', json={'username': shown.lower()})

        for resp in (created, renamed):
            assert resp.status_code == 400
            assert resp.get_json()['error_key'] == 'users.username_is_display_name'

    def test_create_user_rejects_an_unknown_scope(self, client_admin, security_settings):
        resp = client_admin.post(
            '/api/users',
            json={
                'username': f"pytest-{uuid.uuid4().hex[:10]}",
                'password': 'test-password',
                'role': 'user',
                'account_scope': 'galactic',
            },
        )

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'users.invalid_account_scope'


# ---------------------------------------------------------------------------
# Admin: /api/auth/security-settings
# ---------------------------------------------------------------------------


class TestSecuritySettingsApi:
    @pytest.fixture(autouse=True)
    def isolated_settings_file(self, monkeypatch):
        """Start each test from a cold cache (the database itself is per-test)."""
        monkeypatch.setattr(security_settings_mod, '_cache', None)
        yield
        security_settings_mod._cache = None

    def test_get_returns_defaults_and_the_implicit_networks(self, client_admin):
        body = client_admin.get('/api/auth/security-settings').get_json()

        assert body['trusted_networks'] == []
        assert body['two_factor_enabled'] is False
        assert '127.0.0.0/8' in body['always_trusted_networks']
        assert '::1/128' in body['always_trusted_networks']

    def test_save_normalizes_and_dedupes_networks(self, client_admin):
        resp = client_admin.post(
            '/api/auth/security-settings',
            json={'trusted_networks': ['192.168.1.5/24', '192.168.1.0/24', '10.0.0.1'], 'two_factor_enabled': False},
        )

        assert resp.status_code == 200
        assert resp.get_json()['trusted_networks'] == ['192.168.1.0/24', '10.0.0.1/32']

    def test_save_rejects_an_invalid_network(self, client_admin):
        resp = client_admin.post(
            '/api/auth/security-settings',
            json={'trusted_networks': ['192.168.1.0/24', 'not-a-network'], 'two_factor_enabled': False},
        )

        assert resp.status_code == 400
        body = resp.get_json()
        assert body['error_key'] == 'settings.invalid_trusted_network'
        assert body['invalid_entry'] == 'not-a-network'

    def test_save_rejects_a_non_list(self, client_admin):
        resp = client_admin.post('/api/auth/security-settings', json={'trusted_networks': '192.168.1.0/24'})

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'settings.invalid_trusted_network'

    def test_cannot_enable_2fa_without_a_trusted_network(self, client_admin):
        resp = client_admin.post(
            '/api/auth/security-settings', json={'trusted_networks': [], 'two_factor_enabled': True}
        )

        assert resp.status_code == 400
        assert resp.get_json()['error_key'] == 'settings.2fa_requires_trusted_network'

    def test_removing_the_last_network_silently_disables_2fa(self, client_admin):
        client_admin.post(
            '/api/auth/security-settings',
            json={'trusted_networks': [TRUSTED_LAN], 'two_factor_enabled': True},
        )

        resp = client_admin.post(
            '/api/auth/security-settings', json={'trusted_networks': [], 'two_factor_enabled': True}
        )

        assert resp.status_code == 200
        body = resp.get_json()
        assert body['trusted_networks'] == []
        assert body['two_factor_enabled'] is False

    def test_save_then_get_round_trip(self, client_admin):
        client_admin.post(
            '/api/auth/security-settings',
            json={'trusted_networks': [TRUSTED_LAN], 'two_factor_enabled': True},
        )

        body = client_admin.get('/api/auth/security-settings').get_json()

        assert body['trusted_networks'] == [TRUSTED_LAN]
        assert body['two_factor_enabled'] is True

    def test_partial_payload_keeps_the_untouched_field(self, client_admin):
        client_admin.post(
            '/api/auth/security-settings',
            json={'trusted_networks': [TRUSTED_LAN], 'two_factor_enabled': True},
        )

        resp = client_admin.post('/api/auth/security-settings', json={'two_factor_enabled': False})

        assert resp.get_json()['trusted_networks'] == [TRUSTED_LAN]

    def test_save_generic_exception_returns_500(self, client_admin, monkeypatch):
        monkeypatch.setattr(
            security_settings_mod,
            'save_security_settings',
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('boom')),
        )

        resp = client_admin.post(
            '/api/auth/security-settings',
            json={'trusted_networks': [TRUSTED_LAN], 'two_factor_enabled': False},
        )

        assert resp.status_code == 500

    def test_requires_admin(self, client, make_user):
        user, password, _ = make_user()
        login(client, user.username, password)

        assert client.get('/api/auth/security-settings').status_code == 403
        assert client.post('/api/auth/security-settings', json={}).status_code == 403

    def test_requires_a_session(self, client):
        assert client.get('/api/auth/security-settings').status_code == 401
        assert client.post('/api/auth/security-settings', json={}).status_code == 401


# ---------------------------------------------------------------------------
# Personal data export
# ---------------------------------------------------------------------------


class TestPersonalDataExport:
    @staticmethod
    def _zip_names(resp):
        import io
        import zipfile

        with zipfile.ZipFile(io.BytesIO(resp.data)) as archive:
            return set(archive.namelist())

    def test_signed_in_user_downloads_their_own_archive(self, client, security_settings, make_user):
        user, password, _ = make_user()
        login(client, user.username, password)

        resp = client.get('/api/users/me/export')

        assert resp.status_code == 200
        assert resp.mimetype == 'application/zip'
        assert 'attachment' in resp.headers['Content-Disposition']
        assert {'README.txt', 'account.json', 'locations.json'} <= self._zip_names(resp)

    def test_read_only_user_can_export(self, client, security_settings, make_user):
        user, password, _ = make_user(role=auth_mod.ROLE_READ_ONLY)
        login(client, user.username, password)

        assert client.get('/api/users/me/export').status_code == 200

    def test_requires_a_session(self, client):
        assert client.get('/api/users/me/export').status_code == 401

    def test_session_of_a_deleted_account_is_refused(self, client, security_settings, make_user):
        user, password, _ = make_user()
        login(client, user.username, password)
        auth_mod.user_manager.delete_user(user.user_id)

        assert client.get('/api/users/me/export').status_code == 401

    def test_admin_exports_another_user(self, client_admin, security_settings, make_user):
        user, _, _ = make_user()

        resp = client_admin.get(f'/api/users/{user.user_id}/export')

        assert resp.status_code == 200
        assert user.username in resp.headers['Content-Disposition']

    def test_admin_export_of_unknown_user_returns_404(self, client_admin, security_settings):
        resp = client_admin.get('/api/users/does-not-exist/export')

        assert resp.status_code == 404
        assert resp.get_json()['error_key'] == 'users.user_not_found'

    def test_regular_user_cannot_export_someone_else(self, client, security_settings, make_user):
        user, password, _ = make_user()
        other, _, _ = make_user()
        login(client, user.username, password)

        assert client.get(f'/api/users/{other.user_id}/export').status_code == 403

    def test_export_failure_returns_500(self, client_admin, security_settings, make_user, monkeypatch):
        user, _, _ = make_user()

        def _boom(_user):
            raise RuntimeError('disk error')

        monkeypatch.setattr(auth_bp_mod, 'build_user_export', _boom)
        assert client_admin.get(f'/api/users/{user.user_id}/export').status_code == 500
        assert client_admin.get('/api/users/me/export').status_code == 500


class TestSessionOfAMissingAccount:
    """A session whose account is gone (deleted, or replaced by a backup restore) is dropped.

    Keeping it made / and /login redirect to each other forever.
    """

    @pytest.fixture
    def stale_client(self, client, security_settings, make_user):
        user, password, _ = make_user()
        login(client, user.username, password)
        user_manager.delete_user(user.user_id)
        return client

    def test_login_page_is_served(self, stale_client):
        assert stale_client.get('/login').status_code == 200
        with stale_client.session_transaction() as sess:
            assert 'username' not in sess

    def test_dashboard_redirects_to_login(self, stale_client):
        response = stale_client.get('/')
        assert response.status_code == 302 and response.headers['Location'].endswith('/login')
        assert stale_client.get('/login').status_code == 200

    def test_status_reports_signed_out_and_clears_the_session(self, stale_client):
        assert stale_client.get('/api/auth/status').get_json() == {'authenticated': False}
        with stale_client.session_transaction() as sess:
            assert 'username' not in sess
