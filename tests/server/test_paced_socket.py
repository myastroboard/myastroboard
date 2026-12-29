"""Tests for server/paced_socket.py: a request thread does not wait for ever for its client."""

import os
import socket
import threading
import time

import pytest

from server import paced_socket
from server.paced_socket import PacedSocket


@pytest.fixture
def connection():
    """(server side, client side) of a connection."""
    ours, theirs = socket.socketpair()
    server = PacedSocket.adopt(ours)
    yield server, theirs
    server.close()
    theirs.close()


@pytest.fixture
def make_file(tmp_path):
    """An open file with the given content."""
    opened = []

    def _make(content):
        path = tmp_path / f'file{len(opened)}'
        path.write_bytes(content)
        opened.append(path.open('rb'))
        return opened[-1]

    yield _make
    for file in opened:
        file.close()


@pytest.fixture
def quick(monkeypatch):
    """A client has 0.3 s to move 1000 bytes."""
    monkeypatch.setattr(paced_socket, 'PACE_SECONDS', 0.3)
    monkeypatch.setattr(paced_socket, 'PACE_BYTES', 1000)


def test_works_like_a_socket(connection, make_file):
    """At a normal pace, everything sent arrives, and the connection is in blocking mode afterwards."""
    server, client = connection
    client.sendall(b'hello')
    assert server.recv(100) == b'hello'
    server.sendall(b'answer')
    assert client.recv(100) == b'answer'
    assert server.sendfile(make_file(b'0123456789'), offset=2, count=5) == 5
    assert client.recv(100) == b'23456'
    assert server.sendfile(make_file(b'0123456789'), offset=7) == 3
    assert client.recv(100) == b'789'
    assert server.gettimeout() is None
    assert not server.gave_up
    client.close()
    assert server.recv(100) == b''


def test_silent_client_is_given_up(connection, quick):
    """A client that stops sending is treated as gone, for good."""
    server, client = connection
    started = time.monotonic()
    assert server.recv(100) == b''
    assert 0.25 < time.monotonic() - started < 5
    assert server.gave_up
    client.sendall(b'late')
    assert server.recv(100) == b''
    with pytest.raises(ConnectionResetError):
        server.sendall(b'answer')


def test_dripping_client_is_given_up(connection, quick):
    """Sending a byte from time to time does not buy more time."""
    server, client = connection
    stop = threading.Event()

    def drip():
        while not stop.wait(0.02):
            client.sendall(b'x')

    thread = threading.Thread(target=drip)
    thread.start()
    started = time.monotonic()
    try:
        while server.recv(100):
            assert time.monotonic() - started < 10
    finally:
        stop.set()
        thread.join()
    assert server.gave_up


def test_slow_but_steady_client_is_served(connection, quick):
    """A client above the minimum pace may take several times the delay."""
    server, client = connection
    payload = b'x' * 200

    def send_slowly():
        for _ in range(50):
            client.sendall(payload)
            time.sleep(0.02)

    thread = threading.Thread(target=send_slowly)
    thread.start()
    received = 0
    while received < 50 * len(payload):
        data = server.recv(4096)
        assert data
        received += len(data)
    thread.join()
    assert not server.gave_up


def test_time_taken_by_the_application_does_not_count(connection, quick):
    """Only waiting for the client is counted, not what happens between two reads."""
    server, client = connection
    for _ in range(3):
        time.sleep(0.2)
        client.sendall(b'x')
        assert server.recv(100) == b'x'
    assert not server.gave_up


def test_client_that_does_not_read_is_given_up(connection, quick):
    """An answer nobody reads stops being sent."""
    server, _client = connection
    with pytest.raises(ConnectionResetError):
        server.sendall(b'x' * 50_000_000)
    assert server.gave_up


def test_file_nobody_reads_is_given_up(connection, quick, make_file):
    server, _client = connection
    with pytest.raises(ConnectionResetError):
        server.sendfile(make_file(b'x' * 20_000_000))


def test_large_file_arrives_whole(connection, make_file):
    """A file sent in several steps, to a client that reads at its own pace."""
    server, client = connection
    content = os.urandom(5_000_000)
    received = bytearray()

    def read():
        while len(received) < len(content):
            received.extend(client.recv(100_000))

    reader = threading.Thread(target=read)
    reader.start()
    assert server.sendfile(make_file(content), count=len(content)) == len(content)
    reader.join(timeout=30)
    assert received == content


def test_each_request_starts_with_the_full_delay(connection, quick):
    """A connection kept open is not judged on its previous requests."""
    server, client = connection
    for _ in range(3):
        server.start_request()
        threading.Timer(0.2, client.sendall, args=(b'x',)).start()
        assert server.recv(100) == b'x'


def test_other_modes_are_untouched(connection):
    """Non-blocking mode and explicit timeouts, which gunicorn uses, behave as on any socket."""
    server, _client = connection
    server.setblocking(False)
    with pytest.raises(BlockingIOError):
        server.recv(10)
    server.settimeout(0.05)
    with pytest.raises(TimeoutError):
        server.recv(10)
    assert not server.gave_up
