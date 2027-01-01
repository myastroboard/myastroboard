"""Tests for push notification API routes and User model push_subscriptions round-trip."""

import sys
import threading
import types
from concurrent.futures import ThreadPoolExecutor

import pytest

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')

from app import app
from tests.session_helpers import fill_session
from utils import auth, push_manager
from utils.push_subscriptions import MAX_SUBSCRIPTIONS

User = auth.User
user_manager = auth.user_manager


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def client_admin():
    app.config['TESTING'] = True
    with app.test_client() as c:
        admin = user_manager.get_user_by_username('admin')
        assert admin is not None
        with c.session_transaction() as sess:
            fill_session(sess, admin)
        yield c


@pytest.fixture
def push_user():
    """Isolated regular user with no push subscriptions."""
    existing = user_manager.get_user_by_username('_push_api_test')
    if existing:
        admin = user_manager.get_user_by_username('admin')
        try:
            user_manager.delete_user(existing.user_id, current_user_id=admin.user_id)
        except Exception:
            pass  # best-effort cleanup of leftover user from a prior test run
    u = user_manager.create_user('_push_api_test', 'pw123', 'user')
    yield u
    admin = user_manager.get_user_by_username('admin')
    try:
        user_manager.delete_user(u.user_id, current_user_id=admin.user_id)
    except Exception:
        pass  # best-effort teardown; non-fatal if user was already removed


_FCM = 'https://fcm.googleapis.com/fcm/send'


@pytest.fixture
def client_push_user(push_user):
    app.config['TESTING'] = True
    with app.test_client() as c:
        with c.session_transaction() as sess:
            fill_session(sess, push_user)
        yield c, push_user


# ---------------------------------------------------------------------------
# GET /api/push/vapid-public-key
# ---------------------------------------------------------------------------


def test_vapid_public_key_endpoint_returns_key(client_admin, monkeypatch):
    from utils import push_manager

    monkeypatch.setattr(push_manager, 'get_vapid_public_key', lambda: 'FAKE_BASE64_PUBLIC_KEY')

    resp = client_admin.get('/api/push/vapid-public-key')

    assert resp.status_code == 200
    data = resp.get_json()
    assert data['public_key'] == 'FAKE_BASE64_PUBLIC_KEY'


def test_vapid_public_key_endpoint_no_auth_required(monkeypatch):
    from utils import push_manager

    monkeypatch.setattr(push_manager, 'get_vapid_public_key', lambda: 'ANON_KEY')

    app.config['TESTING'] = True
    with app.test_client() as c:
        resp = c.get('/api/push/vapid-public-key')

    assert resp.status_code == 200


def test_vapid_public_key_endpoint_returns_503_on_error(client_admin, monkeypatch):
    from utils import push_manager

    def boom():
        raise RuntimeError('VAPID not configured')

    monkeypatch.setattr(push_manager, 'get_vapid_public_key', boom)

    resp = client_admin.get('/api/push/vapid-public-key')

    assert resp.status_code == 503


# ---------------------------------------------------------------------------
# POST /api/push/subscribe
# ---------------------------------------------------------------------------

_SAMPLE_SUB = {
    'endpoint': 'https://fcm.googleapis.com/v1/send/test-token',
    'keys': {'p256dh': 'BASE64_P256DH', 'auth': 'BASE64_AUTH'},
}


def _get_push_user(user):
    """Reload the user object to pick up changes saved during a request."""
    return user_manager.get_user_by_id(user.user_id)


def test_subscribe_adds_subscription(client_push_user):
    client, user = client_push_user

    resp = client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})

    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'subscribed'
    refreshed = _get_push_user(user)
    assert any(s['endpoint'] == _SAMPLE_SUB['endpoint'] for s in refreshed.push_subscriptions)


def test_subscribe_deduplicates_same_endpoint(client_push_user):
    client, user = client_push_user

    client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})
    client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})

    refreshed = _get_push_user(user)
    matching = [s for s in refreshed.push_subscriptions if s['endpoint'] == _SAMPLE_SUB['endpoint']]
    assert len(matching) == 1


def test_subscribe_stores_keys_and_endpoint(client_push_user):
    client, user = client_push_user

    client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})

    refreshed = _get_push_user(user)
    stored = next(s for s in refreshed.push_subscriptions if s['endpoint'] == _SAMPLE_SUB['endpoint'])
    assert stored['keys'] == _SAMPLE_SUB['keys']
    assert 'created_at' in stored


def test_subscribe_requires_authentication():
    app.config['TESTING'] = True
    with app.test_client() as c:
        resp = c.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})
    assert resp.status_code in (401, 302)


def test_subscribe_rejects_missing_subscription(client_push_user):
    client, _ = client_push_user
    resp = client.post('/api/push/subscribe', json={})
    assert resp.status_code == 400


def test_subscribe_rejects_subscription_without_endpoint(client_push_user):
    client, _ = client_push_user
    resp = client.post('/api/push/subscribe', json={'subscription': {'keys': {'p256dh': 'X'}}})
    assert resp.status_code == 400


@pytest.mark.parametrize(
    'change',
    [
        {'endpoint': 12},
        {'endpoint': ['https://fcm.googleapis.com/a']},
        {'endpoint': 'https://fcm.googleapis.com/' + chr(0xD800)},
        {'endpoint': 'https://fcm.googleapis.com/a' + chr(10) + 'b'},
        {'endpoint': 'https://fcm.googleapis.com/' + 'a' * 2048},
        {'endpoint': 'http://fcm.googleapis.com/a'},
        {'endpoint': 'https://push.example.com/a'},
        {'endpoint': 'https://192.168.1.1/a'},
        {'endpoint': 'https://'},
        {'endpoint': 'https://[push/a'},
        {'keys': None},
        {'keys': []},
        {'keys': {'p256dh': 'X'}},
        {'keys': {'p256dh': 'X', 'auth': 7}},
        {'keys': {'p256dh': 'X', 'auth': chr(0xD800)}},
        {'keys': {'p256dh': 'X' * 257, 'auth': 'Y'}},
    ],
)
def test_subscribe_refuses_a_malformed_subscription(client_push_user, change):
    """Only what a browser can produce is stored: an endpoint of its push service and two text keys."""
    client, user = client_push_user

    resp = client.post('/api/push/subscribe', json={'subscription': {**_SAMPLE_SUB, **change}})

    assert resp.status_code == 400
    assert _get_push_user(user).push_subscriptions == []


@pytest.mark.parametrize('body', [[], [1], 'x', {'subscription': []}])
def test_subscribe_refuses_a_body_of_the_wrong_shape(client_push_user, body):
    client, _ = client_push_user
    assert client.post('/api/push/subscribe', json=body).status_code == 400


def test_subscribe_stores_only_the_known_fields(client_push_user):
    """The other fields of a browser subscription are not kept. The session it came from is."""
    client, user = client_push_user
    sent = {**_SAMPLE_SUB, 'expirationTime': None, 'extra': 'x', 'keys': {**_SAMPLE_SUB['keys'], 'extra': 'x'}}

    assert client.post('/api/push/subscribe', json={'subscription': sent}).status_code == 200

    (stored,) = _get_push_user(user).push_subscriptions
    assert set(stored) == {'endpoint', 'keys', 'created_at', 'session_id'}
    assert stored['keys'] == _SAMPLE_SUB['keys']
    with client.session_transaction() as sess:
        assert stored['session_id'] == sess['session_id']


@pytest.mark.parametrize(
    'method, path, body',
    [
        (
            'post',
            '/api/push/subscribe',
            {'subscription': {**_SAMPLE_SUB, 'endpoint': 'https://p.example/' + chr(0xD800)}},
        ),
        (
            'put',
            '/api/auth/preferences',
            {'preferences': {'dso_saved_views': [{'id': 'v1', 'name': chr(0xD800), 'filters': {}}]}},
        ),
    ],
)
def test_refused_request_leaves_every_sign_in_working(client_push_user, method, path, body):
    """After a request that cannot be stored, its author and the other members still sign in."""
    client, user = client_push_user

    assert getattr(client, method)(path, json=body).status_code == 400

    app.config['TESTING'] = True
    with app.test_client() as other:
        resp = other.post('/api/auth/login', json={'username': user.username, 'password': 'pw123'})
    assert resp.status_code == 200


def test_reset_to_defaults_keeps_the_notifications_usable(client_push_user):
    """The preferences the reset button sends (null notifications) are answered with the default block."""
    client, _ = client_push_user
    resp = client.put('/api/auth/preferences', json={'preferences': {'notifications': None}})
    assert resp.status_code == 200
    assert resp.get_json()['preferences']['notifications'] == auth.DEFAULT_USER_PREFERENCES['notifications']


def test_subscribe_again_from_the_same_session_writes_nothing(client_push_user, monkeypatch):
    """The browser sends its subscription at each page load."""
    client, _ = client_push_user
    client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})

    def _not_needed(*_args, **_kwargs):
        raise AssertionError('already registered')

    monkeypatch.setattr(user_manager, 'register_push_subscription', _not_needed)

    resp = client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})

    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'subscribed'


def test_subscribe_stores_nothing_once_the_session_has_ended(client_push_user, monkeypatch):
    """A password change removes the subscriptions of the account: a request sent just before it, and
    written just after, must not bring one back."""
    client, user = client_push_user
    register = user_manager.register_push_subscription

    def _password_changed_first(user_id, *args, **kwargs):
        user_manager.update_user(user_id, password='a-new-password')
        return register(user_id, *args, **kwargs)

    monkeypatch.setattr(user_manager, 'register_push_subscription', _password_changed_first)

    resp = client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})

    assert resp.status_code == 409
    assert _get_push_user(user).push_subscriptions == []


# ---------------------------------------------------------------------------
# A browser shows the notifications of the member signed in there
# ---------------------------------------------------------------------------


@pytest.fixture
def sign_in(push_user):
    """Opens a new session for an account: ``sign_in()`` for the test account, ``sign_in(user)`` for another."""
    app.config['TESTING'] = True
    clients = []

    def _sign_in(user=push_user):
        client = app.test_client()
        with client.session_transaction() as sess:
            fill_session(sess, _get_push_user(user))
        clients.append(client)
        return client

    return _sign_in


@pytest.fixture
def other_user():
    user = user_manager.create_user('_push_api_other', 'pw123', 'user')
    yield user
    user_manager.delete_user(user.user_id, current_user_id=user_manager.get_user_by_username('admin').user_id)


def test_signing_out_stops_the_notifications_in_that_browser_only(sign_in, push_user):
    """The other devices of the account go on."""
    phone, computer = sign_in(), sign_in()
    _subscribe(phone, f'{_FCM}/phone')
    _subscribe(computer, f'{_FCM}/computer')

    assert computer.post('/api/auth/logout').status_code == 200

    assert _endpoints(push_user) == [f'{_FCM}/phone']


def test_a_browser_belongs_to_the_last_member_who_asked_for_notifications_there(sign_in, push_user, other_user):
    """The first one may not have signed out: their session simply expired."""
    _subscribe(sign_in(), f'{_FCM}/shared')
    _subscribe(sign_in(), f'{_FCM}/phone')

    _subscribe(sign_in(other_user), f'{_FCM}/shared')

    assert _endpoints(push_user) == [f'{_FCM}/phone']
    assert _endpoints(other_user) == [f'{_FCM}/shared']


def test_a_browser_can_drop_the_subscription_another_member_left_there(sign_in, push_user, other_user):
    """The next member does not want notifications: those of the previous one stop as well."""
    _subscribe(sign_in(), f'{_FCM}/shared')

    resp = sign_in(other_user).delete('/api/push/unsubscribe', json={'endpoint': f'{_FCM}/shared'})

    assert resp.status_code == 200
    assert _endpoints(push_user) == []
    assert _endpoints(other_user) == []


def test_signing_in_again_keeps_the_device(sign_in, push_user):
    """Same browser, new session: one entry, with the date it was first registered."""
    _subscribe(sign_in(), f'{_FCM}/computer')
    (first,) = _get_push_user(push_user).push_subscriptions

    again = sign_in()
    _subscribe(again, f'{_FCM}/computer')

    (second,) = _get_push_user(push_user).push_subscriptions
    assert second['created_at'] == first['created_at']
    assert second['session_id'] != first['session_id']
    again.post('/api/auth/logout')
    assert _endpoints(push_user) == []


def test_a_subscription_of_an_older_version_is_tied_to_the_session_that_sends_it(sign_in, push_user):
    """It was stored without a session: the next page load tells which one it belongs to."""
    old = {'endpoint': f'{_FCM}/computer', 'keys': _SAMPLE_SUB['keys'], 'created_at': '2026-01-01T00:00:00'}
    user_manager.modify_user(push_user.user_id, lambda user: setattr(user, 'push_subscriptions', [old]))
    client = sign_in()
    _subscribe(client, f'{_FCM}/computer')
    (stored,) = _get_push_user(push_user).push_subscriptions
    assert stored['created_at'] == old['created_at']

    client.post('/api/auth/logout')

    assert _endpoints(push_user) == []


def _renew(client, endpoint):
    subscription = {'endpoint': endpoint, 'keys': _SAMPLE_SUB['keys']}
    return client.post('/api/push/subscribe', json={'subscription': subscription, 'renewal': True}).status_code


def test_a_subscription_renewed_by_the_browser_takes_the_place_of_the_expired_one(sign_in, push_user):
    phone, computer = sign_in(), sign_in()
    _subscribe(phone, f'{_FCM}/phone')
    _subscribe(computer, f'{_FCM}/computer')

    assert _renew(computer, f'{_FCM}/renewed') == 200

    assert _endpoints(push_user) == [f'{_FCM}/phone', f'{_FCM}/renewed']


def test_a_renewal_gives_no_notifications_to_a_member_who_did_not_ask(sign_in, push_user, other_user):
    """The browser renews on its own, whoever is signed in by then."""
    _subscribe(sign_in(), f'{_FCM}/shared')

    assert _renew(sign_in(other_user), f'{_FCM}/renewed') == 409
    # Nor from another device of the same account
    assert _renew(sign_in(), f'{_FCM}/renewed') == 409

    assert _endpoints(other_user) == []
    assert _endpoints(push_user) == [f'{_FCM}/shared']


# ---------------------------------------------------------------------------
# DELETE /api/push/unsubscribe
# ---------------------------------------------------------------------------


def test_unsubscribe_removes_existing_subscription(client_push_user):
    client, user = client_push_user
    client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})

    resp = client.delete('/api/push/unsubscribe', json={'endpoint': _SAMPLE_SUB['endpoint']})

    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'unsubscribed'
    refreshed = _get_push_user(user)
    assert not any(s['endpoint'] == _SAMPLE_SUB['endpoint'] for s in refreshed.push_subscriptions)


def test_unsubscribe_is_idempotent_for_missing_endpoint(client_push_user):
    client, _ = client_push_user

    resp = client.delete('/api/push/unsubscribe', json={'endpoint': 'https://push.example.com/gone'})

    assert resp.status_code == 200
    assert resp.get_json()['status'] == 'unsubscribed'


def test_unsubscribe_only_removes_matching_endpoint(client_push_user, sign_in):
    client, user = client_push_user
    other_sub = dict(_SAMPLE_SUB, endpoint='https://fcm.googleapis.com/fcm/send/keeper')
    client.post('/api/push/subscribe', json={'subscription': _SAMPLE_SUB})
    sign_in().post('/api/push/subscribe', json={'subscription': other_sub})

    client.delete('/api/push/unsubscribe', json={'endpoint': _SAMPLE_SUB['endpoint']})

    refreshed = _get_push_user(user)
    remaining = [s['endpoint'] for s in refreshed.push_subscriptions]
    assert 'https://fcm.googleapis.com/fcm/send/keeper' in remaining
    assert _SAMPLE_SUB['endpoint'] not in remaining


def test_unsubscribe_requires_authentication():
    app.config['TESTING'] = True
    with app.test_client() as c:
        resp = c.delete('/api/push/unsubscribe', json={'endpoint': 'https://push.example.com/x'})
    assert resp.status_code in (401, 302)


@pytest.mark.parametrize('body', [{}, {'endpoint': ''}, {'endpoint': 7}, {'endpoint': ['a']}, ['a'], 'a'])
def test_unsubscribe_rejects_a_body_without_an_endpoint(client_push_user, body):
    client, _ = client_push_user
    resp = client.delete('/api/push/unsubscribe', json=body)
    assert resp.status_code == 400


# ---------------------------------------------------------------------------
# User model - push_subscriptions round-trip
# ---------------------------------------------------------------------------


def test_user_defaults_push_subscriptions_to_empty_list():
    u = User('alice', 'hash', 'user')
    assert u.push_subscriptions == []


def test_user_init_rejects_non_list_push_subscriptions():
    u = User('alice', 'hash', 'user', push_subscriptions='invalid')
    assert u.push_subscriptions == []


def test_user_to_dict_includes_push_subscriptions():
    subs = [{'endpoint': 'https://push.example.com/abc', 'keys': {'p256dh': 'X', 'auth': 'Y'}}]
    u = User('alice', 'hash', 'user', push_subscriptions=subs)

    d = u.to_dict()

    assert d['push_subscriptions'] == subs


def test_user_from_dict_restores_push_subscriptions():
    subs = [{'endpoint': 'https://push.example.com/abc', 'keys': {'p256dh': 'X', 'auth': 'Y'}}]
    data = {
        'user_id': 'uid-1',
        'username': 'alice',
        'password_hash': 'hash',
        'role': 'user',
        'push_subscriptions': subs,
    }

    u = User.from_dict(data)

    assert u.push_subscriptions == subs


def test_user_from_dict_defaults_push_subscriptions_to_empty_list():
    data = {
        'user_id': 'uid-2',
        'username': 'bob',
        'password_hash': 'hash',
        'role': 'user',
    }

    u = User.from_dict(data)

    assert u.push_subscriptions == []


def test_user_round_trip_preserves_push_subscriptions():
    subs = [
        {
            'endpoint': 'https://push.example.com/1',
            'keys': {'p256dh': 'A', 'auth': 'B'},
            'created_at': '2026-01-01T00:00:00',
        },
        {
            'endpoint': 'https://push.example.com/2',
            'keys': {'p256dh': 'C', 'auth': 'D'},
            'created_at': '2026-02-01T00:00:00',
        },
    ]
    original = User('charlie', 'hash', 'user', push_subscriptions=subs)

    restored = User.from_dict(original.to_dict())

    assert restored.push_subscriptions == subs


def test_user_manager_persists_push_subscriptions():
    mgr = auth.UserManager()
    user = mgr.create_user('dave', 'pw', 'user')
    user.push_subscriptions = [{'endpoint': 'https://push.example.com/dave', 'keys': {}}]
    mgr.save_users()

    mgr2 = auth.UserManager()
    loaded = mgr2.get_user_by_id(user.user_id)
    assert loaded is not None
    assert loaded.push_subscriptions == user.push_subscriptions


def test_subscription_list_names_the_push_provider_and_survives_a_malformed_endpoint(client_admin, monkeypatch):
    """Each subscription is summarized by provider; an endpoint urlparse cannot read (an unclosed
    IPv6 bracket) is listed as 'other' instead of failing the whole list."""
    import types

    subscriptions = [
        {'endpoint': 'https://web.push.apple.com/abc', 'created_at': '2026-01-01'},
        {'endpoint': 'https://fcm.googleapis.com/fcm/send/abc'},
        {'endpoint': 'https://updates.push.services.mozilla.com/wpush/v2/abc'},
        {'endpoint': 'https://push.example.org/abc'},
        {'endpoint': 'https://[::1/broken'},
    ]
    user = types.SimpleNamespace(push_subscriptions=subscriptions)
    monkeypatch.setattr('blueprints.push.get_current_user', lambda: user)

    resp = client_admin.get('/api/push/subscriptions')

    assert resp.status_code == 200
    listed = resp.get_json()['subscriptions']
    assert [s['provider'] for s in listed] == ['apple', 'google', 'mozilla', 'other', 'other']
    assert listed[0]['created_at'] == '2026-01-01'
    assert all(len(s['endpoint_tail']) <= 20 for s in listed)


# ---------------------------------------------------------------------------
# Limits: devices per account, one test at a time
# ---------------------------------------------------------------------------


def _subscribe(client, endpoint):
    response = client.post(
        '/api/push/subscribe', json={'subscription': {'endpoint': endpoint, 'keys': _SAMPLE_SUB['keys']}}
    )
    assert response.status_code == 200


def _endpoints(user):
    return [s['endpoint'] for s in _get_push_user(user).push_subscriptions]


def test_an_account_keeps_its_most_recent_devices(sign_in, push_user):
    """One more device than allowed replaces the oldest one."""
    endpoints = [f'{_FCM}/{number}' for number in range(MAX_SUBSCRIPTIONS + 3)]
    for endpoint in endpoints:
        _subscribe(sign_in(), endpoint)

    assert _endpoints(push_user) == endpoints[3:]


def test_a_device_beyond_the_limit_of_an_older_list_registers_again(client_push_user, sign_in):
    """A longer list from an older version is cut at the next change; the device in use comes last."""
    client, user = client_push_user
    endpoints = [f'https://fcm.googleapis.com/fcm/send/{number}' for number in range(MAX_SUBSCRIPTIONS + 3)]

    def _fill(stored):
        stored.push_subscriptions = [{'endpoint': endpoint, 'keys': _SAMPLE_SUB['keys']} for endpoint in endpoints]

    user_manager.modify_user(user.user_id, _fill)
    _subscribe(client, endpoints[-1])
    assert _endpoints(user) == endpoints[3:]

    _subscribe(sign_in(), endpoints[0])
    assert _endpoints(user) == [*endpoints[4:], endpoints[0]]


@pytest.mark.parametrize('path', ['/api/push/test', '/api/push/test/N1'])
def test_an_account_runs_one_test_at_a_time(client_push_user, monkeypatch, path):
    """While a test waits for the push service, another one of the account is refused at once."""
    client, user = client_push_user
    _subscribe(client, _SAMPLE_SUB['endpoint'])
    sending, answer = threading.Event(), threading.Event()

    def send_push(*_args, **_options):
        sending.set()
        assert answer.wait(10)
        return True

    monkeypatch.setattr(push_manager, 'send_push', send_push)

    def first_test():
        with app.test_client() as other:
            with other.session_transaction() as sess:
                fill_session(sess, user)
            return other.post('/api/push/test')

    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(first_test)
        assert sending.wait(10)
        try:
            assert client.post(path).status_code == 429
        finally:
            answer.set()
        assert first.result(10).get_json()['delivered'] == 1

    assert client.post(path).status_code == 200


def test_a_failed_test_does_not_block_the_next_one(client_push_user, monkeypatch):
    client, _user = client_push_user
    _subscribe(client, _SAMPLE_SUB['endpoint'])

    def send_push(*_args, **_options):
        raise RuntimeError('unexpected')

    monkeypatch.setattr(push_manager, 'send_push', send_push)
    assert client.post('/api/push/test').status_code == 500
    monkeypatch.setattr(push_manager, 'send_push', lambda *_args, **_options: True)
    assert client.post('/api/push/test').status_code == 200


def test_every_trigger_has_a_test_push_without_a_missing_text(client_push_user, monkeypatch):
    """Each trigger offered in the settings can be tried, with its title and body filled in."""
    client, _user = client_push_user
    _subscribe(client, _SAMPLE_SUB['endpoint'])
    monkeypatch.setattr(push_manager, 'send_push', lambda *_args, **_options: True)
    for trigger_id in auth.DEFAULT_USER_PREFERENCES['notifications']['triggers']:
        answer = client.post(f'/api/push/test/{trigger_id}')
        sent = answer.get_json()
        assert answer.status_code == 200, trigger_id
        for text in (sent['title'], sent['body']):
            assert text and '{' not in text and 'settings.' not in text and 'week_outlook.' not in text, text
