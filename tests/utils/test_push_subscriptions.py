"""Tests for the shape of the Web Push subscriptions kept on an account."""

import pytest

from utils import push_subscriptions

ENDPOINT = 'https://fcm.googleapis.com/fcm/send/a'
KEYS = {'p256dh': 'BNc-_x', 'auth': 'k9='}


def test_browser_subscription_is_reduced_to_what_is_stored():
    """The endpoint and the two keys are kept, the rest of toJSON() is not."""
    sent = {'endpoint': ENDPOINT, 'expirationTime': None, 'keys': {**KEYS, 'other': 'x'}}
    assert push_subscriptions.parse_subscription(sent) == {'endpoint': ENDPOINT, 'keys': KEYS}


@pytest.mark.parametrize('value', [None, 'x', [], {}, {'endpoint': ENDPOINT}, {'keys': KEYS}])
def test_incomplete_subscription_is_refused(value):
    assert push_subscriptions.parse_subscription(value) is None


def test_the_session_and_the_date_of_a_stored_subscription_are_read_back():
    """Signing out finds the subscription of a browser by its session."""
    entry = {'endpoint': ENDPOINT, 'keys': KEYS, 'created_at': '2026-01-01', 'session_id': 'abc'}
    assert push_subscriptions.stored_subscriptions([entry]) == [entry]
    assert push_subscriptions.stored_subscriptions([{**entry, 'session_id': 7, 'created_at': None}]) == [
        {'endpoint': ENDPOINT, 'keys': KEYS}
    ]


@pytest.mark.parametrize(
    'endpoint',
    [
        '',
        'fcm.googleapis.com/a',
        'http://fcm.googleapis.com/a',
        'ftp://fcm.googleapis.com/a',
        'https:///a',
        'https://[a',
        ENDPOINT + ' b',
        ENDPOINT + chr(233),
    ],
)
def test_endpoint_must_be_an_https_address(endpoint):
    assert push_subscriptions.parse_subscription({'endpoint': endpoint, 'keys': KEYS}) is None


@pytest.mark.parametrize(
    ('endpoint', 'service'),
    [
        ('https://web.push.apple.com/QGuQyavXutnMH', 'apple'),
        ('https://fcm.googleapis.com/fcm/send/abc:def', 'google'),
        ('https://FCM.googleapis.com:443/wp/abc', 'google'),
        ('https://android.googleapis.com/gcm/send/abc', 'google'),
        ('https://jmt17.google.com/fcm/send/abc', 'google'),
        ('https://wns2-par02p.notify.windows.com/w/?token=BQYAAA%3d', 'microsoft'),
        ('https://updates.push.services.mozilla.com/wpush/v2/gAAAA', 'mozilla'),
    ],
)
def test_push_service_of_each_browser(endpoint, service):
    """The endpoints real browsers give are recognised, and accepted."""
    assert push_subscriptions.push_service(endpoint) == service
    assert push_subscriptions.parse_subscription({'endpoint': endpoint, 'keys': KEYS}) is not None


@pytest.mark.parametrize(
    'endpoint',
    [
        'https://push.example.com/a',
        'https://192.168.1.1/a',
        'https://localhost/a',
        'https://[::1]/a',
        'https://evilpush.apple.com.example.com/a',
        'https://notfcm.googleapis.com/a',
        'https://storage.googleapis.com/a',
        'https://fcm.googleapis.com.example.com/a',
        'https://example.com/fcm.googleapis.com',
        'https://example.com#fcm.googleapis.com',
        'https://fcm.googleapis.com@example.com/a',
        'https://user:pw@fcm.googleapis.com/a',
        'https://example.com' + chr(92) + '@fcm.googleapis.com/a',
        'https://fcm.googleapis.com:8443/a',
        'https://fcm.googleapis.com:80/a',
        'http://fcm.googleapis.com/a',
        None,
        12,
        ['https://fcm.googleapis.com/a'],
    ],
)
def test_any_other_address_is_not_a_push_service(endpoint):
    """Another host, port or scheme, or an address whose host can be read in two ways, is refused."""
    assert push_subscriptions.push_service(endpoint) is None
    assert push_subscriptions.parse_subscription({'endpoint': endpoint, 'keys': KEYS}) is None


def test_stored_subscription_of_an_unknown_service_is_still_read():
    """Reading the account back removes nothing: the delivery is what refuses such an endpoint."""
    stored = [{'endpoint': 'https://push.example.com/a', 'keys': KEYS}]
    assert push_subscriptions.stored_subscriptions(stored) == stored


def test_longest_endpoint():
    """The length limit is inclusive."""
    longest = ENDPOINT + 'x' * (push_subscriptions.MAX_ENDPOINT_LENGTH - len(ENDPOINT))
    assert push_subscriptions.parse_subscription({'endpoint': longest, 'keys': KEYS}) is not None
    assert push_subscriptions.parse_subscription({'endpoint': longest + 'x', 'keys': KEYS}) is None


def test_stored_list_keeps_every_usable_entry():
    """Reading back never fails: unusable entries are left out, valid ones are unchanged."""
    valid = {'endpoint': ENDPOINT, 'keys': KEYS, 'created_at': '2026-01-01T00:00:00'}
    stored = [valid, None, {'endpoint': 3}, {'endpoint': ENDPOINT + '2', 'keys': {'auth': 5}, 'created_at': 8}]
    assert push_subscriptions.stored_subscriptions(stored) == [valid, {'endpoint': ENDPOINT + '2', 'keys': {}}]


@pytest.mark.parametrize('value', [None, 'x', {}, 3])
def test_stored_value_that_is_not_a_list(value):
    assert push_subscriptions.stored_subscriptions(value) == []
