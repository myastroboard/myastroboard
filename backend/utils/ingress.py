"""Home Assistant Ingress support: serve the app under the per-install ingress prefix.

Under HA Ingress the browser talks to ``https://<ha>/api/hassio_ingress/<token>/...``;
the Supervisor strips that prefix, forwards the request from its own address and says
where it came from in ``X-Ingress-Path`` / ``X-Forwarded-*``. ``IngressMiddleware``
turns that into a normal sub-path deployment (``SCRIPT_NAME`` = the prefix, real client
IP in ``REMOTE_ADDR``), so ``url_for``, redirects, ``request.script_root`` and every
``request.remote_addr``-keyed throttle keep working unchanged.

Trust model: the headers are honored only when the flag ``MYASTROBOARD_HA_INGRESS`` is
set (the HA app sets it, plain Docker installs never do) **and** the TCP peer is the
Supervisor. On the directly published port anyone could send ``X-Ingress-Path``, so a
request from any other address gets the ingress headers stripped and nothing else.
"""

import ipaddress
import os
import re
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from flask import Flask, has_request_context, request
from flask.sessions import SecureCookieSessionInterface, SessionMixin

from utils import app_settings, request_origin, security_settings
from utils.logging_config import get_logger

logger = get_logger(__name__)

INGRESS_ENV_FLAG = 'MYASTROBOARD_HA_INGRESS'
# Overrides the trusted proxy address, for local testing behind a hand-made proxy only
INGRESS_PROXY_ENV = 'MYASTROBOARD_HA_INGRESS_PROXY_IP'
SUPERVISOR_IP = '172.30.32.2'
# The "hassio" Docker network: HA core (172.30.32.1), the Supervisor and the proxies installed as
# HA apps append their own hop to X-Forwarded-For, so these addresses are never the real client.
HASSIO_NETWORKS = (ipaddress.ip_network('172.30.32.0/23'), ipaddress.ip_network('fd0c:ac1e:2100::/48'))

# Name of the session cookie under a sub-path (ingress, or a reverse proxy): the other apps served
# there share the host, and Flask's default "session" would collide with any Flask-based one.
PREFIXED_SESSION_COOKIE_NAME = 'myastroboard_session'

# A URL path made of safe characters only, without "." or ".." steps: it ends up in HTML, JS,
# redirects and a cookie Path
_PREFIX_RE = re.compile(r'(/(?!\.{1,2}(?:/|$))[A-Za-z0-9._~-]+)+')

# What the middleware leaves for the application: where an ingress request came through
_ROUTE_KEY = 'myastroboard.ingress_route'
_UNREADABLE_HOP = 'unknown'

_FORWARDED_KEYS = (
    'HTTP_X_FORWARDED_FOR',
    'HTTP_X_FORWARDED_PROTO',
    'HTTP_X_FORWARDED_HOST',
    'HTTP_X_FORWARDED_PORT',
    'HTTP_X_FORWARDED_PREFIX',
)


def ingress_enabled() -> bool:
    """True when this install runs as a Home Assistant app with ingress turned on."""
    return os.environ.get(INGRESS_ENV_FLAG, '').strip().lower() in ('1', 'true', 'yes', 'on')


def trusted_proxy_ip() -> str:
    """Address the ingress requests must come from (the Supervisor unless overridden)."""
    return os.environ.get(INGRESS_PROXY_ENV, '').strip() or SUPERVISOR_IP


def _clean_prefix(raw: str) -> str | None:
    """Validated sub-path without trailing slash, or None when unusable."""
    prefix = raw.strip().rstrip('/')
    return prefix if _PREFIX_RE.fullmatch(prefix) else None


def _parse_ip(value: str | None) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Parsed address, with IPv4-mapped IPv6 unwrapped, or None when not an address.

    gunicorn listens on [::]:5000 (dual stack), so an IPv4 peer such as the Supervisor shows
    up in REMOTE_ADDR as ``::ffff:172.30.32.2``: compare the IPv4 address it stands for.
    """
    try:
        address = ipaddress.ip_address((value or '').strip())
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        return address.ipv4_mapped
    return address


def _client_route(forwarded_for: str) -> tuple[str, ...]:
    """The X-Forwarded-For hops outside the hassio network, the one closest to Home Assistant last.

    A hop that is not an address is kept as ``unknown``: nothing is known about that part of the way.
    """
    route: list[str] = []
    for hop in forwarded_for.split(','):
        if not hop.strip():
            continue
        address = _parse_ip(hop)
        if address is None:
            route.append(_UNREADABLE_HOP)
        elif not any(address in network for network in HASSIO_NETWORKS):
            route.append(str(address))
    return tuple(route)


def _client_ip(route: tuple[str, ...]) -> str | None:
    """The client address of an ingress request: the last readable hop of its route.

    Last, not first: everything left of the hop HA core appended itself comes from the browser (or
    whatever proxy sits in front of HA) and could be spoofed. It can therefore be that proxy, which
    several people share: ``from_trusted_network`` looks at the whole route.
    """
    return next((hop for hop in reversed(route) if hop != _UNREADABLE_HOP), None)


class IngressMiddleware:
    """WSGI middleware applying the HA ingress prefix and client address (see module docstring)."""

    def __init__(self, wsgi_app: Callable[..., Iterable[bytes]], proxy_ip: str | None = None):
        self.wsgi_app = wsgi_app
        self.proxy_ip = _parse_ip(proxy_ip or trusted_proxy_ip())

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        raw_prefix = environ.pop('HTTP_X_INGRESS_PATH', None)
        if raw_prefix is None:
            return self.wsgi_app(environ, start_response)

        peer = _parse_ip(environ.get('REMOTE_ADDR'))
        if peer is None or peer != self.proxy_ip:
            logger.warning(f"Ignoring X-Ingress-Path from untrusted address {environ.get('REMOTE_ADDR')!r}")
            return self.wsgi_app(environ, start_response)

        prefix = _clean_prefix(raw_prefix)
        if prefix is None:
            # Value not logged: it carries the per-install ingress token
            logger.warning("Ignoring malformed X-Ingress-Path header")
            return self.wsgi_app(environ, start_response)

        environ['SCRIPT_NAME'] = prefix
        path = environ.get('PATH_INFO', '')
        if path.startswith(prefix + '/') or path == prefix:
            # Tolerate a proxy that forwards the prefix instead of stripping it
            environ['PATH_INFO'] = path[len(prefix) :]

        route = _client_route(environ.get('HTTP_X_FORWARDED_FOR', ''))
        environ[_ROUTE_KEY] = route
        client = _client_ip(route)
        if client:
            environ['REMOTE_ADDR'] = client
        proto = environ.get('HTTP_X_FORWARDED_PROTO', '').split(',')[0].strip().lower()
        if proto in ('http', 'https'):
            environ['wsgi.url_scheme'] = proto
        host = environ.get('HTTP_X_FORWARDED_HOST', '').split(',')[0].strip()
        if host:
            environ['HTTP_HOST'] = host

        # Consumed here: ProxyHeadersMiddleware further in (trust_proxy_headers) must not re-apply them
        # and replace the client address with the HA core hop.
        for key in _FORWARDED_KEYS:
            environ.pop(key, None)
        environ['myastroboard.ingress'] = True
        return self.wsgi_app(environ, start_response)


class SubPathMiddleware:
    """WSGI middleware that keeps the sub-path (``SCRIPT_NAME``) only when it is a plain path.

    A reverse proxy announces it in ``X-Forwarded-Prefix``, and one that does not set the header
    itself passes on what the client sent. The app builds the address of its scripts and redirects
    from it, so anything else than a plain path is dropped: the app then answers as at the root.
    """

    def __init__(self, wsgi_app: Callable[..., Iterable[bytes]]):
        self.wsgi_app = wsgi_app

    def __call__(self, environ: dict[str, Any], start_response: Callable[..., Any]) -> Iterable[bytes]:
        raw = environ.get('SCRIPT_NAME', '')
        if raw:
            prefix = _clean_prefix(raw)
            if prefix is None and raw.strip('/ '):
                logger.warning('Ignoring a malformed sub-path (X-Forwarded-Prefix header)')
            environ['SCRIPT_NAME'] = prefix or ''
        return self.wsgi_app(environ, start_response)


def is_ingress_request() -> bool:
    """True when the current request came through HA ingress."""
    return bool(request.environ.get('myastroboard.ingress'))


def from_trusted_network(settings: dict[str, Any] | None = None) -> bool:
    """True when the current request comes from a trusted network, as far as can be known.

    Under ingress, the address closest to Home Assistant may be the one of a proxy or a tunnel in
    front of it. Every address of the way has then to be trusted, and loopback never is: no browser
    runs on the Home Assistant machine, but remote access does arrive from there.
    """
    if not is_ingress_request():
        return security_settings.is_client_ip_trusted(request.remote_addr, settings)
    route: tuple[str, ...] = request.environ.get(_ROUTE_KEY, ())
    return bool(route) and all(
        hop != _UNREADABLE_HOP
        and not ipaddress.ip_address(hop).is_loopback
        and security_settings.is_client_ip_trusted(hop, settings)
        for hop in route
    )


def client_description() -> str:
    """The client address for the log, with what precedes it when Home Assistant is behind a proxy."""
    if not is_ingress_request():
        return repr(request.remote_addr)
    before = request.environ.get(_ROUTE_KEY, ())[:-1]
    forwarded = f", forwarded for {', '.join(before[-3:])}" if before else ''
    return f'{request.remote_addr!r} (through Home Assistant{forwarded})'


_LOOPBACK_HOSTS = {'localhost', '127.0.0.1', '::1'}


def browser_keeps_secure_cookies() -> bool:
    """True when the browser will accept a ``Secure`` cookie from the current request.

    That is HTTPS, or a loopback address, which browsers treat as secure even over plain HTTP.
    Behind an HTTPS proxy whose headers are not trusted the app itself only sees plain HTTP, but the
    browser sends ``Sec-Fetch-Site`` to HTTPS and loopback addresses only, so its presence is enough.
    """
    if request_origin.browser_scheme() == 'https' or 'Sec-Fetch-Site' in request.headers:
        return True
    try:
        host = urlsplit(f'//{request.host}').hostname or ''  # lower-cased, port and IPv6 brackets removed
    except ValueError:  # a malformed Host header is not a secure context
        return False
    return host in _LOOPBACK_HOSTS or host.endswith('.localhost')


class IngressAwareSessionInterface(SecureCookieSessionInterface):
    """Session cookie scoped to the sub-path, with its own name, when the app is served under one
    (Home Assistant ingress, or a reverse proxy).

    At the root of a host Flask's defaults apply, so existing sessions survive the upgrade.
    """

    def get_cookie_secure(self, app: Flask) -> bool:
        """The HTTPS-only setting, on the pages where the browser can keep such a cookie.

        A browser drops a ``Secure`` cookie sent from a plain-HTTP page, so the setting would
        only lock the user out there (an instance reached over HTTPS through its public name
        and over http://<lan address> at home): the page reloads forever, never signed in.
        The cookie sent over HTTPS keeps the flag, and never travels over plain HTTP.

        Read from the saved settings on every answer, not from ``app.config``: with several worker
        processes, a change made through one of them applies in all.
        """
        secure = bool(app_settings.get_app_settings().get('session_cookie_secure'))
        if secure and has_request_context():
            return browser_keeps_secure_cookies()
        return secure

    def should_set_cookie(self, app: Flask, session: SessionMixin) -> bool:
        """Never with a picture or another file: the next answer carries the change instead.

        A reverse proxy told to cache "assets" goes by the end of the address, ignores what the answer
        says about caching, and keeps all of it: the next visitor would receive the cookie, and be
        signed in as somebody else.
        """
        if has_request_context() and '.' in request.path.rsplit('/', 1)[-1]:
            return False
        return super().should_set_cookie(app, session)

    def get_cookie_name(self, app: Flask) -> str:
        if request.script_root:
            return PREFIXED_SESSION_COOKIE_NAME
        return super().get_cookie_name(app)

    def get_cookie_path(self, app: Flask) -> str:
        return request.script_root or super().get_cookie_path(app)


def external_base_url() -> str | None:
    """Base URL other software (HA camera, MyAstroShine) can reach this instance at, no trailing slash.

    The admin setting wins. Otherwise the address of the current request, prefix included -
    except under ingress, whose URL requires a Home Assistant login: None there, so callers
    ask for the setting instead of handing out an address that cannot work.
    """
    configured = app_settings.get_external_base_url()
    if configured:
        return configured
    if is_ingress_request():
        return None
    return request.url_root.rstrip('/')
