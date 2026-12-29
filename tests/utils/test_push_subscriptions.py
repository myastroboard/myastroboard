"""Tests for the shape of the Web Push subscriptions kept on an account."""

import pytest

from utils import push_subscriptions

ENDPOINT = 'https://push.example.com/send/a'
KEYS = {'p256dh': 'BNc-_x', 'auth': 'k9='}


def test_browser_subscription_is_reduced_to_what_is_stored():
    """The endpoint and the two keys are kept, the rest of toJSON() is not."""
    sent = {'endpoint': ENDPOINT, 'expirationTime': None, 'keys': {**KEYS, 'other': 'x'}}
    assert push_subscriptions.parse_subscription(sent) == {'endpoint': ENDPOINT, 'keys': KEYS}


@pytest.mark.parametrize('value', [None, 'x', [], {}, {'endpoint': ENDPOINT}, {'keys': KEYS}])
def test_incomplete_subscription_is_refused(value):
    assert push_subscriptions.parse_subscription(value) is None


@pytest.mark.parametrize(
    'endpoint',
    [
        '',
        'push.example.com/a',
        'ftp://push.example.com/a',
        'https:///a',
        'https://[a',
        ENDPOINT + ' b',
        ENDPOINT + chr(233),
    ],
)
def test_endpoint_must_be_an_https_address(endpoint):
    assert push_subscriptions.parse_subscription({'endpoint': endpoint, 'keys': KEYS}) is None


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
