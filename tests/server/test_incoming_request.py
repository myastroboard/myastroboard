"""Tests for server/incoming_request.py: when a request being received can go to a request thread."""

import time

import pytest

from server.incoming_request import MAX_BODY_BYTES, MAX_HEAD_BYTES, IncomingRequest
from utils.request_limits import ANONYMOUS_MAX_BYTES

HEAD = b'POST /api/x HTTP/1.1\r\nHost: localhost\r\n'


def _add_by_one(data: bytes) -> tuple[IncomingRequest, int | None]:
    """Feed *data* one byte at a time; the request, and how many bytes made it ready."""
    incoming = IncomingRequest()
    for count, byte in enumerate(data, start=1):
        if incoming.add(bytes([byte])):
            return incoming, count
    return incoming, None


@pytest.mark.parametrize(
    'request_bytes',
    [
        b'GET / HTTP/1.1\r\n\r\n',
        b'GET / HTTP/1.1\r\nHost: localhost\r\nCookie: a=b\r\n\r\n',
        HEAD + b'Content-Length: 5\r\n\r\nhello',
        HEAD + b'content-length:5\r\n\r\nhello',
        HEAD + b'Content-Length: 0\r\n\r\n',
        HEAD + b'Transfer-Encoding: chunked\r\n\r\n5\r\nhello\r\nA;name=value\r\n0123456789\r\n0\r\n\r\n',
        HEAD + b'Transfer-Encoding: chunked\r\n\r\n3\r\n0\r\n\r\n0\r\nChecksum: abc\r\n\r\n',
    ],
)
def test_ready_at_the_last_byte(request_bytes):
    """A request goes to a thread when its last byte is there, whatever the pieces it came in."""
    incoming, ready_after = _add_by_one(request_bytes)
    assert ready_after == len(request_bytes)
    assert bytes(incoming.data) == request_bytes
    assert not incoming.too_large
    assert IncomingRequest().add(request_bytes)


def test_end_marker_inside_a_chunk_is_content():
    """The bytes that end a chunked body are only its end where a chunk may start."""
    incoming = IncomingRequest()
    assert not incoming.add(HEAD + b'Transfer-Encoding: chunked\r\n\r\n20\r\n0\r\n\r\n')
    assert not incoming.add(b'x' * (32 - 5) + b'\r\n')
    assert incoming.add(b'0\r\n\r\n')


def test_empty_lines_before_a_request_do_not_count():
    """Empty lines may come before a request: they are not a complete one."""
    incoming = IncomingRequest()
    assert not incoming.add(b'\r')
    assert not incoming.add(b'\n\r\n\r\n')
    assert incoming.add(b'\r\nGET / HTTP/1.1\r\n\r\n')
    assert bytes(incoming.data) == b'GET / HTTP/1.1\r\n\r\n'


def test_next_request_is_kept_with_the_first_one():
    """A client may send its next request without waiting: both are handed over."""
    incoming = IncomingRequest()
    both = b'GET /a HTTP/1.1\r\n\r\nGET /b HTTP/1.1\r\n\r\n'
    assert incoming.add(both)
    assert bytes(incoming.data) == both


def test_large_body_is_left_to_the_thread():
    """A large upload is not held in memory: the application first says whether it accepts it."""
    incoming = IncomingRequest()
    assert incoming.add(HEAD + b'Content-Length: %d\r\n\r\n' % (MAX_BODY_BYTES + 1))
    chunked = IncomingRequest()
    assert not chunked.add(HEAD + b'Transfer-Encoding: chunked\r\n\r\nFFFFFF\r\n')
    assert not chunked.add(b'x' * (MAX_BODY_BYTES - 100))
    assert chunked.add(b'x' * 200)
    assert not chunked.too_large


def test_body_accepted_without_a_session_is_received_whole():
    """What a visitor without an account may send never keeps a thread waiting."""
    assert MAX_BODY_BYTES > ANONYMOUS_MAX_BYTES


def test_endless_head_is_refused():
    """Headers longer than any real ones are given up, not waited for."""
    incoming = IncomingRequest()
    assert not incoming.add(HEAD + b'X-Filler: ' + b'x' * (MAX_HEAD_BYTES - 100))
    assert incoming.add(b'x' * 100)
    assert incoming.too_large


def test_endless_trailers_are_refused():
    """The same goes for what follows the last chunk of a body."""
    incoming = IncomingRequest()
    assert not incoming.add(HEAD + b'Transfer-Encoding: chunked\r\n\r\n0\r\nX-Filler: ')
    assert incoming.add(b'x' * (MAX_HEAD_BYTES + 1))
    assert incoming.too_large


@pytest.mark.parametrize(
    'header', [b'Content-Length: -5', b'Content-Length: five', b'Content-Length: ' + b'9' * 5000, b'No colon']
)
def test_unreadable_length_is_left_to_the_parser(header):
    """gunicorn answers "400 Bad Request" itself: nothing is waited for."""
    assert IncomingRequest().add(HEAD + header + b'\r\n\r\n')


@pytest.mark.parametrize('size', [b'zz', b'-1', b'', b';x'])
def test_unreadable_chunk_is_left_to_the_parser(size):
    assert IncomingRequest().add(HEAD + b'Transfer-Encoding: chunked\r\n\r\n' + size + b'\r\n')


class TestExpectContinue:
    """A client may ask whether to send the body of its request, and wait for the answer."""

    def test_answered_once_while_the_body_is_waited_for(self):
        """The header is taken out: gunicorn would answer it a second time."""
        incoming = IncomingRequest()
        head = HEAD + b'Expect: 100-continue\r\nContent-Length: 5\r\n\r\n'
        assert not incoming.add(head)
        assert incoming.continue_due
        assert incoming.add(b'hello')
        assert bytes(incoming.data) == HEAD + b'Content-Length: 5\r\n\r\nhello'

    def test_chunked_body(self):
        incoming = IncomingRequest()
        assert not incoming.add(HEAD + b'Transfer-Encoding: chunked\r\nExpect: 100-Continue\r\n\r\n')
        assert incoming.continue_due
        assert not incoming.add(b'5\r\nhello\r\n')
        assert incoming.add(b'0\r\n\r\n')

    @pytest.mark.parametrize(
        'request_bytes',
        [
            HEAD + b'Expect: 100-continue\r\nContent-Length: 5\r\n\r\nhel',
            HEAD + b'Expect: 100-continue\r\nContent-Length: 99999999\r\n\r\n',
            HEAD + b'Expect: something\r\nContent-Length: 5\r\n\r\n',
            b'POST /api/x HTTP/1.0\r\nExpect: 100-continue\r\nContent-Length: 5\r\n\r\n',
        ],
    )
    def test_left_alone_otherwise(self, request_bytes):
        """Body already on its way, body for the thread, another expectation, or an older client."""
        incoming = IncomingRequest()
        incoming.add(request_bytes)
        assert not incoming.continue_due
        assert bytes(incoming.data) == request_bytes


def test_many_small_pieces_stay_cheap():
    """The event loop looks at every piece for every connection: it never starts over from the beginning."""
    incoming = IncomingRequest()
    incoming.add(HEAD + b'Transfer-Encoding: chunked\r\n\r\n')
    started = time.perf_counter()
    for _ in range(20_000):
        assert not incoming.add(b'1\r\nx\r\n')
    assert time.perf_counter() - started < 2.0
