"""Whose ``X-Forwarded-*`` headers are believed: those of the reverse proxy in front of this host.

The headers replace the address of the visitor, which the trusted networks and the sign-in limits
rely on, and anybody who reaches the port can send them. ``ProxyHeadersMiddleware`` applies them
only to the requests that come from the addresses the administrator gave (App settings ->
Configuration -> Reverse proxy). Any other request keeps the address it really came from.

Without an address, every request is believed, as before the setting existed: the port must then be
reachable by the proxy only (docs/6.REVERSE_PROXY.md, step 3).
"""

import ipaddress
import time
from collections.abc import Callable, Iterable
from typing import Any

from werkzeug.middleware.proxy_fix import ProxyFix

from utils.logging_config import get_logger
from utils.security_settings import client_ip_is_trusted

logger = get_logger(__name__)

MAX_PROXY_ADDRESSES = 20

# A proxy missing from the list sends every request of every visitor
_WARNING_INTERVAL_SECONDS = 600

_PEER_KEY = 'myastroboard.proxy_peer'


def _plain_address(value: str | None) -> str | None:
    """An address as an administrator writes it (IPv4-mapped IPv6 unwrapped), or None when it is not one.

    gunicorn listens on [::]:5000, where an IPv4 proxy shows up as ``::ffff:172.18.0.2``.
    """
    try:
        address = ipaddress.ip_address((value or '').strip())
    except ValueError:
        return None
    return str(getattr(address, 'ipv4_mapped', None) or address)


def _normalized(value: Any) -> str | None:
    """One address or CIDR network in its canonical form, or None when it is neither."""
    if not isinstance(value, str):
        return None
    address = _plain_address(value)
    if address is not None:
        return address
    try:
        return str(ipaddress.ip_network(value.strip(), strict=False))
    except ValueError:
        return None


def normalize_proxy_addresses(values: Any) -> list[str] | None:
    """The submitted addresses and networks, without duplicates; None when one of them is not valid."""
    if not isinstance(values, list) or len(values) > MAX_PROXY_ADDRESSES:
        return None
    addresses: list[str] = []
    for value in values:
        address = _normalized(value)
        if address is None:
            return None
        if address not in addresses:
            addresses.append(address)
    return addresses


class ProxyHeadersMiddleware:
    """WSGI middleware applying ``X-Forwarded-*`` to the requests of the proxy (see module docstring)."""

    def __init__(self, wsgi_app: Callable[..., Iterable[bytes]], addresses: Any):
        self.wsgi_app = wsgi_app
        self.forwarded_app = ProxyFix(wsgi_app, x_for=1, x_proto=1, x_host=1, x_port=1, x_prefix=1)
        # Any other value than an empty list limits who is believed, also when no address of it is readable
        self.from_anywhere = addresses == []
        stored = addresses if isinstance(addresses, list) else []
        self.addresses = [address for address in map(_normalized, stored) if address is not None]
        self._next_warning = 0.0

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        peer = environ.get('REMOTE_ADDR')
        environ[_PEER_KEY] = peer
        if self.from_anywhere or client_ip_is_trusted(peer, self.addresses):
            return self.forwarded_app(environ, start_response)
        if 'HTTP_X_FORWARDED_FOR' in environ:
            self._warn(peer)
        return self.wsgi_app(environ, start_response)

    def _warn(self, peer: str | None) -> None:
        now = time.monotonic()
        if now < self._next_warning:
            return
        self._next_warning = now + _WARNING_INTERVAL_SECONDS
        logger.warning(
            f"Ignoring the X-Forwarded-* headers sent by {_plain_address(peer)}: not an address of the reverse "
            "proxy (App settings -> Configuration -> Reverse proxy)"
        )


def forwarding_peer(environ: dict[str, Any]) -> str | None:
    """The address that handed this request over with ``X-Forwarded-For``, or None when it came directly.

    Through the Home Assistant panel the headers are consumed before, and there is nothing to configure.
    """
    if not environ.get('HTTP_X_FORWARDED_FOR'):
        return None
    return _plain_address(environ.get(_PEER_KEY) or environ.get('REMOTE_ADDR'))
