"""When a signed-in session stops being accepted (utils/account_sessions.py), through the routes."""

import io
import sys
import threading
import time
import uuid
import zipfile

import pyotp
import pytest
from flask.testing import FlaskClient

from app import app
from connectors import myastrodisplay_devices
from db import settings_store, users_store
from tests.session_helpers import fill_session
from utils import account_sessions, auth, security_settings
from utils.auth import user_manager

PASSWORD = 'a-first-password'
NEW_PASSWORD = 'another-password'
LAN = '192.168.1.0/24'
SUBSCRIPTION = {'endpoint': 'https://fcm.googleapis.com/fcm/send/one', 'keys': {'p256dh': 'k', 'auth': 'a'}}


@pytest.fixture(autouse=True)
def _security_settings_of_this_test():
    """The security settings are cached per process: read them again from this test's database."""
    app.config['TESTING'] = True
    security_settings.forget_cached_security_settings()
    yield
    security_settings.forget_cached_security_settings()


@pytest.fixture
def account():
    return user_manager.create_user(f'member-{uuid.uuid4().hex[:8]}', PASSWORD, auth.ROLE_USER)


def _sign_in(user, password=PASSWORD, remember_me=False, address='127.0.0.1') -> FlaskClient:
    """A new browser signed in as ``user``."""
    browser = app.test_client()
    answer = browser.post(
        '/api/auth/login',
        json={'username': user.username, 'password': password, 'remember_me': remember_me},
        environ_base={'REMOTE_ADDR': address},
    )
    assert answer.get_json()['status'] == 'success', answer.get_json()
    return browser


def _accepted(browser) -> bool:
    status = browser.get('/api/auth/preferences').status_code
    assert status in (200, 401)
    return status == 200


def _copy_of(browser) -> FlaskClient:
    """Another browser holding a copy of the cookie."""
    other = app.test_client()
    other.set_cookie('session', browser.get_cookie('session').value)
    return other


def _stored(user) -> auth.User:
    return auth.User.from_dict(users_store.get_user(user.user_id))


class TestWhatEndsTheSessions:
    """Each change that ends the sessions of an account, and the browser that keeps its own."""

    def test_own_password_change_keeps_only_the_browser_making_it(self, account):
        here, elsewhere = _sign_in(account), _sign_in(account)

        answer = here.post(
            '/api/auth/change-password', json={'current_password': PASSWORD, 'new_password': NEW_PASSWORD}
        )

        assert answer.status_code == 200
        assert not _accepted(elsewhere)
        assert _accepted(here) and _accepted(here)
        assert _accepted(_sign_in(account, NEW_PASSWORD))

    def test_a_copy_of_the_cookie_does_not_survive_the_change_made_from_the_original(self, account):
        here = _sign_in(account)
        copied = _copy_of(here)
        assert _accepted(copied)

        here.post('/api/auth/change-password', json={'current_password': PASSWORD, 'new_password': NEW_PASSWORD})

        assert not _accepted(copied)

    @pytest.mark.parametrize('change', [{'password': NEW_PASSWORD}, {'account_scope': 'local'}])
    def test_an_administrators_change_ends_every_session(self, client_admin, account, change):
        browser = _sign_in(account)

        assert client_admin.put(f'/api/users/{account.user_id}', json=change).status_code == 200

        assert not _accepted(browser)
        assert _accepted(client_admin)

    @pytest.mark.parametrize('change', [{'role': 'read-only'}, {'account_scope': 'global'}])
    def test_a_change_that_opens_nothing_more_keeps_the_sessions(self, client_admin, account, change):
        """A role applies to the next request by itself."""
        browser = _sign_in(account)

        assert client_admin.put(f'/api/users/{account.user_id}', json=change).status_code == 200

        assert _accepted(browser)
        assert browser.get('/api/auth/status').get_json()['role'] == change.get('role', 'user')

    def test_administrators_changing_their_own_account_stay_signed_in(self, client_admin):
        admin = user_manager.get_user_by_username('admin')
        elsewhere = _sign_in(admin, 'admin')

        answer = client_admin.put(
            f'/api/users/{admin.user_id}', json={'username': 'chief', 'password': NEW_PASSWORD, 'role': 'admin'}
        )

        assert answer.status_code == 200
        assert client_admin.get('/api/auth/status').get_json()['username'] == 'chief'
        assert not _accepted(elsewhere)

    def test_turning_the_second_factor_on_ends_the_other_sessions(self, account):
        security_settings.save_security_settings({'trusted_networks': [LAN], 'two_factor_enabled': True})
        here, elsewhere = _sign_in(account), _sign_in(account)

        secret = here.post('/api/auth/2fa/setup', json={'password': PASSWORD}).get_json()['secret']
        assert _accepted(elsewhere)  # nothing changes until the code is confirmed
        answer = here.post('/api/auth/2fa/confirm', json={'code': pyotp.TOTP(secret).now()})

        assert answer.status_code == 200
        assert _accepted(here)
        assert not _accepted(elsewhere)

    def test_a_deleted_account_has_no_session_left(self, account):
        browser = _sign_in(account)
        user_manager.delete_user(account.user_id)
        assert not _accepted(browser)

    def test_the_change_of_one_account_leaves_the_others_signed_in(self, account):
        other = user_manager.create_user('neighbour', PASSWORD, auth.ROLE_USER)
        browser = _sign_in(other)
        user_manager.update_user(account.user_id, password=NEW_PASSWORD)
        assert _accepted(browser)

    def test_the_command_line_reset_ends_them_too(self, account):
        """``manage.py reset-password`` runs in a process of its own."""
        browser = _sign_in(account)
        auth.UserManager().update_user(account.user_id, password=NEW_PASSWORD)
        assert not _accepted(browser)


class TestTheAccountIsFoundById:
    def test_a_session_never_moves_to_an_account_that_takes_the_name(self, account):
        browser = _sign_in(account)
        name = account.username
        user_manager.delete_user(account.user_id)
        user_manager.create_user(name, 'somebody-else', auth.ROLE_ADMIN)

        assert not _accepted(browser)

    def test_nor_after_two_accounts_exchanged_their_names(self, account):
        browser = _sign_in(account)
        name = account.username
        user_manager.update_user(account.user_id, username='renamed')
        user_manager.create_user(name, 'somebody-else', auth.ROLE_ADMIN)

        assert not _accepted(browser)

    @pytest.mark.parametrize('user_id', [None, '', 12, ['x'], {}])
    def test_a_session_without_a_usable_id_is_refused(self, account, user_id):
        browser = app.test_client()
        with browser.session_transaction() as sess:
            fill_session(sess, account)
            sess['user_id'] = user_id
        assert not _accepted(browser)

    @pytest.mark.parametrize('missing', ['session_id', 'session_version'])
    def test_a_session_of_an_earlier_version_is_refused(self, account, missing):
        """It carries neither an id nor a version: everyone signs in once again after the update."""
        browser = app.test_client()
        with browser.session_transaction() as sess:
            fill_session(sess, account)
            del sess[missing]
        assert not _accepted(browser)


class TestSignOut:
    def test_a_copy_of_the_cookie_is_refused_afterwards(self, account):
        browser = _sign_in(account)
        copied = _copy_of(browser)

        assert browser.post('/api/auth/logout').status_code == 200

        assert not _accepted(browser)
        assert not _accepted(copied)

    def test_the_other_browsers_stay_signed_in(self, account):
        here, elsewhere = _sign_in(account), _sign_in(account)
        here.post('/api/auth/logout')
        assert _accepted(elsewhere)

    def test_the_browser_is_signed_out_even_when_nothing_can_be_stored(self, account, monkeypatch):
        browser = _sign_in(account)

        def _full_disk(*_args):
            raise OSError('disk full')

        monkeypatch.setattr(user_manager, 'end_session', _full_disk)

        assert browser.post('/api/auth/logout').status_code == 200
        assert not _accepted(browser)

    def test_a_sign_out_is_forgotten_once_its_cookie_has_expired(self, account, monkeypatch):
        _sign_in(account).post('/api/auth/logout')
        (first,) = _stored(account).ended_sessions
        lifetime = account_sessions.SESSION_LIFETIME.total_seconds()

        now = time.time()
        monkeypatch.setattr(account_sessions.time, 'time', lambda: now + lifetime)
        user_manager.end_session(account.user_id, 'second')
        assert set(_stored(account).ended_sessions) == {first, 'second'}

        monkeypatch.setattr(account_sessions.time, 'time', lambda: now + lifetime + 2 * 86400)
        user_manager.end_session(account.user_id, 'third')
        assert set(_stored(account).ended_sessions) == {'second', 'third'}

    def test_past_the_limit_every_session_ends_instead_of_one_being_forgotten(self, account, monkeypatch):
        monkeypatch.setattr(account_sessions, 'MAX_ENDED_SESSIONS', 2)
        browsers = [_sign_in(account) for _ in range(4)]
        copies = [_copy_of(browser) for browser in browsers]

        for browser in browsers[:3]:
            browser.post('/api/auth/logout')

        assert not any(_accepted(copy) for copy in copies)
        assert not _accepted(browsers[3])
        assert _accepted(_sign_in(account))

    def test_sign_outs_at_the_same_time_are_all_kept(self, account):
        ids = [f'session-{n}' for n in range(12)]
        barrier = threading.Barrier(len(ids))

        def _end(session_id):
            barrier.wait()
            user_manager.end_session(account.user_id, session_id)

        interval = sys.getswitchinterval()
        sys.setswitchinterval(1e-6)
        try:
            threads = [threading.Thread(target=_end, args=(session_id,)) for session_id in ids]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        finally:
            sys.setswitchinterval(interval)

        assert set(_stored(account).ended_sessions) == set(ids)

    def test_signing_out_of_a_deleted_account_changes_nothing(self):
        user_manager.end_session('no-such-account', 'some-session')
        assert users_store.get_user('no-such-account') is None


class TestSignInsUnderWay:
    """A sign-in that crosses a change made to the account."""

    def test_the_second_step_is_refused_after_a_password_reset(self, account):
        security_settings.save_security_settings({'trusted_networks': [LAN], 'two_factor_enabled': True})
        secret = user_manager.start_totp_setup(account.user_id, PASSWORD).totp_secret
        user_manager.confirm_totp_setup(account.user_id, pyotp.TOTP(secret).now())
        browser = app.test_client()
        first = browser.post(
            '/api/auth/login',
            json={'username': account.username, 'password': PASSWORD},
            environ_base={'REMOTE_ADDR': '203.0.113.9'},
        )
        assert first.get_json() == {'status': '2fa_required'}

        user_manager.update_user(account.user_id, password=NEW_PASSWORD)
        second = browser.post('/api/auth/login/verify-2fa', json={'code': pyotp.TOTP(secret).now()})

        assert second.status_code == 400
        assert second.get_json()['error_key'] == 'auth.otp_session_expired'
        assert not _accepted(browser)

    def test_a_password_changed_while_the_old_one_is_checked_opens_nothing(self, account, monkeypatch):
        check = auth.check_password_hash

        def _changed_meanwhile(stored_hash, password):
            accepted = check(stored_hash, password)
            monkeypatch.setattr(auth, 'check_password_hash', check)
            user_manager.update_user(account.user_id, password=NEW_PASSWORD)
            return accepted

        monkeypatch.setattr(auth, 'check_password_hash', _changed_meanwhile)

        assert user_manager.authenticate(account.username, PASSWORD) is None

    def test_a_password_changed_before_the_session_opens_ends_it(self, account, monkeypatch):
        authenticate = user_manager.authenticate

        def _then_changed(username, password):
            signed_in = authenticate(username, password)
            user_manager.update_user(account.user_id, password=NEW_PASSWORD)
            return signed_in

        monkeypatch.setattr(user_manager, 'authenticate', _then_changed)

        assert not _accepted(_sign_in(account))

    def test_a_browser_whose_session_ended_meanwhile_is_not_kept(self, account):
        """Its own password change is saved, then an administrator resets the password: the answer to the
        first must not open the session again."""
        with app.test_request_context('/'):
            account_sessions.open_session(account)
            changed = user_manager.change_own_password(account.user_id, PASSWORD, NEW_PASSWORD)
            user_manager.update_user(account.user_id, password='reset-by-an-admin')
            account_sessions.keep_open(changed)
            assert auth.get_current_user() is None

    def test_a_session_already_ended_is_not_brought_back_by_a_change(self, account):
        with app.test_request_context('/'):
            account_sessions.open_session(account)
            user_manager.update_user(account.user_id, password='reset-by-an-admin')
            changed = user_manager.change_own_password(account.user_id, 'reset-by-an-admin', NEW_PASSWORD)
            account_sessions.keep_open(changed)
            assert auth.get_current_user() is None


class TestStricterSignInPolicy:
    """Saving the security settings ends the sessions the new ones may not allow to open."""

    @pytest.fixture
    def members(self):
        """An account of each kind: plain, limited to the trusted networks, with a second factor."""
        plain = user_manager.create_user('plain', PASSWORD, auth.ROLE_USER)
        local = user_manager.create_user('local', PASSWORD, auth.ROLE_USER, auth.ACCOUNT_SCOPE_LOCAL)
        second_factor = user_manager.create_user('second-factor', PASSWORD, auth.ROLE_USER)
        secret = user_manager.start_totp_setup(second_factor.user_id, PASSWORD).totp_secret
        user_manager.confirm_totp_setup(second_factor.user_id, pyotp.TOTP(secret).now())
        return plain, local, second_factor

    @pytest.mark.parametrize(
        ('before', 'after', 'ended'),
        [
            (([], False), ([LAN], False), {'local'}),
            (([LAN], False), ([LAN], True), {'second-factor'}),
            (([LAN, '10.0.0.0/8'], True), ([LAN], True), {'local', 'second-factor'}),
            (([LAN, '10.0.0.0/8'], False), ([LAN], False), {'local'}),
            (([LAN], True), ([LAN, '10.0.0.0/8'], True), set()),
            (([LAN], True), ([LAN], False), set()),
            (([LAN], True), ([LAN], True), set()),
            (([LAN], True), ([], False), set()),
        ],
        ids=[
            'first network',
            'second factor on',
            'network removed',
            'network removed without second factor',
            'network added',
            'second factor off',
            'nothing changed',
            'back to no network',
        ],
    )
    def test_only_the_accounts_concerned_are_signed_out(self, client_admin, members, before, after, ended):
        security_settings.save_security_settings({'trusted_networks': before[0], 'two_factor_enabled': before[1]})
        browsers = {user.username: _sign_in(user) for user in members}

        answer = client_admin.post(
            '/api/auth/security-settings', json={'trusted_networks': after[0], 'two_factor_enabled': after[1]}
        )

        assert answer.status_code == 200
        assert {name for name, browser in browsers.items() if not _accepted(browser)} == ended
        assert _accepted(client_admin)

    def test_the_administrator_saving_them_stays_signed_in_when_concerned(self, members):
        admin = user_manager.get_user_by_username('admin')
        user_manager.update_user(admin.user_id, account_scope=auth.ACCOUNT_SCOPE_LOCAL)
        here, elsewhere = _sign_in(admin, 'admin'), _sign_in(admin, 'admin')

        answer = here.post('/api/auth/security-settings', json={'trusted_networks': [LAN]})

        assert answer.status_code == 200
        assert _accepted(here)
        assert not _accepted(elsewhere)

    def test_a_save_that_fails_changes_neither_the_settings_nor_the_sessions(self, client_admin, members, monkeypatch):
        browser = _sign_in(members[1])
        put_setting = settings_store.put_setting

        def _fails_after_writing(*args, **kwargs):
            put_setting(*args, **kwargs)
            raise OSError('disk full')

        monkeypatch.setattr(settings_store, 'put_setting', _fails_after_writing)
        answer = client_admin.post('/api/auth/security-settings', json={'trusted_networks': [LAN]})
        monkeypatch.undo()

        assert answer.status_code == 500
        assert security_settings.get_security_settings()['trusted_networks'] == []
        assert _accepted(browser)


class TestWhatWasOpenedFromTheSessions:
    """Push subscriptions and MyAstroDisplay screens outlive a cookie: they go with the sessions."""

    @staticmethod
    def _pair_a_screen(browser):
        started = myastrodisplay_devices.start_pairing()
        with browser.session_transaction() as sess:
            user_id, version = sess['user_id'], sess['session_version']
        myastrodisplay_devices.confirm_pairing(user_id, version, started['code'], 'Desk', 3)
        return started['pairing_secret']

    def test_subscriptions_are_removed_and_the_browser_can_register_again(self, account):
        here = _sign_in(account)
        assert here.post('/api/push/subscribe', json={'subscription': SUBSCRIPTION}).status_code == 200
        assert len(_stored(account).push_subscriptions) == 1

        here.post('/api/auth/change-password', json={'current_password': PASSWORD, 'new_password': NEW_PASSWORD})
        assert _stored(account).push_subscriptions == []

        assert here.post('/api/push/subscribe', json={'subscription': SUBSCRIPTION}).status_code == 200
        assert len(_stored(account).push_subscriptions) == 1

    @pytest.mark.parametrize('by_an_administrator', [False, True])
    def test_a_new_password_revokes_the_screens(self, client_admin, account, by_an_administrator):
        browser = _sign_in(account)
        token = myastrodisplay_devices.poll_pairing(self._pair_a_screen(browser), 3)['token']
        assert myastrodisplay_devices.authenticate(token)

        if by_an_administrator:
            client_admin.put(f'/api/users/{account.user_id}', json={'password': NEW_PASSWORD})
        else:
            browser.post('/api/auth/change-password', json={'current_password': PASSWORD, 'new_password': NEW_PASSWORD})

        assert myastrodisplay_devices.authenticate(token) is None
        assert myastrodisplay_devices.list_devices(account.user_id) == []

    def test_a_screen_waiting_for_its_token_gets_none_after_a_new_password(self, account):
        secret = self._pair_a_screen(_sign_in(account))
        user_manager.update_user(account.user_id, password=NEW_PASSWORD)

        assert myastrodisplay_devices.poll_pairing(secret, 3) == {'status': 'expired'}
        assert myastrodisplay_devices.list_devices(account.user_id) == []

    def test_a_password_that_could_not_be_saved_leaves_the_screens(self, account, monkeypatch):
        browser = _sign_in(account)
        token = myastrodisplay_devices.poll_pairing(self._pair_a_screen(browser), 3)['token']

        def _full_disk(*_args, **_kwargs):
            raise OSError('disk full')

        monkeypatch.setattr(user_manager, 'save_users', _full_disk)
        with pytest.raises(OSError):
            user_manager.update_user(account.user_id, password=NEW_PASSWORD)
        monkeypatch.undo()

        assert myastrodisplay_devices.authenticate(token)
        assert _accepted(browser)


class TestRestore:
    def _restore(self, browser, archive):
        return browser.post(
            '/api/backup/restore',
            data={'file': (io.BytesIO(archive), 'backup.zip')},
            content_type='multipart/form-data',
        )

    def test_everyone_signs_in_again_but_the_administrator_restoring(self, client_admin, account):
        browser = _sign_in(account)
        browser.post('/api/push/subscribe', json={'subscription': SUBSCRIPTION})
        archive = client_admin.get('/api/backup/download').data

        assert self._restore(client_admin, archive).status_code == 200

        assert _accepted(client_admin)
        assert not _accepted(browser)
        assert _stored(account).push_subscriptions == []
        assert _accepted(_sign_in(account))

    def test_a_session_signed_out_before_the_restore_does_not_come_back(self, client_admin, account):
        browser = _sign_in(account)
        archive = client_admin.get('/api/backup/download').data
        copied = _copy_of(browser)
        browser.post('/api/auth/logout')
        assert not _accepted(copied)

        self._restore(client_admin, archive)

        assert not _accepted(copied)

    def test_the_administrator_is_signed_out_when_the_backup_does_not_hold_the_account(self, client_admin):
        archive = client_admin.get('/api/backup/download').data
        newer = user_manager.create_user('newer-admin', PASSWORD, auth.ROLE_ADMIN)
        browser = _sign_in(newer)

        assert self._restore(browser, archive).status_code == 200

        assert not _accepted(browser)


class TestTheCookie:
    def test_a_refused_session_keeps_its_cookie_until_a_page_is_asked_for(self, account):
        """The refusal may answer a request sent just before the browser received its new cookie."""
        browser = _sign_in(account)
        user_manager.update_user(account.user_id, password=NEW_PASSWORD)

        assert 'Set-Cookie' not in browser.get('/api/auth/preferences').headers
        assert browser.get('/').headers['Location'].endswith('/login')
        with browser.session_transaction() as sess:
            assert not sess

    def test_a_remembered_session_is_extended_once_a_day(self, account, monkeypatch):
        browser = _sign_in(account, remember_me=True)
        browser.get('/api/auth/preferences')
        assert 'Set-Cookie' not in browser.get('/api/auth/preferences').headers

        with browser.session_transaction() as sess:
            sess['renewed_on'] = '2026-01-01'
        assert 'Expires=' in browser.get('/api/auth/preferences').headers['Set-Cookie']
        assert 'Set-Cookie' not in browser.get('/api/auth/preferences').headers

    def test_a_session_that_is_not_remembered_is_never_sent_again(self, account):
        browser = _sign_in(account)
        browser.get('/api/auth/preferences')
        with browser.session_transaction() as sess:
            assert 'renewed_on' not in sess
        assert 'Set-Cookie' not in browser.get('/api/auth/preferences').headers

    def test_signing_in_keeps_nothing_of_the_previous_session(self, account):
        browser = app.test_client()
        with browser.session_transaction() as sess:
            sess['demo_visitor'] = True
        browser.post('/api/auth/login', json={'username': account.username, 'password': PASSWORD})
        with browser.session_transaction() as sess:
            assert 'demo_visitor' not in sess
            assert sess['user_id'] == account.user_id


class TestStoredValues:
    @pytest.mark.parametrize(
        ('stored', 'expected'),
        [
            (None, {}),
            ('text', {}),
            (['a'], {}),
            ({'a': 10, 'b': 20.5}, {'a': 10, 'b': 20}),
            ({'a': 'soon', 'b': None, 'c': True, 'd': float('nan'), 'e': float('inf'), 7: 10}, {}),
        ],
    )
    def test_malformed_sign_outs_are_left_out(self, stored, expected):
        assert account_sessions.stored_ended_sessions(stored) == expected

    @pytest.mark.parametrize('stored', [None, 3, ['x'], {}])
    def test_a_malformed_version_reads_as_none_yet(self, stored):
        assert account_sessions.stored_session_version(stored) == ''

    def test_neither_is_shown_in_the_user_list_nor_in_the_personal_data_export(self, client_admin, account):
        user_manager.update_user(account.user_id, password=NEW_PASSWORD)
        _sign_in(account, NEW_PASSWORD).post('/api/auth/logout')
        stored = _stored(account)
        (session_id,) = stored.ended_sessions

        listing = client_admin.get('/api/users').get_data(as_text=True)
        export = client_admin.get(f'/api/users/{account.user_id}/export').data
        with zipfile.ZipFile(io.BytesIO(export)) as archive:
            exported = ''.join(archive.read(name).decode('utf-8', 'replace') for name in archive.namelist())

        for text in (listing, exported):
            assert account.username in text
            assert session_id not in text and stored.session_version not in text
