"""The HTTP server the browser tests talk to.

werkzeug's development server closes the connection after every answer. The dashboard makes over a
hundred requests per page and each test starts with an empty cache, so a full run used up the local
ports of Windows (16,384, each kept for minutes after its connection): the browser then failed with
ERR_ADDRESS_IN_USE, in another test each time. Connections stay open here, as with gunicorn.
"""

import threading
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any

from werkzeug.serving import WSGIRequestHandler, make_server
from werkzeug.test import run_wsgi_app

_WITHOUT_BODY = {204, 304}


class KeepAliveRequestHandler(WSGIRequestHandler):
    """Answers requests without a body on the same connection, and leaves the others to werkzeug.

    The answer is built whole before it is sent, so its length is always known: that is what tells the
    browser where the next answer starts.
    """

    protocol_version = 'HTTP/1.1'
    disable_nagle_algorithm = True  # headers and body are two writes, which would otherwise wait for each other

    def run_wsgi(self) -> None:
        if self.command not in ('GET', 'HEAD') or 'Content-Length' in self.headers or 'Expect' in self.headers:
            super().run_wsgi()  # closes the connection: part of the body may be left unread
            return
        chunks, status, headers = run_wsgi_app(self.server.app, self.make_environ(), buffered=True)
        body = b''.join(chunks)
        code, _, reason = status.partition(' ')
        self.send_response(int(code), reason)
        for name, value in headers:
            self.send_header(name, value)
        if 'Content-Length' not in headers and self.command != 'HEAD' and int(code) not in _WITHOUT_BODY:
            self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def serve(wsgi_app: Callable[..., Iterable[bytes]]) -> Iterator[int]:
    """Serve *wsgi_app* on a free port of this computer, and yield the port."""
    server: Any = make_server('127.0.0.1', 0, wsgi_app, threaded=True, request_handler=KeepAliveRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
