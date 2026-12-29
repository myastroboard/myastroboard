"""
VAPID key management and Web Push delivery.

Keys are generated once on first startup and persisted in the database (``settings``
table, key ``vapid``).
Storage format:
  private_key - raw base64url-encoded 32-byte EC scalar (what py_vapid.from_string expects)
  public_key  - URL-safe base64url of the uncompressed EC point (65 bytes, no padding)
                sent to the browser as applicationServerKey
"""

import base64
import json
import time
from collections.abc import Sequence
from typing import Any
from urllib.parse import urlparse

import requests

from db import settings_store
from utils import outbound
from utils.logging_config import get_logger
from utils.push_subscriptions import MAX_SUBSCRIPTIONS, push_service

logger = get_logger(__name__)

VAPID_KEY = 'vapid'

# A push service answers within a second, with a few hundred bytes.
_WAIT_SECONDS = 10
_EXCHANGE_SECONDS = 15
_ANSWER_MAX_BYTES = 16 * 1024
# A failed delivery that took this long: the host is not contacted again in the same round
_SLOW_SECONDS = 5.0
# Time an account may take in a round, all its notifications and devices together
_ACCOUNT_SECONDS = 20.0
# Answers that say "not now", and nothing about the subscription
_RETRY_STATUSES = frozenset({408, 413, 429})

_VAPID_CONTACT_WARNING_EMITTED = False


def get_vapid_claims_email() -> str:
    """Return the VAPID contact URI, reading from persistent app settings."""
    from utils.app_settings import get_app_settings

    raw = get_app_settings().get('vapid_contact_email', '').strip()
    if not raw:
        return 'mailto:admin@localhost'
    return raw if raw.startswith(('mailto:', 'https://')) else f'mailto:{raw}'


_vapid_keys: dict[str, Any] = {}


def _pem_to_raw_b64(pem_str: str) -> str:
    """Convert a PEM private key (PKCS#8 or SEC1) to raw base64url scalar.

    py_vapid 1.9.4's from_string() expects the raw 32-byte EC private scalar
    encoded as base64url - it does NOT parse PEM.
    """
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    key = load_pem_private_key(pem_str.encode('utf-8'), password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise TypeError(f'VAPID private key must be an EC key, not {type(key).__name__}')
    raw_bytes = key.private_numbers().private_value.to_bytes(32, 'big')
    return base64.urlsafe_b64encode(raw_bytes).rstrip(b'=').decode('utf-8')


def _generate_keys() -> dict[str, Any]:
    """Generate a new VAPID EC key pair using py_vapid (bundled with pywebpush)."""
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from py_vapid import Vapid

    vapid = Vapid()
    vapid.generate_keys()
    assert vapid.public_key is not None, "generate_keys() must populate public_key"

    # Store the raw 32-byte scalar as base64url - the only format py_vapid.from_string accepts.
    raw_bytes = vapid.private_key.private_numbers().private_value.to_bytes(32, 'big')
    private_key_b64 = base64.urlsafe_b64encode(raw_bytes).rstrip(b'=').decode('utf-8')

    pub_bytes = vapid.public_key.public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
    public_key_b64 = base64.urlsafe_b64encode(pub_bytes).rstrip(b'=').decode('utf-8')

    return {'private_key': private_key_b64, 'public_key': public_key_b64}


def load_or_generate_vapid_keys() -> dict[str, Any]:
    """Return VAPID key dict, generating and persisting on first call."""
    global _vapid_keys, _VAPID_CONTACT_WARNING_EMITTED
    if not _VAPID_CONTACT_WARNING_EMITTED:
        from utils.app_settings import get_app_settings

        if not get_app_settings().get('vapid_contact_email', '').strip():
            _VAPID_CONTACT_WARNING_EMITTED = True
            logger.warning(
                "VAPID contact email is not configured. Push notifications may be rejected by push services. "
                "Set it in App settings -> Configuration -> Notifications."
            )
    _ = _VAPID_CONTACT_WARNING_EMITTED

    if _vapid_keys.get('private_key'):
        return _vapid_keys

    # Every gunicorn worker runs this at startup. Loading and first-time generation
    # happen in one write transaction so all workers end up with the same key pair: a
    # worker holding a different pair in memory would hand browsers a public key that the
    # push sender's private key cannot match.
    def _load_or_create(stored: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        if isinstance(stored, dict) and stored.get('private_key') and stored.get('public_key'):
            keys = dict(stored)
            # Migrate PEM format (old storage) to raw base64url scalar.
            if '-----' in keys['private_key']:
                try:
                    keys['private_key'] = _pem_to_raw_b64(keys['private_key'])
                    logger.info("VAPID private key migrated from PEM to raw base64url format")
                    return keys, keys
                except Exception as e:
                    logger.warning(f"Failed to load VAPID keys, regenerating: {e}")
                    keys = _generate_keys()
                    return keys, keys
            logger.debug("VAPID keys loaded from the database")
            return None, keys
        logger.info("Generating new VAPID key pair")
        keys = _generate_keys()
        return keys, keys

    try:
        keys = settings_store.modify_setting(VAPID_KEY, _load_or_create)
    except Exception as e:
        logger.error(f"Failed to load or persist VAPID keys: {e}")
        keys = _generate_keys()

    _vapid_keys = keys
    return _vapid_keys


def get_vapid_public_key() -> str:
    return load_or_generate_vapid_keys()['public_key']


def get_vapid_contact_status() -> dict[str, Any]:
    """Return whether the VAPID contact email is properly configured for push delivery."""
    from utils.app_settings import get_app_settings

    raw = get_app_settings().get('vapid_contact_email', '').strip()
    if not raw:
        return {'ok': False, 'reason': 'not_set'}
    email = raw.removeprefix('mailto:')
    domain = email.split('@')[-1].lower() if '@' in email else email.lower()
    _bad_domains = {'.local', 'localhost', 'example.com', 'example.org', 'example.net'}
    if any(domain == d or domain.endswith(d) for d in _bad_domains):
        return {'ok': False, 'reason': 'invalid_domain', 'domain': domain}
    return {'ok': True}


def send_push(
    subscription_info: dict[str, Any], payload: dict[str, Any], ttl: int = 0, urgency: str = 'normal'
) -> bool | None:
    """
    Send a single Web Push notification.

    subscription_info: {"endpoint": "...", "keys": {"p256dh": "...", "auth": "..."}}
    ttl:     seconds the push service keeps the message if the device is offline.
             0 = discard immediately; pass the event countdown for time-sensitive alerts.
    urgency: RFC 8030 delivery priority. 'normal' (default) respects device power
             optimisation and never bypasses silent/DND mode. Use 'high' only for
             very short time windows (N3 ISS transit, N7 aurora).
    Returns True on success, False when the subscription is of no use any more (expired, blocked,
    malformed), None when the message did not go through this time (service down or slow, no network).
    """
    try:
        from pywebpush import webpush

        endpoint = subscription_info.get('endpoint', '')
        service = push_service(endpoint)
        if service is None:
            logger.warning("Push not sent: the endpoint of the subscription is not one of a known push service")
            return False

        keys = load_or_generate_vapid_keys()
        parsed = urlparse(endpoint)
        aud = f"{parsed.scheme}://{parsed.netloc}"

        logger.debug(f"Sending push to {service} | trigger={payload.get('tag', '?')} ttl={ttl}s urgency={urgency}")

        with outbound.BriefSession(seconds=_EXCHANGE_SECONDS, max_bytes=_ANSWER_MAX_BYTES) as session:
            webpush(
                subscription_info=subscription_info,
                data=json.dumps(payload, ensure_ascii=False),
                vapid_private_key=keys['private_key'],
                vapid_claims={
                    'sub': get_vapid_claims_email(),
                    'aud': aud,
                },
                ttl=ttl,
                timeout=_WAIT_SECONDS,
                headers={'urgency': urgency},
                requests_session=session,
            )
        logger.debug(f"Push delivered OK to {service}")
        return True

    except Exception as e:
        # The service and not the endpoint, which is the private address of a browser
        logger.warning(f"Push delivery failed [{push_service(subscription_info.get('endpoint'))}]: {e}")
        return None if _may_work_later(e) else False


def _may_work_later(error: Exception) -> bool:
    """Whether a failed message says nothing against the subscription itself."""
    if isinstance(error, requests.RequestException):
        return True  # no answer
    status = getattr(getattr(error, 'response', None), 'status_code', None)
    return isinstance(status, int) and (status < 400 or status >= 500 or status in _RETRY_STATUSES)


class DeliveryRound:
    """The notifications sent for one reason: a cycle of the scheduler, or a test asked by a user.

    They are sent one after the other, so a service that does not answer must not hold the round: its
    host is left out once it made the server wait, and an account has a limited time in all.
    """

    def __init__(self) -> None:
        self._slow_hosts: set[str] = set()
        self._spent: dict[str, float] = {}  # seconds, by account id

    def send(
        self, account_id: str, subscriptions: Sequence[dict[str, Any]], payload: dict[str, Any], ttl: int, urgency: str
    ) -> tuple[int, list[str]]:
        """
        Send one notification to the devices of an account.

        Returns how many devices got it, and the endpoints that are of no use any more.
        """
        delivered = 0
        dead: list[str] = []
        for subscription in subscriptions[-MAX_SUBSCRIPTIONS:]:
            if self._spent.get(account_id, 0) >= _ACCOUNT_SECONDS:
                logger.warning('Push services too slow: the other devices of this account are left out this time')
                break
            endpoint = subscription.get('endpoint', '')
            host = urlparse(endpoint).netloc if push_service(endpoint) else ''
            if host in self._slow_hosts:
                continue
            started = time.monotonic()
            result = send_push(
                {'endpoint': endpoint, 'keys': subscription.get('keys', {})}, payload, ttl=ttl, urgency=urgency
            )
            took = time.monotonic() - started
            self._spent[account_id] = self._spent.get(account_id, 0) + took
            if result:
                delivered += 1
            elif result is not None:
                dead.append(endpoint)
            elif host and took >= _SLOW_SECONDS:
                self._slow_hosts.add(host)
        return delivered, dead
