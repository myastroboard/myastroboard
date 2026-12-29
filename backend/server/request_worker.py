"""The gunicorn worker of the Docker image (``worker_class`` in ``gunicorn.conf.py``).

gunicorn's threaded worker hands a connection to a request thread at its first byte, and the
thread waits for the rest. There are few threads, so a handful of connections that never finish
their request would keep them all. Here the event loop receives the request, for every connection
at once, and a thread only takes one that is complete. The same goes for the end of a connection,
where the client is given a moment to close first.

A larger upload, and the answers, are still read and sent by the thread, at a minimum pace
(``paced_socket``). With TLS, HTTP/2, uWSGI or the PROXY protocol, which the image does not use,
connections are left to gunicorn's worker as it is.

This relies on the inside of gunicorn's worker: ``tests/server/test_request_worker.py`` runs both
together, and says so when an update of gunicorn changes it.
"""

import selectors
import socket
import time
from collections import deque
from concurrent.futures import Future
from functools import partial
from typing import Any

from gunicorn.http.errors import LimitRequestHeaders
from gunicorn.workers import gthread

from .incoming_request import MAX_HEAD_BYTES, IncomingRequest
from .paced_socket import PacedSocket

# From the first moment of a connection, or the first byte after an answer, to a complete request
REQUEST_SECONDS = 30.0
# For the client to close its side once it was told that the answer is over
CLOSING_SECONDS = 2.0
CLOSING_BYTES = 64 * 1024
# For the rest of a body the application did not read, before the connection is closed instead
UNREAD_BODY_SECONDS = 0.2
# What a waiting connection is still given when the server stops
STOPPING_SECONDS = 2.0

_RECEIVE_BYTES = 64 * 1024


class RequestConn(gthread.TConn):
    """A connection whose requests are received by the event loop."""

    def __init__(self, cfg: Any, sock: socket.socket, client: Any, server: Any) -> None:
        self.paced = PacedSocket.adopt(sock)
        super().__init__(cfg, self.paced, client, server)
        self.address = str(client[0]) if client else 'a local client'
        self.incoming = IncomingRequest()
        self.discarded = 0

    @property
    def reader(self) -> Any:
        """gunicorn's parser of this connection, None before the first request."""
        return self.parser


class RequestWorker(gthread.ThreadWorker):
    """gunicorn's threaded worker, with threads that only take complete requests."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.closing_conns: deque[RequestConn] = deque()
        cfg = self.cfg
        self.receives_requests = (
            not cfg.is_ssl and cfg.protocol == 'http' and cfg.proxy_protocol == 'off' and cfg.http2_cleartext == 'off'
        )

    def accept(self, listener: socket.socket) -> None:
        if not self.receives_requests:
            super().accept(listener)
            return
        try:
            client_sock, client_addr = listener.accept()
        except BlockingIOError, ConnectionAbortedError:
            return
        self.nr_conns += 1
        self.enqueue_req(RequestConn(self.cfg, client_sock, client_addr, listener.getsockname()))

    def enqueue_req(self, conn: gthread.TConn) -> None:
        """Wait for a request on a new connection, or for the next one on a connection kept open."""
        if not isinstance(conn, RequestConn):
            super().enqueue_req(conn)
            return
        conn.incoming = IncomingRequest()
        # What was read past the end of the previous request belongs to this one
        ahead = conn.reader.unreader.take_buffered() if conn.reader else b''
        if ahead and conn.incoming.add(ahead):
            super().enqueue_req(conn)
            return
        conn.sock.setblocking(False)
        conn.timeout = time.monotonic() + (REQUEST_SECONDS if self.alive else STOPPING_SECONDS)
        self.pending_conns.append(conn)
        self.poller.register(conn.sock, selectors.EVENT_READ, partial(self.on_pending_socket_readable, conn))
        self.on_pending_socket_readable(conn, conn.sock)  # usually there already

    def on_pending_socket_readable(self, conn: gthread.TConn, client: Any) -> None:
        """Receive what is there, and submit the request to the threads once it is complete."""
        if not isinstance(conn, RequestConn):
            super().on_pending_socket_readable(conn, client)
            return
        data = _receive(conn.paced)
        if data is None:
            return
        if data and not conn.incoming.add(data):
            if conn.incoming.continue_due:
                conn.incoming.continue_due = False
                _tell_to_continue(conn.paced)
            return
        self.poller.unregister(conn.sock)
        self.pending_conns.remove(conn)
        if data:
            super().enqueue_req(conn)
        else:
            self._drop(conn)

    def handle(self, conn: gthread.TConn) -> Any:
        """Answer a complete request. Runs in a request thread."""
        if not isinstance(conn, RequestConn):
            return super().handle(conn)
        received, conn.incoming = conn.incoming, IncomingRequest()
        if received.too_large:
            error = LimitRequestHeaders(f'more than {MAX_HEAD_BYTES} bytes')
            self.handle_error(None, conn.sock, conn.client, error)
            return False
        conn.paced.start_request()
        conn.init()
        conn.reader.unreader.unread(bytes(received.data))
        keep = super().handle(conn)
        if conn.paced.gave_up:
            self.log.info('Closed a connection from %s: too slow', conn.address)
        return keep

    def _keepalive_after(self, conn: gthread.TConn, keepalive: Any) -> bool:
        """Whether the connection can be used again: not when the rest of a body is still to come."""
        if not isinstance(conn, RequestConn):
            # Missing in the type stubs of gunicorn, which describe an older version
            return super()._keepalive_after(conn, keepalive)  # pyright: ignore[reportAttributeAccessIssue]
        return bool(keepalive and conn.reader.finish_body(deadline=time.monotonic() + UNREAD_BODY_SECONDS))

    def finish_request(self, conn: gthread.TConn, fs: Future[Any]) -> None:
        """Keep the connection for another request, or close it. Runs in the event loop."""
        if isinstance(conn, RequestConn) and (fs.cancelled() or fs.exception() is not None or not fs.result()):
            self._start_closing(conn)
        else:
            super().finish_request(conn, fs)

    def _start_closing(self, conn: RequestConn) -> None:
        """Say that the answer is over. Closing right away could cut its end off for the client."""
        try:
            conn.sock.setblocking(False)
            conn.sock.shutdown(socket.SHUT_WR)
        except OSError:
            self._drop(conn)
            return
        conn.timeout = time.monotonic() + CLOSING_SECONDS
        self.closing_conns.append(conn)
        self.poller.register(conn.sock, selectors.EVENT_READ, partial(self._on_closing_socket_readable, conn))

    def _on_closing_socket_readable(self, conn: RequestConn, _client: Any) -> None:
        data = _receive(conn.paced)
        if data is None:
            return
        conn.discarded += len(data)
        if not data or conn.discarded > CLOSING_BYTES:
            self.poller.unregister(conn.sock)
            self.closing_conns.remove(conn)
            self._drop(conn)

    def murder_pending(self) -> None:
        """Close the connections that ran out of time. Called at each turn of the event loop."""
        now = time.monotonic()
        if not self.alive:
            for conn in self.pending_conns:
                conn.timeout = min(conn.timeout or now, now + STOPPING_SECONDS)
        if self.pending_conns and self.nr_conns >= self.worker_connections:
            # A real request is complete within moments: the oldest one makes room for new clients
            self.pending_conns[0].timeout = now
        for waiting in (self.pending_conns, self.closing_conns):
            while waiting and (waiting[0].timeout or now) <= now:
                conn = waiting.popleft()
                self.poller.unregister(conn.sock)
                self._drop(conn)

    def _drop(self, conn: gthread.TConn) -> None:
        self.nr_conns -= 1
        conn.close()


def _receive(sock: PacedSocket) -> bytes | None:
    """What a non-blocking socket has: None when nothing came yet, b'' when the client is gone."""
    try:
        return sock.recv(_RECEIVE_BYTES)
    except BlockingIOError:
        return None
    except OSError:
        return b''


def _tell_to_continue(sock: PacedSocket) -> None:
    try:
        sock.send(b'HTTP/1.1 100 Continue\r\n\r\n')
    except OSError:
        pass  # the client sends its body after a moment, or is gone
