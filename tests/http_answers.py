"""Answers of external servers, delivered to the code under test the way ``requests`` does it."""

import io
import json
from collections.abc import Callable
from typing import Any

import requests


class _Body(io.BytesIO):
    """A body still to be read; its connection is given back at its end, or when it is closed."""

    def __init__(self, content: bytes | Exception = b''):
        super().__init__(content if isinstance(content, bytes) else b'')
        self.error = content if isinstance(content, Exception) else None
        self.given_back = False

    def read(self, size: int | None = -1) -> bytes:
        if self.error:
            raise self.error
        piece = super().read(size)
        self.given_back = self.given_back or not piece
        return piece

    def close(self) -> None:
        self.given_back = True
        super().close()


class HttpAnswer:
    """What a server answers; each delivery is a new ``requests.Response`` whose body is still to be read.

    *content* is the body, bytes or anything JSON can hold, or the error raised while it is read.
    ``closed`` tells whether the connection of the last delivery was given back.
    """

    def __init__(self, content: Any = b'', status_code: int = 200, headers: dict[str, str] | None = None):
        self.content = content if isinstance(content, bytes | Exception) else json.dumps(content).encode()
        self.status_code = status_code
        self.headers = headers or {}
        self._body = _Body()

    @property
    def closed(self) -> bool:
        return self._body.given_back

    def deliver(self, url: str = 'https://server.example/', hooks: dict[str, Any] | None = None) -> requests.Response:
        self._body = _Body(self.content)
        response = requests.Response()
        response.status_code = self.status_code
        response.headers.update(self.headers)
        response.url = url
        response.raw = self._body
        if hooks:
            hooks['response'](response)
        return response


def answering(*answers: HttpAnswer | Exception) -> Callable[..., requests.Response]:
    """A replacement for ``requests.get``: one answer per call, the last one again after that."""
    remaining = list(answers)

    def get(url: str, *, hooks: dict[str, Any] | None = None, **_options: Any) -> requests.Response:
        answer = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        if isinstance(answer, Exception):
            raise answer
        return answer.deliver(url, hooks)

    return get
