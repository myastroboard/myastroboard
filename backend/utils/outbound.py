"""The HTTP requests the server sends: the one place that decides where they may go.

The first address of a request is chosen by the code or by an administrator. An answer can name
another one: a redirect, or the address of a picture in the data of an external service. Each
function below says which of those are followed; anything else raises ``AddressRefused``, a
``requests.RequestException`` that callers handle like any other failed request.

- ``get`` / ``head``: a known address; redirects are followed on the same server only.
- ``get_public``: an address found in external data; https on the public Internet, at every step.
- ``probe``: the server an administrator is about to connect, home network included; no redirect.
- ``refuse_redirects`` / ``BriefSession``: for a library that sends the requests itself, through a
  session it is given.

No other module calls ``requests`` directly (``tests/utils/test_outbound.py`` checks it).
"""

import ipaddress
import re
import socket
import time
from collections.abc import Callable, Collection
from typing import Any, Literal, NamedTuple
from urllib.parse import urlsplit

import requests

# requests timeout: seconds, or a (connect, read) pair
Timeout = float | tuple[float, float]

MAX_REDIRECTS = 5

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_DEFAULT_PORTS = {'http': 80, 'https': 443}
_LONGEST_HOST = 253

# A plain http(s) address. Credentials, backslashes and other unusual characters before the path are
# refused rather than interpreted: URL parsers disagree on which host such an address names.
_ADDRESS_RE = re.compile(
    r'(?P<scheme>https?)://(?P<host>[a-z0-9._-]+|\[[0-9a-f:.]+\])(?::(?P<port>[0-9]{1,5}))?(?:[/?#][!-~]*)?',
    re.IGNORECASE,
)


class AddressRefused(requests.RequestException):
    """The request was not sent: its address is not one this server may contact for that purpose."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class Address(NamedTuple):
    """The server part of an http(s) URL, in lower case, with the port written out."""

    scheme: str
    host: str
    port: int


def read_address(url: str) -> Address | None:
    """The server *url* points to, or None when the URL is not a plain http(s) address."""
    match = _ADDRESS_RE.fullmatch(url)
    if not match:
        return None
    scheme = match['scheme'].lower()
    host = match['host'].lower().strip('[]').removesuffix('.')
    if not host or len(host) > _LONGEST_HOST:
        return None
    return Address(scheme, host, int(match['port'] or _DEFAULT_PORTS[scheme]))


def get(url: str, *, timeout: Timeout, names: Collection[str] = (), **options: Any) -> requests.Response:
    """``requests.get`` for a known address.

    A redirect is followed when it stays on the same server: same host and port, or the https
    version of a plain http address. *names* are other host names of that server. *options* are
    those of ``requests.get``.
    """
    return _send(requests.get, url, lambda target: _is_same_server(url, target, names), timeout, options)


def head(url: str, *, timeout: Timeout, names: Collection[str] = (), **options: Any) -> requests.Response:
    """``requests.head``, with the same rule as ``get`` for the redirects."""
    return _send(requests.head, url, lambda target: _is_same_server(url, target, names), timeout, options)


def get_public(url: str, *, timeout: Timeout, **options: Any) -> requests.Response:
    """``requests.get`` for an address found in the data of an external service.

    Only https addresses of the public Internet are contacted, redirects included. The certificate
    check is what ties the name that was resolved here to the server that answers.
    """
    url = requests.Request('GET', url).prepare().url or ''
    if not _is_public(url):
        raise AddressRefused(f'{_host_label(url)} is not a public https address')
    return _send(requests.get, url, _is_public, timeout, options)


def probe(method: Literal['GET', 'HEAD'], url: str, path: str, timeout: Timeout) -> int:
    """HTTP status of *path* on the server of *url*, an address typed or saved by an administrator.

    The home network is allowed, this machine and the special ranges are not. The name is resolved
    once and the request goes to the address that was checked. A redirect counts as an answer.

    Raises ``AddressRefused`` with a reason the administrator can read, or another
    ``requests.RequestException`` when nothing answers.
    """
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError as exc:
        raise AddressRefused('url must be a valid http(s) URL') from exc
    if parts.scheme not in _DEFAULT_PORTS:
        raise AddressRefused('url must be a valid http(s) URL')
    if not parts.hostname:
        raise AddressRefused('url must include a valid host')
    try:
        found = socket.getaddrinfo(parts.hostname, port or _DEFAULT_PORTS[parts.scheme], type=socket.SOCK_STREAM)
        resolved = ipaddress.ip_address(str(found[0][4][0]))
        host_header = parts.netloc.rpartition('@')[2].encode('idna').decode('ascii')
    except (OSError, ValueError, IndexError) as exc:
        raise AddressRefused('unable to resolve host') from exc
    if resolved.is_loopback or resolved.is_link_local or resolved.is_unspecified or resolved.is_multicast:
        raise AddressRefused('url host is not allowed')

    scheme = 'https' if parts.scheme == 'https' else 'http'
    server = f'[{resolved}]' if resolved.version == 6 else str(resolved)
    if port:
        server = f'{server}:{port}'
    send = requests.head if method == 'HEAD' else requests.get
    response = send(
        f'{scheme}://{server}{path}',
        headers={'Host': host_header},
        timeout=timeout,
        allow_redirects=False,
        stream=True,
    )
    response.close()
    return response.status_code


def refuse_redirects[S: requests.Session](session: S) -> S:
    """Make *session* fail on a redirect (``requests.TooManyRedirects``) instead of following it."""
    session.max_redirects = 0
    return session


class BriefSession(requests.Session):
    """A session for short exchanges: no redirect is followed, and the answer is limited.

    *seconds* is for the whole exchange, checked at each byte of the answer, where the ``timeout`` of
    requests starts again each time something is received. Beyond *seconds* or *max_bytes* the
    request fails with a ``requests.RequestException``. Meant for answers of a few kilobytes.
    """

    def __init__(self, *, seconds: float, max_bytes: int) -> None:
        super().__init__()
        self.max_redirects = 0
        self._seconds = seconds
        self._max_bytes = max_bytes

    def get_redirect_target(self, resp: requests.Response) -> str | None:
        return None  # a redirect is an answer like any other

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        deadline = time.monotonic() + self._seconds
        kwargs['stream'] = True
        response = super().send(request, **kwargs)
        body = bytearray()
        # One byte at a time: a longer read only returns once it is full
        for piece in response.iter_content(1):
            body += piece
            if len(body) > self._max_bytes or time.monotonic() > deadline:
                response.close()
                raise requests.RequestException(f'the answer of {_host_label(request.url or "")} is too long')
        response._content = bytes(body)
        return response


def _send(
    send: Callable[..., requests.Response],
    url: str,
    follows: Callable[[str], bool],
    timeout: Timeout,
    options: dict[str, Any],
) -> requests.Response:
    """Send the request, then each redirect that *follows* accepts, up to ``MAX_REDIRECTS``."""
    for _step in range(MAX_REDIRECTS + 1):
        try:
            response = send(url, timeout=timeout, allow_redirects=False, **options)
        except requests.RequestException:
            raise
        except ValueError as exc:
            # requests reads the redirect address before returning, and lets this one through
            raise AddressRefused(f'invalid redirect from {_host_label(url)}') from exc
        if response.status_code not in _REDIRECT_STATUSES or response.next is None:
            return response
        # The next request as requests prepared it: absolute address, and the headers that may follow it
        redirect = response.next
        response.close()
        target = redirect.url or ''
        if not follows(target):
            raise AddressRefused(f'redirect from {_host_label(url)} to {_host_label(target)} not followed')
        url = target
        options = {**options, 'params': None, 'headers': dict(redirect.headers)}
    raise requests.TooManyRedirects(f'more than {MAX_REDIRECTS} redirects from {_host_label(url)}')


def _is_same_server(origin: str, target: str, names: Collection[str]) -> bool:
    """True when *target* is on the server of *origin*, or on its https version."""
    start = urlsplit(origin)
    if target.startswith(f'{start.scheme}://{start.netloc}/'):
        return True
    destination = read_address(target)
    if destination is None or destination.host not in {(start.hostname or '').lower(), *map(str.lower, names)}:
        return False
    port = start.port or _DEFAULT_PORTS.get(start.scheme)
    if destination.scheme == start.scheme:
        return destination.port == port
    return (start.scheme, port, destination.port) == ('http', 80, 443)


def _is_public(url: str) -> bool:
    """True for an https address, on the usual port, whose host only has public addresses."""
    address = read_address(url)
    if address is None or (address.scheme, address.port) != ('https', 443):
        return False
    try:
        found = socket.getaddrinfo(address.host, address.port, type=socket.SOCK_STREAM)
        resolved = [ipaddress.ip_address(str(entry[4][0]).partition('%')[0]) for entry in found]
    except OSError, ValueError:
        return False
    return bool(resolved) and all(ip.is_global and not ip.is_multicast for ip in resolved)


def _host_label(url: str) -> str:
    """The host of *url* for a log line or an error message, never the rest of the address."""
    address = read_address(url)
    return address.host if address else 'an invalid address'
