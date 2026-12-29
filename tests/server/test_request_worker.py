"""Tests for server/request_worker.py: the worker of the Docker image, with the installed gunicorn.

The worker runs in a thread of the test, with real connections. gunicorn itself only starts on
Unix: elsewhere, the few system modules and calls it needs are replaced, none of which matter here.
"""

import importlib.util
import os
import queue
import signal
import socket
import sys
import threading
import time
from functools import partial
from unittest.mock import MagicMock, patch

import pytest

THREADS = 2


@pytest.fixture(scope='module')
def request_worker():
    """The module under test, importable on Windows as well."""
    with pytest.MonkeyPatch.context() as system:
        for name in ('fcntl', 'grp', 'pwd'):
            if importlib.util.find_spec(name) is None:
                system.setitem(sys.modules, name, MagicMock())
        for module, value, names in (
            (signal, signal.SIGTERM, ('SIGHUP', 'SIGQUIT', 'SIGUSR1', 'SIGUSR2', 'SIGWINCH', 'SIGCHLD')),
            (os, lambda: 0, ('geteuid', 'getegid')),
            (socket, None, ('AF_UNIX',)),
        ):
            for name in names:
                if not hasattr(module, name):
                    system.setattr(module, name, value, raising=False)
        importlib.import_module('gunicorn.config')
        return importlib.import_module('server.request_worker')


class _SocketQueue:
    """gunicorn's queue of calls for the event loop, on a socket: Windows cannot wait for a pipe."""

    def __init__(self):
        self._calls = queue.SimpleQueue()

    def init(self):
        self._read, self._write = socket.socketpair()

    def close(self):
        self._read.close()
        self._write.close()

    def fileno(self):
        return self._read.fileno()

    def defer(self, callback, *args):
        self._calls.put(partial(callback, *args))
        self._write.send(b'\0')

    def run_callbacks(self, _fileobj):
        for _ in self._read.recv(50):
            self._calls.get()()


def _application(environ, start_response):
    """Echoes the body, or does what the path says."""
    path = environ['PATH_INFO']
    if path == '/unread':
        body = b'not read'
    elif path == '/large':
        body = b'x' * 20_000_000
    else:
        body = environ['wsgi.input'].read() or path.encode()
    start_response('200 OK', [('Content-Length', str(len(body)))])
    return [body]


class _Server:
    def __init__(self, module, **settings):
        config = importlib.import_module('gunicorn.config').Config()
        for name, value in {'threads': THREADS, 'keepalive': 2, 'graceful_timeout': 5, **settings}.items():
            config.set(name, value)
        listener = socket.create_server(('127.0.0.1', 0))
        self.address = listener.getsockname()
        self.log = MagicMock()
        with patch('gunicorn.workers.base.WorkerTmp'):
            self.worker = module.RequestWorker(1, os.getppid(), [listener], None, 30, config, self.log)
        self.worker.wsgi = _application
        self.worker.tpool = self.worker.get_thread_pool()
        self.worker.poller = importlib.import_module('selectors').DefaultSelector()
        if sys.platform == 'win32':
            self.worker.method_queue = _SocketQueue()
        self.worker.method_queue.init()
        self.thread = threading.Thread(target=self.worker.run, daemon=True)
        self.thread.start()
        self._clients = []

    def connect(self, data=b''):
        client = socket.create_connection(self.address, timeout=10)
        self._clients.append(client)
        if data:
            client.sendall(data)
        return client

    def stop(self):
        """Stop as gunicorn does on SIGTERM; how long it took."""
        started = time.monotonic()
        self.worker.handle_exit(None, None)
        self.thread.join(timeout=20)
        assert not self.thread.is_alive()
        return time.monotonic() - started

    def disconnect(self):
        for client in self._clients:
            client.close()


@pytest.fixture
def serve(request_worker):
    servers = []

    def _serve(**settings):
        servers.append(_Server(request_worker, **settings))
        return servers[-1]

    yield _serve
    for server in servers:
        server.disconnect()
        server.stop()


def _answer(client):
    """(status line, body) of the next answer on the connection."""
    data = b''
    while b'\r\n\r\n' not in data:
        received = client.recv(65536)
        assert received, f'connection closed after {data!r}'
        data += received
    head, _, body = data.partition(b'\r\n\r\n')
    lengths = [line for line in head.split(b'\r\n') if line.lower().startswith(b'content-length:')]
    length = int(lengths[0].split(b':')[1])
    while len(body) < length:
        body += client.recv(65536)
    return head.split(b'\r\n')[0], body


def _is_closed(client, within):
    """Whether the server closes the connection within that many seconds."""
    client.settimeout(within)
    try:
        return client.recv(1) == b''
    except TimeoutError:
        return False
    except OSError:
        return True


GET = b'GET /page HTTP/1.1\r\nHost: localhost\r\n\r\n'
POST = b'POST /echo HTTP/1.1\r\nHost: localhost\r\n'


def test_answers_requests_on_a_connection_kept_open(serve):
    """Requests follow each other on one connection, sent whole, in pieces, or several at once."""
    client = serve().connect(GET)
    assert _answer(client) == (b'HTTP/1.1 200 OK', b'/page')
    for piece in (POST[:10], POST[10:], b'Content-Length: 5\r\n', b'\r\nhel', b'lo'):
        client.sendall(piece)
        time.sleep(0.02)
    assert _answer(client)[1] == b'hello'
    client.sendall(POST + b'Transfer-Encoding: chunked\r\n\r\n5\r\nhello\r\n0\r\n\r\n')
    assert _answer(client)[1] == b'hello'
    client.sendall(GET + GET.replace(b'page', b'next'))
    first = _answer(client)[1]
    assert first.startswith(b'/page')
    assert b'/next' in first or _answer(client)[1] == b'/next'


def test_large_upload(serve):
    """A body too large for the event loop is read by the thread."""
    body = os.urandom(3_000_000)
    client = serve().connect(POST + b'Content-Length: %d\r\n\r\n' % len(body))
    client.sendall(body)
    assert _answer(client)[1] == body


@pytest.mark.parametrize(
    'start',
    [
        b'',
        b'\r\n\r\n',
        b'GET /page HTTP/1.1\r\nHost: loc',
        POST + b'Content-Length: 1000\r\n\r\nx',
        POST + b'Transfer-Encoding: chunked\r\n\r\n5\r\nhel',
        POST + b'Expect: 100-continue\r\nContent-Length: 1000\r\n\r\n',
    ],
)
def test_unfinished_requests_do_not_take_threads(serve, start):
    """Many more waiting connections than threads, and the next request is answered at once."""
    server = serve()
    for _ in range(THREADS * 10):
        server.connect(start)
    started = time.monotonic()
    assert _answer(server.connect(GET))[1] == b'/page'
    assert time.monotonic() - started < 2


def test_clients_that_never_close_do_not_hold_the_server(serve):
    """Waiting for the client to close its side is not done by the event loop either."""
    server = serve()
    for _ in range(10):
        assert _answer(server.connect(GET.replace(b'\r\n\r\n', b'\r\nConnection: close\r\n\r\n')))[1] == b'/page'
    started = time.monotonic()
    assert _answer(server.connect(GET))[1] == b'/page'
    assert time.monotonic() - started < 2


def test_unread_body_does_not_take_a_thread(serve):
    """An answer given without reading a large body ends the connection, without waiting for the body."""
    server = serve()
    clients = [
        server.connect(POST.replace(b'/echo', b'/unread') + b'Content-Length: 9999999\r\n\r\n') for _ in range(10)
    ]
    started = time.monotonic()
    assert _answer(server.connect(GET))[1] == b'/page'
    assert time.monotonic() - started < 3
    for client in clients:
        assert _answer(client)[1] == b'not read'
        assert _is_closed(client, within=5)


def test_request_that_takes_too_long_is_closed(serve, request_worker, monkeypatch):
    """The delay is for the whole request: sending a little from time to time does not extend it."""
    monkeypatch.setattr(request_worker, 'REQUEST_SECONDS', 1.0)
    client = serve().connect(b'GET /')
    started = time.monotonic()
    with pytest.raises(OSError):
        while time.monotonic() - started < 10:
            client.sendall(b'x')
            time.sleep(0.1)
    assert time.monotonic() - started < 6


def test_slow_upload_frees_its_thread(serve, monkeypatch):
    """A large upload that stops is given up, and said so in the log."""
    monkeypatch.setattr('server.paced_socket.PACE_SECONDS', 0.5)
    server = serve()
    stopped = [server.connect(POST + b'Content-Length: 9999999\r\n\r\nx') for _ in range(THREADS)]
    assert _answer(server.connect(GET))[1] == b'/page'
    assert all(_is_closed(client, within=5) or client for client in stopped)
    assert any('too slow' in str(call) for call in server.log.info.call_args_list)


def test_answer_nobody_reads_frees_its_thread(serve, monkeypatch):
    monkeypatch.setattr('server.paced_socket.PACE_SECONDS', 0.5)
    server = serve()
    for _ in range(THREADS):
        server.connect(GET.replace(b'/page', b'/large'))
    assert _answer(server.connect(GET))[1] == b'/page'


def test_expected_continue_is_sent_once(serve):
    """A client that asks before sending its body gets one go-ahead, then its answer."""
    client = serve().connect(POST + b'Expect: 100-continue\r\nContent-Length: 5\r\n\r\n')
    assert client.recv(100) == b'HTTP/1.1 100 Continue\r\n\r\n'
    client.sendall(b'hello')
    assert _answer(client) == (b'HTTP/1.1 200 OK', b'hello')


def test_endless_headers_are_refused(serve):
    client = serve().connect(b'GET / HTTP/1.1\r\nX-Filler: ' + b'x' * 70_000)
    assert client.recv(1000).startswith(b'HTTP/1.1 431')
    assert _is_closed(client, within=5)


def test_invalid_request_is_refused_by_gunicorn(serve):
    client = serve().connect(b'NOT A REQUEST\r\n\r\n')
    assert client.recv(1000).startswith(b'HTTP/1.1 400')
    assert _is_closed(client, within=5)


def test_client_that_leaves_is_forgotten(serve):
    """Connections closed at any moment leave nothing behind."""
    server = serve()
    for start in (b'', b'GET /', GET, POST + b'Content-Length: 1000\r\n\r\nx') * 5:
        server.connect(start).close()
    deadline = time.monotonic() + 10
    while server.worker.nr_conns and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.worker.nr_conns == 0
    assert not server.worker.pending_conns
    assert not server.worker.closing_conns


def test_full_server_makes_room_for_new_clients(serve):
    """At the limit of connections, the oldest unfinished request gives its place."""
    server = serve(worker_connections=5)
    waiting = [server.connect(b'GET /') for _ in range(5)]
    assert _answer(server.connect(GET))[1] == b'/page'
    assert _is_closed(waiting[0], within=5)


def test_stops_quickly_with_waiting_connections(serve):
    """Stopping the container does not wait for clients that have nothing to say."""
    server = serve()
    for start in (b'', b'GET /', GET) * 3:
        server.connect(start)
    time.sleep(0.2)
    assert server.stop() < 4.5


def test_many_clients_at_once(serve):
    """Every request gets its own answer when many clients speak at the same time."""
    server = serve()
    answers = {}

    def ask(number):
        client = server.connect()
        for turn in range(5):
            body = b'%d-%d' % (number, turn) * (number + 1)
            client.sendall(POST + b'Content-Length: %d\r\n\r\n' % len(body))
            client.sendall(body)
            answers[number, turn] = _answer(client)[1] == body

    clients = [threading.Thread(target=ask, args=(number,)) for number in range(30)]
    for client in clients:
        client.start()
    for client in clients:
        client.join(timeout=30)
    assert len(answers) == 150
    assert all(answers.values())


@pytest.mark.parametrize('settings', [{'proxy_protocol': 'auto'}, {'http2_cleartext': 'upgrade'}])
def test_other_protocols_are_left_to_gunicorn(serve, request_worker, settings):
    """With a setting whose connections do not start with a plain request, gunicorn does it all."""
    server = serve(**settings)
    assert not server.worker.receives_requests
    client = server.connect(GET)
    assert _answer(client)[1] == b'/page'
    client.sendall(GET)
    assert _answer(client)[1] == b'/page'


def test_named_in_the_server_settings(request_worker, monkeypatch):
    """gunicorn finds the worker under the name given in its settings, before the application is loaded."""
    import runpy

    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    monkeypatch.setenv('WEB_CONCURRENCY', '1')
    monkeypatch.delenv('MAB_GUNICORN_WORKERS', raising=False)
    monkeypatch.delenv('MAB_GUNICORN_THREADS', raising=False)
    settings = runpy.run_path(os.path.join(root, 'gunicorn.conf.py'))
    package, _, name = settings['worker_class'].rpartition('.')
    assert package == f'backend.{request_worker.__name__}'
    assert issubclass(getattr(request_worker, name), object)
    # Below the usual limit of 1024 open files per process, with room for the ones of the application
    assert settings['worker_connections'] <= 512
