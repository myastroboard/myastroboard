"""The HTTP requests the server sends: where they may go, and what their answers may cost.

The first address of a request is chosen by the code or by an administrator. An answer can name
another one: a redirect, or the address of a picture in the data of an external service. Each
function below says which of those are followed; anything else raises ``AddressRefused``, a
``requests.RequestException`` that callers handle like any other failed request.

- ``get`` / ``head``: a known address; redirects are followed on the same server only.
- ``get_public``: an address found in external data; https on the public Internet, at every step.
- ``stream``: like ``get``, for a file handed over as it arrives (``pieces``) instead of kept.
- ``probe``: the server an administrator is about to connect, home network included; no redirect.
- ``BriefSession`` / ``LibrarySession``: for a library that sends the requests itself, through a
  session it is given.

Each one also has a limit for the whole exchange (``seconds``), since the ``timeout`` of requests
starts again each time something is received, and one for the size of the answer once decompressed
(``max_bytes``). Beyond them the request fails with a ``requests.RequestException`` too.

No other module calls ``requests`` directly (``tests/utils/test_outbound.py`` checks it).
"""

import ipaddress
import re
import socket
import threading
import time
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from concurrent.futures import Future, wait
from typing import Any, Literal, NamedTuple
from urllib.parse import urlsplit

import requests

# requests timeout: seconds, or a (connect, read) pair
Timeout = float | tuple[float, float]

# The limits of an exchange when the caller gives none. Most answers are a few kilobytes of data.
DEFAULT_SECONDS = 30.0
DEFAULT_MAX_BYTES = 2 * 1024 * 1024

# Requests given up on that may still be waiting for one server (see _within) before the next ones
# to that server fail at once.
MAX_LEFT_RUNNING = 2

MAX_REDIRECTS = 5

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_SERVER_ERRORS = frozenset({500, 502, 503, 504})
_DEFAULT_PORTS = {'http': 80, 'https': 443}
_LONGEST_HOST = 253

# The compressions asked for and accepted, one at a time. They give about a thousand times what was
# received at most, so a small piece of an answer stays small; others have no such bound.
_ACCEPT_ENCODING = 'gzip, deflate'
_UNCHANGED = frozenset({'', 'identity'})
_CONTENT_ENCODINGS = _UNCHANGED | {'gzip', 'x-gzip', 'deflate'}

# How much is read at a time: of an answer that is kept, and of one that is handed over
_READ_BYTES = 4 * 1024
_PIECE_BYTES = 64 * 1024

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


class StillRunning(requests.Timeout):
    """The time of an exchange is over; what was waiting for the server has been left behind."""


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


def get(
    url: str,
    *,
    timeout: Timeout,
    seconds: float = DEFAULT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    names: Collection[str] = (),
    **options: Any,
) -> requests.Response:
    """``requests.get`` for a known address; the answer has been read in full when it is returned.

    A redirect is followed when it stays on the same server: same host and port, or the https
    version of a plain http address. *names* are other host names of that server. *options* are
    those of ``requests.get``.
    """
    deadline = time.monotonic() + seconds
    receive = _reader(deadline, max_bytes)
    return _within(seconds, url, lambda: _send(requests.get, url, _same_server(url, names), timeout, receive, options))


def head(
    url: str, *, timeout: Timeout, seconds: float = DEFAULT_SECONDS, names: Collection[str] = (), **options: Any
) -> requests.Response:
    """``requests.head``, with the same rule as ``get`` for the redirects."""
    receive = _reader(time.monotonic() + seconds, 0)
    return _within(seconds, url, lambda: _send(requests.head, url, _same_server(url, names), timeout, receive, options))


def get_public(
    url: str,
    *,
    timeout: Timeout,
    seconds: float = DEFAULT_SECONDS,
    max_bytes: int = DEFAULT_MAX_BYTES,
    **options: Any,
) -> requests.Response:
    """``get`` for an address found in the data of an external service.

    Only https addresses of the public Internet are contacted, redirects included. The certificate
    check is what ties the name that was resolved here to the server that answers.
    """
    url = requests.Request('GET', url).prepare().url or ''
    receive = _reader(time.monotonic() + seconds, max_bytes)

    def exchange() -> requests.Response:
        if not _is_public(url):
            raise AddressRefused(f'{_host_label(url)} is not a public https address')
        return _send(requests.get, url, _is_public, timeout, receive, options)

    return _within(seconds, url, exchange)


def stream(
    url: str, *, timeout: Timeout, seconds: float = DEFAULT_SECONDS, names: Collection[str] = (), **options: Any
) -> requests.Response:
    """``get`` for a file handed over as it arrives: only the headers have been received.

    *seconds* is for them. The body is then read with ``pieces``, or the response closed.
    """
    deadline = time.monotonic() + seconds

    def receive(response: requests.Response, **_options: Any) -> None:
        _skip_redirect(response)
        if time.monotonic() > deadline:
            response.close()
            raise _too_late(response.url)
        elif _content_encoding(response) not in _UNCHANGED:
            response.close()
            raise _badly_encoded(response.url)

    # Its size and its ranges are those of the file itself, so it must arrive as it is
    options = {**options, 'stream': True, 'headers': {**(options.get('headers') or {}), 'Accept-Encoding': 'identity'}}
    return _within(seconds, url, lambda: _send(requests.get, url, _same_server(url, names), timeout, receive, options))


def pieces(response: requests.Response, *, seconds: float, max_bytes: int) -> Iterator[bytes]:
    """The body of an answer of ``stream``, piece by piece (64 KB), each within *seconds*.

    Only the wait for the server counts, not what the caller does between two pieces. Fails with a
    ``requests.RequestException`` when a piece is late, or when the body is larger than *max_bytes*.
    """
    body = response.iter_content(_PIECE_BYTES)

    def next_piece() -> bytes:
        # iter_content may give what arrives byte by byte, so the time is for a piece of the full size
        deadline = time.monotonic() + seconds
        piece = bytearray()
        for part in body:
            piece += part
            if len(piece) >= _PIECE_BYTES:
                break
            if time.monotonic() > deadline:
                raise _too_late(response.url)
        return bytes(piece)

    received = 0
    being_read = False
    try:
        while piece := _within(seconds, response.url, next_piece, response.close):
            received += len(piece)
            if received > max_bytes:
                raise _too_long(response.url)
            yield piece
    except StillRunning:
        being_read = True  # closing now would wait for that read; _within closes once it ends
        raise
    finally:
        if not being_read:
            response.close()


def probe(
    method: Literal['GET', 'HEAD'], url: str, path: str, timeout: Timeout, seconds: float = DEFAULT_SECONDS
) -> int:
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
    target = f'{scheme}://{server}{path}'

    def exchange() -> int:
        response = (requests.head if method == 'HEAD' else requests.get)(
            target,
            headers={'Host': host_header},
            timeout=timeout,
            allow_redirects=False,
            stream=True,
            hooks={'response': _skip_redirect},
        )
        response.close()
        return response.status_code

    return _within(seconds, target, exchange)


class BriefSession(requests.Session):
    """A session for a library that sends the requests: no redirect is followed, answers are limited.

    *seconds* and *max_bytes* are the limits of each exchange. A redirect is an answer like any
    other: the caller gets it.
    """

    def __init__(self, *, seconds: float, max_bytes: int) -> None:
        super().__init__()
        self.max_redirects = 0
        self.headers['Accept-Encoding'] = _ACCEPT_ENCODING
        self._seconds = seconds
        self._max_bytes = max_bytes

    def get_redirect_target(self, resp: requests.Response) -> str | None:
        return None

    def send(self, request: requests.PreparedRequest, **kwargs: Any) -> requests.Response:
        deadline = time.monotonic() + self._seconds
        return _within(self._seconds, request.url or '', lambda: self._exchange(request, deadline, kwargs))

    def _exchange(
        self, request: requests.PreparedRequest, deadline: float, options: dict[str, Any]
    ) -> requests.Response:
        """Send the request once and read the answer."""
        if time.monotonic() > deadline:
            raise _too_late(request.url or '')
        response = super().send(request, **{**options, 'stream': True})
        _read_body(response, deadline, self._max_bytes)
        return response


class LibrarySession(BriefSession):
    """A ``BriefSession`` for a library that only expects data.

    *timeout* applies when the library gives none. After a lost connection or an error of the
    server, the request is sent again after each of the *pauses* (seconds), within the same time
    limit. A redirect is an error.
    """

    def __init__(self, *, seconds: float, max_bytes: int, timeout: Timeout, pauses: Collection[float] = ()) -> None:
        super().__init__(seconds=seconds, max_bytes=max_bytes)
        self._timeout = timeout
        self._pauses = tuple(pauses)

    def _exchange(
        self, request: requests.PreparedRequest, deadline: float, options: dict[str, Any]
    ) -> requests.Response:
        options = {**options, 'timeout': options.get('timeout') or self._timeout}
        for pause in self._pauses:
            try:
                response = super()._exchange(request, deadline, options)
            except requests.ConnectionError, requests.Timeout:
                if time.monotonic() + pause > deadline:
                    raise
            else:
                if response.status_code not in _SERVER_ERRORS:
                    return self._refuse_redirect(response)
            time.sleep(pause)
        return self._refuse_redirect(super()._exchange(request, deadline, options))

    @staticmethod
    def _refuse_redirect(response: requests.Response) -> requests.Response:
        if response.is_redirect:
            raise requests.TooManyRedirects(f'the redirect of {_host_label(response.url)} is not followed')
        return response


# How many exchanges were left behind and still run, for each server (host and port)
_left_running: Counter[tuple[str, int]] = Counter()
_left_running_lock = threading.Lock()


def _within[T](seconds: float, url: str, work: Callable[[], T], late: Callable[[], object] | None = None) -> T:
    """The result of *work*, an exchange with the server of *url*, if it ends within *seconds*.

    It runs in a thread of its own: nothing else ends a wait for a server that sends a little from
    time to time. When the time is over the thread is left behind, and ends with its exchange
    (*late* is then called). At most ``MAX_LEFT_RUNNING`` of them stay behind for one server: until
    they end, the next exchanges with it fail at once.
    """
    address = read_address(url)
    server = (address.host, address.port) if address else ('', 0)
    with _left_running_lock:
        if _left_running[server] >= MAX_LEFT_RUNNING:
            raise requests.Timeout(f'{_host_label(url)} timed out: the previous requests are still running')
    result: Future[T] = Future()

    def run() -> None:
        try:
            result.set_result(work())
        except BaseException as exc:
            result.set_exception(exc)

    threading.Thread(target=run, name='outbound', daemon=True).start()
    if wait([result], seconds).done:
        return result.result()

    def ended(_result: Future[T]) -> None:
        with _left_running_lock:
            _left_running[server] -= 1
            if not _left_running[server]:
                del _left_running[server]
        if late:
            late()

    with _left_running_lock:
        _left_running[server] += 1
    result.add_done_callback(ended)
    raise StillRunning(f'{_host_label(url)} timed out: no complete answer in {seconds:g} seconds')


def _send(
    send: Callable[..., requests.Response],
    url: str,
    follows: Callable[[str], bool],
    timeout: Timeout,
    receive: Callable[..., None],
    options: dict[str, Any],
) -> requests.Response:
    """Send the request, then each redirect that *follows* accepts, up to ``MAX_REDIRECTS``.

    *receive* is given each answer once its headers are there, before requests does anything with
    it: requests reads the whole body of a redirect, whatever its size.
    """
    headers = {'Accept-Encoding': _ACCEPT_ENCODING, **(options.get('headers') or {})}
    options = {**options, 'headers': headers, 'hooks': {'response': receive}}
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


def _reader(deadline: float, max_bytes: int) -> Callable[..., None]:
    """What to do with an answer that is kept: read it, within the limits (see ``_send``)."""

    def receive(response: requests.Response, **_options: Any) -> None:
        if response.is_redirect:
            _skip_redirect(response)
        else:
            _read_body(response, deadline, max_bytes)

    return receive


def _read_body(response: requests.Response, deadline: float, max_bytes: int) -> None:
    """Read the answer into ``response.content``, unless it is late, too long or badly encoded."""
    body = bytearray()
    try:
        if _content_encoding(response) not in _CONTENT_ENCODINGS:
            raise _badly_encoded(response.url)
        for piece in response.iter_content(_READ_BYTES):
            body += piece
            if len(body) > max_bytes:
                raise _too_long(response.url)
            if time.monotonic() > deadline:
                raise _too_late(response.url)
    except requests.RequestException:
        response.close()
        raise
    except Exception as exc:
        # niquests installs urllib3-future in place of urllib3: some of its errors are unknown to requests
        response.close()
        raise requests.ConnectionError(f'the answer of {_host_label(response.url)} was interrupted') from exc
    response._content = bytes(body)


def _skip_redirect(response: requests.Response, **_options: Any) -> None:
    """Drop the body of a redirect: only its headers matter."""
    if response.is_redirect:
        response.close()
        response._content = b''
        response._content_consumed = True


def _content_encoding(response: requests.Response) -> str:
    return response.headers.get('Content-Encoding', '').strip().lower()


def _badly_encoded(url: str) -> requests.RequestException:
    return requests.exceptions.ContentDecodingError(f'the answer of {_host_label(url)} is not compressed as asked')


def _too_late(url: str) -> requests.Timeout:
    return requests.Timeout(f'the answer of {_host_label(url)} timed out')


def _too_long(url: str) -> requests.RequestException:
    return requests.RequestException(f'the answer of {_host_label(url)} is too long')


def _same_server(url: str, names: Collection[str]) -> Callable[[str], bool]:
    return lambda target: _is_same_server(url, target, names)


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
