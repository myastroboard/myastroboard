"""The server of the browser tests keeps its connections open (tests/e2e/live_server.py).

No browser here: what matters is what travels on one connection.
"""

import http.client

import pytest
from werkzeug.wrappers import Request, Response

from tests.e2e.live_server import serve

pytestmark = pytest.mark.e2e


@Request.application
def _application(request):
    if request.path == '/stream':
        return Response(part for part in ('one,', 'two'))
    if request.path == '/nothing':
        return Response(status=204)
    if request.path == '/unchanged':
        return Response(status=304, headers={'ETag': '"a"'})
    if request.path == '/refused':
        return Response('too large', status=413)  # the body is not read
    return Response(request.get_data() or request.path, headers=[('Set-Cookie', 'a=1'), ('Set-Cookie', 'b=2')])


@pytest.fixture
def connection():
    with serve(_application) as port:
        client = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        yield client
        client.close()


def _exchange(connection, method, path, body=None):
    connection.request(method, path, body=body)
    answer = connection.getresponse()
    return answer.status, answer.read()


def test_every_kind_of_answer_leaves_the_connection_open(connection):
    """One connection for all of them, and each answer ends where it should."""
    connection.connect()
    socket_used = connection.sock
    for method, path, expected in (
        ('GET', '/page', (200, b'/page')),
        ('GET', '/stream', (200, b'one,two')),
        ('HEAD', '/page', (200, b'')),
        ('GET', '/nothing', (204, b'')),
        ('GET', '/unchanged', (304, b'')),
        ('GET', '/last', (200, b'/last')),
    ):
        assert _exchange(connection, method, path) == expected
        assert connection.sock is socket_used, path


def test_repeated_headers_are_all_sent(connection):
    connection.request('GET', '/')
    assert connection.getresponse().headers.get_all('Set-Cookie') == ['a=1', 'b=2']


def test_a_request_with_a_body_is_answered_and_the_next_one_too(connection):
    """Also when the application refuses the body without reading it."""
    assert _exchange(connection, 'POST', '/echo', b'hello') == (200, b'hello')
    assert _exchange(connection, 'POST', '/refused', b'x' * 1_000_000) == (413, b'too large')
    assert _exchange(connection, 'GET', '/after') == (200, b'/after')
