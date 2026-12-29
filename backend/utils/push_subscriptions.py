"""Shape of the Web Push subscriptions kept on an account (``User.push_subscriptions``).

A subscription is what the browser's ``PushSubscription.toJSON()`` gives: an https endpoint
and two base64url keys. The endpoint is chosen by the browser among the servers of its vendor,
the push services listed here. ``parse_subscription`` checks one sent by a browser before it is
stored; ``stored_subscriptions`` reads back a stored list, whatever an older version left in it.

A browser shows what is sent to its subscription without knowing who is signed in there. Each one is
therefore kept with the session it was registered from (``session_id``), and goes away with it.
"""

import re
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from utils.outbound import read_address

# Real endpoints are a few hundred characters long and the keys less than a hundred.
MAX_ENDPOINT_LENGTH = 2048
MAX_KEY_LENGTH = 256

# Devices of one account that receive notifications: the most recent ones. A browser that signs up
# again, after its data was cleared for example, is a new device.
MAX_SUBSCRIPTIONS = 10

# The push service of each browser vendor, with the hosts of its endpoints (sub-domains included).
# Google also serves the other Chromium browsers (Brave, Opera, Samsung Internet, Vivaldi...).
PUSH_SERVICES: dict[str, tuple[str, ...]] = {
    'apple': ('push.apple.com',),
    # jmt17 is the second server built in Chromium, android.googleapis.com the one before FCM
    'google': ('fcm.googleapis.com', 'android.googleapis.com', 'jmt17.google.com'),
    'microsoft': ('notify.windows.com',),
    'mozilla': ('push.services.mozilla.com',),
}

_KEY_NAMES = ('p256dh', 'auth')
_PRINTABLE_ASCII_RE = re.compile(r'[\x21-\x7e]+')
_KEY_RE = re.compile(r'[A-Za-z0-9_+/=-]+')


def push_service(endpoint: Any) -> str | None:
    """The push service (a key of ``PUSH_SERVICES``) an endpoint belongs to, or None.

    Only these endpoints are stored and sent to.
    """
    if not _is_endpoint(endpoint):
        return None
    address = read_address(endpoint)
    if address is None or (address.scheme, address.port) != ('https', 443):
        return None
    for service, domains in PUSH_SERVICES.items():
        if any(address.host == domain or address.host.endswith(f'.{domain}') for domain in domains):
            return service
    return None


def _is_endpoint(value: Any) -> bool:
    """True for the shape of an endpoint: an https URL in plain ASCII, of a sane length."""
    if not isinstance(value, str) or len(value) > MAX_ENDPOINT_LENGTH or not _PRINTABLE_ASCII_RE.fullmatch(value):
        return False
    try:
        url = urlparse(value)
        return url.scheme == 'https' and bool(url.hostname)
    except ValueError:
        return False


def _valid_keys(value: Any) -> dict[str, str]:
    """The usable encryption keys of a subscription; anything else is left out."""
    if not isinstance(value, dict):
        return {}
    return {
        name: value[name]
        for name in _KEY_NAMES
        if isinstance(value.get(name), str) and len(value[name]) <= MAX_KEY_LENGTH and _KEY_RE.fullmatch(value[name])
    }


def parse_subscription(value: Any) -> dict[str, Any] | None:
    """The ``{endpoint, keys}`` to store for a subscription sent by a browser, or None when it is malformed."""
    if not isinstance(value, dict) or push_service(value.get('endpoint')) is None:
        return None
    keys = _valid_keys(value.get('keys'))
    if len(keys) != len(_KEY_NAMES):
        return None
    return {'endpoint': value['endpoint'], 'keys': keys}


def with_subscription(
    subscriptions: list[dict[str, Any]], added: dict[str, Any], session_id: str
) -> list[dict[str, Any]]:
    """``subscriptions`` plus the one of the browser signed in with ``session_id``, as the most recent.

    A browser has one session and one subscription: an earlier one of the same session is replaced.
    """
    others: list[dict[str, Any]] = []
    created_at = datetime.now().isoformat()
    for known in subscriptions:
        if known.get('endpoint') == added['endpoint']:
            created_at = known.get('created_at', created_at)
        elif known.get('session_id') != session_id:
            others.append(known)
    return [*others, {**added, 'created_at': created_at, 'session_id': session_id}][-MAX_SUBSCRIPTIONS:]


def without_session(subscriptions: list[dict[str, Any]], session_id: str) -> list[dict[str, Any]]:
    """``subscriptions`` less the one registered from a session."""
    return [known for known in subscriptions if known.get('session_id') != session_id]


def without_endpoint(subscriptions: list[dict[str, Any]], endpoint: str) -> list[dict[str, Any]]:
    """``subscriptions`` less the one of an endpoint."""
    return [known for known in subscriptions if known.get('endpoint') != endpoint]


def stored_subscriptions(value: Any) -> list[dict[str, Any]]:
    """The usable subscriptions of a stored list; an entry without a valid endpoint is left out."""
    if not isinstance(value, list):
        return []
    subscriptions: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict) or not _is_endpoint(entry.get('endpoint')):
            continue
        subscription: dict[str, Any] = {'endpoint': entry['endpoint'], 'keys': _valid_keys(entry.get('keys'))}
        for name in ('created_at', 'session_id'):
            if isinstance(entry.get(name), str):
                subscription[name] = entry[name]
        subscriptions.append(subscription)
    return subscriptions
