"""A request while it is being received, and when a request thread can take it.

Only the end of the request is looked for here. What it says is read by gunicorn's own parser,
which remains the only judge of what is a valid request: anything unexpected is handed to it.
"""

import re

# Request line and headers together. Browsers send a few KB; proxies stop at 32 KB or more.
MAX_HEAD_BYTES = 64 * 1024
# A larger body is read by the request thread while it arrives, once the application has accepted
# its size. Above what is accepted without a session (utils/request_limits.py), so an anonymous
# request never makes a thread wait.
MAX_BODY_BYTES = 128 * 1024

_EMPTY_LINES_RE = re.compile(rb'(?:\r\n)+')
_CHUNK_SIZE_RE = re.compile(rb'[0-9a-fA-F]{1,16}')
_LENGTH_RE = re.compile(rb'[0-9]{1,18}')


class IncomingRequest:
    """The bytes received so far for one request."""

    def __init__(self) -> None:
        self.data = bytearray()
        # The head, or what follows the last chunk of the body, is longer than any real one
        self.too_large = False
        # The client waits for "100 Continue" before it sends the body
        self.continue_due = False
        self._searched = 0
        self._body_start = 0  # 0 until the head is complete
        self._body_length: int | None = 0  # None: sent in chunks
        self._next_chunk = 0

    def add(self, data: bytes) -> bool:
        """Append what was just received; True once a request thread can take the request."""
        self.data += data
        if not self._body_start and not self._read_head():
            self.too_large = len(self.data) > MAX_HEAD_BYTES
            return self.too_large
        received = len(self.data) - self._body_start
        if self._body_length is None:
            return self._has_last_chunk() or received > MAX_BODY_BYTES
        return received >= self._body_length or self._body_length > MAX_BODY_BYTES

    def _read_head(self) -> bool:
        """Find the end of the head and how the length of the body is announced."""
        empty_lines = _EMPTY_LINES_RE.match(self.data)
        if empty_lines:  # allowed before a request, and not the end of one
            del self.data[: empty_lines.end()]
        end = self.data.find(b'\r\n\r\n', max(0, self._searched - 3))
        if end < 0:
            self._searched = len(self.data)
            return False
        self._body_start = end + 4

        request_line, *headers = bytes(self.data[:end]).split(b'\r\n')
        chunked = False
        expectation = b''
        for header in headers:
            name, _, value = header.partition(b':')
            name, value = name.strip().lower(), value.strip().lower()
            if name == b'content-length' and _LENGTH_RE.fullmatch(value):
                self._body_length = int(value)
            elif name == b'transfer-encoding':
                chunked = True
            elif name == b'expect' and value == b'100-continue' and request_line.endswith(b'HTTP/1.1'):
                expectation = b'\r\n' + header
        if chunked:
            self._body_length = None
            self._next_chunk = self._body_start
        # A larger body is taken by the thread at once, and gunicorn answers "100 Continue" there
        small = self._body_length is None or self._body_length <= MAX_BODY_BYTES
        if expectation and small and len(self.data) == self._body_start:
            self.continue_due = True
            at = self.data.find(expectation)  # answered before gunicorn sees it: it would answer again
            del self.data[at : at + len(expectation)]
            self._body_start -= len(expectation)
            if chunked:
                self._next_chunk = self._body_start
        return True

    def _has_last_chunk(self) -> bool:
        """Follow the chunks received so far; True at the end of the body, or at an unreadable chunk."""
        while True:
            line_end = self.data.find(b'\r\n', self._next_chunk)
            if line_end < 0:
                return False
            size = _CHUNK_SIZE_RE.match(self.data, self._next_chunk, line_end)
            if size is None:
                return True
            length = int(size[0], 16)
            if length == 0:
                if self.data.find(b'\r\n\r\n', line_end) >= 0:
                    return True
                self.too_large = len(self.data) - line_end > MAX_HEAD_BYTES
                return self.too_large
            following = line_end + 2 + length + 2
            if following > len(self.data):
                return False
            self._next_chunk = following
