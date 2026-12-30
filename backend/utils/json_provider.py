"""How the application reads and writes JSON over HTTP (Flask's JSON provider)."""

from typing import Any

from flask.json.provider import DefaultJSONProvider

from utils.json_values import dumps_finite, loads_strict


class PlainJSONProvider(DefaultJSONProvider):
    """Plain JSON both ways: a body with NaN, infinite or absurdly nested values is not JSON (400),
    and a response never holds a number the browser cannot read (it becomes ``null``)."""

    def loads(self, s: str | bytes, **kwargs: Any) -> Any:
        return super().loads(s, **kwargs) if kwargs else loads_strict(s)

    def dumps(self, obj: Any, **kwargs: Any) -> str:
        kwargs.setdefault('default', self.default)
        kwargs.setdefault('ensure_ascii', self.ensure_ascii)
        kwargs.setdefault('sort_keys', self.sort_keys)
        return dumps_finite(obj, **kwargs)
