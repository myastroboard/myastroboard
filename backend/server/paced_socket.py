"""A client connection that does not wait for ever.

A request thread that reads a large upload, or sends a large answer, goes at the speed of the
client. A slow connection is fine; one that hardly moves would keep the thread for hours.
"""

import errno
import socket
import time
from collections.abc import Callable
from typing import Any, Self

# Out of 30 seconds spent waiting for a client, at least 128 KB must have moved: about 4 KB/s,
# less than an old mobile network gives.
PACE_SECONDS = 30.0
PACE_BYTES = 128 * 1024

# Most that is handed to the system in one call
_BLOCK_BYTES = 256 * 1024
# Most calls have nothing to wait for: they are tried without the cost of a timeout (not on Windows)
_NO_WAIT: int | None = getattr(socket, 'MSG_DONTWAIT', None)


class PacedSocket(socket.socket):
    """A socket whose blocking mode gives up on a client that is too slow.

    Only the time spent waiting for the client counts, not the time the application takes. After
    that, the client is treated as gone: nothing more is received, and sending fails.
    Non-blocking mode and explicit timeouts work as on any socket.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.gave_up = False
        self._waited = 0.0
        self._moved = 0

    @classmethod
    def adopt(cls, sock: socket.socket) -> Self:
        """Take over the connection of *sock*, which is no longer usable afterwards."""
        return cls(sock.family, sock.type, sock.proto, fileno=sock.detach())

    def start_request(self) -> None:
        """Forget how fast the previous requests of the connection went."""
        self._waited = 0.0
        self._moved = 0

    def recv(self, bufsize: int, flags: int = 0, /) -> bytes:
        if self.gettimeout() is not None:
            return super().recv(bufsize, flags)
        if self.gave_up:
            return b''
        try:
            data = self._now_or_paced(super().recv, bufsize, flags)
        except _TooSlow:
            return b''
        self._moved += len(data)
        return data

    def send(self, data: Any, flags: int = 0, /) -> int:
        if self.gettimeout() is not None:
            return super().send(data, flags)
        sent = self._now_or_paced(super().send, data, flags)
        self._moved += sent
        return sent

    def sendall(self, data: Any, flags: int = 0, /) -> None:
        if self.gettimeout() is not None:
            super().sendall(data, flags)
            return
        left = memoryview(data).cast('B')
        while left:
            left = left[self.send(left[:_BLOCK_BYTES], flags) :]

    def sendfile(self, file: Any, offset: int = 0, count: int | None = None) -> int:
        if self.gettimeout() is not None:
            return super().sendfile(file, offset, count)
        file.seek(offset)
        sent = 0
        while count is None or sent < count:
            block = file.read(_BLOCK_BYTES if count is None else min(_BLOCK_BYTES, count - sent))
            if not block:
                break
            self.sendall(block)
            sent += len(block)
        return sent

    def _now_or_paced[T](self, call: Callable[..., T], argument: Any, flags: int) -> T:
        """Run one blocking call: at once if the connection is ready, else within the time left."""
        if _NO_WAIT is not None and not self.gave_up:
            try:
                return call(argument, flags | _NO_WAIT)
            except BlockingIOError:
                pass
        return self._paced(call, argument, flags)

    def _paced[T](self, call: Callable[..., T], *args: Any) -> T:
        """Run one blocking call within the time the client has left."""
        while not self.gave_up:
            if self._waited >= PACE_SECONDS:
                if self._moved < PACE_BYTES:
                    self.gave_up = True
                    break
                self.start_request()
            started = time.monotonic()
            self.settimeout(PACE_SECONDS - self._waited)
            try:
                return call(*args)
            except TimeoutError:
                continue
            finally:
                self.settimeout(None)
                self._waited += time.monotonic() - started
        raise _TooSlow(errno.ECONNRESET, 'the client is too slow')


class _TooSlow(ConnectionResetError):
    """The connection is given up; gunicorn handles it like a client that went away."""
