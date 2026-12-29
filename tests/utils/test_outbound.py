"""Tests for the one module that sends the server's HTTP requests (utils/outbound.py)."""

import ast
import io
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
import requests_cache

from utils import outbound

BACKEND = Path(__file__).resolve().parents[2] / 'backend'
PUBLIC = '93.184.216.34'


@pytest.fixture
def servers():
    """``start(answers)`` runs a real web server on 127.0.0.1; ``answers`` maps a path to (status, headers).

    The server object gives its ``url``, and the requests it got as ``seen`` (method, path, headers).
    """
    running = []

    def start(answers=None):
        seen = []

        class Handler(BaseHTTPRequestHandler):
            def _answer(self):
                seen.append((self.command, self.path, self.headers))
                status, headers = (answers or {}).get(self.path, (200, {}))
                body = b'' if self.command == 'HEAD' else f'{self.command} {self.path}'.encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_HEAD = do_POST = _answer

            def log_message(self, format, *args):
                pass

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
        running.append(server)
        return SimpleNamespace(url=f'http://127.0.0.1:{server.server_port}', port=server.server_port, seen=seen)

    yield start
    for server in running:
        server.shutdown()
        server.server_close()


@pytest.fixture
def resolve(monkeypatch):
    """``resolve(names)`` answers name lookups from a dict of host name to addresses."""

    def install(names):
        def getaddrinfo(host, port, *_args, **_options):
            if host not in names:
                raise OSError('unknown host')
            return [(2, 1, 6, '', (address, port)) for address in names[host]]

        monkeypatch.setattr('socket.getaddrinfo', getaddrinfo)

    return install


@pytest.fixture
def web(monkeypatch):
    """``web(answers)`` replaces ``requests.get``/``head``: a URL gives a redirect address, or 200.

    Returns the list of the addresses asked for.
    """

    def install(redirects=None):
        asked = []

        def send(url, **options):
            assert options['allow_redirects'] is False
            asked.append(url)
            response = requests.Response()
            response.status_code = 200
            response.raw = io.BytesIO()
            response.url = url
            target = (redirects or {}).get(url)
            if target:
                response.status_code = 302
                response.headers['Location'] = target
                response._next = requests.Request('GET', target).prepare()
            return response

        monkeypatch.setattr('requests.get', send)
        monkeypatch.setattr('requests.head', send)
        return asked

    return install


class TestReadAddress:
    """The server part of a URL is read only when there is a single way to read it."""

    @pytest.mark.parametrize(
        ('url', 'expected'),
        [
            ('https://example.com', ('https', 'example.com', 443)),
            ('http://Example.COM/a?b#c', ('http', 'example.com', 80)),
            ('HTTPS://example.com:8443?x=1', ('https', 'example.com', 8443)),
            ('https://example.com./a', ('https', 'example.com', 443)),
            ('http://192.168.1.4:5000/a', ('http', '192.168.1.4', 5000)),
            ('http://[fd00::1]:81/a', ('http', 'fd00::1', 81)),
            ('https://a_b-c.example/x@y', ('https', 'a_b-c.example', 443)),
        ],
    )
    def test_plain_address(self, url, expected):
        assert outbound.read_address(url) == expected

    @pytest.mark.parametrize(
        'url',
        [
            '',
            'example.com',
            '//example.com/a',
            'ftp://example.com/a',
            'file:///etc/passwd',
            'https:///a',
            'https://.',
            'https://user@example.com/a',
            'https://user:pw@example.com/a',
            'https://example.com' + chr(92) + '@other.example/a',
            'https://example.com' + chr(92) + '.other.example/a',
            'https://example.com:/a',
            'https://example.com:port/a',
            'https://example.com:123456/a',
            'https://example.com/a b',
            'https://example.com/a' + chr(10),
            'https://exam' + chr(9) + 'ple.com/a',
            'https://ex' + chr(0xE4) + 'mple.com/a',
            'https://%65xample.com/a',
            'https://' + 'a' * 300 + '.example/a',
        ],
    )
    def test_anything_else_is_not_an_address(self, url):
        assert outbound.read_address(url) is None


class TestKnownAddress:
    """``get`` and ``head``: redirects are followed on the server that was asked, not to another one."""

    def test_answer_without_redirect(self, servers):
        server = servers()
        response = outbound.get(f'{server.url}/a', params={'b': 'c'}, headers={'X-Test': '1'}, timeout=5)
        assert response.text == 'GET /a?b=c'
        assert server.seen[0][2]['X-Test'] == '1'

    @pytest.mark.parametrize('status', [301, 302, 303, 307, 308])
    def test_redirect_on_the_same_server_is_followed(self, servers, status):
        """Relative or absolute; the parameters of the first request are not added again."""
        answers = {'/a?b=c': (status, {'Location': '/b?d=e'})}
        server = servers(answers)
        answers['/b?d=e'] = (status, {'Location': f'{server.url}/c'})
        response = outbound.get(f'{server.url}/a', params={'b': 'c'}, headers={'X-Test': '1'}, timeout=5)
        assert response.text == 'GET /c'
        assert [path for _method, path, _headers in server.seen] == ['/a?b=c', '/b?d=e', '/c']
        assert all(headers['X-Test'] == '1' for _method, _path, headers in server.seen)

    @pytest.mark.parametrize('send', [outbound.get, outbound.head])
    def test_redirect_to_another_server_is_not_followed(self, servers, send):
        """Another port of the same machine is another server: it never gets the request."""
        other = servers()
        server = servers({'/a': (302, {'Location': f'{other.url}/private'})})
        with pytest.raises(outbound.AddressRefused):
            send(f'{server.url}/a', timeout=5)
        assert len(server.seen) == 1
        assert other.seen == []

    def test_head_stays_a_head(self, servers):
        server = servers({'/a': (302, {'Location': '/b'})})
        assert outbound.head(f'{server.url}/a', timeout=5).status_code == 200
        assert [method for method, _path, _headers in server.seen] == ['HEAD', 'HEAD']

    def test_endless_redirects_stop(self, servers):
        server = servers({'/a': (302, {'Location': '/a'})})
        with pytest.raises(requests.TooManyRedirects):
            outbound.get(f'{server.url}/a', timeout=5)
        assert len(server.seen) == outbound.MAX_REDIRECTS + 1

    @pytest.mark.parametrize('location', ['http://[bad/', 'http://a:port/', 'file:///etc/passwd'])
    def test_malformed_redirect_is_a_failed_request(self, servers, location):
        """Callers handle ``requests.RequestException``: nothing else may come out."""
        server = servers({'/a': (302, {'Location': location})})
        with pytest.raises(requests.RequestException):
            outbound.get(f'{server.url}/a', timeout=5)
        assert len(server.seen) == 1

    def test_other_3xx_answers_are_returned(self, servers):
        """304 has no address to follow, and a redirect status may come without one."""
        server = servers({'/a': (304, {}), '/b': (302, {})})
        assert outbound.get(f'{server.url}/a', timeout=5).status_code == 304
        assert outbound.get(f'{server.url}/b', timeout=5).status_code == 302

    @pytest.mark.parametrize(
        ('origin', 'target'),
        [
            ('http://example.com/a', 'https://example.com/a'),
            ('http://example.com:80/a', 'https://EXAMPLE.com:443/a'),
            ('https://example.com/a', 'https://example.com:443/b'),
            ('http://192.168.1.4:8080/a', 'http://192.168.1.4:8080/b'),
            ('http://192.168.1.4/a', 'http://camera.local/b'),
            ('http://192.168.1.4/a', 'https://camera.local/b'),
        ],
    )
    def test_same_server_under_another_form(self, web, origin, target):
        """The https version, the port written out, or a name the caller gave for this server."""
        asked = web({origin: target})
        assert outbound.get(origin, names=('Camera.local',), timeout=5).status_code == 200
        assert asked == [origin, requests.Request('GET', target).prepare().url]

    @pytest.mark.parametrize(
        ('origin', 'target'),
        [
            ('https://example.com/a', 'http://example.com/a'),
            ('https://example.com/a', 'https://www.example.com/a'),
            ('https://example.com/a', 'https://example.com.other.example/a'),
            ('https://example.com/a', 'https://example.com@other.example/a'),
            ('https://example.com/a', 'https://example.com:8443/a'),
            ('http://example.com:8080/a', 'https://example.com/a'),
            ('http://example.com/a', 'https://example.com:8443/a'),
            ('http://example.com/a', 'http://127.0.0.1/a'),
        ],
    )
    def test_another_server(self, web, origin, target):
        asked = web({origin: target})
        with pytest.raises(outbound.AddressRefused):
            outbound.get(origin, timeout=5)
        assert asked == [origin]

    def test_message_names_the_hosts_only(self, web):
        """The message ends in logs and must not carry the rest of an address."""
        web({'https://example.com/?key=s3cret': 'https://other.example/?token=s3cret'})
        with pytest.raises(outbound.AddressRefused) as refused:
            outbound.get('https://example.com/?key=s3cret', timeout=5)
        assert str(refused.value) == 'redirect from example.com to other.example not followed'


class TestPublicAddress:
    """``get_public``: an address found in external data leads to the public Internet, or nowhere."""

    def test_public_https_address(self, web, resolve):
        resolve({'images.example': [PUBLIC, '2606:4700::1111']})
        asked = web()
        assert outbound.get_public('https://images.example/a b.jpg', timeout=5).status_code == 200
        assert asked == ['https://images.example/a%20b.jpg']

    def test_redirect_to_another_public_address_is_followed(self, web, resolve):
        resolve({'images.example': [PUBLIC], 'cdn.example': [PUBLIC]})
        asked = web({'https://images.example/a': 'https://cdn.example/a'})
        assert outbound.get_public('https://images.example/a', timeout=5).status_code == 200
        assert asked == ['https://images.example/a', 'https://cdn.example/a']

    @pytest.mark.parametrize(
        'target', ['https://router.example/a', 'http://cdn.example/a', 'https://cdn.example:444/a']
    )
    def test_each_redirect_is_checked(self, web, resolve, target):
        resolve({'images.example': [PUBLIC], 'cdn.example': [PUBLIC], 'router.example': ['192.168.1.1']})
        asked = web({'https://images.example/a': target})
        with pytest.raises(outbound.AddressRefused):
            outbound.get_public('https://images.example/a', timeout=5)
        assert asked == ['https://images.example/a']

    @pytest.mark.parametrize(
        'addresses',
        [
            ['127.0.0.1'],
            ['10.1.2.3'],
            ['172.17.0.1'],
            ['192.168.1.1'],
            ['169.254.169.254'],
            ['100.64.0.1'],
            ['0.0.0.0'],
            ['224.0.0.1'],
            ['255.255.255.255'],
            ['::1'],
            ['::'],
            ['fe80::1%eth0'],
            ['fd00::1'],
            ['ff02::1'],
            ['::ffff:127.0.0.1'],
            ['::ffff:192.168.1.1'],
            [PUBLIC, '192.168.1.1'],
            [],
        ],
        ids=str,
    )
    def test_host_with_a_local_address(self, web, resolve, addresses):
        """One local address among several is enough to refuse: which one is used is not our choice."""
        resolve({'images.example': addresses})
        asked = web()
        with pytest.raises(outbound.AddressRefused):
            outbound.get_public('https://images.example/a', timeout=5)
        assert asked == []

    @pytest.mark.parametrize(
        'url',
        [
            'http://images.example/a',
            'https://images.example:8443/a',
            'https://user@images.example/a',
            'https://unknown.example/a',
            'https://127.0.0.1/a',
            'https://2130706433/a',
            'https://[::1]/a',
            'file:///etc/passwd',
            'a.jpg',
            '',
        ],
    )
    def test_any_other_address(self, web, resolve, url):
        """A literal address is looked up like a name, so any way of writing it ends as the same address."""
        resolve({'images.example': [PUBLIC], '127.0.0.1': ['127.0.0.1'], '2130706433': ['127.0.0.1'], '::1': ['::1']})
        asked = web()
        with pytest.raises(requests.RequestException):
            outbound.get_public(url, timeout=5)
        assert asked == []


class TestProbe:
    """``probe``: the address an administrator typed, on the home network included."""

    def test_request_goes_to_the_address_that_was_checked(self, web, resolve, monkeypatch):
        """The name is looked up once: a second answer could lead elsewhere."""
        resolve({'shine.local': ['192.168.1.42']})
        sent = []

        def send(url, **options):
            sent.append((url, options))
            return SimpleNamespace(status_code=200, close=lambda: None)

        monkeypatch.setattr('requests.get', send)
        assert outbound.probe('GET', 'http://shine.local:8002/ignored?x=1', '/api/health', timeout=3) == 200
        url, options = sent[0]
        assert url == 'http://192.168.1.42:8002/api/health'
        assert options['headers'] == {'Host': 'shine.local:8002'}
        assert options['allow_redirects'] is False
        assert options['timeout'] == 3

    def test_ipv6_address(self, web, resolve):
        resolve({'shine.local': ['fd00::42']})
        asked = web()
        outbound.probe('HEAD', 'https://shine.local', '/', timeout=3)
        outbound.probe('HEAD', 'https://shine.local:444', '/', timeout=3)
        assert asked == ['https://[fd00::42]/', 'https://[fd00::42]:444/']

    def test_credentials_are_not_part_of_the_host_name(self, resolve, monkeypatch):
        resolve({'camera.local': ['192.168.1.20']})
        hosts = []

        def send(url, headers, **options):
            hosts.append((url, headers['Host']))
            return SimpleNamespace(status_code=401, close=lambda: None)

        monkeypatch.setattr('requests.head', send)
        assert outbound.probe('HEAD', 'http://user:pw@camera.local/', '/', timeout=3) == 401
        assert hosts == [('http://192.168.1.20/', 'camera.local')]

    def test_redirect_is_an_answer(self, web, resolve):
        """The status tells that a server is there; where it points to is not contacted."""
        resolve({'camera.local': ['192.168.1.20']})
        asked = web({'http://192.168.1.20/': 'http://192.168.1.1/'})
        assert outbound.probe('HEAD', 'http://camera.local', '/', timeout=3) == 302
        assert asked == ['http://192.168.1.20/']

    @pytest.mark.parametrize(
        ('url', 'reason'),
        [
            ('ftp://camera.local', 'url must be a valid http(s) URL'),
            ('camera.local', 'url must be a valid http(s) URL'),
            ('http://camera.local:port', 'url must be a valid http(s) URL'),
            ('http://camera.local:99999', 'url must be a valid http(s) URL'),
            ('http://[camera.local', 'url must be a valid http(s) URL'),
            ('http://', 'url must include a valid host'),
            ('http://unknown.local', 'unable to resolve host'),
            ('http://loopback.local', 'url host is not allowed'),
            ('http://mapped.local', 'url host is not allowed'),
            ('http://metadata.local', 'url host is not allowed'),
            ('http://any.local', 'url host is not allowed'),
            ('http://group.local', 'url host is not allowed'),
        ],
    )
    def test_refused_address(self, web, resolve, url, reason):
        """The reason is a sentence the administrator can read next to the test button."""
        resolve(
            {
                'camera.local': ['192.168.1.20'],
                'loopback.local': ['127.0.0.1'],
                'mapped.local': ['::ffff:127.0.0.1'],
                'metadata.local': ['169.254.169.254'],
                'any.local': ['0.0.0.0'],
                'group.local': ['224.0.0.1'],
            }
        )
        asked = web()
        with pytest.raises(outbound.AddressRefused) as refused:
            outbound.probe('HEAD', url, '/', timeout=3)
        assert refused.value.reason == reason
        assert asked == []


class TestLibrarySession:
    """``refuse_redirects``: the sessions handed to a library that sends the requests itself."""

    @pytest.mark.parametrize('kind', ['plain', 'cached'])
    @pytest.mark.parametrize('method', ['get', 'post'])
    def test_redirect_is_an_error(self, servers, kind, method):
        other = servers()
        server = servers({'/a': (307, {'Location': f'{other.url}/private'})})
        session = requests.Session() if kind == 'plain' else requests_cache.CachedSession(backend='memory')
        with outbound.refuse_redirects(session) as limited:
            assert limited is session
            assert getattr(limited, method)(f'{server.url}/ok', timeout=5).status_code == 200
            with pytest.raises(requests.TooManyRedirects):
                getattr(limited, method)(f'{server.url}/a', timeout=5)
        assert other.seen == []


class TestBriefSession:
    """``BriefSession``: short exchanges, with a limited answer."""

    @pytest.fixture
    def trickle(self):
        """``start(head, piece)`` runs a server that sends *head*, then *piece* again and again."""
        stop = threading.Event()
        listeners = []

        def start(head, piece, pause=0.02):
            listener = socket.create_server(('127.0.0.1', 0))
            listeners.append(listener)

            def serve():
                connection, _address = listener.accept()
                with connection:
                    connection.recv(65536)
                    try:
                        connection.sendall(head)
                        while not stop.wait(pause):
                            connection.sendall(piece)
                    except OSError:
                        pass  # the client left

            threading.Thread(target=serve, daemon=True).start()
            return f'http://127.0.0.1:{listener.getsockname()[1]}/'

        yield start
        stop.set()
        for listener in listeners:
            listener.close()

    def test_a_short_answer_is_complete(self, servers):
        server = servers()
        with outbound.BriefSession(seconds=5, max_bytes=100) as session:
            response = session.post(f'{server.url}/ok', data=b'x', timeout=5)
        assert (response.status_code, response.text, response.content) == (200, 'POST /ok', b'POST /ok')

    def test_a_redirect_is_an_answer(self, servers):
        """The caller gets the redirect itself: the other address is not contacted."""
        other = servers()
        server = servers({'/a': (307, {'Location': f'{other.url}/private'})})
        with outbound.BriefSession(seconds=5, max_bytes=100) as session:
            assert session.post(f'{server.url}/a', timeout=5).status_code == 307
        assert other.seen == []

    @pytest.mark.parametrize(
        ('head', 'piece'),
        [
            (b'HTTP/1.1 201 Created\r\nContent-Length: 1000000\r\n\r\n', b'x'),
            (b'HTTP/1.1 201 Created\r\nTransfer-Encoding: chunked\r\n\r\n', b'1\r\nx\r\n'),
            (b'HTTP/1.1 201 Created\r\n\r\n', b'x'),
        ],
        ids=['length', 'chunked', 'until-closed'],
    )
    def test_an_answer_that_never_ends_is_given_up(self, trickle, head, piece):
        """Something arrives all the time, so only the total time can end the request."""
        started = time.monotonic()
        with outbound.BriefSession(seconds=0.3, max_bytes=100_000) as session:
            with pytest.raises(requests.RequestException):
                session.post(trickle(head, piece), timeout=5)
        assert time.monotonic() - started < 3

    def test_a_large_answer_is_given_up(self, trickle):
        url = trickle(b'HTTP/1.1 200 OK\r\n\r\n', b'x' * 4096, pause=0)
        with outbound.BriefSession(seconds=30, max_bytes=10_000) as session:
            with pytest.raises(requests.RequestException, match='too long'):
                session.get(url, timeout=5)


# The modules that open a session for a library, always through refuse_redirects
SESSION_MODULES = {'weather/weather_utils.py'}
SENDING_NAMES = {'get', 'head', 'post', 'put', 'patch', 'delete', 'options', 'request', 'Session', 'session'}
OTHER_CLIENTS = {'http.client', 'urllib.request', 'urllib3', 'httpx', 'aiohttp', 'niquests', 'pycurl'}


def test_other_modules_send_no_request_themselves():
    """A new outbound call goes through this module, which decides where it may be redirected."""
    found = []
    for path in sorted(BACKEND.rglob('*.py')):
        name = path.relative_to(BACKEND).as_posix()
        if name == 'utils/outbound.py':
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if isinstance(node, ast.Import):
                found += [f'{name}: import {alias.name}' for alias in node.names if alias.name in OTHER_CLIENTS]
                found += [f'{name}: import requests as' for a in node.names if a.name == 'requests' and a.asname]
            elif isinstance(node, ast.ImportFrom):
                full_names = {f'{node.module}.{alias.name}' for alias in node.names} | {node.module}
                found += [f'{name}: from {full}' for full in full_names if full in OTHER_CLIENTS]
                if node.module == 'requests':
                    found += [f'{name}: from requests import {a.name}' for a in node.names if a.name in SENDING_NAMES]
            elif (
                isinstance(node, ast.Attribute)
                and node.attr in SENDING_NAMES
                and isinstance(node.value, ast.Name)
                and node.value.id == 'requests'
                and not (node.attr == 'Session' and name in SESSION_MODULES)
            ):
                found.append(f'{name}: requests.{node.attr}')
    assert found == []


def test_library_sessions_refuse_redirects(monkeypatch):
    """Each session opened for a library is one that refuses to follow a redirect."""
    from weather import weather_utils

    limited = []

    def record(session):
        limited.append(session)
        return session

    monkeypatch.setattr(outbound, 'refuse_redirects', record)
    weather_utils.create_weather_client()
    weather_utils.create_fresh_weather_client()
    assert len(limited) == 2
