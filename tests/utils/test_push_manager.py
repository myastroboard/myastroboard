"""Tests for push_manager.py: VAPID key management and Web Push delivery."""

import json
import sys
import types
from types import SimpleNamespace

import pytest
import requests

from db import settings_store
from tests.db_helpers import delete_setting

if 'psutil' not in sys.modules:
    sys.modules['psutil'] = types.ModuleType('psutil')


FCM = 'https://fcm.googleapis.com/fcm/send'


@pytest.fixture(autouse=True)
def reset_vapid_cache():
    from utils import push_manager

    push_manager._vapid_keys = {}
    yield
    push_manager._vapid_keys = {}


def test_push_manager_handles_missing_psutil(monkeypatch):
    monkeypatch.delitem(sys.modules, 'psutil', raising=False)
    import importlib

    from utils import push_manager

    importlib.reload(push_manager)
    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}
    assert push_manager.get_vapid_public_key() == 'PUB'


# ---------------------------------------------------------------------------
# load_or_generate_vapid_keys
# ---------------------------------------------------------------------------


def test_loads_stored_keys():
    from utils import push_manager

    expected = {'private_key': 'PRIV_PEM', 'public_key': 'BASE64_PUB'}
    settings_store.put_setting('vapid', expected)

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys == expected
    assert push_manager._vapid_keys == expected


def test_generates_and_persists_when_none_stored(monkeypatch):
    from utils import push_manager

    delete_setting('vapid')
    fake_keys = {'private_key': 'GEN_PRIV', 'public_key': 'GEN_PUB'}
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: fake_keys)

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys == fake_keys
    assert settings_store.get_setting('vapid') == fake_keys


def test_regenerates_on_malformed_value(monkeypatch):
    from utils import push_manager

    settings_store.put_setting('vapid', 'not an object')
    fake_keys = {'private_key': 'NEW_PRIV', 'public_key': 'NEW_PUB'}
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: fake_keys)

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys == fake_keys


def test_regenerates_when_value_missing_required_keys(monkeypatch):
    from utils import push_manager

    settings_store.put_setting('vapid', {'public_key': 'ONLY_PUBLIC'})  # missing private_key
    fake_keys = {'private_key': 'REGEN_PRIV', 'public_key': 'REGEN_PUB'}
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: fake_keys)

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys == fake_keys


def test_returns_cached_keys_without_regenerating(monkeypatch):
    from unittest.mock import MagicMock

    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'CACHED', 'public_key': 'CACHED_PUB'}

    mock_generate = MagicMock(return_value={})
    monkeypatch.setattr(push_manager, '_generate_keys', mock_generate)

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys['private_key'] == 'CACHED'
    mock_generate.assert_not_called()


# ---------------------------------------------------------------------------
# get_vapid_public_key
# ---------------------------------------------------------------------------


def test_get_vapid_public_key_returns_public_part():
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'MY_PUB_KEY'}

    assert push_manager.get_vapid_public_key() == 'MY_PUB_KEY'


# ---------------------------------------------------------------------------
# send_push
# ---------------------------------------------------------------------------


def test_send_push_returns_true_on_success(monkeypatch):
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}

    webpush_calls = []
    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = lambda **kw: webpush_calls.append(kw)
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)

    sub = {'endpoint': 'https://fcm.googleapis.com/fcm/send/abc', 'keys': {'p256dh': 'X', 'auth': 'Y'}}
    result = push_manager.send_push(sub, {'title': 'Hello'})

    assert result is True
    assert len(webpush_calls) == 1
    assert webpush_calls[0]['subscription_info'] == sub


def test_send_push_passes_correct_vapid_claims(monkeypatch):
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}

    calls = []
    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = lambda **kw: calls.append(kw)
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)

    sub = {'endpoint': 'https://fcm.googleapis.com/v1/send/123', 'keys': {}}
    push_manager.send_push(sub, {'body': 'test'})

    claims = calls[0]['vapid_claims']
    assert claims['aud'] == 'https://fcm.googleapis.com'
    assert claims['sub'].startswith('mailto:')


def test_send_push_returns_false_on_delivery_error(monkeypatch):
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}

    def _raise_subscription_expired(**kw):
        raise RuntimeError('Subscription expired')

    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = _raise_subscription_expired
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)

    sub = {'endpoint': 'https://fcm.googleapis.com/fcm/send/dead', 'keys': {}}
    result = push_manager.send_push(sub, {'title': 'Test'})

    assert result is False


@pytest.mark.parametrize('endpoint', [12, None, ['https://fcm.googleapis.com/a'], {}])
def test_send_push_returns_false_for_an_endpoint_that_is_not_text(monkeypatch, endpoint):
    """A subscription whose endpoint is not text counts as a failed delivery, never as an error."""
    from utils import push_manager

    monkeypatch.setattr(push_manager, 'load_or_generate_vapid_keys', lambda: {'private_key': 'k', 'public_key': 'p'})

    assert push_manager.send_push({'endpoint': endpoint, 'keys': {}}, {'title': 'Test'}) is False


def test_send_push_contacts_only_a_known_push_service(monkeypatch):
    """A stored endpoint of any other server is a failed delivery: nothing is sent to it."""
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}
    calls = []
    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = lambda **kw: calls.append(kw)
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)

    for endpoint in ('https://push.example.com/a', 'https://192.168.1.1/a', 'http://fcm.googleapis.com/a'):
        assert push_manager.send_push({'endpoint': endpoint, 'keys': {}}, {'title': 'Hello'}) is False
    assert calls == []


def _answering(monkeypatch, error):
    """Make every delivery end with *error*."""
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}

    def webpush(**_options):
        raise error

    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = webpush
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)


@pytest.mark.parametrize(
    ('status', 'expected'),
    [(404, False), (410, False), (400, False), (403, False), (429, None), (413, None), (500, None), (503, None)],
)
def test_send_push_tells_a_dead_subscription_from_a_service_in_trouble(monkeypatch, status, expected):
    """False means that the subscription can be removed: not when the service is only unavailable."""
    from utils import push_manager

    error = RuntimeError('Push failed')
    error.response = SimpleNamespace(status_code=status)
    _answering(monkeypatch, error)

    result = push_manager.send_push({'endpoint': f'{FCM}/a', 'keys': {}}, {'title': 'Test'})
    assert result is expected


@pytest.mark.parametrize('error', [requests.Timeout('slow'), requests.ConnectionError('no network')])
def test_send_push_keeps_the_subscription_when_nothing_answers(monkeypatch, error):
    from utils import push_manager

    _answering(monkeypatch, error)
    assert push_manager.send_push({'endpoint': f'{FCM}/a', 'keys': {}}, {'title': 'Test'}) is None


def test_send_push_logs_the_push_service_and_not_the_address_of_the_browser(monkeypatch, caplog):
    from utils import push_manager

    _answering(monkeypatch, RuntimeError('Push failed'))
    push_manager.send_push({'endpoint': f'{FCM}/private-address', 'keys': {}}, {'title': 'Test'})
    assert 'Push delivery failed [google]: Push failed' in caplog.text
    assert 'private-address' not in caplog.text


class TestDeliveryRound:
    """One slow push service, or one account, does not hold the notifications of the others."""

    @pytest.fixture
    def service(self, monkeypatch):
        """A clock and a push service: ``answers`` maps a host to (result, seconds it takes)."""
        from utils import push_manager

        state = SimpleNamespace(now=100.0, asked=[], answers={})

        def send_push(subscription, _payload, ttl, urgency):
            endpoint = subscription['endpoint']
            state.asked.append(endpoint)
            result, seconds = state.answers.get(endpoint.split('/')[2], (True, 0.1))
            state.now += seconds
            return result

        monkeypatch.setattr(push_manager, 'send_push', send_push)
        monkeypatch.setattr(push_manager, 'time', SimpleNamespace(monotonic=lambda: state.now))
        return state

    @staticmethod
    def _devices(*endpoints):
        return [{'endpoint': endpoint, 'keys': {}} for endpoint in endpoints]

    def test_counts_the_devices_and_names_the_dead_ones(self, service):
        from utils.push_manager import DeliveryRound

        service.answers = {'web.push.apple.com': (False, 0.1), 'a.notify.windows.com': (None, 0.1)}
        devices = self._devices(f'{FCM}/1', 'https://web.push.apple.com/2', 'https://a.notify.windows.com/3')

        assert DeliveryRound().send('u', devices, {}, 60, 'high') == (1, ['https://web.push.apple.com/2'])

    def test_a_host_that_does_not_answer_is_contacted_once_in_the_round(self, service):
        from utils.push_manager import DeliveryRound

        service.answers = {'web.push.apple.com': (None, 10)}
        this_round = DeliveryRound()
        for account in ('a', 'b', 'c'):
            devices = self._devices(f'https://web.push.apple.com/{account}', f'{FCM}/{account}')
            assert this_round.send(account, devices, {}, 60, 'high') == (1, [])

        assert [url for url in service.asked if 'apple' in url] == ['https://web.push.apple.com/a']

    def test_a_slow_host_does_not_stop_another_host_of_the_same_vendor(self, service):
        """The address comes from the browser: a host nobody else uses must not silence the others."""
        from utils.push_manager import DeliveryRound

        service.answers = {'nothing-here.notify.windows.com': (None, 10)}
        this_round = DeliveryRound()
        this_round.send('a', self._devices('https://nothing-here.notify.windows.com/x'), {}, 60, 'high')

        assert this_round.send('b', self._devices('https://db5.notify.windows.com/x'), {}, 60, 'high') == (1, [])

    def test_an_account_has_a_limited_time_for_all_its_notifications(self, service):
        from utils.push_manager import DeliveryRound

        hosts = [f'h{number}.notify.windows.com' for number in range(10)]
        service.answers = dict.fromkeys(hosts, (None, 10))
        this_round = DeliveryRound()
        for _notification in range(5):
            this_round.send('a', self._devices(*(f'https://{host}/x' for host in hosts)), {}, 60, 'high')

        assert len(service.asked) == 2
        assert this_round.send('b', self._devices(f'{FCM}/b'), {}, 60, 'high') == (1, [])

    def test_only_the_most_recent_devices_are_contacted(self, service):
        """An older version stored any number of them."""
        from utils.push_manager import DeliveryRound
        from utils.push_subscriptions import MAX_SUBSCRIPTIONS

        endpoints = [f'{FCM}/{number}' for number in range(MAX_SUBSCRIPTIONS + 5)]
        delivered, _dead = DeliveryRound().send('a', self._devices(*endpoints), {}, 60, 'high')

        assert delivered == MAX_SUBSCRIPTIONS
        assert service.asked == endpoints[5:]


def test_send_push_limits_the_whole_exchange(monkeypatch):
    """The library sends through a session that limits the time and the size of the answer."""
    from utils import outbound, push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}
    sessions = []
    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = lambda **kw: sessions.append(kw['requests_session'])
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)

    assert push_manager.send_push({'endpoint': f'{FCM}/a', 'keys': {}}, {'title': 'Hello'}) is True
    assert isinstance(sessions[0], outbound.BriefSession)


def test_send_push_follows_no_redirect(monkeypatch):
    """The library sends through a session that fails on a redirect instead of following it."""
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}
    limits = []
    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = lambda **kw: limits.append(kw['requests_session'].max_redirects)
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)

    assert push_manager.send_push({'endpoint': 'https://web.push.apple.com/a', 'keys': {}}, {'title': 'Hello'}) is True
    assert limits == [0]


def test_send_push_serializes_payload_as_json(monkeypatch):
    from utils import push_manager

    push_manager._vapid_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}

    calls = []
    fake_pywebpush = types.ModuleType('pywebpush')
    fake_pywebpush.webpush = lambda **kw: calls.append(kw)
    monkeypatch.setitem(sys.modules, 'pywebpush', fake_pywebpush)

    payload = {'title': 'Aurora Alert', 'body': 'Kp 7.0'}
    sub = {'endpoint': 'https://fcm.googleapis.com/fcm/send/abc', 'keys': {}}
    push_manager.send_push(sub, payload)

    sent_data = json.loads(calls[0]['data'])
    assert sent_data == payload


# ---------------------------------------------------------------------------
# _pem_to_raw_b64
# ---------------------------------------------------------------------------


def test_pem_to_raw_b64_converts_key():
    """A PEM EC private key becomes its raw 32-byte scalar, base64url-encoded without padding."""
    import base64

    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    from utils import push_manager

    key = ec.generate_private_key(ec.SECP256R1())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode('utf-8')

    result = push_manager._pem_to_raw_b64(pem)

    assert '=' not in result
    raw = base64.urlsafe_b64decode(result + '=' * (-len(result) % 4))
    assert raw == key.private_numbers().private_value.to_bytes(32, 'big')


def test_pem_to_raw_b64_rejects_non_ec_key():
    """A PEM key that is not an EC key (VAPID needs P-256) is refused with a TypeError."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ed25519

    from utils import push_manager

    pem = (
        ed25519.Ed25519PrivateKey.generate()
        .private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        .decode('utf-8')
    )

    with pytest.raises(TypeError, match='EC key'):
        push_manager._pem_to_raw_b64(pem)


# ---------------------------------------------------------------------------
# _generate_keys
# ---------------------------------------------------------------------------


def test_generate_keys_returns_base64_key_pair(monkeypatch):
    """_generate_keys produces private_key and public_key."""
    from unittest.mock import MagicMock

    from utils import push_manager

    fake_vapid = MagicMock()
    fake_vapid.private_key.private_numbers.return_value.private_value = int.from_bytes(b'\x01' * 32, 'big')
    fake_pub_bytes = b'\x04' + b'\x02' * 64  # uncompressed point: 65 bytes
    fake_vapid.public_key.public_bytes.return_value = fake_pub_bytes

    fake_vapid_cls = MagicMock(return_value=fake_vapid)
    fake_vapid_module = types.ModuleType('py_vapid')
    fake_vapid_module.Vapid = fake_vapid_cls

    fake_encoding = MagicMock()
    fake_public_format = MagicMock()
    fake_serialization_mod = types.ModuleType('cryptography.hazmat.primitives.serialization')
    fake_serialization_mod.Encoding = fake_encoding
    fake_serialization_mod.PublicFormat = fake_public_format

    monkeypatch.setitem(sys.modules, 'py_vapid', fake_vapid_module)
    monkeypatch.setitem(sys.modules, 'cryptography.hazmat.primitives.serialization', fake_serialization_mod)

    keys = push_manager._generate_keys()

    assert 'private_key' in keys
    assert 'public_key' in keys
    assert isinstance(keys['private_key'], str)
    assert isinstance(keys['public_key'], str)


# ---------------------------------------------------------------------------
# load_or_generate_vapid_keys - additional branches
# ---------------------------------------------------------------------------


def test_load_warns_when_vapid_contact_email_empty(monkeypatch):
    """empty vapid_contact_email → warning emitted once."""
    from utils import app_settings, push_manager

    push_manager._VAPID_CONTACT_WARNING_EMITTED = False
    monkeypatch.setattr(
        app_settings,
        'get_app_settings',
        lambda: {'vapid_contact_email': '', 'trust_proxy_headers': False, 'session_cookie_secure': False},
    )

    fake_keys = {'private_key': 'P', 'public_key': 'K'}
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: fake_keys)

    warnings_logged = []
    monkeypatch.setattr(push_manager.logger, 'warning', lambda msg, *a, **kw: warnings_logged.append(msg))

    push_manager.load_or_generate_vapid_keys()

    assert push_manager._VAPID_CONTACT_WARNING_EMITTED is True
    assert any('VAPID contact email' in w for w in warnings_logged)
    push_manager._VAPID_CONTACT_WARNING_EMITTED = False


def test_load_migrates_pem_private_key_to_raw_b64(monkeypatch):
    """A PEM private key in storage gets migrated to raw base64url."""
    from utils import push_manager

    pem_keys = {
        'private_key': '-----BEGIN EC PRIVATE KEY-----\nDUMMY\n-----END EC PRIVATE KEY-----',
        'public_key': 'BASE64_PUBLIC',
    }
    settings_store.put_setting('vapid', pem_keys)
    monkeypatch.setattr(push_manager, '_pem_to_raw_b64', lambda pem: 'CONVERTED_RAW_B64')

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys['private_key'] == 'CONVERTED_RAW_B64'
    assert settings_store.get_setting('vapid')['private_key'] == 'CONVERTED_RAW_B64'


def test_unconvertible_pem_key_is_replaced(monkeypatch):
    """A PEM key that cannot be converted is replaced by a fresh pair, stored."""
    from utils import push_manager

    settings_store.put_setting('vapid', {'private_key': '-----BROKEN-----', 'public_key': 'PUB'})

    def _fail(_pem):
        raise ValueError('bad pem')

    fresh = {'private_key': 'FRESH', 'public_key': 'FRESH_PUB'}
    monkeypatch.setattr(push_manager, '_pem_to_raw_b64', _fail)
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: fresh)

    assert push_manager.load_or_generate_vapid_keys() == fresh
    assert settings_store.get_setting('vapid') == fresh


def test_storage_error_logs_and_returns_keys(monkeypatch):
    """A database failure → error logged, a usable key pair still returned."""
    from utils import push_manager

    fake_keys = {'private_key': 'PRIV', 'public_key': 'PUB'}
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: fake_keys)

    def _boom(_key, _mutate):
        raise OSError('read-only filesystem')

    monkeypatch.setattr(settings_store, 'modify_setting', _boom)
    errors_logged = []
    monkeypatch.setattr(push_manager.logger, 'error', lambda msg, *a, **kw: errors_logged.append(msg))

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys == fake_keys
    assert errors_logged


def test_worker_adopts_keys_another_worker_already_generated(monkeypatch):
    """A worker whose in-memory cache is empty must load, not regenerate, keys another worker stored."""
    from utils import push_manager

    delete_setting('vapid')
    monkeypatch.setattr(push_manager, '_vapid_keys', {})
    first = {'private_key': 'FIRST_PRIV', 'public_key': 'FIRST_PUB'}
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: first)
    push_manager.load_or_generate_vapid_keys()

    monkeypatch.setattr(push_manager, '_vapid_keys', {})  # the other worker's empty cache
    monkeypatch.setattr(push_manager, '_generate_keys', lambda: {'private_key': 'OTHER', 'public_key': 'OTHER'})

    assert push_manager.load_or_generate_vapid_keys() == first


def test_vapid_contact_email_configured_skips_warning(monkeypatch):
    """VAPID contact email IS set → skip the warning block."""
    from utils import app_settings, push_manager

    push_manager._VAPID_CONTACT_WARNING_EMITTED = False

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'admin@example.com'})

    settings_store.put_setting('vapid', {'private_key': 'PRIV', 'public_key': 'PUB'})

    keys = push_manager.load_or_generate_vapid_keys()

    assert keys.get('private_key') == 'PRIV'
    assert not push_manager._VAPID_CONTACT_WARNING_EMITTED


# ---------------------------------------------------------------------------
# get_vapid_claims_email - branch where email already starts with mailto:/https://
# ---------------------------------------------------------------------------


def test_get_vapid_claims_email_already_has_mailto_prefix(monkeypatch):
    """Email already prefixed with 'mailto:' is returned unchanged."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'mailto:admin@example.com'})
    result = push_manager.get_vapid_claims_email()
    assert result == 'mailto:admin@example.com'


def test_get_vapid_claims_email_already_has_https_prefix(monkeypatch):
    """Email starting with 'https://' is returned unchanged (URL contact form)."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(
        app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'https://example.com/contact'}
    )
    result = push_manager.get_vapid_claims_email()
    assert result == 'https://example.com/contact'


def test_get_vapid_claims_email_plain_address_gets_mailto_prefix(monkeypatch):
    """Plain email address is prefixed with 'mailto:'."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'user@example.com'})
    result = push_manager.get_vapid_claims_email()
    assert result == 'mailto:user@example.com'


def test_get_vapid_claims_email_empty_returns_default(monkeypatch):
    """Empty contact email falls back to the default mailto:admin@localhost."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': ''})
    result = push_manager.get_vapid_claims_email()
    assert result == 'mailto:admin@localhost'


# ---------------------------------------------------------------------------
# get_vapid_contact_status
# ---------------------------------------------------------------------------


def test_get_vapid_contact_status_not_set(monkeypatch):
    """Empty contact email reports not_set."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': ''})
    result = push_manager.get_vapid_contact_status()
    assert result == {'ok': False, 'reason': 'not_set'}


def test_get_vapid_contact_status_localhost_domain(monkeypatch):
    """localhost domain is rejected as invalid."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'admin@localhost'})
    result = push_manager.get_vapid_contact_status()
    assert result['ok'] is False
    assert result['reason'] == 'invalid_domain'


def test_get_vapid_contact_status_example_domain(monkeypatch):
    """example.com domain is rejected as invalid."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'admin@example.com'})
    result = push_manager.get_vapid_contact_status()
    assert result['ok'] is False
    assert result['reason'] == 'invalid_domain'


def test_get_vapid_contact_status_valid_email(monkeypatch):
    """Valid production email domain returns ok=True."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'admin@mysite.com'})
    result = push_manager.get_vapid_contact_status()
    assert result == {'ok': True}


def test_get_vapid_contact_status_mailto_prefixed_valid(monkeypatch):
    """get_vapid_contact_status strips 'mailto:' prefix before checking domain."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'mailto:admin@mysite.com'})
    result = push_manager.get_vapid_contact_status()
    assert result == {'ok': True}


def test_get_vapid_contact_status_subdomain_of_bad(monkeypatch):
    """Domain ending with .local is treated as invalid."""
    from utils import app_settings, push_manager

    monkeypatch.setattr(app_settings, 'get_app_settings', lambda: {'vapid_contact_email': 'admin@server.local'})
    result = push_manager.get_vapid_contact_status()
    assert result['ok'] is False
